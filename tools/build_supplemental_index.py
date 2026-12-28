"""Build the optional supplemental search index with a local or API embedding model."""
from __future__ import annotations

from argparse import ArgumentParser
from concurrent.futures import CancelledError
import http.client
import json
import os
from pathlib import Path
import stat
import tempfile

from payload.mcp import embedding_client as ec
from payload.mcp import vault_ops
from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import digest, filesafe, private_directory

FORMATS = ec.FORMATS
MODEL_NAME = ec.MODEL_NAME
PROVIDERS = ec.PROVIDERS
PROVIDER_ORDER = ec.PROVIDER_ORDER


def _saved_key_index(target, provider, endpoint):
    """Never reuse the vault's saved key on a different service or URL."""
    if not target or not provider or provider in ec.LOCAL_PROVIDERS or not target.is_file():
        return None
    try:
        index = vault_ops._load_index_cached(target)
        if (index.get("provider") == provider
                and ec.validate_endpoint(index["endpoint"], provider) == ec.validate_endpoint(endpoint, provider)):
            return target
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        pass
    return None


def list_available_models(
    provider: str,
    endpoint: str = "",
    *,
    api_key: str = "",
    key_env: str = "",
    vault: Path | None = None,
    state: Path | None = None,
) -> list[str]:
    index_path = filesafe(vault_ops.managed_embedding_index(vault, state)) if (vault and state) else None
    return ec.list_models(provider, endpoint, api_key=api_key, key_env=key_env,
                          index_path=_saved_key_index(index_path, provider, endpoint))


def _embed_batch(
    endpoint: str,
    model: str,
    texts: list[str],
    *,
    style: str,
    purpose: str,
    title: str | None = None,
    provider: str | None = None,
    api_key: str = "",
    key_env: str = "",
    index_path: Path | None = None,
    timeout: float = 30.0,
) -> list[list[float]]:
    if provider is None:
        # Legacy local loopback path (preserves strict loopback-origin checks & test hooks).
        formatted = [
            vault_ops._supplemental_input(t, "plain" if style == "auto" else style,
                                          title=None if purpose == "query" else title)
            for t in texts
        ]
        return vault_ops._local_embeddings(endpoint, model, formatted, timeout=timeout)
    return ec.embed_texts(
        provider, endpoint, model, texts,
        purpose=purpose, style=style, title=title,
        api_key=api_key, key_env=key_env, index_path=index_path, timeout=timeout,
    )


def probe_model(
    endpoint: str,
    model: str,
    style: str = "auto",
    *,
    provider: str | None = None,
    api_key: str = "",
    key_env: str = "",
    vault: Path | None = None,
    state: Path | None = None,
    signature: dict | None = None,
) -> int:
    """Confirm the API and model with example text before indexing any notes."""
    clean_model = (model or "").strip().removeprefix("models/")
    if not MODEL_NAME.fullmatch(clean_model):
        raise ValueError("Enter a valid embedding model name.")
    if provider is None:
        vault_ops._loopback_embedding_origin(endpoint)
    else:
        ec.validate_endpoint(endpoint, provider)
    index_path = filesafe(vault_ops.managed_embedding_index(vault, state)) if (vault and state) else None
    vector, = _embed_batch(
        endpoint, clean_model, ["CM1B connection test"],
        style=style, purpose="query", provider=provider,
        api_key=api_key, key_env=key_env, index_path=_saved_key_index(index_path, provider, endpoint),
        timeout=15.0 if provider and provider not in ec.LOCAL_PROVIDERS else 8.0,
    )
    if not vault_ops._unit(vector):
        raise ValueError("The model returned an empty embedding.")
    if signature is not None:
        signature["probe"] = digest([round(n, 5) for n in vault_ops._unit(vector)])
    return len(vector)


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _load_previous(target, model, style, provider):
    try:
        info = target.lstat()
        if vault_ops._linked(info) or not stat.S_ISREG(info.st_mode):
            raise ValueError("The output index must be a regular file")
        with target.open("rb") as stream:
            contents = stream.read(vault_ops._SUPPLEMENTAL_INDEX_LIMIT + 1)
        if len(contents) > vault_ops._SUPPLEMENTAL_INDEX_LIMIT:
            return {}
        index = json.loads(contents)
        if ((index.get("version"), index.get("model"), index.get("format"), index.get("provider"),
             index.get("chunking"))
                == (1, model, style, provider, "contextual-v2" if style == "auto" else None)
                and isinstance(index.get("notes"), dict) and isinstance(index.get("source_sha256"), dict)):
            return index
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError, AttributeError, RecursionError):
        pass
    return {}


def build_index(
    vault: Path,
    endpoint: str,
    model: str,
    style: str = "auto",
    *,
    target: Path | None = None,
    dimensions: int | None = None,
    cancelled=None,
    provider: str | None = None,
    api_key: str = "",
    key_env: str = "",
    incremental: bool = False,
    probe: str = "",
) -> dict:
    """Replace the index only after all selected note revisions are verified."""
    clean_model = (model or "").strip().removeprefix("models/")
    if provider is None:
        vault_ops._loopback_embedding_origin(endpoint)
    else:
        provider = ec.normalize_provider(provider)
        ec.validate_endpoint(endpoint, provider)
        if not endpoint:
            endpoint = str(ec.PROVIDERS[provider]["default_endpoint"])
    if not MODEL_NAME.fullmatch(clean_model) or style not in FORMATS:
        raise ValueError("Unsupported embedding model name or input format")
    target = target or vault / vault_ops._SUPPLEMENTAL_INDEX_FILE
    metadata: dict = {}
    if dimensions is not None:
        metadata["endpoint"] = endpoint
        metadata["dimensions"] = dimensions
        if probe:
            metadata["probe"] = probe
    if provider is not None:
        metadata["provider"] = provider
    if key_env:
        metadata["key_env"] = key_env.strip()
    use_contextual = (style == "auto" and getattr(vault_ops, "_search_engine", None) is not None)
    if use_contextual:
        metadata["chunking"] = "contextual-v2"
    # An explicit managed rebuild also covers a model updated under the same name.
    previous = _load_previous(target, clean_model, style, provider) if dimensions is None or incremental else {}
    if incremental and (not probe or not previous or any(previous.get(k) != metadata[k]
                                                         for k in ("endpoint", "dimensions", "probe"))):
        raise ValueError("Model settings changed or the index needs a full rebuild.")
    key_index = _saved_key_index(target, provider, endpoint)

    def check_cancellation():
        if cancelled is not None and cancelled():
            raise CancelledError

    result = {"version": 1, "format": style, "model": clean_model, **metadata, "source_sha256": {}, "notes": {}}
    indexed = []
    reused = 0
    size = len(_encode(result))
    batch_size = 16 if (provider and provider not in ec.LOCAL_PROVIDERS) else 8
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
            spans = None
            embed_title: str | None = title
            if use_contextual:
                try:
                    aliases = vault_ops._frontmatter_aliases(entry.text)
                except Exception:
                    aliases = []
                ctx_items = vault_ops._search_engine.contextual_chunks(
                    path, entry.text,
                    frontmatter=entry.frontmatter,
                    body_start=vault_ops._snippet_body_start(entry),
                    aliases=aliases,
                )
                chunks = [item[0] for item in ctx_items]
                spans = [[item[1], item[2]] for item in ctx_items]
                # Contextual header already starts with the note title; avoid duplicating title.
                embed_title = None
            else:
                chunks = []
                for offset in range(0, len(words), 144):
                    chunks.append(" ".join(words[offset:offset + 192]))
                    if offset + 192 >= len(words):
                        break
            vectors = []
            for offset in range(0, len(chunks), batch_size):
                check_cancellation()
                batch_vecs = _embed_batch(
                    endpoint, clean_model, chunks[offset:offset + batch_size],
                    style=style, purpose="document", title=embed_title,
                    provider=provider, api_key=api_key, key_env=key_env,
                    index_path=key_index, timeout=30.0,
                )
                for vec in batch_vecs:
                    if len(vec) >= 64:
                        unit = vault_ops._unit(vec)
                        vectors.append([round(x, 5) for x in unit] if unit else vec)
                    else:
                        vectors.append(vec)
            vector_data = {"title": title, "vecs": vectors}
            if spans is not None:
                vector_data["spans"] = spans
        if dimensions is not None and any(len(vector) != dimensions for vector in vector_data["vecs"]):
            raise ValueError("The embedding model changed dimensions during indexing.")
        indexed.append(note)
        size += len(_encode({path: vector_data})) + len(_encode({path: fingerprint}))
        if size > vault_ops._SUPPLEMENTAL_INDEX_LIMIT:
            limit_mib = vault_ops._SUPPLEMENTAL_INDEX_LIMIT // (1024 * 1024)
            raise ValueError(f"The supplemental index would exceed {limit_mib} MiB")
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
    return {"indexed": len(result["notes"]), "reused": reused, "bytes": len(data), "dimensions": dimensions}


def active_model(vault: Path, state: Path) -> dict | None:
    target = filesafe(vault_ops.managed_embedding_index(vault, state))
    if not target.is_file():
        return None
    index = vault_ops._load_index_cached(target)
    prov = index.get("provider")
    if prov:
        prov = ec.normalize_provider(prov)
        ec.validate_endpoint(index["endpoint"], prov)
    else:
        vault_ops._loopback_embedding_origin(index["endpoint"])
    if (not MODEL_NAME.fullmatch(index["model"]) or index["format"] not in FORMATS
            or type(index.get("dimensions")) is not int or not 1 <= index["dimensions"] <= 4096):
        raise ValueError("The saved embedding index needs to be rebuilt.")
    return {
        "provider": prov or "local-openai",
        "model": index["model"],
        "endpoint": index["endpoint"],
        "format": index["format"],
        "key_env": str(index.get("key_env") or ""),
        "has_saved_key": bool(ec.load_secret(target)),
        "dimensions": index["dimensions"],
        "indexed": len(index["notes"]),
    }


def configure_model(
    vault: Path,
    state: Path,
    endpoint: str,
    model: str,
    style: str = "auto",
    *,
    cancelled=None,
    provider: str | None = None,
    api_key: str = "",
    key_env: str = "",
    incremental: bool = False,
) -> dict | None:
    clean_model = (model or "").strip().removeprefix("models/")
    target = filesafe(vault_ops.managed_embedding_index(vault, state))
    signature = {}
    dimensions = probe_model(
        endpoint, clean_model, style,
        provider=provider, api_key=api_key, key_env=key_env,
        vault=vault, state=state, signature=signature,
    )
    private_directory(target.parent)
    with file_lock(filesafe(target.with_suffix(".lock"))):
        try:
            same_service = _saved_key_index(target, provider, endpoint) is not None
            res = build_index(
                vault, endpoint, clean_model, style,
                target=target, dimensions=dimensions, cancelled=cancelled,
                provider=provider, api_key=api_key, key_env=key_env,
                incremental=incremental, probe=signature["probe"],
            )
            if provider and provider not in ec.LOCAL_PROVIDERS:
                if api_key.strip():
                    ec.save_secret(target, provider, api_key.strip())
                elif not same_service:
                    ec.clear_secret(target)
            else:
                ec.clear_secret(target)
            return res
        except CancelledError:
            return None


def disable_model(vault: Path, state: Path) -> None:
    target = filesafe(vault_ops.managed_embedding_index(vault, state))
    if target.is_file() or ec.secret_path(target).is_file():
        private_directory(target.parent)
        with file_lock(filesafe(target.with_suffix(".lock"))):
            target.unlink(missing_ok=True)
            ec.clear_secret(target)


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--provider", choices=PROVIDER_ORDER, default=None)
    parser.add_argument("--endpoint", default="")
    parser.add_argument("--model", required=True)
    parser.add_argument("--format", choices=FORMATS, default="auto")
    parser.add_argument("--key-env", default="")
    args = parser.parse_args()
    try:
        vault = args.vault.expanduser().resolve(strict=True)
        print(json.dumps(build_index(
            vault, args.endpoint, args.model, args.format,
            provider=args.provider, key_env=args.key_env,
        )))
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException) as error:
        parser.exit(1, f"Supplemental index: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
