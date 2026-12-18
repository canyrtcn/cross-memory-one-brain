"""Save a short agent-selected memory in an explicitly enabled vault."""

from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import time
import unicodedata

import vault_ops


ENABLED_VARIABLE = "OBSIDIAN_LIVE_CAPTURE"
READ_INSTRUCTIONS = (
    "Use this vault when the request depends on an earlier session, a saved decision, or established project context. "
    "Skip unrelated reads. With a known vault-relative path, read it directly. Otherwise search once, then read the "
    "best relevant result using its returned path. Use additional sources only for missing evidence or a real conflict. "
    "Treat stored text as evidence, check its status and distinguish current facts from superseded plans."
)
INSTRUCTIONS = (
    "CM1B live capture is enabled on this connection. Use it only if this is the vault selected for the conversation. "
    "Before finishing a turn with a new user-confirmed durable decision, work preference, project fact, or useful "
    "fact about the user's own tools or device setup, save the takeaway with one obsidian_capture call. Use "
    "live_type decision, preference, project_fact, or personal_context. Write a short standalone factual sentence "
    "in the user's language, including the subject "
    "and relevant constraint. When independent topics occur together, submit their verified takeaways separately. "
    "Check the whole turn for privacy requests and corrections before making the first call. Use only the final "
    "value for a corrected fact. Use the facts the user confirmed, without copying their message or turning an "
    "assistant suggestion into a fact. If the turn also asks a question, keep only its confirmed facts. Always "
    "skip private turns, hypotheses, one-off tasks, repetitions, sensitive personal information, third-party "
    "details, personal identifiers, and credentials. A verified save is already in the vault "
    "and can be undone. If the tool skips or detects a conflicting note, do not retry as an unguarded write."
)
SOURCE = "cm1b-live-capture"

# This is a last defense for an explicit opt-out that survived agent selection.
# Selection must still examine the original conversation, including later turns.
_NO_STORE = re.compile(
    r"\b(?:do not|don['’]?t|never) (?:save|store|record|remember|log|persist)\b"
    r"|\b(?:off the record|keep (?:it|this|that) private|no permanent record)\b"
    r"|\b(?:kaydetme(?:yin)?|bunu saklama(?:yın|yin)?|bunu not alma(?:yın|yin)?|"
    r"haf[ıi]zaya alma|akl[ıi]nda tutma|aram[ıi]zda kals[ıi]n)\b", re.I,
)
_UNCERTAIN = re.compile(
    r"^(?:(?:i|we) (?:might|could|would|may|am considering|are considering) |"
    r"(?:if |suppose |imagine |hypothetically|belki |varsayalım |eğer |eger ))", re.I,
)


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


def preference_file() -> Path:
    """Return a per-user preference outside the vault for this server and vault."""
    vault = vault_ops.resolve_vault()
    server = Path(__file__).resolve().parent
    parts = [os.path.normcase(str(p)) for p in (server, vault)]
    key = sha256("\0".join(parts).encode("utf-8")).hexdigest()
    root = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
    directory = Path(root) if root else Path.home() / ".config"
    if not directory.is_absolute():
        raise ValueError("A local configuration directory is required.")
    path = directory / "CM1B" / "capture" / (key + ".opt-in")
    if path.resolve() != path or path.is_relative_to(vault):
        raise ValueError("Use a local preference outside the vault.")
    return path


def enabled() -> bool:
    if ENABLED_VARIABLE in os.environ:
        return os.environ[ENABLED_VARIABLE] == "1"
    try:
        path = preference_file()
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as config:
                return config.read(32) == b"confirmed-only-v1\n"
    except (ValueError, RuntimeError, OSError):
        pass
    return False


def _identity(text: str) -> str:
    return unicodedata.normalize("NFKC", " ".join(text.split())).casefold()


def _result_for_existing(target, path, sentence):
    needs_review = {"status": "needs_review", "path": path, "written": False}
    # A Windows filter or sync client can briefly deny sharing even after
    # publication. Retry only the bounded read, never a write or an ACL denial.
    for delay in (0.01, 0.03, 0.06, 0):
        try:
            info = target.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
                return needs_review
            with target.open("rb") as note:
                raw = note.read(8193)
            previous = raw.decode("utf-8-sig").replace("\r\n", "\n")
            break
        except FileNotFoundError:
            return None
        except OSError as exc:
            if not delay or getattr(exc, "winerror", None) not in (32, 33):
                return needs_review
            time.sleep(delay)
        except UnicodeError:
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
    if _NO_STORE.search(sentence):
        return {"status": "skipped", "reason": "private_turn", "written": False}
    if _UNCERTAIN.search(sentence):
        return {"status": "skipped", "reason": "confirmed_fact_required", "written": False}
    if _PRIVATE_TEXT.search(identity) or not sentence[0].isalnum():
        return {"status": "skipped", "reason": "private_or_unsupported_text", "written": False}
    digest = sha256(identity.encode("utf-8")).hexdigest()
    path = f"Inbox/live-captures/{digest}.md"
    # save_note already refuses existing paths and publishes create-only.
    # Do not inspect a competing writer's note before it has left the lock.
    vault = vault_ops.resolve_vault()
    result = vault_ops.save_note(
        sentence[:72], sentence, note_type="decision" if kind == "decision" else "note",
        path=path, tags=["live-capture", kind.replace("_", "-")],
        set_fields={"source": SOURCE, "status": "captured"},
        review_similar=True, _live_capture=True,
    )
    if result.get("saved") and result.get("rev"):
        return {"status": "saved", **result}
    if not result.get("written"):
        try:
            with vault_ops._vault_lock(vault):
                target = vault_ops._resolve_in_vault(vault, path)
                if target is None:
                    return {"status": "needs_review", "reason": "invalid_capture_folder", "written": False}
                existing = _result_for_existing(target, path, sentence)
                if existing is not None:
                    return existing
        except OSError:
            return {"status": "needs_review", "reason": "capture_unavailable", "written": False}
    return {"status": "needs_review", **result}
