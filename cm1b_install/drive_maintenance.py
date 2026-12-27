"""Manage scheduled and on-demand verified Google Drive vault backups.

Completely separate from local vault backup and AI archive maintenance so users
can schedule cloud uploads on their own cadence (daily, twice daily, weekly,
or monthly) from the desktop Settings UI, terminal CLI, or via an AI agent.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4
from zipfile import BadZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cm1b_install import maintenance
from cm1b_install.maintenance_scheduler import FREQUENCIES, owned_bytes, scheduler, write_bytes
from payload.scripts import vault_backup, vault_drive_backup
from payload.scripts.osb_platform import file_lock


FOLDER_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,128}")
FOLDER_URL_RE = re.compile(r"(?:https?://)?drive\.google\.com/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]{8,128})(?:[/?#].*)?$", re.IGNORECASE)
DESCRIPTION_PREFIX = "CM1B Google Drive backup"


def normalize_folder_id(value: str | None) -> str:
    """Accept either a raw Google Drive folder ID or a pasted Drive folder URL."""
    text = (value or "").strip()
    match = FOLDER_URL_RE.match(text)
    if match:
        return match.group(1)
    return text


def _scope(vault: Path, state_root: Path | None = None) -> tuple[Path, str, Path]:
    vault = vault.expanduser().resolve()
    job_id = "cm1b-drive-" + vault_backup.vault_id(vault)[:24]
    root = (state_root if state_root is not None else maintenance._state_root()) / job_id
    if root.resolve() != root or root.is_relative_to(vault):
        raise ValueError("Drive backup storage must be outside the vault and cannot be redirected")
    return vault, job_id, root


def config_path(vault: Path, *, state_root: Path | None = None) -> Path:
    _, _, root = _scope(vault, state_root)
    return root / "drive-config.json"


def _json(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=True, sort_keys=True) + "\n").encode()


def read_drive_config(vault: Path, *, state_root: Path | None = None) -> dict | None:
    raw = owned_bytes(config_path(vault, state_root=state_root))
    if not raw or len(raw) > 4096:
        return None
    try:
        data = json.loads(raw)
        if (isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1
                and set(data) == {"version", "folder_id", "token_file", "keep"}
                and isinstance(data["folder_id"], str) and FOLDER_ID_RE.fullmatch(data["folder_id"])
                and isinstance(data["token_file"], str) and data["token_file"]
                and type(data["keep"]) is int and 1 <= data["keep"] <= 100):
            return data
    except (ValueError, TypeError):
        return None
    return None


def save_drive_config(
    vault: Path,
    folder_id: str,
    token_file: str | Path,
    *,
    keep: int = vault_drive_backup.KEEP,
    state_root: Path | None = None,
    preview: bool = False,
) -> dict:
    folder_id = normalize_folder_id(folder_id)
    if not FOLDER_ID_RE.fullmatch(folder_id):
        raise ValueError("Enter a valid Google Drive folder ID or Drive folder URL.")
    token_text = str(token_file or "").strip()
    if not token_text:
        raise ValueError("Choose the Google Drive OAuth token JSON file.")
    token = Path(token_text).expanduser().resolve()
    if not preview and not token.is_file():
        raise ValueError("The Google Drive OAuth token JSON file does not exist.")
    try:
        keep_int = int(keep)
    except (TypeError, ValueError) as exc:
        raise ValueError("Keep copies must be a number between 1 and 100.") from exc
    if not 1 <= keep_int <= 100:
        raise ValueError("Keep copies must be a number between 1 and 100.")
    data = {"version": 1, "folder_id": folder_id, "token_file": str(token), "keep": keep_int}
    if preview:
        return {**data, "preview": True}
    path = config_path(vault, state_root=state_root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with file_lock(path.parent / "drive-config.lock"):
        write_bytes(path, _json(data))
    return data


def _validate_plan(plan, path: Path, vault: Path) -> dict | None:
    if plan is None:
        return None
    required = {"vault", "owner", "time", "argv"}
    optional = {"frequency", "weekday", "day", "description"}
    if not isinstance(plan, dict) or not (required <= set(plan) <= (required | optional)):
        raise ValueError("The saved Drive backup schedule is invalid")
    if (plan["vault"] != str(vault) or not isinstance(plan["owner"], str)
            or re.fullmatch(r"[0-9a-f]{32}", plan["owner"]) is None):
        raise ValueError("The Drive backup schedule belongs to another vault")
    maintenance.parse_time(plan["time"])
    if "frequency" in plan:
        maintenance.parse_frequency(plan["frequency"])
    if "weekday" in plan:
        maintenance.parse_weekday(plan["weekday"])
    if "day" in plan:
        maintenance.parse_day(plan["day"])
    args = plan["argv"]
    if (not isinstance(args, list) or len(args) != 7 or not all(isinstance(item, str) for item in args)
            or not Path(args[0]).is_absolute() or not Path(args[3]).is_absolute()
            or args[1:3] != ["-IB", "-Xutf8"] or args[4:] != ["--execute", str(path), plan["owner"]]):
        raise ValueError("The Drive backup command is invalid")
    return plan


def _read_plan(path: Path, vault: Path) -> dict | None:
    raw = owned_bytes(path)
    return _validate_plan(json.loads(raw), path, vault) if raw is not None else None


def _receipt_path(config: Path) -> Path:
    return config.with_name("schedule.pending.json")


def _transition(config: Path, vault: Path):
    raw = owned_bytes(_receipt_path(config))
    if raw is None:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"before", "after"}:
        raise ValueError("The Drive backup transaction is invalid")
    return tuple(_validate_plan(data[key], config, vault) for key in ("before", "after"))


def _commit(config: Path, plan):
    if plan is None:
        config.unlink(missing_ok=True)
    else:
        write_bytes(config, _json(plan))
    _receipt_path(config).unlink(missing_ok=True)


def _observed(config: Path, vault: Path, job_id: str, *, recover=False):
    saved = _read_plan(config, vault)
    transition = _transition(config, vault)
    if transition is None:
        return saved, scheduler("status", saved, None, job_id)
    before, after = transition
    if saved not in (before, after):
        raise ValueError("The Drive backup schedule changed during scheduling")
    try:
        observed = scheduler("status", after, None, job_id)
        current = after if observed["registered"] or after is None else before
    except (ValueError, RuntimeError):
        observed = scheduler("status", before, None, job_id)
        current = before
    if recover:
        _commit(config, current)
    return current, observed


def _status(previous: dict | None, vault: Path, root: Path, platform_state: dict) -> dict:
    try:
        receipt = owned_bytes(root / "last-run.json")
        last_result = json.loads(receipt) if receipt else None
    except (OSError, ValueError):
        last_result = {"status": "unreadable"}
    cfg = read_drive_config(vault, state_root=root.parent)
    return {
        **platform_state,
        "time": previous["time"] if previous else None,
        "frequency": (previous.get("frequency") or "weekly") if previous else "weekly",
        "weekday": (previous.get("weekday") or "Sun") if previous else "Sun",
        "day": int(previous.get("day") or 1) if previous else 1,
        "drive_config": cfg,
        "last_result": last_result,
    }


def manage(
    vault: Path,
    operation: str,
    time: str | None = None,
    *,
    frequency: str = "weekly",
    weekday: str = "Sun",
    day: int = 1,
    folder_id: str | None = None,
    token_file: str | Path | None = None,
    keep: int | None = None,
    preview: bool = False,
    state_root: Path | None = None,
) -> dict:
    vault, job_id, root = _scope(vault, state_root)
    freq = maintenance.parse_frequency(frequency)
    wd = maintenance.parse_weekday(weekday)
    dom = maintenance.parse_day(day)
    if operation == "set":
        maintenance.parse_time(time)
        if not vault.is_dir() and not preview:
            raise ValueError("Choose an existing vault before scheduling Google Drive backups")
        if folder_id is not None or token_file is not None:
            existing = read_drive_config(vault, state_root=state_root) or {}
            save_drive_config(
                vault,
                folder_id if folder_id is not None else existing.get("folder_id", ""),
                token_file if token_file is not None else existing.get("token_file", ""),
                keep=keep if keep is not None else existing.get("keep", vault_drive_backup.KEEP),
                state_root=state_root,
                preview=preview,
            )
        elif not preview and read_drive_config(vault, state_root=state_root) is None:
            raise ValueError("Set the Google Drive folder ID and OAuth token file before scheduling.")
    config = root / "schedule.json"
    if preview or operation == "status":
        previous, platform_state = _observed(config, vault, job_id)
        status = _status(previous, vault, root, platform_state)
        return {**status, "preview": preview, "proposed_time": time,
                "proposed_frequency": freq, "proposed_weekday": wd, "proposed_day": dom}
    if operation not in {"set", "remove"}:
        raise ValueError("Unknown Google Drive backup operation")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with file_lock(root / "schedule.lock"):
        previous, _ = _observed(config, vault, job_id, recover=True)
        updated = None
        if operation == "set":
            owner = previous["owner"] if previous else uuid4().hex
            executable = Path(sys.executable).absolute()
            if sys.platform == "win32" and executable.with_name("pythonw.exe").is_file():
                executable = executable.with_name("pythonw.exe")
            updated = {
                "vault": str(vault),
                "time": time,
                "owner": owner,
                "frequency": freq,
                "description": DESCRIPTION_PREFIX,
                "argv": [str(executable), "-IB", "-Xutf8", str(Path(__file__).resolve()),
                         "--execute", str(config), owner],
            }
            if freq == "weekly":
                updated["weekday"] = wd
            if freq == "monthly":
                updated["day"] = dom
        write_bytes(_receipt_path(config), _json({"before": previous, "after": updated}))
        status = scheduler(operation, previous, updated, job_id)
        _commit(config, updated)
        return _status(updated, vault, root, status)


def _archive_is_fresh(vault: Path, archive: Path | None) -> bool:
    """Use the backup's actual inclusion rules. Mtimes miss deletions and restored files."""
    if archive is None or archive.is_symlink() or not archive.is_file():
        return False
    manifest = vault_backup._manifest_of(archive)
    if not manifest or not vault_backup._belongs_to_vault(manifest):
        return False
    expected = manifest.get("files")
    if not isinstance(expected, dict) or not expected:
        return False
    paths = vault_backup._files()
    if len(paths) != len(expected):
        return False
    for path in paths:
        meta = expected.get(path.relative_to(vault).as_posix())
        if not isinstance(meta, dict) or path.stat().st_size != meta.get("bytes"):
            return False
        if vault_backup._sha_bytes(path.read_bytes()) != meta.get("sha256"):
            return False
    return True


def run_now(vault: Path, *, dry_run: bool = False, state_root: Path | None = None,
            trigger: str = "manual") -> dict:
    """Verify a fresh local vault archive and upload it to the configured private Google Drive folder."""
    vault, _, root = _scope(vault, state_root)
    cfg = read_drive_config(vault, state_root=state_root)
    if cfg is None:
        raise ValueError("Google Drive backup is not configured for this vault.")
    started = datetime.now(timezone.utc).isoformat()
    receipt: dict = {"started_at": started, "folder_id": cfg["folder_id"], "dry_run": dry_run, "trigger": trigger}
    try:
        destination = maintenance.backup_folder(vault, state_root=state_root)
        with maintenance.backup_scope(vault, destination), redirect_stdout(StringIO()):
            archive = vault_backup._last_good()
            fresh = bool(archive is not None and _archive_is_fresh(vault, archive) and vault_backup.verify(archive))
            if dry_run:
                # P1: Never create a real local backup archive during dry_run!
                planned_name = archive.name if archive is not None else f"vault-{datetime.now().strftime('%Y-%m-%d')}-preview.zip"
                receipt.update(
                    status="dry_run",
                    exit_code=0,
                    archive=planned_name,
                    bytes=archive.stat().st_size if (archive is not None and archive.is_file()) else 0,
                    snapshot_fresh=fresh,
                    would_create_fresh_backup=not fresh,
                    snapshot_created_at=(
                        datetime.fromtimestamp(archive.stat().st_mtime, tz=timezone.utc).isoformat()
                        if (archive is not None and archive.is_file()) else ""
                    ),
                )
                receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
                return receipt

            if not fresh:
                archive, code = vault_backup.backup(include_profile_state=False)
                if code != 0 or not _archive_is_fresh(vault, archive):
                    raise RuntimeError("Local backup could not be verified before Drive upload")
        size = archive.stat().st_size
        receipt["archive"] = archive.name
        receipt["bytes"] = size
        receipt["snapshot_created_at"] = datetime.fromtimestamp(archive.stat().st_mtime, tz=timezone.utc).isoformat()
        receipt["snapshot_fresh"] = True
        identity = vault_backup.vault_id(vault)
        checksum = vault_drive_backup.md5(archive)
        svc = vault_drive_backup.drive(Path(cfg["token_file"]))
        folder = svc.files().get(fileId=cfg["folder_id"], fields="id,mimeType,trashed,ownedByMe").execute()
        if (folder.get("id") != cfg["folder_id"] or folder.get("trashed") is not False
                or folder.get("mimeType") != vault_drive_backup.FOLDER_MIME
                or folder.get("ownedByMe") is not True):
            raise vault_drive_backup.VerificationError("Choose a valid Drive folder you own")
        vault_drive_backup.check_private(svc, cfg["folder_id"], "Folder")
        escaped = archive.name.replace("\\", "\\\\").replace("'", "\\'")
        existing_q = f"{vault_drive_backup.backup_query(cfg['folder_id'], identity)} and name = '{escaped}'"
        matches = svc.files().list(q=existing_q, fields="incompleteSearch,files(id)").execute()
        if matches.get("incompleteSearch"):
            raise vault_drive_backup.VerificationError("The Drive backup list is incomplete")
        existing = matches.get("files", [])
        if existing:
            file_id = existing[0]["id"]
            vault_drive_backup.verify_remote(svc, file_id, cfg["folder_id"], size, checksum)
            already_uploaded = True
        else:
            file_id = vault_drive_backup.upload(svc, cfg["folder_id"], identity, archive, size, checksum)
            already_uploaded = False
        rotated = vault_drive_backup.rotate(svc, cfg["folder_id"], identity, int(cfg["keep"]))
        receipt.update(
            status="verified", file_id=file_id, rotated=rotated,
            reused_existing=already_uploaded, exit_code=0,
        )
    except (OSError, RuntimeError, ValueError, BadZipFile, SystemExit,
            vault_drive_backup.VerificationError, vault_drive_backup.CleanupError) as error:
        receipt.update(status="failed", error=type(error).__name__, detail=str(error)[:240], exit_code=1)
    except Exception as error:
        receipt.update(status="failed", error=type(error).__name__, detail=str(error)[:240], exit_code=1)
    receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
    if not dry_run:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_bytes(root / "last-run.json", _json(receipt))
        from cm1b_install.maintenance_history import record_run
        record_run(vault, "drive_backup", receipt, trigger=trigger, state_root=root.parent)
    return receipt


def execute(config: Path, owner: str) -> int:
    if (not config.is_absolute() or config.resolve() != config or len(config.parts) < 5
            or tuple(part.casefold() for part in config.parts[-4:-2]) != ("cm1b", "maintenance")
            or config.name != "schedule.json" or not config.parent.is_dir()):
        raise ValueError("The scheduled Drive backup configuration is invalid")
    root = config.parent
    with file_lock(root / "schedule.lock"):
        saved = owned_bytes(config)
        raw = json.loads(saved) if saved is not None else None
        if raw is None:
            raise ValueError("The Drive backup request has no active vault binding")
        vault = Path(raw["vault"]).resolve()
        job_id = "cm1b-drive-" + vault_backup.vault_id(vault)[:24]
        if root.name != job_id or root.is_relative_to(vault):
            raise ValueError("The scheduled Drive backup target changed")
        plan = _validate_plan(raw, config, vault)
        if plan["owner"] != owner:
            raise ValueError("The Drive backup request has no active vault binding")
        receipt = run_now(vault, state_root=root.parent, trigger="scheduled")
        return int(receipt.get("exit_code", 1))


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--execute":
        try:
            return execute(Path(sys.argv[2]), sys.argv[3])
        except (OSError, RuntimeError, ValueError, KeyError):
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    actions = parser.add_subparsers(dest="operation", required=True)

    cfg = actions.add_parser("config")
    cfg.add_argument("--folder-id", required=True)
    cfg.add_argument("--token-file", type=Path, required=True)
    cfg.add_argument("--keep", type=int, default=vault_drive_backup.KEEP)

    setter = actions.add_parser("set")
    setter.add_argument("time", type=maintenance.parse_time)
    setter.add_argument("--frequency", choices=FREQUENCIES, default="weekly")
    setter.add_argument("--weekday", default="Sun")
    setter.add_argument("--day", type=int, default=1)
    setter.add_argument("--folder-id", default=None)
    setter.add_argument("--token-file", type=Path, default=None)
    setter.add_argument("--keep", type=int, default=None)

    actions.add_parser("status")
    actions.add_parser("run-now")
    actions.add_parser("remove")
    args = parser.parse_args()
    try:
        if args.operation == "config":
            result = save_drive_config(args.vault, args.folder_id, args.token_file,
                                       keep=args.keep, preview=args.dry_run)
        elif args.operation == "run-now":
            result = run_now(args.vault, dry_run=args.dry_run)
        else:
            result = manage(
                args.vault,
                args.operation,
                getattr(args, "time", None),
                frequency=getattr(args, "frequency", "weekly"),
                weekday=getattr(args, "weekday", "Sun"),
                day=getattr(args, "day", 1),
                folder_id=getattr(args, "folder_id", None),
                token_file=getattr(args, "token_file", None),
                keep=getattr(args, "keep", None),
                preview=args.dry_run,
            )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result.get("exit_code", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
