"""Opt-in MCP migration exercises. All settings and vaults are disposable."""
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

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

    def test_user_can_relink_each_running_client_without_taking_over_a_session(self):
        snapshot = {f: f.read_bytes() for f in self.vault.rglob("*") if f.is_file()}
        with patch.object(auto, "running", return_value=(set(auto._NAMES), set())), \
                patch.object(auto, "_probe") as probe, \
                patch("cm1b_install.desktop.gateway_restart.restart_gateway") as restart:
            for kind in auto._NAMES:
                with self.subTest(kind=kind):
                    client = self.direct(kind, OBSIDIAN_READ_ONLY="1")
                    before = client.config.read_bytes()
                    old = auto._current(client)[1]
                    status = c.client_status(self.desktop, client)
                    new = auto.refresh_one(self.desktop, client, status)
                    self.assertEqual(new.state, "Connected")
                    self.assertFalse(new.upgrade_available or new.name_update)
                    self.assertTrue(new.read_only)
                    self.assertEqual(new.vault, self.vault)
                    self.assertEqual(auto._current(client)[1].entry["env"], old.entry["env"])
                    self.assertIn(before, [f.read_bytes() for f in client.config.parent.glob(client.config.name + ".*.bak")])
                    with self.assertRaises(ValueError):
                        auto.refresh_one(self.desktop, client, status)
            restart.assert_not_called()
            self.assertEqual(probe.call_count, len(auto._NAMES))
        self.assertEqual(snapshot, {f: f.read_bytes() for f in self.vault.rglob("*") if f.is_file()})

    def test_running_hermes_links_future_launches_without_replacing_live_modules(self):
        client = self.managed()
        files = dict((target, target.read_bytes()) for _, target in c.managed_runtime(client))
        with patch.object(auto, "_probe"):
            result = auto.refresh_one(self.desktop, client, c.client_status(self.desktop, client))
        self.assertEqual(result.state, "Connected")
        self.assertFalse(result.upgrade_available)
        self.assertEqual(auto._current(client)[1].script, c.SERVER)
        self.assertEqual(files, {f: f.read_bytes() for f in files})
        self.assertIn("# Preserve", client.config.read_text(encoding="utf-8"))

    def test_manual_relink_fails_closed_on_changed_files_or_configuration(self):
        client = self.managed()
        before = client.config.read_bytes()
        helper = c.managed_runtime(client)[-1][1]
        helper.write_text("# user customization", encoding="utf-8")
        with self.assertRaises(ValueError):
            auto.refresh_one(self.desktop, client, c.client_status(self.desktop, client))
        self.assertEqual(client.config.read_bytes(), before)
        client = self.direct("openclaw")
        before = client.config.read_bytes()
        status = c.client_status(self.desktop, client)
        with patch.object(auto, "_probe", side_effect=lambda: client.config.write_bytes(before + b" ")):
            with self.assertRaises(ValueError):
                auto.refresh_one(self.desktop, client, status)
        self.assertEqual(client.config.read_bytes(), before + b" ")
        with patch.object(auto, "_probe", side_effect=RuntimeError("Unavailable")):
            with self.assertRaises(RuntimeError):
                auto.refresh_one(self.desktop, client, status)
        self.assertEqual(client.config.read_bytes(), before + b" ")

    def test_update_paths_never_force_apps_closed(self):
        import ast
        import re
        folder = Path(auto.__file__).parent
        installer = (folder.parents[1] / "tools/windows_installer.iss").read_text(encoding="utf-8-sig")
        for flag in ("CloseApplications", "RestartApplications"):
            self.assertEqual(re.findall(r"(?im)^" + flag + r"\s*=\s*(\w+)", installer), ["no"])
        self.assertIn("function PrepareToInstall", installer)
        self.assertIn('DestDir: "{#VersionDir}"; Flags: ignoreversion recursesubdirs', installer)
        self.assertIn('Check: CanRefreshLauncher', installer)
        check = installer.split("function PrepareToInstall", 1)[1]
        self.assertNotIn("{app}", check)
        self.assertIn(r"{#VersionDir}\runtime\python.exe", check)
        for name in ("auto_connections", "connections", "gateway_restart", "updates", "updates_panel", "window"):
            source = (folder / (name + ".py")).read_text(encoding="utf-8")
            self.assertNotRegex(source.lower(), r"\b(taskkill|killall|pkill|stop-process|closemainwindow|terminateprocess)\b")
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call):
                    method = getattr(node.func, "attr", getattr(node.func, "id", ""))
                    self.assertNotIn(method, {"kill", "killpg", "terminate", "send_signal", "system"}, name)
                    if name != "window":
                        self.assertNotEqual(method, "restart_gateway", name)

    def test_default_on_in_desktop_preserves_explicit_off_and_sandbox(self):
        client = self.direct("opencode")
        self.assertFalse(auto.enabled(self.desktop))
        self.desktop = replace(self.desktop, sandbox=None)
        self.assertTrue(auto.enabled(self.desktop))
        with patch.object(auto, "running", return_value=(set(), set())), patch.object(auto, "_probe"):
            self.assertEqual(self.check(client).updated, [client.name])
        auto.configure(self.desktop, False)
        self.assertFalse(auto.enabled(self.desktop))
        self.assertFalse(self.check(client).updated)
        auto._key(self.desktop).write_text("{}", encoding="utf8")
        self.assertFalse(auto.enabled(self.desktop))

    def test_batch_leaves_disabled_stale_and_name_changes_for_review(self):
        one = self.direct("opencode")
        two = self.direct("openclaw")
        three = self.direct("claude-code")
        four = self.direct("codex")
        entries = [(cl, c.client_status(self.desktop, cl)) for cl in (one, two, three, four)]
        entries[-1] = (four, replace(entries[-1][1], state="Disabled"))
        three.config.write_text("{}", encoding="utf8")
        before = four.config.read_bytes()
        with patch.object(auto, "_probe") as probe, patch.object(auto, "running", side_effect=AssertionError):
            updated, skipped, rows = auto.refresh_batch(self.desktop, entries, entries)
        probe.assert_called_once()
        self.assertEqual(updated, [one.name, two.name])
        self.assertEqual(skipped, [three.name, four.name])
        self.assertFalse(any(status.upgrade_available for _, status in rows[:2]))
        self.assertEqual(three.config.read_bytes(), b"{}")
        self.assertEqual(four.config.read_bytes(), before)

    def test_same_version_accepts_only_the_active_sibling_launcher(self):
        versions = self.root / "versions"
        old = versions / "1.32.2-0000000000000000"
        old.mkdir(parents=True)
        data = b"new launcher"
        app = versions / ("1.32.2-" + auto.sha256(data).hexdigest()[:16]) / "app"
        app.mkdir(parents=True)
        (app.parent / "CM1B.exe").write_bytes(data)
        policy = {"target": auto._target(old / "app/server.py")}
        with patch.object(c.setup, "PKG", app), patch.object(c, "SERVER", app / "server.py"):
            self.assertFalse(auto._active_rebuild(policy, "1.32.2"))
            (self.root / "CM1B.exe").write_bytes(data)
            self.assertTrue(auto._active_rebuild(policy, "1.32.2"))
            self.assertFalse(auto._active_rebuild({"target": "other"}, "1.32.2"))
            (app.parent / "CM1B.exe").write_bytes(b"other launcher")
            self.assertFalse(auto._active_rebuild(policy, "1.32.2"))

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

    def process(self, pid, name, *args):
        import psutil
        proc = Mock(pid=pid, info={"name": name})
        proc.username.return_value = psutil.Process().username()
        proc.cmdline.return_value = [name, *args]
        return proc

    def test_desktop_exit_unblocks_path_only_while_cli_keeps_working(self):
        import psutil
        client = self.direct("codex", OBSIDIAN_READ_ONLY="1")
        original = client.config.read_bytes()
        desktop = self.process(-1, "Codex.exe", "--type=renderer")
        cli = self.process(-2, "codex.exe", "exec", "resume")
        service = self.process(-3, "codex-windows-sandbox-service.exe")
        service.username.side_effect = psutil.AccessDenied()
        helper = self.process(-4, "codex-code-mode-host.exe")
        active = [service, helper, desktop, cli]
        auto.configure(self.desktop, True)
        with patch.object(psutil, "process_iter", return_value=active), patch.object(auto, "_probe") as probe:
            result = self.check(client)
            self.assertEqual(result.waiting, [client.name])
            self.assertEqual(result.blockers, [(desktop,)])
            self.assertEqual(client.config.read_bytes(), original)
            desktop.is_running.return_value = False
            active.remove(desktop)
            self.assertFalse(result.still_busy())
            self.assertEqual(self.check(client).updated, [client.name])
            service.username.assert_not_called()
            helper.cmdline.assert_not_called()
            active.remove(cli)
            self.assertNotIn("codex", auto.running()[0])
            self.assertEqual(self.check(client), auto.Result())
            probe.assert_called_once()
            self.assertEqual(auto._current(client)[1].entry["env"], {"KEEP": "original", "OBSIDIAN_READ_ONLY": "1"})
            self.assertEqual([p.read_bytes() for p in client.config.parent.glob(client.config.name + ".*.bak")], [original])
            cli.terminate.assert_not_called()
            cli.kill.assert_not_called()

    def test_cli_does_not_permit_renames_or_bypass_an_unknown_process(self):
        import psutil
        cli = self.process(-1, "codex.exe", "exec", "resume")
        unknown = self.process(-2, "Codex.exe")
        unknown.cmdline.side_effect = psutil.AccessDenied()
        legacy = self.clients["codex"]
        original = legacy.config.read_bytes()
        auto.configure(self.desktop, True)
        with patch.object(psutil, "process_iter", return_value=[cli]):
            self.assertEqual(self.check(legacy).waiting, [legacy.name])
            self.assertEqual(legacy.config.read_bytes(), original)
        client = self.direct("codex")
        with patch.object(psutil, "process_iter", return_value=[cli, unknown]):
            with self.assertRaises(auto.Busy):
                auto._quiet(client, auto._current(client)[1], path_only=True)

    def test_job_detection_requires_an_explicit_command_not_prompt_text(self):
        import psutil
        for kind, launch in (
            ("claude-code", ["claude.exe", "-p"]),
            ("claude-code", ["node", "/bin/@anthropic-ai/claude-code/cli.js", "--print"]),
            ("codex", ["node", "/bin/@openai/codex/bin/codex.js", "exec"]),
            ("codex", ["codex-aarch64-apple-darwin", "exec"]),
            ("codex", ["codex-x86_64-unknown-linux-musl", "exec"]),
            ("antigravity", ["agy", "-p"]),
            ("opencode", ["opencode", "run"]),
        ):
            with self.subTest(launch=launch), patch.object(psutil, "process_iter", return_value=[self.process(-1, *launch)]):
                hosts, _ = auto.running()
                self.assertEqual(hosts, {kind})
                self.assertEqual(hosts.jobs, {(kind, -1)})
        for name in ("Codex.exe", "Claude.exe", "Antigravity.exe", "opencode-desktop", "hermes", "openclaw-gateway",
                     "DeepSeek Harness", "ChatGPT.exe"):
            with self.subTest(name=name), patch.object(psutil, "process_iter",
                                                       return_value=[self.process(-1, name, "app-server", "exec", "-p")]):
                hosts, _ = auto.running()
                self.assertTrue(hosts)
                self.assertFalse(hosts.jobs)

    def test_codex_path_follows_after_exit_and_legacy_name_waits_for_consent(self):
        from cm1b_install.desktop.window import next_step
        client = self.direct("codex", OBSIDIAN_READ_ONLY="1")
        original = client.config.read_bytes().replace(b"mcp_servers.CM1B", b"mcp_servers.cm1b")
        client.config.write_bytes(original)
        status = c.client_status(self.desktop, client)
        self.assertTrue(status.name_update and status.upgrade_available)
        self.assertEqual(next_step(client, status, self.vault, [self.vault])[1].operation, "upgrade")
        auto.configure(self.desktop, True)
        with patch.object(auto, "running", return_value=({"codex"}, set())):
            self.assertEqual(self.check(client).waiting, [client.name])
            self.assertEqual(client.config.read_bytes(), original)
        with patch.object(auto, "running", return_value=(set(), set())), patch.object(auto, "_probe"):
            self.assertEqual(self.check(client).updated, [client.name])
            status = c.client_status(self.desktop, client)
            self.assertFalse(status.upgrade_available)
            self.assertTrue(status.name_update)
            self.assertEqual(next_step(client, status, self.vault, [self.vault])[1].operation, "codex_name")
            self.assertEqual(self.check(client).review, [client.name])
            status = c.change_integration(self.desktop, client, "codex_name", self.vault)
            self.assertTrue(status.read_only)
            self.assertEqual(status.server_name, "CM1B")
            self.assertFalse(status.name_update)
            self.assertEqual(self.check(client), auto.Result())
            self.assertEqual(auto._load(self.desktop)["routes"][c.connection_id(client, self.vault)],
                             auto._signature(auto._current(client)[1]))

    def test_standard_codex_name_migrates_once_after_exit_without_a_path_change(self):
        client = self.clients["codex"]
        initial = client.config.read_bytes() + b'\n[mcp_servers.cm1b.env]\nOBSIDIAN_LIVE_CAPTURE = "review"\n'
        client.config.write_bytes(initial)
        self.assertEqual(self.check(client), auto.Result())
        self.assertEqual(client.config.read_bytes(), initial)
        auto.configure(self.desktop, True)
        with patch.object(auto, "running", return_value=({"codex"}, set())):
            self.assertEqual(self.check(client).waiting, [client.name])
            self.assertEqual(client.config.read_bytes(), initial)
        with patch.object(auto, "running", return_value=(set(), set())), patch.object(auto, "_probe") as probe:
            self.assertEqual(self.check(client), auto.Result(updated=[client.name]))
            self.assertEqual(client.config.read_bytes(), initial.replace(b"mcp_servers.cm1b", b"mcp_servers.CM1B"))
            self.assertEqual(self.check(client), auto.Result())
            probe.assert_called_once()
        self.assertTrue(any(path.read_bytes() == initial for path in client.config.parent.glob("*.bak")))

    def test_codex_name_and_path_commit_together_or_roll_back_on_reopen(self):
        client = self.direct("codex")
        config, route = auto._current(client)
        initial = config.edit(route.name, dict(route.entry, env={"OBSIDIAN_READ_ONLY": "1"}))
        initial = initial.replace(b"mcp_servers.CM1B", b"mcp_servers.cm1b")
        client.config.write_bytes(initial)
        auto.configure(self.desktop, True)
        free = (set(), set())
        with patch.object(auto, "_probe"), patch.object(auto, "running", side_effect=[free, free, ({"codex"}, set())]):
            self.assertEqual(self.check(client).waiting, [client.name])
            self.assertEqual(client.config.read_bytes(), initial)
        with patch.object(auto, "_probe"), patch.object(auto, "running", return_value=free):
            self.assertEqual(self.check(client).updated, [client.name])
        status = c.client_status(self.desktop, client)
        self.assertEqual(status.server_name, "CM1B")
        self.assertTrue(status.read_only)
        self.assertFalse(status.upgrade_available or status.name_update)

    def test_codex_external_references_and_per_tool_rules_need_review(self):
        client = self.clients["codex"]
        original = client.config.read_bytes()
        auto.configure(self.desktop, True)
        rules = client.config.parent / "AGENTS.md"
        with patch.object(auto, "_probe") as probe:
            rules.write_text("Use mcp__cm1b__obsidian_search", encoding="utf-8")
            self.assertEqual(self.check(client).review, [client.name])
            self.assertEqual(client.config.read_bytes(), original)
            rules.unlink()
            restricted = original + b'\n[mcp_servers.cm1b.tools.obsidian_capture]\napproval_mode = "ask"\n'
            client.config.write_bytes(restricted)
            self.assertEqual(self.check(client).review, [client.name])
            self.assertEqual(client.config.read_bytes(), restricted)
            probe.assert_not_called()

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
