"""Filesystem regressions for failures in a multi-file MCP undo."""

import errno
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from payload.mcp import server
from tests.filesystem import TemporaryDirectory


class UndoRecovery(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="cm1b-undo-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.vault = root / "vault"
        (self.vault / "wiki").mkdir(parents=True)
        home = root / "profile"
        empty_env = root / "empty.env"
        empty_env.touch()
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC"}}
        env.update({key: str(home) for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "HERMES_HOME")})
        env.update(OBSIDIAN_VAULT_PATH=str(self.vault), OBSIDIAN_ENV_FILE=str(empty_env))
        env_patch = patch.dict(os.environ, env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.source = self.vault / "wiki/alpha.md"
        self.destination = self.vault / "wiki/relocated.md"
        self.reference = self.vault / "wiki/references.md"
        self.source.write_bytes(b"# Alpha\n\nRecord the fictional finding.\n")
        self.reference.write_bytes(b"# References\n\nSee [[wiki/alpha]].\n")
        self.before = self.snapshot()

        ops = server.vault_ops
        self.history = ops._write_history
        revision = ops.read_note("wiki/alpha.md")["rev"]
        moved = ops.move_note("wiki/alpha.md", "wiki/relocated.md", expected_rev=revision)
        self.assertTrue(moved["source_removed"])
        self.operation = moved["undo_operation"]
        self.after = self.snapshot()
        self.journal = self.history.history_base(self.vault) / self.operation
        self.recovery = self.journal / "undo-recovery.zip"
        self.receipt = self.journal / "undo_receipt.json"
        self.replace = os.replace

    def snapshot(self):
        return {path.relative_to(self.vault).as_posix(): path.read_bytes()
                for path in self.vault.rglob("*.md")}

    def undo(self, apply=True):
        return json.loads(server.obsidian_undo_operation(self.operation, apply=apply))

    def assert_undone(self, result):
        self.assertEqual(self.snapshot(), self.before)
        self.assertTrue(result.get("applied"), result)
        self.assertGreaterEqual(len(result["files"]), 3)
        self.assertTrue(json.loads(self.receipt.read_bytes())["verified"])
        self.assertFalse(self.recovery.exists())

    def assert_rolled_back(self, result):
        self.assertEqual(self.snapshot(), self.after)
        self.assertFalse(result.get("applied"), result)
        self.assertFalse(result["verified"])
        self.assertTrue(result["state_restored"])
        self.assertFalse(result["reconcile_required"])
        self.assertFalse(self.receipt.exists())
        self.assertFalse(self.recovery.exists())

    def test_transient_write_failure_retries_within_same_undo(self):
        interrupted = []

        def fail_once(source, destination):
            if Path(destination) == self.reference and not interrupted:
                interrupted.append(self.snapshot())
                raise OSError(errno.EIO, "temporary test write failure")
            return self.replace(source, destination)

        with patch.object(self.history.os, "replace", side_effect=fail_once):
            result = self.undo()
        self.assertEqual(len(interrupted), 1)
        self.assertNotEqual(interrupted[0], self.after)
        self.assert_undone(result)

    def test_persistent_write_failure_restores_starting_bytes(self):
        def fail_reference(source, destination):
            if Path(destination) == self.reference:
                raise OSError(errno.EIO, "persistent test write failure")
            return self.replace(source, destination)

        with patch.object(self.history.os, "replace", side_effect=fail_reference):
            result = self.undo()
        self.assert_rolled_back(result)
        self.assert_undone(self.undo())

    def test_failed_receipt_restores_files_removed_by_undo(self):
        def fail_receipt(source, destination):
            if Path(destination) == self.receipt:
                self.assertEqual(self.snapshot(), self.before)
                raise OSError(errno.EIO, "test receipt write failure")
            return self.replace(source, destination)

        with patch.object(self.history.os, "replace", side_effect=fail_receipt):
            result = self.undo()
        self.assert_rolled_back(result)

    def test_recovery_save_failure_leaves_vault_untouched(self):
        def fail_recovery(source, destination):
            if Path(destination) == self.recovery:
                raise OSError(errno.ENOSPC, "test recovery filesystem is full")
            return self.replace(source, destination)

        with patch.object(self.history.os, "replace", side_effect=fail_recovery):
            self.assert_rolled_back(self.undo())

    def test_failure_during_compensation_is_recoverable_on_retry(self):
        remove = Path.unlink

        def fail_apply(source, destination):
            if Path(destination) == self.reference:
                raise OSError(errno.EIO, "test filesystem remains unavailable")
            return self.replace(source, destination)

        def fail_compensation(path, *args, **kwargs):
            if path == self.source:
                raise OSError(errno.EIO, "test filesystem remains unavailable")
            return remove(path, *args, **kwargs)

        with (patch.object(self.history.os, "replace", side_effect=fail_apply),
              patch.object(Path, "unlink", new=fail_compensation)):
            result = self.undo()
        self.assertFalse(result["verified"])
        self.assertFalse(result["state_restored"])
        self.assertTrue(result["reconcile_required"])
        self.assertTrue(self.recovery.is_file())
        self.assertFalse(self.receipt.exists())
        partial = self.snapshot()
        record = self.recovery.read_bytes()
        preview = self.undo(apply=False)
        self.assertFalse(preview["applied"])
        self.assertTrue(preview["reconcile_required"])
        self.assertEqual(self.snapshot(), partial)
        self.assertEqual(self.recovery.read_bytes(), record)
        self.assert_undone(self.undo())

    def test_cleanup_after_verified_receipt_does_not_revert_undo(self):
        with patch.object(self.history, "_clear_recovery", return_value=None):
            self.assertTrue(self.undo()["applied"])
        self.assertTrue(self.recovery.is_file())
        self.assertEqual(self.snapshot(), self.before)
        with patch.object(self.history, "_restore_file", wraps=self.history._restore_file) as restore:
            self.assert_undone(self.undo())
            restore.assert_not_called()

    def test_later_edit_refuses_undo_before_any_file_changes(self):
        self.reference.write_bytes(b"# Reference\n\nA later user edit.\n")
        edited = self.snapshot()
        refused = self.undo()
        self.assertIn("file changed after this operation", refused["error"])
        self.assertFalse(refused["written"])
        self.assertEqual(self.snapshot(), edited)
        self.assertFalse(self.recovery.exists())
