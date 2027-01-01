"""Manage the dedicated OS schedule for CM1B conversation archive maintenance.

Completely independent from local vault backups (cm1b-vault-*) and Google Drive
backups (cm1b-drive-*), with its own time and frequency (daily, twice_daily,
weekly, monthly) and multi-client archive source support.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from sqlite3 import Error as SQLiteError
import subprocess
import sys
from uuid import uuid4

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cm1b_install import maintenance
from cm1b_install.maintenance_providers import ProviderError
from cm1b_install.maintenance_scheduler import FREQUENCIES, owned_bytes, scheduler, write_bytes
from payload.scripts import vault_backup
from payload.scripts.osb_platform import file_lock, hermes_home


DESCRIPTION_PREFIX = "CM1B archive maintenance"


def _scope(vault: Path, state_root: Path | None = None) -> tuple[Path, str, Path]:
    vault = vault.expanduser().resolve()
    job_id = "cm1b-archive-" + vault_backup.vault_id(vault)[:24]
    root = (state_root if state_root is not None else maintenance._state_root()) / job_id
    if root.resolve() != root or root.is_relative_to(vault):
        raise ValueError("Archive schedule storage must be outside the vault and cannot be redirected")
    return vault, job_id, root


def _json(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=True, sort_keys=True) + "\n").encode()


def _validate_plan(plan, path: Path, vault: Path) -> dict | None:
    if plan is None:
        return None
    required = {"vault", "owner", "time", "argv"}
    optional = {"frequency", "weekday", "day", "description"}
    if not isinstance(plan, dict) or not (required <= set(plan) <= (required | optional)):
        raise ValueError("The saved archive maintenance schedule is invalid")
    if (plan["vault"] != str(vault) or not isinstance(plan["owner"], str)
            or re.fullmatch(r"[0-9a-f]{32}", plan["owner"]) is None):
        raise ValueError("The archive maintenance schedule belongs to another vault")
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
        raise ValueError("The archive maintenance command is invalid")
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
        raise ValueError("The archive maintenance transaction is invalid")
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
        raise ValueError("The archive maintenance schedule changed during scheduling")
    try:
        observed = scheduler("status", after, None, job_id)
        current = after if observed["registered"] or after is None else before
    except (ValueError, RuntimeError):
        observed = scheduler("status", before, None, job_id)
        current = before
    if recover:
        _commit(config, current)
    return current, observed


def report_path(vault: Path, *, state_root: Path | None = None) -> Path:
    """Return the human-readable last maintenance report path for this vault."""
    _, _, root = _scope(vault, state_root)
    return root / "last-report.md"


def _runtime() -> tuple[Path, Path]:
    executable = Path(sys.executable).absolute()
    if sys.platform == "win32" and executable.with_name("pythonw.exe").is_file():
        executable = executable.with_name("pythonw.exe")
    return executable, Path(__file__).resolve()


def _route(plan: dict) -> tuple[Path, Path]:
    return Path(plan["argv"][0]), Path(plan["argv"][3])


def refresh_runtime(vault: Path, *, state_root: Path | None = None) -> bool:
    """Retarget only the active Windows install's own enabled archive job."""
    if sys.platform != "win32":
        return False
    vault, job_id, root = _scope(vault, state_root)
    config = root / "schedule.json"
    if not config.is_file() or not vault.is_dir():
        return False
    runtime = _runtime()
    with file_lock(root / "schedule.lock", timeout=0.25):
        previous = _read_plan(config, vault)
        if _transition(config, vault):
            previous, _ = _observed(config, vault, job_id, recover=True)
        if not previous or _route(previous) == runtime:
            return False
        if not _same_install_upgrade(_route(previous), runtime):
            return False
        status = scheduler("status", previous, None, job_id)
        if not (status.get("registered") and status.get("active")):
            return False
        if status.get("running"):
            raise TimeoutError("Archive maintenance is in progress")
        updated = {**previous, "argv": list(previous["argv"])}
        updated["argv"][0], updated["argv"][3] = map(str, runtime)
        write_bytes(_receipt_path(config), _json({"before": previous, "after": updated}))
        try:
            scheduler("refresh", previous, updated, job_id)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            _observed(config, vault, job_id, recover=True)
            raise
        _commit(config, updated)
        return True


def _same_install_upgrade(old, new):
    from hashlib import sha256
    from cm1b_install.desktop.updates import version_key
    from tools.release_manifest import check_manifest

    slot = new[1].parents[2]
    versions = slot.parent
    base = versions.parent
    prior = old[1].parents[2] if len(old[1].parents) >= 3 else None
    if versions.name != "versions" or not prior or (prior != base and prior.parent != versions):
        return False
    for folder, route in ((prior, old), (slot, new)):
        if route != (folder / "runtime/pythonw.exe", folder / "app/cm1b_install/archive_schedule.py"):
            return False
        if any(path.resolve(strict=True) != path for path in route):
            return False
    launcher = owned_bytes(base / "CM1B.exe")
    if not launcher or launcher != owned_bytes(slot / "CM1B.exe"):
        return False
    current = check_manifest(slot / "app")
    previous = check_manifest(prior / "app")
    if current["name"] != previous["name"] or version_key(current["version"]) < version_key(previous["version"]):
        return False
    if prior != base and not re.fullmatch(re.escape(previous["version"]) + "-[0-9a-f]{16}", prior.name):
        return False
    return slot.name == current["version"] + "-" + sha256(launcher).hexdigest()[:16]


def _status(previous: dict | None, root: Path, platform_state: dict) -> dict:
    try:
        receipt = owned_bytes(root / "last-run.json")
        last_result = json.loads(receipt) if receipt else None
    except (OSError, ValueError):
        last_result = {"status": "unreadable"}
    report_file = root / "last-report.md"
    return {
        **platform_state,
        "different_runtime": bool(previous and platform_state.get("registered") and _route(previous) != _runtime()),
        "time": previous["time"] if previous else None,
        "frequency": (previous.get("frequency") or "daily") if previous else "daily",
        "weekday": (previous.get("weekday") or "Sun") if previous else "Sun",
        "day": int(previous.get("day") or 1) if previous else 1,
        "last_result": last_result,
        "report_path": str(report_file) if report_file.is_file() else None,
    }


def manage(
    vault: Path,
    operation: str,
    time: str | None = None,
    *,
    frequency: str = "daily",
    weekday: str = "Sun",
    day: int = 1,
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
            raise ValueError("Choose an existing vault before scheduling archive maintenance")
    config = root / "schedule.json"
    if preview or operation == "status":
        previous, platform_state = _observed(config, vault, job_id)
        status = _status(previous, root, platform_state)
        return {**status, "preview": preview, "proposed_time": time,
                "proposed_frequency": freq, "proposed_weekday": wd, "proposed_day": dom}
    if operation not in {"set", "remove"}:
        raise ValueError("Unknown archive maintenance schedule operation")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with file_lock(root / "schedule.lock"):
        previous, _ = _observed(config, vault, job_id, recover=True)
        updated = None
        if operation == "set":
            owner = previous["owner"] if previous else uuid4().hex
            executable, script = _runtime()
            updated = {
                "vault": str(vault),
                "time": time,
                "owner": owner,
                "frequency": freq,
                "description": DESCRIPTION_PREFIX,
                "argv": [str(executable), "-IB", "-Xutf8", str(script),
                         "--execute", str(config), owner],
            }
            if freq == "weekly":
                updated["weekday"] = wd
            if freq == "monthly":
                updated["day"] = dom
        write_bytes(_receipt_path(config), _json({"before": previous, "after": updated}))
        status = scheduler(operation, previous, updated, job_id)
        _commit(config, updated)
        return _status(updated, root, status)


def execute(config: Path, owner: str) -> int:
    if (not config.is_absolute() or config.resolve() != config or len(config.parts) < 5
            or tuple(part.casefold() for part in config.parts[-4:-2]) != ("cm1b", "maintenance")
            or config.name != "schedule.json" or not config.parent.is_dir()):
        raise ValueError("The scheduled archive maintenance configuration is invalid")
    root = config.parent
    with file_lock(root / "schedule.lock"):
        saved = owned_bytes(config)
        raw = json.loads(saved) if saved is not None else None
        if raw is None:
            raise ValueError("The archive maintenance request has no active vault binding")
        vault = Path(raw["vault"]).resolve()
        job_id = "cm1b-archive-" + vault_backup.vault_id(vault)[:24]
        if root.name != job_id or root.is_relative_to(vault):
            raise ValueError("The scheduled archive maintenance target changed")
        plan = _validate_plan(raw, config, vault)
        if plan["owner"] != owner:
            raise ValueError("The archive maintenance request has no active vault binding")
        started = datetime.now(timezone.utc).isoformat()
        loaded = maintenance.read_archive_full_config(vault, state_root=root.parent)
        if loaded is None:
            receipt = {
                "started_at": started,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "status": "skipped_unconfigured",
                "trigger": "scheduled",
                "exit_code": 0,
            }
            write_bytes(root / "last-run.json", _json(receipt))
            from cm1b_install.maintenance_history import record_run
            record_run(vault, "archive", receipt, trigger="scheduled", state_root=root.parent)
            return 0
        selection, report_profile, source_client = loaded
        source_clients = maintenance.read_archive_source_clients(vault, state_root=root.parent)
        window_days = maintenance.read_archive_window_days(vault, state_root=root.parent)
        try:
            from cm1b_install.archive_maintenance import run_configured_maintenance
            result = run_configured_maintenance(
                vault,
                selection,
                source_client=source_client,
                source_clients=source_clients,
                hermes_home_dir=hermes_home(),
                report_profile=report_profile,
                state_root=root.parent,
                window_days=window_days,
                receipt_path=root / "last-run.json",
                trigger="scheduled",
            )
            return 0 if result.get("status") in ("completed", "dry_run", "skipped_no_state_db", "skipped_no_sources") else 1
        except (OSError, RuntimeError, ValueError, ProviderError, SQLiteError) as error:
            receipt = {
                "started_at": started,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "status": "failed",
                "trigger": "scheduled",
                "error": type(error).__name__,
                "detail": str(error)[:240],
                "exit_code": 1,
            }
            write_bytes(root / "last-run.json", _json(receipt))
            from cm1b_install.maintenance_history import record_run
            record_run(vault, "archive", receipt, trigger="scheduled", state_root=root.parent)
            return 1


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
    setter = actions.add_parser("set")
    setter.add_argument("time", type=maintenance.parse_time)
    setter.add_argument("--frequency", choices=FREQUENCIES, default="daily")
    setter.add_argument("--weekday", default="Sun")
    setter.add_argument("--day", type=int, default=1)
    actions.add_parser("status")
    actions.add_parser("remove")
    args = parser.parse_args()
    try:
        result = manage(
            args.vault,
            args.operation,
            getattr(args, "time", None),
            frequency=getattr(args, "frequency", "daily"),
            weekday=getattr(args, "weekday", "Sun"),
            day=getattr(args, "day", 1),
            preview=args.dry_run,
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
