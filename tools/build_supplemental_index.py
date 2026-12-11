"""Build the optional supplemental search index with a local embedding model."""

from argparse import ArgumentParser
from concurrent.futures import CancelledError
import http.client
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from payload.mcp import vault_ops
from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import filesafe, private_directory


FORMATS = ("plain", "embeddinggemma")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")


def probe_model(endpoint: str, model: str, style: str) -> int:
    """Confirm the API and model with example text before indexing any notes."""
    if not MODEL_NAME.fullmatch(model):
        raise ValueError("Enter a valid model name from your local server.")
    prompt = vault_ops._supplemental_input("CM1B connection test", style)
    vector, = vault_ops._local_embeddings(endpoint, model, [prompt], timeout=5)
    if not vault_ops._unit(vector):
        raise ValueError("The model returned an empty embedding.")
    return len(vector)


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _load_previous(target, model, style):
    try:
        info = target.lstat()
        if vault_ops._linked(info) or not stat.S_ISREG(info.st_mode):
            raise ValueError("The output index must be a regular file")
        with target.open("rb") as stream:
            contents = stream.read(vault_ops._SUPPLEMENTAL_INDEX_LIMIT + 1)
        if len(contents) > vault_ops._SUPPLEMENTAL_INDEX_LIMIT:
            return {}
        index = json.loads(contents)
        if ((index.get("version"), index.get("model"), index.get("format")) == (1, model, style)
                and isinstance(index.get("notes"), dict) and isinstance(index.get("source_sha256"), dict)):
            return index
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError, AttributeError, RecursionError):
        pass
    return {}


def build_index(vault: Path, endpoint: str, model: str, style: str, *,
                target: Path | None = None, dimensions: int | None = None, cancelled=None) -> dict:
    """Replace the index only after all selected note revisions are verified."""
    vault_ops._loopback_embedding_origin(endpoint)
    if not MODEL_NAME.fullmatch(model) or style not in FORMATS:
        raise ValueError("Unsupported embedding model name or input format")
    target = target or vault / vault_ops._SUPPLEMENTAL_INDEX_FILE
    metadata = {"endpoint": endpoint, "dimensions": dimensions} if dimensions is not None else {}
    # An explicit managed rebuild also covers a model updated under the same name.
    previous = _load_previous(target, model, style) if dimensions is None else {}

    def check_cancellation():
        if cancelled is not None and cancelled():
            raise CancelledError

    result = {"version": 1, "format": style, "model": model, **metadata, "source_sha256": {}, "notes": {}}
    indexed = []
    reused = 0
    size = len(_encode(result))
    for note in sorted(vault_ops._scan_notes(vault, strict=True), key=lambda item: item.relative):
        check_cancellation()
        entry = vault_ops._scan_entry(note, vault, verify_bytes=True)
        if entry is None or not entry.fingerprint or entry.text.read_truncated:
            continue
        if vault_ops._fold(entry.status) in vault_ops._STALE_STATUSES | vault_ops._UNCONFIRMED_STATUSES:
            continue
        words = entry.text[vault_ops._snippet_body_start(entry):].split()
        if not words:
            continue
        path = note.relative
        fingerprint = entry.fingerprint
        old = previous.get("notes", {}).get(path, {})
        if previous.get("source_sha256", {}).get(path) == fingerprint and isinstance(old, dict) and old.get("vecs"):
            vector_data = old
            reused += 1
        else:
            title = Path(path).stem
            prompts = []
            for offset in range(0, len(words), 195):
                chunk = " ".join(words[offset:offset + 260])
                prompts.append(vault_ops._supplemental_input(chunk, style, title=title))
                if offset + 260 >= len(words):
                    break
            vectors = []
            for offset in range(0, len(prompts), 8):
                check_cancellation()
                vectors.extend(vault_ops._local_embeddings(endpoint, model, prompts[offset:offset + 8], timeout=30))
            vector_data = {"title": title, "vecs": vectors}
        if dimensions is not None and any(len(vector) != dimensions for vector in vector_data["vecs"]):
            raise ValueError("The local embedding model changed dimensions during indexing.")
        indexed.append(note)
        size += len(_encode({path: vector_data})) + len(_encode({path: fingerprint}))
        if size > vault_ops._SUPPLEMENTAL_INDEX_LIMIT:
            raise ValueError("The supplemental index would exceed 32 MiB")
        result["source_sha256"][path] = fingerprint
        result["notes"][path] = vector_data

    if not result["notes"]:
        raise ValueError("No eligible notes were found")
    for note in indexed:
        entry = vault_ops._scan_entry(note, vault, verify_bytes=True)
        if entry is None or entry.fingerprint != result["source_sha256"][note.relative]:
            raise OSError("A note changed during indexing. Run the index builder again.")
    data = _encode(result) + b"\n"
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=".supplemental-index-", suffix=".tmp",
                                         dir=target.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        check_cancellation()
        os.replace(temp, target)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return {"indexed": len(result["notes"]), "reused": reused, "bytes": len(data)}


def active_model(vault: Path, state: Path) -> dict | None:
    target = filesafe(vault_ops.managed_embedding_index(vault, state))
    if not target.is_file():
        return None
    index = vault_ops._load_index_cached(target)
    vault_ops._loopback_embedding_origin(index["endpoint"])
    if (not MODEL_NAME.fullmatch(index["model"]) or index["format"] not in FORMATS
            or type(index.get("dimensions")) is not int or not 1 <= index["dimensions"] <= 4096):
        raise ValueError("The saved embedding index needs to be rebuilt.")
    return {"model": index["model"], "endpoint": index["endpoint"], "format": index["format"],
            "indexed": len(index["notes"])}


def configure_model(vault: Path, state: Path, endpoint: str, model: str, style: str, *,
                    cancelled=None) -> dict | None:
    dimensions = probe_model(endpoint, model, style)
    target = filesafe(vault_ops.managed_embedding_index(vault, state))
    private_directory(target.parent)
    with file_lock(filesafe(target.with_suffix(".lock"))):
        try:
            return build_index(vault, endpoint, model, style, target=target, dimensions=dimensions, cancelled=cancelled)
        except CancelledError:
            return None


def disable_model(vault: Path, state: Path) -> None:
    target = filesafe(vault_ops.managed_embedding_index(vault, state))
    if target.is_file():
        with file_lock(filesafe(target.with_suffix(".lock"))):
            target.unlink(missing_ok=True)


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--format", choices=FORMATS, default="embeddinggemma")
    args = parser.parse_args()
    try:
        vault = args.vault.expanduser().resolve(strict=True)
        print(json.dumps(build_index(vault, args.endpoint, args.model, args.format)))
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException) as error:
        parser.exit(1, f"Supplemental index: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
