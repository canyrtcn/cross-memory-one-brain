"""Cron prompt and job identity compatibility checks using temporary profiles."""
import hashlib
import json
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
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

    def test_new_archive_job_honors_requested_model_provider_effort(self):
        capabilities = CompletedProcess([], 0,
            "--name --catch-up --deliver --script --no-agent --model --provider --reasoning-effort", "")
        with (mock.patch("cm1b_install.setup_cli.hermes_cli", return_value=[sys.executable]),
              mock.patch("cm1b_install.setup_cli.command_output", return_value=capabilities)):
            _, _, commands = setup.plan_crons(self.home, sys.executable, "local", has_soul=True,
                                              executable=None, maintenance_time="07:03",
                                              maintenance_model="example/model-v2",
                                              maintenance_provider="custom-provider",
                                              maintenance_effort="high")
        self.assertEqual(commands[0][1][1], "3 7 * * *")
        self.assertEqual(setup.cron_inference(commands[0][1]),
                         {"model": "example/model-v2", "provider": "custom-provider", "reasoning_effort": "high"})
        self.assertFalse(setup.cron_inference(commands[1][1]))
        self.assertIn("--no-agent", commands[1][1])

    def test_effort_can_follow_the_default_model(self):
        capabilities = CompletedProcess([], 0,
            "--name --catch-up --deliver --script --no-agent --reasoning-effort", "")
        with (mock.patch("cm1b_install.setup_cli.hermes_cli", return_value=[sys.executable]),
              mock.patch("cm1b_install.setup_cli.command_output", return_value=capabilities)):
            _, _, commands = setup.plan_crons(self.home, sys.executable, "local", has_soul=True,
                                              executable=None, maintenance_effort="low")
        self.assertEqual(setup.cron_inference(commands[0][1]), {"reasoning_effort": "low"})
        self.assertFalse(setup.cron_inference(commands[1][1]))

    def test_old_cli_needs_only_explicit_model_options(self):
        capabilities = CompletedProcess([], 0, "--name --catch-up --deliver --script --no-agent", "")
        with (mock.patch("cm1b_install.setup_cli.hermes_cli", return_value=[sys.executable]),
              mock.patch("cm1b_install.setup_cli.command_output", return_value=capabilities)):
            # Existing supported default remains available on older clients.
            _, _, commands = setup.plan_crons(self.home, sys.executable, "local", has_soul=True, executable=None)
            self.assertFalse(setup.cron_inference(commands[0][1]))
            with self.assertRaisesRegex(ValueError, "--model"):
                setup.plan_crons(self.home, sys.executable, "local", has_soul=True, executable=None,
                                 maintenance_model="example-model")
        self.assertFalse((self.home / "cron").exists())

    def test_existing_native_model_change_preserves_archive_job_verification(self):
        main, backup = (job[0] for job in setup.CRON_JOBS)
        store = self.home / "cron/jobs.json"
        store.parent.mkdir()
        row = {"id": "existing", "name": main, "enabled": True,
               "schedule": {"kind": "cron", "expr": "0 19 * * *"},
               "prompt": setup.render_prompt(self.home, sys.executable),
               "model": "another-model", "provider": "another-provider", "reasoning_effort": "xhigh"}
        jobs = [row, {"id": "backup", "name": backup, "enabled": True,
                      "schedule": {"kind": "cron", "expr": "0 6 * * *"},
                      "script": "vault_backup.py", "no_agent": True}]
        self.assertTrue(setup.cron_job_matches(self.home, row, "agent", "maintenance_prompt.txt", has_soul=True)[0])
        original = json.dumps({"jobs": jobs})
        store.write_text(original, encoding="utf8")
        output = StringIO()
        with (mock.patch.object(setup, "hermes_cli") as discovery, redirect_stdout(output)):
            cli, ids, commands = setup.plan_crons(self.home, sys.executable, "local",
                has_soul=True, executable=None, maintenance_model="new-model", maintenance_effort="high")
        discovery.assert_not_called()
        self.assertIsNone(cli)
        self.assertEqual(ids, {"existing", "backup"})
        self.assertFalse(commands)
        self.assertIn("cron edit", output.getvalue())
        self.assertIn("model: another-model", output.getvalue())
        self.assertIn("provider: another-provider", output.getvalue())
        self.assertIn("reasoning effort: xhigh", output.getvalue())
        self.assertIn("new-model", output.getvalue())
        self.assertEqual(store.read_text(encoding="utf8"), original)

    def test_missing_saved_model_rolls_back_only_new_job(self):
        store = self.home / "cron/jobs.json"
        store.parent.mkdir()
        original = {"id": "outside", "name": "Unrelated job", "enabled": False}
        store.write_text(json.dumps({"jobs": [original]}), encoding="utf8")
        name, schedule, _, _ = setup.CRON_JOBS[0]
        command = ["create", schedule, "Synthetic prompt", "--name", name, "--model", "expected-model",
                   "--provider", "expected-provider", "--reasoning-effort", "medium"]
        def fake_cli(argv, home=None, **kwargs):
            rows = setup.cron_jobs(home)
            if argv[2] == "create":
                # The CLI reports success but silently drops the requested provider.
                rows.append({"id": "new", "name": name, "enabled": True,
                             "schedule": {"kind": "cron", "expr": schedule},
                             "model": "expected-model", "reasoning_effort": "medium"})
            elif argv[2:4] == ["remove", "new"]:
                rows = [row for row in rows if row["id"] != "new"]
            else:
                self.fail(f"Unexpected native operation: {argv[2:]}")
            store.write_text(json.dumps({"jobs": rows}), encoding="utf8")
            return CompletedProcess(argv, 0, "", "")
        with mock.patch.object(setup, "command_output", side_effect=fake_cli):
            with self.assertRaisesRegex(RuntimeError, "did not save the requested inference settings"):
                setup.apply_install(self.home, [], [], sys.executable, {"outside"}, [(name, command)], None)
        self.assertEqual(setup.cron_jobs(self.home), [original])

    def test_every_explicit_route_field_is_checked(self):
        store = self.home / "cron/jobs.json"
        store.parent.mkdir()
        name, schedule, _, _ = setup.CRON_JOBS[0]
        command = ["create", schedule, "Synthetic prompt", "--name", name, "--model", "expected-model",
                   "--provider", "expected-provider", "--reasoning-effort", "medium"]
        requested = setup.cron_inference(command)
        for field in (*requested, None):
            with self.subTest(field=field):
                store.write_text(json.dumps({"jobs": []}), encoding="utf8")
                created = {"id": "new", "name": name, "enabled": True,
                           "schedule": {"kind": "cron", "expr": schedule}, **requested}
                if field is not None:
                    created[field] = "different"
                def fake_cli(argv, home=None, **kwargs):
                    store.write_text(json.dumps({"jobs": [created] if argv[2] == "create" else []}), encoding="utf8")
                    return CompletedProcess(argv, 0, "", "")
                with mock.patch.object(setup, "command_output", side_effect=fake_cli):
                    if field is None:
                        setup.apply_install(self.home, [], [], sys.executable, set(), [(name, command)], None)
                        self.assertEqual(setup.cron_jobs(self.home), [created])
                    else:
                        with self.assertRaisesRegex(RuntimeError, "did not save the requested inference settings"):
                            setup.apply_install(self.home, [], [], sys.executable, set(), [(name, command)], None)
                        self.assertEqual(setup.cron_jobs(self.home), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
