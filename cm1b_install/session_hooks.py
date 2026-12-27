"""Optional native SessionStart project-orientation hook installer (Win/macOS/Linux).

Installs/uninstalls non-intrusive, read-only SessionStart orientation hooks for supported
coding harnesses (Claude Code `~/.claude/settings.json` and Codex `~/.codex/hooks.json`)
without writing ANY dot-files into user Git repositories or mutating Obsidian Markdown.

When a session starts inside a bound project workspace (or one of its Git worktrees),
the hook invokes `cm1b_install/project_context.py --vault <vault> --session-start --workspace .`
to inject a compact ~250-400 token project brief + routing cue. In unbound workspaces it
exits silently with status 0 and zero stdout.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from payload.scripts.review_queue import filesafe, ReviewError

HOOK_MARKER = "cm1b-session-orientation"
SUPPORTED_CLIENTS = ("claude-code", "codex")


def _project_context_script() -> Path:
    return Path(__file__).resolve().with_name("project_context.py")


def build_session_start_command(
    vault: Path,
    *,
    python_exe: Path | None = None,
    script_path: Path | None = None,
    max_chars: int = 1200,
) -> str:
    """Build a cross-OS shell command invoking CM1B read-only session orientation on cwd."""
    py = str((python_exe or Path(sys.executable)).resolve())
    script = str((script_path or _project_context_script()).resolve())
    vstr = str(vault.expanduser().resolve())
    argv = [
        py, "-B", "-Xutf8", script,
        "--vault", vstr,
        "--session-start",
        "--workspace", ".",
        "--max-chars", str(max(400, min(int(max_chars), 2400))),
    ]
    if os.name == "nt":
        def _win_q(arg: str) -> str:
            if not arg or any(ch in arg for ch in ' \t"&|<>^()'):
                return '"' + arg.replace('"', '\\"') + '"'
            return arg
        return " ".join(_win_q(a) for a in argv)
    return " ".join(shlex.quote(a) for a in argv)


def _client_settings_path(client: str, *, home: Path | None = None, env: dict[str, str] | None = None) -> Path:
    base = (home or Path.home()).expanduser().resolve()
    environ = env if env is not None else os.environ
    c = (client or "").strip().lower()
    if c == "claude-code":
        cfg_dir = environ.get("CLAUDE_CONFIG_DIR") if home is None else ""
        root = Path(cfg_dir).expanduser().resolve() if cfg_dir else (base / ".claude")
        return root / "settings.json"
    if c == "codex":
        codex_home = environ.get("CODEX_HOME") if home is None else ""
        root = Path(codex_home).expanduser().resolve() if codex_home else (base / ".codex")
        return root / "hooks.json"
    raise ValueError(f"unsupported SessionStart hook client: {client}")


def _is_cm1b_hook_cmd(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("cm1b_hook") == HOOK_MARKER:
        return True
    cmd = str(item.get("command") or "")
    try:
        args = [arg.strip('"') for arg in shlex.split(cmd, posix=os.name != "nt")]
    except ValueError:
        return False
    return (len(args) >= 6 and args[1:3] == ["-B", "-Xutf8"]
            and Path(args[3]).name == "project_context.py" and args[4] == "--vault"
            and "--session-start" in args)


def _strip_cm1b_from_entries(entries: list) -> tuple[list, bool]:
    """Remove ONLY CM1B child hook commands while preserving sibling user hooks inside shared matchers (P1)."""
    out = []
    removed_any = False
    for entry in entries:
        if not isinstance(entry, dict):
            out.append(entry)
            continue
        if _is_cm1b_hook_cmd(entry) and not isinstance(entry.get("hooks"), list):
            removed_any = True
            continue
        sub_hooks = entry.get("hooks")
        if isinstance(sub_hooks, list):
            kept_sub = [h for h in sub_hooks if not _is_cm1b_hook_cmd(h)]
            if len(kept_sub) != len(sub_hooks):
                removed_any = True
                if kept_sub:
                    new_entry = dict(entry)
                    new_entry.pop("cm1b_hook", None)
                    new_entry["hooks"] = kept_sub
                    out.append(new_entry)
                continue
        out.append(entry)
    return out, removed_any


def _atomic_write_json(path: Path, data: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = ""
    if path.is_file():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        bak = path.with_name(f"{path.name}.{stamp}.bak")
        shutil.copy2(path, bak)
        backup_path = str(bak)
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".cm1b-hook.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return backup_path


def _load_settings_json(path: Path) -> dict:
    try:
        filesafe(path)
    except ReviewError as exc:
        raise ValueError("redirected hook settings") from exc
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"expected JSON object in {path}")
    hooks = parsed.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get("SessionStart", []), list):
        raise ValueError("invalid SessionStart settings")
    return parsed


def session_hook_status(client: str, *, home: Path | None = None) -> dict:
    """Inspect whether CM1B's optional SessionStart orientation hook is installed for a client."""
    path = _client_settings_path(client, home=home)
    if not path.is_file():
        return {"client": client, "installed": False, "config_path": str(path), "command": ""}
    try:
        data = _load_settings_json(path)
    except (OSError, ValueError) as exc:
        return {"client": client, "installed": False, "config_path": str(path), "error": str(exc)}
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    entries = hooks.get("SessionStart") if isinstance(hooks.get("SessionStart"), list) else []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if _is_cm1b_hook_cmd(entry):
            return {"client": client, "installed": True, "config_path": str(path), "command": str(entry.get("command") or "")}
        if isinstance(entry.get("hooks"), list):
            for h in entry["hooks"]:
                if _is_cm1b_hook_cmd(h):
                    return {"client": client, "installed": True, "config_path": str(path), "command": str(h.get("command") or "")}
    return {"client": client, "installed": False, "config_path": str(path), "command": ""}


def install_session_hook(
    client: str,
    vault: Path,
    *,
    home: Path | None = None,
    python_exe: Path | None = None,
    script_path: Path | None = None,
    max_chars: int = 1200,
    timeout_seconds: int = 8,
) -> dict:
    """Install or update CM1B's optional SessionStart hook cleanly without touching sibling user hooks."""
    path = _client_settings_path(client, home=home)
    data = _load_settings_json(path)
    hooks = dict(data.get("hooks")) if isinstance(data.get("hooks"), dict) else {}
    existing = list(hooks.get("SessionStart")) if isinstance(hooks.get("SessionStart"), list) else []
    kept, _ = _strip_cm1b_from_entries(existing)
    cmd = build_session_start_command(vault, python_exe=python_exe, script_path=script_path, max_chars=max_chars)
    cm1b_entry = {
        "matcher": "",
        "hooks": [
            {
                "type": "command",
                "command": cmd,
                "timeout": max(3, min(int(timeout_seconds), 30)),
            }
        ],
    }
    kept.append(cm1b_entry)
    hooks["SessionStart"] = kept
    data["hooks"] = hooks
    backup = _atomic_write_json(path, data)
    return {
        "client": client,
        "installed": True,
        "config_path": str(path),
        "backup": backup,
        "command": cmd,
    }


def uninstall_session_hook(client: str, *, home: Path | None = None) -> dict:
    """Safely remove ONLY CM1B's SessionStart command while preserving all sibling user hooks (P1)."""
    path = _client_settings_path(client, home=home)
    if not path.is_file():
        return {"client": client, "removed": False, "config_path": str(path)}
    data = _load_settings_json(path)
    hooks = dict(data.get("hooks")) if isinstance(data.get("hooks"), dict) else {}
    existing = list(hooks.get("SessionStart")) if isinstance(hooks.get("SessionStart"), list) else []
    kept, removed_any = _strip_cm1b_from_entries(existing)
    if not removed_any:
        return {"client": client, "removed": False, "config_path": str(path)}
    if kept:
        hooks["SessionStart"] = kept
    else:
        hooks.pop("SessionStart", None)
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)
    backup = _atomic_write_json(path, data)
    return {"client": client, "removed": True, "config_path": str(path), "backup": backup}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage optional CM1B SessionStart project-orientation hooks")
    parser.add_argument("--client", required=True, choices=SUPPORTED_CLIENTS, help="Target client")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true", help="Inspect hook installation status")
    group.add_argument("--install", action="store_true", help="Install or update SessionStart hook")
    group.add_argument("--uninstall", action="store_true", help="Remove CM1B SessionStart hook")
    parser.add_argument("--vault", type=Path, default=None, help="Obsidian vault path (required for --install)")
    parser.add_argument("--home", type=Path, default=None, help="Override user home directory")
    parser.add_argument("--max-chars", type=int, default=1200, help="Orientation character budget")
    args = parser.parse_args(argv)

    if args.status:
        out = session_hook_status(args.client, home=args.home)
    elif args.install:
        if args.vault is None:
            parser.error("--vault is required with --install")
        out = install_session_hook(args.client, args.vault, home=args.home, max_chars=args.max_chars)
    else:
        out = uninstall_session_hook(args.client, home=args.home)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
