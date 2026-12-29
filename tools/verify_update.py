"""Exercise the desktop update path on each new portable archive before publishing it."""
from __future__ import annotations

from pathlib import Path
import platform
import sys

from cm1b_install.desktop import updates


def verify_portable(archive: Path, target: Path, version: str) -> None:
    asset = updates.Asset(archive.name, archive.stat().st_size, updates.file_hash(archive))
    if asset.name not in updates.PORTABLE_ASSETS or not 0 < asset.size <= updates.MAX_DOWNLOAD:
        raise ValueError("The archive is not a supported desktop update.")
    release = updates.Release(version, asset)
    updates.unpack(archive, target, release)
    updates.verify_tree(target, release)
    updates.prepare_runtime(target, release, sys.platform, platform.machine())
    updates.runtime_hash(target, release, sys.platform)
