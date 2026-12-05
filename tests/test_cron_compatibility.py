"""Cron prompt and job identity compatibility checks using temporary profiles."""
import hashlib
import json
from pathlib import Path
import shlex
from subprocess import CompletedProcess
import sys
import unittest
from unittest import mock

import setup
from tests.filesystem import TemporaryDirectory
import verify


class CronP1Compatibility(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="obsidian-cron-test-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "Example profile's $ \u00e9"
        self.home.mkdir()
        self.payload = setup.PAYLOAD
        self.legacy = 'Legacy "__PYTHON_EXE__" "__HERMES_HOME__/scripts/session_dedupe.py" candidates'
        self.v12 = 'Previous "__PYTHON_EXE__" "__HERMES_HOME__/scripts/session_dedupe.py" candidates'
        fixtures = {hashlib.sha256(text.encode()).hexdigest(): label
                    for text, label in ((self.legacy, "v11"), (self.v12, "v12"))}
        digest_patch = mock.patch.dict(setup.LEGACY_PROMPT_DIGESTS, fixtures)
        digest_patch.start()
        self.addCleanup(digest_patch.stop)
        runtime = mock.patch.object(setup, "mcp_runtime", return_value=(True, "fixture runtime"))
        runtime.start()
        self.addCleanup(runtime.stop)

    def materialize(self, template):
        return template.replace("__HERMES_HOME__", self.home.as_posix()).replace("__PYTHON_EXE__", "fixture-python")

    def check_prompt(self, prompt):
        return setup.maintenance_prompt_matches(
            self.payload, self.home, prompt, has_soul=verify.soul_matches(self.payload, self.home, include_legacy=True))

    def test_current_template_requires_exact_match_and_quotes_paths(self):
        prompt = setup.render_prompt(self.home, sys.executable)
        command_line = next(line for line in prompt.splitlines() if line.startswith(setup.COMMAND_PREFIX))
        command = json.loads(command_line.removeprefix(setup.COMMAND_PREFIX))
        self.assertEqual(shlex.split(command["bash"]), command["argv"])
        self.assertIn("profile''s", command["powershell"])
        self.assertEqual(command["argv"][-2:], ["--hermes-home", self.home.as_posix()])
        self.assertTrue(self.check_prompt(prompt)[0])
        self.assertFalse(self.check_prompt(prompt + " drift")[0])
        self.assertFalse(self.check_prompt(prompt.replace("session_dedupe.py", "changed.py"))[0])

    def test_v11_requires_the_managed_soul_block(self):
        prompt = self.materialize(self.legacy)
        self.assertFalse(self.check_prompt(prompt)[0])
        (self.home / "SOUL.md").write_bytes((self.payload / "soul/soul_snippet.md").read_bytes())
        self.assertEqual(self.check_prompt(prompt), (True, "v11"))

    def test_arbitrary_legacy_drift_is_rejected(self):
        self.assertFalse(self.check_prompt(self.materialize(self.legacy) + " changed")[0])

    def test_v12_is_recognized_without_a_soul_block(self):
        self.assertEqual(self.check_prompt(self.materialize(self.v12)), (True, "v12"))

    def test_legacy_job_names_preserve_existing_configuration(self):
        main, backup = (job[0] for job in setup.CRON_JOBS)
        store = self.home / "cron/jobs.json"
        store.parent.mkdir()
        jobs = [
            {"id": "maintenance", "name": setup.LEGACY_CRON_NAMES[main], "enabled": False,
             "schedule": {"kind": "cron", "expr": "0 19 * * *"}, "prompt": self.materialize(self.v12)},
            {"id": "backup", "name": setup.LEGACY_CRON_NAMES[backup], "enabled": True,
             "schedule": {"kind": "cron", "expr": "0 6 * * *"}, "script": "vault_backup.py", "no_agent": True},
        ]
        original = json.dumps({"jobs": jobs})
        store.write_text(original, encoding="utf-8")
        with mock.patch.object(setup, "hermes_cli") as discovery:
            cli, ids, commands = setup.plan_crons(
                self.home, sys.executable, "local", has_soul=False, executable=None, maintenance_time="08:10")
        discovery.assert_not_called()
        self.assertIsNone(cli)
        self.assertEqual(ids, {"maintenance", "backup"})
        self.assertFalse(commands)
        self.assertEqual(store.read_text(encoding="utf-8"), original)
        jobs.append({**jobs[0], "id": "duplicate", "name": main})
        store.write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate cron name"):
            setup.plan_crons(self.home, sys.executable, "local", has_soul=False, executable=None)

    def test_new_archive_job_uses_the_chosen_time(self):
        capabilities = CompletedProcess([], 0, "--name --catch-up --deliver --script --no-agent", "")
        with (mock.patch("cm1b_install.setup_cli.hermes_cli", return_value=[sys.executable]),
              mock.patch("cm1b_install.setup_cli.command_output", return_value=capabilities)):
            _, _, commands = setup.plan_crons(self.home, sys.executable, "local", has_soul=True,
                                              executable=None, maintenance_time="07:03")
        self.assertEqual(commands[0][1][1], "3 7 * * *")
        self.assertEqual(commands[1][1][1], setup.CRON_JOBS[1][1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
