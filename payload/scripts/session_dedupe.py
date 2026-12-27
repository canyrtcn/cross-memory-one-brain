"""Track completed Hermes messages and persist the maintenance queue.

Candidates include user and assistant messages. The limit applies after filtering
completed work. Use messages --upto-id to page over a fixed read-only interval.
Mark its completed boundary with --upto (older callers can use --seen-upto-id).
The --allow-latest option explicitly requests the legacy unbounded behavior.
An intact backup and committed journal entries recover lost watermarks. Invalid
state fails closed with exit 2. Prune keeps existing sessions and pending work.
"""
from __future__ import annotations

import argparse
import datetime as dt
import contextlib
import hashlib
import json
import math
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from .osb_platform import file_lock, hermes_home
else:
    from osb_platform import file_lock, hermes_home

def state_paths(home: Path) -> tuple[Path, Path, Path, Path]:
    state = Path(os.environ.get("OBSIDIAN_SESSION_STATE")
                 or home / "cache" / "obsidian_processed_sessions.json").expanduser()
    db = Path(os.environ.get("HERMES_STATE_DB") or home / "state.db").expanduser()
    return state, state.with_suffix(".lock"), Path(str(state) + ".bak"), db


STATE, LOCK, BAK, DB = state_paths(hermes_home())

SKIP_SOURCES = ("cron", "subagent")


class StateError(RuntimeError):
    pass


def _coerce(data) -> dict:
    """Accept documented legacy shapes, reject malformed records without dropping them."""
    if isinstance(data, list):
        if any(isinstance(x, bool) or not isinstance(x, (str, int)) or not str(x) for x in data):
            raise StateError("Invalid record in the legacy state list")
        data = {str(x): {"at": "", "note": "migrated"} for x in data}
    if not isinstance(data, dict):
        raise StateError("State must be a JSON object or list")
    data = dict(data)
    if "version" in data:
        if type(data.pop("version")) is not int:
            raise StateError("State version must be an integer")
    if "sessions" in data:
        inner = data.pop("sessions")
        if not isinstance(inner, dict):
            raise StateError("sessions must be a JSON object")
        for sid in inner.keys() & data.keys():
            if inner[sid] != data[sid]:
                raise StateError("Conflicting legacy state records")
        data = {**inner, **data}
    for sid, rec in data.items():
        if not isinstance(sid, str) or not sid or not isinstance(rec, dict) or "at" not in rec:
            raise StateError("Invalid session record in state")
        if rec["at"] is not None and not isinstance(rec["at"], str):
            raise StateError("State at must be a string or null")
        if rec.get("at"):
            try:
                dt.datetime.fromisoformat(rec["at"])
            except ValueError as exc:
                raise StateError("Invalid state at timestamp") from exc
        if "note" in rec and not isinstance(rec["note"], str):
            raise StateError("State note must be a string")
        if "seen_upto" in rec:
            wm = rec["seen_upto"]
            if (not isinstance(wm, dict) or set(wm) != {"id", "timestamp"}
                    or (wm["id"] is not None and (type(wm["id"]) is not int or wm["id"] < 1))
                    or type(wm["timestamp"]) not in (int, float)
                    or not math.isfinite(wm["timestamp"]) or wm["timestamp"] < 0):
                raise StateError("Invalid state seen_upto")
    return data


def _load() -> dict:
    """Load state or its backup and merge any newer committed journal watermarks.

    If neither file exists, recover from the journal or start with empty state.
    Fall back to the backup for invalid JSON. Accept legacy list records.
    """
    for path in (STATE, BAK):
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise StateError(f"Could not read state ({path.name}): {exc}") from exc
        try:
            data = _coerce(json.loads(raw))
            return _committed_watermarks(data)
        except ValueError:
            if path is STATE:
                continue          # Try the backup after invalid primary JSON.
            raise StateError("Both the state and its backup contain invalid JSON") from None
    if not STATE.exists() and not BAK.exists():
        return _committed_watermarks({})  # Recover committed watermarks when no state file exists.
    raise StateError("Could not read state and found no valid backup")   # fail-closed


def _committed_watermarks(data: dict) -> dict:
    """Recover newer watermarks from committed journal entries."""
    for rec in _load_work()["marks"].values():
        if rec["phase"] != "committed":
            continue
        sid, newer = rec["session_id"], rec["seen_upto"]
        old = _watermark(data.get(sid))
        advances = (newer["id"] > old["id"] if newer["id"] is not None and old["id"] is not None
                    else newer["timestamp"] > old["timestamp"])
        if advances:
            data[sid] = {"at": rec.get("at"), "note": rec.get("note", ""), "seen_upto": newer}
    return data


def _save(data: dict) -> None:
    temps = []
    def atomic(path, payload, *, binary=False):
        fd, name = tempfile.mkstemp(prefix=".sessions-", suffix=".tmp", dir=str(STATE.parent))
        temps.append(name)
        with os.fdopen(fd, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    try:
        _coerce(data)
        STATE.parent.mkdir(parents=True, exist_ok=True)
        # Preserve PREVIOUS valid state, never the incoming payload.
        if STATE.exists():
            previous = STATE.read_bytes()
            try:
                _coerce(json.loads(previous.decode("utf-8")))
            except (ValueError, StateError):
                previous = None  # recovered .bak must remain intact
            if previous is not None:
                atomic(BAK, previous, binary=True)
        atomic(STATE, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True))
    except OSError as exc:
        raise StateError(f"Could not write state: {exc}") from exc
    finally:
        for name in temps:
            with contextlib.suppress(OSError):
                Path(name).unlink(missing_ok=True)


def _watermark(rec):
    if rec is None:
        return {"id": None, "timestamp": 0.0}
    if "seen_upto" in rec:
        return rec["seen_upto"]
    # Historical `at` was local wall clock, not UTC.
    stamp = dt.datetime.fromisoformat(rec["at"]).timestamp() if rec.get("at") else 0.0
    return {"id": None, "timestamp": stamp}


WORKFLOW = (
    "P1: seen_upto includes assistant replies. Read BOTH user and assistant pages to exhaustion "
    "within seen_from/seen_upto, including reply_only candidates; mark the last completed message, "
    "not just the last user message. Before EACH vault write call operation --operation-id <operation_id> "
    "--key <stable-step-key> --phase begin --target <note-path> --note <intended-effect>. "
    "If action=NOOP, skip that write; if action=RECONCILE, re-read and verify before completing only "
    "the missing effect. After read-back verification call the same operation with --phase done. "
    "Never mark while a step is unverified. Candidates are durably queued until marked, even past 14 days."
)


WORKFLOW += (
    " Critical-fact coverage is mandatory: inventory people/events/dates/quantities/decisions/places/health "
    "from user messages and completed assistant replies; preserve outcomes, uncertainty and attribution. "
    "Use minimal source quotes with message IDs in a local evidence ledger, never raw transcripts in notes. "
    "Compare every retained fact with an exact span from complete MCP read-back using coverage_gate.py; "
    "also review semantic entailment and facts absent from the inventory. The mechanical receipt alone "
    "does not prove completeness. Missing critical facts keep the operation pending. A short bullet is "
    "not a detail cap: split the event across atomic dated bullets in an existing events/history section. "
    "Never promote an assistant proposal to an accepted decision or a recording date to an event date. "
    "quarantined_count means sources awaiting review, NOT processed sessions; do not mark them. "
    "A legitimate one-shot needs its exact reviewed ID in obsidian_source_overrides.json allow_sessions."
)


def _load_work() -> dict:
    """The queue and journal never expire and never silently fall back to stale data."""
    try:
        data = json.loads(Path(str(STATE) + ".work.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "pending": {}, "operations": {}, "marks": {}}
    except (OSError, ValueError) as exc:
        raise StateError(f"Could not read the operation journal or queue: {exc}") from exc
    if (not isinstance(data, dict) or data.get("version") != 1
            or not isinstance(data.get("pending"), dict) or not isinstance(data.get("operations"), dict)):
        raise StateError("Invalid operation journal or queue schema")
    if not isinstance(data.setdefault("marks", {}), dict):
        raise StateError("Invalid mark journal schema")
    for key, rec in data["marks"].items():
        if (not isinstance(key, str) or not isinstance(rec, dict)
                or not isinstance(rec.get("session_id"), str)
                or rec.get("phase") not in ("started", "committed")):
            raise StateError("Invalid mark journal record")
        _coerce({rec["session_id"]: {"at": None, "seen_upto": rec.get("seen_upto")}})
    for sid, rec in data["pending"].items():
        if (not isinstance(sid, str) or not isinstance(rec, dict) or type(rec.get("upto")) is not int
                or rec["upto"] < 1 or not isinstance(rec.get("operation_id"), str)):
            raise StateError("Invalid queue record")
    for oid, rec in data["operations"].items():
        if (not isinstance(oid, str) or not isinstance(rec, dict)
                or not isinstance(rec.get("session_id"), str) or type(rec.get("upto")) is not int
                or rec["upto"] < 1 or rec.get("phase") not in ("pending", "mark_started", "marked")
                or not isinstance(rec.get("steps"), dict)):
            raise StateError("Invalid operation journal record")
        for key, step in rec["steps"].items():
            if (not isinstance(key, str) or not isinstance(step, dict)
                    or step.get("phase") not in ("started", "verified")
                    or not isinstance(step.get("target"), str) or not isinstance(step.get("note"), str)):
                raise StateError("Invalid operation step")
    for sid, rec in data["pending"].items():
        op = data["operations"].get(rec["operation_id"])
        if op is None or op["session_id"] != sid or op["upto"] != rec["upto"]:
            raise StateError("Queue and operation journal do not match")
    return data


def _save_work(data: dict) -> None:
    path = Path(str(STATE) + ".work.json")
    name = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".work-", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(name, path)
    except OSError as exc:
        raise StateError(f"Could not write the operation journal or queue: {exc}") from exc
    finally:
        if name:
            with contextlib.suppress(OSError):
                Path(name).unlink(missing_ok=True)


def _reconcile_work(work: dict, seen: dict) -> None:
    # A crash after the watermark write but before mark's journal commit must
    # never turn verified effects into fresh work on the next invocation.
    for rec in work["operations"].values():
        wm = _watermark(seen.get(rec["session_id"]))
        if wm["id"] is not None and wm["id"] >= rec["upto"]:
            rec["phase"] = "marked"
    for sid, rec in list(work["pending"].items()):
        wm = _watermark(seen.get(sid))
        if wm["id"] is not None and wm["id"] >= rec["upto"]:
            del work["pending"][sid]
    for rec in work["marks"].values():
        wm = _watermark(seen.get(rec["session_id"]))
        requested = rec["seen_upto"]
        if ((wm["id"] is not None and requested["id"] is not None and wm["id"] >= requested["id"])
                or (requested["id"] is None and wm["timestamp"] >= requested["timestamp"])):
            rec["phase"] = "committed"


def operation(oid: str, key: str, phase: str, target: str = "", note: str = "") -> int:
    if not oid or not key or phase not in ("begin", "done", "status"):
        raise StateError("Invalid operation ID, key, or phase")
    with file_lock(LOCK):
        work = _load_work()
        _reconcile_work(work, _load())
        rec = work["operations"].get(oid)
        if rec is None:
            raise StateError("Use the candidate's operation_id")
        step = rec["steps"].get(key)
        if step and ((target and step["target"] != target) or (note and step["note"] != note)):
            raise StateError("Use a separate operation key for each effect and target")
        if rec["phase"] == "marked" or (step and step["phase"] == "verified"):
            action = "NOOP"
        elif phase == "done":
            if step is None:
                raise StateError("Record begin before done")
            step["phase"] = "verified"
            action = "NOOP"
        elif step is not None:
            action = "RECONCILE"
        elif phase == "begin":
            if not target or not note:
                raise StateError("begin requires --target and --note")
            rec["steps"][key] = {"phase": "started", "target": target, "note": note}
            action = "WRITE"
        else:
            action = "NOT_STARTED"
        _save_work(work)
    _emit({"operation_id": oid, "key": key, "action": action, "step": rec["steps"].get(key)})
    return 0


def _db():
    return sqlite3.connect(DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)


def _emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        _emit({"error": message, "fail_closed": True})
        raise SystemExit(2)


def messages(sid: str, role: str = "all", after_id: int = 0, limit: int = 40,
             upto_id: int | None = None) -> int:
    """Return full message content in an ID page from one read snapshot."""
    if not sid or role not in ("user", "assistant", "tool", "all"):
        raise StateError("Missing session ID or invalid role")
    if after_id < 0 or limit < 1 or (upto_id is not None and upto_id < 0):
        raise StateError("after-id and upto-id must be nonnegative. limit must be positive")
    try:
        with contextlib.closing(_db()) as con:
            con.execute("BEGIN")
            if not con.execute("select 1 from sessions where id=?", (sid,)).fetchone():
                raise StateError("Session not found")
            where = "session_id=? and id>?"
            params = [sid, after_id]
            if role != "all":
                where += " and role=?"
                params.append(role)
            if upto_id is not None:
                where += " and id<=?"
                params.append(upto_id)
            # Page by message ID; content is returned in full without a character cap.
            rows = con.execute(
                "select id, role, timestamp, coalesce(content, '') from messages where " + where
                + " order by id asc limit ?", params + [limit]).fetchall()
            next_id = rows[-1][0] if rows else None
            more_params = params.copy()
            more_params[1] = next_id if next_id is not None else after_id
            exhausted = not bool(con.execute(
                "select 1 from messages where " + where + " order by id asc limit 1",
                more_params).fetchone())
            page = []
            for mid, msg_role, timestamp, content in rows:
                stamp = float(timestamp)
                if not math.isfinite(stamp) or stamp < 0 or not isinstance(content, str):
                    raise StateError("Invalid message timestamp or content")
                msg = {"id": mid, "role": msg_role, "timestamp": stamp, "content": content}
                page.append(msg)
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError) as exc:
        raise StateError(f"Message query failed: {exc}") from exc
    _emit({"session_id": sid, "role": role, "count": len(page),
           "exhausted": exhausted, "next_after_id": next_id, "messages": page})
    return 0


def check(sid: str) -> int:
    rec = _load().get(sid)
    _emit({"id": sid, "status": "SEEN" if rec is not None else "NEW", "at": (rec or {}).get("at")})
    return 0


def mark(ids: list[str], note: str = "", seen_upto_id: int | None = None,
         allow_latest: bool = False) -> int:
    if seen_upto_id is None and not allow_latest:
        raise StateError("Mark requires --upto. Use --allow-latest for the legacy behavior")
    ids = [i for i in dict.fromkeys(ids) if i]
    if not ids or (seen_upto_id is not None and len(ids) != 1):
        raise StateError("Mark requires one session ID when using --upto")
    if seen_upto_id is not None and seen_upto_id < 1:
        raise StateError("--upto must be positive")
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    watermarks = {}
    try:
        with contextlib.closing(_db()) if DB.exists() else contextlib.nullcontext(None) as con:
            overrides = _source_overrides()
            for sid in ids:
                source = con.execute("select source from sessions where id=?", (sid,)).fetchone() if con else None
                if source and source[0] not in SKIP_SOURCES and not _source_allowed(sid, source[0], overrides):
                    raise StateError("source quarantined; review exact session before marking")
                wm = {"id": None, "timestamp": time.time()}
                if con is not None:
                    row = con.execute(
                        "select id, timestamp from messages where session_id=? "
                        + ("and id=? " if seen_upto_id is not None else "")
                        + "order by id desc limit 1",
                        (sid, seen_upto_id) if seen_upto_id is not None else (sid,)).fetchone()
                    if row:
                        wm = {"id": row[0], "timestamp": row[1]}
                    elif seen_upto_id is not None:
                        raise StateError("Watermark message belongs to another session")
                elif seen_upto_id is not None:
                    raise StateError("Could not verify the watermark because state.db is missing")
                watermarks[sid] = wm
    except (sqlite3.Error, OSError) as exc:
        raise StateError(f"Watermark query failed: {exc}") from exc
    with file_lock(LOCK):
        data = _load()
        work = _load_work()
        _reconcile_work(work, data)
        for sid in ids:
            pending = work["pending"].get(sid)
            if pending and (watermarks[sid]["id"] is None or watermarks[sid]["id"] > pending["upto"]):
                raise StateError("Mark cannot exceed the fixed queue boundary")
        marking = []
        for oid, rec in work["operations"].items():
            if rec["session_id"] in ids and rec["phase"] != "marked":
                if any(s["phase"] != "verified" for s in rec["steps"].values()):
                    raise StateError("Mark blocked by an unverified operation step. Re-read and reconcile")
                if rec["upto"] <= (watermarks[rec["session_id"]]["id"] or 0):
                    rec["phase"] = "mark_started"
                    marking.append(oid)
        # Trace BEFORE committing the watermark; replay reconciles either side
        # of a crash without reapplying verified note changes.
        mark_ids = []
        for sid in ids:
            mid = hashlib.sha256(json.dumps([sid, watermarks[sid]], sort_keys=True).encode()).hexdigest()[:24]
            work["marks"].setdefault(mid, {"session_id": sid, "seen_upto": watermarks[sid],
                                           "phase": "started", "at": stamp, "note": note[:160]})
            mark_ids.append(mid)
        _save_work(work)
        for sid in ids:
            old, new = _watermark(data.get(sid)), watermarks[sid]
            if old["id"] is not None and new["id"] is not None:
                if old["id"] > new["id"]:
                    continue  # concurrent older worker must not move the watermark backwards
            elif old["timestamp"] > new["timestamp"]:
                continue
            data[sid] = {"at": stamp, "note": note[:160], "seen_upto": new}
        _save(data)
        _reconcile_work(work, data)
        _save_work(work)
    result = {"marked": ids, "count": len(ids), "total": len(data),
              "operations_marked": marking, "mark_ids": mark_ids}
    if seen_upto_id is None:
        result["warning"] = "No --upto supplied. Used the latest message"
    _emit(result)
    return 0


def filt(ids: list[str]) -> int:
    data = _load()
    new = [i for i in ids if i and i not in data]
    _emit({"requested": len(ids), "new": new, "seen": len(ids) - len(new)})
    return 0


def show() -> int:
    data = _load()
    rows = sorted(((k, v) for k, v in data.items() if isinstance(v, dict)),
                  key=lambda kv: kv[1].get("at") or "", reverse=True)[:20]
    for sid, rec in rows:
        print(f"{rec.get('at', '?')}  {sid}  {rec.get('note', '')}")
    print(f"Total: {len(data)}")
    return 0



_CHAT_SOURCES = frozenset({"local", "cli", "telegram", "desktop", "tui"})


def _source_overrides():
    path = STATE.with_name("obsidian_source_overrides.json")
    if not path.exists():
        return {"allow": set(), "deny": set()}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or set(data) - {"allow_sessions", "deny_sessions"}:
            raise ValueError("invalid override keys")
        result = {}
        for kind in ("allow", "deny"):
            ids = data.get(kind + "_sessions", [])
            if not isinstance(ids, list) or any(not isinstance(s, str) or not s for s in ids):
                raise ValueError("invalid session override")
            result[kind] = set(ids)
        return result
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise StateError("source override file invalid; fail closed") from exc


def _source_allowed(sid, source, overrides, include_cron=False):
    return sid not in overrides["deny"] and (sid in overrides["allow"] or source in _CHAT_SOURCES
            or (include_cron and source in SKIP_SOURCES))


def candidates(since: str | None, idle_min: int, limit: int, include_cron: bool,
               window_days: int = 0) -> int:
    with file_lock(LOCK):
        return _candidates_locked(since, idle_min, limit, include_cron, window_days)


def _candidates_locked(since: str | None, idle_min: int, limit: int, include_cron: bool,
                       window_days: int) -> int:
    """Read in SQL pages; apply limit only AFTER message-watermark filtering."""
    if not DB.exists():
        raise StateError("state.db not found")
    if limit < 1 or idle_min < 0 or window_days < 0:
        raise StateError("Use a positive limit and nonnegative idle time and window")
    try:
        baseline = (dt.datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
                    if since is not None else float("-inf"))
    except ValueError as exc:
        raise StateError("--since must use YYYY-MM-DD") from exc
    now = time.time()
    cutoff = max(baseline, now - window_days * 86400) if window_days else baseline
    # idle_min == 0 -> no recency filter at all (process sessions as soon as
    # they have new messages; the message watermark keeps this idempotent).
    idle_epoch = None if idle_min == 0 else now - idle_min * 60
    seen = _load()
    work = _load_work()
    _reconcile_work(work, seen)
    selected = []
    eligible = outside = outside_messages = seen_count = 0
    overrides = _source_overrides()
    quarantined = []
    work.setdefault("quarantine", {})
    try:
        with contextlib.closing(_db()) as con:
            con.row_factory = sqlite3.Row
            con.execute("BEGIN")  # one consistent read snapshot across pages
            offset = 0
            while True:
                sql = ("select id, title, source, message_count, started_at, last_activity_at "
                       "from sessions where 1=1")
                params = []
                if idle_epoch is not None:
                    sql += " and coalesce(last_activity_at, ended_at, started_at) <= ?"
                    params.append(idle_epoch)
                if not include_cron:
                    sql += " and coalesce(source, '') not in (?,?)"
                    params += list(SKIP_SOURCES)
                sql += " order by coalesce(last_activity_at, ended_at, started_at), id limit 256 offset ?"
                rows = con.execute(sql, params + [offset]).fetchall()
                if not rows:
                    break
                offset += len(rows)
                for row in rows:
                    wm = _watermark(seen.get(row["id"]))
                    guard = "id > ?" if wm["id"] is not None else "timestamp > ?"
                    value = wm["id"] if wm["id"] is not None else wm["timestamp"]
                    pending = work["pending"].get(row["id"])
                    upper = " and id<=?" if pending else ""
                    args = [row["id"], value] + ([pending["upto"]] if pending else [])
                    unseen = con.execute(
                        "select id, timestamp, role from messages where session_id=? "
                        "and role in ('user', 'assistant') and " + guard + upper + " order by id", args).fetchall()
                    if not unseen:
                        seen_count += int(row["id"] in seen)
                        continue
                    new = [m for m in unseen if m["role"] == "user"]
                    in_window = [m for m in new if m["timestamp"] >= cutoff]
                    expired = [m for m in new if baseline <= m["timestamp"] < cutoff]
                    outside_messages += len(expired)
                    reply_in_window = any(m["role"] == "assistant" and m["timestamp"] >= cutoff for m in unseen)
                    if not pending and not in_window and not reply_in_window:
                        outside += int(bool(expired))
                        continue
                    if not _source_allowed(row["id"], row["source"], overrides, include_cron):
                        rec = {"source": row["source"], "upto": unseen[-1]["id"],
                               "reason": "non-chat source requires explicit session review"}
                        work["quarantine"][row["id"]] = rec
                        quarantined.append({"id": row["id"], **rec})
                        continue  # Keep pending/seen watermarks unchanged; never claim processed.
                    work["quarantine"].pop(row["id"], None)
                    upto = {"id": unseen[-1]["id"], "timestamp": unseen[-1]["timestamp"]}
                    # Queue EVERY eligible session, including those beyond the
                    # output limit. Its fixed boundary survives the rolling window.
                    if pending is None:
                        oid = hashlib.sha256(json.dumps([row["id"], wm, upto], sort_keys=True).encode()).hexdigest()[:24]
                        pending = {"upto": upto["id"], "operation_id": oid}
                        work["pending"][row["id"]] = pending
                        work["operations"][oid] = {"session_id": row["id"], "upto": upto["id"],
                                                   "phase": "pending", "steps": {}}
                    oid = pending["operation_id"]
                    eligible += 1
                    if len(selected) < limit:
                        rec = dict(row)
                        rec.update(seen_from=wm, seen_upto=upto,
                                   new_user_messages=len(new), outside_window_messages=len(expired),
                                   new_assistant_messages=len(unseen) - len(new), reply_only=not bool(new),
                                   operation_id=oid, operation_steps=work["operations"][oid]["steps"])
                        selected.append(rec)
    except sqlite3.Error as exc:
        raise StateError(f"state.db query failed: {exc}") from exc
    _save_work(work)
    _emit({"since": since, "window_days": window_days, "idle_min": idle_min,
           "count": len(selected), "ids": [r["id"] for r in selected], "sessions": selected,
           "eligible_count": eligible, "deferred_count": eligible - len(selected),
           "seen_count": seen_count, "outside_window_count": outside,
           "outside_window_message_count": outside_messages,
           "pending_count": len(work["pending"]),
            "quarantined_count": len(quarantined), "quarantine_sample": quarantined[:10],
            "workflow": WORKFLOW})
    return 0


def prune(days: int) -> int:
    """Remove aged records for missing sessions that have no pending work."""
    if days < 30:
        _emit({"error": "--days must be at least 30 to keep older sessions from appearing new"})
        return 2
    cutoff = (dt.datetime.now() - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with file_lock(LOCK):
        data = _load()
        if not DB.exists():
            raise StateError("Prune requires state.db. Watermarks were preserved")
        try:
            with contextlib.closing(_db()) as con:
                existing = {r[0] for r in con.execute("select id from sessions")}
        except sqlite3.Error as exc:
            raise StateError("Could not verify the sessions to prune") from exc
        pending = _load_work()["pending"]
        keep = {k: v for k, v in data.items()
                if k in existing or k in pending or (v.get("at") or "") >= cutoff}
        removed = len(data) - len(keep)
        _save(keep)
    _emit({"pruned": removed, "kept": len(keep)})
    return 0


def _review_queue(profile: Path):
    if __package__:
        from .review_queue import Queue
        from .vault_backup import SETTINGS_NAME, read_settings
    else:
        from review_queue import Queue
        from vault_backup import SETTINGS_NAME, read_settings

    settings = read_settings(profile / "scripts" / SETTINGS_NAME)
    if "vault" not in settings:
        raise StateError("The Hermes profile has no configured vault.")
    return Queue(Path(settings["vault"]))


def _review_proof(profile: Path, oid: str, vault_key: str) -> str:
    """Fingerprint one pending transcript interval while keeping its text on-device."""
    queue = _review_queue(profile)
    if queue.key != vault_key:
        raise StateError("The configured vault changed.")
    with file_lock(LOCK):
        work = _load_work()
        seen = _load()
        _reconcile_work(work, seen)
        operation = work["operations"].get(oid)
        if operation is None or operation["phase"] != "pending":
            raise StateError("This source interval is no longer pending.")
        sid, upto = operation["session_id"], operation["upto"]
        if work["pending"].get(sid, {}).get("operation_id") != oid:
            raise StateError("The queued source interval changed.")
        wm = _watermark(seen.get(sid))
        guard, baseline = ("id", wm["id"]) if wm["id"] is not None else ("timestamp", wm["timestamp"])
        proof = hashlib.sha256()
        with contextlib.closing(_db()) as con:
            con.execute("BEGIN")
            session = con.execute("select source from sessions where id=?", (sid,)).fetchone()
            if not session or not _source_allowed(sid, session[0], _source_overrides()):
                raise StateError("This source is unavailable or private.")
            prefix = json.dumps([sid, wm, upto, session[0]], ensure_ascii=True)
            proof.update(prefix.encode("ascii"))
            last = None
            for row in con.execute(
                "select id, role, content, timestamp from messages where session_id=? "
                "and role in ('user','assistant') and " + guard + ">? and id<=? order by id",
                (sid, baseline, upto),
            ):
                proof.update(json.dumps(row, ensure_ascii=True).encode("ascii") + b"\n")
                last = row[0]
            if last != upto:
                raise StateError("This source interval was truncated or withdrawn.")
        return proof.hexdigest()


def review_command(profile: Path, args) -> int:
    if __package__:
        from .review_queue import ReviewError, notify_desktop
    else:
        from review_queue import ReviewError, notify_desktop

    try:
        queue = _review_queue(profile)
        if args.cmd == "review-source":
            proof = _review_proof(profile, args.operation_id, args.vault_key)
            _emit({"sha256": proof})
        elif args.cmd == "stage-review":
            data = json.loads(sys.stdin.read(180_000))
            if not isinstance(data, dict) or set(data) != {"title", "body"}:
                raise ReviewError("Provide only title and body as JSON.")
            proof = _review_proof(profile, args.operation_id, queue.key)
            source = {"kind": "hermes", "profile": str(profile), "operation": args.operation_id, "sha256": proof}
            key, status = queue.add_with_status(data["title"], data["body"], source)
            _emit({"review_id": key, "status": status})
        elif args.cmd == "review-status":
            data = queue.read()
            items = [(key, item) for key, item in data["drafts"].items()
                     if item["source"].get("operation") == args.operation_id
                     and item["source"].get("profile") == str(profile)]
            if len(items) > 1:
                raise ReviewError("Multiple draft versions need review for this source.")
            if not items:
                _emit({"status": "unlisted"})
            else:
                key, item = items[0]
                if item["source"]["sha256"] != _review_proof(profile, args.operation_id, queue.key):
                    raise ReviewError("The reviewed archive source changed.")
                _emit({"status": item["status"], "review_id": key,
                       "path": (item.get("approval") or {}).get("path")})
        else:
            data = queue.read()
            ids = ["draft:" + key for key, item in data["drafts"].items() if item["status"] == "pending"]
            count, sent = queue.notification(ids, notify_desktop)
            _emit({"pending_count": len(ids), "notification_attempted": bool(count),
                   "notification_sent": sent})
    except (ReviewError, StateError, OSError, ValueError, sqlite3.Error) as error:
        message = str(error) if isinstance(error, (ReviewError, StateError)) else "Could not read the review inputs."
        _emit({"error": message, "fail_closed": True})
        return 2
    return 0



def main() -> int:
    global STATE, LOCK, BAK, DB

    sys.stdout.reconfigure(encoding="utf-8")
    ap = _Parser(description=__doc__.splitlines()[0])
    ap.add_argument("--hermes-home", type=Path, help="Hermes profile directory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("session_id")
    m = sub.add_parser("mark")
    m.add_argument("--id", default="")
    m.add_argument("--ids", default="")
    m.add_argument("--note", default="")
    boundary = m.add_mutually_exclusive_group()
    boundary.add_argument("--allow-latest", action="store_true", help="Explicitly use the latest message (legacy behavior)")
    boundary.add_argument("--upto", "--seen-upto-id", dest="seen_upto_id", type=int, default=None)
    ms = sub.add_parser("messages")
    ms.add_argument("--id", required=True)
    ms.add_argument("--role", choices=("user", "assistant", "tool", "all"), default="all")
    ms.add_argument("--after-id", type=int, default=0)
    ms.add_argument("--limit", type=int, default=40)
    ms.add_argument("--upto-id", type=int, default=None, help="Last message ID to include (default: unbounded)")
    op = sub.add_parser("operation")
    op.add_argument("--operation-id", required=True)
    op.add_argument("--key", required=True)
    op.add_argument("--phase", required=True, choices=("begin", "done", "status"))
    op.add_argument("--target", default="")
    op.add_argument("--note", default="")
    f = sub.add_parser("filter"); f.add_argument("--ids", default=""); f.add_argument("--stdin", action="store_true")
    ca = sub.add_parser("candidates")
    ca.add_argument("--since", help="Optional start date in UTC (YYYY-MM-DD)")
    ca.add_argument("--idle-min", type=int, default=0,
                    help="Minimum idle time in minutes (0 includes every session with new messages)")
    ca.add_argument("--limit", type=int, default=500)
    ca.add_argument("--include-cron", action="store_true")
    ca.add_argument("--window-days", type=int, default=14)
    sub.add_parser("list")
    p = sub.add_parser("prune"); p.add_argument("--days", type=int, default=365)
    stage = sub.add_parser("stage-review", help="Stage an eligible draft from JSON on standard input")
    stage.add_argument("--operation-id", required=True)
    proof = sub.add_parser("review-source", help=argparse.SUPPRESS)
    proof.add_argument("--operation-id", required=True)
    proof.add_argument("--vault-key", required=True)
    status = sub.add_parser("review-status", help="Show whether an interval has a draft")
    status.add_argument("--operation-id", required=True)
    sub.add_parser("review-notify", help="Send one count-only review notification")
    a = ap.parse_args()
    profile = (a.hermes_home or hermes_home()).expanduser().resolve()
    if a.cmd in ("stage-review", "review-source", "review-status", "review-notify"):
        # Review proofs must use this profile's own source database and journal.
        STATE = profile / "cache" / "obsidian_processed_sessions.json"
        LOCK, BAK, DB = STATE.with_suffix(".lock"), Path(str(STATE) + ".bak"), profile / "state.db"
        return review_command(profile, a)
    if a.hermes_home is not None:
        STATE, LOCK, BAK, DB = state_paths(a.hermes_home.expanduser().resolve())
    try:
        if a.cmd == "check":
            return check(a.session_id)
        if a.cmd == "messages":
            return messages(a.id, a.role, a.after_id, a.limit, a.upto_id)
        if a.cmd == "mark":
            ids = [x.strip() for x in (a.ids or a.id).split(",") if x.strip()]
            return mark(ids, a.note, a.seen_upto_id, a.allow_latest)
        if a.cmd == "operation":
            return operation(a.operation_id, a.key, a.phase, a.target, a.note)
        if a.cmd == "filter":
            ids = [x.strip() for x in a.ids.split(",") if x.strip()]
            if a.stdin:
                raw = sys.stdin.read()
                if not raw.strip():
                    _emit({"error": "Standard input is empty", "fail_closed": True})
                    return 2
                try:
                    payload = json.loads(raw)
                except ValueError as exc:
                    _emit({"error": f"Could not parse JSON from standard input: {exc}", "fail_closed": True})
                    return 2
                if isinstance(payload, list):
                    ids = payload
                elif isinstance(payload, dict) and isinstance(payload.get("ids"), list):
                    ids = payload["ids"]
                else:
                    _emit({"error": "Provide a list or {ids: [...]} on standard input", "fail_closed": True})
                    return 2
            return filt([str(i) for i in ids])
        if a.cmd == "candidates":
            return candidates(a.since, a.idle_min, a.limit, a.include_cron, a.window_days)
        if a.cmd == "list":
            return show()
        if a.cmd == "prune":
            return prune(a.days)
    except (StateError, OSError) as exc:
        _emit({"error": str(exc), "fail_closed": True})
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
