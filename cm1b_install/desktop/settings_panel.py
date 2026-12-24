"""User preferences, local vault backup, and Google Drive backup schedules in the CM1B workspace."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .. import drive_maintenance
from ..maintenance import backup_folder, manage, parse_day, parse_frequency, parse_time, parse_weekday
from ..maintenance_scheduler import FREQUENCIES, WEEKDAYS
from .embedding_panel import EmbeddingPanel
from .localization import LANGUAGES
from .maintenance_model_panel import FREQUENCY_LABELS, MaintenanceModelPanel, format_cadence
from .window import CARD, INK, MUTED, PAPER, RULE


class DriveBackupPanel:
    """Google Drive cloud backup configuration, cadence schedule, and on-demand trigger."""

    def __init__(self, frame, app, wrap_label):
        self.app = app
        self.vault: Path | None = None
        self.status: dict | None = None
        self.needs_read = False
        self.unavailable = False
        self.examples: dict[Path, dict] = {}

        self.schedule = tk.StringVar()
        self.last_run = tk.StringVar()
        self.folder_id = tk.StringVar()
        self.token_file = tk.StringVar()
        self.keep = tk.StringVar(value="7")
        self.frequency = tk.StringVar()
        self.weekday = tk.StringVar()
        self.day = tk.StringVar(value="1")
        self.time = tk.StringVar(value="23:45")

        px = app.px
        frame.columnconfigure(0, weight=1)
        app.label(frame, "Google Drive backup", size=19, display=True).grid(row=0, column=0, sticky="w")
        self.refresh_button = app.caption(
            ttk.Button(frame, command=self.request_reload, style="Quiet.TButton"), "Refresh Drive status"
        )
        self.refresh_button.grid(row=0, column=1, sticky="e")

        intro = app.label(
            frame,
            "Upload verified vault ZIP snapshots to your own private Google Drive folder on a separate schedule.",
            size=10, color=MUTED,
        )
        intro.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(5), px(8)))
        wrap_label(intro)

        summary = tk.Frame(frame, background=CARD)
        summary.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, px(8)))
        summary.columnconfigure(0, weight=1)
        summary.columnconfigure(1, weight=1)
        app.label(summary, "Drive schedule", size=9, bold=True).grid(row=0, column=0, sticky="w")
        app.label(summary, "Last Drive backup", size=9, bold=True).grid(row=0, column=1, sticky="w")
        s_lbl = app.label(summary, variable=self.schedule, size=10)
        s_lbl.grid(row=1, column=0, sticky="nw", padx=(0, px(8)), pady=(px(3), 0))
        wrap_label(s_lbl, 0.5, px(8))
        l_lbl = app.label(summary, variable=self.last_run, size=10)
        l_lbl.grid(row=1, column=1, sticky="nw", pady=(px(3), 0))
        wrap_label(l_lbl, 0.5, px(8))

        cfg = tk.Frame(frame, background=CARD)
        cfg.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, px(8)))
        cfg.columnconfigure(0, weight=3)
        cfg.columnconfigure(1, weight=1)
        app.label(cfg, "Drive folder ID", size=9, bold=True).grid(row=0, column=0, sticky="w", padx=(0, px(6)))
        app.label(cfg, "Keep copies", size=9, bold=True).grid(row=0, column=1, sticky="w")
        self.folder_entry = ttk.Entry(cfg, textvariable=self.folder_id, style="Backup.TEntry")
        self.folder_entry.grid(row=1, column=0, sticky="ew", padx=(0, px(6)), pady=(px(3), px(6)))
        self.keep_entry = ttk.Entry(cfg, textvariable=self.keep, width=6, style="Backup.TEntry")
        self.keep_entry.grid(row=1, column=1, sticky="w", pady=(px(3), px(6)))

        tok = tk.Frame(frame, background=CARD)
        tok.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, px(8)))
        tok.columnconfigure(0, weight=1)
        app.label(tok, "OAuth token JSON file", size=9, bold=True).grid(row=0, column=0, sticky="w")
        self.token_entry = ttk.Entry(tok, textvariable=self.token_file, style="Backup.TEntry")
        self.token_entry.grid(row=1, column=0, sticky="ew", pady=(px(3), 0))
        self.browse_button = app.caption(
            ttk.Button(tok, command=self.browse_token, style="Quiet.TButton"), "Browse…"
        )
        self.browse_button.grid(row=1, column=1, sticky="e", padx=(px(6), 0), pady=(px(3), 0))

        sched = tk.Frame(frame, background=CARD)
        sched.grid(row=5, column=0, columnspan=2, sticky="ew")
        app.label(sched, "Frequency", size=9, bold=True).grid(row=0, column=0, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.freq_picker = ttk.Combobox(sched, textvariable=self.frequency, width=13,
                                        state="readonly", style="Vault.TCombobox")
        self.freq_picker.grid(row=1, column=0, sticky="w", padx=(0, px(6)))
        self.freq_picker.bind("<<ComboboxSelected>>", lambda _: self.render())

        self.extra_label = app.label(sched, "Weekday", size=9, bold=True)
        self.extra_label.grid(row=0, column=1, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.weekday_picker = ttk.Combobox(sched, textvariable=self.weekday, width=6,
                                           state="readonly", style="Vault.TCombobox")
        self.weekday_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))
        self.day_picker = ttk.Combobox(sched, textvariable=self.day, width=4,
                                       values=tuple(str(d) for d in range(1, 29)),
                                       state="readonly", style="Vault.TCombobox")
        self.day_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))

        app.label(sched, "Time (HH:MM)", size=9, bold=True).grid(row=0, column=2, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.time_entry = ttk.Entry(sched, textvariable=self.time, width=8, style="Backup.TEntry", font=(app.family, 10))
        self.time_entry.grid(row=1, column=2, sticky="w", padx=(0, px(6)))

        btns = tk.Frame(frame, background=CARD)
        btns.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(px(8), 0))
        self.save_button = ttk.Button(btns, command=lambda: self.change_schedule("set"), style="Update.TButton")
        self.save_button.grid(row=0, column=0, sticky="w", padx=(0, px(6)))
        self.run_now_button = app.caption(
            ttk.Button(btns, command=self.run_now, style="Quiet.TButton"), "Back up to Drive now"
        )
        self.run_now_button.grid(row=0, column=1, sticky="w", padx=(0, px(6)))
        self.off_button = app.caption(
            ttk.Button(btns, command=lambda: self.change_schedule("remove"), style="Quiet.TButton"),
            "Turn off schedule",
        )
        self.off_button.grid(row=0, column=2, sticky="w")

        self.fields = [
            self.refresh_button, self.folder_entry, self.keep_entry, self.token_entry, self.browse_button,
            self.freq_picker, self.weekday_picker, self.day_picker, self.time_entry,
            self.save_button, self.run_now_button, self.off_button,
        ]
        self.render()

    def selected_frequency(self) -> str:
        displayed = self.frequency.get().strip()
        for key in FREQUENCIES:
            if self.app.t(FREQUENCY_LABELS[key]) == displayed or key == displayed:
                return key
        return "weekly"

    def selected_weekday(self) -> str:
        displayed = self.weekday.get().strip()
        for day in WEEKDAYS:
            if self.app.t(day) == displayed or day == displayed:
                return day
        return "Sun"

    def request_reload(self):
        self.needs_read = self.vault is not None
        self.sync(self.vault)

    def sync(self, vault):
        if vault != self.vault:
            self.vault = vault
            self.status = None
            self.unavailable = False
            self.needs_read = vault is not None
            self.time.set("23:45")
            self.frequency.set(self.app.t(FREQUENCY_LABELS["weekly"]))
            self.weekday.set(self.app.t("Sun"))
            self.day.set("1")
            self.folder_id.set("")
            self.token_file.set("")
            self.keep.set("7")
        if self.needs_read and self.vault is not None and not self.app.busy:
            self.needs_read = False
            self.read_status()
        self.render()

    def operation(self, vault, action, time=None, *, frequency="weekly", weekday="Sun", day=1,
                  folder_id=None, token_file=None, keep=None):
        if self.app.desktop.sandbox is None:
            return drive_maintenance.manage(
                vault, action, time, frequency=frequency, weekday=weekday, day=day,
                folder_id=folder_id, token_file=token_file, keep=keep,
            )
        state = self.examples.setdefault(vault, {})
        if action == "set":
            state["time"] = time
            state["frequency"] = frequency
            state["weekday"] = weekday
            state["day"] = day
            if folder_id is not None:
                state["drive_config"] = {
                    "version": 1, "folder_id": folder_id,
                    "token_file": str(token_file or ""), "keep": int(keep or 7),
                }
        elif action == "remove":
            state.pop("time", None)
        return {
            "registered": "time" in state,
            "active": "time" in state,
            "time": state.get("time"),
            "frequency": state.get("frequency", "weekly"),
            "weekday": state.get("weekday", "Sun"),
            "day": state.get("day", 1),
            "drive_config": state.get("drive_config"),
            "last_result": state.get("last_result"),
        }

    def read_status(self):
        vault = self.vault
        if vault is None:
            return

        def work():
            try:
                return self.operation(vault, "status")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                return None

        def show(result):
            if vault != self.vault:
                return
            self.status = result
            self.unavailable = result is None
            if result is not None:
                self.time.set(result.get("time") or "23:45")
                freq = result.get("frequency") or "weekly"
                self.frequency.set(self.app.t(FREQUENCY_LABELS.get(freq, "Weekly")))
                self.weekday.set(self.app.t(result.get("weekday") or "Sun"))
                self.day.set(str(result.get("day") or 1))
                cfg = result.get("drive_config") or {}
                if cfg:
                    self.folder_id.set(cfg.get("folder_id", ""))
                    self.token_file.set(cfg.get("token_file", ""))
                    self.keep.set(str(cfg.get("keep", 7)))
            self.render()

        self.app.run(work, show, "Reading Drive backup settings…", "Could not read Google Drive backup settings.")

    def browse_token(self):
        if self.app.busy:
            return
        chosen = filedialog.askopenfilename(
            parent=self.app.root,
            title=self.app.t("Choose Google Drive OAuth token JSON"),
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if chosen:
            self.token_file.set(chosen)

    def change_schedule(self, action):
        vault = self.vault
        if vault is None or vault != self.app.vault or self.status is None or self.app.busy:
            return
        t = self.app.t
        if action == "remove":
            if not self.status.get("registered") or not messagebox.askyesno(
                    t("Turn off Google Drive backups?"),
                    t("Scheduled Google Drive uploads for {vault} will stop. Existing files on Drive stay intact.",
                      vault=vault.name),
                    parent=self.app.root):
                return
            self.app.run(
                lambda: self.operation(vault, "remove"),
                self._after_save("Google Drive backup schedule turned off."),
                "Updating Google Drive schedule…",
                "Could not update Google Drive backup schedule.",
            )
            return

        try:
            time_val = parse_time(self.time.get().strip())
            freq = parse_frequency(self.selected_frequency())
            wd = parse_weekday(self.selected_weekday())
            dom = parse_day(self.day.get().strip() or "1")
            keep_int = int(self.keep.get().strip() or "7")
            if not 1 <= keep_int <= 100:
                raise ValueError("Keep copies must be a number between 1 and 100.")
        except ValueError as err:
            self.app.notice_text(str(err), error=True)
            return
        folder = self.folder_id.get().strip()
        token = self.token_file.get().strip()
        if not folder or not token:
            self.app.notice_text("Enter the Drive folder ID and OAuth token JSON file first.", error=True)
            return

        self.app.run(
            lambda: self.operation(vault, "set", time_val, frequency=freq, weekday=wd, day=dom,
                                   folder_id=folder, token_file=token, keep=keep_int),
            self._after_save("Google Drive backup schedule saved."),
            "Saving Google Drive schedule…",
            "Could not save Google Drive backup schedule.",
        )

    def _after_save(self, message: str):
        vault = self.vault

        def show(result):
            if vault != self.vault:
                return
            self.status = result
            self.render()
            self.app.notice_text(message)

        return show

    def run_now(self):
        vault = self.vault
        if vault is None or vault != self.app.vault or self.app.busy:
            return
        folder = self.folder_id.get().strip()
        token = self.token_file.get().strip()
        if not folder or not token:
            self.app.notice_text("Enter the Drive folder ID and OAuth token JSON file first.", error=True)
            return
        try:
            keep_int = int(self.keep.get().strip() or "7")
        except ValueError:
            self.app.notice_text("Keep copies must be a number between 1 and 100.", error=True)
            return

        def work():
            if self.app.desktop.sandbox is not None:
                res = {"status": "dry_run", "finished_at": datetime.now().isoformat(), "exit_code": 0}
                self.examples.setdefault(vault, {})["last_result"] = res
                return res
            drive_maintenance.save_drive_config(vault, folder, token, keep=keep_int)
            return drive_maintenance.run_now(vault)

        def show(result):
            if vault != self.vault:
                return
            if self.status is not None:
                self.status = {**self.status, "last_result": result}
            self.render()
            if result.get("status") in ("verified", "dry_run"):
                self.app.notice_text("Google Drive backup completed.")
            else:
                self.app.notice_text(result.get("detail") or "Google Drive backup failed.", error=True)

        self.app.run(work, show, "Uploading verified backup to Google Drive…", "Could not run Google Drive backup.")

    def _last_run_text(self) -> str:
        t = self.app.t
        if self.status is None:
            return t("Drive backup status unavailable.") if self.unavailable else ""
        receipt = self.status.get("last_result")
        if receipt is None:
            return t("No Drive backup recorded yet.")
        if not isinstance(receipt, dict):
            return t("Last Drive backup result unavailable.")
        label = {
            "verified": "Verified upload saved",
            "dry_run": "Sandbox preview completed",
            "failed": "Drive upload failed",
        }.get(receipt.get("status"), str(receipt.get("status") or ""))
        out = t(label)
        try:
            when = datetime.fromisoformat(receipt.get("finished_at", "")).astimezone()
            out += " · " + when.strftime("%d.%m.%Y %H:%M" if self.app.language == "tr" else "%Y-%m-%d %H:%M")
        except (ValueError, TypeError, OverflowError, OSError):
            pass
        return out

    def render(self):
        t = self.app.t
        idle = not self.app.busy
        self.freq_picker.configure(values=tuple(t(FREQUENCY_LABELS[f]) for f in FREQUENCIES))
        freq = self.selected_frequency()
        self.frequency.set(t(FREQUENCY_LABELS[freq]))
        self.weekday_picker.configure(values=tuple(t(d) for d in WEEKDAYS))
        self.weekday.set(t(self.selected_weekday()))
        if freq == "weekly":
            self.extra_label.configure(text=t("Weekday"))
            self.extra_label.grid()
            self.weekday_picker.grid()
            self.day_picker.grid_remove()
        elif freq == "monthly":
            self.extra_label.configure(text=t("Day"))
            self.extra_label.grid()
            self.day_picker.grid()
            self.weekday_picker.grid_remove()
        else:
            self.extra_label.grid_remove()
            self.weekday_picker.grid_remove()
            self.day_picker.grid_remove()

        if self.vault is None:
            self.schedule.set(t("Select a vault above to configure Google Drive backups."))
        elif self.unavailable:
            self.schedule.set(t("Schedule unavailable"))
        elif self.status is None:
            self.schedule.set(t("Reading Drive backup settings…"))
        else:
            self.schedule.set(format_cadence(t, self.status))
        self.last_run.set(self._last_run_text())

        registered = bool(self.status and self.status.get("registered"))
        editable = idle and self.status is not None
        for entry in (self.folder_entry, self.keep_entry, self.token_entry, self.time_entry):
            entry.configure(state="normal" if editable else "disabled")
        for picker in (self.freq_picker, self.weekday_picker, self.day_picker):
            picker.configure(state="readonly" if editable else "disabled")
        self.browse_button.configure(state="normal" if editable else "disabled")
        self.save_button.configure(
            text=t("Save Drive schedule" if registered else "Schedule Drive backup"),
            state="normal" if editable else "disabled",
        )
        self.run_now_button.configure(state="normal" if editable else "disabled")
        self.off_button.configure(state="normal" if editable and registered else "disabled")
        self.refresh_button.configure(state="normal" if idle and self.vault is not None else "disabled")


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
        self.example_times: dict[Path, dict] = {}
        self.language = tk.StringVar()
        self.vault_name = tk.StringVar()
        self.schedule = tk.StringVar()
        self.location_hint = tk.StringVar()
        self.last_backup = tk.StringVar()
        self.frequency = tk.StringVar()
        self.weekday = tk.StringVar()
        self.day = tk.StringVar(value="1")
        self.time = tk.StringVar(value="23:30")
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
        self.backup_title = app.label(system, "Local vault backup", size=19, display=True)
        self.backup_title.grid(row=0, column=0, sticky="ew")
        self.reset_button = ttk.Button(system, command=self.request_reload, style="Quiet.TButton")
        app.caption(self.reset_button, "Refresh backup status").grid(row=0, column=1, sticky="e")

        intro = app.label(system, "CM1B saves and verifies a ZIP of this vault on your schedule. Your notes stay in place.",
                          size=10, color=INK)
        intro.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(7), 0))
        self.wrap_label(intro)
        timing = app.label(system, "The schedule uses local time and runs independently from archive maintenance.",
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
        app.label(actions, "Frequency", size=9, bold=True).grid(row=0, column=0, sticky="w", padx=(0, px(6)), pady=(0, px(4)))
        self.frequency_picker = ttk.Combobox(actions, textvariable=self.frequency, width=13,
                                             state="readonly", style="Vault.TCombobox")
        self.frequency_picker.grid(row=1, column=0, sticky="w", padx=(0, px(6)))
        self.frequency_picker.bind("<<ComboboxSelected>>", lambda _: self.render())

        self.extra_label = app.label(actions, "Weekday", size=9, bold=True)
        self.extra_label.grid(row=0, column=1, sticky="w", padx=(0, px(6)), pady=(0, px(4)))
        self.weekday_picker = ttk.Combobox(actions, textvariable=self.weekday, width=6,
                                           state="readonly", style="Vault.TCombobox")
        self.weekday_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))
        self.day_picker = ttk.Combobox(actions, textvariable=self.day, width=4,
                                       values=tuple(str(d) for d in range(1, 29)),
                                       state="readonly", style="Vault.TCombobox")
        self.day_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))

        app.label(actions, "Time (HH:MM)", size=9, bold=True).grid(row=0, column=2, sticky="w", pady=(0, px(4)))
        self.time_entry = ttk.Entry(actions, textvariable=self.time, width=8, style="Backup.TEntry",
                                    font=(app.family, 10))
        self.time_entry.grid(row=1, column=2, sticky="w")
        self.time_entry.bind("<Return>", lambda _: self.change_schedule("set"))
        self.save_button = ttk.Button(actions, command=lambda: self.change_schedule("set"), style="Update.TButton")
        self.save_button.grid(row=1, column=3, sticky="w", padx=px(8))
        self.off_button = ttk.Button(actions, command=lambda: self.change_schedule("remove"), style="Quiet.TButton")
        app.caption(self.off_button, "Turn off schedule").grid(row=1, column=4, sticky="w")

        self.drive_backup = DriveBackupPanel(self.section(content, 5), app, self.wrap_label)

        app.label(content, "Search", size=12, bold=True, background=PAPER).grid(
            row=6, column=0, sticky="w", pady=(px(12), 0))
        self.embedding = EmbeddingPanel(self.section(content, 7), app, self.wrap_label)
        if self.app.desktop.sandbox is not None:
            app.label(content, "Sandbox changes stay in this preview.", size=9, color=MUTED, background=PAPER).grid(
                row=8, column=0, sticky="w", pady=px(8))

        # Keep keyboard-focused controls reachable in a short window.
        for control in (self.language_picker, self.reset_button, location, self.open_button,
                        self.frequency_picker, self.weekday_picker, self.day_picker, self.time_entry,
                        self.save_button, self.off_button, *self.archive_model.fields, self.archive_model.save_button,
                        self.archive_model.refresh_button, *self.drive_backup.fields,
                        *self.embedding.fields, self.embedding.test_button,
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

    def selected_frequency(self) -> str:
        displayed = self.frequency.get().strip()
        for key in FREQUENCIES:
            if self.app.t(FREQUENCY_LABELS[key]) == displayed or key == displayed:
                return key
        return "daily"

    def selected_weekday(self) -> str:
        displayed = self.weekday.get().strip()
        for day in WEEKDAYS:
            if self.app.t(day) == displayed or day == displayed:
                return day
        return "Sun"

    def sync(self):
        if self.app.active_view is not self:
            return
        if self.vault != self.app.vault:
            self.vault = self.app.vault
            self.status = self.folder = None
            self.folder_available = self.unavailable = False
            self.needs_read = self.vault is not None
            self.time.set("23:30")
            self.frequency.set(self.app.t(FREQUENCY_LABELS["daily"]))
            self.weekday.set(self.app.t("Sun"))
            self.day.set("1")
        self.archive_model.sync(self.vault)
        if self.needs_read and self.vault is not None and not self.app.busy:
            self.needs_read = False
            self.read_schedule()
        self.drive_backup.sync(self.vault)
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
            old_time = (self.status or {}).get("time") or "23:30"
            keep_edit = self.time.get() != old_time
            self.folder, self.folder_available, self.status = result
            self.unavailable = self.status is None
            if self.status is not None:
                if not keep_edit:
                    self.time.set(self.status.get("time") or "23:30")
                freq = self.status.get("frequency") or "daily"
                self.frequency.set(self.app.t(FREQUENCY_LABELS.get(freq, "Daily")))
                self.weekday.set(self.app.t(self.status.get("weekday") or "Sun"))
                self.day.set(str(self.status.get("day") or 1))
            self.app.notice_text("")
            self.render()
            self.drive_backup.sync(self.vault)

        self.app.run(work, show, "Reading backup settings…", "Could not read the backup settings.")

    def operation(self, vault, action, time=None, *, frequency="daily", weekday="Sun", day=1):
        if self.app.desktop.sandbox is None:
            return manage(vault, action, time, frequency=frequency, weekday=weekday, day=day)
        if action == "set":
            self.example_times[vault] = {"time": time, "frequency": frequency, "weekday": weekday, "day": day}
        if action == "remove":
            self.example_times.pop(vault, None)
        saved = self.example_times.get(vault)
        return {
            "registered": saved is not None,
            "active": saved is not None,
            "time": saved["time"] if saved else None,
            "frequency": saved["frequency"] if saved else "daily",
            "weekday": saved["weekday"] if saved else "Sun",
            "day": saved["day"] if saved else 1,
            "last_result": None,
        }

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
        freq = self.selected_frequency()
        wd = self.selected_weekday()
        dom = parse_day(self.day.get().strip() or "1")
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
                freq = parse_frequency(freq)
                wd = parse_weekday(wd)
            except ValueError:
                self.app.notice_text("Use a time such as 22:30.", error=True)
                self.time_entry.focus_set()
                return

        def show(result):
            self.status = result
            self.time.set(result.get("time") or "23:30")
            self.frequency.set(t(FREQUENCY_LABELS.get(result.get("frequency") or "daily", "Daily")))
            self.weekday.set(t(result.get("weekday") or "Sun"))
            self.day.set(str(result.get("day") or 1))
            self.render()
            message = ("Schedule off. Existing backups are kept." if action == "remove" else
                       t("Backup schedule set for {time}.", time=result["time"]))
            self.app.notice_text(message)

        self.app.run(lambda: self.operation(vault, action, time, frequency=freq, weekday=wd, day=dom),
                     show, "Saving the backup schedule…", "Could not change the backup schedule.")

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
        return format_cadence(t, self.status)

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
        self.frequency_picker.configure(values=tuple(t(FREQUENCY_LABELS[f]) for f in FREQUENCIES))
        freq = self.selected_frequency()
        self.frequency.set(t(FREQUENCY_LABELS[freq]))
        self.weekday_picker.configure(values=tuple(t(d) for d in WEEKDAYS))
        self.weekday.set(t(self.selected_weekday()))
        if freq == "weekly":
            self.extra_label.configure(text=t("Weekday"))
            self.extra_label.grid()
            self.weekday_picker.grid()
            self.day_picker.grid_remove()
        elif freq == "monthly":
            self.extra_label.configure(text=t("Day"))
            self.extra_label.grid()
            self.day_picker.grid()
            self.weekday_picker.grid_remove()
        else:
            self.extra_label.grid_remove()
            self.weekday_picker.grid_remove()
            self.day_picker.grid_remove()
        registered = bool(self.status and self.status.get("registered"))
        editable = idle and self.status is not None
        self.frequency_picker.configure(state="readonly" if editable else "disabled")
        self.weekday_picker.configure(state="readonly" if editable else "disabled")
        self.day_picker.configure(state="readonly" if editable else "disabled")
        self.time_entry.configure(state="normal" if editable else "disabled")
        save_label = ("Save backup time" if registered else
                      ("Schedule daily backup" if freq == "daily" else "Schedule backup"))
        self.save_button.configure(text=t(save_label), state="normal" if editable else "disabled")
        self.off_button.configure(state="normal" if editable and registered else "disabled")
        self.reset_button.configure(state="normal" if idle and self.vault else "disabled")
        self.open_button.configure(text=t("Open folder" if self.folder_available else "Copy folder path"),
                                   state="normal" if idle and self.folder is not None else "disabled")
        self.drive_backup.render()
