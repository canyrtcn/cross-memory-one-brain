"""Drive the desktop widgets against disposable app settings and Obsidian vaults."""
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch

from cm1b_install.desktop.app import sandbox_desktop
from cm1b_install.desktop.connections import Configuration
from tests.filesystem import TemporaryDirectory


class DesktopWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter as tk
        except ImportError as error:
            self.skipTest(f"Tk is unavailable: {error}")
        try:
            self.window = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"No Tk display: {error}")
        self.window.withdraw()
        self.addCleanup(self.window.destroy)
        self.callback_errors = []
        self.window.report_callback_exception = lambda _, error, __: self.callback_errors.append(error)
        temporary = TemporaryDirectory(prefix="cm1b-ui-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        from cm1b_install.desktop.window import IntegrationWindow

        self.desktop = sandbox_desktop(self.directory / "sandbox")
        self.app = IntegrationWindow(self.window, self.desktop)
        self.addCleanup(self.app.worker.shutdown)
        self.personal = self.desktop.sandbox / "Personal Vault"
        self.project = self.desktop.sandbox / "Project Notes"
        self.wait()

    def wait(self):
        deadline = time.monotonic() + 45
        while self.app.busy:
            self.window.update()
            self.assertLess(time.monotonic(), deadline, self.app.feedback.get())
            time.sleep(0.01)
        self.window.update()
        self.assertEqual(self.callback_errors, [])

    def select_app(self, kind):
        item, client = next((item, client) for item, (client, _) in self.app.rows.items() if client.kind == kind)
        self.app.apps.selection_set(item)
        self.app.apps.focus(item)
        self.window.update()
        return client

    def select_vault(self, path):
        self.app.vault_picker.current(self.app.vaults.index(path))
        self.app.vault_picker.event_generate("<<ComboboxSelected>>")
        self.window.update()
        self.assertEqual(self.app.vault, path)

    def invoke(self, button, label):
        self.assertEqual(button.winfo_manager(), "grid")
        self.assertEqual(button.cget("text"), label)
        button.invoke()
        self.wait()

    def test_github_profile_opens_in_browser(self):
        self.assertTrue(self.app.github_button.cget("image"))
        with patch("cm1b_install.desktop.window.webbrowser.open_new_tab", return_value=True) as browser:
            self.invoke(self.app.github_button, "GitHub · @canyrtcn")
        browser.assert_called_once_with("https://github.com/canyrtcn")

        with patch("cm1b_install.desktop.window.webbrowser.open_new_tab", return_value=False):
            self.invoke(self.app.github_button, "GitHub · @canyrtcn")
        self.assertIn("Could not open a browser", self.app.feedback.get())

    def test_install_switch_disable_and_enable_from_inspector(self):
        client = self.select_app("claude-code")
        client.config.write_text('{"theme": "system"}', encoding="utf-8")
        self.assertEqual(self.app.app_state.get(), "Ready to install")
        self.assertIn("Personal Vault", self.app.hint.get())
        self.invoke(self.app.primary, "Install connection")
        self.assertEqual(self.app.app_state.get(), "Connected")
        self.assertEqual(self.app.linked_vault_path.get(), str(self.personal))
        self.select_vault(self.project)
        self.invoke(self.app.primary, "Switch vault")
        self.assertEqual(self.app.linked_vault_path.get(), str(self.project))
        self.invoke(self.app.disable, "Disable")
        self.assertEqual(self.app.app_state.get(), "Disabled")
        self.assertNotIn("cm1b", Configuration(client).servers)
        self.invoke(self.app.primary, "Enable")
        self.assertEqual(self.app.app_state.get(), "Connected")
        self.assertEqual(Configuration(client).value["theme"], "system")
        self.invoke(self.app.refresh_button, "Refresh apps")
        self.assertEqual(self.app.selected()[1], client)
        self.assertEqual(self.app.vault, self.project)

    def test_disabled_and_missing_vault_prompts_for_an_existing_target(self):
        self.select_app("hermes")
        (self.personal / ".obsidian").rmdir()
        self.personal.rmdir()
        self.invoke(self.app.refresh_button, "Refresh apps")
        self.assertEqual(self.app.vault, self.project)
        self.assertEqual(self.app.app_state.get(), "Disabled")
        self.assertEqual(self.app.primary.cget("text"), "Connect to target")
        self.invoke(self.app.primary, "Connect to target")
        self.assertEqual(self.app.app_state.get(), "Connected")
        self.assertEqual(self.app.linked_vault_path.get(), str(self.project))

    def test_browse_cancel_invalid_and_duplicate_names(self):
        outside = self.directory / "outside"
        outside.mkdir()
        for directory in ("", str(outside)):
            with patch("cm1b_install.desktop.window.filedialog.askdirectory", return_value=directory):
                self.invoke(self.app.browse_button, "Choose folder…")
            self.assertEqual(self.app.vault, self.personal)
        self.assertIn("inside the CM1B sandbox", self.app.feedback.get())
        other = self.desktop.sandbox / "another" / self.personal.name
        other.mkdir(parents=True)
        with patch("cm1b_install.desktop.window.filedialog.askdirectory", return_value=str(other)):
            self.invoke(self.app.browse_button, "Choose folder…")
        self.assertIn(str(other), self.app.vault_picker.cget("values"))
        self.assertIn(str(self.personal), self.app.vault_picker.cget("values"))
        self.assertEqual(self.app.vault, other)

    def test_failed_verification_can_be_retried_and_corrupt_settings_are_explained(self):
        client = self.select_app("claude-code")
        original = b'{"theme":"system"}'
        client.config.write_bytes(original)
        failure = subprocess.CompletedProcess([], 1, "", "Verification failed.")
        with patch("setup.command_output", return_value=failure):
            self.invoke(self.app.primary, "Install connection")
        self.assertIn("were not changed", self.app.feedback.get())
        self.assertEqual(client.config.read_bytes(), original)
        self.assertEqual(list(self.personal.iterdir()), [self.personal / ".obsidian"])
        self.invoke(self.app.primary, "Install connection")
        self.assertEqual(self.app.app_state.get(), "Connected")

        client.config.write_text("{broken", encoding="utf-8")
        self.invoke(self.app.refresh_button, "Refresh apps")
        self.assertEqual(self.app.app_state.get(), "Check settings")
        self.assertIn("Check the format", self.app.hint.get())
        self.assertEqual(self.app.config_path.get(), str(client.config))
        self.assertEqual(self.app.primary.winfo_manager(), "")
        self.assertEqual(self.app.disable.winfo_manager(), "")
