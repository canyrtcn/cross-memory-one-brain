"""Build, check, or export the explicit list of release files."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]


def metadata_paths(root: Path) -> tuple[str, str]:
    """Return the file list and manifest paths for this package layout."""
    directory = root / "distribution"
    # Use the root-level metadata for packages released before the move.
    prefix = "distribution/" if directory.exists() or directory.is_symlink() else ""
    return f"{prefix}release-files.txt", f"{prefix}manifest.json"


def _release_file(root: Path, name: str) -> Path:
    path = root / name
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink() or (getattr(part.lstat(), "st_file_attributes", 0) & 0x400):
            raise ValueError(f"Linked release file: {name}")
    if not path.is_file():
        raise ValueError(f"Missing release file: {name}")
    return path


def project_data(root: Path) -> tuple[str, str]:
    project = (root / "pyproject.toml").read_text(encoding="utf-8").split("[project]\n", 1)[1].split("\n[", 1)[0]
    name, version = (re.search(r'^' + field + r' = "([^"]+)"$', project, re.M)[1]
                     for field in ("name", "version"))
    lock = (root / "uv.lock").read_text(encoding="utf-8")
    locked_project = f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {{ virtual = "." }}\n'
    if locked_project not in lock:
        raise ValueError("The package name or version differs between pyproject.toml and uv.lock")
    return name, version


def listed_files(root: Path) -> list[str]:
    list_name, manifest_name = metadata_paths(root)
    names = _release_file(root, list_name).read_text(encoding="utf-8").splitlines()
    casefolded = {name.casefold() for name in names}
    if names != sorted(names) or len(casefolded) != len(names):
        raise ValueError(f"{list_name} must list unique paths in sorted order")
    if manifest_name.casefold() in casefolded or list_name not in names:
        raise ValueError(f"Include {list_name} in the list and manage {manifest_name} separately")
    for name in names:
        parts = PurePosixPath(name).parts
        if (not parts or "/".join(parts) != name or PurePosixPath(name).is_absolute()
                or any(part in {".", "..", ".git"} for part in parts) or "\\" in name or ":" in name):
            raise ValueError("Invalid path in the release file list")
        _release_file(root, name)
    return names


def expected_manifest(root: Path) -> dict:
    name, version = project_data(root)
    return {"name": name, "version": version, "files": {
        path: hashlib.sha256((root / path).read_bytes()).hexdigest() for path in listed_files(root)
    }}


def check_manifest(root: Path = ROOT) -> dict:
    _, manifest_name = metadata_paths(root)
    manifest = json.loads(_release_file(root, manifest_name).read_text(encoding="utf-8"))
    if manifest != expected_manifest(root):
        raise ValueError(f"{manifest_name} does not match the release file list, version, or SHA-256 values")
    return manifest


def export(root: Path, destination: Path) -> None:
    _, manifest_name = metadata_paths(root)
    manifest = check_manifest(root)
    if destination.exists() or destination.is_relative_to(root):
        raise ValueError("Choose a new export directory outside the package")
    with tempfile.TemporaryDirectory(prefix="release-copy-", dir=destination.parent) as temp:
        staging = Path(temp) / "release"
        staging.mkdir()
        for name in (*manifest["files"], manifest_name):
            source, dest = root / name, staging / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        check_manifest(staging)
        staging.rename(destination)


def source_zip(root: Path, destination: Path) -> str:
    manifest = check_manifest(root)
    _, manifest_name = metadata_paths(root)
    if destination.exists() or destination.is_relative_to(root):
        raise ValueError("Choose a new ZIP path outside the package")
    prefix = f"CM1B-{manifest['version']}-Source"
    with tempfile.TemporaryDirectory(prefix="release-zip-", dir=destination.parent) as temp:
        archive = Path(temp) / "source.zip"
        with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=6) as bundle:
            for name in (*manifest["files"], manifest_name):
                bundle.write(_release_file(root, name), f"{prefix}/{name}")
        with ZipFile(archive) as bundle:
            if bundle.testzip() is not None:
                raise ValueError("Source ZIP checksum validation failed")
            for name, digest in manifest["files"].items():
                if hashlib.sha256(bundle.read(f"{prefix}/{name}")).hexdigest() != digest:
                    raise ValueError("Source changed while building the ZIP")
            if json.loads(bundle.read(f"{prefix}/{manifest_name}")) != manifest:
                raise ValueError("Manifest changed while building the ZIP")
        archive.rename(destination)
    return hashlib.sha256(destination.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--export", type=Path)
    mode.add_argument("--source-zip", type=Path)
    args = parser.parse_args()
    _, manifest_name = metadata_paths(ROOT)
    try:
        if args.write:
            manifest = expected_manifest(ROOT)
            with (ROOT / manifest_name).open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        elif args.export:
            export(ROOT, args.export.expanduser().resolve())
        elif args.source_zip:
            destination = args.source_zip.expanduser().resolve()
            print(f"{source_zip(ROOT, destination)}  {destination.name}")
        manifest = check_manifest(ROOT)
        size = sum((ROOT / name).stat().st_size for name in (*manifest["files"], manifest_name))
        print(f"{manifest['version']} | {len(manifest['files'])} SHA-256 | {len(manifest['files']) + 1} files | {size} bytes")
        return 0
    except (OSError, ValueError, TypeError, IndexError) as exc:
        parser.exit(1, f"Release files: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
