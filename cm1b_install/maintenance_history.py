"""Persistent vault-scoped maintenance history across archive runs, local backups, and Drive backups."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import re
from pathlib import Path
from uuid import uuid4

from payload.scripts import vault_backup
from payload.scripts.osb_platform import file_lock, hermes_home
from payload.scripts.review_queue import ReviewError, filesafe, private_directory, read_private, replace_private

MAX_HISTORY = 250
KINDS = ("archive", "local_backup", "drive_backup")
_CLIENT_NAMES = {
    "hermes": "Hermes", "codex": "Codex", "antigravity": "Antigravity",
    "claude-code": "Claude Code", "opencode": "OpenCode", "openclaw": "OpenClaw",
}


def _content_lines(text: str):
    """Exclude generated headings, timestamps and bookkeeping, keep verified relationships."""
    from payload.mcp.knowledge_schema import split_frontmatter
    fields, body, _ = split_frontmatter(text)
    for field in fields:
        if re.match(r"^(?:project|parent):\s*\S", field):
            yield field.strip()
    for raw in body.splitlines():
        line = raw.strip()
        if line and not line.startswith(("# ", "## ", "<!--")):
            yield line


def _read_public_note(vault: Path, path: str) -> str | None:
    from payload.mcp import vault_ops
    from .note_review import private_note
    try:
        target = vault_ops._resolve_in_vault(vault, path)
        if target is None or not target.is_file() or target.stat().st_size > 16_000_000:
            return None
        text = vault_ops._read_safe(target)
        if text and not text.read_truncated and not private_note(text):
            return text
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _line_id(path: str, line: str) -> str:
    return sha256((path + "\0" + line).encode("utf-8")).hexdigest()


def track_additions(receipt: dict | None, vault: Path, kind: str, path: str, before: str, rev: str) -> None:
    """After a verified write, remember line fingerprints only. Never affect the write result."""
    if receipt is None:
        return
    from payload.mcp import vault_ops
    try:
        text = _read_public_note(vault, path)
        if text is None or vault_ops._text_rev(text) != rev:
            return
        old = Counter(_content_lines(before))
        ids = []
        for line in _content_lines(text):
            if old[line]:
                old[line] -= 1
            else:
                ids.append(_line_id(path, line))
        if ids:
            receipt.setdefault("line_ids", {}).setdefault(kind, {}).setdefault(path, []).extend(ids)
    except Exception:
        # A preview failure after a successful write must never cause a retry.
        return


def _line_ids(receipt: dict, entry: dict) -> dict:
    """Collect per-client and nested Hermes profile receipts for this run only."""
    if entry.get("dry_run") or entry.get("status") == "dry_run":
        return {}
    result = {}
    def collect(run, depth):
        if not isinstance(run, dict) or run.get("dry_run"):
            return
        references = run.get("line_ids")
        if isinstance(references, dict):
            for key in ("created", "updated"):
                paths = references.get(key)
                if not isinstance(paths, dict):
                    continue
                for path, ids in paths.items():
                    if path not in entry.get(key + "_notes", []) or not isinstance(ids, list):
                        continue
                    valid = [i for i in ids if isinstance(i, str) and re.fullmatch("[a-f0-9]{64}", i)]
                    if valid:
                        result.setdefault(key, {}).setdefault(path, []).extend(valid)
        if depth and isinstance(run.get("runs"), list):
            for child in run["runs"]:
                collect(child, depth - 1)
    collect(receipt, 2)
    return result


def read_additions(vault: Path, entry: dict) -> dict:
    """Resolve only matching lines in this vault, without caching text in history."""
    result = {}
    for key, paths in _line_ids(entry, entry).items():
        for path, ids in paths.items():
            text = _read_public_note(vault, path)
            wanted = set(ids)
            matches = {}
            if text:
                for line in _content_lines(text):
                    token = _line_id(path, line)
                    if token in wanted:
                        matches[token] = line
            result[key, path] = [matches.get(token) for token in dict.fromkeys(ids)]
    return result


def _file_sources(receipt: dict, entry: dict) -> dict[str, list[str]]:
    """Keep source labels for recorded paths, never chat data, profile paths or drafts."""
    sources: dict[str, list[str]] = {}
    runs = receipt.get("runs")
    if not isinstance(runs, list) or not runs:
        runs = [receipt]
    for run in runs:
        if not isinstance(run, dict):
            continue
        client = str(run.get("source_client") or receipt.get("source_client") or "")
        if client not in _CLIENT_NAMES:
            continue
        for field in ("created_notes", "updated_notes"):
            paths = run.get(field)
            if not isinstance(paths, list):
                continue
            for path in paths[:100]:
                if isinstance(path, str) and path in entry.get(field, []):
                    labels = sources.setdefault(path, [])
                    if client not in labels:
                        labels.append(client)
    return sources


def _vault_key(vault: Path) -> str:
    return vault_backup.vault_id(vault.expanduser().resolve())[:24]


def _state_dir(vault: Path, state_root: Path | None = None) -> Path:
    from cm1b_install import maintenance
    root = (state_root if state_root is not None else maintenance._state_root()).expanduser().resolve()
    return root / f"cm1b-vault-{_vault_key(vault)}"


def history_path(vault: Path, *, state_root: Path | None = None) -> Path:
    return _state_dir(vault, state_root) / "history.jsonl"


def _duration_seconds(started_at: str | None, finished_at: str | None) -> float | None:
    if not started_at or not finished_at:
        return None
    try:
        t0 = datetime.fromisoformat(started_at)
        t1 = datetime.fromisoformat(finished_at)
        delta = (t1 - t0).total_seconds()
        return round(max(0.0, delta), 1)
    except (ValueError, TypeError):
        return None


def _clean_errors(raw_errors) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw_errors, list):
        return out
    for item in raw_errors[:50]:
        if isinstance(item, dict):
            cleaned = {}
            for k in ("profile", "session", "error", "detail", "quota_exhausted"):
                if k in item and item[k] not in (None, ""):
                    cleaned[k] = item[k] if isinstance(item[k], bool) else str(item[k])[:300]
            if cleaned:
                out.append(cleaned)
        elif item:
            out.append({"error": str(item)[:300]})
    return out


def normalize_entry(kind: str, raw: dict, *, trigger: str | None = None) -> dict:
    """Normalize any archive, local backup, or Drive backup receipt into a compact history record."""
    started = str(raw.get("started_at") or "")
    finished = str(raw.get("finished_at") or started)
    trig = trigger or str(raw.get("trigger") or "scheduled")
    if trig not in ("scheduled", "manual"):
        trig = "scheduled"
    entry: dict = {
        "id": str(raw.get("id") or uuid4().hex[:16]),
        "kind": kind if kind in KINDS else "archive",
        "trigger": trig,
        "status": str(raw.get("status") or "unknown"),
        "started_at": started,
        "finished_at": finished,
        "duration_seconds": raw.get("duration_seconds")
        if isinstance(raw.get("duration_seconds"), (int, float))
        else _duration_seconds(started, finished),
    }
    if kind in ("local_backup", "drive_backup"):
        if type(raw.get("snapshot_fresh")) is bool:
            entry["snapshot_fresh"] = raw["snapshot_fresh"]
        if raw.get("snapshot_created_at"):
            entry["snapshot_created_at"] = str(raw["snapshot_created_at"])[:40]
    if kind == "archive":
        for key in ("provider", "model", "effort", "report_profile", "report_path", "source_client", "write_mode"):
            if raw.get(key) not in (None, ""):
                entry[key] = str(raw[key])
        for key in ("dry_run", "quota_exhausted"):
            if key in raw:
                entry[key] = bool(raw[key])
        for key in (
            "eligible_count", "scanned", "created", "updated", "staged", "deferred", "ignored_inputs",
            "opted_out", "noop", "redactions", "rejected_proposals",
        ):
            if isinstance(raw.get(key), int):
                entry[key] = int(raw[key])
        for key in (
            "sources_selected", "sources_scanned", "profiles_scanned", "openclaw_profiles_scanned",
            "created_notes", "updated_notes", "staged_notes",
        ):
            val = raw.get(key)
            if isinstance(val, list):
                entry[key] = [str(v) for v in val[:100] if v]
        sources = _file_sources(raw, entry)
        if sources:
            entry["file_sources"] = sources
        references = _line_ids(raw, entry)
        if references:
            entry["line_ids"] = references
        if isinstance(raw.get("rejection_counts"), dict):
            from .archive_maintenance import REJECTION_LABELS
            counts = raw["rejection_counts"]
            entry["rejection_counts"] = {key: counts[key] for key in REJECTION_LABELS
                                         if type(counts.get(key)) is int and counts[key] > 0}
        entry["errors"] = _clean_errors(raw.get("errors"))
        if raw.get("error") and not entry["errors"]:
            entry["errors"].append({"error": str(raw["error"])[:200], "detail": str(raw.get("detail") or "")[:300]})
        review = raw.get("note_review")
        if isinstance(review, dict) and (type(review.get("count")) is int or review.get("partial")):
            entry["note_review"] = {"count": review.get("count", 0), "partial": bool(review.get("partial"))}
        if isinstance(raw.get("report_delivery"), dict):
            entry["report_delivery"] = {
                k: str(v)[:200] for k, v in raw["report_delivery"].items()
                if k in ("status", "target", "detail", "reason", "delivery_id")
            }
    elif kind == "local_backup":
        for key in ("archive", "error", "detail"):
            if raw.get(key) not in (None, ""):
                entry[key] = str(raw[key])[:300]
        for key in ("exit_code", "bytes"):
            if isinstance(raw.get(key), int):
                entry[key] = int(raw[key])
        if isinstance(raw.get("review"), dict):
            entry["review"] = {"status": str(raw["review"].get("status") or ""), "error": str(raw["review"].get("error") or "")}
    elif kind == "drive_backup":
        for key in ("archive", "folder_id", "file_id", "error", "detail"):
            if raw.get(key) not in (None, ""):
                entry[key] = str(raw[key])[:300]
        for key in ("exit_code", "bytes", "rotated"):
            if isinstance(raw.get(key), int):
                entry[key] = int(raw[key])
        for key in ("dry_run", "reused_existing"):
            if key in raw:
                entry[key] = bool(raw[key])
    return entry


def record_run(
    vault: Path,
    kind: str,
    receipt: dict,
    *,
    trigger: str | None = None,
    state_root: Path | None = None,
) -> dict | None:
    """Append a run record atomically to the vault's bounded history log (best-effort, never crashes caller)."""
    try:
        vault = vault.expanduser().resolve()
        target = filesafe(history_path(vault, state_root=state_root))
        if target.is_relative_to(vault):
            return None
        private_directory(target.parent)
        entry = normalize_entry(kind, receipt, trigger=trigger)
        with file_lock(filesafe(target.with_suffix(".lock"))):
            existing: list[dict] = []
            raw = read_private(target)
            if raw:
                for line in raw.decode("utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            existing.append(obj)
                    except ValueError:
                        continue
            existing.append(entry)
            if len(existing) > MAX_HISTORY:
                existing = existing[-MAX_HISTORY:]
            payload = "".join(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n" for item in existing)
            replace_private(target, payload.encode("utf-8"))
        return entry
    except (OSError, ValueError, ReviewError):
        return None


def _legacy_receipt_entries(vault: Path, state_root: Path | None) -> list[dict]:
    """Import existing last-run.json receipts so past runs show immediately on first open."""
    from cm1b_install import maintenance
    root = (state_root if state_root is not None else maintenance._state_root()).expanduser().resolve()
    key = _vault_key(vault)
    candidates = [
        ("archive", root / f"cm1b-archive-{key}/last-run.json"),
        ("archive", root / f"cm1b-vault-{key}/archive-last-run.json"),
        ("local_backup", root / f"cm1b-vault-{key}/last-run.json"),
        ("drive_backup", root / f"cm1b-drive-{key}/last-run.json"),
    ]
    out: list[dict] = []
    for kind, path in candidates:
        try:
            raw = read_private(path)
            if not raw:
                continue
            obj = json.loads(raw)
            if isinstance(obj, dict) and (obj.get("finished_at") or obj.get("started_at")):
                out.append(normalize_entry(kind, obj, trigger=obj.get("trigger") or "scheduled"))
        except (OSError, ValueError, ReviewError):
            continue
    return out


def resolve_delivery(delivery, home):
    """Read only the matching Bot Chat receipt. Never retry, import Hermes or wait on the UI."""
    if not isinstance(delivery, dict) or delivery.get("status") not in ("queued", "claimed", "queued_or_unverified"):
        return delivery
    target = re.fullmatch(r"bot-chat:([\w-]{1,64})", str(delivery.get("target", "")))
    if not target:
        return delivery
    key = delivery.get("delivery_id")
    if not key:
        # Compatibility with receipts written before the delivery ID was stored separately.
        old = re.search(r"\(receipt ([a-f0-9]{32,64})\)", str(delivery.get("detail", "")))
        key = old and old[1]
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32,64}", key):
        return delivery
    try:
        base = Path(home).resolve(strict=True)
        profile = base if target[1] == "default" else base / "profiles" / target[1]
        ticket = profile / "runtime" / "bot_live_delivery" / (key + ".json")
        if ticket.resolve(strict=True) != ticket or not ticket.is_file():
            return delivery
        with ticket.open("rb") as f:
            raw = f.read(262145)
        if len(raw) > 262144:
            return delivery
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("delivery_id") != key
                or (data.get("profile_home") and Path(data["profile_home"]) != profile)):
            return delivery
    except (OSError, RuntimeError, ValueError, TypeError):
        return delivery
    status = data.get("status")
    if status == "settled":
        return dict(delivery, status="delivered", detail="settled", delivery_id=key)
    if status in ("claimed", "queued", "failed", "ambiguous"):
        return dict(delivery, status=status, detail="", delivery_id=key)
    return delivery


def read_history(
    vault: Path,
    *,
    state_root: Path | None = None,
    kind: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Read newest-first maintenance runs for a vault, merging any legacy last-run receipts."""
    vault = vault.expanduser().resolve()
    entries: list[dict] = []
    try:
        raw = read_private(history_path(vault, state_root=state_root))
        if raw:
            for line in raw.decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        entries.append(obj)
                except ValueError:
                    continue
    except (OSError, ValueError, ReviewError):
        pass

    seen = {(e.get("kind"), e.get("finished_at") or e.get("started_at")): e for e in entries}
    for legacy in _legacy_receipt_entries(vault, state_root):
        sig = (legacy.get("kind"), legacy.get("finished_at") or legacy.get("started_at"))
        if sig not in seen:
            seen[sig] = legacy
            entries.append(legacy)
        elif legacy.get("file_sources"):
            # Only enrich the matching receipt in memory. last-run.json is overwritten each run.
            original = seen[sig]
            if all(original.get(k) == legacy.get(k) for k in ("started_at", "created_notes", "updated_notes")):
                original.setdefault("file_sources", legacy["file_sources"])

    if kind and kind in KINDS:
        entries = [e for e in entries if e.get("kind") == kind]

    entries.sort(key=lambda e: str(e.get("finished_at") or e.get("started_at") or ""), reverse=True)
    visible = entries[:max(1, limit)]
    for entry in visible:
        if entry.get("report_delivery"):
            entry["report_delivery"] = resolve_delivery(entry["report_delivery"], hermes_home())
    return visible


def _fmt_time(iso: str | None, language: str) -> str:
    if not iso:
        return "—"
    try:
        dt = datetime.fromisoformat(iso).astimezone()
        return dt.strftime("%d.%m.%Y %H:%M:%S" if language == "tr" else "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OverflowError, OSError):
        return str(iso)[:19]


def _fmt_duration(seconds: float | int | None, language: str) -> str:
    if seconds is None:
        return "—"
    sec = float(seconds)
    if sec < 60:
        return f"{sec:.1f} sn" if language == "tr" else f"{sec:.1f}s"
    mins = int(sec // 60)
    rem = int(sec % 60)
    return f"{mins} dk {rem} sn" if language == "tr" else f"{mins}m {rem}s"


def status_category(status: str) -> str:
    if status in ("completed", "verified", "dry_run"):
        return "ok"
    if status in ("completed_with_errors", "held", "skipped_unconfigured", "skipped_no_state_db", "skipped_no_sources"):
        return "warn"
    return "err"


def _trim_summary(text: str, limit: int = 110) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut or clean[:limit - 1]}…"


def _snapshot_label(entry, language):
    tr = language == "tr"
    fresh = entry.get("snapshot_fresh")
    if fresh is True:
        return "Çalışma anında güncel" if tr else "Fresh at run time"
    if fresh is False:
        return "Eski anlık görüntü" if tr else "Stale snapshot"
    return "Güncellik bilinmiyor" if tr else "Freshness unknown"


def short_summary(entry: dict, language: str = "en") -> str:
    tr = language == "tr"
    kind = entry.get("kind", "archive")
    status = entry.get("status", "")
    if kind == "archive":
        if status == "failed":
            errs = entry.get("errors") or []
            if errs:
                return _trim_summary(errs[0].get("error") or errs[0].get("detail") or ("Hata" if tr else "Error"))
            return "Hata oluştu" if tr else "Failed"
        if status == "skipped_unconfigured":
            return "Model ayarlanmadı" if tr else "No model configured"
        if status in ("skipped_no_state_db", "skipped_no_sources"):
            return "Sohbet bulunamadı" if tr else "No conversations found"
        parts = []
        created = int(entry.get("created") or 0)
        updated = int(entry.get("updated") or 0)
        staged = int(entry.get("staged") or 0)
        errs = len(entry.get("errors") or [])
        scanned = int(entry.get("scanned") or 0)
        if created:
            parts.append(f"+{created} yeni" if tr else f"+{created} new")
        if updated:
            parts.append(f"{updated} güncel" if tr else f"{updated} updated")
        if staged:
            parts.append(f"{staged} onayda" if tr else f"{staged} pending")
        if errs:
            parts.append(f"{errs} hata" if tr else f"{errs} error(s)")
        if not parts:
            if scanned:
                return f"{scanned} oturum · değişiklik yok" if tr else f"{scanned} scanned · no changes"
            return "Yeni sohbet yok" if tr else "No new sessions"
        return ", ".join(parts)
    if kind in ("local_backup", "drive_backup") and status == "verified" and "snapshot_fresh" in entry:
        return _snapshot_label(entry, language) + " · " + _fmt_time(entry.get("snapshot_created_at"), language)
    if kind == "local_backup":
        if status == "verified":
            return entry.get("archive") or ("Doğrulandı" if tr else "Verified ZIP")
        return _trim_summary(entry.get("error") or status)
    if kind == "drive_backup":
        if status == "verified":
            if entry.get("reused_existing"):
                return "Drive kopyası doğrulandı" if tr else "Existing Drive copy verified"
            return entry.get("archive") or ("Drive'a yüklendi" if tr else "Uploaded to Drive")
        return _trim_summary(entry.get("detail") or entry.get("error") or status)
    return status


def file_segments(entry: dict, language: str = "en", *, additions: dict | None = None) -> list[tuple[str, str]]:
    """Render only the selected run's receipt. Never infer a historical change from a live file."""
    tr = language == "tr"
    out: list[tuple[str, str]] = []
    dry = entry.get("dry_run") or entry.get("status") == "dry_run"
    sources = entry.get("file_sources")
    if not isinstance(sources, dict):
        sources = {}
    if dry:
        out.append(("Önizleme · Kasaya yazılmadı\n" if tr else "Preview · No vault writes\n", "warn"))
    for key, title in (
        ("created", "Yeni dosyalar" if tr else "New files"),
        ("updated", "Güncellenen dosyalar" if tr else "Updated files"),
        ("staged", "İncelemeye ayrılan taslaklar" if tr else "Drafts sent for review"),
    ):
        raw = entry.get(key + "_notes") or []
        names = [p for p in raw if isinstance(p, str) and p.strip()]
        missing = max(0, int(entry.get(key) or 0) - len(names))
        if key != "staged":
            names = list(dict.fromkeys(names))
        total = len(names) + missing
        if not total:
            continue
        draft = key == "staged"
        out.append((f"{title} · {total}\n", "warn" if draft else "ok"))
        if draft:
            out.append(("Bu taslaklar bakım sırasında kasaya yazılmadı.\n" if tr
                        else "These drafts were not written to the vault during this run.\n", "muted"))
        for path in names:
            if draft:
                out.append((f"• {path}\n", "label"))
                continue
            out.append((path.replace("\\", "/").rsplit("/", 1)[-1] + "\n", "label"))
            clients = sources.get(path)
            if not isinstance(clients, list):
                clients = []
            labels = [_CLIENT_NAMES[k] for k in clients if isinstance(k, str) and k in _CLIENT_NAMES]
            if labels:
                out.append((" · ".join(labels) + "  ·  ", "source"))
            out.append((path + "\n", "muted"))
            if additions is None or dry:
                continue
            lines = additions.get((key, path), [])
            if not lines:
                out.append(("Bu kayıt için eklenen metin bilgisi yok.\n" if tr else
                            "No added text was recorded for this file.\n", "muted"))
            for line in lines:
                if line:
                    text = line.removeprefix("- ").removeprefix("* ")
                    out.append((f"+  {text}\n", "addition"))
            if None in lines:
                out.append(("Bazı satırlar değişmiş veya artık okunamıyor.\n" if tr else
                            "Some lines have changed or are no longer available.\n", "warn"))
            out.append(("\n", "muted"))
        if missing:
            out.append((f"{missing} kayıt için ayrıntı saklanmamış.\n" if tr
                        else f"Details were not retained for {missing} entries.\n", "muted"))
        out.append(("\n", "normal"))
    if not out:
        out.append(("Bu bakımda dosya değişikliği veya yeni taslak kaydedilmedi." if tr
                    else "No file changes or new drafts were recorded for this run.", "muted"))
    return out


def detail_segments(entry: dict, language: str = "en", *, files_only: bool = False,
                    additions: dict | None = None) -> list[tuple[str, str]]:
    """Build structured (text, style_tag) segments explaining every detail of a maintenance run."""
    tr = language == "tr"
    kind = entry.get("kind", "archive")
    status = str(entry.get("status") or "unknown")
    cat = status_category(status)
    trig_text = ("Manuel çalıştırma" if tr else "Manual run") if entry.get("trigger") == "manual" else (
        "Zamanlanmış görev" if tr else "Scheduled run"
    )
    kind_labels = {
        "archive": "Sohbet Arşivi Bakımı" if tr else "Conversation Archive Maintenance",
        "local_backup": "Yerel Kasa Yedeği" if tr else "Local Vault Backup",
        "drive_backup": "Google Drive Yedeği" if tr else "Google Drive Backup",
    }
    status_labels = {
        "completed": "Başarılı" if tr else "Completed",
        "completed_with_errors": "Uyarı / hatalarla tamamlandı" if tr else "Completed with errors",
        "verified": "Başarılı (Doğrulandı)" if tr else "Verified",
        "held": "Doğrulama geçemedi (Önceki yedek korundu)" if tr else "Verification failed (Previous backup kept)",
        "failed": "Başarısız" if tr else "Failed",
        "skipped_unconfigured": "Atlandı (Bakım modeli ayarlı değil)" if tr else "Skipped (No maintenance model configured)",
        "skipped_no_state_db": "Atlandı (Sohbet bulunamadı)" if tr else "Skipped (No conversations found)",
        "skipped_no_sources": "Atlandı (Sohbet kaynağı bulunamadı)" if tr else "Skipped (No conversation sources found)",
        "dry_run": "Önizleme (Kasa değiştirilmedi)" if tr else "Dry run (No changes written)",
    }

    out: list[tuple[str, str]] = []
    if files_only and kind == "archive":
        out.append((("Dosyalar ve taslaklar\n" if tr else "Files and drafts\n"), "title"))
        stamp = _fmt_time(entry.get("finished_at") or entry.get("started_at"), language)
        out.append((f"{stamp} · {trig_text}\n\n", "muted"))
        return out + file_segments(entry, language, additions=additions)
    out.append((f"{kind_labels.get(kind, kind)}\n", "title"))
    out.append(((f"Durum: " if tr else "Status: "), "label"))
    out.append((f"{status_labels.get(status, status)}\n", cat))
    out.append(((f"Tetikleyici: " if tr else "Trigger: "), "label"))
    out.append((f"{trig_text}\n", "normal"))
    out.append(((f"Başlangıç / Bitiş: " if tr else "Started / Finished: "), "label"))
    out.append((f"{_fmt_time(entry.get('started_at'), language)}  →  {_fmt_time(entry.get('finished_at'), language)}  "
                f"({_fmt_duration(entry.get('duration_seconds'), language)})\n\n", "normal"))

    if kind in ("local_backup", "drive_backup"):
        timestamp = _fmt_time(entry.get("snapshot_created_at"), language)
        label = "Yerel anlık görüntü" if tr else "Local snapshot"
        out.append((f"{label} · {timestamp} · {_snapshot_label(entry, language)}\n",
                    "err" if entry.get("snapshot_fresh") is False else "normal"))

    if kind == "archive":
        model_desc = " / ".join(p for p in (entry.get("provider"), entry.get("model")) if p)
        if entry.get("effort"):
            model_desc += f" ({entry['effort']})"
        if model_desc:
            out.append((("Model: " if tr else "Model: "), "label"))
            out.append((f"{model_desc}\n", "normal"))
        sel = entry.get("sources_selected") or []
        scn = entry.get("sources_scanned") or ([] if not entry.get("source_client") else [entry["source_client"]])
        if sel:
            out.append((("Seçili kaynaklar: " if tr else "Selected sources: "), "label"))
            out.append((f"{', '.join(sel)}\n", "normal"))
        if scn:
            out.append((("Taranan kaynaklar: " if tr else "Sources scanned: "), "label"))
            out.append((f"{', '.join(scn)}\n", "normal"))
        if entry.get("profiles_scanned"):
            out.append((("Hermes profilleri: " if tr else "Hermes profiles: "), "label"))
            out.append((f"{', '.join(entry['profiles_scanned'])}\n", "normal"))
        if entry.get("openclaw_profiles_scanned"):
            out.append((("OpenClaw profilleri: " if tr else "OpenClaw profiles: "), "label"))
            out.append((f"{', '.join(entry['openclaw_profiles_scanned'])}\n", "normal"))

        out.append((("\nNELER DEĞİŞTİ\n" if tr else "\nWHAT CHANGED\n"), "section"))
        out.extend(file_segments(entry, language))
        counts = entry.get("rejection_counts")
        if isinstance(counts, dict) and counts:
            from .archive_maintenance import REJECTION_LABELS
            out.append(("Elenen öneriler\n" if tr else "Filtered proposals\n", "label"))
            for key, labels in REJECTION_LABELS.items():
                if type(counts.get(key)) is int and counts[key] > 0:
                    out.append((f"    {labels[tr]} ({counts[key]})\n", "normal"))
        out.append((("\nNELER DEĞİŞMEDİ / FİLTRELENDİ\n" if tr else "\nUNCHANGED / FILTERED\n"), "section"))
        out.append((
            (f"• Taranan / uygun oturum: {entry.get('scanned', 0)} / {entry.get('eligible_count', 0)}\n"
             f"• Değişiklik gerektirmeyen (NOOP): {entry.get('noop', 0)}\n"
             f"• Gizlilik / opt-out ile atlanan: {entry.get('opted_out', 0)}\n"
             f"• Maskelenen gizli veri (anahtar/parola): {entry.get('redactions', 0)}\n"
             f"• Kapıdan reddedilen teklifler (tekrar/temelsiz): {entry.get('rejected_proposals', 0)}\n")
            if tr else
            (f"• Sessions scanned / eligible: {entry.get('scanned', 0)} / {entry.get('eligible_count', 0)}\n"
             f"• No durable change (NOOP): {entry.get('noop', 0)}\n"
             f"• Skipped via opt-out: {entry.get('opted_out', 0)}\n"
             f"• Redacted secrets: {entry.get('redactions', 0)}\n"
             f"• Proposals filtered by grounding/echo gates: {entry.get('rejected_proposals', 0)}\n"),
            "normal",
        ))

        if entry.get("ignored_inputs"):
            n = entry["ignored_inputs"]
            out.append(((f"• Kullanıcı sohbeti içermeyen kayıtlar atlandı ({n}).\n"
                         if tr else f"• Skipped logs without a user conversation ({n}).\n"), "normal"))
        if entry.get("deferred"):
            n = entry["deferred"]
            out.append(((f"• Bu turda {n} kayıt incelenmedi. Sonraki bakımda tarih aralığına girenler tekrar değerlendirilir.\n"
                         if tr else f"• {n} logs remain unchecked. Later runs consider those still in the lookback window.\n"), "warn"))
        check = entry.get("note_review")
        if check and check.get("partial"):
            out.append(("Güncellik kontrolü tamamlanamadı.\n" if tr else "The consistency check was incomplete.\n", "warn"))
        elif check and check.get("count"):
            count = check["count"]
            out.append(((f"• {count} notu gözden geçirin. Hafıza → Projeler → İncele ile kaynakları karşılaştırın.\n"
                         if tr else f"• Check {count} notes in Memory → Projects → Review to compare sources.\n"), "warn"))

        errs = entry.get("errors") or []
        out.append((("\nHATALAR VE NEDENLERİ\n" if tr else "\nERRORS & CAUSES\n"), "section"))
        if entry.get("quota_exhausted"):
            out.append((
                ("Sağlayıcı kota / hız sınırına (HTTP 429) ulaşıldığı için bakım erken durduruldu. "
                 "İşlenmeyen oturumların imleci ilerletilmedi; bir sonraki bakımda kaldığı yerden devam eder.\n"
                 if tr else
                 "Maintenance stopped early due to provider quota / rate limit (HTTP 429). "
                 "Unprocessed session cursors were preserved and will resume automatically on the next run.\n"),
                "warn",
            ))
        if not errs:
            out.append((("Hata oluşmadı.\n" if tr else "No errors occurred.\n"), "ok"))
        else:
            for idx, err in enumerate(errs, start=1):
                who = " / ".join(str(err[k]) for k in ("profile", "session") if err.get(k))
                msg = str(err.get("error") or "")
                det = str(err.get("detail") or "")
                line = f"{idx}. " + (f"[{who}] " if who else "") + msg
                if det and det not in msg:
                    line += f" — {det}"
                out.append((line + "\n", "err"))

        delivery = entry.get("report_delivery")
        if delivery:
            out.append((("\nRAPOR TESLİMİ\n" if tr else "\nREPORT DELIVERY\n"), "section"))
            pending = "Hermes teslimi henüz doğrulamadı. Durumu görmek için Yenile’ye basın." if tr else (
                "Hermes has not confirmed delivery yet. Select Refresh to check again.")
            label = {"delivered": "Teslim edildi" if tr else "Delivered",
                     "queued": pending, "claimed": pending, "queued_or_unverified": pending,
                     "unverified": "Teslim doğrulanamadı" if tr else "Delivery unconfirmed",
                     "failed": "Teslim başarısız" if tr else "Delivery failed",
                     "ambiguous": "Teslim doğrulanamadı" if tr else "Delivery unconfirmed",
                     "skipped": "Gönderilmedi" if tr else "Not sent"}.get(delivery.get("status"), "")
            out.append((f"{delivery.get('target', '')} · {label}\n", "muted"))

    elif kind == "local_backup":
        out.append((("\nYEDEK ÖZETİ\n" if tr else "\nBACKUP DETAILS\n"), "section"))
        if entry.get("archive"):
            out.append((f"• ZIP: {entry['archive']}\n", "normal"))
        if isinstance(entry.get("bytes"), int):
            mb = entry["bytes"] / (1024 * 1024)
            out.append(((f"• Boyut: {mb:.2f} MB\n" if tr else f"• Size: {mb:.2f} MB\n"), "normal"))
        rev = entry.get("review") or {}
        if rev.get("status"):
            out.append(((f"• Taslak kuyruğu yedeği: {rev['status']}\n" if tr
                         else f"• Pending Notes backup: {rev['status']}\n"),
                        "ok" if rev["status"] == "verified" else "err"))
        if entry.get("error"):
            out.append((("\nHATA NEDENİ\n" if tr else "\nERROR CAUSE\n"), "section"))
            out.append((f"{entry['error']}" + (f" — {entry['detail']}" if entry.get("detail") else "") + "\n", "err"))
        else:
            out.append((("\nHata oluşmadı. Kasa notları değiştirilmedi.\n" if tr
                         else "\nNo errors occurred. Vault notes were untouched.\n"), "ok"))

    elif kind == "drive_backup":
        out.append((("\nGOOGLE DRIVE YEDEK ÖZETİ\n" if tr else "\nGOOGLE DRIVE BACKUP DETAILS\n"), "section"))
        if entry.get("archive"):
            out.append((f"• ZIP: {entry['archive']}\n", "normal"))
        if isinstance(entry.get("bytes"), int):
            mb = entry["bytes"] / (1024 * 1024)
            out.append(((f"• Boyut: {mb:.2f} MB\n" if tr else f"• Size: {mb:.2f} MB\n"), "normal"))
        if entry.get("folder_id"):
            out.append(((f"• Drive klasörü: {entry['folder_id']}\n" if tr
                         else f"• Drive folder: {entry['folder_id']}\n"), "normal"))
        if entry.get("reused_existing"):
            out.append((("• Aynı doğrulanmış kopya Drive'da zaten mevcuttu; tekrar yüklenmedi.\n" if tr
                         else "• Identical verified snapshot was already present on Drive; duplicate upload skipped.\n"), "muted"))
        if isinstance(entry.get("rotated"), int) and entry["rotated"] > 0:
            out.append(((f"• Eski kopyalardan {entry['rotated']} adet temizlendi.\n" if tr
                         else f"• Pruned {entry['rotated']} older remote snapshot(s).\n"), "muted"))
        if entry.get("error") or entry.get("detail"):
            out.append((("\nHATA NEDENİ\n" if tr else "\nERROR CAUSE\n"), "section"))
            msg = str(entry.get("error") or "")
            det = str(entry.get("detail") or "")
            out.append((f"{msg}" + (f" — {det}" if det and det not in msg else "") + "\n", "err"))
        else:
            out.append((("\nHata oluşmadı.\n" if tr else "\nNo errors occurred.\n"), "ok"))

    return out
