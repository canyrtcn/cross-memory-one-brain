"""Exercise recovery and review decisions through real files and the local MCP server."""
from contextlib import closing, redirect_stdout
from hashlib import sha256
from io import StringIO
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
from cm1b_install.review import Preview, Review, cli, terminal, resulting_note, validated_preview
from cm1b_install.setup_cli import PAYLOAD
from payload.scripts import review_queue
from payload.scripts.osb_platform import file_lock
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
        self.assertEqual(before.decode(), resulting_note(plan)[0])
        self.review.save(self.key)
        self.assertEqual(target.read_bytes(), before)
        with self.assertRaisesRegex(review_queue.ReviewError, "This draft was already saved"):
            self.review.reject(self.key)
        self.assertEqual(self.queue.read()["drafts"][self.key]["status"], "saved")
        self.assertEqual(target.read_bytes(), before)

    def test_reject_revokes_approval_and_cannot_be_undone_by_a_stale_preview(self):
        with patch.object(self.review, "_read_target", return_value=(None, "")):
            plan = self.review.preview(self.key, "new", "Decision.md")
            self.review.approve(plan)
        self.review.reject(self.key)
        rejected = self.queue.read()["drafts"][self.key]
        self.assertEqual(rejected["status"], "rejected")
        self.assertTrue(rejected["rejected_at"])
        self.assertNotIn("approval", rejected)
        with self.assertRaisesRegex(review_queue.ReviewError, "rejected"):
            self.review.preview(self.key, "new", "Decision.md")
        # The lock must also catch a rejection between rechecking and recording.
        with patch.object(self.review, "preview", return_value=plan):
            with self.assertRaisesRegex(review_queue.ReviewError, "rejected"):
                self.review.approve(plan)
        with self.assertRaisesRegex(review_queue.ReviewError, "approve"):
            self.review.save(self.key)
        self.assertEqual(self.queue.add(plan.title, plan.body, {"kind": "local"}), self.key)
        self.review.reject(self.key)
        self.assertEqual(self.queue.read()["drafts"], {self.key: rejected})
        self.assertEqual(self.review.notify(self.review.list()[0], self.fail)["pending"], 0)
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_rejection_survives_verified_restore_and_requires_an_intact_draft(self):
        other = self.queue.add("Other", "Already published.", {"kind": "local"})
        with self.queue.edit() as data:
            data["drafts"][other].update(status="saved", saved_rev="receipt")
        self.review.reject(self.key)
        before = self.queue.read()
        self.review.backup()
        self.queue.path.unlink()
        self.assertEqual(self.queue.restore(), 2)
        self.assertEqual(self.queue.read(), before)
        self.assertEqual([row.status for row in self.review.list()[0]], ["saved", "rejected"])
        for field, value in (("title", "Edited"), ("body", "Edited"), ("source", {"kind": "other"}),
                             ("status", "removed"), ("approval", {})):
            with self.subTest(field=field), self.assertRaisesRegex(review_queue.ReviewError, "integrity"):
                with self.queue.edit() as data:
                    data["drafts"][self.key][field] = value
        self.assertEqual(self.queue.read(), before)
        # Even a recomputed backup checksum cannot bypass the per-draft digest.
        before["drafts"][self.key]["body"] = "Modified"
        review_queue.replace_private(self.queue.backup_path, review_queue.encode(
            {"review": before, "sha256": review_queue.digest(before)}))
        self.queue.path.unlink()
        with self.assertRaisesRegex(review_queue.ReviewError, "integrity"):
            self.queue.restore()
        self.assertFalse(self.queue.path.exists())

    def test_cli_reject_and_guarded_refusal(self):
        original = self.queue.path.read_bytes()
        with self.assertRaisesRegex(review_queue.ReviewError, "Guarded archive drafts cannot be rejected here"):
            self.review.reject("guarded:" + "a" * 24)
        self.assertEqual(self.queue.path.read_bytes(), original)
        output = StringIO()
        with patch("cm1b_install.review.Review", return_value=self.review), redirect_stdout(output):
            self.assertEqual(cli(["--vault", str(self.vault), "reject", self.key]), 0)
        self.assertEqual(json.loads(output.getvalue()), {"id": self.key, "status": "rejected"})
        self.assertEqual(self.review.list()[0][0].status, "rejected")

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
        self.assertEqual(result, resulting_note(fresh)[0])
        self.assertEqual(self.review.list()[0][0].status, "saved")

    def test_guarded_creation_with_invalid_note_format_fails_before_approval(self):
        invalid = Preview("guarded:" + "a" * 24, "Notes", "## Heading only", "new",
                          "wiki/research/Notes.md", None, "b" * 64)
        with self.assertRaisesRegex(review_queue.ReviewError, "format needs attention"):
            validated_preview(invalid)
        self.assertFalse((self.vault / invalid.path).exists())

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
$ErrorActionPreference = 'Stop'
$acl = [System.IO.Directory]::GetAccessControl(
  $env:CM1B_TEST_REVIEW_DIRECTORY, [System.Security.AccessControl.AccessControlSections]::Access)
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed = @(@($user,'S-1-5-18') | Sort-Object -Unique)
$rules = $acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])
if (-not $acl.AreAccessRulesProtected -or $rules.Count -ne $allowed.Count) {
  Write-Output "Protected=$($acl.AreAccessRulesProtected); rules=$($rules.Count); expected=$($allowed.Count)"
  exit 1
}
$actual = @($rules | ForEach-Object { $_.IdentityReference.Value } | Sort-Object -Unique)
if (Compare-Object $allowed $actual) { throw 'Unexpected review directory ACL identities' }
foreach ($rule in $rules) {
  if ($rule.IsInherited -or $rule.AccessControlType -ne 'Allow' -or
      $rule.FileSystemRights -ne 'FullControl') { throw 'Unexpected review directory permissions' }
}
"""
        result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", identity],
                                env={**os.environ, "CM1B_TEST_REVIEW_DIRECTORY": str(self.queue.root)},
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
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
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("update messages set content='Keep a stable renderer.' where id=1")
            service.reject(row.id)
            retry = subprocess.run(command + ["stage-review", "--operation-id", oid], encoding="utf-8",
                                   input=json.dumps({"title": "Renderer", "body": "Keep a stable renderer."}),
                                   capture_output=True, check=True)
            self.assertEqual(json.loads(retry.stdout), {"review_id": row.id, "status": "rejected"})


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

    def provider_script(self, text, *, name=GuardedReview.ENTRY):
        script = self.profile / name
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(text, encoding="utf-8")
        return script

    def test_read_one_verified_archive_draft_without_a_destination_or_queue_write(self):
        body = "## Release procedure\n\nPreserve the previous installer."
        verified = {**self.row, "draft": body, "body_sha256": sha256(body.encode()).hexdigest(),
                    "disposition": "REVIEW_READABLE"}
        with patch.object(self.provider, "invoke", return_value=(self.release, [verified])) as invoke:
            title, content, hashes = self.review.read_archive("guarded:" + self.key)
            self.assertEqual((title, content), ("Release procedure", body))
            self.assertEqual(hashes, (verified["body_sha256"], self.source))
            invoke.assert_called_once_with("read", self.key)
        for invalid in ({**verified, "operation": "0" * 24}, {**verified, "body_sha256": "0" * 64},
                        {**verified, "source_sha256": None}, {**verified, "disposition": "PRIVATE_SOURCE"}):
            with self.subTest(invalid=set(invalid)), patch.object(self.provider, "invoke",
                                                                 return_value=(self.release, [invalid])):
                with self.assertRaises(review_queue.ReviewError):
                    self.review.read_archive("guarded:" + self.key)
        self.assertFalse(self.review.queue.path.exists())

    def test_older_provider_opens_a_verified_draft_via_its_read_only_target_preview(self):
        # This fixture exercises the standalone provider, even in a paired desktop bundle.
        provider_only = patch("cm1b_install.guarded_review.installed_reader", return_value=None)
        provider_only.start()
        self.addCleanup(provider_only.stop)
        from cm1b_install.review import Draft

        body = "## Release checklist\n\nVerify the previous installer."
        result = {**self.row, "path": self.path, "draft": body, "expected_rev": "b" * 12,
                  "body_sha256": sha256(body.encode()).hexdigest(), "disposition": "REVIEW_READY"}
        matched = {key: result[key] for key in ("operation", "path", "body_sha256", "source_sha256")}
        matched["disposition"] = "EXISTING_TARGET_CONFIRMED"
        self.provider_script(f"""
import argparse
import json
parser = argparse.ArgumentParser()
parser.add_argument("--review", action="store_true")
cmds = parser.add_subparsers(dest="action", required=True)
preview = cmds.add_parser("preview")
preview.add_argument("operation")
target = preview.add_mutually_exclusive_group(required=True)
target.add_argument("--suggested", action="store_true")
target.add_argument("--existing")
request = parser.parse_args()
assert request.operation == {self.key!r}
assert request.suggested or request.existing == {self.path!r}
print(json.dumps({{"purpose": "maintenance", "results": [{matched!r} if request.suggested else {result!r}]}}))
raise SystemExit(1 if request.suggested else 0)
""")
        draft = Draft("guarded:" + self.key, "Archive draft", "pending", "Guarded archive", "", verified=False)
        with patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))):
            viewed = self.review.open_archive(draft)
        self.assertEqual((viewed.title, viewed.body, viewed.path, viewed.recommendation),
                         ("Release checklist", body, self.path, "existing"))
        self.assertEqual(viewed.fingerprint, (result["body_sha256"], self.source))
        self.assertFalse(self.review.queue.path.exists())
        self.assertEqual(list(self.review.queue.vault.iterdir()), [])

    def test_read_refusal_does_not_try_an_alternate_route_or_display_unverified_content(self):
        from cm1b_install.review import Draft

        row = Draft("guarded:" + self.key, "Archive draft", "pending", "Guarded archive", "", verified=False)
        denial = review_queue.ReviewError("The guarded archive refused review.")
        with patch.object(self.provider, "invoke", side_effect=denial) as invoke:
            with self.assertRaisesRegex(review_queue.ReviewError, "refused review"):
                self.review.open_archive(row)
        invoke.assert_called_once_with("read", self.key)
        self.assertFalse(self.review.queue.path.exists())

    def test_multiple_verified_targets_are_not_presented_as_one_recommendation(self):
        row = {**self.row, "suggestions": [{"path": self.path}, {"path": "wiki/research/Other.md"}]}
        with patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))):
            with patch.object(self.provider, "invoke", return_value=(self.release, [row])):
                [draft], _, available = self.review.list_checked()
        self.assertTrue(available)
        self.assertEqual(draft.path, "")
        self.assertEqual(draft.recommendation, "")
        self.assertEqual(len(draft.suggestions), 2)

    def test_fast_receipt_contains_only_metadata_and_only_for_the_approved_release(self):
        receipt = self.profile / GuardedReview.RECEIPT
        row = {"operation": self.key, "advanced": False, "disposition": "TOPIC_REQUIRED",
               "hold_reason": "VERIFIED_DRAFT_TARGET_REQUIRED", "body_sha256": self.body, "draft": "Private fixture"}
        data = {"purpose": "maintenance", "status": "completed", "approval_sha256": self.release,
                "finished_at": "2026-01-01T00:00:00+00:00",
                "results": [row, {**row, "operation": "e" * 24, "hold_reason": "DRAFT_REQUIRES_PARTITION"},
                            {**row, "operation": "1" * 24, "disposition": "SEMANTIC_PUBLICATION_UNAVAILABLE"},
                            {**row, "operation": "2" * 24, "disposition": "SEMANTIC_SELECTION_UNAVAILABLE"},
                            {**row, "operation": "3" * 24, "advanced": True,
                             "disposition": "SEMANTIC_SELECTION_UNAVAILABLE"}]}
        receipt.write_text(json.dumps(data), encoding="utf-8")
        with patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))):
            with patch.object(self.provider, "invoke") as invoke:
                rows, warning = self.review.list_cached()
                self.assertEqual(warning, "")
                [draft] = rows
                self.assertEqual((draft.id, draft.body, draft.path, draft.verified),
                                 ("guarded:" + self.key, "", "", False))
                self.assertEqual(self.provider.maintenance_holds(), (1, 1))
                invoke.assert_not_called()
            data["approval_sha256"] = "e" * 64
            receipt.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(self.review.list_cached()[0], [])
            self.assertEqual(self.provider.maintenance_holds(), (0, 0))

    def test_provider_waits_for_maintenance_and_reports_guard_refusals_without_private_diagnostics(self):
        # This fixture exercises the standalone provider, even in a paired desktop bundle.
        provider_only = patch("cm1b_install.guarded_review.installed_reader", return_value=None)
        provider_only.start()
        self.addCleanup(provider_only.stop)
        binding = self.release, Path(sys.executable)
        lease = self.profile / GuardedReview.LIFECYCLE
        with patch.object(self.provider, "binding", return_value=binding):
            with file_lock(lease), patch("cm1b_install.guarded_review.run_provider") as run:
                with self.assertRaisesRegex(review_queue.ReviewError, "maintenance is running"):
                    self.provider.invoke("list")
                run.assert_not_called()
            diagnostic = {"disposition": "REVIEW_FAILED", "reason": "APPROVED_MCP_CHANGED",
                          "diagnostic": "Fixture detail must remain private"}
            self.provider_script(f"import sys\nprint({json.dumps(diagnostic)!r},file=sys.stderr)\nsys.exit(1)\n")
            with self.assertRaisesRegex(review_queue.ReviewError, "setup changed after verification") as error:
                self.provider.invoke("list")
            self.assertNotIn(diagnostic["diagnostic"], str(error.exception))
            output = {"purpose": "maintenance", "results": [self.row]}
            self.provider_script(f"print({json.dumps(output)!r})\n")
            self.assertEqual(self.provider.invoke("list"), (self.release, [self.row]))

    def test_review_timeout_closes_the_worker_and_releases_its_real_lock(self):
        # This fixture exercises the standalone provider, even in a paired desktop bundle.
        provider_only = patch("cm1b_install.guarded_review.installed_reader", return_value=None)
        provider_only.start()
        self.addCleanup(provider_only.stop)
        phase = self.profile / "worker-started"
        path = self.profile / GuardedReview.LIFECYCLE
        worker = self.provider_script(
            "import os, sys, time\nfrom pathlib import Path\n"
            "with Path(sys.argv[1]).open('a+b') as lock:\n"
            "    if os.name == 'nt':\n"
            "        import msvcrt\n        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)\n"
            "    else:\n"
            "        import fcntl\n        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "    Path(sys.argv[2]).touch()\n"
            "    time.sleep(45)\n", name="scripts/fixture-worker.py")
        self.provider_script(
            "import subprocess, sys\n"
            f"subprocess.run([sys.executable, '-B', {str(worker)!r}, {str(path)!r}, {str(phase)!r}], check=True)\n")
        with patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))):
            with patch.object(self.provider, "TIMEOUT", 2):
                with self.assertRaisesRegex(review_queue.ReviewError, "verification timed out"):
                    self.provider.invoke("list")
            self.assertTrue(phase.is_file())
            self.assertFalse(self.provider.archive_busy())
            self.provider_script("print('{\"purpose\":\"maintenance\",\"results\":[]}')\n")
            self.assertEqual(self.provider.invoke("list"), (self.release, []))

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

    def test_verified_empty_archive_ignores_warnings_from_held_records(self):
        held = [
            {"disposition": "PRIVATE_SOURCE", "read_only": True},
            {"disposition": "SOURCE_TRANSCRIPT_RETRACTED", "read_only": True, "suggestions_unavailable": True},
        ]
        with self.review.queue.edit() as data:
            data["guarded"][self.key] = {"status": "approved", "release": "e" * 64}
        with (patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))),
              patch.object(self.provider, "invoke", return_value=(self.release, held)) as invoke):
            self.assertEqual(self.review.list_checked(), ([], "", True))
            invoke.return_value = (self.release, held + [{**self.row, "read_only": True}])
            [row], warning, verified = self.review.list_checked()
            self.assertTrue(verified and row.verified)
            self.assertEqual(warning, "The archive is open for review. Verify its setup to enable approvals.")

    def test_verified_excerpt_is_readable_and_kept_out_of_metadata_and_cli(self):
        intro = "Record the decision to keep existing identifiers."
        row = {**self.row, "draft_excerpt": "Kullanıcı mesajlarından aktarılanlar:\n\n"
                "## Identifier migration\n\n" + intro,
               "suggestions": [{"path": "wiki/research/Existing.md"}]}
        binding = (self.release, Path(sys.executable))
        with patch.object(self.provider, "binding", return_value=binding):
            with patch.object(self.provider, "invoke", return_value=(self.release, [row])):
                [item], warning, verified = self.review.list_checked()
                self.assertTrue(verified)
                self.assertEqual((item.title, item.excerpt, item.path, warning),
                                 ("Identifier migration", intro, "wiki/research/Existing.md", ""))
                output = StringIO()
                with patch("cm1b_install.review.Review", return_value=self.review), redirect_stdout(output):
                    self.assertEqual(cli(["--vault", str(self.review.queue.vault), "list"]), 0)
                self.assertNotIn("Identifier migration", output.getvalue())
                self.assertNotIn(intro, output.getvalue())
                self.assertNotIn("Identifier migration", self.review.queue.path.read_text(encoding="utf-8"))
                self.assertNotIn(intro, self.review.queue.path.read_text(encoding="utf-8"))
            [cached], _ = self.review.list_cached()
            self.assertFalse(cached.verified)
            self.assertEqual((cached.title, cached.excerpt), ("Archive draft " + self.key[:8], ""))
            with patch.object(self.provider, "invoke", side_effect=review_queue.ReviewError("Fixture check failed.")):
                [stale], warning, verified = self.review.list_checked()
                self.assertFalse(verified)
                self.assertEqual(stale, cached)
                self.assertEqual(warning, "Fixture check failed.")
            for excerpt in ("member" + "@" + "example.invalid", "z" * 901):
                with patch.object(self.provider, "invoke", return_value=(self.release, [{**row, "draft_excerpt": excerpt}])):
                    [verified], _ = self.review.list()
                    self.assertTrue(verified.verified)
                    self.assertEqual(verified.excerpt, "")

    def test_batch_returns_exact_preview_without_persisting_content_or_token(self):
        body = "The build keeps an evidence log for every revision."
        token = "1" * 64
        row = {**self.row, "draft": body, "body_sha256": sha256(body.encode()).hexdigest(),
               "display_title": "Evidence log",
               "suggested_preview": {"kind": "new", "path": self.path, "expected_rev": None, "confirm": token}}
        with (patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))),
              patch.object(self.provider, "invoke", return_value=(self.release, [row]))):
            [draft], warning, verified = self.review.list_checked()
            self.assertTrue(verified, warning)
            self.assertEqual((draft.title, draft.suggested_preview.body, draft.suggested_preview.path),
                             ("Evidence log", body, self.path))
            output = StringIO()
            with patch("cm1b_install.review.Review", return_value=self.review), redirect_stdout(output):
                self.assertEqual(cli(["--vault", str(self.review.queue.vault), "list"]), 0)
            serialized = self.review.queue.path.read_text(encoding="utf-8") + output.getvalue()
            self.assertNotIn(body, serialized)
            self.assertNotIn(token, serialized)
            row["suggested_preview"]["path"] = "wiki/research/Unapproved.md"
            [fallback], _, verified = self.review.list_checked()
            self.assertFalse(verified)
            self.assertFalse(fallback.body or fallback.suggested_preview)

    def test_catalog_failure_keeps_verified_content_without_guessing_a_target(self):
        row = {**self.row, "draft_excerpt": "Check the release file before approval.",
               "suggested_new_target": None, "suggestions_unavailable": True}
        with patch.object(self.provider, "binding", return_value=(self.release, Path(sys.executable))):
            with patch.object(self.provider, "invoke", return_value=(self.release, [row])):
                [draft], warning, verified = self.review.list_checked()
        self.assertTrue(verified)
        self.assertEqual(draft.excerpt, "Check the release file before approval.")
        self.assertEqual(draft.path, "")
        self.assertIn("destination suggestions are unavailable", warning)

    def test_preview_companion_is_pinned_and_optional(self):
        from cm1b_install.archive_reader import COMPARISON, PROTOCOL, installed_reader

        root = self.root / "install"
        folder = root / "distribution/archive-reader"
        folder.mkdir(parents=True)
        marker = folder / "component.json"
        files = ["reader.py", "wire.py", "provider-pins.json"]
        for name in files + ["compare.py"]:
            (folder / name).write_bytes(b"fixture")

        def package(metadata):
            marker.write_text(json.dumps(metadata), encoding="utf-8")
            hashes = {file.relative_to(root).as_posix(): sha256(file.read_bytes()).hexdigest()
                      for file in folder.iterdir()}
            (folder.parent / "manifest.json").write_text(json.dumps({"files": hashes}), encoding="utf-8")

        info = {"protocol": PROTOCOL, "files": files}
        package(info)
        self.assertIsNone(installed_reader(root, comparison=True))
        info["comparison"] = COMPARISON
        package(info)
        with self.assertRaises(review_queue.ReviewError):
            installed_reader(root, comparison=True)
        files.append("compare.py")
        package(info)
        self.assertEqual(installed_reader(root, comparison=True), folder / "compare.py")
        (folder / "compare.py").write_bytes(b"changed")
        with self.assertRaises(review_queue.ReviewError):
            installed_reader(root, comparison=True)

    def test_comparison_only_accepts_exact_verified_read_and_never_approves(self):
        from cm1b_install.archive_reader import COMPARISON, PROTOCOL
        from cm1b_install import guarded_review

        statement = "Use the recorded decision for the next build."
        row = dict(self.row, path=self.path, expected_rev=None, disposition="REVIEW_READY",
                   draft=statement, body_sha256=sha256(statement.encode()).hexdigest(), advanced=False)
        read = dict(protocol=PROTOCOL, approval_sha256=self.release, scope="read-only", purpose="maintenance",
                    results=[dict(row, read_only=True)], writer_candidate=True)
        plan = dict(row, confirm="f" * 64)
        compare = dict(protocol=COMPARISON, approval_sha256=self.release, scope="preview", kind="new",
                       purpose="maintenance", results=[plan])
        def installed(*, comparison=False):
            return self.root / ("compare.py" if comparison else "reader.py")

        def output(data):
            return (0, json.dumps(data).encode(), b"")

        binding = self.release, Path(sys.executable)
        with patch.object(self.provider, "binding", return_value=binding), \
                patch.object(guarded_review, "installed_reader", installed), \
                patch.object(guarded_review, "run_provider") as run:
            def preview():
                return self.provider.preview(self.key, "new", self.path)

            run.side_effect = [output(read), output(compare)]
            self.assertEqual(preview()["confirm"], plan["confirm"])
            self.assertEqual([Path(call.args[0][3]).name for call in run.call_args_list],
                             ["reader.py", "compare.py"])
            self.assertFalse(self.review.queue.path.exists())
            for field, wrong in (("source_sha256", "1"*64), ("draft", "other"), ("body_sha256", "2"*64),
                                 ("expected_rev", "0"*12), ("operation", "9"*24), ("path", "elsewhere.md"),
                                 ("advanced", True), ("disposition", "REVIEW_APPROVED"), ("confirm", "bad")):
                with self.subTest(field=field):
                    run.side_effect = [output(read), output(dict(compare, results=[dict(plan, **{field: wrong})]))]
                    self.assertNotIn("confirm", preview())
            for field, wrong in (("protocol", "old"), ("approval_sha256", "0"*64), ("scope", "approve"),
                                 ("kind", "existing"), ("results", [plan, plan])):
                run.side_effect = [output(read), output(dict(compare, **{field: wrong}))]
                self.assertNotIn("confirm", preview())
            run.side_effect = [output(dict(read, writer_candidate=False))]
            self.assertNotIn("confirm", preview())
            run.side_effect = [output(read), subprocess.TimeoutExpired("preview", 1)]
            self.assertNotIn("confirm", preview())
            with self.assertRaises(review_queue.ReviewError):
                self.provider._invoke_bound(binding, installed(comparison=True), "approve",
                                            (self.key, "--new", self.path), None)
            run.side_effect = [output(dict(purpose="maintenance",
                                           results=[dict(row, disposition="REVIEW_APPROVED")]))]
            self.provider.approve(self.key, "new", self.path, plan["confirm"])
            self.assertEqual(Path(run.call_args.args[0][3]), self.profile / self.provider.ENTRY)
            self.assertIn("--confirm", run.call_args.args[0])

    def test_guarded_preview_binds_full_text_and_current_target_revision(self):
        target = self.review.queue.vault / self.path
        target.parent.mkdir(parents=True)
        current = "# Existing note\n\n" + "Current content stays in place.\n" * 850
        target.write_bytes(current.encode())
        content = "## Implementation decision\n\nKeep the previous behavior and add a verification step."
        receipt = {**self.row, "disposition": "REVIEW_READY", "path": self.path, "draft": content,
                   "expected_rev": sha256(current.encode()).hexdigest()[:12],
                   "body_sha256": sha256(content.encode()).hexdigest(), "confirm": "f" * 64}
        ident = "guarded:" + self.key
        with patch.object(self.provider, "invoke", return_value=(self.release, [receipt])) as invoke:
            plan = self.review.preview(ident, "existing", self.path)
            self.assertEqual((plan.title, plan.current, plan.body, plan.rev),
                             ("Implementation decision", current, content, receipt["expected_rev"]))
            invoke.assert_called_once_with("preview", self.key, "--existing", self.path)
            self.assertEqual(target.read_bytes(), current.encode())
            target.write_bytes(b"Changed after the verifier took its snapshot.\n")
            with self.assertRaisesRegex(review_queue.ReviewError, "note changed"):
                self.review.preview(ident, "existing", self.path)
        with patch.object(self.provider, "invoke", return_value=(self.release, [{**receipt, "draft": "Different"}])):
            with self.assertRaisesRegex(review_queue.ReviewError, "complete, verified preview"):
                self.review.preview(ident, "existing", self.path)
        self.assertFalse(self.review.queue.path.exists())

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
