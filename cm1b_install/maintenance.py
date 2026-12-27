"""Manage a verified daily local vault backup independently of the MCP client."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
import re
from sqlite3 import Error as SQLiteError
import subprocess
import sys
from threading import Lock
from uuid import uuid4
from zipfile import BadZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cm1b_install.maintenance_scheduler import FREQUENCIES, WEEKDAYS, owned_bytes, scheduler, write_bytes
from cm1b_install.maintenance_providers import ProviderError, ProviderSelection
from payload.scripts import vault_backup
from payload.scripts.osb_platform import file_lock, hermes_home
from payload.scripts.review_queue import Queue
from cm1b_install.guarded_review import GuardedReview

INDIVIDUAL_SOURCE_CLIENTS = ("hermes", "openclaw", "codex", "claude-code", "antigravity", "opencode")
SOURCE_CLIENTS = (*INDIVIDUAL_SOURCE_CLIENTS, "all")
DEFAULT_WINDOW_DAYS = 14
MAX_WINDOW_DAYS = 3650
WINDOW_DAY_CHOICES = (7, 14, 30, 60, 90, 180, 365, 0)
SOURCE_LABELS = {
    "hermes": "Hermes",
    "openclaw": "OpenClaw",
    "codex": "Codex",
    "claude-code": "Claude Code",
    "antigravity": "Antigravity",
    "opencode": "OpenCode",
    "all": "All detected clients",
}


def parse_frequency(value: str | None) -> str:
    text = (value or "daily").strip().lower()
    if text not in FREQUENCIES:
        raise ValueError(f"Choose a supported frequency: {', '.join(FREQUENCIES)}")
    return text


def parse_weekday(value: str | None) -> str:
    text = (value or "Sun").strip()
    matched = next((day for day in WEEKDAYS if day.casefold() == text.casefold()), None)
    if matched is None:
        raise ValueError(f"Choose a weekday: {', '.join(WEEKDAYS)}")
    return matched


def parse_day(value: int | str | None) -> int:
    if value is None or value == "":
        return 1
    try:
        day = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Choose a day of month between 1 and 28") from exc
    if not 1 <= day <= 28:
        raise ValueError("Choose a day of month between 1 and 28")
    return day


def normalize_source_client(value: str | None) -> str:
    text = (value or "hermes").strip().lower()
    if text not in SOURCE_CLIENTS:
        raise ValueError(f"Choose a supported archive source: {', '.join(SOURCE_CLIENTS)}")
    return text


def normalize_source_clients(
    value: str | list[str] | tuple[str, ...] | None,
    *,
    fallback: str | None = "hermes",
) -> tuple[str, ...]:
    """Normalize a single source, 'all', comma-separated string, or iterable into individual harness keys."""
    if value is None:
        if fallback is None:
            raise ValueError("Select at least one conversation source to include in maintenance.")
        value = fallback
    if isinstance(value, str):
        raw_items = [part.strip().lower() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple, set)):
        raw_items = [str(part).strip().lower() for part in value if str(part).strip()]
    else:
        raise ValueError("Select at least one conversation source to include in maintenance.")
    if not raw_items:
        raise ValueError("Select at least one conversation source to include in maintenance.")
    expanded: list[str] = []
    for item in raw_items:
        if item == "all":
            expanded.extend(INDIVIDUAL_SOURCE_CLIENTS)
        elif item in INDIVIDUAL_SOURCE_CLIENTS:
            expanded.append(item)
        else:
            raise ValueError(f"Choose supported archive sources: {', '.join(SOURCE_CLIENTS)}")
    ordered = tuple(key for key in INDIVIDUAL_SOURCE_CLIENTS if key in set(expanded))
    if not ordered:
        raise ValueError("Select at least one conversation source to include in maintenance.")
    return ordered


def legacy_source_client(sources: tuple[str, ...] | list[str]) -> str:
    """Derive backward-compatible single source_client string from an explicit source list."""
    normalized = normalize_source_clients(tuple(sources), fallback=None)
    return normalized[0] if len(normalized) == 1 else "all"


def openclaw_profiles(home: Path | None = None) -> list[tuple[str, Path]]:
    """Discover all OpenClaw profile state directories (~/.openclaw, ~/.openclaw-*, OPENCLAW_STATE_DIR/HOME)."""
    allow_env = home is None
    base = (home or Path.home()).expanduser().resolve()
    candidates: list[tuple[str, Path]] = []
    scan_homes: list[Path] = []
    if allow_env:
        raw_state = os.environ.get("OPENCLAW_STATE_DIR", "").strip()
        if raw_state:
            p = Path(raw_state).expanduser()
            label = p.name.removeprefix(".openclaw-") if p.name.startswith(".openclaw-") else "default"
            candidates.append((label or "default", p))
        raw_home = os.environ.get("OPENCLAW_HOME", "").strip()
        if raw_home:
            p = Path(raw_home).expanduser()
            if (p / "agents").is_dir() or (p / "openclaw.json").is_file():
                label = p.name.removeprefix(".openclaw-") if p.name.startswith(".openclaw-") else "default"
                candidates.append((label or "default", p))
            scan_homes.append(p)
    scan_homes.append(base)
    for root_home in scan_homes:
        candidates.append(("default", root_home / ".openclaw"))
        try:
            for child in sorted(root_home.iterdir(), key=lambda p: p.name.casefold()):
                if child.is_dir() and child.name.startswith(".openclaw-"):
                    suffix = child.name[len(".openclaw-"):]
                    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", suffix):
                        candidates.append((suffix, child))
        except OSError:
            pass
    seen: set[Path] = set()
    found: list[tuple[str, Path]] = []
    for label, path in candidates:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        found.append((label, resolved))
    return found


def detect_archive_sources(
    *, home: Path | None = None, hermes_home_dir: Path | None = None
) -> dict[str, dict]:
    """Fast read-only detection of readable conversation stores for every supported harness."""
    allow_env = home is None
    base = (home or Path.home()).expanduser().resolve()
    hh = (hermes_home_dir or hermes_home()).expanduser().resolve()
    h_profiles = all_hermes_profiles(hh)
    oc_profiles = [
        (lbl, p) for lbl, p in openclaw_profiles(home)
        if (p / "agents").is_dir() or (p / "openclaw.json").is_file()
    ]
    codex_root = (Path(os.environ["CODEX_HOME"]) if (allow_env and os.environ.get("CODEX_HOME")) else (base / ".codex")).expanduser()
    claude_root = (Path(os.environ["CLAUDE_CONFIG_DIR"]) if (allow_env and os.environ.get("CLAUDE_CONFIG_DIR")) else (base / ".claude")).expanduser()
    agy_root = base / ".gemini/antigravity-cli/brain"
    opencode_roots = [base / ".local/share/opencode"]
    if allow_env and os.environ.get("XDG_DATA_HOME"):
        opencode_roots.insert(0, Path(os.environ["XDG_DATA_HOME"]) / "opencode")
    if allow_env and os.environ.get("LOCALAPPDATA"):
        opencode_roots.append(Path(os.environ["LOCALAPPDATA"]) / "opencode")
    opencode_found = any(
        (dr.expanduser() / "opencode.db").is_file() or (dr.expanduser() / "storage/message").is_dir()
        for dr in opencode_roots
    )
    return {
        "hermes": {"detected": bool(h_profiles), "profiles": len(h_profiles)},
        "openclaw": {"detected": bool(oc_profiles), "profiles": len(oc_profiles)},
        "codex": {"detected": (codex_root / "sessions").is_dir(), "profiles": 0},
        "claude-code": {"detected": (claude_root / "projects").is_dir(), "profiles": 0},
        "antigravity": {"detected": agy_root.is_dir(), "profiles": 0},
        "opencode": {"detected": opencode_found, "profiles": 0},
    }


def parse_window_days(value: int | str | None) -> int:
    """Validate lookback window in days: 0 means all history, or 1..3650 days."""
    if value is None or value == "":
        return DEFAULT_WINDOW_DAYS
    if isinstance(value, bool):
        raise ValueError("Choose a lookback window between 1 and 3650 days, or 0 for all history.")
    if isinstance(value, str):
        lowered = value.strip().casefold()
        if lowered in ("0", "all", "all history", "unlimited", "tum gecmis", "tüm geçmiş", "sinirsiz", "sınırsız"):
            return 0
        digits = lowered.split()[0] if lowered else ""
        try:
            days = int(digits)
        except ValueError as exc:
            raise ValueError("Choose a lookback window between 1 and 3650 days, or 0 for all history.") from exc
    else:
        try:
            days = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("Choose a lookback window between 1 and 3650 days, or 0 for all history.") from exc
    if days == 0 or 1 <= days <= MAX_WINDOW_DAYS:
        return days
    raise ValueError("Choose a lookback window between 1 and 3650 days, or 0 for all history.")


def _state_root() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        override = Path(os.environ.get("XDG_STATE_HOME", ""))
        base = override if override.is_absolute() else Path.home() / ".local/state"
    return base.expanduser().resolve() / "CM1B/maintenance"


def parse_time(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) is None:
        raise ValueError("Use a local time in HH:MM format")
    return value


def _scope(vault: Path, state_root: Path | None = None) -> tuple[Path, str, Path]:
    vault = vault.expanduser().resolve()
    job_id = "cm1b-vault-" + vault_backup.vault_id(vault)[:24]
    root = (state_root if state_root is not None else _state_root()) / job_id
    if root.resolve() != root or root.is_relative_to(vault):
        raise ValueError("Schedule storage must be outside the vault and cannot be redirected")
    return vault, job_id, root


_backup_lock = Lock()


@contextmanager
def backup_scope(vault, destination):
    """Serialize the legacy script's module-scoped settings across Desktop jobs."""
    with _backup_lock:
        previous = {k: getattr(vault_backup, k, None) for k in ("VAULT", "DEST", "PROFILE_STATE")}
        vault_backup.VAULT, vault_backup.DEST, vault_backup.PROFILE_STATE = vault, destination, None
        try:
            yield
        finally:
            for key, value in previous.items():
                setattr(vault_backup, key, value)


def backup_folder(vault: Path, *, state_root: Path | None = None) -> Path:
    """Return the verified archive location without creating a directory or a task."""
    vault, _, root = _scope(vault, state_root)
    return vault_backup.backup_destination(vault, root / "archives")


def archive_model_path(vault: Path, *, state_root: Path | None = None) -> Path:
    """Return the vault-scoped portable archive model preference path."""
    _, _, root = _scope(vault, state_root)
    return root / "archive-model.json"


def archive_receipt_path(vault: Path, *, state_root: Path | None = None) -> Path:
    """Return the vault-scoped portable archive maintenance receipt path."""
    _, _, root = _scope(vault, state_root)
    return root / "archive-last-run.json"


def hermes_profiles(home: Path | None = None) -> tuple[str, ...]:
    """Return available Hermes report profiles: default plus any named profiles."""
    base = (home or hermes_home()).expanduser().resolve()
    names: list[str] = ["default"]
    profiles_dir = base / "profiles"
    if profiles_dir.is_dir():
        for child in sorted(profiles_dir.iterdir(), key=lambda p: p.name.casefold()):
            if (child.is_dir() and not child.name.startswith(".")
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", child.name)
                    and ((child / "config.yaml").is_file() or (child / "state.db").is_file())):
                names.append(child.name)
    return tuple(names)


def normalize_hermes_profile(value: str | None) -> str:
    """Validate and normalize a Hermes report profile name ('default' or '<name>')."""
    text = (value or "").strip()
    if not text or text in ("default", "all"):
        return "default"
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", text) is None:
        raise ValueError("Choose a valid Hermes profile name.")
    return text


def all_hermes_profiles(home: Path | None = None) -> list[Path]:
    """Return every Hermes profile directory (default + profiles/*) that has a state.db."""
    base = (home or hermes_home()).expanduser().resolve()
    candidates = [base]
    for name in hermes_profiles(base):
        if name != "default":
            candidates.append(base / "profiles" / name)
    return [path for path in candidates if (path / "state.db").is_file()]


def resolve_hermes_profiles(selector: str | None, home: Path | None = None) -> list[Path]:
    """Resolve an explicit selector ('all', 'default', or '<name>') to profile directories."""
    base = (home or hermes_home()).expanduser().resolve()
    raw = (selector or "").strip()
    if raw == "all":
        return all_hermes_profiles(base)
    chosen = normalize_hermes_profile(raw)
    if chosen == "default":
        return [base]
    target = (base / "profiles" / chosen).resolve()
    if not target.is_relative_to(base / "profiles"):
        raise ValueError("Choose a valid Hermes profile name.")
    return [target]


def read_archive_full_config(
    vault: Path, *, state_root: Path | None = None
) -> tuple[ProviderSelection, str, str] | None:
    """Load saved archive model selection, Hermes report profile, and conversation source client."""
    raw = owned_bytes(archive_model_path(vault, state_root=state_root))
    if not raw or len(raw) > 4096:
        return None
    try:
        data = json.loads(raw)
        allowed = {"version", "provider", "model", "effort", "base_url", "key_env"}
        optional = {"hermes_profile", "source_client", "source_clients", "window_days"}
        if (isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1
                and allowed <= set(data) <= (allowed | optional)):
            selection = ProviderSelection(data["provider"], data["model"], data["effort"],
                                          data["base_url"], data["key_env"]).checked()
            profile_name = normalize_hermes_profile(data.get("hermes_profile"))
            if "source_clients" in data:
                chosen = normalize_source_clients(data.get("source_clients"), fallback=None)
                source_client = legacy_source_client(chosen)
            else:
                source_client = normalize_source_client(data.get("source_client"))
            if "window_days" in data:
                parse_window_days(data.get("window_days"))
            return selection, profile_name, source_client
    except (ValueError, TypeError, ProviderError):
        return None
    return None


def read_archive_source_clients(vault: Path, *, state_root: Path | None = None) -> tuple[str, ...]:
    """Return the exact ordered tuple of selected conversation sources for this vault."""
    raw = owned_bytes(archive_model_path(vault, state_root=state_root))
    if not raw or len(raw) > 4096:
        return ("hermes",)
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            if "source_clients" in data:
                return normalize_source_clients(data.get("source_clients"), fallback=None)
            if "source_client" in data:
                return normalize_source_clients(data.get("source_client"))
    except (ValueError, TypeError):
        return ("hermes",)
    return ("hermes",)


def read_archive_window_days(vault: Path, *, state_root: Path | None = None) -> int:
    """Return configured archive lookback window in days (0 = all history, default 14)."""
    raw = owned_bytes(archive_model_path(vault, state_root=state_root))
    if not raw or len(raw) > 4096:
        return DEFAULT_WINDOW_DAYS
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "window_days" in data:
            return parse_window_days(data.get("window_days"))
    except (ValueError, TypeError):
        return DEFAULT_WINDOW_DAYS
    return DEFAULT_WINDOW_DAYS


def read_archive_config(vault: Path, *, state_root: Path | None = None) -> tuple[ProviderSelection, str] | None:
    """Load the saved portable archive model selection and Hermes profile selector."""
    loaded = read_archive_full_config(vault, state_root=state_root)
    return (loaded[0], loaded[1]) if loaded is not None else None


def read_archive_model(vault: Path, *, state_root: Path | None = None) -> ProviderSelection | None:
    """Load the saved portable archive model selection for this vault, if any."""
    loaded = read_archive_config(vault, state_root=state_root)
    return loaded[0] if loaded is not None else None

def _read_plan(path: Path, vault: Path) -> dict | None:
    raw = owned_bytes(path)
    return _validate_plan(json.loads(raw), path, vault) if raw is not None else None


def _validate_plan(plan, path: Path, vault: Path) -> dict | None:
    if plan is None:
        return None
    required = {"vault", "owner", "time", "argv"}
    optional = {"frequency", "weekday", "day", "description"}
    if not isinstance(plan, dict) or not (required <= set(plan) <= (required | optional)):
        raise ValueError("The saved daily backup configuration is invalid")
    if (plan["vault"] != str(vault) or not isinstance(plan["owner"], str)
            or re.fullmatch(r"[0-9a-f]{32}", plan["owner"]) is None):
        raise ValueError("The daily backup configuration belongs to another vault")
    parse_time(plan["time"])
    if "frequency" in plan:
        parse_frequency(plan["frequency"])
    if "weekday" in plan:
        parse_weekday(plan["weekday"])
    if "day" in plan:
        parse_day(plan["day"])
    args = plan["argv"]
    if (not isinstance(args, list) or len(args) != 7 or not all(isinstance(item, str) for item in args)
            or not Path(args[0]).is_absolute() or not Path(args[3]).is_absolute()
            or args[1:3] != ["-IB", "-Xutf8"] or args[4:] != ["--execute", str(path), plan["owner"]]):
        raise ValueError("The daily backup command is invalid")
    return plan


def _json(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=True, sort_keys=True) + "\n").encode()


def _status(previous: dict | None, root: Path, platform_state: dict) -> dict:
    try:
        receipt = owned_bytes(root / "last-run.json")
        last_result = json.loads(receipt) if receipt else None
    except (OSError, ValueError):
        last_result = {"status": "unreadable"}
    return {
        **platform_state,
        "time": previous["time"] if previous else None,
        "frequency": (previous.get("frequency") or "daily") if previous else "daily",
        "weekday": (previous.get("weekday") or "Sun") if previous else "Sun",
        "day": int(previous.get("day") or 1) if previous else 1,
        "last_result": last_result,
    }


def _receipt_path(config: Path) -> Path:
    return config.with_name("schedule.pending.json")


def _transition(config: Path, vault: Path):
    raw = owned_bytes(_receipt_path(config))
    if raw is None:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"before", "after"}:
        raise ValueError("The daily backup transaction is invalid")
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
        raise ValueError("The daily backup configuration changed during scheduling")
    try:
        observed = scheduler("status", after, None, job_id)
        current = after if observed["registered"] or after is None else before
    except (ValueError, RuntimeError):
        observed = scheduler("status", before, None, job_id)
        current = before
    if recover:
        _commit(config, current)
    return current, observed


def manage(
    vault: Path,
    operation: str,
    time: str | None = None,
    *,
    frequency: str = "daily",
    weekday: str = "Sun",
    day: int = 1,
    preview: bool = False,
) -> dict:
    vault, job_id, root = _scope(vault)
    freq = parse_frequency(frequency)
    wd = parse_weekday(weekday)
    dom = parse_day(day)
    if operation == "set":
        parse_time(time)
        if not vault.is_dir() and not preview:
            raise ValueError("Choose an existing vault before scheduling a backup")
    config = root / "schedule.json"
    if preview or operation == "status":
        previous, platform_state = _observed(config, vault, job_id)
        status = _status(previous, root, platform_state)
        return {**status, "preview": preview, "proposed_time": time,
                "proposed_frequency": freq, "proposed_weekday": wd, "proposed_day": dom}
    if operation not in {"set", "remove"}:
        raise ValueError("Unknown daily backup operation")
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
                "argv": [str(executable), "-IB", "-Xutf8", str(Path(__file__).resolve()),
                         "--execute", str(config), owner],
            }
            if freq != "daily":
                updated["frequency"] = freq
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
        raise ValueError("The scheduled backup configuration is invalid")
    root = config.parent
    with file_lock(root / "schedule.lock"):
        saved = owned_bytes(config)
        if saved is None:
            pending = owned_bytes(_receipt_path(config))
            raw = json.loads(pending)["after"] if pending else None
        else:
            raw = json.loads(saved)
        if raw is None:
            raise ValueError("The backup request has no active vault binding")
        vault = Path(raw["vault"]).resolve()
        job_id = "cm1b-vault-" + vault_backup.vault_id(vault)[:24]
        if root.name != job_id or root.is_relative_to(vault):
            raise ValueError("The scheduled backup target changed")
        plan = _validate_plan(raw, config, vault)
        if plan["owner"] != owner:
            raise ValueError("The backup request has no active vault binding")
        current = datetime.now(timezone.utc)
        receipt = {"started_at": current.isoformat()}
        try:
            destination = vault_backup.backup_destination(vault, root / "archives")
            with backup_scope(vault, destination), redirect_stdout(StringIO()):
                archive, code = vault_backup.backup(include_profile_state=False)
            size_bytes = archive.stat().st_size if archive.is_file() else None
            receipt.update(status="verified" if code == 0 else "held", archive=archive.name, exit_code=code)
            if size_bytes is not None:
                receipt["bytes"] = size_bytes
                if code == 0:
                    receipt["snapshot_created_at"] = datetime.fromtimestamp(archive.stat().st_mtime, timezone.utc).isoformat()
                    receipt["snapshot_fresh"] = True
        except (OSError, RuntimeError, ValueError, BadZipFile) as error:
            code = 1
            receipt.update(status="failed", error=type(error).__name__, detail=str(error)[:240], exit_code=code)
        try:
            review = Queue(vault)
            provider = GuardedReview(review, hermes_home())
            result = review.snapshot() if review.path.is_file() else None
            guarded = provider.backup()
            if result or guarded:
                receipt["review"] = {"status": "verified", "portable": result, "guarded": guarded}
        except (OSError, RuntimeError, ValueError, BadZipFile, SQLiteError, subprocess.SubprocessError) as error:
            receipt["review"] = {"status": "failed", "error": type(error).__name__}
        receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
        receipt["trigger"] = "scheduled"
        write_bytes(root / "last-run.json", _json(receipt))
        from cm1b_install.maintenance_history import record_run
        record_run(vault, "local_backup", receipt, trigger="scheduled", state_root=root.parent)
        return code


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
    setter.add_argument("time", type=parse_time)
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
