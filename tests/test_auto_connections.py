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
                    self.assertEqual(auto._current(client)[1].entry["env"], {
                        **old.entry["env"], "CM1B_CONNECTION_ID": c.connection_id(client, self.vault)})
                    self.assertIn(before, [f.read_bytes() for f in client.config.parent.glob(client.config.name + ".*.bak")])
                    with self.assertRaises(ValueError):
                        auto.refresh_one(self.desktop, client, status)
            restart.assert_not_called()
            self.assertEqual(probe.call_count, len(auto._NAMES))
        self.assertEqual(snapshot, {f: f.read_bytes() for f in self.vault.rglob("*") if f.is_file()})

    def test_restart_consent_cannot_be_reused_for_a_new_pid_or_changed_settings(self):
        from cm1b_install.desktop import codex_restart as rc, runtime_status
        client = self.direct("codex")
        desktop = replace(self.desktop, sandbox=None)
        cli, gui = rc.Host("CLI", 42, 5, "1.32.2"), rc.Host("Desktop", 51, 7, "1.32.2")
        hosts = (cli, gui)
        current = c.Status("Connected", self.vault, server_name="CM1B", codex_hosts=hosts)
        with patch.object(c, "client_status", return_value=current) as saved, \
                patch.object(runtime_status, "observe", return_value=[(client, current)]) as observed, \
                patch.object(rc, "_process"), patch.object(rc, "_reload_cli", return_value="queued") as reload_cli, \
                patch.object(rc, "_reopen", return_value="opening") as reopen:
            self.assertEqual(rc.switch(desktop, client, current, hosts), "unsupported")
            self.assertEqual(rc.switch(self.desktop, client, current, hosts, consent=True), "unsupported")
            self.assertEqual(rc.switch(desktop, client, current, (gui,), consent=True), "changed")
            observed.return_value = [(client, replace(current, codex_hosts=(cli, replace(gui, start=10))))]
            self.assertEqual(rc.switch(desktop, client, current, hosts, consent=True), "changed")
            observed.return_value = [(client, current)]
            saved.return_value = replace(current, state="Disabled")
            self.assertEqual(rc.switch(desktop, client, current, hosts, consent=True), "changed")
            reload_cli.assert_not_called()
            reopen.assert_not_called()
            saved.return_value = current
            self.assertEqual(rc.switch(desktop, client, current, hosts, consent=True), "both")
            reload_cli.assert_called_once_with(cli, client)
            reopen.assert_called_once_with(gui)

    def test_same_release_live_script_mismatch_is_scoped_to_the_owning_client(self):
        from cm1b_install.desktop import runtime_status as runtime
        version = c._package_version(c.setup.PKG)
        desktop = replace(self.desktop, home=Path.home().resolve(), sandbox=None)
        old = self.root / "previous" / "app" / "payload" / "mcp" / "server.py"
        old.parent.mkdir(parents=True)
        shutil.copyfile(c.SERVER, old)
        for filename in ("vault_ops.py", "write_history.py"):
            (old.parent / filename).touch()
        server = Mock(info={"name": "python"})
        server.username.return_value = runtime.psutil.Process().username()
        server.create_time.return_value = max(old.stat().st_mtime, c.SERVER.stat().st_mtime) + 1
        server.exe.return_value = sys.executable
        server.parent.return_value.name.return_value = "codex.exe"
        server.parent.return_value.cmdline.return_value = ["codex", "exec", "sample"]
        with patch.object(runtime.psutil, "process_iter", return_value=[server]):
            for kind in auto._NAMES:
                with self.subTest(kind=kind):
                    cl = self.clients[kind]
                    current = c.Status("Connected", self.vault, active_version=version)
                    server.environ.return_value = {"CM1B_CONNECTION_ID": c.connection_id(cl, self.vault),
                                                   "HERMES_HOME": str(cl.config.parent)}
                    server.cmdline.return_value = [sys.executable, "-B", str(old), "--vault", str(self.vault)]
                    stale = runtime.observe(desktop, [(cl, current)])[0][1]
                    self.assertEqual(stale.other_version, version)
                    self.assertTrue(stale.needs_switch)
                    self.assertFalse(stale.codex_hosts)  # Never offer to restart a single-run job.
                    server.cmdline.return_value[2] = str(c.SERVER)
                    self.assertFalse(runtime.observe(desktop, [(cl, stale)])[0][1].needs_switch)
                    server.cmdline.return_value[2] = str(old)
                    server.environ.return_value["CM1B_CONNECTION_ID"] = "different"
                    self.assertFalse(runtime.observe(desktop, [(cl, stale)])[0][1].needs_switch)

    def test_shared_hermes_script_distinguishes_bundled_runtimes(self):
        from cm1b_install.desktop import runtime_status as runtime
        script = self.root / "profile" / "server.py"
        for slot in ("previous", "current"):
            app = self.root / slot / "app"
            server = app / "payload/mcp/server.py"
            server.parent.mkdir(parents=True)
            server.touch()
            for name in ("runtime/python.exe", "runtime/bin/python3"):
                python = app.parent / name
                python.parent.mkdir(parents=True, exist_ok=True)
                python.touch()
                proc = Mock()
                proc.exe.return_value = str(python)
                with patch.object(c.setup, "PKG", self.root / "current" / "app"):
                    self.assertEqual(bool(runtime._previous_route(script, proc, {script})), slot == "previous")

    def test_codex_same_version_restart_is_optional_and_bound_to_one_old_package(self):
        from cm1b_install.desktop import codex_restart as rc, runtime_status
        version = c._package_version(c.setup.PKG)
        desktop = replace(self.desktop, sandbox=None)
        client = self.direct("codex")
        gui = rc.Host("Desktop", 50, 10, version, "previous")
        cli = rc.Host("CLI", 60, 20, version)
        current = c.Status("Connected", self.vault, server_name="CM1B", codex_hosts=(gui, cli),
                           sessions=(("Desktop", version), ("CLI", version)), previous_package=("Desktop",))
        approved = rc.targets(current, version)
        self.assertEqual(approved, (gui,))
        with patch.object(c, "client_status", return_value=current), \
                patch.object(runtime_status, "observe") as observed, patch.object(rc, "_process"), \
                patch.object(rc, "_reload_cli") as cli_refresh, patch.object(rc, "_reopen", return_value="opening") as reopen:
            self.assertEqual(rc.switch(desktop, client, current, approved), "unsupported")
            observed.assert_not_called()
            for route in ("different", ""):
                other = replace(current, codex_hosts=(replace(gui, previous_route=route), cli))
                observed.return_value = [(client, other)]
                self.assertEqual(rc.switch(desktop, client, current, approved, consent=True), "changed")
            reopen.assert_not_called()
            observed.return_value = [(client, current)]
            self.assertEqual(rc.switch(desktop, client, current, approved, consent=True), "opening")
            reopen.assert_called_once_with(gui)
            cli_refresh.assert_not_called()

    def test_codex_exec_never_becomes_a_restart_target(self):
        from cm1b_install.desktop import codex_restart as rc
        parent = Mock()
        parent.name.return_value = "codex.exe"
        for argv in (["exec", "resume", "app-server", "--listen", "unix://"],
                     ["-c", "test=true", "exec", "app-server"], ["resume", "--last"], ["--no-daemon"]):
            self.assertEqual(rc.identify(self.clients["codex"], parent, ["codex", *argv], "1.32.2"),
                             ("CLI", None))
        parent.parent.assert_not_called()

    def test_named_hermes_profiles_share_a_skill_but_keep_separate_settings(self):
        from cm1b_install.desktop import runtime_status as runtime
        main = self.managed()
        home = main.config.parent
        children = {}
        for name in ("Atlas", "Luna", "Mira", "Off", "Other", "Empty"):
            path = home / "profiles" / name / "config.yaml"
            path.parent.mkdir(parents=True)
            child = children[name] = replace(main, config=path, scope=name)
            path.write_bytes(main.config.read_bytes() if name != "Empty" else b"{}")
            if name in ("Other", "Off"):
                config, route = auto._current(child)
                entry = dict(route.entry)
                if name == "Other":
                    entry["env"] = {**entry["env"], "OBSIDIAN_VAULT_PATH": str(self.desktop.sandbox / "Personal Vault")}
                else:
                    entry["enabled"] = False
                path.write_bytes(config.edit(route.name, entry))
        untouched = {children[key].config: children[key].config.read_bytes() for key in ("Other", "Empty", "Off")}
        before = runtime.profiles(self.desktop, main, c.client_status(self.desktop, main))
        self.assertEqual([m.scope for m, _ in before.profile_updates], ["Atlas", "Luna", "Mira"])
        with patch.object(auto, "_probe") as probe:
            after = runtime.refresh_profiles(self.desktop, main, before)
            probe.assert_called_once()
        self.assertFalse(after.profile_updates or after.profile_issues or after.upgrade_available)
        for member in (main, children["Atlas"], children["Luna"], children["Mira"]):
            _, route = auto._current(member)
            self.assertEqual(route.script, c.SERVER)
            self.assertEqual(route.entry["env"]["CM1B_CONNECTION_ID"], c.connection_id(member, self.vault))
        self.assertEqual(untouched, {p: p.read_bytes() for p in untouched})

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
        for name in ("auto_connections", "codex_restart", "connections", "gateway_restart",
                     "runtime_status", "updates", "updates_panel", "window"):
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
            self.assertEqual(route.entry["env"], {"KEEP": "original", "OBSIDIAN_READ_ONLY": "1",
                                                  "CM1B_CONNECTION_ID": c.connection_id(cl, self.vault)})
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
            self.assertEqual(auto._current(client)[1].entry["env"], {
                "KEEP": "original", "OBSIDIAN_READ_ONLY": "1", "CM1B_CONNECTION_ID": c.connection_id(client, self.vault)})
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
        initial = (client.config.read_bytes().replace(b"\r\n", b"\n")
                   + b'\n[mcp_servers.cm1b.env]\nOBSIDIAN_LIVE_CAPTURE = "review" # keep consent\n')
        client.config.write_bytes(initial)
        key = c.connection_id(client, self.desktop.sandbox / "Personal Vault")
        self.assertEqual(self.check(client), auto.Result())
        self.assertEqual(client.config.read_bytes(), initial)
        auto.configure(self.desktop, True)
        with patch.object(auto, "running", return_value=({"codex"}, set())):
            self.assertEqual(self.check(client).waiting, [client.name])
            self.assertEqual(client.config.read_bytes(), initial)
        with patch.object(auto, "running", return_value=(set(), set())), patch.object(auto, "_probe") as probe:
            self.assertEqual(self.check(client), auto.Result(updated=[client.name]))
            self.assertEqual(client.config.read_bytes(), initial.replace(b"mcp_servers.cm1b", b"mcp_servers.CM1B")
                             + f'CM1B_CONNECTION_ID = "{key}"\n'.encode())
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
        client = self.direct("codex")
        before = client.config.read_bytes()
        with self.assertRaises(ValueError):
            auto.refresh_one(self.desktop, client, c.client_status(self.desktop, client))
        with self.assertRaises(ValueError):
            c.change_integration(self.desktop, client, "upgrade", self.vault)
        with self.assertRaises(ValueError):
            auto.configure(self.desktop, True)
        self.assertEqual(client.config.read_bytes(), before)
        with self.assertRaises(ValueError):
            self.check()
        auto._save(self.desktop, dict(policy, target="different"))
        with self.assertRaises(ValueError):
            self.check()

    def test_failed_policy_write_rolls_back_manual_relink(self):
        client = self.direct("codex", OBSIDIAN_LIVE_CAPTURE="review")
        auto.configure(self.desktop, True)
        before = client.config.read_bytes(), auto._key(self.desktop).read_bytes()
        with patch.object(auto, "_probe"), patch.object(auto, "_save", side_effect=OSError("full")):
            with self.assertRaises(RuntimeError):
                auto.refresh_one(self.desktop, client, c.client_status(self.desktop, client))
        self.assertEqual(before, (client.config.read_bytes(), auto._key(self.desktop).read_bytes()))

    def test_tracking_repair_same_path_and_manual_enrollment_survive_future_move(self):
        client = self.direct("codex", OBSIDIAN_LIVE_CAPTURE="review")
        auto.configure(self.desktop, True)
        with patch.object(auto, "_probe"), patch.object(auto, "running", return_value=(set(), set())):
            auto.refresh_one(self.desktop, client, c.client_status(self.desktop, client))
            config, route = auto._current(client)
            key = c.connection_id(client, self.vault)
            self.assertEqual(auto._load(self.desktop)["routes"][key], auto._signature(route))
            env = dict(route.entry["env"])
            self.assertEqual(env.pop("CM1B_CONNECTION_ID"), key)
            client.config.write_bytes(config.edit(route.name, dict(route.entry, env=env)))
            self.assertTrue(c.client_status(self.desktop, client).upgrade_available)
            self.assertEqual(self.check(client).updated, [client.name])
            self.assertEqual(auto._current(client)[1].entry, route.entry)
            self.assertEqual(self.check(client), auto.Result())
            with patch.object(c, "integration_python", return_value=self.old):
                self.assertEqual(self.check(client).updated, [client.name])
                self.assertEqual(auto._current(client)[1].entry["env"], route.entry["env"])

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
            with patch.object(auto, "running", return_value=(set(), set())), patch.object(auto, "_probe"):
                self.assertEqual(self.check(client).updated, [client.name])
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
