"""Cover schedule ownership, rollback and a verified backup of synthetic notes."""

import json
import os
from pathlib import Path
import plistlib
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from cm1b_install import maintenance
from cm1b_install import maintenance_scheduler
from tests.filesystem import TemporaryDirectory


class DailyMaintenance(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="cm1b-maintenance-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.vault = self.root / "Example vault"
        self.vault.mkdir()
        self.note = self.vault / "Release.md"
        self.note.write_bytes(b"# Synthetic release record\n")
        self.current = None
        self.fail = False
        for fixture in (
            patch.object(maintenance, "_state_root", return_value=self.root / "CM1B/maintenance"),
            patch.object(maintenance, "scheduler", side_effect=self.scheduler),
            patch.object(maintenance.vault_backup, "PROFILE_STATE", None),
            patch.object(maintenance.vault_backup, "VAULT", self.vault, create=True),
            patch.object(maintenance.vault_backup, "DEST", self.root / "unused", create=True),
        ):
            fixture.start()
            self.addCleanup(fixture.stop)
        self.config = maintenance._scope(self.vault)[-1] / "schedule.json"

    def scheduler(self, operation, previous, updated, job_id):
        self.assertTrue(job_id.startswith("cm1b-vault-"))
        if self.current is not None and previous != self.current:
            raise ValueError("Foreign scheduler job")
        if operation == "set":
            if self.fail:
                raise RuntimeError("Simulated scheduler rejection")
            self.current = updated
        if operation == "remove":
            self.current = None
        return {"registered": self.current is not None}

    def test_preview_and_invalid_time_do_not_create_schedule(self):
        preview = maintenance.manage(self.vault, "set", "07:41", preview=True)
        self.assertEqual(preview["proposed_time"], "07:41")
        self.assertFalse(preview["registered"])
        self.assertFalse(self.config.exists())
        folder = maintenance.backup_folder(self.vault)
        self.assertEqual(folder.parent, self.config.parent / "archives")
        self.assertFalse(folder.exists())
        for value in ("7:41", "24:00", "23:60", "11:00\n"):
            with self.assertRaises(ValueError):
                maintenance.manage(self.vault, "set", value)

    def test_foreign_job_is_neither_overwritten_nor_removed(self):
        self.current = {"owner": "foreign"}
        for operation in ("remove", "set"):
            with self.assertRaisesRegex(ValueError, "Foreign"):
                maintenance.manage(self.vault, operation, "06:30" if operation == "set" else None)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.current, {"owner": "foreign"})

    def test_native_definition_keeps_paths_as_arguments(self):
        argv = ["/tmp/User's files $ %/python", "--example"]
        plan = {"argv": argv, "time": "07:06", "owner": "fixture-identity"}
        with patch.object(maintenance_scheduler.sys, "platform", "darwin"):
            plist, = maintenance_scheduler._definition(plan, "test")
        definition = plistlib.loads(plist)
        self.assertEqual(definition["StartCalendarInterval"], {"Hour": 7, "Minute": 6})
        self.assertEqual(definition["ProgramArguments"], argv)
        with patch.object(maintenance_scheduler.sys, "platform", "linux"):
            service, timer = maintenance_scheduler._definition(plan, "test")
        self.assertIn(b'ExecStart="/tmp/User\'s files $$ %%/python" "--example"', service)
        self.assertIn(b"OnCalendar=*-*-* 07:06:00", timer)

    def test_desktop_language_is_separate_from_backup_and_native_state_paths(self):
        from cm1b_install.desktop.clients import Desktop
        from cm1b_install.desktop.localization import read_language, save_language

        home = self.root / "Example profile"
        local = self.root / "Local app data"
        config = self.root / "XDG config"
        state = self.root / "XDG state"
        for platform_name, expected in (("win32", local), ("darwin", home / "Library/Application Support"),
                                        ("linux", state)):
            with self.subTest(platform=platform_name):
                with patch.object(sys, "platform", platform_name), patch.object(Path, "home", return_value=home), \
                        patch.dict(os.environ, {"LOCALAPPDATA": str(local), "XDG_CONFIG_HOME": str(config),
                                                "XDG_STATE_HOME": str(state)}):
                    desktop = Desktop.current()
                self.assertEqual(desktop.state_dir, expected / "CM1B")
                self.assertEqual(read_language(desktop.state_dir), "en")
                self.assertFalse(desktop.state_dir.exists())
                save_language(desktop.state_dir, "tr")
                self.assertEqual(read_language(desktop.state_dir), "tr")
                self.assertFalse((desktop.state_dir / "maintenance").exists())
                (desktop.state_dir / "desktop/preferences.json").write_text('{"language": []}', encoding="utf-8")
                self.assertEqual(read_language(desktop.state_dir), "en")

    def test_reschedule_failure_restores_owner_and_previous_schedule(self):
        maintenance.manage(self.vault, "set", "21:30")
        before = self.config.read_bytes()
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, "scheduler rejection"):
            maintenance.manage(self.vault, "set", "22:30")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(self.current, json.loads(before))

    def test_interrupted_config_publish_reconciles_with_the_owned_native_job(self):
        maintenance.manage(self.vault, "set", "21:30")
        before = self.config.read_bytes()

        def interrupt(operation, previous, updated, job_id):
            result = self.scheduler(operation, previous, updated, job_id)
            if operation == "set":
                raise KeyboardInterrupt
            return result

        with patch.object(maintenance, "scheduler", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                maintenance.manage(self.vault, "set", "22:30")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertTrue(maintenance._receipt_path(self.config).is_file())
        self.assertEqual(maintenance.manage(self.vault, "status")["time"], "22:30")
        maintenance.manage(self.vault, "set", "23:30")
        self.assertEqual(json.loads(self.config.read_bytes()), self.current)
        self.assertFalse(maintenance._receipt_path(self.config).exists())

    def test_failed_backup_replaces_previous_success_receipt(self):
        maintenance.manage(self.vault, "set", "21:30")
        plan = json.loads(self.config.read_bytes())
        self.assertEqual(maintenance.execute(self.config, plan["owner"]), 0)
        with patch.object(maintenance.vault_backup, "backup", side_effect=FileNotFoundError("fixture")):
            self.assertEqual(maintenance.execute(self.config, plan["owner"]), 1)
        result = maintenance.manage(self.vault, "status")["last_result"]
        self.assertEqual((result["status"], result["exit_code"], result["error"]), ("failed", 1, "FileNotFoundError"))
        self.assertTrue(self.note.is_file())

    def test_backup_ignores_ambient_reader_state_and_removal_keeps_verified_copy(self):
        maintenance.manage(self.vault, "set", "21:30")
        plan = json.loads(self.config.read_bytes())
        hidden = self.root / "archive-cursor.json"
        hidden.write_bytes(b'{"synthetic_private_cursor": true}')
        before = self.note.read_bytes()
        with patch.dict(os.environ, {"OBSIDIAN_SESSION_STATE": str(hidden)}):
            self.assertEqual(maintenance.execute(self.config, plan["owner"]), 0)
        result = maintenance.manage(self.vault, "status")["last_result"]
        self.assertEqual(result["status"], "verified")
        archive, = (self.config.parent / "archives").glob(f"*/{result['archive']}")
        self.assertEqual(archive.parent, maintenance.backup_folder(self.vault))
        with ZipFile(archive) as saved:
            self.assertEqual(set(saved.namelist()), {"Release.md", "__vault_manifest.json"})
            self.assertEqual(saved.read("Release.md"), before)
        self.assertFalse(maintenance.manage(self.vault, "remove")["registered"])
        self.assertTrue(archive.is_file())
        self.assertEqual(self.note.read_bytes(), before)
        with self.assertRaises((OSError, ValueError)):
            maintenance.execute(self.config, plan["owner"])
