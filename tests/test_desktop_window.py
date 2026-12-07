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
            self.invoke(self.app.github_button, "GitHub")
        browser.assert_called_once_with("https://github.com/canyrtcn")

        with patch("cm1b_install.desktop.window.webbrowser.open_new_tab", return_value=False):
            self.invoke(self.app.github_button, "GitHub")
        self.assertIn("Could not open GitHub", self.app.feedback.get())

    def test_styled_vault_picker_opens_the_native_choices(self):
        root, picker = self.window, self.app.vault_picker
        root.deiconify()
        self.wait()
        y = picker.winfo_height() // 2
        x = next(x for x in range(picker.winfo_width() - 1, -1, -1)
                 if picker.identify(x, y).endswith(".downarrow"))
        picker.event_generate("<ButtonPress-1>", x=x, y=y)
        root.update()
        popup = root.tk.call("ttk::combobox::PopdownWindow", picker._w)
        try:
            self.assertTrue(root.tk.getboolean(root.tk.call("winfo", "ismapped", popup)))
        finally:
            root.tk.call("ttk::combobox::Unpost", picker._w)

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

    def test_review_tab_approves_then_saves_in_disposable_vault(self):
        from cm1b_install.review import Review

        service = Review(self.personal, root=self.desktop.state_dir)
        service.queue.add("Fixture release note", "Verify the portable setup before tagging.", {"kind": "local"})
        app, panel = self.app, self.app.review
        self.invoke(app.navigation[panel], "Pending Notes")
        self.assertTrue(app.navigation[panel].instate(["selected"]))
        panel.refresh(force=True)
        self.wait()
        self.assertIn("1 to review", panel.missing.get())
        self.assertEqual(app.navigation[panel].cget("text"), "Pending Notes (1)")
        self.assertEqual(panel.preview_button.cget("style"), "Primary.TButton")
        self.assertFalse(panel.approve_button.instate(["!disabled"]))
        self.assertIn("portable setup", panel.body.get("1.0", "end"))
        self.invoke(panel.preview_button, "Preview")
        original_path = panel.path.get()
        panel.path.set("Alternate.md")
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertIsNone(panel.plan)
        panel.path.set(original_path)
        self.invoke(panel.preview_button, "Preview")
        self.assertEqual(panel.approve_button.cget("style"), "Primary.TButton")
        self.assertTrue(panel.approve_button.instate(["!disabled"]))
        self.invoke(panel.approve_button, "Approve")
        self.assertIn("1 approved", panel.missing.get())
        target = self.personal / panel.path.get()
        self.assertFalse(target.exists())
        self.assertEqual(panel.save_button.cget("style"), "Primary.TButton")
        self.invoke(panel.save_button, "Save")
        self.assertIn("1 saved", panel.missing.get())
        self.assertIn("portable setup", target.read_text(encoding="utf-8"))
        self.select_vault(self.project)
        self.wait()
        self.assertEqual(panel.list.get_children(), ())
        self.assertNotIn("portable setup", panel.body.get("1.0", "end"))

    def test_native_window_states_and_responsive_review_layout(self):
        root = self.window
        root.deiconify()

        def settled(check):
            deadline = time.monotonic() + 8
            while True:
                root.update()
                if check():
                    break
                self.assertLess(time.monotonic(), deadline, (root.state(), root.wm_geometry()))
                time.sleep(0.02)

        settled(root.winfo_ismapped)
        self.assertFalse(root.overrideredirect())
        self.assertTrue(root.title().endswith("Sandbox preview"))
        self.app.open_view(self.app.review)
        self.wait()
        panel = self.app.review

        def assert_actions_inside():
            detail_bottom = panel.detail.winfo_rooty() + panel.detail.winfo_height()
            button_bottom = panel.save_button.winfo_rooty() + panel.save_button.winfo_height()
            self.assertTrue(panel.save_button.winfo_ismapped())
            self.assertLessEqual(button_bottom, detail_bottom)
            button_right = panel.save_button.winfo_rootx() + panel.save_button.winfo_width()
            self.assertLessEqual(button_right, panel.detail.winfo_rootx() + panel.detail.winfo_width())
            self.assertGreater(panel.body.winfo_height(), self.app.px(74))

        root.geometry(f"{self.app.px(715)}x{self.app.px(632)}")
        settled(lambda: self.app.compact is True and panel.stacked is False)
        assert_actions_inside()
        self.assertEqual(int(self.app.navigation[panel].grid_info()["row"]), 0)
        root.geometry(f"{self.app.px(715)}x{self.app.px(830)}")
        settled(lambda: panel.stacked is True)
        assert_actions_inside()
        root.geometry(f"{self.app.px(980)}x{self.app.px(690)}")
        settled(lambda: self.app.compact is False and panel.stacked is False)
        assert_actions_inside()
        self.assertEqual(int(self.app.navigation[panel].grid_info()["column"]), 0)
        panel.body.focus_force()
        root.update()
        panel.body.event_generate("<Control-KeyPress-Tab>")
        settled(lambda: self.app.navigation[self.app.integrations].instate(["selected"]))
        root.event_generate("<Control-KeyPress-Tab>")
        settled(lambda: self.app.navigation[panel].instate(["selected"]))

        x11 = root.tk.call("tk", "windowingsystem") == "x11"
        if x11:
            root.attributes("-zoomed", True)
            settled(lambda: bool(root.attributes("-zoomed")))
            root.attributes("-zoomed", False)
            settled(lambda: not root.attributes("-zoomed"))
        else:
            root.state("zoomed")
            settled(lambda: root.state() == "zoomed")
            root.state("normal")
            settled(lambda: root.state() == "normal")
        root.iconify()
        settled(lambda: root.state() == "iconic")
        root.deiconify()
        settled(root.winfo_ismapped)
        self.app.fullscreen_button.invoke()
        settled(lambda: bool(root.attributes("-fullscreen")))
        self.assertEqual(self.app.fullscreen_button.cget("text"), "Exit full screen")
        self.assertTrue(self.app.review.body.winfo_ismapped())
        self.app.exit_fullscreen()
        settled(lambda: not root.attributes("-fullscreen"))
        self.assertEqual(self.app.fullscreen_button.cget("text"), "Full screen")
        self.assertEqual(self.callback_errors, [])
