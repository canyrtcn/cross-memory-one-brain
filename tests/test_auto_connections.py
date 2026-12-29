"""Opt-in MCP migration exercises. All settings and vaults are disposable."""
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from cm1b_install.desktop import auto_connections as auto, connections as c
from cm1b_install.desktop.app import sandbox_desktop
from cm1b_install.desktop.clients import Client, find_clients
from tests.filesystem import TemporaryDirectory


class AutomaticConnections(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="cm1b-follow-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.desktop = sandbox_desktop(self.root / "sandbox")
        self.clients = {cl.kind: cl for cl in find_clients(self.desktop)}
        self.clients["claude-desktop"] = Client(
            "claude-desktop", "Claude", "Desktop", self.desktop.home / "test-claude.json", True)
        self.vault = self.desktop.sandbox / "Project Notes"
        self.old = self.root / "prior build" / c.integration_python().name
        self.old.parent.mkdir()
        self.old.touch()
        self.old.chmod(0o700)  # POSIX launcher discovery checks execute permission.

    def direct(self, kind, **env):
        client = replace(self.clients[kind], installed=True)
        client.config.parent.mkdir(parents=True, exist_ok=True)
        client.config.write_text("" if kind in ("codex", "deepseek") else "{}", encoding="utf-8")
        config = c.Configuration(client)
        name, _ = c.locate_connection(client, config, None)
        _, entry = c.integration_entry(client, self.vault, None)
        entry.update(command=str(self.old), env={"KEEP": "original", **env})
        client.config.write_bytes(config.edit(name, entry))
        return client

    def managed(self):
        client = replace(self.clients["hermes"], installed=True)
        home = client.config.parent
        client.config.write_text("# Preserve\nmodel: example\n", encoding="utf-8")
        changes, backup = c.setup.plan_files(home, self.vault, str(self.old), upgrade=False, skip_soul=True)
        c.setup.apply_install(home, [backup], changes, None, set(), [], None)
        return client

    def check(self, *clients):
        return auto.reconcile(self.desktop, [(cl, c.client_status(self.desktop, cl)) for cl in clients])

    def test_opt_in_all_formats_busy_then_closed_and_idempotent(self):
        clients = [self.direct(kind, OBSIDIAN_READ_ONLY="1") for kind in auto._NAMES]
        before = [cl.config.read_bytes() for cl in clients]
        self.assertFalse(auto.enabled(self.desktop))
        self.assertFalse(self.check(*clients).updated)
        with patch.object(auto, "running", return_value=(set(auto._NAMES), set())), patch.object(auto, "_probe") as probe:
            auto.configure(self.desktop, True)
            self.assertEqual(self.check(*clients).waiting, [cl.name for cl in clients])
            probe.assert_not_called()
        self.assertEqual(before, [cl.config.read_bytes() for cl in clients])
        with patch.object(auto, "running", return_value=(set(), set())), patch.object(auto, "_probe") as probe:
            res = self.check(*clients)
            self.assertEqual(res.review, [])
            self.assertEqual(res.updated, [cl.name for cl in clients])
            self.assertEqual(self.check(*clients), auto.Result())
            probe.assert_called_once()
        for cl, initial in zip(clients, before):
            route = auto._current(cl)[1]
            self.assertEqual(route.entry["env"], {"KEEP": "original", "OBSIDIAN_READ_ONLY": "1"})
            self.assertEqual(Path(route.entry["command"]), c.integration_python())
            self.assertEqual(route.vault, self.vault)
            self.assertEqual([p.read_bytes() for p in cl.config.parent.glob(cl.config.name + ".*.bak")], [initial])
        policy = auto._key(self.desktop).read_text(encoding="utf-8")
        self.assertNotIn("original", policy)
        self.assertNotIn(str(self.vault), policy)
        auto.configure(self.desktop, False)
        self.assertFalse(auto.enabled(self.desktop))

    def test_real_managed_runtime_probe_after_gateway_exit(self):
        client = self.managed()
        home = client.config.parent
        script = c.managed_runtime(client)[0][1]
        source, helper = c.managed_runtime(client)[-1]
        helper.unlink()
        custom = home / "scripts/vault_backup.py"
        custom.write_text("# keep my job\n", encoding="utf-8")
        soul = home / "SOUL.md"
        soul.write_text("personal notes", encoding="utf-8")
        auto.configure(self.desktop, True)
        with patch.object(auto, "running", return_value=(set(), {script})):
            self.assertEqual(self.check(client).waiting, [client.name])
            self.assertFalse(helper.exists())
        with patch.object(auto, "running", return_value=(set(), set())):
            self.assertEqual(self.check(client).updated, [client.name])
        self.assertEqual(helper.read_bytes(), source.read_bytes())
        self.assertIn("# Preserve", client.config.read_text(encoding="utf-8"))
        self.assertEqual(soul.read_bytes(), b"personal notes")
        self.assertEqual(custom.read_text(encoding="utf-8"), "# keep my job\n")
        self.assertFalse(c.client_status(self.desktop, client).upgrade_available)

    def test_rollback_if_gateway_reopens_or_configuration_changes(self):
        client = self.managed()
        helper = c.managed_runtime(client)[-1][1]
        helper.unlink()
        before = client.config.read_bytes()
        auto.configure(self.desktop, True)
        quiet = (set(), set())
        with patch.object(auto, "running", side_effect=[quiet, quiet, ({"hermes"}, set())]), patch.object(auto, "_probe"):
            self.assertEqual(self.check(client).waiting, [client.name])
        self.assertEqual(client.config.read_bytes(), before)
        self.assertFalse(helper.exists())
        with patch.object(auto, "running", return_value=quiet), patch.object(
                auto, "_probe", side_effect=lambda: client.config.write_bytes(before + b"# user edit\n")):
            self.assertEqual(self.check(client).review, [client.name])
        self.assertEqual(client.config.read_bytes(), before + b"# user edit\n")
        self.assertFalse(helper.exists())

    def test_custom_runtime_environment_and_disabled_clients_are_preserved(self):
        hermes = self.managed()
        helper = c.managed_runtime(hermes)[2][1]
        helper.write_bytes(b"# local code\n")
        codex = self.direct("codex", PYTHONPATH="custom")
        claw = self.direct("openclaw")
        config, route = auto._current(claw)
        claw.config.write_bytes(config.edit(route.name, dict(route.entry, enabled=False)))
        before = [cl.config.read_bytes() for cl in (codex, claw, hermes)]
        auto.configure(self.desktop, True)
        with patch.object(auto, "_probe") as probe:
            self.assertEqual(self.check(codex, claw, hermes).review, [codex.name, hermes.name])
            probe.assert_not_called()
        self.assertEqual(before, [cl.config.read_bytes() for cl in (codex, claw, hermes)])
        self.assertEqual(helper.read_bytes(), b"# local code\n")

    def test_refuse_downgrade_or_silent_same_version_retarget(self):
        auto.configure(self.desktop, True)
        policy = auto._load(self.desktop)
        auto._save(self.desktop, dict(policy, version="999.0.0"))
        with self.assertRaises(ValueError):
            self.check()
        auto._save(self.desktop, dict(policy, target="different"))
        with self.assertRaises(ValueError):
            self.check()

    def test_failed_probe_and_revocation_do_not_write(self):
        client = self.direct("openclaw")
        before = client.config.read_bytes()
        auto.configure(self.desktop, True)
        with patch.object(auto, "running", return_value=(set(), set())), patch.object(
                c.setup, "command_output", return_value=subprocess.CompletedProcess([], 1)):
            self.assertEqual(self.check(client).review, [client.name])
        auto.configure(self.desktop, False)
        self.assertEqual(self.check(client), auto.Result())
        self.assertEqual(client.config.read_bytes(), before)

    def test_real_process_is_detected_until_exit(self):
        import psutil
        for stem, kind in (("hermes", "hermes"), ("openclaw-gateway", "openclaw")):
            fixture = self.root / (stem + ".py")
            fixture.write_text("import sys; print('ready',flush=True); sys.stdin.readline()", encoding="utf-8")
            with subprocess.Popen([sys.executable, "-B", str(fixture)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as proc:
                try:
                    self.assertEqual(proc.stdout.readline().strip(), b"ready")
                    real = psutil.process_iter
                    with patch.object(psutil, "process_iter", lambda attrs: (
                            p for p in real(attrs) if p.pid == proc.pid)):
                        self.assertIn(kind, auto.running()[0])
                        proc.communicate(b"exit\\n", timeout=10)
                        self.assertNotIn(kind, auto.running()[0])
                finally:
                    if proc.poll() is None:
                        proc.terminate()

    def test_registered_side_by_side_move_can_follow_even_after_old_path_disappears(self):
        client = self.direct("openclaw")
        old = self.root / "old app/payload/mcp/server.py"
        old.parent.mkdir(parents=True)
        for name in ("server.py", "vault_ops.py", "write_history.py"):
            shutil.copyfile(c.SERVER.with_name(name), old.with_name(name))
        config, route = auto._current(client)
        args = list(route.entry["args"])
        args[1] = str(old)
        client.config.write_bytes(config.edit(route.name, dict(route.entry, args=args)))
        with patch.object(c, "SERVER", old), patch.object(c, "integration_python", return_value=self.old):
            auto.configure(self.desktop, True)
            self.assertEqual(self.check(client), auto.Result())
        policy = auto._load(self.desktop)
        auto._save(self.desktop, dict(policy, version="1.32.0"))
        old.unlink()
        with patch.object(auto, "running", return_value=(set(), set())), patch.object(auto, "_probe"):
            self.assertEqual(self.check(client).updated, [client.name])
        self.assertEqual(auto._current(client)[1].script, c.SERVER)

    def test_profile_guard_and_custom_retarget_prevent_automatic_writes(self):
        hermes = self.managed()
        marker = hermes.config.parent / c.GuardedReview.MANIFEST
        marker.parent.mkdir(exist_ok=True, parents=True)
        marker.write_bytes(b"{}")
        claw = self.direct("openclaw")
        auto.configure(self.desktop, True)
        with patch.object(auto, "running", return_value=({"openclaw"}, set())):
            result = self.check(hermes, claw)
            self.assertEqual(result.review, [hermes.name])
            self.assertEqual(result.waiting, [claw.name])
        config, route = auto._current(claw)
        custom = dict(route.entry, command=str(self.root / "my install" / self.old.name))
        claw.config.write_bytes(config.edit(route.name, custom))
        with patch.object(auto, "_probe") as probe:
            self.assertEqual(self.check(claw).review, [claw.name])
            probe.assert_not_called()
        self.assertEqual(auto._current(claw)[1].entry, custom)

    def test_cross_platform_client_and_gateway_names(self):
        for name, args, kind in [
            ("node.exe", [r"node_modules\openclaw\dist\index.js", "gateway"], "openclaw"),
            ("openclaw-gateway", [], "openclaw"), ("python3.12", ["-m", "hermes_cli.main", "gateway"], "hermes"),
            ("Python", ["/opt/hermes-agent/cli.py"], "hermes"), ("hermes.exe", ["gateway"], "hermes"),
            ("Claude Helper (GPU)", [], "claude-desktop"), ("agy.exe", [], "antigravity"),
            ("Antigravity", [], "antigravity"), ("DeepSeek Harness.exe", [], "deepseek"),
            ("opencode-desktop", [], "opencode"), ("codex-x86_64-apple-darwin", [], "codex"),
            ("node", ["/bin/node_modules/@anthropic-ai/claude-code/cli.js"], "claude-code"),
        ]:
            with self.subTest(name=name):
                self.assertIn(kind, auto.client_processes(name, [name, *args]))
        self.assertFalse(auto.client_processes("python", ["python", "example.py", "hermes"]))
        self.assertFalse(auto.client_processes("node", ["node", "other.js", "codex"]))
