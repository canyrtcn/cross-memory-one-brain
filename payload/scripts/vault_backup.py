"""Create, list, and verify local vault backup archives.

Exit codes: 0 success, 1 failure, 3 suspicious shrinkage, 4 incomplete backup.
Rotation is skipped when an archive is suspicious or incomplete.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path

if __package__:
    from .osb_platform import file_lock, vault_write_lock
else:
    from osb_platform import file_lock, vault_write_lock

SETTINGS_NAME = "obsidian_backup_config.json"
VAULT: Path
DEST: Path
PROFILE_STATE: Path | None = None
KEEP_DAILY = 14
KEEP_WEEKLY = 8
KEEP_MONTHLY = 6
SHRINK_LIMIT = 0.30
MIN_FILES = 1
MANIFEST_NAME = "__vault_manifest.json"
BACKUP_SCHEMA = 1

SKIP_DIRS = {".git", ".trash", ".obsidian/cache"}
SKIP_FILES = {".obsidian/workspace.json", ".obsidian/workspace-mobile.json"}
SKIP_SUFFIX = {".tmp", ".swp", ".lock"}
TEXT_SUFFIX = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".js", ".ts", ".html", ".css"}


def vault_id(vault: Path) -> str:
    canonical = os.path.normcase(str(vault.expanduser().resolve()))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def backup_destination(vault: Path, base: Path | None = None) -> Path:
    vault = vault.expanduser().resolve()
    root = (base or (vault.parent / "Backups" / "auto")).expanduser().resolve()
    dest = root / f"vault-{vault_id(vault)}"
    if root.is_relative_to(vault) or dest.resolve() != dest:
        raise ValueError("backup destination must be outside the vault and must not be redirected")
    return dest


def read_settings(path: Path) -> dict:
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if (not isinstance(settings, dict) or not isinstance(settings.get("vault"), str)
            or not Path(settings["vault"]).is_absolute()
            or ("backup_dir" in settings and (not isinstance(settings["backup_dir"], str)
                                               or not Path(settings["backup_dir"]).is_absolute()))):
        raise ValueError("invalid backup settings")
    return settings


def configure(vault: Path | None = None) -> None:
    global VAULT, DEST, PROFILE_STATE
    scripts = Path(__file__).resolve().parent
    settings = read_settings(scripts / SETTINGS_NAME)
    selected = vault or os.environ.get("OBSIDIAN_VAULT_PATH") or settings.get("vault")
    if not selected:
        raise ValueError("set OBSIDIAN_VAULT_PATH or supply --vault")
    VAULT = Path(selected).expanduser().resolve()
    owns_profile = "vault" in settings and vault_id(Path(settings["vault"])) == vault_id(VAULT)
    root = os.environ.get("OBSIDIAN_BACKUP_DIR") or (settings.get("backup_dir") if owns_profile else None)
    DEST = backup_destination(VAULT, Path(root) if root else None)
    PROFILE_STATE = scripts.parent / "cache" / "obsidian_processed_sessions.json" if owns_profile else None


def _vault_lock(timeout: float = 20.0):
    return vault_write_lock(VAULT, timeout=timeout)


def prepare_destination() -> None:
    DEST.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        fd = os.open(DEST, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid():
                raise OSError("backup directory must be owned by the current user")
            if stat.S_IMODE(info.st_mode) != 0o700:
                os.fchmod(fd, 0o700)
            if sys.platform == "darwin":
                # macOS ACLs can grant access beyond the Unix mode bits.
                result = subprocess.run(["/bin/chmod", "-h", "-N", str(DEST)], capture_output=True)
                if result.returncode:
                    raise OSError("could not clear extended permissions on the backup directory")
            if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
                raise OSError("backup directory must support owner-only permissions")
        finally:
            os.close(fd)


def _is_secret(rel: str) -> bool:
    rel = rel.lower()
    parts = Path(rel).parts
    if any(p == ".env" or p.startswith(".env.") or p.startswith((".env-", ".env_"))
           or (Path(p).suffix.lower() == ".json" and any(word in p for word in ("token", "secret", "credential"))) for p in parts):
        return True
    if Path(rel).suffix in {".pem", ".key", ".p12", ".pfx"}:
        return True
    if rel in SKIP_FILES:
        return True
    if rel.startswith(".obsidian/plugins/") and rel.endswith("/data.json"):
        return True
    return False


def _files() -> list[Path]:
    def fail(error: OSError) -> None:
        raise error

    root = VAULT.resolve()
    out = []
    for folder, directories, files in os.walk(VAULT, followlinks=False, onerror=fail):
        parent = Path(folder)
        for name in (*directories, *files):
            path = parent / name
            info = path.lstat()
            # Check directory links before traversal on both POSIX and Windows.
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or not path.resolve().is_relative_to(root)):
                raise OSError("refusing linked backup source")
            rel = path.relative_to(VAULT).as_posix()
            if rel.lower() in SKIP_DIRS:
                if name in directories:
                    directories.remove(name)
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if rel == MANIFEST_NAME or rel.startswith("_system/"):
                raise OSError("vault file collides with backup metadata")
            if _is_secret(rel):
                continue
            if path.suffix.lower() not in SKIP_SUFFIX:
                out.append(path)
    return sorted(out)


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _good_zips() -> list[Path]:
    archives = []
    for path in DEST.glob("vault-*.zip"):
        if path.is_symlink():
            continue
        manifest = _manifest_of(path)
        if manifest is None:
            raise OSError(f"backup manifest is unreadable: {path.name}")
        if _belongs_to_vault(manifest):
            archives.append(path)
    return sorted(archives, key=lambda path: path.stat().st_mtime_ns)


def _last_good() -> Path | None:
    zips = _good_zips()
    return zips[-1] if zips else None


def _manifest_of(zpath: Path) -> dict | None:
    """Return None if an unreadable manifest prevents the shrinkage check."""
    for name in (MANIFEST_NAME, "manifest.json"):   # Try the current manifest name first.
        try:
            with zipfile.ZipFile(zpath) as z:
                data = json.loads(z.read(name).decode("utf-8"))
                return data if isinstance(data, dict) and isinstance(data.get("files"), dict) else None
        except KeyError:
            continue
        except Exception:
            return None
    return None


def _belongs_to_vault(manifest: dict, *, allow_legacy: bool = False) -> bool:
    identity = vault_id(VAULT)
    if "schema" in manifest or "vault_id" in manifest:
        return type(manifest.get("schema")) is int and manifest["schema"] == BACKUP_SCHEMA and manifest.get("vault_id") == identity
    path = manifest.get("vault")
    return (allow_legacy and isinstance(path, str) and Path(path).is_absolute()
            and vault_id(Path(path)) == identity)


def _meta(v) -> dict:
    return v if isinstance(v, dict) else {"sha256": v, "bytes": 0, "lines": 0}


def _removed_text_lines(prev: Path | None, payload: dict[str, bytes]) -> tuple[list[tuple[str, int]], list[str]]:
    if prev is None:
        return [], []
    changed: list[tuple[str, int]] = []
    deleted: list[str] = []
    try:
        with zipfile.ZipFile(prev) as z:
            names = {n for n in z.namelist() if n not in (MANIFEST_NAME, "manifest.json")
                     and not n.startswith("_system/")}
            for rel in names - set(payload):
                deleted.append(rel)
            for rel, data in payload.items():
                if rel not in names or Path(rel).suffix.lower() not in TEXT_SUFFIX:
                    continue
                old = z.read(rel).decode("utf-8", errors="replace").splitlines()
                new = data.decode("utf-8", errors="replace").splitlines()
                n = sum((Counter(old) - Counter(new)).values())
                if n:
                    changed.append((rel, n))
    except Exception:
        return [], []
    return sorted(changed, key=lambda x: -x[1])[:5], sorted(deleted)[:10]


def _gfs_keep(zips: list[Path]) -> set[Path]:
    # Keep the newest archive from each of the last 14 calendar days.
    days: dict = {}
    for p in sorted(zips, key=lambda p: p.stat().st_mtime):
        d = dt.datetime.fromtimestamp(p.stat().st_mtime).date()
        days[d] = p            # Use the latest archive for the day.
    keep: set[Path] = set(days[k] for k in sorted(days)[-KEEP_DAILY:])
    weeks, months = {}, {}
    for p in sorted(zips, key=lambda p: p.stat().st_mtime):
        d = dt.datetime.fromtimestamp(p.stat().st_mtime).date()
        weeks[d.isocalendar()[:2]] = p     # Use the latest archive for the week.
        months[(d.year, d.month)] = p
    keep |= set(weeks[k] for k in sorted(weeks)[-KEEP_WEEKLY:])
    keep |= set(months[k] for k in sorted(months)[-KEEP_MONTHLY:])
    return keep


def _unique_target(stamp: str) -> Path:
    base = DEST / f"vault-{stamp}.zip"
    if not base.exists():
        return base
    for i in range(2, 100):
        cand = DEST / f"vault-{stamp}-{i}.zip"
        if not cand.exists():
            return cand
    raise OSError("could not find a free backup name")


def backup(*, force: bool = False, include_profile_state: bool = True) -> tuple[Path, int]:
    with _vault_lock():
        return _backup_locked(force=force, include_profile_state=include_profile_state)


def _backup_locked(*, force: bool = False, include_profile_state: bool = True) -> tuple[Path, int]:
    if not VAULT.is_dir():
        raise OSError(f"vault path is not a directory: {VAULT}")
    if DEST.resolve().is_relative_to(VAULT.resolve()):
        raise OSError("backup destination must be outside the vault")
    prepare_destination()
    prev = _last_good()
    prev_man = _manifest_of(prev) if prev else None
    if prev is not None and (prev_man is None or not _belongs_to_vault(prev_man)):
        raise OSError("previous backup changed before comparison")

    # Remove incomplete build files older than one hour.
    for junk in DEST.glob("*.building"):
        try:
            if time.time() - junk.stat().st_mtime > 3600:
                junk.unlink(missing_ok=True)
        except OSError:
            pass

    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    target = _unique_target(stamp)
    files = _files()
    if len(files) < MIN_FILES:
        raise OSError(f"refusing to back up an empty vault ({len(files)} files) — check VAULT")

    fd, temp_name = tempfile.mkstemp(prefix=f"{target.stem}-", suffix=".building", dir=DEST)
    tmp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            if os.name == "posix" and os.fstat(stream.fileno()).st_mode & 0o077:
                raise OSError("backup archive must support owner-only permissions")
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
                manifest, payload, skipped = _write_archive(z, files, stamp, include_profile_state=include_profile_state)
        return _finish_backup(tmp, target, manifest, payload, skipped, prev, prev_man, force)
    finally:
        tmp.unlink(missing_ok=True)


def _write_archive(z: zipfile.ZipFile, files: list[Path], stamp: str, *, include_profile_state: bool = True
                   ) -> tuple[dict, dict[str, bytes], list[str]]:
    manifest, payload = {}, {}
    skipped = []
    for p in files:
        rel = p.relative_to(VAULT).as_posix()
        try:
            data = p.read_bytes()
        except OSError:
            skipped.append(rel)
            continue
        payload[rel] = data
        z.writestr(rel, data)
        lines = data.count(b"\n") + (0 if (not data or data.endswith(b"\n")) else 1)
        manifest[rel] = {"sha256": _sha_bytes(data), "bytes": len(data), "lines": lines}
    state_override = os.environ.get("OBSIDIAN_SESSION_STATE")
    state = Path(state_override).expanduser() if state_override else PROFILE_STATE
    if include_profile_state and state is not None:
        for state_rel, state_data in _read_maintenance_state(state, skipped).items():
            z.writestr(state_rel, state_data)
            manifest[state_rel] = {"sha256": _sha_bytes(state_data),
                                   "bytes": len(state_data), "lines": state_data.count(b"\n")}
    z.writestr(MANIFEST_NAME, json.dumps(
        {"schema": BACKUP_SCHEMA, "created": stamp, "vault_id": vault_id(VAULT), "files": manifest},
        ensure_ascii=False, indent=1))
    return manifest, payload, skipped


def _finish_backup(tmp: Path, target: Path, manifest: dict, payload: dict[str, bytes], skipped: list[str],
                   prev: Path | None, prev_man: dict | None, force: bool) -> tuple[Path, int]:
    # Remove quarantine files older than 30 days.
    for q in DEST.glob("*.quarantine"):
        try:
            if time.time() - q.stat().st_mtime > 30 * 86400:
                q.unlink(missing_ok=True)
        except OSError:
            pass

    prev_files = {k: v for k, v in ((prev_man or {}).get("files") or {}).items()
                  if not k.startswith("_system/")}
    prev_count = len(prev_files)
    prev_bytes = sum(_meta(v).get("bytes", 0) for v in prev_files.values())
    new_bytes = sum(len(b) for b in payload.values())

    reasons = []
    if prev_count and len(payload) < prev_count * (1 - SHRINK_LIMIT):
        reasons.append(f"files {len(manifest)}<{prev_count}")
    if prev_bytes and new_bytes < prev_bytes * (1 - SHRINK_LIMIT):
        reasons.append(f"bytes {new_bytes}<{prev_bytes}")

    if reasons and not force:
        suspect = DEST / f"{target.stem}.suspect.quarantine"
        os.replace(tmp, suspect)
        _log(f"backup SUSPECT {suspect.name} | {', '.join(reasons)} | rotation skipped (use --force to proceed)")
        return suspect, 3

    if skipped:
        # Keep incomplete archives out of rotation so successive partial backups
        # cannot evict the last complete backup.
        inc = DEST / f"{target.stem}.incomplete.quarantine"
        os.replace(tmp, inc)
        _log(f"backup INCOMPLETE {inc.name} | unreadable entries ({len(skipped)}): "
             + ", ".join(skipped[:10]) + " | rotation skipped")
        return inc, 4

    removed, deleted = _removed_text_lines(prev, payload)
    if removed:
        _log("removed lines: " + "; ".join(f"{r} -{n}" for r, n in removed))
    if deleted:
        _log("removed files: " + ", ".join(deleted))
    if not verify(tmp):
        raise OSError("new backup did not verify")

    os.replace(tmp, target)
    zips = _good_zips()
    keep = _gfs_keep(zips)
    for old in zips:
        if old not in keep:
            old.unlink(missing_ok=True)
    _log(f"backup ok {target.name} | {len(manifest)} files | {new_bytes/1024/1024:.2f} MB | retained={len(keep)}")
    return target, 0


def _read_maintenance_state(state: Path, skipped: list[str]) -> dict[str, bytes]:
    # The watermark and queue form one recovery unit.
    import importlib.util
    name = f"{__package__}.backup_dedupe" if __package__ else "backup_dedupe"
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("session_dedupe.py"))
    sd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sd)
    sd.STATE, sd.BAK = state, Path(str(state) + ".bak")
    stem = "_system/obsidian_processed_sessions.json"
    try:
        with file_lock(state.with_suffix(".lock")):
            sd._load_work()
            data = {}
            for suffix in ("", ".bak", ".work.json"):
                source = Path(str(state) + suffix)
                if source.exists():
                    blob = source.read_bytes()
                    json.loads(blob.decode("utf-8"))
                    data[stem + suffix] = blob
            if data and stem not in data:
                raise OSError("maintenance state is missing its watermark")
            return data
    except (OSError, ValueError, sd.StateError) as exc:
        skipped.append(stem)
        _log(f"WARNING could not read maintenance state or queue ({type(exc).__name__}). Rotation skipped")
        return {}


def verify(zip_path: Path | None = None, *, allow_legacy: bool = False) -> bool:
    if zip_path is None:
        z = _last_good()
        if not z:
            print("ERROR: no backup archive found")
            return False
        zip_path = z
    with zipfile.ZipFile(zip_path) as z:
        entries = [n for n in z.namelist() if not n.endswith("/")]
        names = set(entries)
        if len(entries) != len(names) or any(
                "\\" in n or ":" in n or n.startswith("/") or ".." in n.split("/") for n in names):
            return False
        manifest_name = MANIFEST_NAME if MANIFEST_NAME in names else "manifest.json"
        man = json.loads(z.read(manifest_name).decode("utf-8"))
        if not isinstance(man, dict) or not _belongs_to_vault(man, allow_legacy=allow_legacy):
            print("FAIL: The archive could not be verified for the selected vault")
            return False
        if not isinstance(man.get("files"), dict):
            return False
        expected = set(man["files"])
        if not expected or any(n not in names for n in expected):
            return False
        bad = [rel for rel, meta in man["files"].items()
               if _sha_bytes(z.read(rel)) != _meta(meta)["sha256"]]
        extra = sorted(names - expected - {manifest_name})
        ok = not bad and not extra
        print(f"{'PASS' if ok else 'FAIL'} archive verification: {zip_path.name} | {len(expected)} files | "
              f"invalid={len(bad)} extra={len(extra)}")
        return ok


def _log(msg: str) -> None:
    log_path = DEST / "backup.log"
    from logging.handlers import RotatingFileHandler
    import logging
    import time
    for n in range(1, 4):
        old = Path(str(log_path) + f".{n}")
        if old.exists() and time.time() - old.stat().st_mtime > 30 * 86400:
            old.unlink()
    handler = RotatingFileHandler(log_path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
    try:
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        handler.emit(logging.LogRecord("vault-backup", logging.INFO, "", 0, msg[:65536], (), None))
    finally:
        handler.close()
    print(msg)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--list", action="store_true")
    ap.add_argument("--vault", type=Path)
    ap.add_argument("--zip", type=Path, help="Verify a specific archive with --verify")
    ap.add_argument("--force", action="store_true", help="Accept the shrinkage warning and proceed")
    a = ap.parse_args()
    if a.zip and not a.verify:
        ap.error("--zip requires --verify")
    try:
        configure(a.vault)
        if a.list:
            for p in _good_zips():
                print(f"{p.name}  {p.stat().st_size/1024/1024:.2f} MB  {dt.datetime.fromtimestamp(p.stat().st_mtime):%Y-%m-%d %H:%M}")
            return 0
        if a.verify:
            return 0 if verify(a.zip.expanduser() if a.zip else None, allow_legacy=bool(a.zip)) else 1
        target, code = backup(force=a.force)
        return code
    except Exception as e:
        try:
            prepare_destination()
            _log(f"backup FAIL {type(e).__name__}: {e}")
        except Exception:
            print(f"backup FAIL {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
