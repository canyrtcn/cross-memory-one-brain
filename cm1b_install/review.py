"""Review an archived draft through the ordinary CM1B vault writer."""
from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import date
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import unicodedata
import sys

import anyio

from payload.scripts.review_queue import (HEX, Queue, ReviewError, clean_content, digest, notify_desktop,
                                          target_path, timestamp)
from . import setup_cli as setup
from .guarded_review import ArchiveReadUnsupported, GuardedReview, run_provider


@dataclass(frozen=True)
class Draft:
    id: str
    title: str
    status: str
    origin: str
    path: str
    body: str = field(default="", repr=False)
    suggestions: tuple[str, ...] = ()
    approved_kind: str = ""
    verified: bool = True
    excerpt: str = field(default="", repr=False)
    fingerprint: tuple[str, str] | None = field(default=None, repr=False)
    recommendation: str = ""
    suggested_preview: Preview | None = field(default=None, repr=False)
    last_decision: str = ""
    last_reason: str = ""


def archive_title(key: str) -> str:
    return "Archive draft " + key[:8]


def draft_description(body: str, fallback: str) -> tuple[str, str]:
    # Derive plain text from the verified publication.
    headings, lines = [], []
    for raw in terminal_text(body).splitlines():
        line = raw.lstrip("> \t").strip()
        if (not line or line.startswith(("[!", "<!--", "```", "~~~", "---"))
                or line.endswith("aktarılanlar:")):
            continue
        heading = line.startswith("#")
        line = re.sub(r"^(?:#{1,6}|[-*+]|\d+\.)\s+", "", line)
        line = re.sub(r"\[\[([^\]\n]+)\]\]", r"\1", line)
        (headings if heading else lines).append(line)
    excerpt = " ".join(" ".join(lines or headings).split())
    first = headings[0] if headings else re.split(r"(?<=[.!?])\s", excerpt, maxsplit=1)[0].rstrip(".…")
    if len(first) > 76:
        first = first[:73].rsplit(" ", 1)[0] + "…"
    if len(excerpt) > 260:
        excerpt = excerpt[:257].rsplit(" ", 1)[0] + "…"
    return first or fallback, excerpt


def draft_order(row: Draft) -> tuple[int, str, str]:
    return {"pending": 0, "approved": 1, "saved": 2, "rejected": 3}[row.status], row.title.casefold(), row.id


@dataclass(frozen=True)
class Preview:
    id: str
    title: str
    body: str = field(repr=False)
    kind: str
    path: str
    rev: str | None
    confirmation: str | None = field(repr=False)
    current: str = field(default="", repr=False)
    fingerprint: tuple[str, str] | None = field(default=None, repr=False)
    section: str = field(default="", repr=False)
    routing: dict | None = field(default=None, repr=False)


def _preview_link(ref: str) -> str:
    clean = str(ref or "").strip()
    if not clean:
        return ""
    if clean.startswith("[[") and clean.endswith("]]"):
        return clean
    stem = PurePosixPath(clean.replace("\\", "/")).stem
    return f"[[{stem}]]" if stem else clean


def _effective_routing(key: str, item: dict, kind: str, path: str) -> dict:
    """Bind staged routing strictly to the routed destination (H4)."""
    source = item.get("source") if isinstance(item.get("source"), dict) else {}
    raw = source.get("routing") if isinstance(source.get("routing"), dict) else {}
    if not raw:
        return {}
    name = re.sub(r"[^\w .-]", "-", item.get("title", "")).strip(" .-")[:96] or "Capture"
    default_path = f"Inbox/review/{key[:8]} - {name}.md"
    routed_target = ""
    if isinstance(raw.get("target"), str) and raw["target"].strip():
        try:
            routed_target = target_path(raw["target"].strip())
        except ReviewError:
            routed_target = ""

    out: dict = {}
    if kind == "new" and isinstance(raw.get("note_type"), str) and raw["note_type"].strip():
        out["note_type"] = raw["note_type"].strip()

    # Only carry project/relations when saving to the routed target (existing) or unredirected draft path (new).
    destination_matches = (
        (kind == "existing" and bool(routed_target) and path == routed_target)
        or (kind == "new" and path in (default_path, routed_target))
    )
    if destination_matches:
        if isinstance(raw.get("project"), str) and raw["project"].strip():
            out["project"] = raw["project"].strip()
        if isinstance(raw.get("relations"), list) and raw["relations"]:
            valid_rels = [
                {"verb": str(r["verb"]).strip().lower(), "target": str(r["target"]).strip()}
                for r in raw["relations"][:6]
                if isinstance(r, dict) and r.get("verb") and r.get("target")
            ]
            if valid_rels:
                out["relations"] = valid_rels
        if isinstance(raw.get("candidate_revs"), dict) and raw["candidate_revs"]:
            pinned = {
                str(k).strip(): str(v).strip()
                for k, v in raw["candidate_revs"].items()
                if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
            }
            if pinned:
                out["candidate_revs"] = pinned
    return out


def _routing_digest(routing: dict | None) -> str:
    if not routing:
        return ""
    return digest([json.dumps(routing, sort_keys=True, ensure_ascii=False)])


def review_section(vault_key: str, key: str, path: str, body: str) -> str:
    marker = f"<!-- cm1b-review:{digest([vault_key, key, path])} -->"
    return f"{body}\n\n{marker}"


def resulting_note(plan: Preview, *, today: str | None = None) -> tuple[str, int | None]:
    """Preview the writer's complete Markdown and the start of the added section.

    Use the writer's pure formatting functions. Dates reflect the preview day;
    a later save stamps its own date. No vault or global environment is changed.
    """
    from payload.mcp import knowledge_schema, vault_ops

    day = today or date.today().isoformat()
    section = (plan.section or plan.body).strip()
    guarded = plan.id.startswith("guarded:")
    routing = plan.routing if isinstance(plan.routing, dict) else {}
    proj_link = _preview_link(routing.get("project", "")) if isinstance(routing.get("project"), str) else ""
    rel_pairs = [
        (str(r["verb"]).strip().lower(), _preview_link(str(r["target"])))
        for r in (routing.get("relations") or ())
        if isinstance(r, dict) and r.get("verb") and r.get("target")
    ]

    if plan.kind == "existing":
        fields, body, _ = vault_ops._split_frontmatter(plan.current)
        tail = body.rstrip()
        if tail == section or tail.endswith("\n\n" + section):
            return plan.current, None
        fm_updates = {"updated": day}
        if proj_link:
            fm_updates["project"] = proj_link
        fields = vault_ops._apply_fields(fields, fm_updates)
        frontmatter = "---\n" + "\n".join(fields).strip("\n") + "\n---\n\n"
        combined_body = (tail + "\n\n").lstrip("\n") + section + "\n"
        if rel_pairs:
            skip = [proj_link] if proj_link else []
            combined_body, _ = knowledge_schema.merge_managed_relations(
                combined_body, rel_pairs, skip_part_of_targets=skip,
            )
        prefix = frontmatter + (tail + "\n\n").lstrip("\n")
        return frontmatter + combined_body, len(prefix)
    title, note_type, summary = plan.title, "note", plan.title
    if guarded:
        path = PurePosixPath(plan.path)
        title, summary = path.stem, None
        note_type = {"projects": "project", "decisions": "decision", "concepts": "concept",
                     "people": "person", "research": "research", "goals": "goal",
                     "finances": "finance", "health": "health"}.get(path.parts[1] if len(path.parts) > 2 else "", "note")
    elif isinstance(routing.get("note_type"), str) and routing["note_type"].strip():
        note_type = routing["note_type"].strip()
    fields = [f"title: {json.dumps(title, ensure_ascii=False)}", f"type: {note_type}", f"date: {day}",
              "tags:", f"  - {note_type}", "ai-first: true", "source: mcp"]
    if proj_link:
        fields = vault_ops._apply_fields(fields, {"project": proj_link})
    body_out = vault_ops._prepare_note_content(section, summary)
    if rel_pairs:
        skip = [proj_link] if proj_link else []
        body_out, _ = knowledge_schema.merge_managed_relations(
            body_out, rel_pairs, skip_part_of_targets=skip,
        )
    markdown = "---\n" + "\n".join(fields).strip("\n") + "\n---\n\n" + body_out.lstrip("\n")
    return markdown, 0


def validated_preview(plan: Preview) -> Preview:
    try:
        resulting_note(plan)
    except ValueError as error:
        raise ReviewError("The note format needs attention before it can be saved.") from error
    return plan


class Review:
    def __init__(self, vault: Path, *, root: Path | None = None, profile: Path | None = None):
        self.queue = Queue(vault, root)
        self.guarded = GuardedReview(self.queue, profile) if profile is not None else None

    def list(self) -> tuple[list[Draft], str]:
        rows, warning, _ = self.list_checked()
        return rows, warning

    def list_cached(self, *, last_maintenance=True) -> tuple[list[Draft], str]:
        """Return local drafts and last known archive metadata without starting a worker."""
        data = self.queue.read()
        records, warning = {}, ""
        if self.guarded:
            try:
                records = self.guarded.cached(data["guarded"], last_maintenance=last_maintenance)
            except (ReviewError, OSError):
                warning = "The guarded archive needs its verified setup. Select Refresh after checking it."
        return self._list_rows(data, records, verified=False), warning

    def list_checked(self, *, cancel=None) -> tuple[list[Draft], str, bool]:
        records, warning, verified = self.guarded.list(cancel=cancel) if self.guarded else ({}, "", True)
        return self._list_rows(self.queue.read(), records, verified=verified), warning, verified

    def _list_rows(self, data: dict, guarded: dict, *, verified: bool) -> list[Draft]:
        rows = []
        latest = latest_reviews(data)
        for key, value in data["drafts"].items():
            if value["status"] == "rejected" and value.get("archived_at"):
                continue
            row = self._draft(key, value)
            record = latest.get(key, ("", {}))[1]
            if record and record.get("result") not in ("undone", "skipped"):
                row = replace(row, last_decision=record.get("action", ""), last_reason=record.get("reason", ""))
            rows.append(row)
        for key, value in guarded.items():
            draft_id = "guarded:" + key
            title, excerpt = draft_description(value.get("draft_excerpt", "") if verified else "", archive_title(key))
            body = value.get("draft", "") if verified else ""
            if body:
                title = value.get("display_title") or archive_title(key)
            proposal = value.get("suggested_preview") if body else None
            # An existing target needs its full revision-bound content before
            # approval. List responses only carry the proposed addition.
            if proposal and proposal["kind"] != "new":
                proposal = None
            fingerprint = value.get("body_sha256", ""), value.get("source_sha256", "")
            preview = (Preview(draft_id, title, body, proposal["kind"], proposal["path"],
                               proposal["expected_rev"], proposal["confirm"],
                               fingerprint=fingerprint) if proposal else None)
            if preview:
                try:
                    validated_preview(preview)
                except ReviewError:
                    preview = None
            rows.append(Draft(draft_id, title, value["status"], "Guarded archive", value.get("path", ""), body,
                              suggestions=tuple(value.get("suggestions", ())), approved_kind=value.get("approved_kind", ""),
                              verified=verified, excerpt=excerpt,
                              fingerprint=fingerprint,
                              recommendation=value.get("recommendation", "") if verified else "",
                              suggested_preview=preview))
        return sorted(rows, key=draft_order)

    @staticmethod
    def _draft(key, item) -> Draft:
        name = re.sub(r"[^\w .-]", "-", item["title"]).strip(" .-")[:96] or "Capture"
        default = f"Inbox/review/{key[:8]} - {name}.md"
        plan = item.get("approval") or {}
        origin = "Hermes maintenance" if item["source"].get("kind") == "hermes" else (
            "Archive maintenance" if item["source"].get("kind") == "archive" else "Local draft"
        )
        if item["source"].get("kind") == "capture-review":
            origin = "Live capture"
        if item["source"].get("kind") == "live":
            matches = tuple(target_path(path) for path in item["source"]["targets"])
            suggested = matches[0] if len(matches) == 1 else ""
            return Draft(key, item["title"], item["status"], "Live capture", plan.get("path", suggested),
                         item["body"], suggestions=matches, approved_kind=plan.get("kind", ""),
                         recommendation="existing" if suggested and not plan else "")
        routing = item["source"].get("routing") if isinstance(item["source"].get("routing"), dict) else {}
        routed_target = ""
        if isinstance(routing.get("target"), str) and routing["target"].strip():
            try:
                routed_target = target_path(routing["target"].strip())
            except ReviewError:
                routed_target = ""
        suggestions = (routed_target,) if routed_target else ()
        rec = "" if plan else ("existing" if routed_target and routing.get("action") == "update" else "inbox")
        return Draft(key, item["title"], item["status"], origin, plan.get("path", routed_target or default),
                     item["body"], suggestions=suggestions, approved_kind=plan.get("kind", ""), recommendation=rec)

    def _get(self, key: str, data=None) -> dict:
        data = self.queue.read() if data is None else data
        if not HEX.fullmatch(key) or key not in data["drafts"]:
            raise ReviewError("This draft is no longer available. Refresh the list.")
        return data["drafts"][key]

    def _verify_source(self, source: dict, *, cancel=None) -> None:
        if source.get("kind") == "live" and isinstance(source.get("targets"), list) and source["targets"]:
            for path in source["targets"]:
                target_path(path)
            return
        if source == {"kind": "local"}:
            return
        if source.get("kind") == "capture-review" and source.get("type") in (
                "decision", "project_fact", "preference", "personal_context"):
            return
        if source.get("kind") == "archive" and (
            isinstance(source.get("session"), str) or isinstance(source.get("operation"), str)
        ):
            return
        if source.get("kind") != "hermes":
            raise ReviewError("This draft has no recognized source.")
        try:
            command = [sys.executable, "-EB", "-Xutf8", str(setup.PAYLOAD / "scripts/session_dedupe.py"),
                       "--hermes-home", source["profile"], "review-source",
                       "--operation-id", source["operation"], "--vault-key", self.queue.key]
            if cancel is not None:
                code, output, _ = run_provider(command, setup.PKG, {"PYTHONPATH", "PYTHONHOME"}, 15, cancel)
            else:
                result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, encoding="utf-8", timeout=15, check=True,
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                code, output = result.returncode, result.stdout
            if not code and source["sha256"] == json.loads(output)["sha256"]:
                return
        except (OSError, UnicodeError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        raise ReviewError("The source changed or is unavailable. Leave this draft pending for review.")

    @asynccontextmanager
    async def _writer(self, *, readonly=False):
        # Run the packaged writer using a vault argument and only the relevant environment.
        keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "HOME", "USERPROFILE",
                "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "XDG_STATE_HOME", "TMP", "TEMP", "TMPDIR"}
        env = {key: val for key, val in os.environ.items() if key.upper() in keep}
        env.update(OBSIDIAN_SEARCH_SEMANTIC="0", OBSIDIAN_POST_WRITE_CMD="", OBSIDIAN_POST_WRITE_ARGV="",
                   OBSIDIAN_ENV_FILE=str(self.queue.root / ".unused.env"), OBSIDIAN_READ_ONLY="1" if readonly else "0",
                   OBSIDIAN_STRICT_DUPLICATE_GUARD="1", PYTHONIOENCODING="utf-8")
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        params = StdioServerParameters(command=sys.executable, args=[
            "-B", "-Xutf8", str(setup.PAYLOAD / "mcp/server.py"), "--vault", str(self.queue.vault)], env=env)
        with anyio.fail_after(45):
            # The server's diagnostics can contain a private path. Surface bounded UI errors below.
            with open(os.devnull, "w", encoding="utf-8") as errors:
                async with stdio_client(params, errlog=errors) as (reader, writer):
                    async with ClientSession(reader, writer) as client:
                        await client.initialize()
                        yield client

    @staticmethod
    async def _read(client, path: str) -> tuple[str | None, str]:
        from .verify_installation import call_tool
        rev, expected, offset, chunks = None, None, 0, []
        while True:
            result = await call_tool(client, "obsidian_read_note", {"path": path, "offset": offset})
            if offset == 0 and result.get("error_code") == "note_not_found":
                return None, ""
            found = result.get("rev")
            content = result.get("content")
            total = result.get("total_chars")
            if (result.get("error") or result.get("path") != path or not isinstance(found, str) or not found
                    or not isinstance(content, str) or type(total) is not int or total > 1_000_000
                    or result.get("offset") != offset or (offset and (found != rev or expected != total))):
                raise ReviewError("The target could not be read completely. No write was approved.")
            rev, expected = found, total
            chunks.append(content)
            end = offset + len(content)
            if end == total and not result.get("truncated"):
                return rev, "".join(chunks)
            if result.get("next_offset") != end or not offset < end < total:
                raise ReviewError("The target could not be read completely. No write was approved.")
            offset = end

    def _read_target(self, path: str, *, cancel=None) -> tuple[str | None, str]:
        async def inspect():
            async with self._writer(readonly=True) as client:
                return await self._read(client, path)

        if cancel is None:
            return run_writer(inspect)

        async def cancellable():
            async with anyio.create_task_group() as group:
                async def watch():
                    while not cancel.is_set():
                        await anyio.sleep(0.05)
                    group.cancel_scope.cancel()

                group.start_soon(watch)
                try:
                    return await inspect()
                finally:
                    group.cancel_scope.cancel()
            raise ReviewError("The preview was cancelled.")

        return run_writer(cancellable)

    def read_archive(self, key: str, *, cancel=None) -> tuple[str, str, tuple[str, str]]:
        if self.guarded is None or not key.startswith("guarded:"):
            raise ReviewError("Choose a guarded archive draft.")
        operation = key.removeprefix("guarded:")
        options = {"cancel": cancel} if cancel is not None else {}
        body, fingerprint = self.guarded.read(operation, **options)
        title, _ = draft_description(body, archive_title(operation))
        return title, body, fingerprint

    def open_archive(self, row: Draft, *, cancel=None) -> Draft:
        """Read selected content without recording a write plan or approval."""
        try:
            title, body, fingerprint = self.read_archive(row.id, cancel=cancel)
        except ArchiveReadUnsupported:
            operation = row.id.removeprefix("guarded:")
            kind = (row.approved_kind or row.recommendation) if row.verified else ""
            body, fingerprint, path, kind = self.guarded.read_legacy(operation, kind, row.path, cancel=cancel)
            title, _ = draft_description(body, archive_title(operation))
            if row.status == "pending" and len(row.suggestions) < 2:
                choices = row.suggestions
                if kind == "existing" and path not in choices:
                    choices = (path, *choices)
                row = replace(row, path=path, suggestions=choices, recommendation=kind)
        if row.verified and row.fingerprint and all(row.fingerprint) and row.fingerprint != fingerprint:
            raise ReviewError("The draft source changed during review. Select Refresh.")
        return replace(row, title=title, body=body, fingerprint=fingerprint, verified=True)

    def reject(self, key: str) -> None:
        if key.startswith("guarded:"):
            raise ReviewError("Guarded archive drafts cannot be rejected here.")
        with self.queue.edit() as data:
            item = self._get(key, data)
            if item["status"] == "saved":
                raise ReviewError("This draft was already saved.")
            if item["status"] != "rejected":
                item.pop("approval", None)
                item.update(status="rejected", rejected_at=timestamp())

    def manage_rejected(self, selected, action):
        """One atomic queue edit. Archived items still suppress capture retries."""
        if not selected or action not in ("archive", "unarchive", "reopen"):
            raise ReviewError("Select rejected drafts.")
        with self.queue.edit() as data:
            for key, expected in selected.items():
                item = data["drafts"].get(key)
                if (not item or item["status"] != "rejected" or digest(item) != expected
                        or (action == "archive" and item.get("archived_at"))
                        or (action == "unarchive" and not item.get("archived_at"))):
                    raise ReviewError("The draft changed. Check it again.")
                if action == "archive":
                    item["archived_at"] = timestamp()
                else:
                    item.pop("archived_at", None)
                    if action == "reopen":
                        item.pop("rejected_at", None)
                        item.pop("approval", None)
                        item.update(status="pending", reopened_at=timestamp())
                        data["notified"] = [i for i in data["notified"] if i != key]

    def _reviewable(self, key: str, data=None) -> dict:
        item = self._get(key, data)
        if item["status"] == "saved":
            raise ReviewError("This draft was already saved.")
        if item["status"] == "rejected":
            raise ReviewError("This draft was already rejected.")
        return item

    def preview(self, key: str, kind: str, path: str, *, cancel=None) -> Preview:
        options = {"cancel": cancel} if cancel is not None else {}
        if key.startswith("guarded:") and self.guarded:
            operation = key.removeprefix("guarded:")
            result = self.guarded.preview(operation, kind, path, **options)
            revision, current = result.get("expected_rev"), ""
            if kind == "existing":
                read_rev, current = self._read_target(result["path"], **options)
                if read_rev != revision:
                    raise ReviewError("The note changed while its comparison opened. Preview it again.")
            body = result["draft"]
            title, _ = draft_description(body, archive_title(operation))
            fingerprint = result["body_sha256"], result["source_sha256"]
            return validated_preview(Preview(key, title, body, kind, result["path"], revision,
                                             result.get("confirm"), current, fingerprint))
        item = self._reviewable(key)
        if kind not in ("new", "existing"):
            raise ReviewError("Select a new note or an existing note.")
        path = target_path(path)
        title, body = clean_content(item["title"], item["body"])
        self._verify_source(item["source"], **options)

        rev, current = self._read_target(path, **options)
        if (rev is None) != (kind == "new"):
            raise ReviewError("This note already exists. Choose Append to note." if rev else
                              "This note does not exist. Choose Create note or select an existing note.")
        routing = _effective_routing(key, item, kind, path)
        token = digest([self.queue.key, key, kind, path, rev, _routing_digest(routing)])
        plan = Preview(key, title, body, kind, path, rev, token, current,
                       section=review_section(self.queue.key, key, path, body), routing=routing or None)
        return validated_preview(plan)

    def approve(self, preview: Preview) -> None:
        if preview.confirmation is None:
            raise ReviewError("The archive is open for review. Verify its setup to enable approvals.")
        if preview.id.startswith("guarded:") and self.guarded:
            self.guarded.approve(preview.id.removeprefix("guarded:"), preview.kind, preview.path,
                                 preview.confirmation)
            return
        # Recheck source, destination and revision before persisting the approval.
        fresh = self.preview(preview.id, preview.kind, preview.path)
        if (fresh.confirmation != preview.confirmation or fresh.body != preview.body
                or fresh.current != preview.current or fresh.routing != preview.routing):
            raise ReviewError("The draft or target changed. Open a fresh preview before approving.")
        with self.queue.edit() as data:
            item = self._reviewable(preview.id, data)
            item.update(status="approved", approval={"kind": fresh.kind, "path": fresh.path,
                        "rev": fresh.rev, "confirmation": fresh.confirmation,
                        "routing": fresh.routing or {}, "at": timestamp()})

    def save(self, key: str, *, delegated: Preview | None = None, batch: str = "", expected_item="") -> bool:
        with self.queue.edit() as data:
            item = self._get(key, data)
            if delegated is not None:
                # A single-use approval, never persisted on failure. A manual decision wins.
                if (not batch or item["status"] != "pending" or delegated.id != key
                        or (expected_item and digest(item) != expected_item)
                        or delegated.body != item["body"] or delegated.title != item["title"]
                        or not delegated.confirmation or not delegated.section
                        or delegated.section != review_section(self.queue.key, key, delegated.path, item["body"])):
                    raise ReviewError("The draft changed. Check it again.")
                item.update(status="approved", approval={
                    "kind": delegated.kind, "path": delegated.path, "rev": delegated.rev,
                    "confirmation": delegated.confirmation, "routing": delegated.routing or {}, "at": timestamp(),
                })
            if item["status"] == "saved":
                return bool(item.get("bookkeeping_warning"))
            plan = item.get("approval")
            if item["status"] != "approved" or not isinstance(plan, dict):
                raise ReviewError("Inspect and approve this draft before saving.")
            kind, path, rev = plan["kind"], target_path(plan["path"]), plan["rev"]
            routing = _effective_routing(key, item, kind, path)
            expected_token = digest([self.queue.key, key, kind, path, rev, _routing_digest(routing)])
            legacy_token = digest([self.queue.key, key, kind, path, rev]) if not routing else ""
            if (kind not in ("new", "existing")
                    or plan["confirmation"] not in (expected_token, legacy_token)):
                raise ReviewError("Open a new preview and approve this draft again.")
            title, body = clean_content(item["title"], item["body"])
            section = review_section(self.queue.key, key, path, body)
            write = {"path": path, "append": section, "expected_rev": rev} if kind == "existing" else {
                "path": path, "title": title, "content": section, "summary": title,
            }
            if kind == "new" and isinstance(routing.get("note_type"), str) and routing["note_type"]:
                write["type"] = routing["note_type"]
            if isinstance(routing.get("project"), str) and routing["project"].strip():
                write["project"] = routing["project"].strip()
            if isinstance(routing.get("relations"), list) and routing["relations"]:
                valid_rels = [
                    {"verb": str(r["verb"]), "target": str(r["target"])}
                    for r in routing["relations"][:6]
                    if isinstance(r, dict) and r.get("verb") and r.get("target")
                ]
                if valid_rels:
                    write["relations"] = valid_rels
            candidate_revs = routing.get("candidate_revs") if isinstance(routing.get("candidate_revs"), dict) else {}

            async def write_and_verify():
                async with self._writer() as client:
                    before, current = await self._read(client, path)
                    if before and ("\n" + section + "\n") in ("\n" + current + "\n"):
                        # A previous write committed before its queue receipt reached disk.
                        if delegated is not None:
                            raise ReviewError("Check the existing change before saving again.")
                        return before, False, None
                    if before != rev:
                        raise ReviewError("The target changed after approval. Review it again before saving.")
                    # H4: Verify pinned candidate revisions before applying routed project/relations.
                    for cpath, pinned_rev in candidate_revs.items():
                        if cpath == path:
                            continue
                        cur_crev, _ = await self._read(client, cpath)
                        if cur_crev != pinned_rev:
                            raise ReviewError("A referenced project or target note changed after staging. Refresh and review again.")
                    self._verify_source(item["source"])
                    tool = "obsidian_update_note" if kind == "existing" else "obsidian_save_note"
                    from .verify_installation import call_tool
                    outcome = await call_tool(client, tool, write)
                    if outcome.get("blocked"):
                        raise ReviewError("A similar note already exists. Preview an existing target before saving.")
                    after, readback = await self._read(client, path)
                    if not after or ("\n" + section + "\n") not in ("\n" + readback + "\n"):
                        raise ReviewError("CM1B could not verify the saved note. Refresh before trying again.")
                    warning = bool(outcome.get("bookkeeping_error") or outcome.get("write_warning")
                                   or outcome.get("error"))
                    return after, warning, outcome.get("undo_operation")

            verified, warning, operation = run_writer(write_and_verify)
            item.update(status="saved", saved_at=timestamp(), saved_rev=verified, bookkeeping_warning=warning)
            if delegated is not None:
                item.update(ai_batch=batch, undo_operation=operation)
        return warning

    def notify(self, rows: list[Draft], sender=notify_desktop) -> dict:
        ids = ["draft:" + row.id if not row.id.startswith("guarded:") else row.id
               for row in rows if row.status == "pending"]
        count, sent = self.queue.notification(ids, sender)
        return {"pending": len(ids), "attempted": bool(count), "sent": sent}

    def backup(self) -> dict:
        result = self.queue.snapshot()
        if self.guarded:
            result["guarded_snapshot"] = self.guarded.backup()
        return result


def latest_reviews(data):
    """Use only the newest review since the user last reopened each draft."""
    latest = {}
    jobs = data.get("ai_reviews", {})
    for batch, job in sorted(jobs.items(), key=lambda pair: pair[1]["started"]):
        for key, record in job["results"].items():
            if job["started"] > data["drafts"].get(key, {}).get("reopened_at", ""):
                latest[key] = (batch, record)
    return latest


def run_writer(operation):
    try:
        return anyio.run(operation)
    except ReviewError:
        raise
    except Exception as error:
        pending = [error]
        while pending:
            item = pending.pop()
            if isinstance(item, ReviewError):
                raise item from None
            pending.extend(getattr(item, "exceptions", ()))
        raise ReviewError("CM1B could not complete the local vault operation. Refresh before retrying.") from None


def terminal_text(text: str) -> str:
    return "".join(char for char in text if char in "\n\t"
                   or unicodedata.category(char) not in ("Cc", "Cf"))


def terminal(review: Review) -> int:
    """An interactive menu that works with a terminal or screen reader."""
    while True:
        rows, warning = review.list()
        print("\nCM1B Pending Notes")
        if warning:
            print(warning)
        if not rows:
            print("No drafts for this vault.")
        for index, row in enumerate(rows, 1):
            print(f"{index:>3}  {row.status.title():<8} {terminal_text(row.title)} [{row.origin}]")
        action = input("Open a draft by number, [b]ackup, [r]efresh, or [q]uit: ").strip().lower()
        if action in ("", "q"):
            return 0
        if action == "r":
            continue
        if action == "b":
            print(json.dumps(review.backup(), ensure_ascii=False))
            continue
        if not action.isdecimal() or not 1 <= int(action) <= len(rows):
            print("Choose a displayed number.")
            continue
        row = rows[int(action) - 1]
        try:
            if row.status == "saved":
                print(f"Saved to {row.path}")
                continue
            if row.status == "rejected":
                print("This draft was already rejected.")
                continue
            if row.status == "approved" and input("Already approved. [p]review again or [s]ave? ") == "s":
                if row.id.startswith("guarded:"):
                    print("Approved. The guarded archive saves this draft on its next run.")
                else:
                    warning = review.save(row.id)
                    print(f"Saved to {row.path}")
                    if warning:
                        print("The note was verified. Review the separate bookkeeping warning.")
                continue
            if row.excerpt:
                print("\n" + terminal_text(row.excerpt))
            print("Suggested target:", row.path)
            for suggestion in row.suggestions:
                print("Existing note:", suggestion)
            path = input("Vault-relative Markdown path (Enter for suggestion): ").strip() or row.path
            kind = input("[n]ew note or append to [e]xisting note (Enter cancels): ").strip().lower()
            if kind not in ("n", "e"):
                continue
            plan = review.preview(row.id, "new" if kind == "n" else "existing", path)
            print(f"\n{terminal_text(plan.path)}")
            if plan.kind == "existing":
                print("\nEnd of current note\n" + terminal_text("\n".join(plan.current.rstrip().splitlines()[-4:])[-600:]))
                print("\nText to append\n" + terminal_text(plan.body))
                if input("Show the full current note? [y/N] ").strip().lower() == "y":
                    print(terminal_text(plan.current))
            else:
                print("\nNew note\n" + terminal_text(plan.body))
            if input("Approve this exact draft and target? Type approve: ").strip() == "approve":
                review.approve(plan)
                print("Approved. Guarded maintenance will save it on a subsequent run." if row.id.startswith("guarded:")
                      else "Approved. Open this draft again to save it.")
        except ReviewError as error:
            print(error)


def cli(argv=None) -> int:
    from payload.scripts.osb_platform import hermes_home

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("--hermes-home", type=Path, help="Guarded archive profile, if installed")
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("list", help="List review status as JSON, without note bodies")
    sub.add_parser("tui", help="Review and approve drafts in an interactive menu")
    sub.add_parser("notify", help="Send a count-only desktop notification")
    sub.add_parser("backup", help="Create and verify a local review snapshot")
    sub.add_parser("restore", help="Restore a missing portable queue; re-approval is required")
    reject = sub.add_parser("reject", help="Reject a pending or approved draft without writing to the vault")
    reject.add_argument("id", help="Draft ID from list")
    stage = sub.add_parser("add", help="Stage a local, user-supplied Markdown draft from standard input")
    stage.add_argument("--title", required=True)
    args = parser.parse_args(argv)
    try:
        review = Review(args.vault, profile=args.hermes_home or hermes_home())
        action = args.action or "tui"
        if action == "tui":
            return terminal(review)
        if action == "backup":
            result = review.backup()
        elif action == "restore":
            result = {"restored": review.queue.restore()}
        elif action == "reject":
            review.reject(args.id)
            result = {"id": args.id, "status": "rejected"}
        elif action == "add":
            result = {"id": review.queue.add(args.title, sys.stdin.read(32_001), {"kind": "local"})}
        else:
            rows, warning = review.list()
            if action == "notify":
                result = review.notify(rows)
            else:
                result = {"drafts": [{**{key: value for key, value in vars(row).items()
                                          if key not in ("body", "excerpt", "fingerprint", "suggested_preview")},
                                      "title": archive_title(row.id.removeprefix("guarded:"))
                                      if row.id.startswith("guarded:") else row.title}
                                     for row in rows], "warning": warning}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (EOFError, KeyboardInterrupt):
        return 0
    except ReviewError as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError, TimeoutError):
        print("CM1B could not access the local review state. Check the selected vault and try again.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(cli())
