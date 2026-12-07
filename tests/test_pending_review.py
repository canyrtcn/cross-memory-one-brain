"""Exercise recovery and review decisions through real files and the local MCP server."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from cm1b_install.guarded_review import GuardedReview
from cm1b_install.review import Review, terminal
from cm1b_install.setup_cli import PAYLOAD
from payload.scripts import review_queue
from tests.filesystem import TemporaryDirectory


class ReviewTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="cm1b-review-test-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.vault = self.root / "Vault"
        self.vault.mkdir()
        self.private = self.root / "state"
        self.review = Review(self.vault, root=self.private)
        self.queue = self.review.queue
        self.key = self.queue.add("Fixture architecture decision",
                                  "Keep the parser independent from its storage.\n\nUse small fixtures for tests.",
                                  {"kind": "local"})

    def test_create_approval_and_verified_save_are_distinct(self):
        rows, warning = self.review.list()
        row = rows[0]
        self.assertEqual((row.id, row.status, warning), (self.key, "pending", ""))
        with self.assertRaisesRegex(review_queue.ReviewError, "approve"):
            self.review.save(self.key)
        plan = self.review.preview(self.key, "new", row.path)
        self.review.approve(plan)
        self.assertEqual(self.review.list()[0][0].status, "approved")
        target = self.vault / row.path
        self.assertFalse(target.exists())
        self.review.save(self.key)
        self.assertEqual(self.review.list()[0][0].status, "saved")
        before = target.read_bytes()
        self.assertIn(plan.body.encode(), before)
        self.review.save(self.key)
        self.assertEqual(target.read_bytes(), before)

    def test_update_refuses_a_stale_target_and_retries_with_new_approval(self):
        target = self.vault / "Existing.md"
        target.write_text("# Existing\n\nOriginal decision.\n", encoding="utf-8")
        preview = self.review.preview(self.key, "existing", target.name)
        self.assertIn("Original decision.", preview.current)
        self.review.approve(preview)
        target.write_text("# Existing\n\nConcurrent editor change.\n", encoding="utf-8")
        with self.assertRaisesRegex(review_queue.ReviewError, "target changed"):
            self.review.save(self.key)
        self.assertNotIn("parser", target.read_text(encoding="utf-8"))
        fresh = self.review.preview(self.key, "existing", target.name)
        self.review.approve(fresh)
        self.review.save(self.key)
        result = target.read_text(encoding="utf-8")
        self.assertIn("Concurrent editor change.", result)
        self.assertIn(fresh.body, result)
        self.assertEqual(self.review.list()[0][0].status, "saved")

    def test_interrupted_receipt_recovers_without_duplicate_note_or_write(self):
        path = self.review.list()[0][0].path
        self.review.approve(self.review.preview(self.key, "new", path))
        with patch.object(review_queue, "replace_private", side_effect=OSError("synthetic interruption")):
            with self.assertRaises(OSError):
                self.review.save(self.key)
        self.assertEqual(self.review.list()[0][0].status, "approved")
        saved = (self.vault / path).read_bytes()
        self.review.save(self.key)
        self.assertEqual((self.vault / path).read_bytes(), saved)
        self.assertEqual(self.review.list()[0][0].status, "saved")

    def test_paths_privacy_and_backup_recovery(self):
        row = self.review.list()[0][0]
        private = "name" + "@" + "example.invalid"
        with self.assertRaisesRegex(review_queue.ReviewError, "sensitive"):
            self.queue.add("Fixture privacy", private, {"kind": "local"})
        for path in ("../outside.md", "/tmp/outside.md", "Inbox/CON.md", ".obsidian/settings.md"):
            with self.assertRaisesRegex(review_queue.ReviewError, "relative"):
                self.review.preview(self.key, "new", path)
        self.review.approve(self.review.preview(self.key, "new", row.path))
        proof = self.review.backup()
        self.assertRegex(proof["sha256"], r"^[a-f0-9]{64}$")
        with self.assertRaisesRegex(review_queue.ReviewError, "already exists"):
            self.queue.restore()
        self.queue.path.unlink()
        preserved = self.review.backup()
        self.assertTrue(preserved["retained"])
        self.assertEqual(preserved["sha256"], proof["sha256"])
        self.assertEqual(self.queue.restore(), 1)
        self.assertEqual(self.review.list()[0][0].status, "pending")
        self.assertFalse((self.vault / row.path).exists())

    def test_notification_dedup_shared_by_terminal_and_desktop(self):
        rows = self.review.list()[0]
        calls = []
        failed = self.review.notify(rows, lambda _: False)
        self.assertEqual(failed, {"pending": 1, "attempted": True, "sent": False})
        self.assertEqual(self.review.notify(rows, lambda count: calls.append(count) or True)["sent"], True)
        reopened = Review(self.vault, root=self.private)
        self.assertFalse(reopened.notify(rows, lambda count: calls.append(count))["attempted"])
        self.assertEqual(calls, [1])
        other = self.root / "Other vault"
        other.mkdir()
        self.assertEqual(Review(other, root=self.private).list()[0], [])
        self.assertFalse((other / "Inbox").exists())

    @unittest.skipUnless(os.name == "nt", "Windows file sharing and ACLs")
    def test_windows_review_state_permissions_and_transient_replace(self):
        shell = review_queue.windows_powershell()
        identity = """
$acl = Get-Acl -LiteralPath $env:CM1B_TEST_REVIEW_DIRECTORY
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed = @($user,'S-1-5-18')
$rules = $acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])
if (-not $acl.AreAccessRulesProtected -or $rules.Count -ne 2) { exit 1 }
foreach ($rule in $rules) {
  if ($rule.IdentityReference.Value -notin $allowed -or $rule.IsInherited) { exit 2 }
}
"""
        result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", identity],
                                env={**os.environ, "CM1B_TEST_REVIEW_DIRECTORY": str(self.queue.root)},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0)
        original = os.replace
        locked = PermissionError("test sharing violation")
        locked.winerror = 32
        count = 0

        def replace(source, target):
            nonlocal count
            count += 1
            if count == 1:
                raise locked
            original(source, target)

        with patch.object(review_queue.os, "replace", side_effect=replace):
            self.queue.add("Separate draft", "Confirm the revision before changing a note.", {"kind": "local"})
        self.assertEqual(count, 2)
        self.assertEqual(len(self.review.list()[0]), 2)

    def test_terminal_approves_but_waits_for_save(self):
        with patch("builtins.input", side_effect=["1", "", "n", "approve", "1", "s", "q"]):
            with patch("builtins.print") as output:
                self.assertEqual(terminal(self.review), 0)
        self.assertIn("Approved. Open this draft again to save it.", str(output.call_args_list))
        self.assertEqual(self.review.list()[0][0].status, "saved")

    def test_hermes_source_proof_detects_retraction_or_edit(self):
        profile = self.root / "hermes"
        (profile / "scripts").mkdir(parents=True)
        (profile / "cache").mkdir()
        (profile / "scripts/obsidian_backup_config.json").write_text(
            json.dumps({"vault": str(self.vault)}), encoding="utf-8")
        oid = "fixture-operation"
        db = profile / "state.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript("""
                create table sessions(id text, source text);
                create table messages(id integer, session_id text, role text, content text, timestamp real);
                insert into sessions values('session', 'cli');
                insert into messages values(1, 'session', 'user', 'Keep a stable renderer.', 10.0);
                insert into messages values(2, 'session', 'assistant', 'Confirmed.', 11.0);
            """)
        work = {"version": 1, "pending": {"session": {"operation_id": oid, "upto": 2}},
                "operations": {oid: {"session_id": "session", "upto": 2, "phase": "pending", "steps": {}}}}
        (profile / "cache/obsidian_processed_sessions.json.work.json").write_text(json.dumps(work), encoding="utf-8")
        state_paths = {"HOME": str(self.root), "USERPROFILE": str(self.root),
                       "LOCALAPPDATA": str(self.root), "XDG_STATE_HOME": str(self.root)}
        command = [sys.executable, "-B", str(PAYLOAD / "scripts/session_dedupe.py"), "--hermes-home", str(profile)]
        with patch.dict(os.environ, state_paths):
            produced = subprocess.run(command + ["stage-review", "--operation-id", oid], encoding="utf-8",
                                      input=json.dumps({"title": "Renderer", "body": "Keep a stable renderer."}),
                                      capture_output=True)
            self.assertEqual(produced.returncode, 0, produced.stdout)
            service = Review(self.vault)
            row = service.list()[0][0]
            self.assertEqual(row.origin, "Hermes maintenance")
            plan = service.preview(row.id, "new", row.path)
            service.approve(plan)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("update messages set content='A different decision' where id=1")
            with self.assertRaisesRegex(review_queue.ReviewError, "source changed"):
                service.save(row.id)
            self.assertFalse((self.vault / row.path).exists())


class GuardedReviewTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="cm1b-guard-review-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        vault, self.profile = self.root / "Vault", self.root / "Profile"
        vault.mkdir()
        self.cache = self.profile / "cache/n15recur-release"
        self.cache.mkdir(parents=True)
        self.review = Review(vault, root=self.root / "private", profile=self.profile)
        self.provider = self.review.guarded
        self.key, self.body, self.source = "a" * 24, "b" * 64, "c" * 64
        self.release, self.path = "d" * 64, "wiki/research/Sample.md"
        self.row = {"operation": self.key, "disposition": "REVIEW_NEEDS_TARGET",
                    "body_sha256": self.body, "source_sha256": self.source, "suggested_new_target": self.path}

    def test_legacy_status_requires_matching_later_receipt(self):
        entry = {**self.row, "disposition": "REVIEW_APPROVED", "path": self.path}
        with patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))):
            with patch.object(self.provider, "invoke", return_value=(self.release, [self.row])):
                self.assertEqual(self.review.list()[0][0].status, "pending")
            with patch.object(self.provider, "invoke", return_value=(self.release, [entry])):
                self.provider.approve(self.key, "new", self.path, "f" * 64)
            pending_receipt = {"purpose": "maintenance", "approval_sha256": "e" * 64, "status": "completed",
                               "finished_at": "2100-01-01T00:00:00+00:00", "results": [
                                   {**entry, "disposition": "NOTE", "advanced": True,
                                    "effect": {"full_note_sha256": "3" * 64, "rev": "3" * 12,
                                               "body_sha256": self.body, "archive_operation": self.key}}]}
            filename = self.profile / GuardedReview.RECEIPT
            with patch.object(self.provider, "invoke", return_value=(self.release, [])):
                filename.write_text(json.dumps(pending_receipt), encoding="utf-8")
                self.assertEqual(self.review.list()[0][0].status, "approved")
                pending_receipt["approval_sha256"] = self.release
                pending_receipt["results"][0]["effect"]["archive_operation"] = "0" * 24
                filename.write_text(json.dumps(pending_receipt), encoding="utf-8")
                self.assertEqual(self.review.list()[0][0].status, "approved")
                pending_receipt["results"][0]["effect"]["archive_operation"] = self.key
                filename.write_text(json.dumps(pending_receipt), encoding="utf-8")
                self.assertEqual(self.review.list()[0][0].status, "saved")

    def test_guarded_snapshot_contains_verified_database_bytes(self):
        for name in self.provider.JOURNALS[:2]:
            with closing(sqlite3.connect(self.cache / name)) as conn, conn:
                conn.execute("create table fixture(id int)")
                conn.execute("insert into fixture values(1)")
        with patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))):
            digest = self.review.backup()["guarded_snapshot"]
        path = self.review.queue.root / "guarded-review-backup.zip"
        self.assertEqual(digest["sha256"], sha256(path.read_bytes()).hexdigest())
        with ZipFile(path) as bundle:
            proof = json.loads(bundle.read("manifest.json"))
            for name in self.provider.JOURNALS[:2]:
                self.assertEqual(sha256(bundle.read(name)).hexdigest(), proof["files"][name])


if __name__ == "__main__":
    unittest.main()
