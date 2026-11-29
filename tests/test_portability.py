"""Exercise native process, path, lock, install and backup behavior."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

import setup
from payload.scripts.osb_platform import file_lock
from try_setup import DemoWorkspace

ROOT = setup.PKG


class PlatformIntegration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="obsidian-platform-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault = self.root / "Example vault \u00e9"
        self.profile = self.root / "Example profile's \u00e9 \u2019 $ #"
        self.profile.mkdir()
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith("OBSIDIAN_")
                    and key not in {"BASH_ENV", "ENV", "HERMES_STATE_DB", "PYTHONPATH"}}
        self.env.update({
            "HOME": str(self.root),
            "USERPROFILE": str(self.root),
            "LOCALAPPDATA": str(self.root / "local"),
            "HERMES_HOME": str(self.root / "unrelated profile"),
            "TEMP": str(self.root),
            "TMP": str(self.root),
            "TMPDIR": str(self.root),
            "PYTHONIOENCODING": "utf-8",
        })

    def run_script(self, name, *args):
        result = subprocess.run([sys.executable, "-B", str(ROOT / name), *map(str, args)],
                                cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8", timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_setup_and_backups_from_an_unrelated_working_directory(self):
        vault_args = ("--vault", self.vault)
        self.run_script("setup.py", *vault_args, "--vault-only")
        self.assertFalse(self.vault.exists())
        self.run_script("setup.py", *vault_args, "--vault-only", "--apply")
        settings = json.loads(self.run_script("setup.py", *vault_args, "--print-mcp-config"))
        entry = settings["mcpServers"]["obsidian"]
        self.assertEqual(Path(entry["command"]), Path(sys.executable))
        self.assertEqual(entry["args"], ["-B", str(ROOT / "payload/mcp/server.py"), "--vault", str(self.vault)])
        self.assertIn("0 failed", self.run_script("verify.py", *vault_args, "--vault-only"))

        config = self.profile / "config.yaml"
        config.write_bytes(b"model: example\n# Keep this setting and comment\n")
        self.assertIn("0 failed", self.run_script(
            "setup.py", *vault_args, "--hermes-home", self.profile, "--apply"))
        self.assertTrue(config.read_bytes().startswith(b"model: example\n# Keep this setting and comment\n"))
        self.assertFalse(Path(self.env["HERMES_HOME"]).exists())

        note = self.vault / "Inbox" / "note \u00e9.md"
        content = "Example content \u00e9\n".encode()
        note.write_bytes(content)
        self.run_script(self.profile / "scripts/vault_backup.py")
        self.run_script("payload/scripts/vault_backup.py", *vault_args, "--verify")
        self.run_script("payload/scripts/vault_drive_backup.py", *vault_args, "--dry-run")
        archives = list(self.root.glob("Backups/auto/vault-*/*.zip"))
        self.assertEqual(len(archives), 1)
        with zipfile.ZipFile(archives[0]) as archive:
            self.assertEqual(archive.read(note.relative_to(self.vault).as_posix()), content)

    def test_quick_start_verifies_the_vault_before_printing_client_settings(self):
        default_profile = Path(self.env["HERMES_HOME"])
        default_profile.mkdir()
        config = default_profile / "config.yaml"
        original = b"model: example\n"
        config.write_bytes(original)

        args = ("--quick-start", "--vault", self.vault)
        preview = self.run_script("setup.py", *args)
        self.assertIn(f"Preview | vault: {self.vault}", preview)
        self.assertNotIn("MCP client settings", preview)
        self.assertFalse(self.vault.exists())

        output = self.run_script("setup.py", *args, "--apply")
        report, settings = output.split("\nMCP client settings\n")
        self.assertIn("0 failed", report)
        self.assertIn("A second MCP process read the note", report)
        self.assertEqual(json.loads(settings), json.loads(
            self.run_script("setup.py", "--vault", self.vault, "--print-mcp-config")))
        self.assertEqual({path.name for path in self.vault.iterdir()}, set(setup.VAULT_DIRS))

        note = self.vault / "Inbox" / "Existing note \u00e9.md"
        content = "Existing note \u00e9.\n".encode()
        note.write_bytes(content)
        repeated = self.run_script("setup.py", *args, "--apply")
        self.assertIn("0 failed", repeated)
        self.assertNotIn("Directory:", repeated)
        self.assertEqual(note.read_bytes(), content)
        self.assertEqual(list(default_profile.iterdir()), [config])
        self.assertEqual(config.read_bytes(), original)

    def test_quick_start_verifies_an_explicit_hermes_profile(self):
        config = self.profile / "config.yaml"
        original = b"model: example\r\n# Keep this comment\r\nmcp_servers: {}\r\n"
        config.write_bytes(original)
        args = ("--quick-start", "--vault", self.vault, "--hermes-home", self.profile)
        preview = self.run_script("setup.py", *args)
        self.assertIn(f"Hermes profile: {self.profile}", preview)
        self.assertFalse(self.vault.exists())
        self.assertEqual(list(self.profile.iterdir()), [config])
        self.assertEqual(config.read_bytes(), original)

        output = self.run_script("setup.py", *args, "--apply")
        self.assertIn("0 failed", output)
        self.assertNotIn("MCP client settings", output)
        self.assertIn(b"# Keep this comment\r\n", config.read_bytes())
        self.assertEqual([path.read_bytes() for path in self.profile.glob("config.yaml.*.bak")], [original])
        self.assertFalse(Path(self.env["HERMES_HOME"]).exists())

    def test_quick_start_loads_core_hermes_tools_without_a_prompt_block(self):
        config = self.profile / "config.yaml"
        original = (
            b"tools:\r\n"
            b"  tool_search:\r\n"
            b"    enabled: auto # Keep Tool Search active\r\n"
            b"    keep:\r\n"
            b"      - user_tool # Keep my tool\r\n"
            b"      - 'mcp__obsidian__obsidian_read*'\r\n"
            b"mcp_servers: {}\r\n"
        )
        config.write_bytes(original)
        args = ("--quick-start", "--vault", self.vault, "--hermes-home", self.profile,
                "--hermes-direct-tools", "--skip-soul")
        self.assertIn("Direct Hermes tools", self.run_script("setup.py", *args, "--dry-run"))
        self.assertEqual(config.read_bytes(), original)
        self.assertFalse(self.vault.exists())

        output = self.run_script("setup.py", *args, "--apply")
        self.assertIn("PASS Hermes Tool Search settings for direct loading", output)
        self.assertIn("Installation verified.", output)
        updated = config.read_bytes()
        search = yaml.safe_load(updated)["tools"]["tool_search"]
        self.assertEqual(search["enabled"], "auto")
        self.assertCountEqual(search["keep"], (
            "user_tool", "mcp__obsidian__obsidian_read*",
            "mcp__obsidian__obsidian_search", "mcp__obsidian__obsidian_save_note",
        ))
        self.assertIn(b"user_tool # Keep my tool\r\n", updated)
        self.assertNotIn(b"\n", updated.replace(b"\r\n", b""))
        self.assertFalse((self.profile / "SOUL.md").exists())
        self.assertFalse((self.profile / "skills/obsidian-brain/SKILL.md").exists())

        self.assertIn("Installation verified.", self.run_script("setup.py", *args, "--apply"))
        self.assertEqual(config.read_bytes(), updated)
        self.assertEqual([path.read_bytes() for path in self.profile.glob("config.yaml.*.bak")], [original])

    def test_desktop_demo_uses_generated_settings_for_a_note_handoff(self):
        untouched_note = self.root / "unrelated note.md"
        untouched_note.write_text("Keep this note.", encoding="utf-8")
        env = {"HERMES_HOME": str(self.profile), "OBSIDIAN_VAULT_PATH": str(self.root),
               "OBSIDIAN_LOG_DIR": str(self.root / "unrelated logs")}
        with patch.dict(os.environ, env):
            for with_hermes in (False, True):
                with self.subTest(with_hermes=with_hermes):
                    sample = self.root / f"Demo {with_hermes}"
                    sample.mkdir()
                    demo = DemoWorkspace(sample)
                    before = demo.config.read_bytes()
                    self.assertIn("Preview complete", demo.setup(with_hermes))
                    self.assertFalse(demo.vault.exists())
                    self.assertEqual(demo.config.read_bytes(), before)
                    self.assertIn("Installation verified.", demo.setup(with_hermes, apply=True))
                    content = "Örnek not, İstanbul'da okunacak bir kitap listesi içeriyor."
                    path, readback = demo.try_note(with_hermes, content)
                    self.assertIn(content, readback)
                    self.assertIn(content, (demo.vault / path).read_text(encoding="utf-8"))
                    with self.assertRaisesRegex(RuntimeError, "Bu metne benzer bir not var"):
                        demo.try_note(with_hermes, content)
                    self.assertEqual(list((demo.vault / "Inbox").iterdir()), [demo.vault / path])
                    if not with_hermes:
                        self.assertEqual(demo.config.read_bytes(), before)
                    self.assertFalse((sample / "default-hermes").exists())
        self.assertEqual(untouched_note.read_text(encoding="utf-8"), "Keep this note.")
        self.assertFalse(any(self.profile.iterdir()))
        self.assertFalse((self.root / "unrelated logs").exists())

    def test_lock_contends_between_real_processes_and_releases(self):
        path = self.root / "lock with spaces"
        snippet = (
            "import sys\n"
            "from pathlib import Path\n"
            "from payload.scripts.osb_platform import file_lock\n"
            "try:\n"
            "    with file_lock(Path(sys.argv[1]), timeout=0.15):\n"
            "        pass\n"
            "except TimeoutError:\n"
            "    sys.exit(3)\n"
        )
        child = [sys.executable, "-B", "-c", snippet, str(path)]
        with file_lock(path):
            busy = subprocess.run(child, cwd=ROOT, env=self.env, capture_output=True, timeout=10)
        self.assertEqual(busy.returncode, 3, busy.stderr)
        ready = subprocess.run(child, cwd=ROOT, env=self.env, capture_output=True, timeout=10)
        self.assertEqual(ready.returncode, 0, ready.stderr)

    def test_maintenance_launchers_preserve_the_explicit_profile_path(self):
        scripts = self.profile / "scripts"
        scripts.mkdir()
        for name in ("session_dedupe.py", "osb_platform.py"):
            shutil.copyfile(ROOT / "payload" / "scripts" / name, scripts / name)
        state = self.profile / "cache" / "obsidian_processed_sessions.json"
        state.parent.mkdir()
        state.write_text('["example-session"]\n', encoding="utf-8")

        prompt = setup.render_prompt(self.profile, sys.executable)
        line = next(line for line in prompt.split("\n") if line.startswith(setup.COMMAND_PREFIX))
        command = json.loads(line.removeprefix(setup.COMMAND_PREFIX))
        args = ["check", "example-session"]
        shell = shutil.which("powershell.exe" if os.name == "nt" else "bash")
        launches = [("argv", [*command["argv"], *args])]
        if shell and os.name == "nt":
            statement = command["powershell"] + " check example-session"
            encoded = base64.b64encode(statement.encode("utf-16-le")).decode("ascii")
            launches.append(("PowerShell", [shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]))
        elif shell:
            launches.append(("Bash", [shell, "-c", command["bash"] + " check example-session"]))

        for name, child in launches:
            with self.subTest(launcher=name):
                result = subprocess.run(child, cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                                        capture_output=True, encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["status"], "SEEN")
