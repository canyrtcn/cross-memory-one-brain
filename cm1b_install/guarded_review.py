"""Optional adapter for an already enabled local guarded archive provider."""
from __future__ import annotations

from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import tempfile
from time import monotonic
from zipfile import ZIP_DEFLATED, ZipFile

from payload.scripts.osb_platform import _try_lock, file_lock
from payload.scripts.review_queue import (HEX, LEGACY_ID, MAX_STATE, SENSITIVE, Queue, ReviewError, filesafe,
                                          private_directory, read_private, replace_private, target_path, timestamp)


from .archive_reader import READ_ACTIONS, check_comparison_response, check_reader_response, installed_reader


REVISION = re.compile(r"[a-f0-9]{12}")
ARCHIVE_WRITE_UNAVAILABLE = "The archive is open for review. Verify its setup to enable approvals."


class ArchiveReadUnsupported(ReviewError):
    """The verified provider supports destination preview instead of standalone read."""


class GuardedReview:
    ENTRY = "scripts/n15recur_maintenance.py"
    MANIFEST = "scripts/n15recur-release.json"
    RECEIPT = "cache/n15recur-maintenance-result.json"
    ENABLE = "scripts/n15recur-enable.json"
    LAUNCH = "scripts/n15recur-launch.json"
    RESTORE = "cache/n15recur-release-restore.json"
    LIFECYCLE = "cache/n15recur-release-lifecycle.lock"
    TIMEOUT = 150
    EXCERPT_LIMIT = 900
    JOURNALS = ("n15recur_archive_drafts.sqlite3", "n15recur_topic_orders.sqlite3",
                "n15recur_capture_intents.sqlite3", "n15recur_vault_effects.sqlite3")
    WATERMARKS = ("obsidian_processed_sessions.json", "obsidian_processed_sessions.json.bak",
                  "obsidian_processed_sessions.json.work.json", "obsidian_source_overrides.json")
    AUTHORITY_FILES = (MANIFEST, ENABLE, LAUNCH, ENTRY, RESTORE, "config.yaml")

    def __init__(self, queue: Queue, profile: Path):
        self.queue, self.profile = queue, profile.expanduser().absolute()

    def binding(self) -> tuple[str, Path] | None:
        """Avoid launching a stale, redirected or unrelated provider."""
        raw = read_private(self.profile / self.MANIFEST)
        if raw is None:
            return None
        try:
            manifest = json.loads(raw)
            if Path(manifest["vault"]).resolve(strict=True) != self.queue.vault:
                return None
            fingerprint = sha256(raw).hexdigest()
            enable = json.loads(read_private(self.profile / self.ENABLE) or b"null")
            selection = json.loads(read_private(self.profile / self.LAUNCH) or b"null")
            runtime = self.profile / "mcp-envs/obsidian-mcp" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            entry = read_private(self.profile / self.ENTRY)
            if (not filesafe(self.profile / self.RESTORE).exists()
                    and manifest["profile"] == str(self.profile) and enable == {"enable_prepared_release": fingerprint}
                    and selection["profile"] == str(self.profile) and selection["prepared_release"] == fingerprint
                    and selection.get("replay_only", False) is False
                    and selection["python"] == str(runtime) and filesafe(runtime).is_file()
                    and entry and sha256(entry).hexdigest() == manifest["profile_inputs_sha256"][self.ENTRY]):
                return fingerprint, runtime
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        raise ReviewError("The guarded archive profile needs its verified setup before review can open.")

    def signature(self) -> tuple:
        """Observe only files that can change the archive list."""
        if not (self.profile / self.MANIFEST).is_file():
            return ()
        paths = [self.profile / name for name in (*self.AUTHORITY_FILES, self.RECEIPT)]
        journal = self.profile / "cache/n15recur-release"
        paths.extend(journal / (name + suffix) for name in self.JOURNALS for suffix in ("", "-wal"))
        paths.extend(journal / name for name in self.WATERMARKS)
        signatures = []
        for path in paths:
            try:
                info = path.lstat()
                signatures.append((info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size))
            except FileNotFoundError:
                signatures.append(None)
        return tuple(signatures)

    @classmethod
    def authority_signature(cls, signature: tuple) -> tuple:
        return signature[:len(cls.AUTHORITY_FILES)]

    def archive_busy(self) -> bool:
        """Check the existing operation lock before launching an expensive probe."""
        try:
            stream = filesafe(self.profile / self.LIFECYCLE).open("r+b")
        except FileNotFoundError:
            return False
        with stream:
            try:
                _try_lock(stream)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK, errno.EWOULDBLOCK):
                    return True
                raise
        return False

    def invoke(self, action: str, *args: str, cancel=None) -> tuple[str, list]:
        active = self.binding()
        if not active:
            raise ReviewError("No enabled guarded archive is bound to this vault.")
        companion = installed_reader()
        if companion is not None and action not in READ_ACTIONS and action != "approve":
            raise ReviewError(ARCHIVE_WRITE_UNAVAILABLE)
        reader = companion if action in READ_ACTIONS else None
        data = self._invoke_bound(active, reader, action, args, cancel)
        if reader is not None and action == "preview" and data.get("writer_candidate") is True:
            data = self._confirmable_comparison(active, args, cancel, data)
        return active[0], data["results"]

    def _confirmable_comparison(self, active, args, cancel, reader_data):
        """Use the writer's confirmation only for the exact comparison already shown."""
        rows = reader_data["results"]
        if len(rows) != 1 or rows[0].get("disposition") != "REVIEW_READY":
            return reader_data
        read = rows[0]
        try:
            # Paired archives can check this exact comparison in isolation.
            # Approval always enters the original guarded writer separately.
            companion = installed_reader(comparison=True) if len(args) == 3 else None
            writer_data = self._invoke_bound(active, companion, "preview", args, cancel)
        except ReviewError:
            if (cancel is not None and cancel.is_set()) or self.binding() != active:
                raise
            return reader_data
        candidates = writer_data["results"]
        if len(candidates) != 1:
            return reader_data
        plan = candidates[0]
        token = plan.get("confirm")
        if (plan.get("disposition") != "REVIEW_READY" or plan.get("read_only", False) is not False
                or not isinstance(token, str) or not HEX.fullmatch(token)):
            return reader_data
        fields = ("operation", "path", "expected_rev", "body_sha256", "source_sha256", "draft")
        return writer_data if all(key in plan and plan[key] == read.get(key) for key in fields) else reader_data

    def _invoke_bound(self, active, reader, action, args, cancel):
        fingerprint, runtime = active
        comparison = reader is not None and reader.name == "compare.py"
        if comparison and (action != "preview" or len(args) != 3 or args[1] not in ("--new", "--existing")
                           or installed_reader(comparison=True) != reader):
            raise ReviewError("The archive comparison could not be verified. Refresh the draft.")
        excluded = {"HERMES_HOME", "HERMES_STATE_DB", "OBSIDIAN_SESSION_STATE", "PYTHONPATH",
                    "PYTHONHOME", "VIRTUAL_ENV"}
        if reader is not None:
            safe = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "PATH",
                    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME", "LOCALAPPDATA", "APPDATA",
                    "TEMP", "TMP", "TMPDIR"}
            excluded |= {key.upper() for key in os.environ if key.upper() not in safe}
            command = [str(runtime), "-IB", "-Xutf8", str(reader), "--profile", str(self.profile),
                       "--approval", fingerprint, action, *args]
        else:
            command = [str(runtime), "-B", "-Xutf8", str(self.profile / self.ENTRY), "--review", action, *args]
        try:
            if self.archive_busy():
                raise ReviewError("Guarded maintenance is running. Refresh after it finishes.")
            code, output, diagnostics = run_provider(command, self.profile, excluded, self.TIMEOUT, cancel)
        except subprocess.TimeoutExpired:
            if action == "approve":
                raise ReviewError("The archive did not confirm the approval in time. Refresh before retrying.") from None
            raise ReviewError("Archive verification timed out. Select Refresh to try again.") from None
        except OSError:
            raise ReviewError("CM1B could not start or access the guarded archive. Check the verified setup.") from None
        if reader is None and action == "read" and code == 2 and not output and b"invalid choice: 'read'" in diagnostics:
            raise ArchiveReadUnsupported("This archive uses the older review protocol.")
        if code and (not output or action == "list"):
            raise ReviewError(provider_error(diagnostics))
        try:
            data = json.loads(output)
            if (data.get("purpose") != "maintenance" or not isinstance(data.get("results"), list)
                    or len(output) > MAX_STATE or not all(isinstance(row, dict) for row in data["results"])):
                raise ValueError
        except (ValueError, AttributeError, RecursionError):
            raise ReviewError("The guarded archive returned an invalid response. Check its verified setup.") from None
        if self.binding() != active:
            raise ReviewError("The guarded archive setup changed during review. Select Refresh.")
        if reader is not None:
            if comparison:
                check_comparison_response(data, fingerprint, args)
            else:
                check_reader_response(data, fingerprint)
            if (installed_reader(comparison=True) if comparison else installed_reader()) != reader:
                raise ReviewError("The guarded archive setup changed during review. Select Refresh.")
        if code and any(row.get("disposition") in ("REVIEW_READY", "REVIEW_APPROVED", "REVIEW_READABLE")
                        for row in data["results"]):
            raise ReviewError(provider_error(diagnostics))
        return data

    def cached(self, known: dict, *, last_maintenance: bool = True) -> dict:
        active = self.binding()
        if not active:
            return {}
        proof = active[0]
        result = {key: value for key, value in known.items() if value.get("release") == proof}
        if result or not last_maintenance:
            return result
        receipt, _ = self.completed_receipt(proof)
        for row in receipt:
            key, body = row.get("operation"), row.get("body_sha256")
            if (row.get("disposition") == "TOPIC_REQUIRED"
                    and row.get("hold_reason") == "VERIFIED_DRAFT_TARGET_REQUIRED" and row.get("advanced") is False
                    and isinstance(key, str) and LEGACY_ID.fullmatch(key)
                    and isinstance(body, str) and HEX.fullmatch(body)):
                result[key] = {"status": "pending", "path": ""}
        return result

    def list(self, *, cancel=None) -> tuple[dict, str, bool]:
        try:
            if self.binding() is None:
                return {}, "", True
            proof, rows = self.invoke("list", cancel=cancel)
            if cancel is not None and cancel.is_set():
                raise ReviewError("Archive verification was cancelled.")
            receipt = self.receipt(proof)
            details = {}
            reviewable = [row for row in rows if row.get("disposition") in ("REVIEW_NEEDS_TARGET", "REVIEW_QUEUED")]
            with self.queue.edit() as data:
                known = data["guarded"]
                for row in reviewable:
                    key, body, source = row.get("operation"), row.get("body_sha256"), row.get("source_sha256")
                    if (not isinstance(key, str) or not LEGACY_ID.fullmatch(key)
                            or not isinstance(body, str) or not HEX.fullmatch(body)
                            or not isinstance(source, str) or not HEX.fullmatch(source)):
                        raise ReviewError("The archive draft list contains an invalid record. Select Refresh.")
                    status = "approved" if row["disposition"] == "REVIEW_QUEUED" else "pending"
                    approved = row.get("approved_target") if status == "approved" else None
                    suggestions = list(dict.fromkeys(target_path(s["path"]) for s in row.get("suggestions", [])
                                     if isinstance(s, dict) and isinstance(s.get("path"), str)))
                    recommendation = ""
                    path = approved or ""
                    if not approved and not row.get("suggestions_unavailable"):
                        if len(suggestions) == 1:
                            path, recommendation = suggestions[0], "existing"
                        elif not suggestions and row.get("suggested_new_target"):
                            path, recommendation = row["suggested_new_target"], "new"
                    if path:
                        path = target_path(path)
                    old = known.get(key, {})
                    record = {"status": status, "path": path, "body_sha256": body, "source_sha256": source,
                              "release": proof, "suggestions": suggestions, "recommendation": recommendation}
                    same_authorization = status == "approved" and all(
                        record[name] == old.get(name) for name in ("status", "path", "body_sha256", "source_sha256", "release"))
                    if status == "approved":
                        kind = row.get("approved_kind")
                        if kind is None and same_authorization:
                            kind = old.get("approved_kind")
                        if kind in ("new", "existing"):
                            record["approved_kind"] = kind
                    excerpt = row.get("draft_excerpt")
                    if (isinstance(excerpt, str) and 1 <= len(excerpt) <= self.EXCERPT_LIMIT
                            and not SENSITIVE.search(excerpt)
                            and not any(ord(char) < 32 and char not in "\n\r\t" for char in excerpt)):
                        details[key] = {"draft_excerpt": excerpt}
                    if "draft" in row:
                        details.setdefault(key, {})["draft"] = self.checked_body(row)
                        if title := row.get("display_title"):
                            if not isinstance(title, str) or len(title) > 100 or not title.isprintable() or SENSITIVE.search(title):
                                raise ReviewError("The archive returned an invalid draft title.")
                            details[key]["display_title"] = title
                        if status == "pending" and row.get("suggested_preview") is not None:
                            details[key]["suggested_preview"] = self.checked_suggestion(
                                row["suggested_preview"], recommendation, path)
                    if same_authorization and "approved_at" in old:
                        record["approved_at"] = old["approved_at"]
                    elif status == "approved":
                        # An external approval first seen here may not predate the latest receipt.
                        record["approved_at"] = timestamp()
                    known[key] = record
                for key, record in known.items():
                    result = receipt.get(key)
                    if record["status"] != "approved" or record["release"] != proof or not result:
                        continue
                    row, finished = result
                    effect = row.get("effect")
                    after = effect.get("full_note_sha256") if isinstance(effect, dict) else None
                    if (row.get("body_sha256") == record["body_sha256"]
                            and isinstance(after, str) and HEX.fullmatch(after)
                            and effect.get("body_sha256") == record["body_sha256"]
                            and effect.get("archive_operation") == key and effect.get("rev") == after[:12]
                            and finished > datetime.fromisoformat(record["approved_at"])):
                        record.update(status="saved", saved_at=finished.isoformat())
                active = {row["operation"] for row in reviewable}
                for key in list(known):
                    if known[key]["status"] == "pending" and key not in active:
                        del known[key]
                unclear = any(key not in active and item["status"] == "approved" and item.get("release") == proof
                              for key, item in known.items())
                warning = ("An approval is recorded without a verified save in the latest maintenance result."
                           if unclear else
                           ARCHIVE_WRITE_UNAVAILABLE
                           if any(row.get("read_only") is True for row in reviewable) else
                           "Some destination suggestions are unavailable. Review a destination before approving."
                           if any(row.get("suggestions_unavailable") is True for row in reviewable) else "")
                # Only authorization metadata goes to the queue. Content and previews stay in memory.
                return ({key: {**item, **details[key]}
                         if key in details and item["status"] != "saved" else item
                         for key, item in known.items()
                         if item.get("release") == proof and (key in active or item["status"] in ("approved", "saved"))},
                        warning, True)
        except (ReviewError, OSError, KeyError, ValueError, TypeError, AttributeError, TimeoutError) as error:
            warning = str(error) if isinstance(error, ReviewError) else "The guarded archive is temporarily unavailable."
            try:
                known = self.cached(self.queue.read()["guarded"])
            except (ReviewError, OSError):
                known = {}
            return known, warning, False

    def completed_receipt(self, proof: str) -> tuple[list, datetime | None]:
        try:
            data = json.loads(read_private(self.profile / self.RECEIPT) or b"null")
            if (data.get("status") != "completed" or data.get("purpose") != "maintenance"
                    or data.get("approval_sha256") != proof or not isinstance(data.get("results"), list)):
                return [], None
            finished = datetime.fromisoformat(data["finished_at"])
            if finished.utcoffset() is not None:
                return [row for row in data["results"] if isinstance(row, dict)], finished
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ReviewError):
            pass
        return [], None

    def receipt(self, proof: str) -> dict:
        rows, finished = self.completed_receipt(proof)
        return {row["operation"]: (row, finished) for row in rows if row.get("disposition") == "NOTE"
                and row.get("advanced") is True and isinstance(row.get("operation"), str)}

    def maintenance_holds(self) -> tuple[int, int]:
        """Summarize the last run for this vault without opening a draft or provider."""
        try:
            active = self.binding()
            if active is None:
                return 0, 0
            rows, _ = self.completed_receipt(active[0])
        except (ReviewError, OSError):
            return 0, 0
        counts = Counter(row["disposition"] for row in rows if row.get("advanced") is False
                         and row.get("disposition") in ("SEMANTIC_PUBLICATION_UNAVAILABLE",
                                                        "SEMANTIC_SELECTION_UNAVAILABLE"))
        return counts["SEMANTIC_PUBLICATION_UNAVAILABLE"], counts["SEMANTIC_SELECTION_UNAVAILABLE"]

    @staticmethod
    def checked_result(rows, key, expected):
        if len(rows) == 1 and rows[0].get("operation") == key:
            row = rows[0]
            if row.get("disposition") == expected:
                return row
            reason = {
                "REVIEW_DRAFT_UNAVAILABLE": "The archive draft is no longer available. Select Refresh.",
                "PRIVATE_SOURCE": "The source is private and cannot be reviewed here.",
                "RECONCILE_REQUIRED": "The archived draft needs reconciliation before it can be reviewed.",
                "REVIEW_SOURCE_ATTRIBUTION_REQUIRED": "There is no verified user-authored text to approve.",
                "SOURCE_CONTENT_CHANGED": "The archive source changed. Refresh to check the draft again.",
                "SOURCE_TRANSCRIPT_RETRACTED": "The archive source was withdrawn. This draft is unavailable.",
                "SOURCE_WATERMARK_RETRACTED": "The archive source was withdrawn. This draft is unavailable.",
                "EXISTING_TARGET_CONFIRMED": "A matching note exists. Choose Append to note and select its path.",
                "DUPLICATE_CANDIDATE": "The existing note already contains this draft.",
                "TARGET_CHANGED": "The target could not be verified. Check the path and open a fresh preview.",
                "TARGET_CONFIRMATION_REQUIRED": "Choose the exact note destination and open a fresh preview.",
                "TARGET_NEEDS_NORMALIZATION": "The destination needs repair before it can be updated.",
                "REVIEW_CHANGED": "The draft or target changed. Refresh and open a new comparison.",
                "REVIEW_ALREADY_QUEUED": "This draft already has an approved destination. Select Refresh.",
                "TARGET_RECONCILIATION_REQUIRED": "The target needs reconciliation. Choose another destination or refresh.",
            }.get(row.get("disposition"))
            if reason:
                raise ReviewError(reason)
        raise ReviewError("The guarded draft or target changed. Open a fresh preview.")

    def target_action(self, action, key, kind, path, *extra, cancel=None):
        if not LEGACY_ID.fullmatch(key) or kind not in ("new", "existing"):
            raise ReviewError("Choose an available archive draft and destination.")
        path = target_path(path)
        options = {"cancel": cancel} if cancel is not None else {}
        proof, rows = self.invoke(action, key, "--" + kind, path, *extra, **options)
        expected = "REVIEW_READY" if action == "preview" else "REVIEW_APPROVED"
        row = self.checked_result(rows, key, expected)
        if row.get("path") != path:
            raise ReviewError("The guarded draft or target changed. Open a fresh preview.")
        return proof, row

    @staticmethod
    def checked_body(row: dict) -> str:
        body = row.get("draft")
        if (not isinstance(body, str) or not body.strip() or len(body) > 180_000
                or row.get("body_sha256") != sha256(body.encode("utf-8")).hexdigest()
                or SENSITIVE.search(body)
                or any(ord(char) < 32 and char not in "\n\r\t" for char in body)):
            raise ReviewError("The guarded archive did not return a complete, verified preview.")
        return body

    @staticmethod
    def checked_suggestion(preview: dict, kind: str, path: str) -> dict:
        if not isinstance(preview, dict):
            raise ReviewError("The archive returned an invalid suggested change.")
        revision, confirm = preview.get("expected_rev"), preview.get("confirm")
        if (kind not in ("new", "existing") or preview.get("kind") != kind or preview.get("path") != path
                or not path or not isinstance(confirm, str) or not HEX.fullmatch(confirm)
                or (kind == "new" and revision is not None)
                or (kind == "existing" and (not isinstance(revision, str) or not REVISION.fullmatch(revision)))):
            raise ReviewError("The archive returned a different target. Refresh before reviewing.")
        return {"kind": kind, "path": path, "expected_rev": revision, "confirm": confirm}

    def read(self, key: str, *, cancel=None) -> tuple[str, tuple[str, str]]:
        if not LEGACY_ID.fullmatch(key):
            raise ReviewError("Choose an available archive draft.")
        _, rows = self.invoke("read", key, **({"cancel": cancel} if cancel is not None else {}))
        return self.readable(self.checked_result(rows, key, "REVIEW_READABLE"))

    def readable(self, row: dict) -> tuple[str, tuple[str, str]]:
        body = self.checked_body(row)
        source = row.get("source_sha256")
        if not isinstance(source, str) or not HEX.fullmatch(source):
            raise ReviewError("The guarded archive did not verify the draft source.")
        return body, (row["body_sha256"], source)

    def read_legacy(self, key: str, kind: str, path: str, *, cancel=None):
        """Use only a read-only preview admitted by the verified older provider."""
        if not LEGACY_ID.fullmatch(key):
            raise ReviewError("Choose an available archive draft.")
        path = target_path(path) if path and kind in ("new", "existing") else ""
        args = ("--" + kind, path) if path else ("--suggested",)
        proof, rows = self.invoke("preview", key, *args, cancel=cancel)
        matched_fingerprint = None
        if (kind != "existing" and len(rows) == 1 and rows[0].get("operation") == key
                and rows[0].get("disposition") == "EXISTING_TARGET_CONFIRMED"):
            match = rows[0]
            path = self.readable_target(match)
            matched_fingerprint = (match.get("body_sha256"), match.get("source_sha256"))
            kind = "existing"
            second_proof, rows = self.invoke("preview", key, "--existing", path, cancel=cancel)
            if proof != second_proof:
                raise ReviewError("The guarded archive setup changed during review. Select Refresh.")
        if (not path and len(rows) == 1 and rows[0].get("operation") == key
                and rows[0].get("disposition") == "TARGET_CONFIRMATION_REQUIRED"):
            raise ReviewError("This archive needs a verified destination before it can open this draft. "
                              "Update the archive integration to open drafts without a destination.")
        result = self.checked_result(rows, key, "REVIEW_READY")
        verified_path = self.readable_target(result)
        revision = result.get("expected_rev")
        if ((path and path != verified_path)
                or (kind == "existing" and not isinstance(revision, str))
                or (kind != "existing" and revision is not None)
                or (revision is not None and not REVISION.fullmatch(revision))):
            raise ReviewError("The guarded archive returned a different target. Refresh before reviewing.")
        body, fingerprint = self.readable(result)
        if matched_fingerprint is not None and matched_fingerprint != fingerprint:
            raise ReviewError("The draft source changed during review. Select Refresh.")
        return body, fingerprint, verified_path, "existing" if revision else "new"

    @staticmethod
    def readable_target(row: dict) -> str:
        path = row.get("path")
        if not isinstance(path, str):
            raise ReviewError("The guarded archive did not verify the draft destination.")
        return target_path(path)

    def preview(self, key: str, kind: str, path: str, *, cancel=None) -> dict:
        _, row = self.target_action("preview", key, kind, path, cancel=cancel)
        self.readable(row)
        token = row.get("confirm")
        rev = row.get("expected_rev")
        valid_revision = rev is None if kind == "new" else isinstance(rev, str) and REVISION.fullmatch(rev)
        read_only = row.get("read_only", False)
        valid_token = isinstance(token, str) and HEX.fullmatch(token)
        if read_only is True:
            valid_token = "confirm" not in row
        if type(read_only) is not bool or not valid_token or not valid_revision:
            raise ReviewError("The guarded archive did not return a complete, verified preview.")
        return row

    def approve(self, key: str, kind: str, path: str, confirmation: str) -> None:
        if not HEX.fullmatch(confirmation):
            raise ReviewError("Open the guarded draft preview before approving.")
        start = timestamp()
        proof, row = self.target_action("approve", key, kind, path, "--confirm", confirmation)
        with self.queue.edit() as data:
            old = data["guarded"].get(key, {})
            data["guarded"][key] = {**old, "status": "approved", "path": path, "approved_kind": kind,
                                    "body_sha256": row["body_sha256"], "source_sha256": row["source_sha256"],
                                    "release": proof, "approved_at": start}

    def backup(self) -> dict | None:
        active = self.binding()
        if not active:
            return None
        lifecycle = self.profile / self.LIFECYCLE
        source = self.profile / "cache/n15recur-release"
        output = private_directory(self.queue.root) / "guarded-review-backup.zip"
        with file_lock(filesafe(lifecycle), timeout=3), file_lock(filesafe(self.queue.root / "backup.lock")):
            if self.binding() != active:
                raise ReviewError("The guarded archive binding changed. Retry the backup.")
            with tempfile.TemporaryDirectory(prefix=".guarded-backup-", dir=self.queue.root) as directory:
                root = Path(directory)
                manifest = {}
                with ZipFile(root / "review.zip", "x", ZIP_DEFLATED) as bundle:
                    for name in self.JOURNALS + self.WATERMARKS:
                        path = filesafe(source / name)
                        if not path.is_file():
                            continue
                        if name in self.JOURNALS:
                            if path.stat().st_size > MAX_STATE:
                                raise ReviewError("A guarded review journal exceeds the local backup limit.")
                            uri = path.as_uri() + "?mode=ro"
                            with closing(sqlite3.connect(uri, uri=True, timeout=3)) as origin:
                                with closing(sqlite3.connect(root / name)) as clone:
                                    origin.backup(clone, pages=128)
                                    if clone.execute("pragma quick_check").fetchall() != [("ok",)]:
                                        raise ReviewError("A guarded review journal did not pass verification.")
                            path = root / name
                        raw = read_private(path)
                        manifest[name] = sha256(raw).hexdigest()
                        bundle.writestr(name, raw)
                    bundle.writestr("manifest.json", json.dumps({"approval": active[0], "files": manifest}))
                if not set(self.JOURNALS[:2]).issubset(manifest):
                    raise ReviewError("The guarded archive draft journals are unavailable.")
                with ZipFile(root / "review.zip") as bundle:
                    if any(sha256(bundle.read(name)).hexdigest() != value for name, value in manifest.items()):
                        raise ReviewError("The guarded archive backup did not pass verification.")
                raw = read_private(root / "review.zip")
                replace_private(output, raw)
        return {"files": len(manifest), "sha256": sha256(raw).hexdigest()}


def provider_error(diagnostics: bytes) -> str:
    """Display known reasons without exposing stderr, source text or local paths."""
    for line in reversed(diagnostics.splitlines()):
        try:
            error = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(error, dict) or error.get("disposition") != "REVIEW_FAILED":
            continue
        reason = error.get("reason")
        if reason == "ARCHIVE_REVIEW_BUSY":
            return "Guarded maintenance is running. Refresh after it finishes."
        if reason in ("ARCHIVE_REVIEW_AUTHORITY_INVALID", "ARCHIVE_REVIEW_ADAPTER_CHANGED",
                      "ARCHIVE_REVIEW_SCOPE_CHANGED"):
            return "The archive reader and its verified profile could not be matched."
        if reason in ("HOST_RUNTIME_CHANGED", "APPROVED_PROFILE_INPUT_CHANGED", "APPROVED_MCP_CHANGED",
                      "HOST_SCHEMA_NOT_APPROVED", "HOST_SCHEDULER_NOT_APPROVED", "UNRECOGNIZED_CONFIG_BYTES"):
            return "The archive setup changed after verification. Verify its integration before retrying."
        if reason in ("CRON_DEFINITION_CHANGED", "SCHEDULER_OWNER_PROOF_MISSING"):
            return "The archive could not verify its maintenance task. Check the task before retrying."
        if reason in ("SOURCE_CONTENT_CHANGED", "SOURCE_BOUNDARY_CHANGED", "SOURCE_WATERMARK_CHANGED",
                      "VAULT_CHAIN_CHANGED") or error.get("worker_error_class") == "DraftIntegrityError":
            return "An archive integrity check needs attention. Open the latest maintenance result before retrying."
        if error.get("worker_error_class") == "GuardError":
            return "The guarded archive refused review. Verify the Hermes profile and its approved setup, then refresh."
        break
    return "The archive could not verify this request. Refresh or check the archive integration."


def stop_provider(process: subprocess.Popen) -> None:
    """Stop the entry point and the worker it owns before returning a timeout."""
    if process.poll() is not None:
        return
    system = os.environ.get("SystemRoot")
    if os.name == "nt" and system:
        taskkill = Path(system) / "System32/taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/pid", str(process.pid), "/t", "/f"], timeout=5,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
    elif os.name != "nt":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)


@contextmanager
def provider_job(process: subprocess.Popen, *, cancellable: bool):
    """Own a Windows read worker's descendants as well as the stdio parent."""
    if os.name != "nt" or not cancellable:
        yield
        return
    job = None
    try:
        try:
            import pywintypes
            import win32api
            import win32con
            import win32job

            job = win32job.CreateJobObject(None, "")
            limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
            handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid)
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
        except ImportError:
            pass
        except pywintypes.error:
            # A restricted Windows host can forbid assigning a nested job.
            pass
        yield
    finally:
        if job is not None:
            job.Close()


def run_provider(command: list[str], profile: Path, excluded: set[str], timeout: float, cancel) -> tuple[int, bytes, bytes]:
    """Keep provider output private and support cancellation of a background list."""
    if cancel is not None and cancel.is_set():
        raise ReviewError("Archive verification was cancelled.")
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostics:
        with subprocess.Popen(
                command, cwd=profile, env={k: v for k, v in os.environ.items() if k.upper() not in excluded},
                stdin=subprocess.DEVNULL, stdout=output, stderr=diagnostics,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
        ) as process, provider_job(process, cancellable=cancel is not None):
            try:
                deadline = monotonic() + timeout
                while process.poll() is None:
                    if cancel is not None and cancel.is_set():
                        raise ReviewError("Archive verification was cancelled.")
                    if (os.fstat(output.fileno()).st_size > MAX_STATE
                            or os.fstat(diagnostics.fileno()).st_size > 1024 * 1024):
                        raise ReviewError("The guarded archive response exceeds the local size limit.")
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        process.wait(timeout=min(remaining, 0.1))
                    except subprocess.TimeoutExpired:
                        continue
                code = process.returncode
            except (subprocess.TimeoutExpired, ReviewError):
                stop_provider(process)
                raise
        output.seek(0)
        diagnostics.seek(0, os.SEEK_END)
        diagnostics.seek(max(0, diagnostics.tell() - 65536))
        return code, output.read(MAX_STATE + 1), diagnostics.read(65536)
