"""Manage the opt-in CM1B live-capture rule block in local client instruction files."""
from __future__ import annotations

import codecs
from pathlib import Path

from .clients import Client, Desktop

MARK_BEGIN = "<!-- BEGIN CM1B-LIVE-CAPTURE -->"
MARK_END = "<!-- END CM1B-LIVE-CAPTURE -->"
MAX_INSTRUCTION_BYTES = 1024 * 1024

_PROJECT_GUIDANCE = (
    "## CM1B live capture\n\n"
    "For work needing prior context use `obsidian_project_context` once per workspace. Reuse fresh "
    "context. If unassigned verify a candidate or search once. Never bind by name, import changed files "
    "or infer decisions from diffs. Read known paths directly. For new notes use `obsidian_prepare_write` "
    "before `obsidian_save_note`.\n"
)
_CAPTURE_GUIDANCE = (
    "Check the whole turn first. Skip private turns, withdrawals, guesses, one-offs, repeats, sensitive "
    "or third-party data, identifiers, credentials and quotes. Separate facts from questions. "
    "Before finishing call `obsidian_capture` directly once per confirmed item, with one standalone "
    "sentence in the user's language as `text`. For a specific project pass `project_ref` (canonical path "
    "or exact name). Never infer ownership from a mention. For explicit measurement corrections read "
    "the prior capture and pass `replaces` and `expected_rev`. Only saved or updated with revision "
    "confirms a write. Never bypass a skip or review."
)
AUTOMATIC_RULE = (
    _PROJECT_GUIDANCE
    + "If enabled for this vault, capture new durable decisions, work preferences, project facts and "
    "nonsensitive facts about the user's tools or devices. Set `live_type` to `decision`, `preference`, "
    "`project_fact` or `personal_context` respectively. "
    + _CAPTURE_GUIDANCE
)
ECONOMICAL_RULE = (
    _PROJECT_GUIDANCE
    + "When enabled in decisions-and-projects-only mode, use `live_type` decision or project_fact only. "
    "Skip preferences and personal details. "
    + _CAPTURE_GUIDANCE
)


def instruction_file(desktop: Desktop, client: Client) -> Path | None:
    """Return the trusted user-global instruction file for a supported client, if any."""
    if client.kind == "codex":
        return client.config.parent / "AGENTS.md"
    if client.kind == "claude-code":
        if desktop.env.get("CLAUDE_CONFIG_DIR") or client.config.parent != desktop.home:
            return client.config.parent / "CLAUDE.md"
        return desktop.home / ".claude" / "CLAUDE.md"
    if client.kind == "hermes":
        return client.config.parent / "SOUL.md"
    if client.kind == "antigravity":
        if client.config.parent.name == "antigravity" and client.scope == "Legacy IDE settings":
            return client.config.parent.parent / "GEMINI.md"
        return client.config.parent / "GEMINI.md"
    if client.kind == "opencode":
        return client.config.parent / "AGENTS.md"
    if client.kind == "deepseek":
        if client.config.parent.name == "desktop" and client.config.parent.parent.name == "profiles":
            return client.config.parents[2] / "AGENTS.md"
        return None
    if client.kind == "openclaw":
        workspace = client.config.parent / "workspace"
        if workspace.is_dir():
            return workspace / "AGENTS.md"
        return client.config.parent / "AGENTS.md"
    return None


def block_for_mode(mode: str) -> str:
    if mode == "review":
        body = AUTOMATIC_RULE + " Queue automatic captures for review. Never report a draft as saved."
    elif mode == "1":
        body = AUTOMATIC_RULE
    elif mode == "economical":
        body = ECONOMICAL_RULE
    else:
        raise ValueError("Unknown capture mode.")
    return f"{MARK_BEGIN}\n{body}\n{MARK_END}"


def sync_instruction_bytes(before: bytes | None, mode: str, name: str) -> bytes | None:
    """Add, update, or remove only the managed CM1B live-capture block."""
    if mode not in ("1", "economical", "review", "0"):
        raise ValueError("Unknown capture mode.")
    if before is None:
        if mode == "0":
            return None
        return (block_for_mode(mode) + "\n").encode("utf-8")
    if len(before) > MAX_INSTRUCTION_BYTES or b"\x00" in before:
        raise ValueError(f"Review {name} before changing chat capture instructions.")
    bom = codecs.BOM_UTF8 if before.startswith(codecs.BOM_UTF8) else b""
    try:
        text = before[len(bom):].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"Check the encoding of {name}.") from error
    newline = "\r\n" if "\r\n" in text else "\n"
    has_begin = MARK_BEGIN in text
    has_end = MARK_END in text
    if has_begin or has_end:
        if (text.count(MARK_BEGIN) != 1 or text.count(MARK_END) != 1
                or text.index(MARK_BEGIN) > text.index(MARK_END)):
            raise ValueError(f"Check the CM1B live capture block markers in {name}.")
        start = text.index(MARK_BEGIN)
        end = text.index(MARK_END) + len(MARK_END)
        if mode == "0":
            head, tail = text[:start], text[end:]
            if not head.strip() and not tail.strip():
                updated = ""
            elif not tail.strip():
                updated = head.rstrip("\r\n") + newline
            elif not head.strip():
                updated = tail.lstrip("\r\n")
            else:
                updated = head.rstrip("\r\n") + (newline * 2) + tail.lstrip("\r\n")
        else:
            block = block_for_mode(mode).replace("\n", newline)
            updated = text[:start] + block + text[end:]
        return before if updated == text else bom + updated.encode("utf-8")
    if mode == "0":
        return before
    block = block_for_mode(mode).replace("\n", newline)
    if not text:
        updated = block + newline
    elif text.endswith(("\n\n", "\r\n\r\n")):
        updated = text + block + newline
    elif text.endswith("\n"):
        updated = text + newline + block + newline
    else:
        updated = text + (newline * 2) + block + newline
    return bom + updated.encode("utf-8")
