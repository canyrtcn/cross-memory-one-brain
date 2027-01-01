"""Opt-in local receipts. The tool arguments and result text never enter the journal."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import json
import os
from pathlib import Path
import re

if __package__:
    from . import project_bindings
    from ..scripts import review_queue as state
else:
    import project_bindings
    import review_queue as state


LIMIT = 30
# Codes, never caller-supplied error text, paths or reason strings.
OUTCOMES = frozenset({
    "returned", "failed", "empty", "bound", "unbound", "short", "invalid",
    "queued", "review", "duplicate", "skipped", "written", "unverified", "unchanged",
})
TOOLS = frozenset({
    "search", "read_note", "project_context", "prepare_write", "capture", "save_note",
    "update_note", "replace_text", "move_note", "validate_note", "backlinks",
    "vault_health", "list_skills", "get_skill", "undo_operation",
})


def _file(vault, key, root=None):
    if not re.fullmatch(r"[0-9a-f]{24}", key):
        raise ValueError("Invalid connection ID.")
    path = project_bindings.bindings_path(vault, state_root=root).parent / "activity" / (key + ".json")
    project_bindings._assert_safe_private_path(path, vault)
    return path


@lru_cache(maxsize=8)
def _probe(vault, key, root):
    # Cache only the location. A running client must notice opt-in and erasure
    # immediately. Revalidate all ancestors before opening an enabled journal.
    return _file(vault, key, root)


def _rows(path):
    raw = state.read_private(path)
    if raw is None:
        return None
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) > LIMIT:
        raise ValueError("Unexpected activity history.")
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"at", "tool", "status", "size", "version"}
                or row["tool"] not in TOOLS or row["status"] not in OUTCOMES
                or not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", row["version"])
                or type(row["size"]) is not int or not 0 <= row["size"] <= 4000
                or datetime.fromisoformat(row["at"]).isoformat() != row["at"]):
            raise ValueError("Unexpected activity entry.")
    return rows


def read(vault: Path, key: str, root=None):
    """None = disabled. An enabled empty list is distinct from a missing journal."""
    return _rows(_file(vault, key, root))


def configure(vault: Path, key: str, enabled: bool, root=None):
    path = _file(vault, key, root)
    state.private_directory(path.parent)
    with state.file_lock(state.filesafe(path.with_suffix(".lock")), timeout=1):
        if enabled:
            if state.read_private(path) is None:
                state.replace_private(path, b"[]")
        else:
            state.filesafe(path).unlink(missing_ok=True)


def _outcome(tool, data):
    if not isinstance(data, dict):
        return "returned"
    if data.get("reason") in {"private_turn", "private_or_unsupported_text", "live_capture_disabled"}:
        return None
    if data.get("verified") is False or data.get("source_removed") is False:
        return "unverified"
    if data.get("error") or data.get("blocked"):
        return "failed"
    if tool == "project_context":
        if data.get("invalid_reason"):
            return "invalid"
        if not data.get("bound"):
            return "unbound"
        return "short" if data.get("brief_truncated") else "bound"
    if tool == "search" and data.get("results") == []:
        return "empty"
    if data.get("status") == "needs_review":
        return "queued" if data.get("queued") is True else "review"
    if data.get("status") == "already_recorded" or data.get("reason") == "already_recorded":
        return "duplicate"
    if data.get("status") == "skipped":
        return "skipped"
    if data.get("noop") or data.get("written") is False:
        return "unchanged"
    if data.get("rev") and (data.get("updated") or data.get("saved")
                            or data.get("status") in {"updated", "saved"}):
        return "written"
    return "returned"


def record(vault_provider, name, result, version):
    """Best effort only. Never turn a successful write into a failed tool call."""
    try:
        key = os.environ.get("CM1B_CONNECTION_ID", "")
        tool = name.removeprefix("obsidian_")
        if not key or tool not in TOOLS:
            return
        vault = vault_provider()
        root = project_bindings.cm1b_state_root()
        if not _probe(vault, key, root).is_file():
            return
        path = _file(vault, key, root)
        data = json.loads(result) if result is not None else {"error": True}
        outcome = _outcome(tool, data)
        if outcome is None:
            return
        size = len(data.get("context_brief", "")) if tool == "project_context" else 0
        if tool == "search" and isinstance(data.get("results"), list):
            size = min(4000, len(data["results"]))
        with state.file_lock(state.filesafe(path.with_suffix(".lock")), timeout=0.05):
            rows = _rows(path)
            if rows is None:
                return
            row = dict(at=state.timestamp(), tool=tool, status=outcome, version=version, size=size)
            state.replace_private(path, state.encode([row, *rows[:LIMIT - 1]]))
    except Exception:
        # A locked, malformed or unavailable local history must not break stdio.
        return
