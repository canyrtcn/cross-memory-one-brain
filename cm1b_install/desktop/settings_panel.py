"""User preferences and local backup schedules in the CM1B workspace."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
from threading import Thread
import tkinter as tk
from tkinter import messagebox, ttk

from ..maintenance import backup_folder, manage, parse_time
from .embedding_panel import EmbeddingPanel
from .localization import LANGUAGES
from .maintenance_model_panel import MaintenanceModelPanel
from .window import CARD, INK, MUTED, PAPER, RULE


class SettingsPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app = app
        self.vault: Path | None = None
        self.status: dict | None = None
        self.folder: Path | None = None
        self.folder_available = False
        self.needs_read = False
        self.unavailable = False
        self.example_times: dict[Path, str] = {}
        self.language = tk.StringVar()
        self.vault_name = tk.StringVar()
        self.schedule = tk.StringVar()
        self.location_hint = tk.StringVar()
        self.last_backup = tk.StringVar()
        self.time = tk.StringVar(value="22:30")
        self.wrapped_labels = []
        self.content_width = 0
        self.content_bounds = None
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        px = app.px
        self.heading = app.page_heading(self, "Settings")
        app.label(self.heading, "Manage the app, maintenance, backups, and local search.", size=11, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(px(5), 0))

        self.canvas = tk.Canvas(self, highlightthickness=0, background=PAPER, borderwidth=0)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview, style="Apps.Vertical.TScrollbar")
        # Auto-hiding the scrollbar must leave wrapped settings at the same width.
        self.columnconfigure(1, minsize=scrollbar.winfo_reqwidth() + px(6))
        scrollbar.grid(row=1, column=1, sticky="ns", padx=(px(6), 0))
        self.canvas.configure(yscrollcommand=lambda start, end: app.show_scrollbar(scrollbar, start, end))
        content = tk.Frame(self.canvas, background=PAPER)
        self.content = self.canvas.create_window(0, 0, window=content, anchor="nw")
        content.columnconfigure(0, weight=1)
        content.bind("<Configure>", self.update_scroll_region)
        self.canvas.bind("<Configure>", self.resize_content)
        self.canvas.bind("<MouseWheel>", lambda event: self.scroll(-1 if event.delta > 0 else 1))
        self.canvas.bind("<Button-4>", lambda _: self.scroll(-1))
        self.canvas.bind("<Button-5>", lambda _: self.scroll(1))

        app.label(content, "Application", size=12, bold=True, background=PAPER).grid(row=0, column=0, sticky="w")
        application = self.section(content, 1)
        application.columnconfigure(0, weight=1)
        app.label(application, "Language", size=11, bold=True).grid(row=0, column=0, sticky="w")
        app.label(application, "Choose the language used in CM1B.", size=10, color=MUTED).grid(
            row=1, column=0, sticky="w", pady=(px(3), 0))
        self.language_picker = ttk.Combobox(application, textvariable=self.language, values=list(LANGUAGES.values()),
                                            state="readonly", width=13, style="Vault.TCombobox")
        self.language_picker.grid(row=0, column=1, rowspan=2, sticky="e", padx=(px(10), 0))
        self.language_picker.bind("<<ComboboxSelected>>", self.change_language)

        self.system_title = app.label(content, "System", size=12, bold=True, background=PAPER)
        self.system_title.grid(row=2, column=0, sticky="w", pady=(px(12), 0))
        self.archive_model = MaintenanceModelPanel(self.section(content, 3), app, self.wrap_label)
        system = self.section(content, 4)
        system.columnconfigure(0, weight=1)
        self.backup_title = app.label(system, "Daily vault backup", size=19, display=True)
        self.backup_title.grid(row=0, column=0, sticky="ew")
        self.reset_button = ttk.Button(system, command=self.request_reload, style="Quiet.TButton")
        app.caption(self.reset_button, "Refresh backup status").grid(row=0, column=1, sticky="e")

        intro = app.label(system, "CM1B saves and verifies a ZIP of this vault daily. Your notes stay in place.",
                          size=10, color=INK)
        intro.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(7), 0))
        self.wrap_label(intro)
        timing = app.label(system, "The schedule uses local time and can run with CM1B closed.",
                           size=9, color=MUTED)
        timing.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(px(3), px(10)))
        self.wrap_label(timing)

        summary = tk.Frame(system, background=CARD)
        summary.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, px(10)))
        for column, width in enumerate((2, 2, 3)):
            summary.columnconfigure(column, weight=width, uniform="backup")
        self.field(summary, 0, "Backup vault", self.vault_name, 2 / 7)
        self.field(summary, 1, "Schedule", self.schedule, 2 / 7)
        self.field(summary, 2, "Last backup", self.last_backup, 3 / 7)

        app.label(system, "Backup location", size=9, bold=True).grid(row=4, column=0, sticky="w")
        self.location, location = app.path_field(system)
        location.configure(readonlybackground=CARD, highlightbackground=CARD)
        location.grid(row=5, column=0, sticky="ew", pady=(px(3), 0))
        self.open_button = ttk.Button(system, command=self.open_folder, style="Quiet.TButton")
        self.open_button.grid(row=5, column=1, sticky="e", padx=(px(8), 0))
        location_help = app.label(system, variable=self.location_hint, size=9, color=MUTED)
        location_help.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(px(2), px(8)))
        self.wrap_label(location_help)

        actions = tk.Frame(system, background=CARD)
        actions.grid(row=7, column=0, columnspan=2, sticky="ew")
        app.label(actions, "Time (HH:MM)", size=9, bold=True).grid(row=0, column=0, sticky="w", pady=(0, px(4)))
        self.time_entry = ttk.Entry(actions, textvariable=self.time, width=8, style="Backup.TEntry",
                                    font=(app.family, 10))
        self.time_entry.grid(row=1, column=0, sticky="w")
        self.time_entry.bind("<Return>", lambda _: self.change_schedule("set"))
        self.save_button = ttk.Button(actions, command=lambda: self.change_schedule("set"), style="Update.TButton")
        self.save_button.grid(row=1, column=1, sticky="w", padx=px(8))
        self.off_button = ttk.Button(actions, command=lambda: self.change_schedule("remove"), style="Quiet.TButton")
        app.caption(self.off_button, "Turn off schedule").grid(row=1, column=2, sticky="w")
        app.label(content, "Search", size=12, bold=True, background=PAPER).grid(
            row=5, column=0, sticky="w", pady=(px(12), 0))
        self.embedding = EmbeddingPanel(self.section(content, 6), app, self.wrap_label)
        if self.app.desktop.sandbox is not None:
            app.label(content, "Sandbox changes stay in this preview.", size=9, color=MUTED, background=PAPER).grid(
                row=7, column=0, sticky="w", pady=px(8))

        # Keep keyboard-focused controls reachable in a short window.
        for control in (self.language_picker, self.reset_button, location, self.open_button, self.time_entry,
                        self.save_button, self.off_button, *self.archive_model.fields, self.archive_model.save_button,
                        self.archive_model.refresh_button, *self.embedding.fields, self.embedding.test_button,
                        self.embedding.enable_button, self.embedding.off_button, self.embedding.stop_button):
            control.bind("<FocusIn>", self.show_control)
        widgets = [content]
        while widgets:
            widget = widgets.pop()
            widgets.extend(widget.winfo_children())
            if not isinstance(widget, ttk.Combobox):
                widget.bind("<MouseWheel>", lambda event: self.scroll(-1 if event.delta > 0 else 1), add="+")
                widget.bind("<Button-4>", lambda _: self.scroll(-1), add="+")
                widget.bind("<Button-5>", lambda _: self.scroll(1), add="+")
        self.render()

    def section(self, parent, row):
        px = self.app.px
        frame = tk.Frame(parent, background=CARD, padx=px(16), pady=px(11),
                         highlightbackground=RULE, highlightthickness=1)
        frame.grid(row=row, column=0, sticky="ew", pady=(px(6), 0))
        return frame

    def field(self, parent, column, name, variable, fraction):
        px = self.app.px
        self.app.label(parent, name, size=9, bold=True).grid(row=0, column=column, sticky="w")
        value = self.app.label(parent, variable=variable, size=10)
        value.grid(row=1, column=column, sticky="new", padx=(0, px(10)), pady=(px(4), 0))
        self.wrap_label(value, fraction, px(10))

    def wrap_label(self, label, fraction=1, inset=0):
        self.wrapped_labels.append((label, fraction, inset))

    def resize_content(self, event):
        if event.width <= 1 or event.width == self.content_width:
            return
        self.content_width = event.width
        self.canvas.itemconfigure(self.content, width=self.content_width)
        # Use the viewport width as input. A label's own requested width changes
        # when it wraps and can feed back into Tk's grid on X11.
        width = self.content_width - 2 * (self.app.px(16) + 1)
        for label, fraction, inset in self.wrapped_labels:
            self.app.wrap(label, int(width * fraction) - inset)

    def update_scroll_region(self, _event):
        bounds = self.canvas.bbox(self.content)
        if bounds and bounds != self.content_bounds:
            self.content_bounds = bounds
            self.canvas.configure(scrollregion=bounds)

    def scroll(self, direction):
        self.canvas.yview_scroll(direction, "units")
        return "break"

    def show_backup(self):
        if self.app.active_view is self and self.canvas.winfo_ismapped():
            canvas = self.canvas
            bounds = canvas.bbox("all")
            visible = canvas.winfo_height()
            if bounds and bounds[3] > visible:
                actions_bottom = (canvas.canvasy(0) + self.save_button.winfo_rooty() - canvas.winfo_rooty()
                                  + self.save_button.winfo_height() + self.app.px(8))
                title_top = canvas.canvasy(0) + self.backup_title.winfo_rooty() - canvas.winfo_rooty()
                top = max(title_top - self.app.px(6), actions_bottom - visible)
                canvas.yview_moveto(top / bounds[3])

    def show_control(self, event):
        canvas, control = self.canvas, event.widget
        bounds = canvas.bbox("all")
        if not bounds or bounds[3] <= canvas.winfo_height():
            return
        top = control.winfo_rooty() - canvas.winfo_rooty() + canvas.canvasy(0)
        bottom = top + control.winfo_height()
        if top < canvas.canvasy(0):
            canvas.yview_moveto(max(0, top - 8) / bounds[3])
        elif bottom > canvas.canvasy(canvas.winfo_height()):
            canvas.yview_moveto((bottom - canvas.winfo_height() + 8) / bounds[3])

    def request_reload(self):
        self.needs_read = True
        self.sync()

    def sync(self):
        if self.app.active_view is not self:
            return
        if self.vault != self.app.vault:
            self.vault = self.app.vault
            self.status = self.folder = None
            self.folder_available = self.unavailable = False
            self.needs_read = self.vault is not None
            self.time.set("22:30")
        self.archive_model.sync(self.vault)
        if self.needs_read and self.vault is not None and not self.app.busy:
            self.needs_read = False
            self.read_schedule()
        self.embedding.sync(self.vault)
        self.render()

    def read_schedule(self):
        vault = self.vault

        def work():
            state = self.app.desktop.state_dir / "maintenance" if self.app.desktop.sandbox is not None else None
            try:
                folder = backup_folder(vault, state_root=state)
                exists = folder.is_dir()
            except (OSError, ValueError, RuntimeError):
                return None, False, None
            try:
                status = self.operation(vault, "status")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                status = None
            return folder, exists, status

        def show(result):
            old_time = (self.status or {}).get("time") or "22:30"
            keep_edit = self.time.get() != old_time
            self.folder, self.folder_available, self.status = result
            self.unavailable = self.status is None
            if self.status is not None and not keep_edit:
                self.time.set(self.status.get("time") or "22:30")
            self.app.notice_text("")
            self.render()

        self.app.run(work, show, "Reading backup settings…", "Could not read the backup settings.")

    def operation(self, vault, action, time=None):
        if self.app.desktop.sandbox is None:
            return manage(vault, action, time)
        if action == "set":
            self.example_times[vault] = time
        if action == "remove":
            self.example_times.pop(vault, None)
        time = self.example_times.get(vault)
        return {"registered": time is not None, "active": time is not None, "time": time, "last_result": None}

    def change_language(self, _event):
        index = self.language_picker.current()
        if index < 0 or self.app.busy:
            return
        self.app.change_language(tuple(LANGUAGES)[index])

    def change_schedule(self, action):
        vault = self.vault
        if vault is None or vault != self.app.vault or self.status is None or self.app.busy:
            return
        t = self.app.t
        time = None
        if action == "remove":
            if not self.status.get("registered") or not messagebox.askyesno(
                    t("Turn off daily backups?"),
                    t("Daily backups for {vault} will stop. Existing ZIP files will stay in the backup folder.",
                      vault=vault.name),
                    parent=self.app.root):
                return
        else:
            try:
                time = parse_time(self.time.get().strip())
            except ValueError:
                self.app.notice_text("Use a time such as 22:30.", error=True)
                self.time_entry.focus_set()
                return

        def show(result):
            self.status = result
            self.time.set(result.get("time") or "22:30")
            self.render()
            message = ("Schedule off. Existing backups are kept." if action == "remove" else
                       t("Backup schedule set for {time}.", time=result["time"]))
            self.app.notice_text(message)

        self.app.run(lambda: self.operation(vault, action, time), show, "Saving the backup schedule…",
                     "Could not change the backup schedule.")

    def open_folder(self):
        folder = self.folder
        if folder is None or self.app.busy:
            return
        if not self.folder_available:
            try:
                self.app.root.clipboard_clear()
                self.app.root.clipboard_append(str(folder))
            except tk.TclError:
                self.app.notice_text("Could not copy the backup path.", error=True)
            else:
                self.app.notice_text("Backup path copied.")
            return

        def work():
            if not folder.is_dir():
                return "missing"
            if self.app.desktop.platform == "win32":
                os.startfile(folder)
                return "opened"
            command = "/usr/bin/open" if self.app.desktop.platform == "darwin" else shutil.which("xdg-open")
            if not command:
                return "failed"
            opener = subprocess.Popen([command, str(folder)], start_new_session=True, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                return "opened" if opener.wait(timeout=0.25) == 0 else "failed"
            except subprocess.TimeoutExpired:
                # Some file managers keep the opener alive until the window closes.
                Thread(target=opener.wait, daemon=True).start()
                return "opened"

        def show(result):
            if result == "missing":
                self.folder_available = False
                self.app.notice_text("The backup folder is unavailable.", error=True)
            elif result == "failed":
                self.app.notice_text("Could not open the backup folder.", error=True)
            else:
                self.app.notice_text("")

        self.app.run(work, show, "Backup location", "Could not open the backup folder.")

    def schedule_text(self):
        t = self.app.t
        if self.vault is None:
            return t("Select a vault above to set its backup time.")
        if self.unavailable:
            platform = self.app.desktop.platform
            help_text = {"win32": "Check Task Scheduler and refresh the backup status.",
                         "darwin": "Sign in to the macOS desktop and refresh the backup status."}.get(
                             platform, "Start a systemd user session and refresh the backup status.")
            return t("Schedule unavailable") + ". " + t(help_text)
        if self.status is None:
            return t("Reading backup settings…")
        time = self.status.get("time")
        if self.status.get("registered") and time:
            if not self.status.get("active", True):
                return t("Paused by the system") + " · " + time + ". " + t("Save the time to register the job again.")
            return t("Daily at {time}", time=time)
        if time:
            return t("Schedule needs repair") + ". " + t("Save the time to register the job again.")
        return t("Off")

    def last_backup_text(self):
        t = self.app.t
        if self.status is None:
            return t("The last backup result cannot be read.") if self.unavailable else ""
        receipt = self.status.get("last_result")
        if receipt is None:
            return t("No backup run recorded yet.")
        if not isinstance(receipt, dict):
            return t("The last backup result cannot be read.")
        result = {"verified": "Verified ZIP saved",
                  "held": "Backup could not be verified. Existing verified backups were kept.",
                  "failed": "Backup failed. Check the vault and backup folder, then check again."}.get(
                      receipt.get("status"), "The last backup result cannot be read.")
        output = t(result)
        try:
            when = datetime.fromisoformat(receipt.get("finished_at", "")).astimezone()
            output += " · " + when.strftime("%d.%m.%Y %H:%M" if self.app.language == "tr" else "%Y-%m-%d %H:%M")
        except (ValueError, TypeError, OverflowError, OSError):
            pass
        review = receipt.get("review")
        if isinstance(review, dict) and review.get("status") == "failed":
            output += "\n" + t("Draft backup needs attention.")
        return output

    def render(self):
        t = self.app.t
        idle = not self.app.busy
        self.language.set(LANGUAGES[self.app.language])
        self.language_picker.configure(state="readonly" if idle else "disabled")
        self.vault_name.set((self.vault.name or str(self.vault)) if self.vault else t("No vault selected"))
        self.location.set(str(self.folder) if self.folder else "")
        hint = ("This folder is created on the first backup." if self.folder else
                "The backup folder is unavailable." if self.unavailable else
                "Choose a vault above to see where the ZIP files will go." if not self.vault else "")
        self.location_hint.set(t(hint) if not self.folder_available else "")
        self.schedule.set(self.schedule_text())
        self.last_backup.set(self.last_backup_text())
        registered = bool(self.status and self.status.get("registered"))
        editable = idle and self.status is not None
        self.time_entry.configure(state="normal" if editable else "disabled")
        self.save_button.configure(text=t("Save backup time" if registered else "Schedule daily backup"),
                                   state="normal" if editable else "disabled")
        self.off_button.configure(state="normal" if editable and registered else "disabled")
        self.reset_button.configure(state="normal" if idle and self.vault else "disabled")
        self.open_button.configure(text=t("Open folder" if self.folder_available else "Copy folder path"),
                                   state="normal" if idle and self.folder is not None else "disabled")
