"""Exercise native process, path, lock, install and backup behavior."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock
import zipfile

import yaml

import setup
from payload.scripts.osb_platform import file_lock, vault_write_lock
from payload.skills.scripts import osb_env
from tests.filesystem import TemporaryDirectory

ROOT = setup.PKG


class PlatformIntegration(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="obsidian-platform-")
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

    def test_legacy_environment_file_preserves_assignment_precedence(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            legacy = self.root / ".config" / "obsidian-second-brain" / ".env"
            self.assertEqual(osb_env.env_file(), legacy)
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(
                b"\xef\xbb\xbfOBSIDIAN_VAULT_PATH=first\r\n"
                b"export OBSIDIAN_VAULT_PATH='second=value # literal'\r\n"
                b"# OBSIDIAN_VAULT_PATH=comment\r\n"
            )
            self.assertEqual(osb_env.vault_path(), "second=value # literal")
            with mock.patch.dict(os.environ, {"OBSIDIAN_VAULT_PATH": "  process value  "}):
                self.assertEqual(osb_env.vault_path(), "process value")
            with legacy.open("ab") as config:
                config.write(b"OBSIDIAN_VAULT_PATH=''\r\n")
            self.assertEqual(osb_env.env_value("OBSIDIAN_VAULT_PATH", "fallback"), "fallback")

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
        licenses = self.profile / "skills/obsidian-brain/licenses"
        self.assertEqual((licenses / "cm1b.MIT.txt").read_bytes(), (ROOT / "LICENSE").read_bytes())
        self.assertEqual((licenses / "obsidian-second-brain.MIT.txt").read_bytes(),
                         (ROOT / "licenses/obsidian-second-brain.MIT.txt").read_bytes())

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

    def test_vault_lock_serializes_profiles_and_retains_legacy_coordination(self):
        self.vault.mkdir()
        another_vault = self.root / "Another vault"
        another_vault.mkdir()
        alternate = self.env | {
            name: str(self.root / "Other profile" / name)
            for name in ("HOME", "USERPROFILE", "LOCALAPPDATA")
        }
        snippet = (
            "import sys\n"
            "from pathlib import Path\n"
            "from payload.scripts.osb_platform import file_lock, vault_lock_path, vault_write_lock\n"
            "vault = Path(sys.argv[1])\n"
            "try:\n"
            "    lock = (file_lock(vault_lock_path(vault), timeout=0.12) if sys.argv[2] == 'legacy'\n"
            "            else vault_write_lock(vault, timeout=0.12))\n"
            "    with lock:\n"
            "        pass\n"
            "except TimeoutError:\n"
            "    sys.exit(3)\n"
        )

        def assert_lock(vault, env, expected, protocol="shared"):
            result = subprocess.run([sys.executable, "-B", "-c", snippet, str(vault), protocol],
                                    cwd=ROOT, env=env, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, expected, result.stderr)

        with mock.patch.dict(os.environ, self.env, clear=True):
            with vault_write_lock(self.vault):
                assert_lock(self.vault, alternate, 3)
                assert_lock(self.vault, self.env, 3, "legacy")
                assert_lock(another_vault, alternate, 0)
            assert_lock(self.vault, alternate, 0)
        self.assertEqual(list(self.vault.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows process integrity levels")
    def test_vault_lock_crosses_integrity_levels_for_the_same_account(self):
        import win32api
        import win32con
        import win32security

        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            integrity = win32security.GetTokenInformation(token, win32security.TokenIntegrityLevel)[0]
            if int(win32security.ConvertSidToStringSid(integrity).rsplit("-", 1)[-1]) < 12288:
                self.skipTest("A high-integrity parent is required to test a restricted child")
            account = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        finally:
            token.Close()
        # Runner temp folders can grant access through the Administrators group alone.
        # Use a fixture owned by this test account that both of its tokens can write.
        account_sid = win32security.ConvertSidToStringSid(account)
        descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"D:P(A;OICI;FA;;;{account_sid})S:(ML;OICI;NW;;;ME)", 1
        )
        win32security.SetNamedSecurityInfo(
            str(self.root), win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION
            | win32security.LABEL_SECURITY_INFORMATION,
            None, None, descriptor.GetSecurityDescriptorDacl(), descriptor.GetSecurityDescriptorSacl(),
        )
        self.vault.mkdir()
        ready = self.root / "ready"
        release = self.root / "release"
        # Start normally so Windows can initialize the process on the runner's desktop.
        # The child restricts its own thread before making any lock calls.
        snippet = """
from pathlib import Path
import sys
import time
import win32api
import win32con
import win32security as security
from payload.scripts.osb_platform import vault_write_lock
vault, ready, release = map(Path, sys.argv[1:])
rights = win32con.TOKEN_QUERY | win32con.TOKEN_DUPLICATE | win32con.TOKEN_ADJUST_DEFAULT
token = security.OpenProcessToken(win32api.GetCurrentProcess(), rights)
admin = security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid, None)
limited = security.CreateRestrictedToken(token, security.DISABLE_MAX_PRIVILEGE, [(admin, 0)], [], [])
medium = security.ConvertStringSidToSid("S-1-16-8192")
security.SetTokenInformation(limited, security.TokenIntegrityLevel, (medium, 0x20))
security.ImpersonateLoggedOnUser(limited)
try:
    effective = security.OpenThreadToken(win32api.GetCurrentThread(), win32con.TOKEN_QUERY, True)
    assert security.GetTokenInformation(effective, security.TokenIntegrityLevel)[0] == medium
    assert not security.CheckTokenMembership(None, admin)
    with vault_write_lock(vault, timeout=0.25):
        ready.touch()
        deadline = time.monotonic() + 10
        while not release.exists():
            if time.monotonic() >= deadline:
                sys.exit(4)
            time.sleep(0.01)
except TimeoutError:
    sys.exit(3)
finally:
    security.RevertToSelf()
    limited.Close()
    token.Close()
"""
        command = [sys.executable, "-B", "-c", snippet, str(self.vault), str(ready), str(release)]
        alternate = self.env | {"LOCALAPPDATA": str(self.root / "Other profile")}
        with mock.patch.dict(os.environ, self.env, clear=True):
            with vault_write_lock(self.vault):
                busy = subprocess.run(command, cwd=ROOT, env=alternate, capture_output=True, timeout=15)
                self.assertEqual(busy.returncode, 3, busy.stderr)
                self.assertFalse(ready.exists())
            with subprocess.Popen(command, cwd=ROOT, env=alternate, stderr=subprocess.PIPE) as process:
                try:
                    deadline = time.monotonic() + 10
                    while not ready.exists():
                        if process.poll() is not None:
                            self.fail(process.stderr.read().decode("utf-8", errors="replace"))
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.01)
                    with self.assertRaises(TimeoutError), vault_write_lock(self.vault, timeout=0.25):
                        pass
                finally:
                    release.touch()
                _, error = process.communicate(timeout=15)
                self.assertEqual(process.returncode, 0, error)
        self.assertEqual(list(self.vault.iterdir()), [])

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
