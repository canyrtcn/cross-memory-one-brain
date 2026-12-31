"""Check client configuration edits, rollback, and an isolated MCP handoff."""
from dataclasses import replace
import json
import os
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
from cm1b_install.desktop.diagnostics import diagnose, filtered_tools
from cm1b_install.desktop.connections import Configuration, change_integration, client_status, parked_path
from cm1b_install.desktop.live_instructions import (
    AUTOMATIC_RULE, ECONOMICAL_RULE, MARK_BEGIN as CAPTURE_BEGIN, MARK_END as CAPTURE_END,
    instruction_file, sync_instruction_bytes,
)
from setup import apply_install, payload_mapping, plan_files, soul_with_block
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

    def test_probe_registered_profiles_and_client_policies(self):
        from cm1b_install.desktop.connections import locate_connection
        from tests.native_clients import handoff, isolated_environment
        entries = {}
        self.clients["claude-desktop"] = Client(
            "claude-desktop", "Claude", "Desktop app", self.desktop.roaming / "Claude/config.json", True)
        self.clients["codex"].config.write_text("# other preferences\n", encoding="utf8")
        self.assertEqual(len(self.clients), 8)
        for kind, client in self.clients.items():
            with self.subTest(client=kind):
                change_integration(self.desktop, client, "connect", self.vault, live_capture="review")
                if kind == "codex":
                    self.assertIn("CM1B", Configuration(client).servers)
                report = diagnose(self.desktop, client, self.vault)
                self.assertIn("15 tools", report)
                self.assertIn("Review first", report)
                self.assertIn("No tool discovery recorded", report)
                self.assertNotIn(str(self.vault), report)
                with self.assertRaises(ValueError):
                    diagnose(self.desktop, client, self.other_vault)
                change_integration(self.desktop, client, "capture", self.vault, live_capture=True)
                _, connection = locate_connection(client, Configuration(client), None)
                entries[kind] = connection.entry
        self.assertEqual(len(entries), 8)
        (self.root / "separate").mkdir()
        with patch.dict(os.environ, isolated_environment(self.root / "separate", {}), clear=True):
            inventories = anyio.run(handoff, entries, self.root, self.vault, True)
        self.assertEqual(inventories.keys(), entries.keys())
        self.assertEqual(filtered_tools("hermes", {"tools": {"include": ["a"]}}, {"a", "b"}), ["b"])
        self.assertEqual(filtered_tools("codex", {"disabled_tools": ["b"]}, {"a", "b"}), ["b"])
        self.assertEqual(filtered_tools("antigravity", {"disabledTools": ["a"]}, {"a", "b"}), ["a"])

    def test_same_path_refresh_preserves_consent_and_ignores_disabled_connection(self):
        from cm1b_install.desktop.connections import connection_id
        client = self.clients["codex"]
        before = Configuration(client).servers["cm1b"]
        vault = client_status(self.desktop, client).vault
        change_integration(self.desktop, client, "refresh_profile", vault)
        self.assertEqual(Configuration(client).servers["cm1b"], {
            **before, "env": {"CM1B_CONNECTION_ID": connection_id(client, vault)}})
        change_integration(self.desktop, client, "disable")
        disabled = client.config.read_bytes()
        with self.assertRaises(ValueError):
            change_integration(self.desktop, client, "refresh_profile", vault)
        self.assertEqual(disabled, client.config.read_bytes())

    def test_last_discovery_is_historical_and_scoped_to_the_current_vault(self):
        from cm1b_install.desktop.connections import connection_id
        from cm1b_install.desktop.diagnostics import last_discovery
        from payload.scripts import review_queue
        client = self.clients["codex"]
        change_integration(self.desktop, client, "connect", self.vault, live_capture="review")
        receipt = self.desktop.state_dir / "connections" / (connection_id(client, self.vault) + ".json")
        previous = {"version": "1.30.1", "at": review_queue.timestamp(), "read_only": False,
                    "capture": "1", "count": 15}
        review_queue.replace_private(receipt, review_queue.encode(previous))
        self.assertIsNone(last_discovery(self.desktop, client, self.other_vault))
        original = receipt.read_bytes()
        self.assertFalse(client_status(self.desktop, client).last_other_version)
        report = diagnose(self.desktop, client, self.vault)
        self.assertNotIn("Reload the client", report)
        self.assertIn("New connections use the saved settings", report)
        self.assertIn("1.30.1", report)
        self.assertEqual(receipt.read_bytes(), original)
        import psutil
        live = psutil.Process()
        previous.update(server_pid=live.pid, server_start=live.create_time())
        review_queue.replace_private(receipt, review_queue.encode(previous))
        self.assertEqual(client_status(self.desktop, client).last_other_version, "1.30.1")
        previous["server_start"] -= 1  # Reused PID.
        review_queue.replace_private(receipt, review_queue.encode(previous))
        self.assertFalse(client_status(self.desktop, client).last_other_version)
        self.assertFalse(client_status(self.desktop, client).active_version)
        previous["server_start"] = live.create_time()
        from tools.release_manifest import project_data
        previous["version"] = project_data(Path(__file__).resolve().parents[1])[1]
        review_queue.replace_private(receipt, review_queue.encode(previous))
        self.assertFalse(client_status(self.desktop, client).last_other_version)
        self.assertEqual(client_status(self.desktop, client).active_version, previous["version"])
        # A short-lived current probe cannot hide an older session which is still running.
        review_queue.replace_private(receipt, review_queue.encode(dict(previous, version="1.32.2", secret="omit")))
        review_queue.record_discovery(receipt, dict(previous, server_pid=0))
        self.assertNotIn(b"secret", receipt.read_bytes())
        self.assertEqual(client_status(self.desktop, client).last_other_version, "1.32.2")
        self.assertEqual(last_discovery(self.desktop, client, self.vault)[1], previous["version"])
        stale = json.loads(receipt.read_bytes())
        stale["peers"][0]["server_start"] -= 1
        review_queue.replace_private(receipt, review_queue.encode(stale))
        self.assertFalse(client_status(self.desktop, client).last_other_version)
        review_queue.replace_private(receipt, b"[]")
        self.assertIsNone(last_discovery(self.desktop, client, self.vault))

    def test_codex_name_update_scope_conflicts_and_quoted_tables(self):
        client = self.clients["codex"]
        original = client.config.read_bytes()
        self.assertTrue(client_status(self.desktop, client).name_update)
        disabled = original + b"\nenabled = false\n"
        client.config.write_bytes(disabled)
        self.assertFalse(client_status(self.desktop, client).name_update)
        self.assertEqual(client.config.read_bytes(), disabled)
        conflict = original + b'\n[mcp_servers.CM1B]\ncommand = "unrelated"\n'
        client.config.write_bytes(conflict)
        self.assertEqual(client_status(self.desktop, client).state, "Check settings")
        with self.assertRaises(ValueError):
            change_integration(self.desktop, client, "codex_name", self.desktop.sandbox / "Personal Vault")
        self.assertEqual(client.config.read_bytes(), conflict)
        quoted = original.replace(b".cm1b]", b'."cm1b"]') + (
            b"\n[mcp_servers.'cm1b'.env] # cm1b stays\nEXAMPLE = 'cm1b'\n")
        client.config.write_bytes(quoted)
        status = change_integration(self.desktop, client, "codex_name", self.desktop.sandbox / "Personal Vault")
        self.assertFalse(status.name_update)
        self.assertEqual(client.config.read_bytes(), quoted.replace(b'."cm1b"', b'."CM1B"')
                         .replace(b".'cm1b'", b".'CM1B'"))
        self.assertTrue(any(file.read_bytes() == quoted for file in client.config.parent.glob("config.toml.*.bak")))

    def test_branded_codex_entry_preserves_restrictions_and_limits_read_only_tools(self):
        client = self.clients["codex"]
        change_integration(self.desktop, client, "connect", self.vault, live_capture=True)
        with client.config.open("a", encoding="utf8") as f:
            f.write('\n# independent settings\n[mcp_servers.cm1b.tools.obsidian_capture]\napproval_mode = "ask"\n')
        before = Configuration(client).servers["cm1b"]
        change_integration(self.desktop, client, "codex_name", self.vault)
        self.assertEqual(Configuration(client).servers, {"CM1B": before})
        self.assertIn("# independent settings", client.config.read_text(encoding="utf8"))
        status = change_integration(self.desktop, client, "read_only", self.vault)
        self.assertTrue(status.read_only)
        self.assertIn("9 tools", diagnose(self.desktop, client, self.vault))
        with self.assertRaises(ValueError):
            change_integration(self.desktop, client, "capture", self.vault, live_capture=True)
        change_integration(self.desktop, client, "read_write", self.vault)
        self.assertEqual(Configuration(client).servers["CM1B"]["env"]["OBSIDIAN_LIVE_CAPTURE"], "0")

    def test_comments_survive_openclaw_and_opencode_updates(self):
        for kind, text in [
            ("openclaw", "{ // keep\n  theme: 'blue', mcp: {servers: {},},\n}"),
            ("opencode", '{ // keep\n "theme": "blue", "mcp": {"servers": {},},\n}'),
        ]:
            with self.subTest(client=kind):
                client = self.clients[kind]
                client.config.parent.mkdir(parents=True, exist_ok=True)
                client.config.write_text(text, encoding="utf8")
                change_integration(self.desktop, client, "install", self.vault)
                change_integration(self.desktop, client, "disable")
                if kind == "openclaw":
                    self.assertFalse(Configuration(client).servers["cm1b"]["enabled"])
                change_integration(self.desktop, client, "enable", self.vault)
                self.assertIn("// keep", client.config.read_text(encoding="utf8"))
                self.assertEqual(Configuration(client).value["theme"], "blue")

    def test_custom_homes_on_each_platform(self):
        home = self.desktop.home
        profile = home / "CLAUDE_CONFIG_DIR"
        profile.mkdir()
        (profile / ".claude.json").write_text("{}", encoding="utf8")
        for platform in ("win32", "darwin", "linux"):
            with self.subTest(platform=platform):
                env = {key: str(home / key) for key in ("CODEX_HOME", "HERMES_HOME", "CLAUDE_CONFIG_DIR",
                                                        "XDG_CONFIG_HOME", "DSH_HOME", "OPENCLAW_HOME")}
                def profiles():
                    desktop = replace(self.desktop, platform=platform, env=env)
                    return {c.kind: c.config for c in find_clients(desktop)}
                paths = profiles()
                self.assertEqual(paths["codex"], home / "CODEX_HOME/config.toml")
                self.assertEqual(paths["claude-code"], home / "CLAUDE_CONFIG_DIR/.claude.json")
                self.assertEqual(paths["hermes"], home / "HERMES_HOME/config.yaml")
                self.assertEqual(paths["opencode"], home / "XDG_CONFIG_HOME/opencode/opencode.json")
                self.assertEqual(paths["deepseek"], home / "DSH_HOME/profiles/desktop/cordis.patch.yml")
                self.assertEqual(paths["openclaw"], home / "OPENCLAW_HOME/.openclaw/openclaw.json")
                env["OPENCLAW_STATE_DIR"] = str(home / "state")
                self.assertEqual(profiles()["openclaw"], home / "state/openclaw.json")
                env["OPENCLAW_CONFIG_PATH"] = str(home / "chosen.json")
                self.assertEqual(profiles()["openclaw"], home / "chosen.json")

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
            "openclaw": b'{\n  "theme": "system", "mcp": {"servers": {"other": {"command":"example","args":[]}}}}\n',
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
        for kind in ("codex", "claude-code", "hermes", "antigravity", "opencode", "deepseek", "openclaw"):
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

    def test_vault_selection_and_install_reject_unsafe_targets_before_writing(self):
        from cm1b_install.desktop.connections import validate_vault
        client = self.clients["codex"]
        before = client.config.read_bytes()
        self.desktop.state_dir.mkdir(parents=True, exist_ok=True)
        for wrong in (self.vault / ".obsidian", self.desktop.state_dir, self.desktop.sandbox):
            with self.subTest(target=wrong), self.assertRaises(ValueError):
                validate_vault(self.desktop, wrong)
        collision = self.vault / "Inbox"
        collision.write_bytes(b"private")
        with self.assertRaisesRegex(ValueError, "already a file"):
            change_integration(self.desktop, client, "connect", self.vault)
        self.assertEqual(client.config.read_bytes(), before)
        self.assertEqual(collision.read_bytes(), b"private")
        self.assertFalse((self.vault / "wiki").exists())

    def test_package_move_preserves_client_policies_and_vault(self):
        from cm1b_install.desktop import connections
        previous = self.desktop.sandbox / "previous/payload/mcp"
        previous.mkdir(parents=True)
        for name in ("server.py", "vault_ops.py", "write_history.py"):
            (previous / name).touch()
        self.clients["claude-desktop"] = Client(
            "claude-desktop", "Claude", "Desktop app", self.desktop.roaming / "Claude/config.json", True)
        note = self.vault / "Existing.md"
        note.write_bytes(b"# Keep me\r\n")
        for kind, client in self.clients.items():
            with self.subTest(kind=kind), patch(
                    "setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
                with patch.object(connections, "SERVER", previous / "server.py"):
                    change_integration(self.desktop, client, "connect", self.vault, live_capture="review")
                    if kind == "codex":
                        change_integration(self.desktop, client, "read_only", self.vault)
                config = Configuration(client)
                name, old = connections.locate_connection(client, config, None)
                before = client.config.read_bytes()
                self.assertTrue(client_status(self.desktop, client).upgrade_available)
                status = change_integration(self.desktop, client, "upgrade", self.vault)
                self.assertFalse(status.upgrade_available)
                self.assertEqual((status.vault, status.state), (self.vault, "Connected"))
                current_name, new = connections.locate_connection(client, Configuration(client), None)
                self.assertEqual(name, current_name)
                self.assertEqual(new.entry["env"], old.entry["env"])
                self.assertEqual(new.script, connections.SERVER)
                self.assertIn(before, [f.read_bytes() for f in client.config.parent.glob(client.config.name + ".*.bak")])
                self.assertEqual(note.read_bytes(), b"# Keep me\r\n")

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

    def test_new_desktop_hermes_connection_follows_package_in_place(self):
        from cm1b_install.desktop.connections import SERVER, locate_connection

        client = self.clients["hermes"]
        client.config.write_text("model: example\n", encoding="utf-8")
        status = change_integration(self.desktop, client, "install", self.vault)
        self.assertEqual(status.state, "Connected")
        _, entry = locate_connection(client, Configuration(client), None)
        self.assertEqual(entry.script, SERVER)
        self.assertFalse(payload_mapping(client.config.parent)[0][1].exists())
        original = client.config.read_bytes()
        status = client_status(self.desktop, client)
        self.assertFalse(status.upgrade_available or status.profile_update)
        self.assertEqual(client.config.read_bytes(), original)

    def test_hermes_in_place_update_finds_a_missing_helper_and_preserves_profile(self):
        client = self.clients["hermes"]
        home = client.config.parent
        client.config.write_text("# Keep settings\nmodel: example\n", encoding="utf-8")
        changes, backup = plan_files(home, self.vault, sys.executable, upgrade=False, skip_soul=True)
        apply_install(home, [backup], changes, None, set(), [], None)
        before = client.config.read_bytes()
        self.assertFalse(client_status(self.desktop, client).upgrade_available)
        source, helper = next(pair for pair in payload_mapping(home) if pair[0].name == "project_bindings.py")
        helper.unlink()
        status = client_status(self.desktop, client)
        self.assertTrue(status.profile_update and status.upgrade_available)
        self.assertFalse(helper.exists())
        self.assertEqual(client.config.read_bytes(), before)
        updated = change_integration(self.desktop, client, "upgrade", self.vault)
        self.assertFalse(updated.upgrade_available or updated.profile_update)
        self.assertEqual(updated.vault, self.vault)
        self.assertEqual(helper.read_bytes(), source.read_bytes())
        self.assertEqual(client.config.read_bytes(), before)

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

    def test_live_capture_instructions_managed_across_all_supported_clients(self):
        hermes_soul = (self.desktop.local_data / "hermes/SOUL.md" if sys.platform == "win32"
                       else self.desktop.home / ".hermes/SOUL.md")
        expected_paths = {
            "codex": self.desktop.home / ".codex/AGENTS.md",
            "claude-code": self.desktop.home / ".claude/CLAUDE.md",
            "hermes": hermes_soul,
            "antigravity": self.desktop.home / ".gemini/config/GEMINI.md",
            "opencode": self.desktop.home / ".config/opencode/AGENTS.md",
            "deepseek": self.desktop.home / ".dsh/AGENTS.md",
            "openclaw": self.desktop.home / ".openclaw/AGENTS.md",
        }
        for kind, expected_path in expected_paths.items():
            client = self.clients[kind]
            self.assertEqual(instruction_file(self.desktop, client), expected_path)
            with self.subTest(kind=kind), patch(
                    "setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
                if kind in ("codex", "hermes"):
                    client.config.write_text("model: example\n" if kind == "hermes" else "# New profile\n",
                                             encoding="utf-8")
                # Installing with live_capture=False does not create an instruction file.
                change_integration(self.desktop, client, "install", self.vault, live_capture=False)
                self.assertFalse(expected_path.exists())

                # Enabling automatic capture creates the English marker-bounded block.
                change_integration(self.desktop, client, "capture", self.vault, live_capture=True)
                content = expected_path.read_text(encoding="utf-8")
                self.assertIn(CAPTURE_BEGIN, content)
                self.assertIn(CAPTURE_END, content)
                self.assertIn(AUTOMATIC_RULE, content)
                first_bytes = expected_path.read_bytes()

                # Repeating the same mode is idempotent and creates no extra backups.
                change_integration(self.desktop, client, "capture", self.vault, live_capture=True)
                self.assertEqual(expected_path.read_bytes(), first_bytes)
                self.assertEqual(list(expected_path.parent.glob(expected_path.name + ".*.bak")), [])

                # Switching to economical updates only the managed block.
                change_integration(self.desktop, client, "capture", self.vault, live_capture="economical")
                econ = expected_path.read_text(encoding="utf-8")
                self.assertIn(ECONOMICAL_RULE, econ)
                self.assertNotIn(AUTOMATIC_RULE, econ)
                self.assertEqual(len(list(expected_path.parent.glob(expected_path.name + ".*.bak"))), 1)

                # Disabling removes the managed block; re-enabling restores it.
                change_integration(self.desktop, client, "disable")
                self.assertNotIn(CAPTURE_BEGIN, expected_path.read_text(encoding="utf-8"))
                change_integration(self.desktop, client, "enable", self.vault)
                self.assertIn(ECONOMICAL_RULE, expected_path.read_text(encoding="utf-8"))

                # Switching to Manual or switching vaults without capture removes the managed block.
                change_integration(self.desktop, client, "capture", self.vault, live_capture=False)
                self.assertEqual(expected_path.read_text(encoding="utf-8"), "")
                change_integration(self.desktop, client, "capture", self.vault, live_capture=True)
                self.assertIn(AUTOMATIC_RULE, expected_path.read_text(encoding="utf-8"))
                change_integration(self.desktop, client, "connect", self.other_vault)
                self.assertEqual(expected_path.read_text(encoding="utf-8"), "")

        # Claude Desktop has no local instruction file.
        desktop_claude = Client(
            "claude-desktop", "Claude", "Desktop app",
            self.desktop.roaming / "Claude/claude_desktop_config.json", True,
        )
        self.assertIsNone(instruction_file(self.desktop, desktop_claude))
        # Antigravity Legacy IDE maps to ~/.gemini/GEMINI.md and custom CLAUDE_CONFIG_DIR maps inside it.
        legacy_agy = Client(
            "antigravity", "Antigravity", "Legacy IDE settings",
            self.desktop.home / ".gemini/antigravity/mcp_config.json", True,
        )
        self.assertEqual(instruction_file(self.desktop, legacy_agy), self.desktop.home / ".gemini/GEMINI.md")
        custom_claude_dir = self.desktop.sandbox / "claude-custom"
        custom_desktop = replace(self.desktop, env={"CLAUDE_CONFIG_DIR": str(custom_claude_dir)})
        custom_claude = Client("claude-code", "Claude Code", "All projects",
                               custom_claude_dir / ".claude.json", True)
        self.assertEqual(instruction_file(custom_desktop, custom_claude), custom_claude_dir / "CLAUDE.md")

    def test_live_capture_instructions_preserve_user_content_bom_crlf_and_fail_closed(self):
        # Preserve surrounding text, CRLF line endings, and UTF-8 BOM across add/update/remove.
        original = b"\xef\xbb\xbf# Custom rules\r\n\r\nKeep user guidance intact.\r\n"
        added = sync_instruction_bytes(original, "1", "AGENTS.md")
        self.assertTrue(added.startswith(b"\xef\xbb\xbf# Custom rules\r\n\r\nKeep user guidance intact.\r\n\r\n"))
        self.assertNotIn(b"\n", added.replace(b"\r\n", b""))
        self.assertIn(AUTOMATIC_RULE.replace("\n", "\r\n").encode("utf-8"), added)
        removed = sync_instruction_bytes(added, "0", "AGENTS.md")
        self.assertEqual(removed, original)

        # Preserve content both before and after an embedded block.
        middle = (
            b"# Header\r\n\r\n"
            + (f"{CAPTURE_BEGIN}\r\nold\r\n{CAPTURE_END}").encode("utf-8")
            + b"\r\n\r\n# Footer\r\n"
        )
        updated = sync_instruction_bytes(middle, "economical", "AGENTS.md")
        self.assertTrue(updated.startswith(b"# Header\r\n\r\n" + CAPTURE_BEGIN.encode("utf-8")))
        self.assertTrue(updated.endswith(CAPTURE_END.encode("utf-8") + b"\r\n\r\n# Footer\r\n"))
        self.assertEqual(sync_instruction_bytes(updated, "0", "AGENTS.md"), b"# Header\r\n\r\n# Footer\r\n")

        # Malformed markers, NUL bytes, or invalid UTF-8 fail closed before modifying client config.
        client = self.clients["opencode"]
        rule = instruction_file(self.desktop, client)
        rule.parent.mkdir(parents=True, exist_ok=True)
        original_config = b'{"theme":"system"}\n'
        client.config.write_bytes(original_config)
        for bad in (
            CAPTURE_BEGIN.encode("utf-8") + b"\nmissing end\n",
            f"{CAPTURE_END}\n{CAPTURE_BEGIN}\n".encode("utf-8"),
            b"binary\x00data",
            b"\xff\xfeinvalid",
        ):
            with self.subTest(bad=bad[:16]):
                rule.write_bytes(bad)
                with patch("setup.command_output", return_value=subprocess.CompletedProcess([], 0, "", "")):
                    with self.assertRaises(ValueError):
                        change_integration(self.desktop, client, "install", self.vault, live_capture=True)
                self.assertEqual(client.config.read_bytes(), original_config)
                self.assertEqual(rule.read_bytes(), bad)

        # Verification failure writes neither client config nor instruction file.
        rule.unlink()
        failing = subprocess.CompletedProcess([], 1, "", "Verification failed.")
        with patch("setup.command_output", return_value=failing):
            with self.assertRaisesRegex(RuntimeError, "were not changed"):
                change_integration(self.desktop, client, "install", self.vault, live_capture=True)
        self.assertEqual(client.config.read_bytes(), original_config)
        self.assertFalse(rule.exists())

    def test_hermes_soul_coexists_with_obsidian_brain_and_live_capture_blocks(self):
        client = self.clients["hermes"]
        home = client.config.parent
        soul = home / "SOUL.md"
        client.config.write_text("# Preserve profile\nmodel: example\n", encoding="utf-8")
        soul.write_text("# Custom Persona\n\nKeep my own rules.\n", encoding="utf-8")
        changes, backup = plan_files(home, self.vault, sys.executable, upgrade=False, skip_soul=False)
        apply_install(home, [backup], changes, None, set(), [], None)
        self.assertIn("<!-- BEGIN OBSIDIAN-BRAIN -->", soul.read_text(encoding="utf-8"))

        # Enabling chat capture adds CM1B-LIVE-CAPTURE without disturbing OBSIDIAN-BRAIN or persona.
        change_integration(self.desktop, client, "capture", self.vault, live_capture=True)
        combined = soul.read_text(encoding="utf-8")
        self.assertIn("# Custom Persona", combined)
        self.assertIn("<!-- BEGIN OBSIDIAN-BRAIN -->", combined)
        self.assertIn(CAPTURE_BEGIN, combined)
        self.assertIn(AUTOMATIC_RULE, combined)

        # Updating the managed OBSIDIAN-BRAIN block via setup_cli preserves CM1B-LIVE-CAPTURE.
        self.assertIn(CAPTURE_BEGIN, soul_with_block(combined))
        self.assertIn(AUTOMATIC_RULE, soul_with_block(combined))

        # Upgrading a managed Hermes install with live capture enabled retains both blocks and verifies cleanly.
        server = payload_mapping(home)[0][1]
        server.write_bytes(server.read_bytes() + b"\n# Previous package\n")
        updated = change_integration(self.desktop, client, "upgrade", self.vault)
        self.assertEqual((updated.state, updated.upgrade_available), ("Connected", False))
        after_upgrade = soul.read_text(encoding="utf-8")
        self.assertIn("# Custom Persona", after_upgrade)
        self.assertIn("<!-- BEGIN OBSIDIAN-BRAIN -->", after_upgrade)
        self.assertIn(CAPTURE_BEGIN, after_upgrade)
        self.assertIn(AUTOMATIC_RULE, after_upgrade)
