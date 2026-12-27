"""Read-only vault review. Keep volatile feedback, receipts and rollback checks out of the cache."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
import hashlib
from heapq import nlargest
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex

if __package__:
    from . import knowledge_schema as schema, project_bindings as pb, vault_ops as ops
else:
    import project_bindings as pb
    import vault_ops as ops
    schema = ops._knowledge_schema

from review_queue import read_private

_CACHE_LIMIT = 8 * 1024 * 1024
_SAMPLE = 10


def fingerprint(vault):
    """Strict scan, including filenames, file identity, size, nanosecond times and protection."""
    policy = ops._protection_policy(vault)
    signature = ops._index_signature(ops._scan_notes(vault, strict=True))
    return [3, signature, list(policy.folders), sorted(policy.documents), date.today().isoformat()]


def cache_path(vault, state_root=None):
    path = pb.bindings_path(vault, state_root=state_root).with_name("inventory.json")
    pb._assert_safe_private_path(path, vault)
    return path


def _checksum(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def cached_inventory(vault, state_root=None):
    try:
        path = cache_path(vault, state_root)
        if not path.is_file() or path.stat().st_size > _CACHE_LIMIT:
            return None
        data = json.loads(path.read_bytes())
        digest = data.pop("checksum")
        if _checksum(data) != digest:
            return None
        if data["fingerprint"] == fingerprint(vault):
            return data
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
        pass
    return None


def _bounded(rows):
    remaining = 4096
    for row in rows[:_SAMPLE]:
        size = len(json.dumps(row)) + 2
        if size <= remaining:
            yield row
            remaining -= size


def _sample(rows):
    return {"count": len(rows), "sample": list(_bounded(rows))}


def _duplicates(entries):
    """Conservative candidates only. Bound common-token buckets and avoid quadratic pair scans."""
    postings = defaultdict(list)
    matches = []
    for rel, (role, owners, title, tokens) in entries.items():
        candidates = set(postings[title])
        for token in tokens:
            candidates.update(postings[token])
        for other in sorted(candidates)[-64:]:
            other_role, other_owners, other_title, other_tokens = entries[other]
            if role != other_role or (owners and other_owners and owners != other_owners):
                continue
            shared = len(tokens & other_tokens)
            score = shared / max(1, len(tokens | other_tokens))
            if (title and title == other_title) or (shared >= 5 and score >= 0.8):
                matches.append({"path": rel, "other": other, "overlap": round(score, 2)})
                break
        for token in tokens | {title}:
            if token and len(postings[token]) < 16:
                postings[token].append(rel)
    return _sample(sorted(matches, key=lambda row: (-row["overlap"], row["path"])))


def _topic_terms(text):
    terms = set()
    for token in ops._entity_key(text[:1800]).split()[:100]:
        if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", token):
            terms.update(token[i:i + 3] for i in range(min(96, len(token) - 2)))
        elif len(token) >= 3 and token not in ops._STOPWORDS:
            terms.add(token)
        if len(terms) >= 100:
            break
    return terms


def scan_metadata(vault):
    """Compute reusable graph findings, retaining raw physical paths for I/O."""
    index = ops.build_entity_index(vault)
    graph = index["graph"]
    eligible = set()
    for rel, doc in graph.documents.items():
        if doc.external or doc.role in schema.PROTECTED_EXTERNAL_ROLES or ops._is_graph_hub(rel):
            continue
        if doc.role == "note" and re.fullmatch(r"\d{4}-\d\d-\d\d", PurePosixPath(rel).stem):
            continue
        status = graph.statuses[rel]
        if status in ("active", "captured", "stale", "outdated") or (
                schema.is_inbox_path(rel) and status in ("draft", "pending-review")):
            eligible.add(rel)
    connected, broken, backlog, review, topics = set(), [], [], {}, {}
    partial = index["partial"]
    reader = ops._VaultReadRoot(vault)
    for rel in sorted(eligible):
        path = ops._resolve_in_vault(reader, rel)
        text = ops._read_safe(path) if path else None
        if text is None or text.read_truncated:
            partial = True
            continue
        fm = schema.parse_frontmatter_scalars(text)
        doc = graph.documents[rel]
        try:
            modified = date.fromtimestamp(path.stat().st_mtime)
        except (OSError, OverflowError, ValueError):
            partial = True
            continue
        if schema.is_inbox_path(rel) or doc.role == "capture":
            kind = "live_capture" if doc.role == "capture" else "inbox"
            try:
                created = date.fromisoformat((fm.get("created_at") or fm.get("date") or "")[:10])
            except ValueError:
                created = modified
            backlog.append({"path": rel, "kind": kind, "created": created.isoformat()})
        if graph.statuses[rel] in ("active", "stale", "outdated"):
            review[rel] = [schema.review_date(fm), modified.isoformat(), graph.statuses[rel]]
        for link in ops._wikilinks(schema.strip_managed_map(text)):
            targets = graph.resolve(link, rel)
            if not targets:
                broken.append({"path": rel, "link": link[:160]})
            elif len(targets) == 1:
                dst, = targets
                if dst != rel and dst in eligible:
                    connected.update((rel, dst))
        for verb, ref in doc.relations:
            dst = graph.edges.get((rel, verb, ref))
            if dst and dst != rel and dst in eligible:
                connected.update((rel, dst))
        title = ops._entity_key(fm.get("title") or PurePosixPath(rel).stem)
        body = schema.split_frontmatter(text)[1][:1800]
        topics[rel] = (doc.role, graph.owners.get(rel), title, _topic_terms(body))
    orphans = sorted(eligible - connected - {row["path"] for row in backlog})
    ownership = [issue._asdict() for issue in graph.issues if issue.verb == "part_of"]
    for rel, owners in sorted(graph.owners.items()):
        projects = sorted(owner for owner in owners if graph.documents[owner].role == "project")
        if len(projects) > 1:
            ownership.append({"source": rel, "verb": "part_of", "target": ", ".join(projects[:3]),
                              "reason": "multiple project owners"})
    return {"partial": partial, "notes": len(graph.documents), "review": review, "backlog": backlog,
            "broken_links": _sample(broken), "orphans": _sample(orphans),
            "ownership_conflicts": _sample(ownership),
            "supersession_conflicts": _sample([issue._asdict() for issue in graph.issues if issue.verb == "supersedes"]),
            "consolidation_candidates": _duplicates(topics)}


def _backlog(vault, rows, state_root, today):
    items = list(rows)
    try:
        drafts = pb.pending_drafts(vault, state_root)
        for row in drafts:
            items.append({"kind": "draft", "created": str(row.get("created_at", ""))[:10]})
    except Exception:
        drafts = None
    for row in items:
        try:
            row["age_days"] = max(0, (today - date.fromisoformat(row["created"])).days)
        except ValueError:
            row["age_days"] = None
    items.sort(key=lambda row: (-(row["age_days"] or 0), row.get("path", "")))
    return {**_sample(items), "drafts": len(drafts) if drafts is not None else None,
            "live_captures": sum(row["kind"] == "live_capture" for row in rows),
            "oldest_days": items[0]["age_days"] if items else None}


def _reviews(review, signals, today, stale_days):
    rows = []
    due = overdue = flagged = stale = 0
    for rel, (deadline, modified, status) in review.items():
        sig = signals.get(pb._usage_key(rel), {})
        late = (today - date.fromisoformat(deadline)).days if deadline else -1
        age = (today - date.fromisoformat(modified)).days
        warnings = sig.get("warnings", [])
        old = status in ("stale", "outdated") or (not deadline and age >= stale_days)
        if not (late >= 0 or warnings or old):
            continue
        due += late >= 0
        overdue += late > 0
        flagged += bool(warnings)
        stale += old
        row = {"path": rel, "flags": warnings, "surfaced_count": sig.get("surfaced_count", 0)}
        if deadline:
            row.update(review_after=deadline, overdue_days=max(0, late))
        if old:
            row.update(days_since_edit=max(0, age), status=status)
        for key in ("last_surfaced_at", "quality_advisory"):
            if key in sig:
                row[key] = sig[key]
        rows.append(row)
    rows.sort(key=lambda row: (not row["flags"], not row.get("review_after"),
                               -row["surfaced_count"], -row.get("overdue_days", 0),
                               -row.get("days_since_edit", 0), row["path"]))
    return {**_sample(rows), "due": due, "overdue": overdue, "flagged": flagged, "stale": stale}


def _recap(vault, limit=5):
    """Preview the same byte-checked plan as physical undo without creating a lock or recovery file."""
    history = ops._write_history
    base = history.history_base(vault)
    rows = []
    try:
        pb._assert_safe_private_path(base, vault)
        def manifests():
            for folder in base.iterdir():
                if re.fullmatch("[0-9a-f]{32}", folder.name) and not ops._linked(folder.lstat()):
                    path = folder / "manifest.json"
                    if path.is_file() and not ops._linked(path.lstat()):
                        yield path.stat().st_mtime_ns, path
        recent = nlargest(limit, manifests())
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return None
    for stamp, path in recent:
        uid = path.parent.name
        row = {"operation": uid, "at": datetime.fromtimestamp(stamp / 1e9, timezone.utc).isoformat(),
               "rollback_available": False, "status": "unverified"}
        try:
            if path.stat().st_size > 1024 * 1024:
                continue
            data = json.loads(path.read_bytes())
            if data["operation"] != uid or data["action"] not in ("save_note", "update_note", "replace_text", "move_note"):
                continue
            if len(data["entries"]) > 100:
                rows.append(row)
                continue
            _, grouped = history._load_operation(vault, uid, max_bytes=16 * 1024 * 1024)
            row.update(action=data["action"], paths=list(grouped)[:5])
            if (path.parent / history._RECOVERY_FILE).exists():
                row["status"] = "recovery_pending"
            else:
                row["status"] = "changed"
                plan = history._plan(grouped)
                available = any(action != "already_before" for _, _, action in plan)
                row.update(rollback_available=available, status="available" if available else "already_before")
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            pass
        rows.append(row)
    return list(_bounded(rows))


def _backups(vault, state_root):
    root = state_root if state_root is not None else pb.cm1b_state_root() / "maintenance"
    key = hashlib.sha256(os.path.normcase(str(vault)).encode()).hexdigest()[:24]
    out = {}
    for kind, prefix in (("local", "vault"), ("drive", "drive")):
        path = root / f"cm1b-{prefix}-{key}" / "last-run.json"
        try:
            pb._assert_safe_private_path(path, vault)
            data = json.loads(read_private(path) or b"{}")
            status = data.get("status")
            out[kind] = {"status": status if status in ("verified", "failed", "held") else "unknown"}
            for field in ("snapshot_created_at", "finished_at"):
                if data.get(field):
                    out[kind][field] = datetime.fromisoformat(data[field].replace("Z", "+00:00")).isoformat()
            if type(data.get("snapshot_fresh")) is bool:
                out[kind]["snapshot_fresh"] = data["snapshot_fresh"]
        except Exception:
            out[kind] = {"status": "unavailable"}
    local, remote = out["local"], out["drive"]
    out["drive_covers_local"] = None
    if (local["status"] == remote["status"] == "verified"
            and local.get("snapshot_created_at") and remote.get("snapshot_created_at")):
        cloud_date = datetime.fromisoformat(remote["snapshot_created_at"])
        local_date = datetime.fromisoformat(local["snapshot_created_at"])
        if cloud_date.tzinfo and local_date.tzinfo:
            out["drive_covers_local"] = cloud_date >= local_date
    return out


def hook_health(vault, home=None):
    """Check only registered CM1B commands. Never execute a command or expose its arguments."""
    base = home or Path.home()
    result = {}
    for client, env, folder, name in (("codex", "CODEX_HOME", ".codex", "hooks.json"),
                                      ("claude-code", "CLAUDE_CONFIG_DIR", ".claude", "settings.json")):
        root = Path(os.environ[env]).expanduser() if home is None and os.environ.get(env) else base / folder
        try:
            path = root / name
            data = json.loads((read_private(path) or b"{}").decode("utf-8-sig"))
            entries = data.get("hooks", {}).get("SessionStart", [])
            if not isinstance(entries, list):
                raise ValueError("invalid SessionStart")
            result[client] = "absent"
            for entry in entries:
                for hook in entry.get("hooks", [entry]):
                    cmd = hook.get("command", "")
                    if "project_context.py" not in cmd or "--session-start" not in cmd:
                        continue
                    args = [arg.strip('"') for arg in shlex.split(cmd, posix=os.name != "nt")]
                    if (len(args) < 6 or args[1:3] != ["-B", "-Xutf8"]
                            or Path(args[3]).name != "project_context.py" or args[4] != "--vault"):
                        continue
                    script = Path(args[3])
                    target = Path(args[args.index("--vault") + 1])
                    if not target.is_absolute() or target.resolve() != vault:
                        result[client] = "different_vault"
                    elif not all(p.is_absolute() and p.is_file() for p in (Path(args[0]), script)):
                        result[client] = "stale_path"
                    else:
                        result[client] = "ready"
        except Exception:
            result[client] = "unavailable"
    return result


def vault_triage(vault: Path, *, state_root=None, home=None, stale_days=180):
    """Local, deterministic digest. No writes, models, Git processes or network probes."""
    vault = vault.expanduser().resolve(strict=True)
    cache = cached_inventory(vault, state_root)
    with ops.bind_vault(vault):
        data = dict(cache["metadata"]) if cache else scan_metadata(vault)
        today = date.today()
        data["inbox"] = _backlog(vault, data.pop("backlog"), state_root, today)
        data["reviews"] = _reviews(data.pop("review"), pb.quality_signals(vault, state_root=state_root),
                                   today, max(1, stale_days))
        data["recent_writes"] = _recap(vault)
        data["backups"] = _backups(vault, state_root)
        data["session_start"] = hook_health(vault, home)
        return data
