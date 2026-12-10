"""Save a short agent-selected memory in an explicitly enabled vault."""

from hashlib import sha256
import os
import re
import unicodedata

import vault_ops


ENABLED_VARIABLE = "OBSIDIAN_LIVE_CAPTURE"
INSTRUCTIONS = (
    "CM1B live capture is enabled on this connection. Use it only if this is the vault selected for the conversation. "
    "Before finishing a turn with a new user-confirmed durable decision, work preference, or project fact, "
    "save the useful takeaway directly with obsidian_capture once and live_type decision, preference, or "
    "project_fact. Write a short standalone factual sentence in the user's language, including the subject "
    "and relevant constraint. Use the facts the user confirmed, without copying their message or turning an "
    "assistant suggestion into a fact. Keep private turns private. Skip open questions, one-off tasks, "
    "repetitions, personal or third-party details, and credentials. A verified save is already in the vault "
    "and can be undone. If the tool skips or detects a conflicting note, do not retry as an unguarded write."
)
SOURCE = "cm1b-live-capture"

_PRIVATE_TEXT = re.compile(
    r"""(?ix)
    :// | [\\<>\[\]]
    | (?:^|[\s('"])/[^\s/]+ | (?:^|\s)~/ | \b[a-z]:/
    | (?<![\w.+%-])[\w.+%-]+@[a-z\d.-]+\.[a-z]{2,}\b
    | \b(?:gh[pousr]_|github_pat_|sk[-_]|xox[baprs]-|AIza|AKIA|ASIA|m0-|ya29\.)[a-z0-9_.-]{10,}
    | \beyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+
    | \b(?:bearer|basic)\s+[a-z0-9._+=/-]{12,}
    | \b(?:password|passphrase|api[ _-]?key|(?:access|refresh|drive)[ _-]?token|
    client[ _-]?secret|token|cookie|private[ _-]?key|parola|şifre)\s*[:=]
    | -----begin\b | \b\d{10,}\b | \+\d(?:[ .()-]*\d){8,14}
    | \b\d{3}[ .-]\d{3}[ .-]\d{4}\b
    | \b(?:\d{4}[ -]){3}\d{4}\b | \b0?[ .(]*\d{3}[ .)]+\d{3}[ .-]+\d{2}[ .-]?\d{2}\b
    """
)


def enabled() -> bool:
    return os.environ.get(ENABLED_VARIABLE) == "1"


def _identity(text: str) -> str:
    return unicodedata.normalize("NFKC", " ".join(text.split())).casefold()


def _result_for_existing(target, path, sentence):
    needs_review = {"status": "needs_review", "path": path, "written": False}
    try:
        info = target.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return needs_review
    if not target.is_file() or info.st_size > 8192:
        return needs_review
    try:
        with target.open("rb") as note:
            raw = note.read(8193)
        previous = raw.decode("utf-8-sig").replace("\r\n", "\n")
    except (OSError, UnicodeError):
        return needs_review
    if previous and len(raw) <= 8192:
        fields, body, valid = vault_ops._split_frontmatter(previous)
        if (valid and f"source: {SOURCE}" in fields
                and _identity(body) == _identity(vault_ops._prepare_note_content(sentence))):
            return {"status": "already_recorded", "path": path, "written": False}
    return needs_review


def capture(text: str, kind: str) -> dict:
    if not enabled():
        return {"status": "skipped", "reason": "live_capture_disabled", "written": False}
    if len(text) > 512 or any(unicodedata.category(char).startswith("C") or char in "\u2028\u2029" for char in text):
        return {"status": "skipped", "reason": "one_short_sentence_required", "written": False}
    sentence = " ".join(unicodedata.normalize("NFC", text).split())
    if (len(sentence) < 12 or len(re.findall(r"[^\W_]+", sentence)) < 3
            or not any(char.isalpha() for char in sentence)):
        return {"status": "skipped", "reason": "one_short_sentence_required", "written": False}
    if "?" in sentence or sentence.casefold().startswith(("q: ", "question: ", "soru: ")):
        return {"status": "skipped", "reason": "confirmed_fact_required", "written": False}
    identity = _identity(sentence)
    if _PRIVATE_TEXT.search(identity) or not sentence[0].isalnum():
        return {"status": "skipped", "reason": "private_or_unsupported_text", "written": False}
    digest = sha256(identity.encode("utf-8")).hexdigest()
    path = f"Inbox/live-captures/{digest}.md"
    target = vault_ops._resolve_in_vault(vault_ops.resolve_vault(), path)
    if target is None:
        return {"status": "needs_review", "reason": "invalid_capture_folder", "written": False}
    existing = _result_for_existing(target, path, sentence)
    if existing is not None:
        return existing
    result = vault_ops.save_note(
        sentence[:72], sentence, note_type="decision" if kind == "decision" else "note",
        path=path, tags=["live-capture", kind.replace("_", "-")],
        set_fields={"source": SOURCE, "status": "captured"},
        review_similar=True,
    )
    if result.get("saved") and result.get("rev"):
        return {"status": "saved", **result}
    if not result.get("written"):
        existing = _result_for_existing(target, path, sentence)
        if existing is not None:
            return existing
    return {"status": "needs_review", **result}
