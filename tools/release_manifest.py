"""Build, check, or export the explicit list of release files."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]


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
    names = (root / "release-files.txt").read_text(encoding="utf-8").splitlines()
    if names != sorted(names) or len({name.casefold() for name in names}) != len(names):
        raise ValueError("release-files.txt must list unique paths in sorted order")
    if "manifest.json" in names or "release-files.txt" not in names:
        raise ValueError("Include release-files.txt in the list and manage manifest.json separately")
    for name in names:
        parts = PurePosixPath(name).parts
        if (not parts or "/".join(parts) != name or PurePosixPath(name).is_absolute()
                or any(part in {".", "..", ".git"} for part in parts) or "\\" in name or ":" in name):
            raise ValueError("Invalid path in the release file list")
        path = root / name
        for part in (path, *path.parents):
            if part == root:
                break
            if part.is_symlink() or (getattr(part.lstat(), "st_file_attributes", 0) & 0x400):
                raise ValueError(f"Linked release file: {name}")
        if not path.is_file():
            raise ValueError(f"Missing release file: {name}")
    return names


def expected_manifest(root: Path) -> dict:
    name, version = project_data(root)
    return {"name": name, "version": version, "files": {
        path: hashlib.sha256((root / path).read_bytes()).hexdigest() for path in listed_files(root)
    }}


def check_manifest(root: Path = ROOT) -> dict:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest != expected_manifest(root):
        raise ValueError("manifest.json does not match the release file list, version, or SHA-256 values")
    return manifest


def export(root: Path, destination: Path) -> None:
    manifest = check_manifest(root)
    if destination.exists() or destination.is_relative_to(root):
        raise ValueError("Choose a new export directory outside the package")
    with tempfile.TemporaryDirectory(prefix="release-copy-", dir=destination.parent) as temp:
        staging = Path(temp) / "release"
        staging.mkdir()
        for name in (*manifest["files"], "manifest.json"):
            source, dest = root / name, staging / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        check_manifest(staging)
        staging.rename(destination)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--export", type=Path)
    args = parser.parse_args()
    try:
        if args.write:
            manifest = expected_manifest(ROOT)
            with (ROOT / "manifest.json").open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        elif args.export:
            export(ROOT, args.export.expanduser().resolve())
        manifest = check_manifest(ROOT)
        size = sum((ROOT / name).stat().st_size for name in (*manifest["files"], "manifest.json"))
        print(f"{manifest['version']} | {len(manifest['files'])} SHA-256 | {len(manifest['files']) + 1} files | {size} bytes")
        return 0
    except (OSError, ValueError, TypeError, IndexError) as exc:
        parser.exit(1, f"Release files: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
