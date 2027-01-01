"""User preferences, local vault backup, and Google Drive backup schedules in the CM1B workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
from threading import Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from payload.scripts.review_queue import ReviewError
from tools.build_supplemental_index import active_model
from .. import drive_maintenance, project_context
from ..maintenance import backup_folder, manage, parse_day, parse_frequency, parse_time, parse_weekday
from ..maintenance_model import ArchiveModel, model_settings
from ..maintenance_scheduler import FREQUENCIES, WEEKDAYS
from .appearance import composite_surface, set_visible, set_widget_state
from .embedding_panel import EmbeddingPanel
from .localization import LANGUAGES
from .maintenance_model_panel import FREQUENCY_LABELS, MaintenanceModelPanel, format_cadence
from .window import CARD, CLAY, INK, MUTED, PAPER, RULE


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
            ttk.Button(frame, command=self.request_reload, style="CardQuiet.TButton"), "Refresh Drive status"
        )
        self.refresh_button.grid(row=0, column=1, sticky="e")

        intro = app.label(
            frame,
            "Upload verified vault ZIP snapshots to your own private Google Drive folder on a separate schedule. "
            "Paste a folder URL or ID and choose your authorized OAuth token JSON.",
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
            ttk.Button(tok, command=self.browse_token, style="CardQuiet.TButton"), "Browse…"
        )
        self.browse_button.grid(row=1, column=1, sticky="e", padx=(px(6), 0), pady=(px(3), 0))

        sched = tk.Frame(frame, background=CARD)
        sched.grid(row=5, column=0, columnspan=2, sticky="ew")
        app.label(sched, "Frequency", size=9, bold=True).grid(row=0, column=0, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.freq_picker = ttk.Combobox(sched, textvariable=self.frequency, width=13,
                                        state="readonly", style="Card.TCombobox")
        self.freq_picker.grid(row=1, column=0, sticky="w", padx=(0, px(6)))
        self.freq_picker.bind("<<ComboboxSelected>>", lambda _: self.render())

        self.extra_label = app.label(sched, "Weekday", size=9, bold=True)
        self.extra_label.grid(row=0, column=1, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.weekday_picker = ttk.Combobox(sched, textvariable=self.weekday, width=6,
                                           state="readonly", style="Card.TCombobox")
        self.weekday_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))
        self.day_picker = ttk.Combobox(sched, textvariable=self.day, width=4,
                                       values=tuple(str(d) for d in range(1, 29)),
                                       state="readonly", style="Card.TCombobox")
        self.day_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))

        app.label(sched, "Time (HH:MM)", size=9, bold=True).grid(row=0, column=2, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.time_entry = ttk.Entry(sched, textvariable=self.time, width=8, style="Backup.TEntry", font=app.face(10))
        self.time_entry.grid(row=1, column=2, sticky="w", padx=(0, px(6)))

        btns = tk.Frame(frame, background=CARD)
        btns.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(px(8), 0))
        self.save_button = ttk.Button(btns, command=lambda: self.change_schedule("set"), style="Update.TButton")
        self.save_button.grid(row=0, column=0, sticky="w", padx=(0, px(6)))
        self.run_now_button = app.caption(
            ttk.Button(btns, command=self.run_now, style="CardQuiet.TButton"), "Back up to Drive now"
        )
        self.run_now_button.grid(row=0, column=1, sticky="w", padx=(0, px(6)))
        self.off_button = app.caption(
            ttk.Button(btns, command=lambda: self.change_schedule("remove"), style="CardQuiet.TButton"),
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

    def reset_for_vault(self, vault):
        self.vault = vault
        self.status = None
        self.unavailable = False
        self.needs_read = False
        self.time.set("23:45")
        self.frequency.set(self.app.t(FREQUENCY_LABELS["weekly"]))
        self.weekday.set(self.app.t("Sun"))
        self.day.set("1")
        self.folder_id.set("")
        self.token_file.set("")
        self.keep.set("7")

    def apply_snapshot(self, vault, result):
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

    def sync(self, vault):
        if vault != self.vault:
            self.reset_for_vault(vault)
            self.needs_read = vault is not None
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
        folder = drive_maintenance.normalize_folder_id(self.folder_id.get())
        if folder != self.folder_id.get().strip():
            self.folder_id.set(folder)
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
        folder = drive_maintenance.normalize_folder_id(self.folder_id.get())
        if folder != self.folder_id.get().strip():
            self.folder_id.set(folder)
        token = self.token_file.get().strip()
        if not folder or not token:
            self.app.notice_text("Enter the Drive folder ID and OAuth token JSON file first.", error=True)
            return
        try:
            keep_int = int(self.keep.get().strip() or "7")
            if not 1 <= keep_int <= 100:
                raise ValueError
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
        freq_vals = tuple(t(FREQUENCY_LABELS[f]) for f in FREQUENCIES)
        if tuple(self.freq_picker.cget("values")) != freq_vals:
            self.freq_picker.configure(values=freq_vals)
        freq = self.selected_frequency()
        freq_text = t(FREQUENCY_LABELS[freq])
        if self.frequency.get() != freq_text:
            self.frequency.set(freq_text)
        wd_vals = tuple(t(d) for d in WEEKDAYS)
        if tuple(self.weekday_picker.cget("values")) != wd_vals:
            self.weekday_picker.configure(values=wd_vals)
        wd_text = t(self.selected_weekday())
        if self.weekday.get() != wd_text:
            self.weekday.set(wd_text)
        if freq == "weekly":
            if self.extra_label.cget("text") != t("Weekday"):
                self.extra_label.configure(text=t("Weekday"))
            set_visible(self.extra_label, True)
            set_visible(self.weekday_picker, True)
            set_visible(self.day_picker, False)
        elif freq == "monthly":
            if self.extra_label.cget("text") != t("Day"):
                self.extra_label.configure(text=t("Day"))
            set_visible(self.extra_label, True)
            set_visible(self.day_picker, True)
            set_visible(self.weekday_picker, False)
        else:
            set_visible(self.extra_label, False)
            set_visible(self.weekday_picker, False)
            set_visible(self.day_picker, False)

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
            set_widget_state(entry, "normal" if editable else "disabled")
        for picker in (self.freq_picker, self.weekday_picker, self.day_picker):
            set_widget_state(picker, "readonly" if editable else "disabled")
        set_widget_state(self.browse_button, "normal" if editable else "disabled")
        save_caption = t("Save Drive schedule" if registered else "Schedule Drive backup")
        if self.save_button.cget("text") != save_caption:
            self.save_button.configure(text=save_caption)
        set_widget_state(self.save_button, "normal" if editable else "disabled")
        set_widget_state(self.run_now_button, "normal" if editable else "disabled")
        set_widget_state(self.off_button, "normal" if editable and registered else "disabled")
        set_widget_state(self.refresh_button, "normal" if idle and self.vault is not None else "disabled")


class ProjectBindingsPanel:
    """Bind local project directories to canonical vault project notes without touching project repos."""

    def __init__(self, frame, app, wrap_label):
        self.app = app
        self.vault: Path | None = None
        self.bindings: list[dict] = []
        self.choices: list[dict] = []
        self.examples: dict[Path, list[dict]] = {}
        self.workspace_var = tk.StringVar()
        self.project_var = tk.StringVar()
        self.status_var = tk.StringVar()

        px = app.px
        frame.columnconfigure(0, weight=1)
        app.label(frame, "Project workspace bindings", size=19, display=True).grid(row=0, column=0, sticky="w")
        self.refresh_button = app.caption(
            ttk.Button(frame, command=self.reload, style="CardQuiet.TButton"), "Refresh bindings"
        )
        self.refresh_button.grid(row=0, column=1, sticky="e")

        intro = app.label(
            frame,
            "Map local code directories (and their Git worktrees) to canonical vault project notes. "
            "Bindings stay private in CM1B state — no files are written into your repositories or Markdown notes.",
            size=10, color=MUTED,
        )
        intro.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(5), px(8)))
        wrap_label(intro)

        form = tk.Frame(frame, background=CARD)
        form.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, px(8)))
        form.columnconfigure(0, weight=3)
        form.columnconfigure(2, weight=2)
        app.label(form, "Workspace folder", size=9, bold=True).grid(row=0, column=0, sticky="w")
        app.label(form, "Vault project note", size=9, bold=True).grid(row=0, column=2, sticky="w", padx=(px(8), 0))
        self.workspace_entry = ttk.Entry(form, textvariable=self.workspace_var, style="Backup.TEntry")
        self.workspace_entry.grid(row=1, column=0, sticky="ew", pady=(px(3), 0))
        self.browse_button = app.caption(
            ttk.Button(form, command=self.browse_workspace, style="CardQuiet.TButton"), "Browse…"
        )
        self.browse_button.grid(row=1, column=1, padx=(px(6), 0), pady=(px(3), 0))
        self.project_picker = ttk.Combobox(form, textvariable=self.project_var, state="readonly", style="Card.TCombobox")
        self.project_picker.grid(row=1, column=2, sticky="ew", padx=(px(8), 0), pady=(px(3), 0))

        btns = tk.Frame(frame, background=CARD)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, px(8)))
        self.bind_button = app.caption(
            ttk.Button(btns, command=self.bind_folder, style="Update.TButton"), "Bind folder"
        )
        self.bind_button.grid(row=0, column=0, sticky="w", padx=(0, px(6)))
        self.remove_button = app.caption(
            ttk.Button(btns, command=self.remove_selected, style="CardQuiet.TButton"), "Remove binding"
        )
        self.remove_button.grid(row=0, column=1, sticky="w", padx=(0, px(6)))
        self.preview_map_button = app.caption(
            ttk.Button(btns, command=self.preview_selected_map, style="CardQuiet.TButton"), "Preview map"
        )
        self.preview_map_button.grid(row=0, column=2, sticky="w", padx=(0, px(6)))
        self.map_button = app.caption(
            ttk.Button(btns, command=self.refresh_selected_map, style="CardQuiet.TButton"), "Refresh project map"
        )
        self.map_button.grid(row=0, column=3, sticky="w")
        self.track_docs = tk.BooleanVar(value=False)
        self.workspace_var.trace_add("write", lambda *_: self.track_docs.set(False))
        self.track_docs_button = app.caption(
            ttk.Checkbutton(btns, variable=self.track_docs, style="Card.TCheckbutton"),
            "Report Markdown changes since binding (metadata only)")
        self.track_docs_button.grid(row=1, column=0, columnspan=4, sticky="w", pady=(px(4), 0))

        self.list_box = tk.Listbox(frame, height=4, font=app.face(10), exportselection=False,
                                   background=PAPER, foreground=INK, relief="flat", highlightthickness=1,
                                   highlightbackground=RULE, highlightcolor=CLAY, selectmode="browse")
        self.list_box.grid(row=4, column=0, columnspan=2, sticky="ew")
        self.list_box.bind("<<ListboxSelect>>", self._on_binding_selected)
        status_lbl = app.label(frame, variable=self.status_var, size=9, color=MUTED)
        status_lbl.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(px(4), 0))
        wrap_label(status_lbl)

        self.fields = [
            self.refresh_button, self.workspace_entry, self.browse_button, self.track_docs_button,
            self.project_picker, self.bind_button, self.remove_button, self.preview_map_button, self.map_button,
        ]
        self.render()

    def _state_root(self) -> Path | None:
        return self.app.desktop.state_dir if self.app.desktop.sandbox is not None else None

    def reset_for_vault(self, vault):
        self.vault = vault
        self.bindings = []
        self.choices = []
        self.workspace_var.set("")
        self.track_docs.set(False)
        self.project_var.set("")

    def read_data(self, vault: Path) -> tuple[list[dict], list[dict]]:
        if self.app.desktop.sandbox is not None:
            choices = project_context.canonical_project_choices(vault)
            return list(self.examples.get(vault, [])), choices
        return project_context.list_bindings(vault), project_context.canonical_project_choices(vault)

    def apply_snapshot(self, vault, data) -> None:
        if vault != self.vault:
            return
        if data is not None:
            self.bindings, self.choices = data
        self.render()

    def reload(self) -> None:
        vault = self.vault
        if vault is None or self.app.busy:
            return
        self.app.run(
            lambda: self.read_data(vault),
            lambda res: self.apply_snapshot(vault, res),
            "Reading project bindings…",
            "Could not read project bindings.",
        )

    def browse_workspace(self) -> None:
        if self.app.busy:
            return
        chosen = filedialog.askdirectory(parent=self.app.root, title=self.app.t("Choose workspace folder"))
        if chosen:
            self.workspace_var.set(chosen)

    def _selected_project_path(self) -> str:
        disp = self.project_var.get().strip()
        for item in self.choices:
            label = f"{item['title']} ({item['path']})"
            if disp in (label, item["path"], item["title"]):
                return item["path"]
        return disp

    def bind_folder(self) -> None:
        vault = self.vault
        if vault is None or self.app.busy:
            return
        ws = self.workspace_var.get().strip()
        track_docs = self.track_docs.get()
        proj = self._selected_project_path()
        if not ws or not proj:
            self.app.notice_text("Choose both a workspace folder and a vault project note.", error=True)
            return

        def work():
            if self.app.desktop.sandbox is not None:
                rec = {"id": f"sb-{len(self.examples.get(vault, [])) + 1}", "workspace_path": ws,
                       "project_path": proj, "project_title": Path(proj).stem}
                self.examples.setdefault(vault, []).append(rec)
                return self.read_data(vault)
            project_context.add_binding(vault, ws, proj, state_root=self._state_root(), track_markdown=track_docs)
            return self.read_data(vault)

        def show(res):
            self.workspace_var.set("")
            self.track_docs.set(False)
            self.apply_snapshot(vault, res)
            self.app.notice_text("Project workspace binding saved.")

        self.app.run(work, show, "Saving project binding…", "Could not save project binding.")

    def remove_selected(self) -> None:
        vault = self.vault
        sel = self.list_box.curselection()
        if vault is None or self.app.busy or not sel or sel[0] >= len(self.bindings):
            return
        bid = self.bindings[sel[0]]["id"]

        def work():
            if self.app.desktop.sandbox is not None:
                self.examples[vault] = [b for b in self.examples.get(vault, []) if b.get("id") != bid]
                return self.read_data(vault)
            project_context.remove_binding(vault, bid, state_root=self._state_root())
            return self.read_data(vault)

        self.app.run(
            work,
            lambda res: (self.apply_snapshot(vault, res), self.app.notice_text("Project binding removed.")),
            "Removing project binding…",
            "Could not remove project binding.",
        )

    def _on_binding_selected(self, _event=None) -> None:
        sel = self.list_box.curselection()
        if sel and sel[0] < len(self.bindings):
            bpath = self.bindings[sel[0]].get("project_path", "")
            self.workspace_var.set(self.bindings[sel[0]].get("workspace_path", ""))
            self.track_docs.set("markdown_baseline" in self.bindings[sel[0]])
            matched = next((f"{c['title']} ({c['path']})" for c in self.choices if c["path"] == bpath), "")
            # M34: Clear picker if bound project is archived/missing instead of leaving a stale unrelated project!
            self.project_var.set(matched)
        self.render()

    def _show_map_diff_dialog(self, proj: str, res: dict) -> None:
        """Show the actual managed project map diff preview before writing (M34-M35)."""
        if res.get("error"):
            self.app.notice_text(str(res["error"]), error=True)
            return
        if res.get("noop"):
            self.app.notice_text(
                self.app.t("Project map for {project} is already up to date ({count} linked notes).",
                           project=Path(proj).stem, count=res.get("children", 0))
            )
            return
        px = self.app.px
        win = tk.Toplevel(self.app.root)
        win.title(self.app.t("Map preview: {project}", project=Path(proj).stem))
        win.configure(background=PAPER, padx=px(14), pady=px(12))
        win.transient(self.app.root)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)
        self.app.label(
            win,
            self.app.t("Map preview for {project}: {count} linked notes.", project=Path(proj).stem, count=res.get("children", 0)),
            size=11, bold=True, background=PAPER,
        ).grid(row=0, column=0, sticky="w", pady=(0, px(8)))
        txt = tk.Text(win, wrap="word", font=self.app.face(10), background=CARD, foreground=INK,
                      relief="flat", padx=px(10), pady=px(8))
        txt.grid(row=1, column=0, sticky="nsew")
        txt.insert("1.0", res.get("diff_preview") or res.get("map_block") or "")
        txt.configure(state="disabled")
        scr = ttk.Scrollbar(win, orient="vertical", style="Apps.Vertical.TScrollbar", command=txt.yview)
        scr.grid(row=1, column=1, sticky="ns")
        txt.configure(yscrollcommand=scr.set)
        ttk.Button(win, text=self.app.t("Close"), command=win.destroy, style="Quiet.TButton").grid(
            row=2, column=0, columnspan=2, sticky="e", pady=(px(8), 0))
        win.geometry(f"{px(640)}x{px(400)}")
        self.app.notice_text(
            self.app.t("Map preview for {project}: {count} linked notes.", project=Path(proj).stem, count=res.get("children", 0))
        )

    def preview_selected_map(self) -> None:
        vault = self.vault
        if vault is None or self.app.busy:
            return
        proj = self._selected_project_path()
        if not proj:
            self.app.notice_text("Select a project note first.", error=True)
            return
        self.app.run(
            lambda: project_context.refresh_project_map(vault, proj, dry_run=True),
            lambda res: self._show_map_diff_dialog(proj, res),
            "Previewing managed project map…",
            "Could not preview managed project map.",
        )

    def refresh_selected_map(self) -> None:
        vault = self.vault
        if vault is None or self.app.busy:
            return
        # Always target the unambiguously displayed project_picker selection (Section 5.4)!
        proj = self._selected_project_path()
        if not proj:
            self.app.notice_text("Select a project note first.", error=True)
            return
        dry = self.app.desktop.sandbox is not None
        self.app.run(
            lambda: project_context.refresh_project_map(vault, proj, dry_run=dry),
            lambda res: self.app.notice_text(
                self.app.t("Project map refreshed ({count} linked notes).", count=res.get("children", 0))
                if not res.get("error") else str(res["error"]),
                error=bool(res.get("error")),
            ),
            "Refreshing managed project map…",
            "Could not refresh managed project map.",
        )

    def render(self) -> None:
        t = self.app.t
        idle = not self.app.busy
        editable = idle and self.vault is not None
        choice_labels = tuple(f"{c['title']} ({c['path']})" for c in self.choices)
        if tuple(self.project_picker.cget("values")) != choice_labels:
            self.project_picker.configure(values=choice_labels)
        if choice_labels and self.project_var.get() not in choice_labels:
            self.project_var.set(choice_labels[0])

        selected_idx = self.list_box.curselection()[0] if self.list_box.curselection() else None
        rows = [f"{b.get('project_title') or b.get('project_path')}  ←  {b.get('workspace_path')}" for b in self.bindings]
        current_rows = list(self.list_box.get(0, "end"))
        if current_rows != rows:
            self.list_box.delete(0, "end")
            for r in rows:
                self.list_box.insert("end", r)
            if selected_idx is not None and selected_idx < len(rows):
                self.list_box.selection_set(selected_idx)

        has_sel = bool(self.list_box.curselection())
        self.status_var.set(
            t("Select a vault above to bind project folders.") if self.vault is None
            else t("{count} bound workspace folders", count=len(self.bindings))
        )
        set_widget_state(self.workspace_entry, "normal" if editable else "disabled")
        set_widget_state(self.track_docs_button, "normal" if editable else "disabled")
        set_widget_state(self.browse_button, "normal" if editable else "disabled")
        set_widget_state(self.project_picker, "readonly" if editable and bool(choice_labels) else "disabled")
        set_widget_state(self.bind_button, "normal" if editable and bool(choice_labels) else "disabled")
        set_widget_state(self.remove_button, "normal" if editable and has_sel else "disabled")
        set_widget_state(self.preview_map_button, "normal" if editable and bool(choice_labels) else "disabled")
        set_widget_state(self.map_button, "normal" if editable and bool(choice_labels) else "disabled")
        set_widget_state(self.refresh_button, "normal" if editable else "disabled")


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
        self._last_content_height = 0
        self._scroll_y = 0
        self._pending_scroll_y = None
        self._scroll_job = None
        self._wheel_accum = 0.0
        self._scrollregion_job = None
        self._prewarm_worker = ThreadPoolExecutor(max_workers=1)
        self._prewarm = None
        self._pointer_focus = False
        self._windowing = str(app.root.tk.call("tk", "windowingsystem"))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        px = app.px
        self.heading = app.page_heading(self, "Settings")
        app.label(self.heading, "Manage the app, maintenance, backups, and local search.", size=11, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(px(5), 0))

        self.canvas = tk.Canvas(self, highlightthickness=0, background=PAPER, borderwidth=0)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.scrollbar = scrollbar = ttk.Scrollbar(
            self, orient="vertical", command=self._scrollbar_yview, style="Apps.Vertical.TScrollbar"
        )
        # Auto-hiding the scrollbar must leave wrapped settings at the same width.
        self.columnconfigure(1, minsize=scrollbar.winfo_reqwidth() + px(6))
        scrollbar.grid(row=1, column=1, sticky="ns", padx=(px(6), 0))
        # Keep yscrollcommand truthy (cleared in tests) without letting the empty canvas hide the scrollbar.
        self.canvas.configure(yscrollcommand=lambda _start, _end: None)
        self._content_frame = content = tk.Frame(self.canvas, background=PAPER)
        content.place(x=0, y=0, relwidth=1)
        if self._windowing == "win32":
            content.bind("<Map>", lambda _: composite_surface(content), add="+")
        content.columnconfigure(0, weight=1)
        content.bind("<Configure>", self.update_scroll_region)
        self.canvas.bind("<Configure>", self.resize_content)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Button-4>", lambda _: self.scroll(-3))
        self.canvas.bind("<Button-5>", lambda _: self.scroll(3))

        app.label(content, "Application", size=12, bold=True, background=PAPER).grid(row=0, column=0, sticky="w")
        application = self.section(content, 1)
        application.columnconfigure(0, weight=1)
        app.label(application, "Language", size=11, bold=True).grid(row=0, column=0, sticky="w")
        app.label(application, "Choose the language used in CM1B.", size=10, color=MUTED).grid(
            row=1, column=0, sticky="w", pady=(px(3), 0))
        self.language_picker = ttk.Combobox(application, textvariable=self.language, values=list(LANGUAGES.values()),
                                            state="readonly", width=13, style="Card.TCombobox")
        self.language_picker.grid(row=0, column=1, rowspan=2, sticky="e", padx=(px(10), 0))
        self.language_picker.bind("<<ComboboxSelected>>", self.change_language)
        from .background import LABELS
        app.label(application, "Startup and tray", size=11, bold=True).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(px(15), px(4)))
        self.background_vars = {}
        self.background_controls = {}
        app.label(application, "Notifications", size=11, bold=True).grid(
            row=6, column=0, sticky="w", pady=(px(13), px(4)))
        self.test_notification = app.caption(ttk.Button(
            application, command=self.send_test, style="CardQuiet.TButton"), "Send test notification")
        self.test_notification.grid(row=6, column=1, rowspan=2, sticky="e")
        for row, (key, caption) in enumerate(LABELS.items(), 3):
            if row >= 6:
                row += 1
            var = self.background_vars[key] = tk.BooleanVar(self, value=app.background.prefs[key])
            control = self.background_controls[key] = app.caption(ttk.Checkbutton(
                application, variable=var, command=self.apply_background, style="Card.TCheckbutton"), caption)
            control.grid(row=row, column=0, columnspan=2, sticky="w", padx=(px(20) if key in ("hidden", "pending", "maintenance", "connections") else 0, 0),
                         pady=px(2))
        note = app.label(application, "While CM1B is open, alerts show counts or status only. "
                         "Your system controls how they appear. Scheduled jobs run independently.", size=9, color=MUTED)
        note.grid(row=11, column=0, columnspan=2, sticky="ew", pady=(px(5), 0))
        self.wrap_label(note)

        self.system_title = app.label(content, "System", size=12, bold=True, background=PAPER)
        self.system_title.grid(row=2, column=0, sticky="w", pady=(px(12), 0))
        self.archive_model = MaintenanceModelPanel(self.section(content, 3), app, self.wrap_label)
        system = self.section(content, 4)
        system.columnconfigure(0, weight=1)
        self.backup_title = app.label(system, "Local vault backup", size=19, display=True)
        self.backup_title.grid(row=0, column=0, sticky="ew")
        self.reset_button = ttk.Button(system, command=self.request_reload, style="CardQuiet.TButton")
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
        self.open_button = ttk.Button(system, command=self.open_folder, style="CardQuiet.TButton")
        self.open_button.grid(row=5, column=1, sticky="e", padx=(px(8), 0))
        location_help = app.label(system, variable=self.location_hint, size=9, color=MUTED)
        location_help.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(px(2), px(8)))
        self.wrap_label(location_help)

        actions = tk.Frame(system, background=CARD)
        actions.grid(row=7, column=0, columnspan=2, sticky="ew")
        app.label(actions, "Frequency", size=9, bold=True).grid(row=0, column=0, sticky="w", padx=(0, px(6)), pady=(0, px(4)))
        self.frequency_picker = ttk.Combobox(actions, textvariable=self.frequency, width=13,
                                             state="readonly", style="Card.TCombobox")
        self.frequency_picker.grid(row=1, column=0, sticky="w", padx=(0, px(6)))
        self.frequency_picker.bind("<<ComboboxSelected>>", lambda _: self.render())

        self.extra_label = app.label(actions, "Weekday", size=9, bold=True)
        self.extra_label.grid(row=0, column=1, sticky="w", padx=(0, px(6)), pady=(0, px(4)))
        self.weekday_picker = ttk.Combobox(actions, textvariable=self.weekday, width=6,
                                           state="readonly", style="Card.TCombobox")
        self.weekday_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))
        self.day_picker = ttk.Combobox(actions, textvariable=self.day, width=4,
                                       values=tuple(str(d) for d in range(1, 29)),
                                       state="readonly", style="Card.TCombobox")
        self.day_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))

        app.label(actions, "Time (HH:MM)", size=9, bold=True).grid(row=0, column=2, sticky="w", pady=(0, px(4)))
        self.time_entry = ttk.Entry(actions, textvariable=self.time, width=8, style="Backup.TEntry",
                                    font=app.face(10))
        self.time_entry.grid(row=1, column=2, sticky="w")
        self.time_entry.bind("<Return>", lambda _: self.change_schedule("set"))
        self.save_button = ttk.Button(actions, command=lambda: self.change_schedule("set"), style="Update.TButton")
        self.save_button.grid(row=1, column=3, sticky="w", padx=px(8))
        self.off_button = ttk.Button(actions, command=lambda: self.change_schedule("remove"), style="CardQuiet.TButton")
        app.caption(self.off_button, "Turn off schedule").grid(row=1, column=4, sticky="w")

        self.drive_backup = DriveBackupPanel(self.section(content, 5), app, self.wrap_label)
        self.project_bindings = ProjectBindingsPanel(self.section(content, 6), app, self.wrap_label)

        app.label(content, "Search", size=12, bold=True, background=PAPER).grid(
            row=7, column=0, sticky="w", pady=(px(12), 0))
        self.embedding = EmbeddingPanel(self.section(content, 8), app, self.wrap_label)
        if self.app.desktop.sandbox is not None:
            app.label(content, "Sandbox changes stay in this preview.", size=9, color=MUTED, background=PAPER).grid(
                row=9, column=0, sticky="w", pady=px(8))

        # Keep keyboard-focused controls reachable in a short window without
        # jumping the canvas out from under a mouse click on a combobox.
        for control in (self.language_picker, *self.background_controls.values(), self.reset_button, location, self.open_button,
                        self.frequency_picker, self.weekday_picker, self.day_picker, self.time_entry,
                        self.save_button, self.off_button, *self.archive_model.fields, self.archive_model.save_button,
                        self.archive_model.refresh_button, *self.drive_backup.fields,
                        *self.project_bindings.fields,
                        *self.embedding.fields, self.embedding.test_button,
                        self.embedding.enable_button, self.embedding.off_button, self.embedding.stop_button):
            control.bind("<ButtonPress-1>", self._mark_pointer_focus, add="+")
            control.bind("<FocusIn>", self.show_control, add="+")
        widgets = [content]
        while widgets:
            widget = widgets.pop()
            widgets.extend(widget.winfo_children())
            widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
            widget.bind("<Button-4>", lambda e: self._on_linux_wheel(e, -3), add="+")
            widget.bind("<Button-5>", lambda e: self._on_linux_wheel(e, 3), add="+")
        self.render()

    def close(self):
        if self._scroll_job is not None:
            try:
                self.after_cancel(self._scroll_job)
            except tk.TclError:
                pass
            self._scroll_job = None
        self._discard_prewarm()
        self._prewarm_worker.shutdown(wait=False, cancel_futures=True)
        self.archive_model.close()

    def _mark_pointer_focus(self, _event=None):
        self._pointer_focus = True
        self.after_idle(self._clear_pointer_focus)

    def _clear_pointer_focus(self):
        self._pointer_focus = False

    def _content_height(self) -> int:
        req = self._content_frame.winfo_reqheight()
        return req if req > 1 else self._content_frame.winfo_height()

    def _max_scroll(self) -> int:
        total = self._content_height()
        visible = self.canvas.winfo_height()
        return max(0, total - visible) if visible > 1 else 0

    def _sync_scrollbar(self):
        if not self.canvas.cget("yscrollcommand"):
            return
        total = max(1, self._content_height())
        visible = max(1, self.canvas.winfo_height())
        if visible >= total:
            self.app.show_scrollbar(self.scrollbar, "0.0", "1.0")
            return
        start = max(0.0, min(1.0, self._scroll_y / total))
        end = max(start, min(1.0, (self._scroll_y + visible) / total))
        self.app.show_scrollbar(self.scrollbar, str(start), str(end))

    def _set_scroll(self, target_y: int):
        clamped = max(0, min(self._max_scroll(), int(target_y)))
        self._pending_scroll_y = None
        if clamped != self._scroll_y:
            self._scroll_y = clamped
            self._content_frame.place_configure(y=-clamped)
        self._sync_scrollbar()

    def _queue_scroll(self, target_y: int):
        clamped = max(0, min(self._max_scroll(), int(target_y)))
        if self._scroll_job is None:
            self._set_scroll(clamped)
            self._scroll_job = self.after(16, self._flush_scroll)
        else:
            self._pending_scroll_y = clamped

    def _flush_scroll(self):
        self._scroll_job = None
        if not self.winfo_exists():
            return
        if self._pending_scroll_y is not None:
            target = self._pending_scroll_y
            self._pending_scroll_y = None
            if target != self._scroll_y:
                self._set_scroll(target)
                self._scroll_job = self.after(16, self._flush_scroll)

    def _scrollbar_yview(self, action, *args):
        if action == "moveto" and args:
            total = max(1, self._content_height())
            self._queue_scroll(round(float(args[0]) * total))
        elif action == "scroll" and len(args) >= 2:
            count = int(args[0])
            what = args[1]
            step = max(24, self.canvas.winfo_height() - self.app.px(40)) if what == "pages" else max(16, self.app.px(24))
            base = self._pending_scroll_y if self._pending_scroll_y is not None else self._scroll_y
            self._queue_scroll(base + count * step)

    def _combobox_popdown_open(self, widget) -> bool:
        if not isinstance(widget, ttk.Combobox):
            return False
        try:
            popup = self.tk.call("ttk::combobox::PopdownWindow", widget._w)
            return bool(self.tk.getboolean(self.tk.call("winfo", "ismapped", popup)))
        except tk.TclError:
            return False

    def _on_mousewheel(self, event):
        if self._combobox_popdown_open(event.widget):
            return None
        delta = getattr(event, "delta", 0)
        if not delta:
            return "break"
        if self._windowing == "aqua":
            steps = -int(delta)
            if steps == 0:
                steps = -1 if delta > 0 else 1
        else:
            # Windows/X11: standard mouse notch is +-120; precision touchpads emit smaller deltas.
            self._wheel_accum += -delta / 40.0
            steps = int(self._wheel_accum)
            if steps == 0:
                return "break"
            self._wheel_accum -= steps
        return self.scroll(steps)

    def _on_linux_wheel(self, event, steps: int):
        if self._combobox_popdown_open(event.widget):
            return None
        return self.scroll(steps)

    def section(self, parent, row):
        px = self.app.px
        frame = tk.Frame(parent, background=CARD, padx=px(16), pady=px(11),
                         highlightbackground=RULE, highlightcolor=RULE, highlightthickness=1)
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
        if event.width <= 1:
            return
        if event.width != self.content_width:
            self.content_width = event.width
            # Use the viewport width as input. A label's own requested width changes
            # when it wraps and can feed back into Tk's grid on X11.
            width = self.content_width - 2 * (self.app.px(16) + 1)
            for label, fraction, inset in self.wrapped_labels:
                self.app.wrap(label, int(width * fraction) - inset)
        self.update_scroll_region()

    def update_scroll_region(self, event=None):
        if event is not None and event.widget is self._content_frame:
            if event.height == self._last_content_height:
                return
            self._last_content_height = event.height
        if self._scrollregion_job is not None:
            return
        self._scrollregion_job = self.after_idle(self._apply_scroll_region)

    def _apply_scroll_region(self):
        self._scrollregion_job = None
        if not self.winfo_exists():
            return
        self._set_scroll(self._scroll_y)

    def scroll(self, direction):
        max_scroll = self._max_scroll()
        if max_scroll <= 0:
            return "break"
        step = max(16, self.app.px(20))
        base = self._pending_scroll_y if self._pending_scroll_y is not None else self._scroll_y
        self._queue_scroll(base + direction * step)
        return "break"

    def show_maintenance(self):
        if self.app.active_view is self:
            self.update_idletasks()
            if self.app.active_view is self and self.canvas.winfo_ismapped():
                self._set_scroll(self.system_title.winfo_y())

    def show_backup(self):
        if self.app.active_view is self and self.canvas.winfo_ismapped():
            self.update_idletasks()
            visible = self.canvas.winfo_height()
            if self._max_scroll() > 0 and visible > 1:
                origin = self._content_frame.winfo_rooty()
                actions_bottom = self.save_button.winfo_rooty() - origin + self.save_button.winfo_height() + self.app.px(8)
                title_top = self.backup_title.winfo_rooty() - origin
                top = max(title_top - self.app.px(6), actions_bottom - visible)
                self._set_scroll(top)

    def show_control(self, event):
        if self._pointer_focus:
            return
        visible = self.canvas.winfo_height()
        if self._max_scroll() <= 0 or visible <= 1:
            return
        control = event.widget
        origin = self._content_frame.winfo_rooty()
        top = control.winfo_rooty() - origin
        bottom = top + control.winfo_height()
        if top < self._scroll_y:
            self._set_scroll(max(0, top - 8))
        elif bottom > self._scroll_y + visible:
            self._set_scroll(bottom - visible + 8)

    def request_reload(self):
        self._discard_prewarm()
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

    def _read_snapshot(self, vault: Path):
        """Read all 5 Settings cards concurrently without blocking the UI thread."""
        profile = self.archive_model.profile()
        sandbox = self.app.desktop.sandbox is not None
        state_dir = self.app.desktop.state_dir
        maint_state = state_dir / "maintenance" if sandbox else None

        def read_model():
            try:
                if sandbox:
                    return self.archive_model.examples.get(vault, self.archive_model.example_model())
                return model_settings(vault, profile)
            except Exception:
                return None

        def read_archive_sched():
            try:
                return self.archive_model.schedule_operation(vault, "status")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                return None

        def read_local_backup():
            try:
                folder = backup_folder(vault, state_root=maint_state)
                exists = folder.is_dir()
            except (OSError, ValueError, RuntimeError):
                return None, False, None
            try:
                status = self.operation(vault, "status")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                status = None
            return folder, exists, status

        def read_drive():
            try:
                return self.drive_backup.operation(vault, "status")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                return None

        def read_embedding():
            try:
                return active_model(vault, state_dir)
            except (OSError, ReviewError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                return None

        def read_bindings():
            try:
                return self.project_bindings.read_data(vault)
            except Exception:
                return None

        if sandbox:
            return (read_model(), read_archive_sched(), read_local_backup(), read_drive(), read_embedding(), read_bindings())
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_model = pool.submit(read_model)
            f_arch = pool.submit(read_archive_sched)
            f_local = pool.submit(read_local_backup)
            f_drive = pool.submit(read_drive)
            f_embed = pool.submit(read_embedding)
            f_bind = pool.submit(read_bindings)
            return (f_model.result(), f_arch.result(), f_local.result(), f_drive.result(), f_embed.result(), f_bind.result())

    def _apply_snapshot(self, vault: Path, result: tuple) -> None:
        if vault != self.vault:
            return
        active, arch_sched, (folder, exists, status), drive_st, embed_val, bind_data = result
        old_time = (self.status or {}).get("time") or "23:30"
        keep_edit = self.time.get() != old_time
        self.folder, self.folder_available, self.status = folder, exists, status
        self.unavailable = self.status is None
        if self.status is not None:
            if not keep_edit:
                self.time.set(self.status.get("time") or "23:30")
            freq = self.status.get("frequency") or "daily"
            self.frequency.set(self.app.t(FREQUENCY_LABELS.get(freq, "Daily")))
            self.weekday.set(self.app.t(self.status.get("weekday") or "Sun"))
            self.day.set(str(self.status.get("day") or 1))
        self.archive_model.apply_snapshot(vault, active, arch_sched)
        self.drive_backup.apply_snapshot(vault, drive_st)
        self.project_bindings.apply_snapshot(vault, bind_data)
        self.embedding.apply_snapshot(vault, embed_val)
        self.app.notice_text("")
        self.render()
        self.update_scroll_region()

    def _discard_prewarm(self):
        if self._prewarm is not None:
            self._prewarm[2].cancel()
            self._prewarm = None

    def prewarm(self):
        """Read once, including when the initial page is Pending Notes."""
        vault = self.app.vault
        if (vault is None or self.app.desktop.sandbox is not None or self.app.active_view is self
                or (self.vault == vault and not self.needs_read)):
            return
        self._discard_prewarm()
        future = self._prewarm_worker.submit(self._read_snapshot, vault)
        self._prewarm = vault, monotonic(), future

    def _take_prewarm(self, vault):
        if self._prewarm is None:
            return None
        source, started, future = self._prewarm
        self._prewarm = None
        if source != vault or monotonic() - started > 30:
            future.cancel()
            return None
        return future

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
            self.archive_model.reset_for_vault(self.vault)
            self.drive_backup.reset_for_vault(self.vault)
            self.project_bindings.reset_for_vault(self.vault)
            self.embedding.reset_for_vault(self.vault)
        if self.needs_read and self.vault is not None and not self.app.busy:
            self.needs_read = False
            future = self._take_prewarm(self.vault)
            if future is not None and future.done():
                if future.exception() is None:
                    self._apply_snapshot(self.vault, future.result())
                    return
                future = None
            self.load_all(future)
        else:
            self.archive_model.sync(self.vault)
            self.drive_backup.sync(self.vault)
            self.embedding.sync(self.vault)
        self.render()

    def load_all(self, future=None):
        """Read all Settings cards concurrently in one single background pass."""
        vault = self.vault
        if vault is None:
            return
        # Wait on the app worker, never in a Tk callback. The prefetch runs
        # on its own executor, so opening mid-read cannot start a second scan.
        self.app.run(
            future.result if future is not None else lambda: self._read_snapshot(vault),
            lambda result: self._apply_snapshot(vault, result),
            "Reading backup settings…",
            "Could not read the backup settings.",
        )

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

    def send_test(self):
        if self.app.busy or not self.app.background.prefs["notifications"]:
            return
        def complete(sent):
            self.app.notice_text("Test sent. Check your system notifications." if sent else
                                 "Notification unavailable. Check system permissions and try again.", error=not sent)
        self.app.run(lambda: self.app.background.notify("test"), complete,
                     "Sending test notification…", "Notification unavailable. Check system permissions and try again.")

    def apply_background(self):
        prefs = {k: v.get() for k, v in self.background_vars.items()}
        if not prefs["login"]:
            prefs["hidden"] = False
        self.app.background.apply(prefs)
        self.app.updates.announce_connections()
        self.render()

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
        lang_label = LANGUAGES[self.app.language]
        if self.language.get() != lang_label:
            self.language.set(lang_label)
        set_widget_state(self.language_picker, "readonly" if idle else "disabled")
        for key, widget in self.background_controls.items():
            if self.background_vars[key].get() != self.app.background.prefs[key]:
                self.background_vars[key].set(self.app.background.prefs[key])
            enabled = idle and (key != "hidden" or self.app.background.prefs["login"])
            if key in ("pending", "maintenance", "connections"):
                enabled = enabled and self.app.background.prefs["notifications"]
            set_widget_state(widget, "normal" if enabled else "disabled")
        can_test = idle and self.app.background.prefs["notifications"] and not self.app.desktop.sandbox
        set_widget_state(self.test_notification, "normal" if can_test else "disabled")
        self.vault_name.set((self.vault.name or str(self.vault)) if self.vault else t("No vault selected"))
        self.location.set(str(self.folder) if self.folder else "")
        hint = ("This folder is created on the first backup." if self.folder else
                "The backup folder is unavailable." if self.unavailable else
                "Choose a vault above to see where the ZIP files will go." if not self.vault else "")
        self.location_hint.set(t(hint) if not self.folder_available else "")
        self.schedule.set(self.schedule_text())
        self.last_backup.set(self.last_backup_text())
        freq_vals = tuple(t(FREQUENCY_LABELS[f]) for f in FREQUENCIES)
        if tuple(self.frequency_picker.cget("values")) != freq_vals:
            self.frequency_picker.configure(values=freq_vals)
        freq = self.selected_frequency()
        freq_text = t(FREQUENCY_LABELS[freq])
        if self.frequency.get() != freq_text:
            self.frequency.set(freq_text)
        wd_vals = tuple(t(d) for d in WEEKDAYS)
        if tuple(self.weekday_picker.cget("values")) != wd_vals:
            self.weekday_picker.configure(values=wd_vals)
        wd_text = t(self.selected_weekday())
        if self.weekday.get() != wd_text:
            self.weekday.set(wd_text)
        if freq == "weekly":
            if self.extra_label.cget("text") != t("Weekday"):
                self.extra_label.configure(text=t("Weekday"))
            set_visible(self.extra_label, True)
            set_visible(self.weekday_picker, True)
            set_visible(self.day_picker, False)
        elif freq == "monthly":
            if self.extra_label.cget("text") != t("Day"):
                self.extra_label.configure(text=t("Day"))
            set_visible(self.extra_label, True)
            set_visible(self.day_picker, True)
            set_visible(self.weekday_picker, False)
        else:
            set_visible(self.extra_label, False)
            set_visible(self.weekday_picker, False)
            set_visible(self.day_picker, False)
        registered = bool(self.status and self.status.get("registered"))
        editable = idle and self.status is not None
        set_widget_state(self.frequency_picker, "readonly" if editable else "disabled")
        set_widget_state(self.weekday_picker, "readonly" if editable else "disabled")
        set_widget_state(self.day_picker, "readonly" if editable else "disabled")
        set_widget_state(self.time_entry, "normal" if editable else "disabled")
        save_label = ("Save backup time" if registered else
                      ("Schedule daily backup" if freq == "daily" else "Schedule backup"))
        save_text = t(save_label)
        if self.save_button.cget("text") != save_text:
            self.save_button.configure(text=save_text)
        set_widget_state(self.save_button, "normal" if editable else "disabled")
        set_widget_state(self.off_button, "normal" if editable and registered else "disabled")
        set_widget_state(self.reset_button, "normal" if idle and self.vault else "disabled")
        open_text = t("Open folder" if self.folder_available else "Copy folder path")
        if self.open_button.cget("text") != open_text:
            self.open_button.configure(text=open_text)
        set_widget_state(self.open_button, "normal" if idle and self.folder is not None else "disabled")
        self.drive_backup.render()
        self.project_bindings.render()
