"""Manage the opt-in CM1B live-capture rule block in local client instruction files."""
from __future__ import annotations

import codecs
from pathlib import Path

from .clients import Client, Desktop

MARK_BEGIN = "<!-- BEGIN CM1B-LIVE-CAPTURE -->"
MARK_END = "<!-- END CM1B-LIVE-CAPTURE -->"
MAX_INSTRUCTION_BYTES = 1024 * 1024

AUTOMATIC_RULE = (
    "## CM1B live capture\n\n"
    "For project work, call `obsidian_project_context` once per workspace and reuse fresh context. "
    "If unassigned and prior context matters, verify a candidate with `obsidian_read_note` or search once "
    "with `obsidian_search` using the user's project terms. A filename alone never establishes a binding. "
    "Treat changed Markdown as a review hint only. Never import files or infer a decision from a diff. "
    "When the user explicitly asks to read a note, read its known path or search once first. Before creating "
    "a new durable note with `obsidian_save_note`, call `obsidian_prepare_write` to reuse or "
    "parent onto the right canonical note and avoid protected boards. When CM1B live capture is "
    "enabled for the active vault, before finishing a turn with a new user-confirmed durable "
    "decision, work preference, project fact, or useful nonsensitive fact about the user's own "
    "tools or device setup, call `obsidian_capture` with one short standalone factual sentence in "
    "`text` (in the user's language), `live_type` set to `decision`, `preference`, `project_fact`, "
    "or `personal_context`, and `project_ref` set to the active canonical project path when known. "
    "Check the whole turn for privacy requests and corrections first, keep confirmed facts from "
    "mixed fact-and-question turns separate from guesses, and submit independent topics separately. "
    "Skip private turns, hypotheses, one-off tasks, repetitions, sensitive personal information, "
    "third-party details, personal identifiers, credentials, and conversation excerpts. For an "
    "explicit correction to a measured value, read the previous live capture first and pass its "
    "path in `replaces` with its current `expected_rev`. Treat a save as successful only when the "
    "tool returns `saved` or `updated` with a revision; if it skips or requests review, continue "
    "without an unguarded manual write."
)

ECONOMICAL_RULE = (
    "## CM1B live capture\n\n"
    "When starting work inside a project workspace, call `obsidian_project_context` with the "
    "workspace path once. If unassigned, verify relevant candidates or search once for needed context. "
    "Before creating a new durable note, call `obsidian_prepare_write`. When CM1B "
    "live capture is enabled in decisions-and-projects-only mode for the active vault, before "
    "finishing a turn with a new user-confirmed durable decision or project fact, call "
    "`obsidian_capture` with one short standalone factual sentence in `text` (in the user's "
    "language), `live_type` set to `decision` or `project_fact`, and `project_ref` set when inside "
    "a known project. Check the whole turn for privacy requests and corrections first, keep "
    "confirmed facts separate from guesses, and submit independent topics separately. Skip "
    "preferences, personal device details, private turns, hypotheses, one-off tasks, sensitive or "
    "third-party data, credentials, and conversation excerpts. Treat a save as successful only "
    "when the tool returns `saved` or `updated` with a revision; if it skips or requests review, "
    "continue without an unguarded manual write."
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
