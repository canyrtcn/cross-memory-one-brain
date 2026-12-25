"""Cover separate local backup cadences, Google Drive backup scheduling, and archive schedule management."""
import json
from pathlib import Path
import plistlib
import unittest
from unittest.mock import patch

from cm1b_install import archive_schedule, drive_maintenance, maintenance, maintenance_scheduler
from tests.filesystem import TemporaryDirectory


class MultiCadenceAndDriveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="cm1b-drive-sched-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault = self.root / "Sample Vault"
        self.vault.mkdir()
        (self.vault / "Note.md").write_text("# Sample\n\nInitial note.\n", encoding="utf-8")
        self.token = self.root / "oauth-token.json"
        self.token.write_text('{"type": "authorized_user"}\n', encoding="utf-8")
        self.state = self.root / "CM1B/maintenance"
        self.jobs: dict[str, dict] = {}

    def fake_scheduler(self, operation, previous, updated, job_id):
        if job_id in self.jobs and previous != self.jobs[job_id]:
            raise ValueError("Foreign scheduler job")
        if operation == "set":
            self.jobs[job_id] = updated
        elif operation == "remove":
            self.jobs.pop(job_id, None)
        return {"registered": job_id in self.jobs, "active": job_id in self.jobs}

    def test_all_four_cadences_render_valid_macos_and_linux_definitions(self):
        argv = ["/usr/bin/python3", "--example"]
        cases = (
            ({"argv": argv, "time": "08:15", "frequency": "daily", "owner": "a" * 32},
             {"Hour": 8, "Minute": 15}, b"OnCalendar=*-*-* 08:15:00"),
            ({"argv": argv, "time": "08:15", "frequency": "twice_daily", "owner": "a" * 32},
             [{"Hour": 8, "Minute": 15}, {"Hour": 20, "Minute": 15}], b"OnCalendar=*-*-* 20:15:00"),
            ({"argv": argv, "time": "09:30", "frequency": "weekly", "weekday": "Wed", "owner": "a" * 32},
             {"Weekday": 3, "Hour": 9, "Minute": 30}, b"OnCalendar=Wed *-*-* 09:30:00"),
            ({"argv": argv, "time": "23:00", "frequency": "monthly", "day": 15, "owner": "a" * 32},
             {"Day": 15, "Hour": 23, "Minute": 0}, b"OnCalendar=*-*-15 23:00:00"),
        )
        for plan, expected_plist, expected_systemd in cases:
            with self.subTest(freq=plan["frequency"]):
                with patch.object(maintenance_scheduler.sys, "platform", "darwin"):
                    plist, = maintenance_scheduler._definition(plan, "test")
                self.assertEqual(plistlib.loads(plist)["StartCalendarInterval"], expected_plist)
                with patch.object(maintenance_scheduler.sys, "platform", "linux"):
                    _, timer = maintenance_scheduler._definition(plan, "test")
                self.assertIn(expected_systemd, timer)

    def test_drive_backup_config_schedule_and_dry_run_are_separate_from_local_backup(self):
        with patch.object(maintenance, "_state_root", return_value=self.state), \
                patch.object(drive_maintenance, "scheduler", side_effect=self.fake_scheduler):
            cfg = drive_maintenance.save_drive_config(
                self.vault, "DriveFolder_123456", self.token, keep=5, state_root=self.state
            )
            self.assertEqual(cfg["keep"], 5)
            status = drive_maintenance.manage(
                self.vault, "set", "23:45", frequency="weekly", weekday="Sun", state_root=self.state
            )
            self.assertTrue(status["registered"])
            self.assertEqual((status["time"], status["frequency"], status["weekday"]), ("23:45", "weekly", "Sun"))
            self.assertTrue(any(k.startswith("cm1b-drive-") for k in self.jobs))
            dry = drive_maintenance.run_now(self.vault, dry_run=True, state_root=self.state)
            self.assertEqual(dry["status"], "dry_run")
            self.assertTrue(dry["archive"].endswith(".zip"))
            off = drive_maintenance.manage(self.vault, "remove", state_root=self.state)
            self.assertFalse(off["registered"])

    def test_archive_schedule_is_independent_and_supports_all_cadences(self):
        with patch.object(maintenance, "_state_root", return_value=self.state), \
                patch.object(archive_schedule, "scheduler", side_effect=self.fake_scheduler):
            res = archive_schedule.manage(
                self.vault, "set", "22:30", frequency="twice_daily", state_root=self.state
            )
            self.assertTrue(res["registered"])
            self.assertEqual((res["time"], res["frequency"]), ("22:30", "twice_daily"))
            job_id = next(iter(self.jobs))
            self.assertTrue(job_id.startswith("cm1b-archive-"))
            cfg_path = self.state / job_id / "schedule.json"
            plan = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(archive_schedule.execute(cfg_path, plan["owner"]), 0)
            receipt = json.loads((self.state / job_id / "last-run.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "skipped_unconfigured")

    def test_drive_folder_url_extraction_and_client_secret_validation(self):
        from payload.scripts import vault_drive_backup

        self.assertEqual(
            drive_maintenance.normalize_folder_id("https://drive.google.com/drive/u/0/folders/1AbCdEfGh_98765?usp=sharing"),
            "1AbCdEfGh_98765",
        )
        self.assertEqual(
            drive_maintenance.normalize_folder_id("https://drive.google.com/drive/folders/FolderId_12345678"),
            "FolderId_12345678",
        )
        cfg = drive_maintenance.save_drive_config(
            self.vault,
            "https://drive.google.com/drive/folders/FolderId_12345678?usp=drive_link",
            self.token,
            keep=7,
            state_root=self.state,
        )
        self.assertEqual(cfg["folder_id"], "FolderId_12345678")

        secret_file = self.root / "client_secret.json"
        secret_file.write_text('{"installed": {"client_id": "abc", "client_secret": "xyz"}}\n', encoding="utf-8")
        with self.assertRaisesRegex(vault_drive_backup.VerificationError, "client secret"):
            vault_drive_backup.drive(secret_file)


if __name__ == "__main__":
    unittest.main()
