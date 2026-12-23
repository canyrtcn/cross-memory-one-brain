"""Check client configuration edits, rollback, and an isolated MCP handoff."""
from dataclasses import replace
import json
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import unittest
from unittest.mock import patch

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import yaml

from cm1b_install.desktop.app import sandbox_desktop
from cm1b_install.desktop.clients import Client, find_clients
from cm1b_install.desktop.connections import Configuration, change_integration, client_status, parked_path
from setup import apply_install, payload_mapping, plan_files
from tests.filesystem import TemporaryDirectory
from verify import call_tool


class DesktopIntegrations(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="cm1b-desktop-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.desktop = sandbox_desktop(self.root / "sandbox")
        self.clients = {client.kind: client for client in find_clients(self.desktop)}
        self.vault = self.desktop.sandbox / "Project Notes"
        self.other_vault = self.desktop.sandbox / "My vault's café"
        self.other_vault.mkdir()

    def test_windows_detection_uses_real_config_scopes(self):
        desktop = replace(self.desktop, platform="win32", sandbox=None)
        package = "Claude_example"
        config = desktop.local_data / "Claude-Data" / package / "claude_desktop_config.json"
        config.parent.mkdir(parents=True)
        config.write_text("{}", encoding="utf-8")
        legacy = desktop.home / ".gemini/antigravity/mcp_config.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("{}", encoding="utf-8")
        with patch("cm1b_install.desktop.clients.windows_apps",
                   return_value=({"antigravity", "codex", "claude"}, [package])):
            detected = find_clients(desktop)
        self.assertIn(Client("claude-desktop", "Claude", "Desktop app", config, True), detected)
        antigravity = [client for client in detected if client.kind == "antigravity"]
        self.assertEqual(antigravity, [
            Client("antigravity", "Antigravity", "Global settings",
                   desktop.home / ".gemini/config/mcp_config.json", True),
            Client("antigravity", "Antigravity", "Legacy IDE settings", legacy, True),
        ])
        self.assertEqual({path.name for path in desktop.vaults()}, {"Project Notes", "Personal Vault"})

    def test_reads_current_status_and_preserves_client_settings_through_every_action(self):
        self.clients["claude-desktop"] = Client(
            "claude-desktop", "Claude", "Desktop app", self.desktop.roaming / "Claude/config.json", True)
        originals = {
            "opencode": b'{\n  "theme": "system", "mcp": {"servers": {"other": {"type":"local","command":["example"]}}}}\n',
            "deepseek": (b"# Desktop profile\n- id: mcp-other\n  name: '@deepseek-ai/dsh-mcp-client'\n"
                         b"  config: {serverName: other, transport: stdio, command: example}\n"),
            "codex": b'# Project setting\nmodel = "example"\n[mcp_servers.other]\nurl = "https://example.com"\n',
            "hermes": b"# Profile setting\r\nmodel: example\r\nmcp_servers:\r\n  other: {enabled: false}\r\n",
        }
        for kind, client in self.clients.items():
            with self.subTest(client=kind):
                original = originals.get(kind, b'{"theme":"system","mcpServers":{"other":{"command":"example"}}}\n')
                client.config.parent.mkdir(parents=True, exist_ok=True)
                client.config.write_bytes(original)
                other_entry = Configuration(client).servers["other"]
                self.assertEqual(client_status(self.desktop, client).state, "Ready to install")
                with patch("setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
                    status = change_integration(self.desktop, client, "install", self.vault)
                    self.assertEqual((status.state, status.vault), ("Connected", self.vault))
                    installed = client.config.read_bytes()
                    change_integration(self.desktop, client, "install", self.vault)
                    self.assertEqual(client.config.read_bytes(), installed)
                    self.assertEqual(change_integration(self.desktop, client, "disable").state, "Disabled")
                    self.assertEqual(client_status(self.desktop, client).vault, self.vault)
                    if kind.startswith("claude"):
                        self.assertNotIn("cm1b", Configuration(client).servers)
                    self.assertEqual(change_integration(self.desktop, client, "enable", self.vault).state, "Connected")
                    switched = change_integration(self.desktop, client, "connect", self.other_vault)
                    self.assertEqual((switched.state, switched.vault), ("Connected", self.other_vault))
                self.assertEqual(Configuration(client).servers["other"], other_entry)
                self.assertIn(original, [p.read_bytes() for p in client.config.parent.glob(client.config.name + ".*.bak")])
                if kind in originals:
                    self.assertTrue(client.config.read_bytes().startswith(original.splitlines()[0]))
                if kind == "hermes":
                    self.assertIn(b"# Profile setting\r\n", client.config.read_bytes())

    def test_capture_modes_are_per_connection_and_reset_on_vault_change(self):
        for kind in ("codex", "claude-code", "hermes", "antigravity", "opencode", "deepseek"):
            client = self.clients[kind]
            with self.subTest(kind=kind), patch(
                    "setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
                # Start these two preconfigured sandbox clients from a fresh profile.
                if kind in ("codex", "hermes"):
                    client.config.write_text("model: example\n" if kind == "hermes" else "# New profile\n",
                                             encoding="utf-8")

                def change(action, value=None):
                    return change_integration(self.desktop, client, action, self.vault, live_capture=value)
                self.assertEqual(change("install", True).capture, "1")
                self.assertEqual(change("capture", False).capture, "0")
                self.assertEqual(change("capture", "economical").capture, "economical")
                first = client.config.read_bytes()
                with self.assertRaises(ValueError):
                    change_integration(self.desktop, client, "capture", self.other_vault, live_capture=True)
                self.assertEqual(first, client.config.read_bytes())
                switched = change_integration(self.desktop, client, "connect", self.other_vault)
                self.assertEqual(switched.capture, "0")

    def test_native_profile_shapes_and_explicit_capture(self):
        import yaml
        for kind in ("opencode", "deepseek"):
            client = self.clients[kind]
            with self.subTest(kind=kind), patch(
                    "setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
                change_integration(self.desktop, client, "install", self.vault, live_capture=True)
                if kind == "opencode":
                    entry = json.loads(client.config.read_bytes())["mcp"]["servers"]["cm1b"]
                    self.assertEqual(entry["type"], "local")
                    self.assertEqual(entry["command"][-2:], ["--vault", str(self.vault)])
                    self.assertEqual(entry["environment"]["OBSIDIAN_LIVE_CAPTURE"], "1")
                    self.assertNotIn("enabled", entry)
                else:
                    plugin, = yaml.safe_load(client.config.read_bytes())
                    self.assertEqual(plugin["name"], "@deepseek-ai/dsh-mcp-client")
                    config = plugin["config"]
                    self.assertEqual((config["serverName"], config["transport"]), ("cm1b", "stdio"))
                    self.assertEqual(config["env"]["OBSIDIAN_LIVE_CAPTURE"], "1")
                change_integration(self.desktop, client, "disable")
                change_integration(self.desktop, client, "enable", self.vault)
                self.assertIn(b"OBSIDIAN_LIVE_CAPTURE", client.config.read_bytes())

    def test_custom_or_colliding_profiles_are_preserved(self):
        for kind, config in (
                ("opencode", b'{"mcp":{"servers":{"cm1b":{"type":"remote","url":"https://example.com"}}}}'),
                ("opencode", b'{"mcp":{"legacy":{"type":"local","command":["example"]}}}'),
                ("deepseek", b"- id: mcp-cm1b\\n  name: another-plugin\\n")):
            client = self.clients[kind]
            with self.subTest(kind=kind):
                client.config.parent.mkdir(parents=True, exist_ok=True)
                client.config.write_bytes(config)
                with self.assertRaises(ValueError):
                    change_integration(self.desktop, client, "install", self.vault)
                self.assertEqual(client.config.read_bytes(), config)

    def test_refuses_foreign_entries_and_restores_failed_claude_enable(self):
        client = self.clients["claude-code"]
        foreign = b'{"mcpServers":{"cm1b":{"command":"unrelated"}}}'
        client.config.write_bytes(foreign)
        with self.assertRaisesRegex(ValueError, "already uses"):
            change_integration(self.desktop, client, "install", self.vault)
        self.assertEqual(client.config.read_bytes(), foreign)
        with self.assertRaisesRegex(ValueError, "inside the CM1B sandbox"):
            change_integration(self.desktop, client, "install", self.root)
        failing = subprocess.CompletedProcess([], 1, "", "Verification failed.")
        client.config.write_bytes(b"{}")
        with patch("setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
            change_integration(self.desktop, client, "install", self.vault)
            change_integration(self.desktop, client, "disable")
        parked = parked_path(self.desktop, client)
        before = (client.config.read_bytes(), parked.read_bytes())
        with patch("setup.command_output", return_value=failing):
            with self.assertRaisesRegex(RuntimeError, "were not changed"):
                change_integration(self.desktop, client, "connect", self.other_vault)
        self.assertEqual((client.config.read_bytes(), parked.read_bytes()), before)
        self.assertEqual(list(self.other_vault.iterdir()), [])

    def test_reenabling_keeps_the_original_hermes_launcher(self):
        client = self.clients["hermes"]
        server = payload_mapping(client.config.parent)[0][1]
        server.parent.mkdir(parents=True)
        server.touch()
        entry = {"command": sys.executable, "args": [str(server)],
                 "env": {"OBSIDIAN_VAULT_PATH": str(self.vault)}, "timeout": 120}
        client.config.write_text(yaml.safe_dump({"mcp_servers": {"obsidian": entry}}), encoding="utf-8")
        with patch("setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
            self.assertEqual(change_integration(self.desktop, client, "disable").state, "Disabled")
            self.assertEqual(change_integration(self.desktop, client, "enable", self.vault).state, "Connected")
        self.assertEqual(Configuration(client).servers["obsidian"], {**entry, "enabled": True})
        with patch("setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
            change_integration(self.desktop, client, "connect", self.other_vault)
        saved = Configuration(client).servers["obsidian"]
        self.assertIn(str(server), saved["args"])
        self.assertEqual(saved["env"]["OBSIDIAN_VAULT_PATH"], str(self.other_vault))

    def test_reenabling_keeps_settings_when_the_saved_server_cannot_start(self):
        client = self.clients["hermes"]
        server = payload_mapping(client.config.parent)[0][1]
        server.parent.mkdir(parents=True)
        server.write_text("raise SystemExit(1)\n", encoding="utf-8")
        entry = {"command": sys.executable, "args": [str(server), "--vault", str(self.vault)], "enabled": False}
        original = yaml.safe_dump({"mcp_servers": {"obsidian": entry}}).encode("utf-8")
        client.config.write_bytes(original)
        with self.assertRaisesRegex(RuntimeError, "were not changed"):
            change_integration(self.desktop, client, "enable", self.vault)
        self.assertEqual(client.config.read_bytes(), original)
        self.assertEqual(client_status(self.desktop, client).state, "Disabled")

    def test_managed_hermes_profile_keeps_mcp_and_backups_on_the_same_vault(self):
        client = self.clients["hermes"]
        settings = client.config.parent / "scripts/obsidian_backup_config.json"
        settings.parent.mkdir()
        original_settings = json.dumps({"vault": str(self.vault)}).encode("utf-8")
        settings.write_bytes(original_settings)
        original_config = client.config.read_bytes()
        status = client_status(self.desktop, client)
        self.assertEqual(status.backup_vault, self.vault)
        with self.assertRaisesRegex(ValueError, "paired with another vault"):
            change_integration(self.desktop, client, "connect", self.other_vault)
        self.assertEqual(client.config.read_bytes(), original_config)
        self.assertEqual(settings.read_bytes(), original_settings)
        self.assertFalse(list(self.other_vault.iterdir()))

    def test_hermes_json_style_yaml_preserves_quoted_windows_paths(self):
        client = self.clients["hermes"]
        drive = PureWindowsPath("C:/")
        entry = {
            "command": str(drive / "Program Files/Python313/python.exe"),
            "args": ["-B", str(drive / "Projects/CM1B/payload/mcp/server.py"),
                     "--vault", str(drive / "aa/Folder/My Vault")],
            "enabled": False,
        }
        client.config.write_text(json.dumps({"mcp_servers": {"obsidian": entry}}, indent=2), encoding="utf-8")
        updated = {**entry, "enabled": True}
        edited = Configuration(client).edit("obsidian", updated)
        self.assertEqual(yaml.safe_load(edited), {"mcp_servers": {"obsidian": updated}})

    def test_reenabling_replaces_a_missing_launcher(self):
        client = self.clients["codex"]
        configuration = Configuration(client)
        entry = {**configuration.servers["cm1b"], "command": "cm1b-missing-python"}
        client.config.write_bytes(configuration.edit("cm1b", entry))
        broken = client_status(self.desktop, client)
        self.assertEqual(broken.state, "Needs repair")
        self.assertEqual(change_integration(self.desktop, client, "disable").state, "Disabled")
        with patch("setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
            status = change_integration(self.desktop, client, "enable", broken.vault)
        self.assertEqual((status.state, status.vault), ("Connected", broken.vault))
        self.assertEqual(Configuration(client).servers["cm1b"]["command"], sys.executable)

    def test_upgrading_a_parked_claude_connection_keeps_it_disabled(self):
        client = self.clients["claude-code"]
        previous = self.desktop.sandbox / "previous/payload/mcp"
        previous.mkdir(parents=True)
        for name in ("server.py", "vault_ops.py", "write_history.py"):
            (previous / name).touch()
        entry = {"command": sys.executable, "type": "stdio",
                 "args": ["-B", str(previous / "server.py"), "--vault", str(self.vault)],
                 "env": {"CM1B_TEST_SETTING": "preserved"}}
        client.config.write_text(json.dumps({"theme": "system", "mcpServers": {"cm1b": entry}}), encoding="utf-8")
        change_integration(self.desktop, client, "disable")
        settings = client.config.read_bytes()
        state_path = parked_path(self.desktop, client)
        parked = state_path.read_bytes()
        self.assertTrue(client_status(self.desktop, client).upgrade_available)
        with self.assertRaisesRegex(ValueError, "current vault"):
            change_integration(self.desktop, client, "upgrade", self.other_vault)
        failure = subprocess.CompletedProcess([], 1, "", "Verification failed.")
        with patch("setup.command_output", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "were not changed"):
                change_integration(self.desktop, client, "upgrade", self.vault)
        self.assertEqual(state_path.read_bytes(), parked)
        status = change_integration(self.desktop, client, "upgrade", self.vault)
        self.assertEqual((status.state, status.upgrade_available), ("Disabled", False))
        self.assertEqual(client.config.read_bytes(), settings)
        saved = json.loads(state_path.read_bytes())["entry"]
        self.assertEqual(saved["env"], entry["env"])
        self.assertEqual(saved["args"][-2:], entry["args"][-2:])
        self.assertNotEqual(saved["args"][1], entry["args"][1])

    def test_failed_managed_hermes_upgrade_restores_the_old_profile(self):
        client = self.clients["hermes"]
        home = client.config.parent
        client.config.write_text("# Preserve this profile\nmodel: example\n", encoding="utf-8")
        changes, backup = plan_files(home, self.vault, sys.executable, upgrade=False, skip_soul=True)
        apply_install(home, [backup], changes, None, set(), [], None)
        files = payload_mapping(home)
        old_server = files[0][1]
        old_server.write_bytes(old_server.read_bytes() + b"\n# Previous package\n")
        before = {path: path.read_bytes() for path in (client.config, *(target for _, target in files))}
        self.assertTrue(client_status(self.desktop, client).upgrade_available)

        def fail_verification(_):
            self.assertEqual(old_server.read_bytes(), files[0][0].read_bytes())
            return subprocess.CompletedProcess([], 1, "", "Verification failed.")

        with patch("setup.command_output", side_effect=fail_verification):
            with self.assertRaisesRegex(RuntimeError, "verification failed"):
                change_integration(self.desktop, client, "upgrade", self.vault)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertFalse((home / "SOUL.md").exists())
        updated = change_integration(self.desktop, client, "upgrade", self.vault)
        self.assertEqual((updated.state, updated.upgrade_available), ("Connected", False))
        self.assertIn(before[old_server], [path.read_bytes() for path in old_server.parent.glob("server.py.*.bak")])
        self.assertEqual(client.config.read_bytes(), before[client.config])

    def test_updater_preserves_a_guarded_profile_before_its_verified_upgrade(self):
        client = self.clients["hermes"]
        home = client.config.parent
        client.config.write_text("model: example\n", encoding="utf-8")
        changes, backup = plan_files(home, self.vault, sys.executable, upgrade=False, skip_soul=True)
        apply_install(home, [backup], changes, None, set(), [], None)
        server = payload_mapping(home)[0][1]
        server.write_bytes(server.read_bytes() + b"\n# Previous release\n")
        (home / "scripts/n15recur-release.json").write_text("{}", encoding="utf-8")
        before = (client.config.read_bytes(), server.read_bytes())
        self.assertTrue(client_status(self.desktop, client).guarded_upgrade)
        with self.assertRaisesRegex(ValueError, "verified archive upgrade"):
            change_integration(self.desktop, client, "upgrade", self.vault)
        self.assertEqual((client.config.read_bytes(), server.read_bytes()), before)

    def test_two_registered_clients_share_an_obsidian_note(self):
        codex, claude = (self.clients[kind] for kind in ("codex", "claude-code"))
        change_integration(self.desktop, codex, "connect", self.other_vault)
        change_integration(self.desktop, claude, "install", self.other_vault)
        env = {
            "HOME": str(self.desktop.home),
            "USERPROFILE": str(self.desktop.home),
            "APPDATA": str(self.desktop.roaming),
            "LOCALAPPDATA": str(self.desktop.local_data),
            "HERMES_HOME": str(self.desktop.local_data / "isolated-profile"),
            "OBSIDIAN_ENV_FILE": str(self.root / "unused.env"),
            "OBSIDIAN_LOG_DIR": str(self.root / "observation"),
            "OBSIDIAN_SEARCH_SEMANTIC": "0",
            "OBSIDIAN_POST_WRITE_CMD": "",
            "OBSIDIAN_POST_WRITE_ARGV": "",
        }
        params = []
        for client in (codex, claude):
            entry = Configuration(client).servers["cm1b"]
            params.append(StdioServerParameters(command=entry["command"], args=entry["args"], env=env,
                                                cwd=self.desktop.home))

        async def handoff():
            path, alias = "Inbox/reading-list.md", "İstanbul okuma listesi"
            with anyio.fail_after(45):
                async with stdio_client(params[0]) as (reader, writer), ClientSession(reader, writer) as session:
                    await session.initialize()
                    note = {"title": "Reading list", "path": path, "aliases": [alias], "content": "- Café notes"}
                    self.assertEqual((await call_tool(session, "obsidian_save_note", note))["saved"], path)
                async with stdio_client(params[1]) as (reader, writer), ClientSession(reader, writer) as session:
                    await session.initialize()
                    results = await call_tool(session, "obsidian_search", {"query": alias, "limit": 5})
                    self.assertIn(path, [hit["path"] for hit in results["results"]])
                    note = await call_tool(session, "obsidian_read_note", {"path": path})
                    self.assertIn("Café notes", note["content"])
            self.assertTrue((self.other_vault / path).is_file())
            self.assertFalse((self.vault / path).exists())

        anyio.run(handoff)

    def test_hermes_capture_enable_adds_obsidian_capture_to_selective_keep(self):
        import yaml

        client = self.clients["hermes"]
        original = (
            b"# Profile setting\r\n"
            b"tools:\r\n"
            b"  tool_search:\r\n"
            b"    enabled: auto # Keep selective tool search\r\n"
            b"    keep:\r\n"
            b"      - user_tool # Preserve user tool\r\n"
            b"      - mcp__obsidian__obsidian_search\r\n"
            b"mcp_servers: {}\r\n"
        )
        client.config.write_bytes(original)
        with patch("setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
            change_integration(self.desktop, client, "install", self.vault, live_capture=True)
            after = client.config.read_bytes()
            keep = yaml.safe_load(after)["tools"]["tool_search"]["keep"]
            self.assertIn("mcp__obsidian__obsidian_capture", keep)
            self.assertIn("user_tool", keep)
            self.assertIn(b"# Preserve user tool\r\n", after)
            self.assertNotIn(b"\n", after.replace(b"\r\n", b""))

            # Idempotent on economical mode and preserves keep when capture is paused.
            change_integration(self.desktop, client, "capture", self.vault, live_capture="economical")
            keep_econ = yaml.safe_load(client.config.read_bytes())["tools"]["tool_search"]["keep"]
            self.assertEqual(keep_econ.count("mcp__obsidian__obsidian_capture"), 1)
            change_integration(self.desktop, client, "capture", self.vault, live_capture=False)
            self.assertEqual(yaml.safe_load(client.config.read_bytes())["tools"]["tool_search"]["keep"], keep_econ)

            # Wildcard match or tool_search off leaves keep untouched.
            wildcard = (
                b"tools:\n"
                b"  tool_search:\n"
                b"    enabled: auto\n"
                b"    keep:\n"
                b"      - 'mcp__obsidian__*'\n"
                b"mcp_servers: {}\n"
            )
            client.config.write_bytes(wildcard)
            change_integration(self.desktop, client, "install", self.vault, live_capture=True)
            self.assertEqual(yaml.safe_load(client.config.read_bytes())["tools"]["tool_search"]["keep"],
                             ["mcp__obsidian__*"])
