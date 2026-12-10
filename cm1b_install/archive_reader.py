"""Discover and verify the optional, separately packaged archive reader."""
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath

from payload.scripts.review_queue import ReviewError, filesafe, read_private

PROTOCOL = "cm1b.archive-reader.v1"
READ_ACTIONS = frozenset({"list", "read", "preview"})
ROOT = Path(__file__).resolve().parents[1]


def installed_reader(root: Path = ROOT) -> Path | None:
    directory = root / "distribution/archive-reader"
    marker = directory / "component.json"
    own_key = marker.relative_to(root).as_posix()
    try:
        marker_bytes = read_private(marker)
        manifest = json.loads(read_private(root / "distribution/manifest.json") or b"{}")
        release_files = manifest.get("files", {})
        if marker_bytes is None and own_key not in release_files:
            return None
        component = json.loads(marker_bytes or b"null")
        if (component["protocol"] != PROTOCOL or not marker_bytes
                or release_files[own_key] != sha256(marker_bytes).hexdigest()):
            raise ValueError("Incompatible reader")
        names = component["files"]
        if (not isinstance(names, list) or not 3 <= len(names) <= 32 or len(set(names)) != len(names)
                or not {"reader.py", "wire.py", "provider-pins.json"} <= set(names)):
            raise ValueError("Invalid reader file list")
        for name in names:
            rel = PurePosixPath(name)
            if rel.is_absolute() or rel.as_posix() != name or not rel.parts or any(
                    part in ("..", ".") or ":" in part or "\\" in part for part in rel.parts):
                raise ValueError("Invalid reader resource")
            path = filesafe(directory / Path(*rel.parts))
            capture = read_private(path)
            if not capture or sha256(capture).hexdigest() != release_files[path.relative_to(root).as_posix()]:
                raise ValueError("Unverified reader resource")
        return directory / "reader.py"
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ReviewError):
        raise ReviewError("The packaged archive reader could not be verified. Reopen a verified package.") from None


def check_reader_response(data: dict, approval: str) -> None:
    if (data.get("protocol") != PROTOCOL or data.get("approval_sha256") != approval
            or data.get("scope") != "read-only"):
        raise ReviewError("The packaged archive reader returned an unverified response.")
    for row in data["results"]:
        if (row.get("read_only") is not True or row.get("advanced") is not False
                or "confirm" in row or "suggested_preview" in row or row.get("disposition") == "REVIEW_APPROVED"):
            raise ReviewError("The packaged archive reader returned an unverified response.")
