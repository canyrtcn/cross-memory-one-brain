"""Optional adapter for an already enabled local guarded archive provider."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import (HEX, LEGACY_ID, MAX_STATE, Queue, ReviewError, filesafe,
                                          private_directory, read_private, replace_private, target_path, timestamp)


class GuardedReview:
    ENTRY = "scripts/n15recur_maintenance.py"
    MANIFEST = "scripts/n15recur-release.json"
    RECEIPT = "cache/n15recur-maintenance-result.json"
    JOURNALS = ("n15recur_archive_drafts.sqlite3", "n15recur_topic_orders.sqlite3",
                "n15recur_capture_intents.sqlite3", "n15recur_vault_effects.sqlite3")
    WATERMARKS = ("obsidian_processed_sessions.json", "obsidian_processed_sessions.json.bak",
                  "obsidian_processed_sessions.json.work.json", "obsidian_source_overrides.json")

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
            enable = json.loads(read_private(self.profile / "scripts/n15recur-enable.json") or b"null")
            selection = json.loads(read_private(self.profile / "scripts/n15recur-launch.json") or b"null")
            runtime = self.profile / "mcp-envs/obsidian-mcp" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            entry = read_private(self.profile / self.ENTRY)
            if (manifest["profile"] == str(self.profile) and enable == {"enable_prepared_release": fingerprint}
                    and selection["profile"] == str(self.profile) and selection["prepared_release"] == fingerprint
                    and selection.get("replay_only", False) is False
                    and selection["python"] == str(runtime) and filesafe(runtime).is_file()
                    and entry and sha256(entry).hexdigest() == manifest["profile_inputs_sha256"][self.ENTRY]):
                return fingerprint, runtime
        except (OSError, ValueError, TypeError, KeyError):
            pass
        raise ReviewError("The guarded archive profile needs its verified setup before review can open.")

    def invoke(self, action: str, *args: str) -> tuple[str, list]:
        active = self.binding()
        if not active:
            raise ReviewError("No enabled guarded archive is bound to this vault.")
        fingerprint, runtime = active
        excluded = {"HERMES_HOME", "HERMES_STATE_DB", "OBSIDIAN_SESSION_STATE", "PYTHONPATH",
                    "PYTHONHOME", "VIRTUAL_ENV"}
        try:
            process = subprocess.run(
                [str(runtime), "-B", "-Xutf8", str(self.profile / self.ENTRY), "--review", action, *args],
                cwd=self.profile, env={k: v for k, v in os.environ.items() if k.upper() not in excluded},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=45, encoding="utf-8", check=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            data = json.loads(process.stdout)
            if (data.get("purpose") == "maintenance" and isinstance(data["results"], list)
                    and self.binding() == active):
                return fingerprint, data["results"]
        except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
            pass
        raise ReviewError("The guarded archive could not complete review. Refresh and check its latest maintenance result.")

    def list(self) -> tuple[dict, str]:
        try:
            if self.binding() is None:
                return {}, ""
            proof, rows = self.invoke("list")
            receipt = self.receipt(proof)
            with self.queue.edit() as data:
                known = data["guarded"]
                for row in rows:
                    key, body, source = row.get("operation"), row.get("body_sha256"), row.get("source_sha256")
                    if (not isinstance(key, str) or not LEGACY_ID.fullmatch(key)
                            or row.get("disposition") not in ("REVIEW_NEEDS_TARGET", "REVIEW_QUEUED")
                            or not isinstance(body, str) or not HEX.fullmatch(body)
                            or not isinstance(source, str) or not HEX.fullmatch(source)):
                        continue
                    status = "approved" if row["disposition"] == "REVIEW_QUEUED" else "pending"
                    approved = row.get("approved_target") if status == "approved" else None
                    path = target_path(approved or row.get("suggested_new_target")
                                       or f"wiki/research/Maintenance review/Capture {key}.md")
                    old = known.get(key, {})
                    record = {"status": status, "path": path, "body_sha256": body, "source_sha256": source,
                              "release": proof, "suggestions": [target_path(s["path"])
                              for s in row.get("suggestions", []) if isinstance(s.get("path"), str)]}
                    if status == "approved" and all(record[name] == old.get(name)
                                                   for name in ("status", "path", "body_sha256", "release")):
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
                active = {row.get("operation") for row in rows if isinstance(row, dict)
                          and row.get("disposition") in ("REVIEW_NEEDS_TARGET", "REVIEW_QUEUED")}
                unclear = any(key not in active and item["status"] == "approved"
                              for key, item in known.items())
                warning = ("An approval is recorded without a verified save in the latest maintenance result."
                           if unclear else "")
                return ({key: item for key, item in known.items()
                         if key in active or item["status"] in ("approved", "saved")}, warning)
        except (ReviewError, OSError, KeyError, ValueError, TypeError, AttributeError, TimeoutError) as error:
            known = self.queue.read()["guarded"]
            warning = str(error) if isinstance(error, ReviewError) else "The guarded archive is temporarily unavailable."
            return {key: item for key, item in known.items() if item["status"] != "pending"}, warning

    def receipt(self, proof: str) -> dict:
        try:
            data = json.loads(read_private(self.profile / self.RECEIPT) or b"null")
            if (data.get("status") != "completed" or data.get("purpose") != "maintenance"
                    or data.get("approval_sha256") != proof):
                return {}
            finished = datetime.fromisoformat(data["finished_at"])
            return {row["operation"]: (row, finished) for row in data["results"]
                    if row.get("disposition") == "NOTE" and row.get("advanced") is True}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {}

    def target_action(self, action, key, kind, path, *extra):
        if not LEGACY_ID.fullmatch(key) or kind not in ("new", "existing"):
            raise ReviewError("Choose an available archive draft and destination.")
        proof, rows = self.invoke(action, key, "--" + kind, target_path(path), *extra)
        expected = "REVIEW_READY" if action == "preview" else "REVIEW_APPROVED"
        if (len(rows) != 1 or rows[0].get("disposition") != expected
                or rows[0].get("operation") != key or rows[0].get("path") != path):
            raise ReviewError("The guarded draft or target changed. Open a fresh preview.")
        return proof, rows[0]

    def preview(self, key: str, kind: str, path: str) -> dict:
        _, row = self.target_action("preview", key, kind, path)
        body, token = row.get("draft"), row.get("confirm")
        if (not isinstance(body, str) or not body.strip() or len(body) > 180_000
                or not isinstance(token, str) or not HEX.fullmatch(token)):
            raise ReviewError("The guarded provider did not return a complete preview.")
        return row

    def approve(self, key: str, kind: str, path: str, confirmation: str) -> None:
        if not HEX.fullmatch(confirmation):
            raise ReviewError("Open the guarded draft preview before approving.")
        start = timestamp()
        proof, row = self.target_action("approve", key, kind, path, "--confirm", confirmation)
        with self.queue.edit() as data:
            old = data["guarded"].get(key, {})
            data["guarded"][key] = {**old, "status": "approved", "path": path,
                                    "body_sha256": row["body_sha256"], "source_sha256": row["source_sha256"],
                                    "release": proof, "approved_at": start}

    def backup(self) -> dict | None:
        active = self.binding()
        if not active:
            return None
        lifecycle = self.profile / "cache/n15recur-release-lifecycle.lock"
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
