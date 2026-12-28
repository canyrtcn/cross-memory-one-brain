"""Persistent vault-scoped maintenance history across archive runs, local backups, and Drive backups."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from uuid import uuid4

from payload.scripts import vault_backup
from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import ReviewError, filesafe, private_directory, read_private, replace_private

MAX_HISTORY = 250
KINDS = ("archive", "local_backup", "drive_backup")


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
            "eligible_count", "scanned", "created", "updated", "staged",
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
        if isinstance(raw.get("rejection_counts"), dict):
            from .archive_maintenance import REJECTION_LABELS
            counts = raw["rejection_counts"]
            entry["rejection_counts"] = {key: counts[key] for key in REJECTION_LABELS
                                         if type(counts.get(key)) is int and counts[key] > 0}
        entry["errors"] = _clean_errors(raw.get("errors"))
        if raw.get("error") and not entry["errors"]:
            entry["errors"].append({"error": str(raw["error"])[:200], "detail": str(raw.get("detail") or "")[:300]})
        if isinstance(raw.get("report_delivery"), dict):
            entry["report_delivery"] = {
                k: str(v)[:200] for k, v in raw["report_delivery"].items() if k in ("status", "target", "detail", "reason")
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

    seen_keys = {
        (e.get("kind"), e.get("finished_at") or e.get("started_at"))
        for e in entries
    }
    for legacy in _legacy_receipt_entries(vault, state_root):
        sig = (legacy.get("kind"), legacy.get("finished_at") or legacy.get("started_at"))
        if sig not in seen_keys:
            seen_keys.add(sig)
            entries.append(legacy)

    if kind and kind in KINDS:
        entries = [e for e in entries if e.get("kind") == kind]

    entries.sort(key=lambda e: str(e.get("finished_at") or e.get("started_at") or ""), reverse=True)
    return entries[:max(1, limit)]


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


def detail_segments(entry: dict, language: str = "en") -> list[tuple[str, str]]:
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
        created_notes = entry.get("created_notes") or []
        updated_notes = entry.get("updated_notes") or []
        staged_notes = entry.get("staged_notes") or []
        created_n = int(entry.get("created") or len(created_notes))
        updated_n = int(entry.get("updated") or len(updated_notes))
        staged_n = int(entry.get("staged") or len(staged_notes))
        counts = entry.get("rejection_counts")
        if isinstance(counts, dict) and counts:
            from .archive_maintenance import REJECTION_LABELS
            out.append(("Elenen öneriler\n" if tr else "Filtered proposals\n", "label"))
            for key, labels in REJECTION_LABELS.items():
                if type(counts.get(key)) is int and counts[key] > 0:
                    out.append((f"    {labels[tr]} ({counts[key]})\n", "normal"))
        if not (created_n or updated_n or staged_n):
            out.append((("Bu bakımda kasada hiçbir not oluşturulmadı veya güncellenmedi.\n" if tr
                         else "No vault notes were created, updated, or queued in this run.\n"), "muted"))
        else:
            if created_n:
                out.append(((f"• Oluşturulan yeni notlar ({created_n}):\n" if tr
                             else f"• Created notes ({created_n}):\n"), "ok"))
                for p in created_notes:
                    out.append((f"    - {p}\n", "normal"))
            if updated_n:
                out.append(((f"• Güncellenen notlar ({updated_n}):\n" if tr
                             else f"• Updated notes ({updated_n}):\n"), "ok"))
                for p in updated_notes:
                    out.append((f"    - {p}\n", "normal"))
            if staged_n:
                out.append(((f"• Bekleyen Notlara (onaya) alınanlar ({staged_n}):\n" if tr
                             else f"• Staged in Pending Notes ({staged_n}):\n"), "warn"))
                for p in staged_notes:
                    out.append((f"    - {p}\n", "normal"))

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
            out.append((f"{delivery.get('target', '')}: {delivery.get('status', '')}"
                        + (f" ({delivery['detail']})" if delivery.get("detail") else "") + "\n", "muted"))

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
