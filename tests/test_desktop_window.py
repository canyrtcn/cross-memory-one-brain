"""Drive the desktop widgets against disposable app settings and Obsidian vaults."""
from dataclasses import replace
from pathlib import Path
import subprocess
from threading import Event
import time
import unittest
from unittest.mock import patch

from cm1b_install.desktop.app import sandbox_desktop
from cm1b_install.desktop.clients import find_clients
from cm1b_install.desktop.connections import Configuration, connection_id
from tests.filesystem import TemporaryDirectory


class UpdateHandoffTests(unittest.TestCase):
    def test_branded_handoff_can_be_deferred_without_switching(self):
        from cm1b_install.desktop.app import UpdateHandoff
        from cm1b_install.desktop.localization import save_language
        from cm1b_install.desktop.updates import ROOT, project_data
        try:
            import tkinter as tk
        except ImportError as error:
            self.skipTest(str(error))
        with TemporaryDirectory() as directory:
            desktop = sandbox_desktop(Path(directory) / "sandbox")
            for language in ("tr", "en"):
                try:
                    root = tk.Tk()
                except tk.TclError as error:
                    self.skipTest(str(error))
                self.addCleanup(root.destroy)
                root.withdraw()
                save_language(desktop.state_dir, language)
                card = UpdateHandoff(root, desktop)
                with patch.object(root, "iconphoto", wraps=root.iconphoto) as icon:
                    self.assertTrue(card.wait())
                    root.update()
                    root.after_idle(card.defer.invoke)
                    self.assertFalse(card.wait())
                    icon.assert_called()
                self.assertIn("CM1B", root.title())
                self.assertIn(project_data(ROOT)[1], root.title())
                self.assertGreater(card.logo.width(), 0)
                self.assertGreaterEqual(card.defer.winfo_width(), card.defer.winfo_reqwidth())
                card.finish()
                self.assertEqual(root.state(), "withdrawn")
                self.doCleanups()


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
        self.addCleanup(lambda: self.window.destroy())
        self.callback_errors = []
        self.window.report_callback_exception = lambda _, error, __: self.callback_errors.append(error)
        temporary = TemporaryDirectory(prefix="cm1b-ui-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        from cm1b_install.desktop.window import IntegrationWindow

        self.desktop = sandbox_desktop(self.directory / "sandbox")
        # The integration fixture deliberately starts with a legacy Codex key.
        # Most window tests exercise a current, already configured installation.
        codex = next(c for c in find_clients(self.desktop) if c.kind == "codex")
        config = Configuration(codex)
        key = connection_id(codex, self.desktop.sandbox / "Personal Vault")
        codex.config.write_bytes(config.codex_display_name({
            **config.servers["cm1b"], "env": {"CM1B_CONNECTION_ID": key},
        }))
        self.app = IntegrationWindow(self.window, self.desktop)
        self.addCleanup(self.app.worker.shutdown)
        self.personal = self.desktop.sandbox / "Personal Vault"
        self.project = self.desktop.sandbox / "Project Notes"
        self.wait()

    def wait(self):
        deadline = time.monotonic() + 45
        while self.app.busy or (self.app.active_view is self.app.review
                                and (self.app.review.polling or self.app.review.read_cancel is not None)) \
                or (self.app.active_view is self.app.gardener and self.app.gardener._loading) \
                or (self.app.active_view is self.app.history and self.app.history._preview is not None):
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

    def choose_connection(self, key):
        prompt = self.app.connection_prompt
        self.assertIsNotNone(prompt)
        button = prompt.buttons[key]
        self.assertEqual(button.cget("text"), self.app.t(key))
        button.invoke()
        self.wait()
        self.assertIsNot(prompt, self.app.connection_prompt)

    def invoke(self, button, label, *, choice=None):
        self.assertEqual(button.winfo_manager(), "grid")
        if self.app.compact and button in self.app.navigation.values():
            label = {"Wiki Gardener": "Wiki", "Pending Notes": "Drafts", "Integrations": "Connect"}.get(label, label)
        self.assertEqual(button.cget("text"), label)
        button.invoke()
        self.wait()
        if choice:
            self.choose_connection(choice)

    def test_memory_reads_project_full_text_and_search_snippets(self):
        app = self.app
        app.open_view(app.integrations)
        self.select_vault(self.personal)
        project = self.personal / "wiki/projects/Atlas.md"
        project.parent.mkdir(exist_ok=True, parents=True)
        project.write_text("---\ntitle: Atlas\ntype: project\nstatus: active\n---\n\nOrchid launch", encoding="utf8")
        app.navigation[app.memory].invoke()
        self.wait()
        p = app.memory_panel
        self.assertIn("Orchid launch", p.reader.get("1.0", "end"), app.feedback.get())
        self.assertEqual(str(p.reader.cget("state")), "disabled")
        p.tabs[2].invoke()
        self.wait()
        p.question.insert(0, "Orchid")
        p.find.invoke()
        self.wait()
        self.assertIn("Orchid launch", p.listing.get("1.0", "end"))
        self.assertIn("Orchid launch", p.reader.get("1.0", "end"))
        self.assertTrue(p.reader.tag_ranges("match"))
        self.assertFalse(hasattr(p, "link"))

    def test_memory_workspace_tracks_only_selected_vault_and_resets(self):
        from cm1b_install.desktop import memory
        app = self.app
        app.open_view(app.integrations)
        self.select_vault(self.personal)
        self.select_app("codex")
        self.window.geometry("920x640")
        self.window.deiconify()
        self.wait()
        for lang in ("tr", "en"):
            app.change_language(lang)
            self.wait()
            app.navigation[app.memory].invoke()
            self.wait()
            panel = app.memory_panel
            self.assertIs(app.active_view, app.memory)
            self.assertEqual(panel.tab, 0)
            panel.tabs[1].invoke()
            self.wait()
            self.assertEqual(panel.picker.get(), "Codex", app.feedback.get())
            self.assertFalse(panel.enabled)
            panel.toggle.invoke()
            self.wait()
            self.assertTrue(panel.enabled, app.feedback.get())
            panel.toggle.invoke()
            self.assertTrue(panel.confirm)
            panel.cancel.invoke()
            self.wait()
            self.assertTrue(panel.enabled)
            panel.toggle.invoke()
            panel.toggle.invoke()
            self.wait()
            self.assertFalse(panel.enabled)
            panel.tabs[3].invoke()
            self.wait()
            self.assertEqual(len(panel.buttons), 6)
            panel.tabs[2].invoke()
            self.wait()
            for widget in [app.navigation[app.memory], *panel.tabs, panel.find]:
                self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth() - 1)
            panel.question.insert(0, "raven")
            panel.find.invoke()
            self.wait()
            self.assertFalse(panel.entries)
            self.select_vault(self.project)
            self.wait()
            self.assertIsNot(panel, app.memory_panel)
            self.assertEqual(app.memory_panel.vault, self.project)
            app.open_view(app.integrations)
            self.select_vault(self.personal)
            self.wait()

    def test_navigation_captions_follow_width_and_preserve_counts(self):
        from types import SimpleNamespace
        app = self.app
        app.show_pending_count(6)
        app.navigation[app.updates].configure(text="Updates (1)")
        for width, expected in (
            (1180, ("Pending Notes (6)", "Wiki Gardener", "Integrations", "Updates (1)")),
            (715, ("Drafts (6)", "Wiki", "Connect", "Updates (1)")),
            (980, ("Pending Notes (6)", "Wiki Gardener", "Integrations", "Updates (1)")),
        ):
            app.resize_workspace(SimpleNamespace(widget=self.window, width=app.px(width), height=app.px(690)))
            pages = (app.review, app.gardener, app.integrations, app.updates)
            self.assertEqual(tuple(app.navigation[page].cget("text") for page in pages), expected)

    def open_review_fixture(self):
        # These tests supply archive rows themselves and drive refreshes explicitly.
        # The real sandbox poll sees an empty archive and can replace those rows.
        self.window.after_cancel(self.app.review_timer)
        panel = self.app.review
        self.app.open_view(panel)
        self.wait()
        return panel

    def test_desktop_theme_and_empty_gardener_fit_narrow_turkish_layout(self):
        from tkinter import ttk
        from cm1b_install.desktop.window import CARD, CLAY, PAPER
        app = self.app
        style = ttk.Style(self.window)
        self.assertEqual(style.theme_use(), "clam")
        self.assertEqual(style.lookup("Card.TCheckbutton", "background"), CARD)
        self.assertEqual(style.lookup("Backup.TEntry", "fieldbackground"), PAPER)
        self.assertEqual(style.lookup("Backup.TEntry", "selectbackground"), CLAY)
        self.window.geometry(f"{app.px(720)}x{app.px(620)}")
        self.window.deiconify()
        app.open_view(app.gardener)
        self.wait()
        app.change_language("tr")
        self.wait()
        self.assertEqual(len(app.gardener._wrap_labels), 2)
        for label in app.gardener._wrap_labels:
            self.assertTrue(label.winfo_ismapped())
            self.assertLessEqual(label.winfo_reqwidth(), label.winfo_width(), label.cget("text"))

    def test_gardener_scan_consent_inline_and_cancel(self):
        from cm1b_install.maintenance_providers import ProviderSelection
        app = self.app
        panel = app.gardener
        app.open_view(panel)
        self.window.geometry("760x620")
        self.window.deiconify()
        self.wait()
        with patch.object(panel, "sandbox", False), \
                patch("cm1b_install.maintenance.read_archive_model", return_value=ProviderSelection("ollama", "fixture")), \
                patch("cm1b_install.wiki_gardener.save_gardener_preferences") as save, \
                patch("cm1b_install.wiki_gardener.plan_garden", return_value={}) as plan:
            for lang in ("en", "tr"):
                app.change_language(lang)
                self.wait()
                panel.mode_picker.current(0)
                panel.scan_btn.invoke()
                self.wait()
                prompt = app.connection_prompt
                self.assertTrue(prompt.winfo_ismapped())
                self.assertIs(prompt.winfo_toplevel(), self.window)
                self.assertIn("fixture", prompt.description.cget("text"))
                self.assertNotIn("10", prompt.description.cget("text"))
                self.assertLessEqual(prompt.buttons["Start scan"].winfo_rooty() +
                                     prompt.buttons["Start scan"].winfo_height(), panel.winfo_rooty() + panel.winfo_height())
                self.choose_connection("Go back")
                save.assert_not_called()
                plan.assert_not_called()
            panel.scan_btn.invoke()
            self.choose_connection("Start scan")
            self.assertTrue(save.call_args.kwargs["ai_consented"])
            self.assertEqual(plan.call_args.kwargs["mode"], "ambiguous")

    def test_gardener_sidebar_view_is_async_local_and_embedded(self):
        import threading
        from cm1b_install.desktop.gardener_panel import GardenerPanel
        panel = self.app.gardener
        self.assertIn(panel, self.app.navigation)
        self.assertIsNotNone(self.app.vault)
        path = self.app.vault / "Due.md"
        path.write_text("---\nreview_after: 2000-01-01\n---\n[[Missing]]\n", encoding="utf-8")
        before = path.read_bytes()
        load = GardenerPanel._load_snapshot
        threads = []

        def snapshot(*args, **kwargs):
            threads.append(threading.current_thread())
            return load(*args, **kwargs)

        with patch.object(GardenerPanel, "_load_snapshot", side_effect=snapshot), \
                patch("cm1b_install.wiki_gardener.text_reply", side_effect=AssertionError):
            self.invoke(self.app.navigation[panel], "Wiki Gardener")
            self.assertIs(self.app.active_view, panel)
            self.assertTrue(self.app.navigation[panel].instate(["selected"]))
            # Must render embedded inside the main workspace — never pop out an external Toplevel!
            self.assertEqual([w for w in self.window.winfo_children() if w.winfo_class() == "Toplevel"], [])
            self.assertIn("Due.md", panel.nudge_var.get())
            panel.show_triage()
            self.assertIn("Missing", panel.diff_view.get("1.0", "end"))
            panel.tabs[2].invoke()
            self.assertEqual(panel.detail_title_var.get(), "Backup status")
            panel.tabs[1].invoke()
            self.assertEqual(panel.detail_title_var.get(), "Recent changes")
            panel.tabs[0].invoke()
            self.assertIn("Missing", panel.diff_view.get("1.0", "end"))
            self.assertTrue(panel.apply_all_btn.instate(["disabled"]))
            self.assertTrue(threads)
            self.assertNotIn(threading.current_thread(), threads)
        self.assertEqual(path.read_bytes(), before)

    def test_gardener_vault_switch_clears_stale_state_and_undo_revalidates_latest_batch(self):
        from cm1b_install.desktop.gardener_panel import GardenerPanel
        panel = self.app.gardener
        self.invoke(self.app.navigation[panel], "Wiki Gardener")
        scan = {"mode": "ambiguous", "at": "2027-01-01T15:09:00+00:00", "suggestions": 0,
                "requests": 2, "unchanged": 1, "filtered": 0, "warnings": 1, "deferred": 3}
        panel._render_snapshot(([], [], "", [], {}, "ambiguous", scan))
        status = panel._wrap_labels[-1].cget("text")
        self.assertIn("New suggestions · 0", status)
        self.assertIn("Groups left for next scan · 3", status)
        self.assertIn("Scan warnings · 1", status)
        # Seed synthetic pending proposal + cached batch for vault A.
        fake_op = {
            "op_id": "op-1", "status": "pending", "action": "set_parent", "verb": "part_of",
            "source_path": "Inbox/NoteA.md", "source_title": "NoteA",
            "target_path": "wiki/projects/ProjA.md", "target_title": "ProjA",
            "diff_preview": "+project: \"[[ProjA]]\"",
        }
        panel._render_snapshot(
            ([{"plan_id": "plan-1", "operations": [fake_op]}], [{"batch_id": "batch-old", "status": "applied"}], "", [], {}, "quick", scan),
            update_mode=False,
        )
        self.assertEqual(len(panel._cards), 1)
        self.assertEqual(panel.list_count_var.get(), "1")

        # Lock-protected undo MUST refuse if a newer applied batch exists on disk!
        from cm1b_install import wiki_gardener
        gdir = wiki_gardener._gardener_dir(panel.vault, panel.state_root)
        wiki_gardener._save_json(gdir / "garden-batches.json", {
            "version": 1,
            "batches": [
                {"batch_id": "batch-newer", "status": "applied", "operations": []},
                {"batch_id": "batch-old", "status": "applied", "operations": []},
            ],
        })
        panel.sandbox = False
        panel.undo_last_batch()
        self.wait()
        self.assertIn("newer Gardener batch", self.app.feedback.get())

        # Lock-protected resume_recovery MUST refuse if another client already finished the batch!
        panel._render_snapshot(
            ([], [], "", [{"batch_id": "batch-newer", "status": "reconcile_required"}], {}, "quick", scan),
            update_mode=False,
        )
        panel.resume_recovery()
        self.wait()
        self.assertIn("no longer pending recovery", self.app.feedback.get())

        # Switching vault when the new snapshot fails MUST NOT retain the previous vault's cards/details!
        panel._render_snapshot(
            ([{"plan_id": "plan-1", "operations": [fake_op]}], [], "", [], {}, "quick", scan),
            update_mode=False,
        )
        with patch.object(GardenerPanel, "_load_snapshot", side_effect=OSError("disk error")):
            panel.set_vault(self.project)
            self.wait()
        self.assertEqual(panel._cards, {})
        self.assertFalse(panel.last_scan)
        self.assertEqual(panel.list_count_var.get(), "0")
        self.assertIsNone(panel.selected_key)

        # Clearing vault cancels any in-flight snapshot so it never renders onto None.
        panel.set_vault(None)
        self.wait()
        self.assertEqual(panel._cards, {})
        self.assertEqual(self.app.navigation[panel].cget("text"), "Wiki" if self.app.compact else "Wiki Gardener")

    def test_github_profile_opens_in_browser(self):
        self.assertTrue(self.app.github_button.cget("image"))
        with patch("cm1b_install.desktop.window.webbrowser.open_new_tab", return_value=True) as browser:
            self.invoke(self.app.github_button, "GitHub")
        browser.assert_called_once_with("https://github.com/canyrtcn")

        with patch("cm1b_install.desktop.window.webbrowser.open_new_tab", return_value=False):
            self.invoke(self.app.github_button, "GitHub")
        self.assertIn("Could not open GitHub", self.app.feedback.get())


    def test_integrations_is_first_and_a_normal_close_remembers_the_active_page(self):
        from cm1b_install.desktop.window import IntegrationWindow
        from cm1b_install.desktop.localization import read_startup_view, save_language
        import tkinter as tk

        self.assertIs(self.app.active_view, self.app.integrations)
        self.invoke(self.app.navigation[self.app.review], "Pending Notes")
        save_language(self.desktop.state_dir, "tr")
        self.app.close()
        self.assertEqual(read_startup_view(self.desktop.state_dir), "pending-notes")
        reopened = tk.Tk()
        reopened.withdraw()
        self.window = reopened
        app = IntegrationWindow(reopened, self.desktop)
        self.app = app
        self.addCleanup(app.worker.shutdown)
        self.wait()
        self.assertIs(app.active_view, app.review)
        self.assertEqual(app.language, "tr")

    def test_local_model_settings_apply_to_the_selected_vault(self):
        self.select_vault(self.personal)
        self.invoke(self.app.navigation[self.app.settings], "Settings")
        panel = self.app.settings.embedding
        panel.endpoint.set("http://127.0.0.1:11434")
        panel.model.set("local-test")
        panel.format.set("plain")
        with patch("cm1b_install.desktop.embedding_panel.probe_model", return_value=128) as probe:
            self.invoke(panel.test_button, "Test model")
        self.assertEqual(probe.call_args.args, ("http://127.0.0.1:11434", "local-test", "plain"))
        self.assertEqual(probe.call_args.kwargs["provider"], "ollama")
        with patch("cm1b_install.desktop.embedding_panel.configure_model",
                   return_value={"indexed": 3, "dimensions": 128}) as configure:
            self.invoke(panel.enable_button, "Build index and enable")
        self.assertEqual(configure.call_args.args[:2], (self.personal, self.desktop.state_dir))
        self.assertIn("local-test", panel.status.get())
        with patch("cm1b_install.desktop.embedding_panel.disable_model") as disable:
            self.invoke(panel.off_button, "Turn off model")
        disable.assert_called_once_with(self.personal, self.desktop.state_dir)
        self.assertEqual(panel.status.get(), "Additional model is off.")

        # Switch to Google AI Studio (Gemini): API credentials row appears, List models fills dropdown.
        self.assertEqual(panel.api_row.winfo_manager(), "")
        panel.provider.set("Google AI Studio (Gemini)")
        panel.provider_changed()
        self.assertTrue(bool(panel.api_row.winfo_manager()))
        self.assertEqual(panel.key_env.get(), "GEMINI_API_KEY")
        with patch("cm1b_install.desktop.embedding_panel.list_available_models",
                   return_value=["gemini-embedding-001", "text-embedding-004"]) as listing:
            self.invoke(panel.list_button, "List models")
        listing.assert_called_once()
        self.assertEqual(tuple(panel.model_picker.cget("values")), ("gemini-embedding-001", "text-embedding-004"))
        self.assertEqual(panel.model.get(), "gemini-embedding-001")


    def test_stale_vault_picker_cannot_retarget_or_recreate_a_removed_vault(self):
        saved = self.app.vault
        self.assertNotEqual(self.project, saved)
        (self.project / ".obsidian").rmdir()
        self.project.rmdir()
        picker = self.app.vault_picker
        picker.current(self.app.vaults.index(self.project))
        picker.event_generate("<<ComboboxSelected>>")
        self.wait()
        self.assertIn("unavailable", self.app.feedback.get())
        self.assertEqual(self.app.vault, saved)
        self.assertFalse(self.project.exists())

    def test_notification_switch_and_compact_strip(self):
        app = self.app
        self.assertEqual(app.brand_subtitle.cget("text"), "Cross Memory\nOne Brain")
        app.open_view(app.settings)
        self.wait()
        controls = app.settings.background_controls
        self.assertTrue(controls["pending"].instate(["disabled"]))
        self.assertTrue(controls["connections"].instate(["selected", "disabled"]))
        controls["notifications"].invoke()
        self.assertTrue(controls["connections"].instate(["!disabled"]))
        controls["pending"].invoke()
        controls["notifications"].invoke()
        self.assertTrue(controls["pending"].instate(["selected", "disabled"]))
        app.change_language("tr")
        app.open_view(app.gardener)
        self.window.deiconify()
        self.window.geometry("780x650")
        self.wait()
        strip = app.gardener.strip_actions
        self.assertEqual(int(strip.grid_info()["row"]), 0)
        self.assertLessEqual(strip.winfo_x() + strip.winfo_width(), strip.master.winfo_width())

    def test_styled_vault_picker_opens_the_native_choices(self):
        root, picker = self.window, self.app.vault_picker
        root.deiconify()
        self.wait()
        if root.tk.call("tk", "windowingsystem") == "aqua":
            # AppKit's popup can track the pointer in a native loop. Exercise
            # Tk's real choices and selection callback without posting it in CI.
            tk = root.tk
            popup = tk.call("ttk::combobox::PopdownWindow", picker._w)
            index = self.app.vaults.index(self.project)
            label = picker.cget("values")[index]
            choices = f"{popup}.menu"
            if tk.call("winfo", "exists", choices):
                configure = "ttk::combobox::ConfigureMenu"
                if not tk.call("info", "commands", configure):
                    configure = "ttk::combobox::ConfigureAquaMenu"
                tk.call(configure, picker._w, picker.winfo_width())
                self.assertEqual(tk.call(choices, "entrycget", index, "-label").rstrip(), label)
                tk.call(choices, "invoke", index)
            else:
                tk.call("ttk::combobox::ConfigureListbox", picker._w)
                choices = f"{popup}.f.l"
                self.assertEqual(tk.call(choices, "get", index), label)
                tk.call(choices, "selection", "clear", 0, "end")
                tk.call(choices, "selection", "set", index)
                tk.call("ttk::combobox::LBSelected", choices)
            self.wait()
            self.assertEqual(self.app.vault, self.project)
            return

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

    def test_capture_consent_and_later_mode_changes(self):
        client = self.select_app("claude-code")
        before = client.config.read_bytes() if client.config.exists() else None
        self.app.primary.invoke()
        self.choose_connection("Go back")
        self.assertEqual(client.config.read_bytes() if client.config.exists() else None, before)
        # A Tk build may return an empty string for an empty menu index, which
        # Python 3.10 cannot convert to an integer. Avoid querying that index.
        import tkinter as tk
        menu = self.app.capture_menu
        with patch.object(menu, "index", side_effect=tk.TclError('expected integer but got ""')):
            self.invoke(self.app.primary, "Install connection", choice="Connect with auto-save")
            self.assertEqual(self.app.selected()[2].capture, "1")
            commands = [menu.entrycget(i, "command") for i in (0, 1, 2, 3, 5, 7, 8)]
            self.app.render_inspector()
            self.assertEqual(commands, [menu.entrycget(i, "command") for i in (0, 1, 2, 3, 5, 7, 8)])
        self.assertEqual(self.app.capture_button.cget("style"), "Vault.TCombobox")
        self.app.capture_button.current(1)
        self.app.capture_button.event_generate("<<ComboboxSelected>>")
        self.wait()
        self.assertEqual(self.app.selected()[2].capture, "economical")
        self.app.capture_menu.invoke(2)
        self.wait()
        self.assertEqual(self.app.selected()[2].capture, "review")
        self.app.capture_menu.invoke(3)
        self.wait()
        self.assertEqual(self.app.selected()[2].capture, "0")

    def test_install_switch_disable_and_enable_from_inspector(self):
        client = self.select_app("claude-code")
        client.config.write_text('{"theme": "system"}', encoding="utf-8")
        self.assertEqual(self.app.app_state.get(), "Ready to install")
        self.assertIn("Personal Vault", self.app.hint.get())
        self.invoke(self.app.primary, "Install connection", choice="Connect only")
        self.assertEqual(self.app.app_state.get(), "Configured")
        self.assertEqual(self.app.linked_vault_path.get(), str(self.personal))
        self.select_vault(self.project)
        self.invoke(self.app.primary, "Switch vault", choice="Connect only")
        self.assertEqual(self.app.linked_vault_path.get(), str(self.project))
        self.invoke(self.app.disable, "Disable")
        self.assertEqual(self.app.app_state.get(), "Disabled")
        self.assertNotIn("cm1b", Configuration(client).servers)
        self.invoke(self.app.primary, "Enable")
        self.assertEqual(self.app.app_state.get(), "Configured")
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
        self.invoke(self.app.primary, "Connect to target", choice="Connect only")
        self.assertEqual(self.app.app_state.get(), "Configured")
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
            self.invoke(self.app.primary, "Install connection", choice="Connect only")
        self.assertIn("were not changed", self.app.feedback.get())
        self.assertEqual(client.config.read_bytes(), original)
        self.assertEqual(list(self.personal.iterdir()), [self.personal / ".obsidian"])
        self.invoke(self.app.primary, "Install connection", choice="Connect only")
        self.assertEqual(self.app.app_state.get(), "Configured")

        client.config.write_text("{broken", encoding="utf-8")
        self.invoke(self.app.refresh_button, "Refresh apps")
        self.assertEqual(self.app.app_state.get(), "Check settings")
        self.assertIn("Check the format", self.app.hint.get())
        self.assertEqual(self.app.config_path.get(), str(client.config))
        self.assertEqual(self.app.primary.winfo_manager(), "")
        self.assertEqual(self.app.disable.winfo_manager(), "")

    def test_ai_review_and_login_toggles_stay_in_the_same_window(self):
        from cm1b_install.review import Review
        from cm1b_install.maintenance_providers import ProviderSelection
        from cm1b_install.desktop import background
        from cm1b_install import ai_review
        service = Review(self.personal, root=self.desktop.state_dir)
        for i in range(3):
            service.queue.add(f"Choice {i}", f"Decision number {i} for the workshop.", {"kind": "local"})
        app, panel = self.app, self.app.review
        self.window.deiconify()
        app.open_view(panel)
        panel.refresh(force=True)
        self.wait()
        app.change_language("tr")
        self.wait()
        panel.ai_button.invoke()
        self.wait()
        ai = panel.ai
        self.assertEqual(len(ai.chosen), 1)
        ai.select_all.invoke()
        self.assertEqual(len(ai.chosen), 3)
        ai.toggle(next(iter(ai.rows)))
        self.assertEqual(len(ai.chosen), 2)
        self.assertTrue(ai.primary.instate(["disabled"]))
        self.assertIs(ai.winfo_toplevel(), self.window)
        self.window.geometry(f"{app.px(715)}x{app.px(612)}")
        self.window.update()
        self.assertFalse(panel.heading.winfo_ismapped())
        self.assertLessEqual(ai.primary.winfo_rootx()+ai.primary.winfo_width(), self.window.winfo_rootx()+self.window.winfo_width())
        self.assertTrue(all(w.winfo_x()+w.winfo_width() <= app.rail.winfo_width() for w in app.navigation.values()))
        ai.model = ProviderSelection("agy", "fixture")
        ai.update_count()
        with patch.object(ai_review, "model_for", return_value=ai.model), patch.object(
                ai_review, "text_reply", return_value='[{"id":1,"action":"keep","target":0,"reason":"uncertain"}]'):
            ai.primary.invoke()
            self.wait()
        self.assertEqual(ai.screen, "result")
        self.assertEqual(len(ai.list.get_children()), 2)
        self.assertIn("2/2 taslak incelendi", ai.title.cget("text"))
        self.assertIn("Token sayısı bildirilmedi", ai.info.cget("text"))
        self.assertNotIn("inceleniyor", app.feedback.get())
        ai.history.invoke()
        self.assertEqual(len(ai.list.get_children()), 1)
        import weakref
        resources = [weakref.ref(widget) for widget in [ai.auto, *ai.icons]]
        ai.dismiss()
        self.assertIsNone(panel.ai)
        self.assertTrue(all(resource() is None for resource in resources))
        app.open_view(app.settings)
        self.wait()
        controls = app.settings.background_controls
        self.assertTrue(controls["hidden"].instate(["disabled"]))
        with patch.object(background, "set_login") as registry:
            controls["login"].invoke()
            controls["hidden"].invoke()
            self.assertTrue(app.background.prefs["hidden"])
            controls["login"].invoke()
            self.assertFalse(app.background.prefs["hidden"])
            registry.assert_not_called()

    def test_decide_subset_reopen_latest_and_archive_inline(self):
        from cm1b_install import ai_review as ai
        from cm1b_install.review import Review
        from cm1b_install.maintenance_providers import ProviderSelection
        self.select_vault(self.personal)
        service = Review(self.personal, root=self.desktop.state_dir)
        keys = [service.queue.add(f"Draft {i}", f"Workshop idea number {i}.", {"kind":"local"}) for i in range(2)]
        self.app.open_view(self.app.review)
        panel = self.app.review
        panel.refresh(force=True)
        self.wait()
        panel.review_all()
        view = panel.ai
        self.assertEqual(set(keys), view.chosen)
        view.model = ProviderSelection("agy", "fixture")
        view.update_count()
        with patch.object(ai, "model_for", return_value=view.model), patch.object(
                ai, "text_reply", return_value='[{"id":1,"action":"reject","target":0,"reason":"temporary"}]') as call:
            view.primary.invoke()
            self.wait()
            self.assertEqual(set(keys), view.eligible)
            view.toggle(keys[0])
            view.primary.invoke()
            self.assertTrue(view.confirming)
            view.primary.invoke()
            self.wait()
            self.assertEqual(call.call_count, 2)
        self.assertEqual(panel.rows[keys[0]].status, "rejected")
        self.assertEqual(panel.rows[keys[1]].last_decision, "reject")
        view.dismiss()
        panel.open_latest(keys[1])
        view = panel.ai
        self.assertEqual(view.screen, "result")
        view.select_all.invoke()
        self.assertEqual(view.chosen, {keys[1]})
        view.alt.invoke()
        self.wait()
        self.assertEqual(panel.rows[keys[1]].status, "pending")
        view.dismiss()
        panel.list.selection_set(keys[0])
        panel.manage_button.invoke()
        view = panel.ai
        self.assertEqual(view.chosen, {keys[0]})
        self.assertIn(view.rows[keys[0]]["body"], view.reader_text.get("1.0", "end-1c"))
        self.assertEqual(str(view.reader_text.cget("state")), "disabled")
        view.primary.invoke()
        self.wait()
        self.assertNotIn(keys[0], panel.rows)
        view.history.invoke()
        self.assertEqual(view.screen, "archive")
        view.select_all.invoke()
        view.alt.invoke()
        self.wait()
        self.assertEqual(panel.rows[keys[0]].status, "pending")
        self.assertFalse([w for w in self.window.winfo_children() if w.winfo_class() == "Toplevel"])
        self.assertEqual(self.callback_errors, [])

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
        self.assertEqual(app.navigation[panel].cget("text"), "Drafts (1)" if app.compact else "Pending Notes (1)")
        self.assertEqual(panel.preview_button.cget("style"), "Primary.TButton")
        self.assertFalse(panel.approve_button.instate(["!disabled"]))
        self.assertIn("portable setup", panel.body.get("1.0", "end"))
        self.invoke(panel.preview_button, "Review changes")
        original_path = panel.path.get()
        panel.path.set("Alternate.md")
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertIsNone(panel.plan)
        panel.path.set(original_path)
        self.invoke(panel.preview_button, "Review changes")
        self.assertEqual(panel.approve_button.cget("style"), "Primary.TButton")
        self.assertTrue(panel.approve_button.instate(["!disabled"]))
        self.invoke(panel.approve_button, "Approve")
        self.assertIn("1 approved", panel.missing.get())
        target = self.personal / panel.path.get()
        self.assertFalse(target.exists())
        self.assertEqual(panel.save_button.cget("style"), "Primary.TButton")
        self.invoke(panel.save_button, "Save")
        self.assertIn("1 saved", panel.missing.get())
        self.assertTrue(panel.reject_button.instate(["disabled"]))
        self.assertIn("portable setup", target.read_text(encoding="utf-8"))
        self.select_vault(self.project)
        self.wait()
        self.assertEqual(panel.list.get_children(), ())
        self.assertNotIn("portable setup", panel.body.get("1.0", "end"))


    def test_draft_cards_reject_pending_and_approved_and_relabel_in_turkish(self):
        import tkinter as tk
        from cm1b_install.desktop.window import CLAY, RULE
        from cm1b_install.review import Review

        panel = self.open_review_fixture()
        service = Review(self.personal, root=self.desktop.state_dir)
        self.window.deiconify()
        self.window.update()
        self.assertTrue(panel.list.empty.winfo_ismapped())
        first = service.queue.add("A long decision title " * 6, "## Heading\n\nFirst draft.", {"kind": "local"})
        second = service.queue.add("Second draft", "Keep separate.", {"kind": "local"})
        with patch.object(service, "_read_target", return_value=(None, "")):
            service.approve(service.preview(second, "new", "Second.md"))
        panel.refresh(force=True)
        self.wait()
        self.assertEqual(panel.inbox.cget("background"), RULE)
        self.assertIsInstance(panel.list, tk.Frame)
        self.assertEqual(panel.list.inner.winfo_manager(), "place")
        self.assertEqual(panel.list_badge.cget("text"), "1")
        card = panel.list.cards[first]
        self.assertEqual(card.accent.cget("bg"), CLAY)
        self.assertIn(len(card.title.cget("text").splitlines()), (2, 3))
        self.assertEqual(card.pill.cget("text"), "Pending")
        panel.list.focus_force()
        self.window.update()
        panel.list.event_generate("<Down>")
        self.assertEqual(panel.selected_id, second)
        panel.list.event_generate("<Up>")
        self.assertEqual(panel.selected_id, first)
        with patch.object(Review, "_read_target", return_value=(None, "")):
            self.invoke(panel.preview_button, "Review changes")
        self.assertEqual(panel.banner_action.cget("text"), "CREATE NOTE")
        self.assertFalse(panel.body.get("1.0", "end").startswith("---"))
        self.assertTrue(panel.body.tag_ranges("heading"))
        self.assertEqual(panel.reject_button.cget("style"), "Reader.TButton")
        self.invoke(panel.reject_button, "Reject")
        self.assertEqual(self.app.feedback.get(), "Draft rejected.")
        self.assertEqual(self.app.navigation[panel].cget("text"), "Drafts" if self.app.compact else "Pending Notes")
        self.assertEqual(panel.list_badge.cget("text"), "0")
        self.assertIn("1 rejected", panel.missing.get())
        self.assertIsNone(panel.plan)
        self.assertFalse(panel.banner.winfo_manager())
        for button in (panel.reject_button, panel.approve_button, panel.save_button, panel.preview_button):
            self.assertTrue(button.instate(["disabled"]))
        panel.list.selection_set(second)
        self.assertTrue(panel.save_button.instate(["!disabled"]))
        self.app.change_language("tr")
        self.wait()
        self.assertEqual(panel.list.cards[first].pill.cget("text"), "Reddedildi")
        self.assertIn("YEREL TASLAK", panel.origin.get())
        self.invoke(panel.reject_button, "Reddet")
        self.assertEqual(self.app.feedback.get(), "Taslak reddedildi.")
        self.assertIn("2 reddedildi", panel.missing.get())
        self.assertNotIn("approval", service.queue.read()["drafts"][second])
        self.assertFalse(list(self.personal.rglob("*.md")))

    def test_opening_pending_notes_refreshes_a_previously_empty_vault(self):
        from cm1b_install.review import Review
        app, panel = self.app, self.app.review
        panel.refresh(force=True, background=True)
        self.app.open_view(panel)
        self.wait()
        app.open_view(app.integrations)
        self.assertEqual(panel.rows, {})
        service = Review(self.personal, root=self.desktop.state_dir)
        added = service.queue.add("A newly captured decision", "Deploy after the dependency check.", {"kind": "local"})
        app.open_view(panel)
        self.wait()
        self.assertIn(added, panel.rows)
        self.assertIn("Deploy after the dependency check.", panel.body.get("1.0", "end"))

    def test_opening_pending_notes_refreshes_an_inflight_empty_snapshot(self):
        from cm1b_install.review import Review

        panel = self.app.review
        self.window.after_cancel(self.app.review_timer)
        deadline = time.monotonic() + 10
        while panel.polling:
            self.window.update()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        captured = Event()
        resume = Event()
        read = Review.list_cached

        def pause_first_snapshot(service, **options):
            result = read(service, **options)
            if not captured.is_set():
                captured.set()
                self.assertTrue(resume.wait(10))
            return result

        service = Review(self.personal, root=self.desktop.state_dir)
        with patch.object(Review, "list_cached", pause_first_snapshot):
            panel.refresh(background=True)
            try:
                self.assertTrue(captured.wait(10))
                ident = service.queue.add("New decision", "Keep the original identifiers.", {"kind": "local"})
                self.app.open_view(panel)
            finally:
                resume.set()
            self.wait()
        self.assertIn(ident, panel.rows)
        self.assertIn("Keep the original identifiers.", panel.body.get("1.0", "end"))

    def test_targetless_archive_lists_notes_and_requires_the_exact_review(self):
        from cm1b_install.review import Draft, Preview

        panel = self.open_review_fixture()
        name = "wiki/projects/Compatibility.md"
        vault = panel.vault
        for target in (name, "wiki/projects/.hidden.md", "index.md", "wiki/logs/Daily.md", "wiki/projects/file.txt"):
            path = vault / target
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Original note", encoding="utf-8")
        row = Draft("guarded:" + "b" * 24, "A decision", "pending", "Guarded archive", "",
                    body="Use the stable release.", fingerprint=("body", "source"))
        panel.render_rows([row], "")
        self.assertTrue(panel.path.get().endswith(".md"))
        self.assertTrue(panel.reject_button.instate(["disabled"]))
        self.assertTrue(panel.preview_button.instate(["!disabled"]))
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        panel.kind_picker.current(1)
        deadline = time.monotonic() + 5
        while panel.note_scan is not None:
            self.window.update()
            self.assertLess(time.monotonic(), deadline)
        self.assertEqual(tuple(panel.path_picker["values"]), (name,))
        self.assertFalse(panel.path.get())
        panel.path_picker.current(0)
        panel.path_picker.event_generate("<<ComboboxSelected>>")
        self.assertEqual(panel.selected_kind(), "existing")
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        with patch.object(panel, "service") as service:
            review = service.return_value
            plan = Preview(row.id, row.title, row.body, "existing", name, "a" * 12,
                           "b" * 64, "Original note", row.fingerprint)
            review.preview.return_value = plan
            self.invoke(panel.preview_button, "Review changes")
            self.assertTrue(panel.approve_button.instate(["!disabled"]))
            panel.path.set(name + ".md")
            panel.approve()
            review.approve.assert_not_called()
            panel.path.set(name)
            self.invoke(panel.preview_button, "Review changes")
            review.list_cached.return_value = ([replace(row, status="approved", path=name)], "")
            self.invoke(panel.approve_button, "Approve")
            review.approve.assert_called_once_with(plan)
            self.assertEqual((vault / name).read_text(encoding="utf-8"), "Original note")

    def test_note_picker_searches_titles_and_folders_in_a_large_vault(self):
        import tkinter as tk
        from cm1b_install.desktop.review_panel import NOTE_MENU_LIMIT
        from cm1b_install.review import Draft

        panel = self.open_review_fixture()
        self.window.deiconify()
        for index in range(240):
            path = panel.vault / f"wiki/projects/Fixture {index:03d}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Original content.\n", encoding="utf8")
        target = panel.vault / "wiki/concepts/Teknoloji Kurulumu.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("Original device details.\n", encoding="utf8")
        row = Draft("guarded:" + "d" * 24, "Device fact", "pending", "Guarded archive", "",
                    body="The test device uses a different display.")
        panel.render_rows([row], "")
        panel.kind_picker.current(1)
        deadline = time.monotonic() + 5
        while panel.note_scan is not None:
            self.window.update()
            self.assertLess(time.monotonic(), deadline)
        self.assertLessEqual(len(panel.path_picker["values"]), NOTE_MENU_LIMIT)
        panel.path.set("teknoloji")
        self.assertEqual(tuple(panel.path_picker["values"]), ("wiki/concepts/Teknoloji Kurulumu.md",))
        self.assertTrue(panel.preview_button.instate(["disabled"]))
        panel.find_button.invoke()
        self.window.update()
        picker = panel.note_picker
        self.assertIs(picker.winfo_toplevel(), self.window)
        self.assertFalse(any(isinstance(widget, tk.Toplevel) for widget in self.window.winfo_children()))
        self.assertFalse(panel.reader.winfo_ismapped())
        self.assertTrue(picker.winfo_ismapped())
        self.assertEqual(picker.results.size(), 241)
        self.assertLess(len(picker.results.cards), 30)
        picker.results.step(240)
        self.assertGreater(picker.results.offset, 0)
        picker.query.set("not-found")
        self.assertTrue(picker.choose_button.instate(["disabled"]))
        picker.entry.focus_force()
        self.window.update()
        picker.entry.event_generate("<Escape>")
        self.assertIsNone(panel.note_picker)
        self.assertEqual(panel.path.get(), "teknoloji")
        panel.find_button.invoke()
        picker.back_button.invoke()
        self.assertEqual(panel.path.get(), "teknoloji")
        panel.find_button.invoke()
        picker.query.set("concepts teknoloji kur")
        self.window.update()
        self.assertEqual(picker.results.size(), 1)
        self.assertEqual(picker.count.get(), "1 of 241 matching notes")
        picker.choose_button.invoke()
        self.window.update()
        self.assertIsNone(panel.note_picker)
        self.assertEqual(panel.path.get(), "wiki/concepts/Teknoloji Kurulumu.md")
        self.assertTrue(panel.preview_button.instate(["!disabled"]))
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertEqual(target.read_text(encoding="utf8"), "Original device details.\n")
        panel.find_button.invoke()
        panel.kind_picker.current(0)
        self.assertIsNone(panel.note_picker)
        panel.kind_picker.current(1)
        panel.find_button.invoke()
        panel.render_rows([replace(row, id="different")], "")
        self.assertIsNone(panel.note_picker)
        panel.kind_picker.current(1)
        panel.find_button.invoke()
        self.select_vault(self.project)
        self.wait()
        self.assertIsNone(panel.note_picker)

    def test_history_shows_only_verified_additions_under_the_selected_file(self):
        from cm1b_install.maintenance_history import track_additions
        from payload.mcp import vault_ops
        self.select_vault(self.personal)
        hist = self.app.history
        self.app.open_view(hist)
        self.wait()
        entry = hist.rows[hist.row_order[0]]
        rel = entry["updated_notes"][0]
        path = self.personal / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        before = "Previous workspace details.\n"
        text = before + "- Keep local backups for 30 days.\n"
        path.write_text(text, encoding="utf-8")
        track_additions(entry, self.personal, "updated", rel, before, vault_ops._text_rev(text))
        hist.files_button.invoke()
        self.wait()
        shown = hist.detail.get("1.0", "end")
        self.assertIn("+  Keep local backups for 30 days.", shown)
        self.assertNotIn("Previous workspace details", shown)
        self.assertTrue(hist.detail.tag_ranges("addition"))
        hist.report_button.invoke()
        self.assertNotIn("Keep local backups", hist.detail.get("1.0", "end"))
        hist.files_button.invoke()
        hist.select_row(hist.row_order[1])
        self.wait()
        self.assertNotIn("Keep local backups", hist.detail.get("1.0", "end"))

    def test_maintenance_model_controls_and_new_client_icons(self):
        self.app.open_view(self.app.settings)
        self.wait()
        panel = self.app.settings.archive_model
        self.assertEqual(panel.active.backend, "example")
        panel.model.set("example-model")
        panel.provider.set("example-provider")
        panel.effort.set("medium")
        panel.window_days.set("30 days")
        self.invoke(panel.save_button, "Save maintenance model")
        self.assertEqual((panel.active.model, panel.active.provider, panel.active.effort, panel.active.window_days),
                         ("example-model", "example-provider", "medium", 30))
        self.assertIn("example-model", panel.status.get())
        # Verify card sub-frames use matching CARD background (not unstyled grey ttk.Frame).
        self.assertEqual(panel.source_fields.cget("background"), self.app.settings.backup_title.cget("background"))
        self.assertEqual(panel.api_fields.cget("background"), self.app.settings.backup_title.cget("background"))
        # Verify focused readonly combobox text stays legible (never clam's white-on-cream default).
        from tkinter import ttk
        style = ttk.Style(self.window)
        for style_name, expected_fg in (("Vault.TCombobox", "#242125"), ("Card.TCombobox", "#242125"),
                                        ("Reader.TCombobox", "#FCF1E8")):
            self.assertEqual(style.lookup(style_name, "foreground", ("readonly", "focus")), expected_fg)
            self.assertEqual(style.lookup(style_name, "selectforeground", ("readonly", "focus")), expected_fg)
        for name in ("opencode", "deepseek", "openclaw"):
            icon = self.app.images[name, False]
            self.assertTrue(any(not icon.transparency_get(x, y) for x in range(icon.width())
                                for y in range(icon.height())))
        # Archive schedule and Drive backup controls operate safely in sandbox preview.
        panel.sched_time.set("22:30")
        self.invoke(panel.sched_save_button, "Schedule archive maintenance")
        self.assertEqual(panel.sched_text.get(), "Daily at 22:30")
        drive = self.app.settings.drive_backup
        drive.folder_id.set("SampleFolder_1234")
        drive.token_file.set("sample-token.json")
        drive.time.set("23:45")
        self.invoke(drive.save_button, "Schedule Drive backup")
        self.assertIn("23:45", drive.schedule.get())

        # Dynamic multi-source checkboxes, detection badges, Hermes profile box visibility & validation.
        self.assertEqual(panel.source_checks["hermes"].cget("style"), "Card.TCheckbutton")
        self.assertIn("2 profiles", panel.source_checks["hermes"].cget("text"))
        self.assertIn("not found", panel.source_checks["openclaw"].cget("text"))
        self.assertIn("detected", panel.source_checks["codex"].cget("text"))
        self.assertTrue(bool(panel.profile_box.winfo_manager()))
        # Uncheck Hermes -> Hermes report profile box hides; check OpenClaw + Codex and save.
        for key in panel.source_vars:
            panel.source_vars[key].set(key in ("openclaw", "codex"))
        panel.source_toggled()
        self.assertEqual(panel.profile_box.winfo_manager(), "")
        self.invoke(panel.save_button, "Save maintenance model")
        self.assertEqual(panel.active.selected_sources, ("openclaw", "codex"))
        self.assertEqual(panel.active.source_client, "all")
        # Empty source selection is blocked with a clear error message.
        for key in panel.source_vars:
            panel.source_vars[key].set(False)
        panel.source_toggled()
        self.invoke(panel.save_button, "Save maintenance model")
        self.assertIn("at least one", self.app.feedback.get().casefold())
        self.assertEqual(panel.active.selected_sources, ("openclaw", "codex"))
        # Select detected restores detected harnesses and re-shows Hermes profile box.
        self.invoke(panel.select_detected_button, "Select detected")
        self.assertEqual(panel.selected_source_clients(), ("hermes", "codex", "antigravity"))
        self.assertTrue(bool(panel.profile_box.winfo_manager()))
        # Switching to Turkish updates source badges cleanly.
        self.app.change_language("tr")
        self.wait()
        self.assertIn("2 profil", panel.source_checks["hermes"].cget("text"))
        self.assertIn("bulunamadı", panel.source_checks["openclaw"].cget("text"))
        self.assertIn("bulundu", panel.source_checks["codex"].cget("text"))

        # Maintenance History tab shows scheduled + manual runs, filters cleanly, and localizes in TR.
        hist = self.app.history
        self.app.open_view(hist)
        self.wait()
        self.assertGreaterEqual(len(hist.row_order), 2)
        hist.select_row(hist.row_order[1])
        self.assertIn("Yerel Kasa Yedeği", hist.detail.get("1.0", "end"))
        self.invoke(hist.run_now_button, "Şimdi bakım çalıştır")
        self.assertIn("Manual Run Preview.md", hist.detail.get("1.0", "end"))
        self.assertIn("Manuel çalıştırma", hist.detail.get("1.0", "end"))
        self.invoke(hist.files_button, "Değişen dosyalar")
        self.assertIn("Dosyalar ve taslaklar", hist.detail.get("1.0", "end"))
        self.assertIn("Manual Run Preview.md", hist.detail.get("1.0", "end"))
        hist.select_row(hist.row_order[1])
        self.assertIn("wiki/projects/CM1B.md", hist.detail.get("1.0", "end"))
        self.assertNotIn("Manual Run Preview.md", hist.detail.get("1.0", "end"))
        self.invoke(hist.report_button, "Bakım raporu")
        self.assertIn("NELER DEĞİŞTİ", hist.detail.get("1.0", "end"))
        # Filter picker narrows visible cards cleanly.
        hist.filter_var.set("Yerel yedekler")
        hist.render_rows()
        self.assertEqual(len(hist.row_order), 1)
        self.assertEqual(hist.rows[hist.row_order[0]]["kind"], "local_backup")
        self.assertFalse(hist.tabs.winfo_manager())
        hist.filter_var.set("Tüm koşular")
        hist.render_rows()
        self.assertTrue(self.app.images["history", False].width())
        self.window.geometry("760x620")
        self.window.deiconify()
        self.wait()
        self.invoke(hist.settings_button, "Bakım ayarları")
        self.assertIs(self.app.active_view, self.app.settings)
        self.assertGreater(self.app.settings._scroll_y, 0)
        canvas = self.app.settings.canvas
        top = panel.refresh_button.winfo_rooty() - canvas.winfo_rooty()
        self.assertTrue(0 <= top < canvas.winfo_height() / 2, top)
        # Updates panel also localizes in Turkish.
        self.assertIn("Kurulu sürüm", self.app.updates.installed_var.get())

    def test_archive_provider_picker_refreshes_model_names_and_reasoning(self):
        from cm1b_install.maintenance_model import ArchiveModel
        from cm1b_install.maintenance_providers import ModelOption

        self.app.open_view(self.app.settings)
        self.wait()
        panel = self.app.settings.archive_model
        panel.set_active(ArchiveModel("guarded", "gemini-fixture-high", "agy", "high",
                                     options=("gemini-fixture-high", "gemini-fixture-xhigh"),
                                     providers=("agy", "codex-cli", "chat-api")))
        panel.effort_picker.set("xhigh")
        panel.effort_picker.event_generate("<<ComboboxSelected>>")
        self.assertEqual(panel.model_id(), "gemini-fixture-xhigh")
        self.assertTrue(panel.provider_picker.instate(["readonly", "!disabled"]))
        catalog = "cm1b_install.desktop.maintenance_model_panel.model_catalog"
        with patch(catalog, return_value=(ModelOption("fixture-first", "First model", ("", "medium")),)):
            panel.provider_picker.set("Codex CLI")
            panel.provider_picker.event_generate("<<ComboboxSelected>>")
            self.wait()
        self.assertEqual(panel.model_id(), "fixture-first")
        self.assertIn("First model", str(panel.model_picker.cget("values")))
        self.assertIn("medium", panel.effort_picker.cget("values"))
        panel.provider_picker.set("OpenAI-compatible API")
        panel.provider_picker.event_generate("<<ComboboxSelected>>")
        self.assertFalse(panel.model_picker.cget("values"))
        self.assertTrue(panel.api_url.instate(["!disabled", "!readonly"]))
        panel.base_url.set("https://models.example/v1")
        panel.key_env.set("TEST_MODEL_KEY")
        with patch(catalog, return_value=(ModelOption("fixture-new", "New model", ("high",)),)) as load:
            self.invoke(panel.refresh_button, "Refresh model list")
        load.assert_called_once_with("chat-api", base_url="https://models.example/v1", key_env="TEST_MODEL_KEY")
        self.assertEqual(panel.model_id(), "fixture-new")
        self.assertEqual(panel.selected_effort(), "high")

    def test_append_comparison_shows_exact_addition_and_requires_the_visible_review(self):
        from cm1b_install.review import Review, resulting_note

        target = self.personal / "Release decisions.md"
        existing = "---\ntitle: Decisions\n---\n\n# Release decisions\n\n" + "\n".join(
            f"Existing line {i}." for i in range(50)) + "\n"
        target.write_bytes(existing.encode())
        body = "## Selected approach\n\nKeep approval separate from writing.\nKeep the previous note."
        service = Review(self.personal, root=self.desktop.state_dir)
        ident = service.queue.add("Release checklist", body, {"kind": "local"})
        self.window.deiconify()
        self.app.open_view(self.app.review)
        self.wait()
        panel = self.app.review
        panel.kind.set("Append to note")
        panel.path.set(target.name)
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.invoke(panel.preview_button, "Review changes")
        displayed = panel.body.get("1.0", "end")
        self.assertTrue(panel.banner.winfo_ismapped())
        self.assertEqual(panel.banner_action.cget("text"), "APPEND TO NOTE")
        self.assertEqual(panel.banner_path.cget("text"), target.name)
        self.assertNotIn(target.name, displayed)
        self.assertNotIn("title: Decisions", displayed)
        self.assertIn("+ New addition", displayed)
        self.assertGreater(panel.body.yview()[0], 0)
        self.assertIn("Existing line 0.", displayed)
        self.assertIn("Existing line 9.", displayed)
        self.assertIn("Append the highlighted text at the end.", panel.banner_summary.cget("text"))
        self.assertIn(body, displayed)
        self.assertLess(displayed.index("Existing line 9."), displayed.index(body))
        self.assertEqual(len(panel.body.tag_ranges("addition")), 2)
        def preview_label(short, full):
            # The sidebar and display scale affect the available reader width.
            return short if panel.reader.winfo_width() < self.app.px(465) else full

        self.invoke(panel.raw_button, preview_label("Raw", "Raw Markdown"))
        self.assertEqual(panel.body.get("1.0", "end-1c"), resulting_note(panel.plan)[0])
        self.assertFalse(panel.body.tag_ranges("markup"))
        self.invoke(panel.raw_button, preview_label("Clean", "Clean preview"))
        self.assertEqual(panel.body.get("1.0", "end"), displayed)
        self.window.geometry(f"{self.app.px(715)}x{self.app.px(635)}")
        self.app.change_language("tr")
        self.wait()
        self.assertGreater(panel.body.winfo_height(), self.app.px(74))
        self.assertIn("DOĞRULANMIŞ ÖNİZLEME", panel.origin.get())
        self.assertIn("+ Yeni ekleme", panel.body.get("1.0", "end"))
        self.assertEqual(panel.banner_action.cget("text"), "MEVCUT NOTA EKLE")
        self.window.geometry(f"{self.app.px(1180)}x{self.app.px(768)}")
        self.app.change_language("en")
        self.wait()
        self.assertEqual(target.read_bytes(), existing.encode())
        self.assertTrue(panel.approve_button.instate(["!disabled"]))
        self.invoke(panel.current_button, preview_label("Current", "Full current note"))
        self.assertEqual(panel.body.get("1.0", "end-1c"), existing)
        self.assertIn("Existing line 0.", panel.body.get("1.0", "end"))
        self.assertNotIn("Keep approval", panel.body.get("1.0", "end"))
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        panel.approve()
        self.assertEqual(service.queue.read()["drafts"][ident]["status"], "pending")
        self.invoke(panel.current_button, "Show result")
        self.assertTrue(panel.approve_button.instate(["!disabled"]))
        panel.kind.set("Create note")
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertIsNone(panel.plan)
        self.assertNotIn("Existing line", panel.body.get("1.0", "end"))
        panel.kind.set("Append to note")
        self.invoke(panel.preview_button, "Review changes")
        self.invoke(panel.approve_button, "Approve")
        self.assertEqual(target.read_bytes(), existing.encode())
        self.invoke(panel.save_button, "Save")
        written = target.read_text(encoding="utf-8")
        self.assertIn("Existing line 9.", written)
        self.assertEqual(written.count(body), 1)

    def test_guarded_refresh_replaces_unverified_titles_without_exposing_stale_content(self):
        from dataclasses import replace
        from cm1b_install.review import Draft, Preview

        panel = self.open_review_fixture()
        row = Draft("guarded:" + "a" * 24, "Archive draft aaaaaaaa", "pending", "Guarded archive",
                    "wiki/research/Capture.md", verified=False, excerpt="A fixture must stay hidden.")
        panel.render_rows([row], "Archive verification required.")
        self.assertIn("Opening the draft", panel.body.get("1.0", "end"))
        self.assertNotIn("fixture must stay hidden", panel.body.get("1.0", "end"))
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertTrue(panel.preview_button.instate(["!disabled"]))
        verified = replace(row, title="Release compatibility", verified=True, fingerprint=("proof", "source"),
                           excerpt="Check the verified package on a fresh system.")
        panel.render_rows([verified], "")
        self.assertEqual(panel.title.get(), "Release compatibility")
        self.assertIn("verified package", panel.body.get("1.0", "end"))
        self.assertTrue(panel.preview_button.instate(["!disabled"]))
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        ready = Preview(row.id, verified.title, "Exact addition", "new", row.path, None, "confirmed")
        with patch.object(panel, "service") as service:
            service.return_value.preview.return_value = ready
            self.invoke(panel.preview_button, "Review changes")
        self.assertTrue(panel.approve_button.instate(["!disabled"]))
        revised = replace(verified, fingerprint=("revised", "source"))
        panel.render_rows([revised], "")
        self.assertIsNone(panel.plan)
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertNotIn("Exact addition", panel.body.get("1.0", "end"))
        panel.render_rows([replace(row, excerpt="")], "The archive requires verification.")
        self.assertNotIn("verified package", panel.body.get("1.0", "end"))
        self.assertEqual(panel.title.get(), "Archive draft aaaaaaaa")
        self.assertTrue(panel.approve_button.instate(["disabled"]))

    def test_archive_read_and_comparison_can_recover_when_listing_was_rejected(self):
        from cm1b_install.review import Draft, Preview

        panel = self.open_review_fixture()
        row = Draft("guarded:" + "0" * 24, "Archive draft 00000000", "pending", "Guarded archive",
                    "", verified=False, excerpt="Unverified text must stay hidden")
        local = Draft("local", "Local fixture", "pending", "Local draft", "Inbox/Local.md", "Local text.")
        panel.render_rows([local, row], "Archive verification was unavailable.")
        self.assertEqual(str(panel.path_picker.cget("state")), "normal")
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertNotIn("Unverified text", panel.body.get("1.0", "end"))
        path = "wiki/research/Release notes.md"
        body = "Two checks belong in the upgrade guide.\n\n## Release notes\n\nVerify both checks."
        with patch.object(panel, "service") as service:
            review = service.return_value
            review.open_archive.return_value = replace(row, title="Release notes", body=body, path=path,
                                                       verified=True, recommendation="new")
            panel.list.selection_set(row.id)
            self.window.update()
            self.wait()
            review.open_archive.assert_called_once()
            self.assertEqual(review.open_archive.call_args.args[0].id, row.id)
            self.assertIn("Two checks", panel.body.get("1.0", "end"))
            self.assertEqual(panel.path.get(), path)
            self.assertIn("Create a new note at the path below.", panel.destination_hint.get())
            self.assertTrue(panel.approve_button.instate(["disabled"]))
            panel.path.set("wiki/research/Upgrade guide.md")
            path = panel.path.get()
            panel.render_rows([local, row], "Archive listing failed again.")
            self.assertEqual(panel.path.get(), path)
            self.assertNotIn("Two checks", panel.body.get("1.0", "end"))
            ready = Preview(row.id, "Release notes", body, "new", path, None, "confirmation")
            read_only = replace(ready, confirmation=None)
            review.preview.side_effect = [read_only, ready]
            self.invoke(panel.preview_button, "Review changes")
            self.assertEqual(panel.plan, read_only)
            self.assertTrue(panel.approve_button.instate(["disabled"]))
            self.assertIn("Verify its setup to enable approvals.", panel.meta.get())
            self.assertIn("Two checks", panel.body.get("1.0", "end"))
            self.invoke(panel.preview_button, "Review changes")
            self.assertEqual(review.preview.call_args.args, (row.id, "new", path))
            self.assertEqual(review.preview.call_count, 2)
            self.assertIn("at the next maintenance", panel.meta.get())
            self.assertIn("cancel", review.preview.call_args.kwargs)
            self.assertIn("Two checks", panel.body.get("1.0", "end"))
            self.assertTrue(panel.approve_button.instate(["!disabled"]))
            panel.path.set("wiki/research/Another note.md")
            self.assertIsNone(panel.plan)
            self.assertTrue(panel.approve_button.instate(["disabled"]))
            review.approve.assert_not_called()

    def test_late_preview_cannot_approve_another_selected_draft(self):
        from cm1b_install.review import Draft, Preview

        panel = self.open_review_fixture()
        first = Draft("guarded:" + "1" * 24, "First decision", "pending", "Guarded archive",
                      "wiki/research/First.md", excerpt="First excerpt")
        second = Draft("guarded:" + "2" * 24, "Second decision", "pending", "Guarded archive",
                       "wiki/research/Second.md", excerpt="Second excerpt")
        panel.render_rows([first, second], "")
        released = Event()
        self.addCleanup(released.set)
        plan = Preview(first.id, first.title, "First exact content", "new", first.path, None, "confirmed")
        with patch.object(panel, "service") as service:
            def delayed(*args, cancel):
                self.assertTrue(cancel.wait(4) or released.wait(4))
                return plan

            service.return_value.preview.side_effect = delayed
            service.return_value.open_archive.return_value = replace(second, body="Second verified content")
            panel.preview()
            self.assertFalse(self.app.busy)
            self.assertIsNotNone(panel.read_cancel)
            panel.list.selection_set(second.id)
            panel.select()
            released.set()
            self.wait()
            self.assertEqual(panel.selected_id, second.id)
            self.assertIsNone(panel.plan)
            self.assertTrue(panel.approve_button.instate(["disabled"]))
            self.assertIn("Second verified content", panel.body.get("1.0", "end"))
            self.assertNotIn("First exact content", panel.body.get("1.0", "end"))
            self.assertNotIn("Verifying the draft", self.app.feedback.get())
            service.return_value.approve.assert_not_called()

    def test_one_click_opens_latest_draft_without_freezing_navigation_or_reordering_rows(self):
        from cm1b_install.review import Draft

        app, panel, root = self.app, self.app.review, self.window
        # This test controls the draft list directly. The archive refresh race
        # has a separate test that supplies a complete provider fixture.
        root.after_cancel(app.review_timer)
        root.deiconify()
        app.open_view(panel)
        self.wait()
        local = Draft("local", "Local fixture", "pending", "Local draft", "Inbox/Local.md", "Local text.")
        first = Draft("guarded:" + "a" * 24, "First item", "pending", "Guarded archive", "", verified=False)
        second = Draft("guarded:" + "b" * 24, "Second item", "pending", "Guarded archive", "", verified=False)
        panel.render_rows([local, first, second], "")
        started, cancelled = Event(), Event()
        prior_order = panel.list.get_children()

        def click(draft):
            panel.list.see(draft.id)
            root.update_idletasks()
            left, top, width, height = panel.list.bbox(draft.id, "#0")
            x, y = left + width // 2, top + height // 2
            self.assertEqual(panel.list.identify_row(y), draft.id)
            panel.list.event_generate("<ButtonPress-1>", x=x, y=y)
            panel.list.event_generate("<ButtonRelease-1>", x=x, y=y)
            root.update()

        def open_draft(row, *, cancel):
            if row == first:
                started.set()
                if cancel.wait(5):
                    cancelled.set()
                return replace(first, title="Should never show", body="Private stale reply", verified=True)
            path = "wiki/research/Release checklist.md"
            return replace(second, title="A title that would otherwise reorder the list", verified=True,
                           body="The selected draft opens immediately after verification.", path=path,
                           suggestions=(path,), recommendation="existing")

        with patch.object(panel, "service") as service:
            service.return_value.open_archive.side_effect = open_draft
            root.update()
            click(first)
            deadline = time.monotonic() + 5
            while not started.is_set():
                root.update()
                self.assertLess(time.monotonic(), deadline, (panel.list.selection(), panel.selected_id))
                time.sleep(0.01)
            self.assertEqual(panel.selected_id, first.id)
            self.assertFalse(app.busy)
            click(second)
            self.wait()
            self.assertTrue(cancelled.is_set())
            self.assertEqual(panel.selected_id, second.id)
            self.assertEqual(panel.list.get_children(), prior_order)
            self.assertIn("selected draft opens", panel.body.get("1.0", "end"))
            self.assertNotIn("Private stale reply", panel.body.get("1.0", "end"))
            self.assertIn("Add this text to the selected note.", panel.destination_hint.get())
            self.assertEqual(panel.kind.get(), "Append to note")
            self.assertTrue(panel.approve_button.instate(["disabled"]))
            service.return_value.approve.assert_not_called()

    def test_batch_draft_opens_with_exact_destination_and_no_second_provider_call(self):
        from cm1b_install.review import Draft, Preview

        panel = self.open_review_fixture()
        key = "guarded:" + "a" * 24
        path = "wiki/research/Build evidence.md"
        body = "Retain the signed build evidence with its checksum."
        preview = Preview(key, "Build evidence", body, "new", path, None, "a" * 64)
        draft = Draft(key, preview.title, "pending", "Guarded archive", path, body,
                      recommendation="new", suggested_preview=preview, fingerprint=("proof", "source"))
        panel.render_rows([draft], "")
        self.assertEqual(panel.plan, preview)
        self.assertTrue(panel.approve_button.instate(["!disabled"]))
        self.assertIn(path, panel.banner_path.cget("text"))
        self.assertNotIn(path, panel.body.get("1.0", "end"))
        self.assertIn(body, panel.body.get("1.0", "end"))
        with patch.object(panel, "service") as service:
            self.invoke(panel.preview_button, "Review changes")
            service.assert_not_called()
        panel.path.set("wiki/research/Another destination.md")
        self.assertIsNone(panel.plan)
        self.assertTrue(panel.approve_button.instate(["disabled"]))

    def test_same_archive_refresh_keeps_body_and_blocks_approval_until_checked(self):
        from cm1b_install.review import Draft, Preview

        panel = self.open_review_fixture()
        key = "guarded:" + "b" * 24
        path = "wiki/research/Verification.md"
        body = "Retain the verification results with each build."
        preview = Preview(key, "Verification", body, "new", path, None, "b" * 64)
        row = Draft(key, "Verification", "pending", "Guarded archive", path, body,
                    recommendation="new", suggested_preview=preview, fingerprint=("proof", "source"))
        pending = Draft(key, "Pending draft", "pending", "Guarded archive", path, verified=False)
        panel.authority = panel.signature = ("same",)
        panel.render_rows([row], "")
        entered, finish = Event(), Event()

        def listing(**_):
            entered.set()
            finish.wait(8)
            return [row], "", True

        with patch.object(panel, "service") as service:
            service.return_value.guarded.signature.return_value = panel.signature
            service.return_value.guarded.maintenance_holds.return_value = (2, 1)
            service.return_value.list_cached.return_value = ([pending], "")
            service.return_value.list_checked.side_effect = listing
            panel.refresh(force=True)
            end = time.monotonic() + 5
            while not entered.is_set() and time.monotonic() < end:
                self.window.update()
                time.sleep(0.01)
            try:
                self.assertTrue(entered.is_set())
                self.assertIn(body, panel.body.get("1.0", "end"))
                self.assertIn("Content 2 · Source 1", panel.hold_status.cget("text"))
                self.assertTrue(panel.approve_button.instate(["disabled"]))
            finally:
                finish.set()
                self.wait()
            self.assertIn(body, panel.body.get("1.0", "end"))
            self.assertTrue(panel.approve_button.instate(["!disabled"]))

    def test_receipt_refresh_does_not_blank_a_previously_read_draft(self):
        from cm1b_install.review import Draft

        panel = self.open_review_fixture()
        key = "guarded:" + "b" * 24
        title, body = "Release verification", "Keep a verification receipt for each deployment."
        row = Draft(key, title, "pending", "Guarded archive", "Inbox/Release.md", body,
                    fingerprint=("proof", "source"), recommendation="new")
        panel.authority = (1, 2, 3, 4, 5, 6)
        panel.signature = (*panel.authority, "old receipt")
        panel.render_rows([row], "")
        cached = replace(row, title="Cached draft", body="", verified=False)
        checked = replace(cached, verified=True)
        running, done = Event(), Event()

        def list_guarded(**_):
            running.set()
            done.wait(4)
            return [checked], "", True

        with patch.object(panel, "service") as service:
            service.return_value.guarded.signature.return_value = (*panel.authority, "new receipt")
            service.return_value.guarded.maintenance_holds.return_value = (1, 0)
            service.return_value.list_cached.return_value = ([cached], "")
            service.return_value.list_checked.side_effect = list_guarded
            panel.refresh()
            try:
                deadline = time.monotonic() + 5
                while not running.is_set() and time.monotonic() < deadline:
                    self.window.update()
                    time.sleep(0.01)
                self.assertTrue(running.is_set())
                self.assertIn(body, panel.body.get("1.0", "end"))
            finally:
                done.set()
                self.wait()
            self.assertIn(body, panel.body.get("1.0", "end"))
            service.return_value.open_archive.assert_not_called()
            service.return_value.guarded.signature.return_value = (99, 2, 3, 4, 5, 6, "new receipt")
            service.return_value.guarded.maintenance_holds.return_value = (0, 0)
            service.return_value.list_checked.side_effect = None
            service.return_value.list_checked.return_value = (
                [cached], "The archive setup changed after verification.", False)
            panel.refresh()
            self.wait()
        self.assertNotIn(body, panel.body.get("1.0", "end"))
        self.assertTrue(panel.approve_button.instate(["disabled"]))
        self.assertFalse(panel.hold_status.winfo_manager())

    def test_window_close_cancels_the_inflight_comparison(self):
        from cm1b_install.review import Draft

        panel = self.open_review_fixture()
        row = Draft("guarded:" + "c" * 24, "Proposed release note", "pending", "Guarded archive",
                    "Inbox/Release.md", "Publish after the integrity check.")
        panel.render_rows([row], "")
        started, cancelled = Event(), Event()

        def blocking_preview(*_, cancel):
            started.set()
            if cancel.wait(4):
                cancelled.set()
            raise RuntimeError("Closed test preview")

        with patch.object(panel, "service") as service:
            service.return_value.preview.side_effect = blocking_preview
            panel.preview()
            self.assertTrue(started.wait(2))
            self.assertFalse(self.app.busy)
            with patch.object(self.window, "destroy", wraps=panel.cancel_read) as destroy:
                self.app.close()
            destroy.assert_called_once()
            self.assertTrue(cancelled.wait(2))
        self.assertIsNone(panel.read_cancel)

    def test_native_window_states_and_responsive_review_layout(self):
        root = self.window
        root.deiconify()

        def settled(phase, check):
            deadline = time.monotonic() + 8
            while True:
                root.update()
                if check():
                    break
                self.assertLess(time.monotonic(), deadline, (phase, root.state(), root.wm_geometry()))
                time.sleep(0.02)

        settled("open", root.winfo_ismapped)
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
        settled("short window", lambda: self.app.compact is True and panel.stacked is False)
        assert_actions_inside()
        self.assertEqual(int(self.app.navigation[panel].grid_info()["row"]), 0)
        root.geometry(f"{self.app.px(715)}x{self.app.px(748)}")
        root.update_idletasks()
        root.update()
        assert_actions_inside()
        root.geometry(f"{self.app.px(715)}x{self.app.px(830)}")
        root.update()
        # Some displays cap the requested height. Check the real viewport and
        # ensure the preview stays usable in whichever arrangement fits.
        self.assertLess(panel.panes.winfo_width(), self.app.px(705))
        self.assertIs(panel.stacked, panel.panes.winfo_height() >= self.app.px(410))
        assert_actions_inside()
        root.geometry(f"{self.app.px(980)}x{self.app.px(690)}+0+25")
        settled("wide window", lambda: self.app.compact is False and panel.stacked is False)
        assert_actions_inside()
        self.assertEqual(int(self.app.navigation[panel].grid_info()["column"]), 0)
        panel.body.focus_force()
        root.update()
        panel.body.event_generate("<Control-KeyPress-Tab>")
        settled("keyboard opens integrations", lambda: self.app.navigation[self.app.integrations].instate(["selected"]))
        root.event_generate("<Control-KeyPress-Tab>")
        settled("keyboard opens drafts", lambda: self.app.navigation[panel].instate(["selected"]))

        windowing = root.tk.call("tk", "windowingsystem")
        if windowing == "x11":
            root.attributes("-zoomed", True)
            settled("maximize", lambda: bool(root.attributes("-zoomed")))
            root.attributes("-zoomed", False)
            settled("restore", lambda: not root.attributes("-zoomed"))
        else:
            root.state("zoomed")
            settled("maximize", lambda: root.state() == "zoomed")
            root.state("normal")
            settled("restore", lambda: root.state() == "normal")
        root.iconify()
        settled("minimize", lambda: root.state() == "iconic")
        root.deiconify()
        settled("restore from minimized", root.winfo_ismapped)
        windowed_size = root.winfo_width(), root.winfo_height()
        self.app.fullscreen_button.invoke()
        # On Aqua the flag can change while AppKit is still resizing the window.
        settled("full screen", lambda: bool(root.attributes("-fullscreen")) and (
            windowing != "aqua" or (root.winfo_width(), root.winfo_height()) != windowed_size))
        self.assertEqual(self.app.fullscreen_button.cget("text"), "Exit full screen")
        self.assertTrue(self.app.review.body.winfo_ismapped())
        if windowing == "aqua":
            # The geometry and style flag arrive before the native Spaces
            # animation is over. AppKit ignores a reversal during that animation.
            animation = Event()
            root.after(2000, animation.set)
            settled("native full screen animation", animation.is_set)
        fullscreen_size = root.winfo_width(), root.winfo_height()
        self.app.exit_fullscreen()
        settled("exit full screen", lambda: not root.attributes("-fullscreen") and (
            windowing != "aqua" or (root.winfo_width(), root.winfo_height()) != fullscreen_size))
        self.assertEqual(self.app.fullscreen_button.cget("text"), "Full screen")
        self.assertEqual(self.callback_errors, [])

    def test_slow_archive_keeps_local_drafts_available_and_drops_a_cancelled_vault(self):
        from cm1b_install.review import Draft

        app, panel, window = self.app, self.app.review, self.window
        local = Draft("local", "Local fixture", "pending", "Local draft", "Inbox/Local.md", "Local text.")
        cached = Draft("guarded:first", "Cached fixture", "pending", "Guarded archive", "Inbox/Old.md", verified=False)
        result = Draft("guarded:late", "Late archive reply", "pending", "Guarded archive", "Inbox/Late.md")
        started, cancelled = Event(), Event()
        calls = []
        testcase = self

        class Archive:
            def signature(self):
                return ("synthetic",)

            def maintenance_holds(self):
                return 6, 1

        class Service:
            def __init__(self, vault):
                self.guarded = Archive() if vault == testcase.personal else None

            def list_cached(self):
                return ([local, cached] if self.guarded else []), ""

            def list_checked(self, *, cancel):
                calls.append("guarded")
                started.set()
                if cancel.wait(7):
                    cancelled.set()
                return [local, result], "", True

            def open_archive(self, draft, *, cancel):
                calls.append("read")
                testcase.assertEqual(draft.id, cached.id)
                testcase.assertTrue(cancelled.is_set())
                return replace(draft, title="Read fixture", body="Verified content from the selected source.",
                               verified=True, fingerprint=("body", "source"))

        def until(predicate):
            deadline = time.monotonic() + 5
            while not predicate():
                window.update()
                self.assertLess(time.monotonic(), deadline, panel.meta.get())
                time.sleep(.01)
            window.update()

        window.after_cancel(app.review_timer)
        app.review_timer = window.after(60000, app.poll_reviews)
        window.deiconify()
        until(lambda: not panel.polling)
        with patch.object(panel, "service", side_effect=Service):
            app.open_view(panel)
            until(started.is_set)
            self.assertFalse(app.busy)
            self.assertTrue(panel.winfo_ismapped())
            self.assertFalse(app.integrations.winfo_ismapped())
            self.assertEqual(app.page_takefocus(str(app.integrations), "1", str(app.apps)), "0")
            self.assertEqual(set(panel.rows), {local.id, cached.id})
            self.assertIn("Content 6 · Source 1", panel.hold_status.cget("text"))
            panel.list.selection_set(cached.id)
            window.update()
            self.assertFalse(app.busy)
            until(lambda: not panel.polling and not app.busy and panel.read_cancel is None)
            self.assertIn("Verified content", panel.body.get("1.0", "end"))
            self.assertTrue(panel.approve_button.instate(["disabled"]))
            self.assertEqual(calls, ["guarded", "read"])
            started.clear()
            cancelled.clear()
            panel.refresh(force=True)
            until(started.is_set)
            panel.list.selection_set(local.id)
            window.update()
            self.assertTrue(panel.preview_button.instate(["!disabled"]))
            app.open_view(app.integrations)
            window.update()
            self.assertTrue(app.integrations.winfo_ismapped())
            self.assertFalse(panel.winfo_ismapped())
            self.assertEqual(app.page_takefocus(str(panel), "1", str(panel.body)), "0")
            start = str(app.navigation[app.integrations])
            current = str(window.tk.call("tk_focusNext", start))
            visited = {start}
            while current not in visited:
                self.assertFalse(current.startswith(str(panel) + "."))
                visited.add(current)
                current = str(window.tk.call("tk_focusNext", current))
            self.assertIn(str(app.apps), visited)
            app.open_view(panel)
            panel.refresh(force=True)
            self.assertEqual(calls, ["guarded", "read", "guarded"])
            self.select_vault(self.project)
            until(lambda: cancelled.is_set() and not panel.polling)
            self.assertEqual(panel.rows, {})
            self.assertFalse(panel.hold_status.winfo_ismapped())
            self.assertNotIn("Local text", panel.body.get("1.0", "end"))
        self.assertEqual(self.callback_errors, [])

    def test_automatic_connections_are_off_in_sandbox_and_fit_narrow_windows(self):
        app, root = self.app, self.window
        root.geometry("690x600+10+10")
        root.deiconify()
        app.open_view(app.updates)
        self.wait()
        panel = app.updates
        self.assertIn("disabled", panel.follow_check.state())
        self.assertTrue(panel.follow_check.winfo_ismapped())
        panel.follow_check.invoke()
        self.assertFalse(panel.follow.get())
        self.assertIsNone(panel.connection_timer)
        self.assertLessEqual(panel.follow_check.winfo_y() + panel.follow_check.winfo_height(),
                             panel.winfo_height())
        self.assertFalse((self.desktop.state_dir / "desktop/connection-updates.json").exists())

    def test_route_buttons_cover_only_actionable_rows_and_keep_the_saved_vault(self):
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        item = next(i for i, (c, _) in app.rows.items() if c.kind == "codex")
        client, current = app.rows[item]
        self.assertNotIn(item, app.route_buttons)
        legacy = client.config.read_bytes().replace(b"[mcp_servers.CM1B", b"[mcp_servers.cm1b")
        client.config.write_bytes(legacy)
        app.set_vault(self.project)
        app.refresh()
        self.wait()
        self.assertEqual(app.route_buttons[item].cget("text"), "Update")
        self.assertTrue(all(app.rows[i][0].installed and app.rows[i][1].state != "Disabled"
                            for i in app.route_buttons))
        app.route_buttons[item].invoke()
        self.choose_connection("Go back")
        self.assertEqual(client.config.read_bytes(), legacy)
        app.route_buttons[item].invoke()
        self.choose_connection("Rename to CM1B")
        self.assertEqual(app.rows[item][1].vault, current.vault)
        self.assertEqual(app.vault, self.project)
        self.assertNotIn(item, app.route_buttons)
        self.assertIn(b"[mcp_servers.CM1B]", client.config.read_bytes())

    def test_current_registration_and_live_session_have_distinct_actions(self):
        app = self.app
        app.open_view(app.integrations)
        self.window.deiconify()
        self.wait()
        for language in ("en", "tr"):
            app.change_language(language)
            self.wait()
            self.window.geometry("690x600")
            self.wait()
            for kind in ("hermes", "codex"):
                client = self.select_app(kind)
                item, _, status = app.selected()
                current = replace(status, vault=app.vault, state="Connected", upgrade_available=False,
                                  name_update=False, last_other_version="", active_version="")
                app.rows[item] = client, current
                app.render_controls()
                self.window.update()
                self.assertIn(app.package_version, app.hint.get())
                button = app.session_button
                self.assertTrue(button.winfo_ismapped(), kind)
                self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                self.assertLessEqual(button.winfo_x() + button.winfo_width(), app.actions.winfo_width())
                panel = app.actions.master
                self.assertLessEqual(app.capture_button.winfo_rooty() + app.capture_button.winfo_height(),
                                     panel.winfo_rooty() + panel.winfo_height())
                self.assertTrue(app._config_entry.winfo_ismapped())
                self.assertGreater(app._config_entry.winfo_width(), app.px(100))
                self.assertLessEqual(app.config.winfo_rooty() + app.config.winfo_height(),
                                     app.actions.winfo_rooty())
                if kind == "hermes":
                    app.rows[item] = client, replace(current, last_other_version="1.32.2")
                    app.render_controls()
                    self.window.update()
                    self.assertEqual(app.primary.cget("text"), app.t("Restart service…"))
                    self.assertFalse(button.winfo_ismapped())
                    self.assertGreaterEqual(app.disable.winfo_width(), app.disable.winfo_reqwidth())
                if kind == "codex":
                    with patch.object(app, "apply") as apply:
                        button.invoke()
                        self.choose_connection("Go back")
                        apply.assert_not_called()
                        button.invoke()
                        self.choose_connection("Refresh settings")
                        self.assertEqual(apply.call_args.args[1].operation, "refresh_profile")
                    app.rows[item] = client, replace(current, last_other_version="1.32.2")
                    app.render_controls()
                    self.assertIn("1.32.2", app.hint.get())
                    self.assertFalse(app.has_gateway_action)
                self.window.update()
                self.assertLessEqual(app.capture_button.winfo_rooty() + app.capture_button.winfo_height(),
                                     panel.winfo_rooty() + panel.winfo_height())

    def test_codex_cli_does_not_mask_an_old_desktop_session(self):
        from cm1b_install.desktop.codex_restart import Host
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        client = self.select_app("codex")
        item, _, status = app.selected()
        hosts = (Host("Desktop", 124, 120, "1.32.2"),)
        current = replace(status, state="Connected", upgrade_available=False, active_version=app.package_version,
                          codex_hosts=hosts,
                          sessions=(("Desktop", "1.32.2"), ("CLI", app.package_version)))
        old = replace(current, upgrade_available=True)
        with patch("cm1b_install.desktop.auto_connections.refresh_one", return_value=current) as save, \
                patch("cm1b_install.desktop.runtime_status.observe", return_value=[(client, current)]), \
                patch("cm1b_install.desktop.codex_restart.switch", return_value="opening") as switch:
            for choice in ("Go back", "Save for later", "Restart now"):
                app.rows[item] = client, old
                app.render_controls()
                app.use_route(item)
                self.assertEqual(app.connection_prompt.versions.fields[0][1].cget("text"), "1.32.2")
                self.choose_connection(choice)
                if choice == "Go back":
                    save.assert_not_called()
                    switch.assert_not_called()
                    continue
                self.assertIn(item, app.updates.pending_paths())
                if choice == "Save for later":
                    self.assertIsNone(app.connection_prompt)
                    self.assertIn("1.32.2", app.hint.get())
                    switch.assert_not_called()
                else:
                    switch.assert_called_once_with(app.desktop, client, current, hosts, consent=True)
            self.assertEqual(save.call_count, 2)

    def test_same_release_codex_can_save_now_and_restart_only_the_old_desktop_later(self):
        from cm1b_install.desktop.codex_restart import Host
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        client = self.select_app("codex")
        item, _, status = app.selected()
        version = app.package_version
        gui = Host("Desktop", 23, 10, version, "previous")
        cli = Host("CLI", 44, 12, version)
        current = replace(status, state="Connected", upgrade_available=False, active_version=version,
                          codex_hosts=(gui, cli), sessions=(("Desktop", version), ("CLI", version)),
                          previous_package=("Desktop",))
        app.rows[item] = client, replace(current, upgrade_available=True)
        app.render_controls()
        with patch("cm1b_install.desktop.auto_connections.refresh_one", return_value=current) as save, \
                patch("cm1b_install.desktop.runtime_status.observe", return_value=[(client, current)]), \
                patch("cm1b_install.desktop.codex_restart.switch", return_value="changed") as switch:
            app.use_route(item)
            prompt = app.connection_prompt
            self.assertEqual(prompt.buttons["Save for later"].cget("style"), "Primary.TButton")
            self.assertIn("Restart now", prompt.buttons)
            self.assertNotIn("Refresh CLI now", prompt.buttons)
            self.choose_connection("Save for later")
            save.assert_called_once()
            switch.assert_not_called()
            self.assertIn(item, app.updates.pending_paths())
            live, saved = app.version_fields(client, current)
            self.assertEqual(live[0], app.t("In use · Desktop"))
            self.assertIn(version, live[1])
            self.assertIn(version, saved[1])
            self.assertNotEqual(live[1], saved[1])
            app.session_button.invoke()
            self.choose_connection("Later")
            switch.assert_not_called()
            app.session_button.invoke()
            self.choose_connection("Restart now")
            switch.assert_called_once_with(app.desktop, client, current, (gui,), consent=True)
        app.rows[item] = client, replace(current, previous_package=(), codex_hosts=(cli,))
        app.render_controls()
        self.assertNotIn(item, app.updates.pending_paths())

    def test_restart_after_deferral_includes_only_confirmed_codex_hosts(self):
        from cm1b_install.desktop.codex_restart import Host
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        client = self.select_app("codex")
        item, _, status = app.selected()
        cli, gui = Host("CLI", 42, 5, "1.32.2"), Host("Desktop", 51, 7, "1.32.2")
        for hosts, label in (((cli,), "Refresh CLI now"), ((gui,), "Restart now"),
                             ((cli, gui), "Restart and refresh")):
            current = replace(status, sessions=tuple((h.kind, h.version) for h in hosts), codex_hosts=hosts)
            app.rows[item] = client, current
            app.render_controls()
            with patch("cm1b_install.desktop.codex_restart.switch", return_value="changed") as switch:
                app.session_button.invoke()
                self.choose_connection("Later")
                switch.assert_not_called()
                app.session_button.invoke()
                self.choose_connection(label)
                switch.assert_called_once_with(app.desktop, client, current, hosts, consent=True)
        app.rows[item] = client, replace(current, sessions=(("CLI", "1.32.2"),), codex_hosts=())
        app.render_controls()
        app.session_button.invoke()
        self.assertNotIn("Restart now", app.connection_prompt.buttons)
        self.assertNotIn("Refresh CLI now", app.connection_prompt.buttons)

    def test_deferred_hermes_restart_survives_a_busy_shared_gateway(self):
        from cm1b_install.desktop.gateway_restart import SharedGateway
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        app.change_language("tr")
        self.wait()
        client = self.select_app("hermes")
        item, _, status = app.selected()
        current = replace(status, state="Connected", vault=app.vault, upgrade_available=False,
                          last_other_version="1.32.1", sessions=(("Demo", "1.32.1"),))
        app.rows[item] = client, replace(current, upgrade_available=True)
        app.render_controls()
        shared = SharedGateway(6, "first-scope")
        later = SharedGateway(6, "next-scope")
        with patch("cm1b_install.desktop.auto_connections.refresh_one", return_value=current), \
                patch("cm1b_install.desktop.runtime_status.observe", return_value=[(client, current)]), \
                patch("cm1b_install.desktop.window.client_status", return_value=current), \
                patch("cm1b_install.desktop.gateway_restart.restart_gateway",
                      side_effect=[shared, "busy", later, "restarted"]) as restart, \
                patch.object(app, "desktop", replace(self.desktop, sandbox=None)):
            app.use_route(item)
            self.assertIn("kapatıp açmak yeterli olmaz", app.connection_prompt.description.cget("text"))
            self.choose_connection("Update only")
            restart.assert_not_called()
            self.assertIn(item, app.updates.pending_paths())
            app.open_view(app.updates)
            app.open_view(app.integrations)
            self.wait()
            for ticket in (shared, later):
                app.primary.invoke()
                self.assertIn("ağ geçidi", app.connection_prompt.heading.cget("text"))
                self.choose_connection("Restart service")
                self.assertIn("6 profil", app.connection_prompt.heading.cget("text"))
                action = app.connection_prompt.description.cget("text")
                self.assertIn("ağ geçidi açık kalır", action)
                self.assertIn("Tüm işler bitince", action)
                self.choose_connection("Restart shared service")
                restart.assert_called_with(client.config.parent, consent=True, shared_scope=ticket.scope)
                if ticket == shared:
                    self.assertIn("Ağ geçidi açık kaldı", app.feedback.get())
                    self.assertIn(item, app.updates.pending_paths())
                    self.assertIsNone(app._gateway_refresh)
            self.assertEqual(restart.call_count, 4)
            self.assertIsNotNone(app._gateway_refresh)

    def test_codex_switch_checks_actual_versions_after_the_request(self):
        from cm1b_install.desktop.codex_restart import Host
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        client = self.select_app("codex")
        item, _, status = app.selected()
        hosts = (Host("CLI", 3, 1, "1.32.2"), Host("Desktop", 5, 2, "1.32.2"))
        old = replace(status, sessions=(("Desktop", "1.32.2"), ("CLI", "1.32.2")), codex_hosts=hosts)
        new = replace(status, sessions=(("Desktop", app.package_version), ("CLI", app.package_version)))
        pending = replace(status, sessions=(("CLI", app.package_version),))
        scheduled = []
        after = self.window.after

        def defer(delay, callback=None, *args):
            if delay == 10000 and getattr(callback, "__name__", "") == "verify":
                scheduled.append(callback)
                return None
            return after(delay, callback, *args)

        with patch.object(self.window, "after", side_effect=defer), \
                patch("cm1b_install.desktop.codex_restart.switch", return_value="both") as switch, \
                patch("cm1b_install.desktop.window.client_status", return_value=status), \
                patch("cm1b_install.desktop.runtime_status.observe") as observe:
            for expected in (pending, replace(new, previous_package=("Desktop",)), new):
                observe.return_value = [(client, expected)]
                app.rows[item] = client, old
                app.render_controls()
                app.session_button.invoke()
                self.choose_connection("Restart and refresh")
                switch.assert_called_with(app.desktop, client, old, hosts, consent=True)
                self.assertNotIn("Codex is using", app.feedback.get())
                scheduled.pop()()
                self.wait()
                self.assertEqual(app.rows[item][1].sessions, expected.sessions)
                self.assertIn("Codex is using" if expected is new else "Not verified yet", app.feedback.get())

    def test_gateway_restart_requires_consent_and_is_scoped_to_selected_profile(self):
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        client = self.select_app("hermes")
        item, _, status = app.selected()
        active = replace(status, state="Connected", upgrade_available=False)
        app.rows[item] = client, active
        app.render_controls()
        self.assertTrue(app.has_gateway_action)
        with patch("cm1b_install.desktop.gateway_restart.restart_gateway", return_value="restarted") as restart, \
                patch("cm1b_install.desktop.window.client_status", return_value=active), \
                patch.object(app, "desktop", replace(self.desktop, sandbox=None)):
            self.assertTrue(app.session_button.winfo_manager())
            app.session_button.invoke()
            self.choose_connection("Keep running")
            restart.assert_not_called()
            app.session_button.invoke()
            self.choose_connection("Restart service")
            restart.assert_called_once_with(client.config.parent, consent=True)
        self.select_app("codex")
        self.assertFalse(app.has_gateway_action)

    def test_shared_restart_cancel_keeps_gateway_alive(self):
        from cm1b_install.desktop.gateway_restart import SharedGateway
        app = self.app
        with patch("cm1b_install.desktop.gateway_restart.restart_gateway") as restart:
            app.gateway_result(SharedGateway(6, "fingerprint"), saved=True)
            self.assertIn("6 profiles", app.connection_prompt.heading.cget("text"))
            self.assertIn("Connection saved", app.connection_prompt.description.cget("text"))
            self.choose_connection("Keep running")
            self.assertIn("left running", app.feedback.get())
            restart.assert_not_called()

    def test_only_live_version_mismatch_suggests_a_gateway_restart_for_current_settings(self):
        app = self.app
        client = self.select_app("hermes")
        item, _, status = app.selected()
        active = replace(status, state="Connected", upgrade_available=False, last_other_version="1.32.1")
        app.rows[item] = client, active
        app.render_controls()
        self.assertEqual(app.route_action(item).operation, "restart_gateway")
        self.assertIn(item, app.updates.pending_paths())
        for language in ("tr", "en"):
            app.change_language(language)
            self.wait()
            self.assertLessEqual(app.route_buttons[item].winfo_reqwidth(), app.route_width - 2 * app.px(10))
        app.rows[item] = client, replace(active, last_other_version="")
        app.render_controls()
        self.assertNotIn(item, app.route_buttons)
        self.assertNotIn(item, app.updates.pending_paths())

    def test_busy_connection_retries_without_full_checks_or_deadline(self):
        from cm1b_install.desktop.auto_connections import Result
        from unittest.mock import Mock
        app = self.app
        updates = app.updates
        updates.follow.set(True)
        updates.sandbox = False
        blocker = Mock()
        updates.result = Result(waiting=["Codex"], blockers=[(blocker,)])
        updates.schedule_connections(1, retry=True)
        with patch.object(app, "run") as run:
            for _ in range(3):
                self.window.after_cancel(updates.connection_timer)
                updates.update_connections()
                self.assertIsNotNone(updates.connection_timer)
            run.assert_not_called()
            blocker.is_running.return_value = False
            self.window.after_cancel(updates.connection_timer)
            updates.update_connections()
            run.assert_called_once()
            updates.schedule_connections(1, retry=True)
            updates.follow.set(False)
            updates.schedule_connections()
            self.assertIsNone(updates.connection_timer)

    def test_batch_and_row_buttons_fit_selected_rows_in_both_languages(self):
        app = self.app
        app.open_view(app.integrations)
        self.window.geometry("1024x700")
        self.window.deiconify()
        self.wait()
        ids = []
        for item, (client, status) in app.rows.items():
            if client.kind in ("hermes", "codex"):
                ids.append(item)
                app.rows[item] = client, replace(status, state="Connected", vault=self.personal,
                                                 upgrade_available=True, name_update=False)
        app.render_controls()
        self.assertEqual(len(app.batch_connections()), 2)
        for lang, label in (("tr", "Güncelle"), ("en", "Update")):
            app.change_language(lang)
            app.apps.selection_set(ids[0])
            app.apps.see(ids[0])
            self.wait()
            button = app.route_buttons[ids[0]]
            self.assertEqual(button.cget("text"), label)
            self.assertEqual(str(button.cget("style")), "RouteSelected.TButton")
            self.assertEqual(str(app.route_buttons[ids[1]].cget("style")), "Route.TButton")
            self.assertEqual(app.apps.set(ids[0], "status"), "")
            x, _, width, _ = app.apps.bbox(ids[0], "status")
            self.assertLessEqual(button.winfo_reqwidth(), button.winfo_width())
            self.assertGreaterEqual(x + width - button.winfo_x() - button.winfo_width(), app.px(8))
            self.assertTrue(app.update_all.winfo_ismapped())
            for width in (690, 1180):
                self.window.geometry(f"{app.px(width)}x{app.px(700)}")
                self.wait()
                self.assertGreaterEqual(button.winfo_x(), 0)
                self.assertLessEqual(button.winfo_x() + button.winfo_width(), app.apps.winfo_width() - app.px(8))
        with patch("cm1b_install.desktop.auto_connections.refresh_batch") as update:
            app.update_all.invoke()
            self.assertIn("Codex", app.connection_prompt.names.cget("text"))
            self.choose_connection("Go back")
            update.assert_not_called()
            update.return_value = (["Codex", "Hermes"], [], list(app.rows.values()))
            app.update_all.invoke()
            self.choose_connection("Update all")
            update.assert_called_once()

    def test_hermes_cancel_before_link_never_restarts_or_modifies_a_profile(self):
        app = self.app
        client = self.select_app("hermes")
        item, _, status = app.selected()
        before = client.config.read_bytes()
        app.rows[item] = client, replace(status, state="Connected", upgrade_available=True, profile_update=True)
        app.render_controls()
        with patch("cm1b_install.desktop.gateway_restart.restart_gateway") as restart, \
                patch("cm1b_install.desktop.auto_connections.refresh_one") as change:
            app.route_buttons[item].invoke()
            self.wait()
            self.choose_connection("Go back")
            change.assert_not_called()
            restart.assert_not_called()
        self.assertEqual(before, client.config.read_bytes())

    def test_hermes_save_and_shared_restart_are_independent_choices(self):
        from cm1b_install.desktop.gateway_restart import SharedGateway
        app = self.app
        client = self.select_app("hermes")
        item, _, status = app.selected()
        current = replace(status, state="Connected", upgrade_available=False)
        outdated = replace(current, upgrade_available=True)

        def begin():
            app.rows[item] = client, outdated
            app.render_controls()
            app.route_buttons[item].invoke()
            self.assertEqual(app.connection_prompt.path.get(), str(current.vault))

        with patch("cm1b_install.desktop.auto_connections.refresh_one", return_value=current) as save, \
                patch("cm1b_install.desktop.gateway_restart.restart_gateway",
                      side_effect=[SharedGateway(3, "scope"), "restarted"]) as restart, \
                patch("cm1b_install.desktop.window.client_status", return_value=current), \
                patch.object(app, "desktop", replace(self.desktop, sandbox=None)):
            begin()
            self.choose_connection("Update only")
            save.assert_called_once()
            restart.assert_not_called()
            begin()
            self.choose_connection("Update and restart")
            self.assertEqual(save.call_count, 2)
            self.assertIn("3 profiles", app.connection_prompt.heading.cget("text"))
            restart.assert_called_once_with(client.config.parent, consent=True)
            self.choose_connection("Restart shared service")
            restart.assert_called_with(client.config.parent, consent=True, shared_scope="scope")
            self.assertEqual(restart.call_count, 2)

    def test_manual_update_holds_automatic_check_and_keeps_the_saved_vault(self):
        app = self.app
        client = self.select_app("codex")
        item, _, current = app.selected()
        old = replace(current, upgrade_available=True)
        app.rows[item] = client, old
        app.set_vault(self.project)
        app.render_controls()
        with patch("cm1b_install.desktop.auto_connections.refresh_one", return_value=current) as save:
            app.route_buttons[item].invoke()
            self.assertEqual(app.connection_prompt.path.get(), str(current.vault))
            with patch.object(app.updates, "sandbox", False), patch.object(app.updates, "schedule_connections") as retry, \
                    patch.object(app, "run") as run:
                app.updates.follow.set(True)
                app.updates.update_connections()
                retry.assert_called_once()
                run.assert_not_called()
                app.updates.follow.set(False)
            app.set_vault(self.personal)
            self.assertIsNone(app.connection_prompt)
            save.assert_not_called()
            app.route_buttons[item].invoke()
            self.choose_connection("Update connection")
            save.assert_called_once_with(self.desktop, client, old)
            self.assertEqual(app.feedback.get(), "Codex · Connection updated.")

    def test_connection_update_message_never_assumes_the_window_is_open(self):
        app = self.app
        for language in ("tr", "en"):
            app.change_language(language)
            self.wait()
            for kind in ("codex", "claude-code", "claude-desktop", "opencode", "antigravity", "deepseek", "openclaw"):
                with self.subTest(kind=kind, language=language):
                    self.select_app("codex")
                    item, base, status = app.selected()
                    client = replace(base, kind=kind, name=kind)
                    current = replace(status, state="Connected", upgrade_available=False, name_update=False)
                    app.rows[item] = client, replace(current, upgrade_available=True)
                    app.render_controls()
                    with patch("cm1b_install.desktop.auto_connections.refresh_one", return_value=current):
                        app.use_route(item)
                        text = app.connection_prompt.description.cget("text")
                        self.choose_connection("Update connection")
                    message = "Bağlantı güncellendi." if language == "tr" else "Connection updated."
                    self.assertEqual(app.feedback.get(), f"{kind} · {message}")
                    self.assertNotRegex((text + app.hint.get()).lower(), "reopen|reload|yeniden aç|yenileyin")
                    app.rows[item] = base, status
                    app.render_controls()

    def test_inline_choice_is_safe_to_leave_and_fits_both_languages(self):
        app = self.app
        self.window.geometry(f"{app.px(690)}x{app.px(600)}")
        self.window.deiconify()
        client = self.select_app("claude-code")
        before = client.config.read_bytes() if client.config.exists() else None
        with patch("cm1b_install.desktop.window.change_integration") as change:
            for lang in ("tr", "en"):
                app.change_language(lang)
                self.wait()
                app.primary.invoke()
                self.wait()
                prompt = app.connection_prompt
                self.assertTrue(prompt.winfo_ismapped())
                self.assertFalse(app.connection_content.winfo_ismapped())
                self.assertEqual(prompt.winfo_toplevel(), self.window)
                for key, button in prompt.buttons.items():
                    self.assertEqual(button.cget("text"), app.t(key))
                    self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                    self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                         prompt.winfo_rootx() + prompt.winfo_width())
                    self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                         prompt.winfo_rooty() + prompt.winfo_height())
                app.exit_fullscreen()
                self.assertIsNone(app.connection_prompt)
                app.primary.invoke()
                app.open_view(app.updates)
                self.assertIsNone(app.connection_prompt)
                app.open_view(app.integrations)
                self.wait()
            change.assert_not_called()
        self.assertEqual(client.config.read_bytes() if client.config.exists() else None, before)

    def test_missing_connection_id_shows_one_update_and_keeps_the_saved_vault(self):
        app = self.app
        app.open_view(app.integrations)
        self.wait()
        client = self.select_app("codex")
        cfg = Configuration(client)
        entry = dict(cfg.servers["CM1B"])
        identifier = entry.pop("env")
        client.config.write_bytes(cfg.edit("CM1B", dict(entry, env={})))
        app.refresh()
        self.wait()
        self.select_app("codex")
        self.assertEqual(app.app_state.get(), "Update needed")
        self.assertEqual(len(app.updates.pending_paths()), 1)
        self.invoke(app.primary, "Update connection", choice="Update connection")
        self.assertEqual(Configuration(client).servers["CM1B"], dict(entry, env=identifier))
        self.assertEqual(app.app_state.get(), "Configured")
        self.assertFalse(app.updates.pending_paths())

    def test_codex_name_review_is_visible_and_requires_confirmation(self):
        app = self.app
        client = self.select_app("codex")
        original = client.config.read_bytes()
        legacy = original.replace(b"[mcp_servers.CM1B", b"[mcp_servers.cm1b")
        client.config.write_bytes(legacy)
        app.set_vault(self.project)
        app.refresh()
        self.wait()
        self.assertEqual(app.navigation[app.integrations].caption, "Integrations (1)")
        self.assertTrue(app.updates.paths.grid_info())
        app.updates.paths.invoke()
        self.wait()
        self.assertEqual(app.selected()[1], client)
        self.assertEqual(app.vault, self.personal)
        self.assertEqual(app.app_state.get(), "Update name")
        self.assertIn("cm1b", app.hint.get())
        self.invoke(app.primary, "Use CM1B in Codex", choice="Go back")
        self.assertEqual(client.config.read_bytes(), legacy)
        self.assertEqual(len(app.updates.pending_paths()), 1)
        self.invoke(app.primary, "Use CM1B in Codex", choice="Rename to CM1B")
        self.assertEqual(client.config.read_bytes(), original)
        self.assertEqual(app.app_state.get(), "Configured")
        self.assertFalse(app.updates.pending_paths())
        self.assertFalse(app.review_connections.winfo_manager())
        self.assertFalse(app.has_codex_name_action)
        self.assertTrue(app.check_button.winfo_manager())
        app.refresh()
        self.wait()
        self.assertFalse(app.updates.pending_paths())

    def test_update_paths_only_navigates_to_the_saved_connection(self):
        app = self.app
        item = next(i for i, (c, _) in app.rows.items() if c.kind == "hermes")
        client, status = app.rows[item]
        original = client.config.read_bytes()
        app.rows[item] = client, replace(status, upgrade_available=True)
        app.set_vault(self.project)
        app.open_view(app.updates)
        app.render_controls()
        self.assertTrue(app.updates.paths.grid_info())
        app.updates.paths.invoke()
        self.wait()
        self.assertIs(app.active_view, app.integrations)
        self.assertEqual(app.vault, status.vault)
        self.assertEqual(app.selected()[1], client)
        self.assertEqual(app.selected()[2].state, "Disabled")
        self.assertEqual(client.config.read_bytes(), original)

    def test_review_connection_badge_points_to_managed_copy_without_writing(self):
        app = self.app
        item = next(i for i, (c, _) in app.rows.items() if c.kind == "hermes")
        client, status = app.rows[item]
        original = client.config.read_bytes()
        app.rows[item] = client, replace(status, state="Connected", upgrade_available=True, profile_update=True)
        app.set_vault(self.project)
        app.render_controls()
        self.assertEqual(app.navigation[app.integrations].caption, "Integrations (1)")
        self.assertEqual(app.status_text(app.rows[item][1]), "Update needed")
        app.review_connections.invoke()
        self.wait()
        self.assertEqual(app.vault, status.vault)
        self.assertIn("your permission", app.hint.get())
        self.assertEqual(client.config.read_bytes(), original)
        app.rows[item] = client, status
        app.render_controls()
        self.assertFalse(app.review_connections.winfo_manager())
        self.assertEqual(app.navigation[app.integrations].caption, "Integrations")

    def test_updates_page_owns_its_viewport_and_sandbox_never_checks_for_releases(self):
        app = self.app
        with patch.object(app.updates.updater, "check") as fetch:
            self.window.deiconify()
            app.open_view(app.review)
            self.wait()
            app.navigation[app.updates].invoke()
            self.window.update()
            self.assertTrue(app.updates.winfo_ismapped())
            self.assertFalse(app.review.winfo_ismapped())
            self.assertFalse(app.integrations.winfo_ismapped())
            self.assertEqual([page for page in app.navigation if page.winfo_ismapped()], [app.updates])
            self.assertTrue(app.updates.check_button.instate(["disabled"]))
            app.updates.check(manual=True)
            fetch.assert_not_called()

    def test_settings_changes_language_and_persists_it_without_remapping_drafts(self):
        from cm1b_install.desktop.localization import read_language

        app, view = self.app, self.app.settings
        self.invoke(app.navigation[view], "Settings")
        expected = view.vault
        self.assertTrue(view.language_picker.instate(["readonly"]))
        view.language_picker.current(1)
        view.language_picker.event_generate("<<ComboboxSelected>>")
        self.wait()
        self.assertEqual(app.language, "tr")
        self.assertEqual(read_language(self.desktop.state_dir), "tr")
        self.assertEqual(app.navigation[view].cget("text"), "Ayarlar")
        self.assertEqual(view.language_picker.get(), "Türkçe")
        self.assertEqual(app.backup_button.cget("text"), "Yedekleme…")
        self.assertIs(app.active_view, view)
        self.assertEqual(view.vault, expected)
        app.show_pending_count(6)
        self.assertEqual(app.navigation[app.review].cget("text"), "Notlar (6)" if app.compact else "Bekleyen Notlar (6)")
        app.navigation[app.updates].configure(text="Updates (1)")
        self.assertEqual(app.navigation[app.updates].cget("text"), "Sürüm (1)" if app.compact else "Güncellemeler (1)")
        view.language_picker.current(0)
        view.language_picker.event_generate("<<ComboboxSelected>>")
        self.wait()
        self.assertEqual(app.navigation[view].cget("text"), "Settings")
        self.assertEqual(read_language(self.desktop.state_dir), "en")

    def test_backup_shortcut_shows_scope_location_and_separate_schedule_actions(self):
        from cm1b_install.maintenance import backup_folder

        app, view = self.app, self.app.settings
        with patch("cm1b_install.desktop.settings_panel.manage") as native:
            self.invoke(app.backup_button, "Daily backup…")
            self.assertIs(app.active_view, view)
            self.assertEqual(view.vault_name.get(), self.personal.name)
            expected = backup_folder(self.personal, state_root=self.desktop.state_dir / "maintenance")
            self.assertEqual(view.location.get(), str(expected))
            self.assertFalse(expected.exists())
            self.assertIn("first backup", view.location_hint.get())
            self.assertEqual(view.schedule.get(), "Off")
            self.assertIn("No backup run", view.last_backup.get())
            self.assertEqual(view.open_button.cget("text"), "Copy folder path")
            with patch.object(self.window, "clipboard_clear"), patch.object(self.window, "clipboard_append") as copy:
                self.invoke(view.open_button, "Copy folder path")
            copy.assert_called_once_with(str(expected))
            view.time.set("99:00")
            self.invoke(view.save_button, "Schedule daily backup")
            self.assertEqual(view.schedule.get(), "Off")
            self.assertIn("22:30", app.feedback.get())
            view.time.set("19:30")
            self.invoke(view.save_button, "Schedule daily backup")
            self.assertEqual(view.schedule.get(), "Daily at 19:30")
            view.time.set("20:45")
            self.invoke(app.navigation[app.integrations], "Integrations")
            self.invoke(app.backup_button, "Daily backup…")
            self.assertEqual(view.time.get(), "20:45")
            with patch("cm1b_install.desktop.settings_panel.messagebox.askyesno", return_value=False):
                self.invoke(view.off_button, "Turn off schedule")
            self.assertEqual(view.schedule.get(), "Daily at 19:30")
            with patch("cm1b_install.desktop.settings_panel.messagebox.askyesno", return_value=True):
                self.invoke(view.off_button, "Turn off schedule")
            self.assertEqual(view.schedule.get(), "Off")
            self.assertIn("Existing backups are kept", app.feedback.get())
            self.select_vault(self.project)
            self.wait()
            self.assertEqual(view.vault_name.get(), self.project.name)
            self.assertNotEqual(view.location.get(), str(expected))
        native.assert_not_called()

    def test_backup_reports_a_missing_scheduler_without_offering_to_change_a_job(self):
        app, view = self.app, self.app.settings
        with patch.object(view, "operation", side_effect=RuntimeError("Synthetic scheduler unavailable")):
            self.invoke(app.backup_button, "Daily backup…")
            self.assertIn("Schedule unavailable", view.schedule.get())
            self.assertTrue(view.location.get())
            self.assertTrue(view.save_button.instate(["disabled"]))
            self.assertTrue(view.off_button.instate(["disabled"]))
            self.assertTrue(view.reset_button.instate(["!disabled"]))

    def test_settings_wheel_burst_and_restore_keep_the_same_live_controls(self):
        self.window.deiconify()
        panel = self.app.settings
        self.app.open_view(panel)
        self.wait()
        self.assertGreater(panel._max_scroll(), 0)
        start = panel.language_picker.winfo_rooty()
        def settle():
            deadline = time.monotonic() + 5
            self.window.update()
            while panel._scroll_job is not None or not panel.language_picker.winfo_viewable():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
                self.window.update()

        notch = 3 if panel._windowing == "aqua" else 120
        for delta in [-notch] * 8 + [notch] * 3:
            panel.canvas.event_generate("<MouseWheel>", delta=delta)
        settle()
        self.assertIsNone(panel._pending_scroll_y)
        self.assertGreater(panel._scroll_y, 0)
        self.assertEqual(panel.language_picker.winfo_rooty(), start - panel._scroll_y)
        panel._scrollbar_yview("moveto", "0")
        self.window.withdraw()
        self.window.deiconify()
        settle()
        self.assertEqual(panel._scroll_y, 0)
        self.assertEqual(panel.language_picker.winfo_rooty(), start)
        self.assertTrue(panel.language_picker.winfo_viewable())
        self.assertEqual(self.callback_errors, [])

    def test_windows_first_paint_and_repeated_restore_release_opacity(self):
        root = self.window
        if root.tk.call("tk", "windowingsystem") != "win32":
            self.skipTest("Windows window opacity")
        for cycle in range(3):
            self.assertEqual(float(root.attributes("-alpha")), 0)
            root.deiconify()
            if cycle == 1:
                root.update_idletasks()
                root.withdraw()
                root.deiconify()
            self.wait()
            self.assertEqual(float(root.attributes("-alpha")), 1)
            self.assertIsNone(self.app._reveal_guard)
            self.assertIsNone(self.app._paint_job)
            self.assertIsNone(self.app._reveal_job)
            root.withdraw()
            root.update()

    def test_settings_reuses_inflight_snapshot_and_rejects_stale_or_wrong_vault(self):
        panel, vault = self.app.settings, self.app.vault
        self.assertIsNotNone(vault)
        data = panel._read_snapshot(vault)
        started, release = Event(), Event()

        def read():
            started.set()
            release.wait(10)
            return data

        future = panel._prewarm_worker.submit(read)
        try:
            self.assertTrue(started.wait(3))
            panel._prewarm = vault, time.monotonic(), future
            with patch.object(panel, "_read_snapshot", return_value=data) as duplicate:
                self.app.open_view(panel)
                release.set()
                self.wait()
                duplicate.assert_not_called()
        finally:
            release.set()
        self.assertIsNone(panel._prewarm)
        self.assertIs(panel.status, data[2][2])
        panel._prewarm = vault, time.monotonic() - 31, future
        self.assertIsNone(panel._take_prewarm(vault))
        panel._prewarm = vault, time.monotonic(), future
        self.assertIsNone(panel._take_prewarm(self.directory / "another vault"))

    def test_fast_switch_cancels_stale_pages_and_reveals_notification_controls(self):
        app = self.app
        self.window.deiconify()
        self.wait()
        app.open_view(app.gardener)
        app.open_view(app.review)
        app.open_view(app.settings)
        self.wait()
        self.assertIs(app._shown_page, app.settings)
        self.assertFalse(app._swapping)
        self.assertEqual([p for p in app.pages.values() if p.winfo_ismapped()], [app.settings])
        for key in ("notifications", "pending", "maintenance", "connections"):
            control = app.settings.background_controls[key]
            self.assertTrue(control.winfo_viewable())
            self.assertGreater(control.winfo_width(), 20)
        app.open_view(app.integrations)
        app.open_view(app.settings)
        self.wait()
        self.assertIs(app._shown_page, app.settings)
        self.assertIsNone(app._swap_job)
        self.assertFalse(app._swapping)
        app.open_view(app.integrations)
        self.wait()
        panel = app.actions.master
        bounds = (panel.winfo_x(), panel.winfo_width())
        for kind in ("codex", "hermes", "claude-code"):
            self.select_app(kind)
            self.assertEqual((panel.winfo_x(), panel.winfo_width()), bounds)

    def test_settings_scrollbar_does_not_resize_wrapped_content(self):
        from tkinter import ttk

        self.window.deiconify()
        self.app.open_view(self.app.settings)
        self.wait()
        panel = self.app.settings
        panel.canvas.configure(yscrollcommand="")
        scrollbar = next(widget for widget in panel.winfo_children() if isinstance(widget, ttk.Scrollbar))
        scrollbar.grid()
        self.window.update_idletasks()
        width = panel.canvas.winfo_width()
        self.assertGreater(width, 1)
        scrollbar.grid_remove()
        self.window.update_idletasks()
        self.assertEqual(panel.canvas.winfo_width(), width)

    def test_open_backup_folder_does_not_wait_for_the_linux_file_manager_to_close(self):
        app, view = self.app, self.app.settings
        self.invoke(app.backup_button, "Daily backup…")
        view.folder.mkdir(parents=True)
        self.invoke(view.reset_button, "Refresh backup status")
        launcher = "/usr/bin/xdg-open"
        reaping = Event()

        def wait(*, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired(launcher, timeout)
            reaping.set()
            return 0

        with patch.object(app, "desktop", replace(app.desktop, platform="linux")), \
                patch("cm1b_install.desktop.settings_panel.shutil.which", return_value=launcher), \
                patch("cm1b_install.desktop.settings_panel.subprocess.Popen") as opened:
            opened.return_value.wait.side_effect = wait
            self.invoke(view.open_button, "Open folder")
        self.assertTrue(reaping.wait(timeout=2))
        self.assertFalse(app.busy)
        self.assertEqual(app.feedback.get(), "")
        opened.assert_called_once_with(
            [launcher, str(view.folder)], start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        view.folder.rmdir()
        self.invoke(view.open_button, "Open folder")
        self.assertFalse(view.folder_available)
        self.assertEqual(view.open_button.cget("text"), "Copy folder path")
        self.assertIn("backup folder is unavailable", app.feedback.get())
