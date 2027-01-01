"""Archive model preferences and dedicated schedule for the selected vault."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from payload.scripts.osb_platform import hermes_home
from .. import archive_schedule
from ..maintenance import (DEFAULT_WINDOW_DAYS, INDIVIDUAL_SOURCE_CLIENTS, SOURCE_CLIENTS, SOURCE_LABELS,
                           WINDOW_DAY_CHOICES, legacy_source_client, parse_day, parse_frequency, parse_time,
                           parse_weekday, parse_window_days)
from ..maintenance_model import ArchiveModel, model_settings, native_inference_catalog, save_model_settings
from ..maintenance_providers import (AGY_VARIANT, API_PROVIDERS, EFFORTS, GO_BASE, PROVIDERS,
                                     ModelOption, model_catalog)
from ..maintenance_scheduler import FREQUENCIES, WEEKDAYS
from .appearance import set_visible, set_widget_state
from .window import CARD, MUTED, RULE


FREQUENCY_LABELS = {
    "daily": "Daily",
    "twice_daily": "Twice daily",
    "weekly": "Weekly",
    "monthly": "Monthly",
}


def format_cadence(t, status: dict | None, *, fallback_off: str = "Off") -> str:
    if not status:
        return t(fallback_off)
    time_text = status.get("time")
    if status.get("registered") and time_text:
        if not status.get("active", True):
            return t("Paused by the system") + " · " + time_text + ". " + t("Save the time to register the job again.")
        freq = status.get("frequency") or "daily"
        if freq == "twice_daily":
            hour, minute = (int(part) for part in time_text.split(":"))
            second = f"{(hour + 12) % 24:02d}:{minute:02d}"
            return t("Twice daily at {time} & {second}", time=time_text, second=second)
        if freq == "weekly":
            wd = status.get("weekday") or "Sun"
            return t("Weekly ({weekday}) at {time}", weekday=t(wd), time=time_text)
        if freq == "monthly":
            dom = int(status.get("day") or 1)
            return t("Monthly (day {day}) at {time}", day=dom, time=time_text)
        return t("Daily at {time}", time=time_text)
    if time_text:
        return t("Schedule needs repair") + ". " + t("Save the time to register the job again.")
    return t(fallback_off)


class MaintenanceModelPanel:
    def __init__(self, frame, app, wrap_label):
        self.app = app
        self.vault = self.active = None
        self.reload = self.catalog_pending = False
        self.sched_needs_read = False
        self.sched_unavailable = False
        self.sched_status: dict | None = None
        self.examples = {}
        self.example_schedules = {}
        self._catalog_cache: dict[tuple, tuple] = {}
        self._catalog_worker = ThreadPoolExecutor(max_workers=1)
        self._catalog_future = None
        self._catalog_poll_timer = None
        self.models: tuple[ModelOption, ...] = ()
        self.labels: dict[str, str] = {}
        self.native_providers: tuple[str, ...] = ()
        self.status = tk.StringVar()
        self.model = tk.StringVar()
        self.provider = tk.StringVar()
        self.effort = tk.StringVar()
        self.base_url = tk.StringVar()
        self.key_env = tk.StringVar()
        self.source_client = tk.StringVar()
        self.source_vars: dict[str, tk.BooleanVar] = {
            key: tk.BooleanVar(value=(key == "hermes")) for key in INDIVIDUAL_SOURCE_CLIENTS
        }
        self.window_days = tk.StringVar()
        self.hermes_profile = tk.StringVar()
        self.sched_text = tk.StringVar()
        self.sched_last = tk.StringVar()
        self.sched_frequency = tk.StringVar()
        self.sched_weekday = tk.StringVar()
        self.sched_day = tk.StringVar(value="1")
        self.sched_time = tk.StringVar(value="22:30")
        px = app.px
        for column, weight in enumerate((2, 4, 1)):
            frame.columnconfigure(column, weight=weight)
        app.label(frame, "Maintenance model", size=19, display=True).grid(row=0, column=0, columnspan=2, sticky="w")
        self.refresh_button = app.caption(ttk.Button(frame, command=self.refresh, style="CardQuiet.TButton"),
                                          "Refresh model list")
        self.refresh_button.grid(row=0, column=2, sticky="e")
        intro = app.label(frame, "The selected provider receives the approved archive context during scheduled maintenance.",
                          size=10, color=MUTED)
        intro.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(px(5), px(5)))
        wrap_label(intro)
        status = app.label(frame, variable=self.status, size=10, bold=True)
        status.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, px(8)))
        wrap_label(status)
        choices = []
        for column, label, var in ((0, "Provider", self.provider), (1, "Model ID", self.model),
                                   (2, "Reasoning effort", self.effort)):
            app.label(frame, label, size=9, bold=True).grid(row=3, column=column, sticky="w", padx=(0, px(5)))
            picker = ttk.Combobox(frame, textvariable=var, width=1, style="Card.TCombobox")
            picker.grid(row=4, column=column, sticky="ew", padx=(0, px(5)), pady=(px(3), px(5)))
            choices.append(picker)
        self.provider_picker, self.model_picker, self.effort_picker = choices
        self.provider_picker.bind("<<ComboboxSelected>>", self.provider_changed)
        self.provider_picker.bind("<Return>", self.provider_changed)
        self.model_picker.bind("<<ComboboxSelected>>", lambda _: self.set_efforts())
        self.model_picker.bind("<FocusOut>", lambda _: self.set_efforts())
        self.effort_picker.bind("<<ComboboxSelected>>", self.effort_changed)

        api = self.api_fields = tk.Frame(frame, background=CARD)
        api.columnconfigure(0, weight=3)
        api.columnconfigure(1, weight=2)
        self.api_url_label = app.label(api, "API base URL", size=9, bold=True)
        self.api_url_label.grid(row=0, column=0, sticky="w")
        self.api_url = ttk.Entry(api, textvariable=self.base_url, style="Backup.TEntry")
        self.api_url.grid(row=1, column=0, sticky="ew", padx=(0, px(6)), pady=(px(3), 0))
        app.label(api, "API key environment variable", size=9, bold=True).grid(row=0, column=1, sticky="w")
        self.api_key = ttk.Entry(api, textvariable=self.key_env, style="Backup.TEntry")
        self.api_key.grid(row=1, column=1, sticky="ew", pady=(px(3), 0))
        api.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(px(4), px(7)))

        src = self.source_fields = tk.Frame(frame, background=CARD)
        src.columnconfigure(0, weight=1)
        src.columnconfigure(1, weight=2)

        self.sources_box = tk.Frame(src, background=CARD)
        self.sources_box.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, px(8)))
        self.sources_box.columnconfigure(0, weight=1)
        sources_head = tk.Frame(self.sources_box, background=CARD)
        sources_head.grid(row=0, column=0, sticky="ew")
        sources_head.columnconfigure(0, weight=1)
        app.label(sources_head, "Conversations included in maintenance", size=9, bold=True).grid(
            row=0, column=0, sticky="w"
        )
        self.select_detected_button = app.caption(
            ttk.Button(sources_head, command=self.select_detected_sources, style="CardQuiet.TButton"),
            "Select detected",
        )
        self.select_detected_button.grid(row=0, column=1, sticky="e")
        sources_hint = app.label(
            self.sources_box,
            "Choose which AI apps CM1B reads during scheduled maintenance. "
            "All profiles are scanned automatically for Hermes and OpenClaw.",
            size=9, color=MUTED,
        )
        sources_hint.grid(row=1, column=0, sticky="ew", pady=(px(3), px(5)))
        wrap_label(sources_hint)

        sources_grid = tk.Frame(self.sources_box, background=CARD)
        sources_grid.grid(row=2, column=0, sticky="ew")
        for col in range(3):
            sources_grid.columnconfigure(col, weight=1, uniform="src")
        self.source_checks: dict[str, ttk.Checkbutton] = {}
        for idx, key in enumerate(INDIVIDUAL_SOURCE_CLIENTS):
            chk = ttk.Checkbutton(
                sources_grid,
                text=SOURCE_LABELS[key],
                variable=self.source_vars[key],
                command=self.source_toggled,
                style="Card.TCheckbutton",
                takefocus=True,
            )
            chk.grid(row=idx // 3, column=idx % 3, sticky="w", padx=(0, px(8)), pady=(0, px(4)))
            self.source_checks[key] = chk

        app.label(src, "Lookback window", size=9, bold=True).grid(row=1, column=0, sticky="w", padx=(0, px(6)))
        self.window_picker = ttk.Combobox(src, textvariable=self.window_days, width=1, style="Card.TCombobox")
        self.window_picker.grid(row=2, column=0, sticky="ew", padx=(0, px(6)), pady=(px(3), 0))

        self.profile_box = tk.Frame(src, background=CARD)
        self.profile_box.columnconfigure(0, weight=1)
        app.label(self.profile_box, "Hermes report profile (all profiles are scanned)", size=9, bold=True).grid(
            row=0, column=0, sticky="w")
        self.hermes_profile_picker = ttk.Combobox(self.profile_box, textvariable=self.hermes_profile, width=1,
                                                  style="Card.TCombobox")
        self.hermes_profile_picker.grid(row=1, column=0, sticky="ew", pady=(px(3), 0))
        self.profile_box.grid(row=1, column=1, rowspan=2, sticky="ew")
        src.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(0, px(7)))

        self.save_button = app.caption(ttk.Button(frame, command=self.save, style="Update.TButton"),
                                       "Save maintenance model")
        self.save_button.grid(row=7, column=0, columnspan=3, sticky="w", pady=(px(3), 0))

        # Dedicated conversation archive maintenance schedule (independent from local vault backup).
        tk.Frame(frame, background=RULE, height=1).grid(row=8, column=0, columnspan=3, sticky="ew", pady=(px(11), px(9)))
        sched = self.schedule_frame = tk.Frame(frame, background=CARD)
        sched.grid(row=9, column=0, columnspan=3, sticky="ew")
        sched.columnconfigure(0, weight=1)
        app.label(sched, "Archive maintenance schedule", size=12, bold=True).grid(row=0, column=0, sticky="w")
        sched_head_btns = tk.Frame(sched, background=CARD)
        sched_head_btns.grid(row=0, column=1, sticky="e")
        self.report_button = app.caption(
            ttk.Button(sched_head_btns, command=self.open_report, style="CardQuiet.TButton"), "View report"
        )
        self.report_button.grid(row=0, column=0, padx=(0, px(6)))
        self.sched_refresh_button = app.caption(
            ttk.Button(sched_head_btns, command=self.request_schedule_reload, style="CardQuiet.TButton"), "Refresh"
        )
        self.sched_refresh_button.grid(row=0, column=1)
        sched_summary = tk.Frame(sched, background=CARD)
        sched_summary.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(5), px(7)))
        sched_summary.columnconfigure(0, weight=1)
        sched_summary.columnconfigure(1, weight=1)
        app.label(sched_summary, "Schedule", size=9, bold=True).grid(row=0, column=0, sticky="w")
        app.label(sched_summary, "Last archive run", size=9, bold=True).grid(row=0, column=1, sticky="w")
        sl = app.label(sched_summary, variable=self.sched_text, size=10)
        sl.grid(row=1, column=0, sticky="nw", padx=(0, px(8)), pady=(px(3), 0))
        wrap_label(sl, 0.5, px(8))
        lr = app.label(sched_summary, variable=self.sched_last, size=10)
        lr.grid(row=1, column=1, sticky="nw", pady=(px(3), 0))
        wrap_label(lr, 0.5, px(8))

        controls = tk.Frame(sched, background=CARD)
        controls.grid(row=2, column=0, columnspan=2, sticky="ew")
        app.label(controls, "Frequency", size=9, bold=True).grid(row=0, column=0, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.sched_freq_picker = ttk.Combobox(controls, textvariable=self.sched_frequency, width=13,
                                              state="readonly", style="Card.TCombobox")
        self.sched_freq_picker.grid(row=1, column=0, sticky="w", padx=(0, px(6)))
        self.sched_freq_picker.bind("<<ComboboxSelected>>", lambda _: self.render_schedule())

        self.sched_extra_label = app.label(controls, "Day", size=9, bold=True)
        self.sched_extra_label.grid(row=0, column=1, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.sched_weekday_picker = ttk.Combobox(controls, textvariable=self.sched_weekday, width=6,
                                                 state="readonly", style="Card.TCombobox")
        self.sched_weekday_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))
        self.sched_day_picker = ttk.Combobox(controls, textvariable=self.sched_day, width=4,
                                             values=tuple(str(d) for d in range(1, 29)),
                                             state="readonly", style="Card.TCombobox")
        self.sched_day_picker.grid(row=1, column=1, sticky="w", padx=(0, px(6)))

        app.label(controls, "Time (HH:MM)", size=9, bold=True).grid(row=0, column=2, sticky="w", padx=(0, px(6)), pady=(0, px(3)))
        self.sched_time_entry = ttk.Entry(controls, textvariable=self.sched_time, width=8,
                                          style="Backup.TEntry", font=app.face(10))
        self.sched_time_entry.grid(row=1, column=2, sticky="w", padx=(0, px(6)))
        self.sched_time_entry.bind("<Return>", lambda _: self.change_archive_schedule("set"))

        self.sched_save_button = ttk.Button(controls, command=lambda: self.change_archive_schedule("set"),
                                            style="Update.TButton")
        self.sched_save_button.grid(row=1, column=3, sticky="w", padx=(0, px(6)))
        self.sched_off_button = app.caption(
            ttk.Button(controls, command=lambda: self.change_archive_schedule("remove"), style="CardQuiet.TButton"),
            "Turn off schedule",
        )
        self.sched_off_button.grid(row=1, column=4, sticky="w")

        self.fields = [
            *choices, self.api_url, self.api_key, self.select_detected_button, *self.source_checks.values(),
            self.window_picker, self.hermes_profile_picker, self.report_button, self.sched_refresh_button,
            self.sched_freq_picker, self.sched_weekday_picker, self.sched_day_picker, self.sched_time_entry,
            self.sched_save_button, self.sched_off_button,
        ]
        self.render()

    def close(self):
        if self._catalog_poll_timer is not None:
            try:
                self.app.root.after_cancel(self._catalog_poll_timer)
            except tk.TclError:
                pass
            self._catalog_poll_timer = None
        self._catalog_worker.shutdown(wait=False, cancel_futures=True)

    def _window_label(self, days: int) -> str:
        if days == 0:
            return self.app.t("All history")
        return self.app.t("{days} days", days=days)

    def selected_window_days(self) -> int:
        return parse_window_days(self.window_days.get().strip() or DEFAULT_WINDOW_DAYS)

    def profile(self):
        for client, _ in self.app.rows.values():
            if client.kind == "hermes":
                return client.config.parent
        return hermes_home()

    def _is_multi_provider(self, active=None) -> bool:
        target = self.active if active is None else active
        return bool(target and target.backend in ("guarded", "cm1b"))

    def provider_key(self):
        displayed = self.provider.get().strip()
        if self._is_multi_provider():
            return next((key for key, label in PROVIDERS.items() if self.app.t(label) == displayed), displayed)
        return displayed

    def model_id(self):
        text = self.model.get().strip()
        return self.labels.get(text, text)

    def selected_effort(self):
        value = self.effort.get().strip()
        return "" if value == self.app.t("Provider default") else value

    def selected_source_clients(self) -> tuple[str, ...]:
        return tuple(key for key in INDIVIDUAL_SOURCE_CLIENTS if self.source_vars[key].get())

    def selected_source_client(self) -> str:
        chosen = self.selected_source_clients()
        return legacy_source_client(chosen) if chosen else ""

    def _source_label(self, key: str) -> str:
        return self.app.t(SOURCE_LABELS.get(key, SOURCE_LABELS["hermes"]))

    def _source_badge_text(self, key: str) -> str:
        t = self.app.t
        name = t(SOURCE_LABELS[key])
        if self.active is None or not self.active.detected_sources:
            return name
        info = next(((det, count) for k, det, count in self.active.detected_sources if k == key), None)
        if info is None:
            return name
        detected, count = info
        if not detected:
            return t("{name} (not found)", name=name)
        if key in ("hermes", "openclaw"):
            if count > 1:
                return t("{name} ({count} profiles)", name=name, count=count)
            if count == 1:
                return t("{name} (1 profile)", name=name)
        return t("{name} (detected)", name=name)

    def source_toggled(self):
        chosen = self.selected_source_clients()
        self.source_client.set(legacy_source_client(chosen) if chosen else "")
        self.render()

    def select_detected_sources(self):
        if self.app.busy or self.active is None:
            return
        detected_keys = tuple(key for key, det, _ in self.active.detected_sources if det)
        if not detected_keys:
            self.app.notice_text("No detected conversation sources found on this computer.", error=True)
            return
        for key in INDIVIDUAL_SOURCE_CLIENTS:
            self.source_vars[key].set(key in detected_keys)
        self.source_client.set(legacy_source_client(detected_keys))
        self.render()
        self.app.notice_text(self.app.t("Selected {count} detected conversation sources.", count=len(detected_keys)))

    def selected_hermes_profile(self):
        value = self.hermes_profile.get().strip()
        if not value or value == self.app.t("Default profile"):
            return "default"
        return value

    def _hermes_profile_label(self, key: str) -> str:
        if key in ("", "default", "all"):
            return self.app.t("Default profile")
        return key

    def selected_sched_frequency(self) -> str:
        displayed = self.sched_frequency.get().strip()
        for key in FREQUENCIES:
            if self.app.t(FREQUENCY_LABELS[key]) == displayed or key == displayed:
                return key
        return "daily"

    def selected_sched_weekday(self) -> str:
        displayed = self.sched_weekday.get().strip()
        for day in WEEKDAYS:
            if self.app.t(day) == displayed or day == displayed:
                return day
        return "Sun"

    def api_values(self):
        provider = self.provider_key()
        return (self.base_url.get().strip() if provider == "chat-api" else "",
                self.key_env.get().strip() if provider in ("go-api", "chat-api") else "")

    def reset_for_vault(self, vault):
        self.vault, self.active = vault, None
        self.models = ()
        self.labels = {}
        self.model_picker.configure(values=())
        self.native_providers = ()
        self.sched_status = None
        self.sched_unavailable = False
        self.sched_time.set("22:30")
        self.sched_frequency.set(self.app.t(FREQUENCY_LABELS["daily"]))
        self.sched_weekday.set(self.app.t("Sun"))
        self.sched_day.set("1")
        for var in (self.model, self.provider, self.effort, self.base_url, self.key_env,
                    self.source_client, self.window_days, self.hermes_profile):
            var.set("")
        for key, var in self.source_vars.items():
            var.set(key == "hermes")
        self.reload = False
        self.sched_needs_read = False
        self.catalog_pending = False

    def apply_snapshot(self, vault, active, sched_status):
        if vault != self.vault:
            return
        self.sched_status = sched_status
        self.sched_unavailable = sched_status is None
        if sched_status is not None:
            self.sched_time.set(sched_status.get("time") or "22:30")
            freq = sched_status.get("frequency") or "daily"
            self.sched_frequency.set(self.app.t(FREQUENCY_LABELS.get(freq, "Daily")))
            self.sched_weekday.set(self.app.t(sched_status.get("weekday") or "Sun"))
            self.sched_day.set(str(sched_status.get("day") or 1))
        if active is not None:
            self.set_active(active)
            if active.backend in ("hermes", "guarded", "cm1b") and active.provider not in ("chat-api", "go-api", "ollama"):
                self._warm_catalog_quietly()
        else:
            self.render()

    def _warm_catalog_quietly(self):
        """Populate model dropdown options in background without locking Settings controls."""
        if self.active is None or self.vault is None:
            return
        vault = self.vault
        provider = self.provider_key()
        backend = self.active.backend
        profile = self.profile()
        base_url, key_env = self.api_values()
        cache_key = (backend, provider, base_url, key_env)
        cached = self._catalog_cache.get(cache_key)
        if cached is not None:
            self._apply_catalog(cached, notify=False)
            return

        def fetch():
            if backend == "hermes":
                return native_inference_catalog(profile, provider)
            return (), model_catalog(provider, base_url=base_url, key_env=key_env)

        future = self._catalog_worker.submit(fetch)
        self._catalog_future = future

        def poll():
            self._catalog_poll_timer = None
            try:
                if not self.app.root.winfo_exists():
                    return
            except tk.TclError:
                return
            if not future.done():
                self._catalog_poll_timer = self.app.root.after(80, poll)
                return
            if future is not self._catalog_future:
                return
            try:
                result = future.result()
            except Exception:
                return
            self._catalog_cache[cache_key] = result
            if vault == self.vault and self.active is not None and provider == self.provider_key() and self.api_values() == (base_url, key_env):
                self._apply_catalog(result, notify=False)

        self._catalog_poll_timer = self.app.root.after(80, poll)

    def _apply_catalog(self, result, *, notify: bool = True):
        current = self.model_id()
        self.native_providers, self.models = result
        self.labels = {f"{option.name} · {option.id}" if option.name != option.id else option.id: option.id
                       for option in self.models}
        self.model_picker.configure(values=tuple(self.labels))
        if current:
            self.pick_model(current)
        elif self.models and self.active and self.active.backend != "hermes":
            self.pick_model(self.models[0].id)
        self.set_efforts()
        if notify:
            self.app.notice_text(self.app.t("{count} models available", count=len(self.models))
                                 if self.models else "No models listed. Check the selected provider.")

    def sync(self, vault):
        if vault != self.vault:
            self.reset_for_vault(vault)
            self.reload = vault is not None
            self.sched_needs_read = vault is not None
        if not self.app.busy:
            if self.reload:
                self.reload = False
                self.read()
            elif self.sched_needs_read:
                self.sched_needs_read = False
                self.read_schedule()
            elif self.catalog_pending:
                self.catalog_pending = False
                self.load_catalog()
        self.render()

    def request_schedule_reload(self):
        self.sched_needs_read = self.vault is not None
        self.sync(self.vault)

    def schedule_operation(self, vault, action, time=None, *, frequency="daily", weekday="Sun", day=1):
        if self.app.desktop.sandbox is None:
            return archive_schedule.manage(vault, action, time, frequency=frequency, weekday=weekday, day=day)
        if action == "set":
            self.example_schedules[vault] = {"time": time, "frequency": frequency, "weekday": weekday, "day": day}
        elif action == "remove":
            self.example_schedules.pop(vault, None)
        saved = self.example_schedules.get(vault)
        return {
            "registered": saved is not None,
            "active": saved is not None,
            "time": saved["time"] if saved else None,
            "frequency": saved["frequency"] if saved else "daily",
            "weekday": saved["weekday"] if saved else "Sun",
            "day": saved["day"] if saved else 1,
            "last_result": None,
        }

    def read_schedule(self):
        vault = self.vault
        if vault is None:
            return

        def work():
            try:
                return self.schedule_operation(vault, "status")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                return None

        def show(result):
            if vault != self.vault:
                return
            self.sched_status = result
            self.sched_unavailable = result is None
            if result is not None:
                self.sched_time.set(result.get("time") or "22:30")
                freq = result.get("frequency") or "daily"
                self.sched_frequency.set(self.app.t(FREQUENCY_LABELS.get(freq, "Daily")))
                self.sched_weekday.set(self.app.t(result.get("weekday") or "Sun"))
                self.sched_day.set(str(result.get("day") or 1))
            self.render_schedule()
            if self.catalog_pending and not self.app.busy:
                self.catalog_pending = False
                self.load_catalog()

        self.app.run(work, show, "Reading archive schedule…", "Could not read the archive schedule.")

    def change_archive_schedule(self, action):
        vault = self.vault
        if vault is None or vault != self.app.vault or self.sched_status is None or self.app.busy:
            return
        t = self.app.t
        time_val = None
        freq = self.selected_sched_frequency()
        wd = self.selected_sched_weekday()
        dom = parse_day(self.sched_day.get().strip() or "1")
        if action == "remove":
            if not self.sched_status.get("registered") or not messagebox.askyesno(
                    t("Turn off archive maintenance schedule?"),
                    t("Scheduled conversation archive maintenance for {vault} will stop.", vault=vault.name),
                    parent=self.app.root):
                return
        else:
            try:
                time_val = parse_time(self.sched_time.get().strip())
                freq = parse_frequency(freq)
                wd = parse_weekday(wd)
            except ValueError:
                self.app.notice_text("Use a time such as 22:30.", error=True)
                self.sched_time_entry.focus_set()
                return

        def show(result):
            if vault != self.vault:
                return
            self.sched_status = result
            self.sched_time.set(result.get("time") or "22:30")
            self.sched_frequency.set(t(FREQUENCY_LABELS.get(result.get("frequency") or "daily", "Daily")))
            self.sched_weekday.set(t(result.get("weekday") or "Sun"))
            self.sched_day.set(str(result.get("day") or 1))
            self.render_schedule()
            msg = (t("Archive maintenance schedule turned off.") if action == "remove"
                   else t("Archive maintenance schedule saved."))
            self.app.notice_text(msg)

        self.app.run(
            lambda: self.schedule_operation(vault, action, time_val, frequency=freq, weekday=wd, day=dom),
            show, "Saving the archive schedule…", "Could not change the archive schedule.",
        )

    def refresh(self):
        if self.active is None or self.active.backend in ("none", "unsupported"):
            self.reload = self.vault is not None
            self.sched_needs_read = self.vault is not None
        else:
            if self._is_multi_provider():
                self.refresh_providers()
            cache_key = (self.active.backend, self.provider_key(), *self.api_values())
            self._catalog_cache.pop(cache_key, None)
            self.catalog_pending = True
        self.sync(self.vault)

    def refresh_providers(self):
        from ..maintenance_providers import discovered_providers

        if self.active.backend == "cm1b" or "chat-api" in self.active.providers:
            providers = (*self.active.providers, *discovered_providers())
            self.active = replace(self.active, providers=tuple(dict.fromkeys(providers)))

    @staticmethod
    def example_model() -> ArchiveModel:
        return ArchiveModel(
            "example", "", "", "high",
            selected_sources=("hermes", "codex", "antigravity"),
            detected_sources=(
                ("hermes", True, 2),
                ("openclaw", False, 0),
                ("codex", True, 1),
                ("claude-code", False, 0),
                ("antigravity", True, 1),
                ("opencode", False, 0),
            ),
        )

    def read(self):
        vault, profile = self.vault, self.profile()

        def work():
            if self.app.desktop.sandbox is not None:
                return self.examples.get(vault, self.example_model())
            return model_settings(vault, profile)

        def show(result):
            if vault == self.vault:
                self.set_active(result)
                if result.backend in ("hermes", "guarded", "cm1b"):
                    self.catalog_pending = result.provider not in ("chat-api", "go-api", "ollama")
                if self.sched_needs_read:
                    self.sched_needs_read = False
                    self.read_schedule()

        self.app.run(work, show, "Reading the archive model…", "Could not read the archive model settings.")

    def set_active(self, active):
        self.active = active
        self.model.set(active.model)
        self.provider.set(self.app.t(PROVIDERS.get(active.provider, active.provider)))
        self.effort.set(active.effort)
        self.base_url.set(active.base_url or (GO_BASE if active.provider == "go-api" else ""))
        self.key_env.set(active.key_env)
        chosen = active.selected_sources or ((active.source_client,) if active.source_client in INDIVIDUAL_SOURCE_CLIENTS else INDIVIDUAL_SOURCE_CLIENTS)
        for key in INDIVIDUAL_SOURCE_CLIENTS:
            self.source_vars[key].set(key in chosen)
        self.source_client.set(legacy_source_client(chosen))
        self.window_days.set(self._window_label(active.window_days))
        self.hermes_profile.set(self._hermes_profile_label(active.hermes_profile or "default"))
        self.render()

    def provider_changed(self, _event=None):
        if self.app.busy or self.active is None:
            return
        provider = self.provider_key()
        self.labels, self.models = {}, ()
        self.model_picker.configure(values=())
        self.model.set("")
        self.effort.set("")
        if provider == self.active.provider:
            self.model.set(self.active.model)
            self.effort.set(self.active.effort)
        self.base_url.set(GO_BASE if provider == "go-api" else self.active.base_url if provider == "chat-api" else "")
        self.key_env.set(self.active.key_env if provider == self.active.provider else "")
        self.set_efforts()
        self.catalog_pending = provider != "chat-api" or bool(self.base_url.get())
        self.sync(self.vault)

    def load_catalog(self):
        if self.active is None or self.active.backend not in ("guarded", "cm1b", "hermes"):
            return
        provider, vault = self.provider_key(), self.vault
        backend, profile = self.active.backend, self.profile()
        base_url, key_env = self.api_values()
        if provider == "chat-api" and not base_url:
            self.app.notice_text("Enter the API base URL, then refresh the model list.")
            return

        def work():
            if backend == "hermes":
                return native_inference_catalog(profile, provider)
            return (), model_catalog(provider, base_url=base_url, key_env=key_env)

        def show(result):
            if vault != self.vault or provider != self.provider_key() or self.api_values() != (base_url, key_env):
                return
            self._catalog_cache[(backend, provider, base_url, key_env)] = result
            self._apply_catalog(result, notify=True)

        self.app.run(work, show, "Refreshing available models…", "Could not refresh the model list.")

    def pick_model(self, ident):
        self.model.set(next((label for label, value in self.labels.items() if value == ident), ident))

    def set_efforts(self):
        if not self.active:
            return
        provider, ident = self.provider_key(), self.model_id()
        option = next((option for option in self.models if option.id == ident), None)
        levels = option.efforts if option else EFFORTS
        if provider == "agy":
            match = AGY_VARIANT.fullmatch(ident)
            if match:
                known = {item.id for item in self.models} | set(self.active.options) | {ident}
                levels = tuple(e for e in ("low", "medium", "high", "xhigh") if f"{match[1]}-{e}" in known)
                self.effort.set(match[2])
        if provider == "ollama" and not option:
            levels = ("",)
        default = self.app.t("Provider default")
        self.effort_picker.configure(values=tuple(level or default for level in levels))
        effort = self.selected_effort()
        self.effort.set((effort if effort in levels else levels[0]) or default)

    def effort_changed(self, _event=None):
        if self.provider_key() == "agy":
            match = AGY_VARIANT.fullmatch(self.model_id())
            if match:
                self.pick_model(f"{match[1]}-{self.effort.get()}")

    def _report_file(self) -> Path | None:
        if self.vault is None or self.app.desktop.sandbox is not None:
            return None
        from_status = (self.sched_status or {}).get("report_path") if isinstance(self.sched_status, dict) else None
        if isinstance(from_status, str) and Path(from_status).is_file():
            return Path(from_status)
        cand = archive_schedule.report_path(self.vault)
        if cand.is_file():
            return cand
        from ..maintenance import archive_receipt_path
        from ..archive_maintenance import report_path_for
        alt = report_path_for(archive_receipt_path(self.vault))
        return alt if alt.is_file() else None

    def open_report(self):
        if self.app.busy or self.vault is None:
            return
        target = self._report_file()
        if target is None:
            self.app.notice_text("No maintenance report saved yet.")
            return
        try:
            if sys.platform == "win32":
                os.startfile(str(target))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.app.notice_text("Could not open the maintenance report.", error=True)

    def _last_archive_text(self) -> str:
        t = self.app.t
        if self.sched_status is None:
            return t("Archive schedule unavailable.") if self.sched_unavailable else ""
        receipt = self.sched_status.get("last_result")
        if receipt is None:
            return t("No archive run recorded yet.")
        if not isinstance(receipt, dict):
            return t("Last archive result unavailable.")
        status_label = {
            "completed": "Completed",
            "completed_with_errors": "Completed with warnings",
            "failed": "Failed",
            "skipped_unconfigured": "Skipped (no model configured)",
            "skipped_no_state_db": "Skipped (no conversations found)",
        }.get(receipt.get("status"), str(receipt.get("status") or ""))
        output = t(status_label)
        try:
            when = datetime.fromisoformat(receipt.get("finished_at", "")).astimezone()
            output += " · " + when.strftime("%d.%m.%Y %H:%M" if self.app.language == "tr" else "%Y-%m-%d %H:%M")
        except (ValueError, TypeError, OverflowError, OSError):
            pass
        if isinstance(receipt.get("scanned"), int):
            parts = [t("{count} scanned", count=receipt["scanned"])]
            if receipt.get("created"):
                parts.append(t("{count} new", count=receipt["created"]))
            if receipt.get("updated"):
                parts.append(t("{count} updated", count=receipt["updated"]))
            if receipt.get("staged"):
                parts.append(t("{count} pending", count=receipt["staged"]))
            output += " · " + ", ".join(parts)
        return output

    def render_schedule(self):
        t = self.app.t
        idle = not self.app.busy
        freq_values = tuple(t(FREQUENCY_LABELS[f]) for f in FREQUENCIES)
        if tuple(self.sched_freq_picker.cget("values")) != freq_values:
            self.sched_freq_picker.configure(values=freq_values)
        current_freq = self.selected_sched_frequency()
        freq_text = t(FREQUENCY_LABELS[current_freq])
        if self.sched_frequency.get() != freq_text:
            self.sched_frequency.set(freq_text)
        wd_values = tuple(t(d) for d in WEEKDAYS)
        if tuple(self.sched_weekday_picker.cget("values")) != wd_values:
            self.sched_weekday_picker.configure(values=wd_values)
        wd_text = t(self.selected_sched_weekday())
        if self.sched_weekday.get() != wd_text:
            self.sched_weekday.set(wd_text)
        if current_freq == "weekly":
            if self.sched_extra_label.cget("text") != t("Weekday"):
                self.sched_extra_label.configure(text=t("Weekday"))
            set_visible(self.sched_extra_label, True)
            set_visible(self.sched_weekday_picker, True)
            set_visible(self.sched_day_picker, False)
        elif current_freq == "monthly":
            if self.sched_extra_label.cget("text") != t("Day"):
                self.sched_extra_label.configure(text=t("Day"))
            set_visible(self.sched_extra_label, True)
            set_visible(self.sched_day_picker, True)
            set_visible(self.sched_weekday_picker, False)
        else:
            set_visible(self.sched_extra_label, False)
            set_visible(self.sched_weekday_picker, False)
            set_visible(self.sched_day_picker, False)

        if self.vault is None:
            self.sched_text.set(t("Choose a vault to schedule archive maintenance."))
        elif self.sched_unavailable:
            self.sched_text.set(t("Schedule unavailable"))
        elif self.sched_status is None:
            self.sched_text.set(t("Reading archive schedule…"))
        else:
            cadence = format_cadence(t, self.sched_status)
            if self.sched_status.get("different_runtime") and self.sched_status.get("active", True):
                cadence += "\n" + t("This schedule uses a different copy. Save it again to use this one.")
            self.sched_text.set(cadence)
        self.sched_last.set(self._last_archive_text())
        registered = bool(self.sched_status and self.sched_status.get("registered"))
        editable = idle and self.sched_status is not None
        set_widget_state(self.sched_freq_picker, "readonly" if editable else "disabled")
        set_widget_state(self.sched_weekday_picker, "readonly" if editable else "disabled")
        set_widget_state(self.sched_day_picker, "readonly" if editable else "disabled")
        set_widget_state(self.sched_time_entry, "normal" if editable else "disabled")
        save_caption = t("Save archive schedule" if registered else "Schedule archive maintenance")
        if self.sched_save_button.cget("text") != save_caption:
            self.sched_save_button.configure(text=save_caption)
        set_widget_state(self.sched_save_button, "normal" if editable else "disabled")
        set_widget_state(self.sched_off_button, "normal" if editable and registered else "disabled")
        set_widget_state(self.sched_refresh_button, "normal" if idle and self.vault is not None else "disabled")
        has_report = self._report_file() is not None
        set_visible(self.report_button, has_report)
        if has_report:
            set_widget_state(self.report_button, "normal" if idle else "disabled")

    def render(self):
        backend = self.active.backend if self.active else ""
        provider = self.provider_key()
        t = self.app.t
        if backend in ("hermes", "guarded", "cm1b", "example"):
            status = t("Current model · {model}", model=self.active.model or (
                t("Not configured") if backend == "cm1b" else t("Hermes default")))
            if backend in ("guarded", "cm1b"):
                status += " · " + t(PROVIDERS.get(self.active.provider, self.active.provider))
            elif backend == "example":
                status += " · " + t("Sandbox preview")
            else:
                status += " · " + t("Blank fields inherit Hermes settings.")
        elif backend == "unsupported":
            status = t("This guarded archive needs a compatible model settings provider.")
        elif backend == "none":
            status = t("No scheduled conversation archive is configured for this vault.")
        elif self.vault is None:
            status = t("Choose a vault to see its maintenance model.")
        else:
            status = t("Reading the archive model…" if self.app.busy else "Refresh to read the archive model settings.")
        if self.status.get() != status:
            self.status.set(status)
        editable = backend in ("hermes", "guarded", "cm1b", "example") and not self.app.busy
        set_widget_state(self.refresh_button, "normal" if self.vault and not self.app.busy else "disabled")
        set_widget_state(self.save_button, "normal" if editable else "disabled")
        choices = (tuple(t(PROVIDERS[key]) for key in self.active.providers) if backend in ("guarded", "cm1b") else
                   tuple(dict.fromkeys(("", *self.native_providers, self.active.provider))) if editable else ())
        if tuple(self.provider_picker.cget("values")) != choices:
            self.provider_picker.configure(values=choices)
        set_widget_state(self.provider_picker, ("readonly" if backend in ("guarded", "cm1b") else "normal") if editable else "disabled")
        set_widget_state(self.model_picker, "normal" if editable else "disabled")
        set_widget_state(self.effort_picker, "readonly" if editable else "disabled")
        set_visible(self.api_fields, backend in ("guarded", "cm1b") and provider in ("go-api", "chat-api"))
        loading_source = self.active is None and self.vault is not None
        show_source = backend in ("cm1b", "example") or loading_source
        if backend in ("cm1b", "example"):
            for key, chk in self.source_checks.items():
                badge = self._source_badge_text(key)
                if chk.cget("text") != badge:
                    chk.configure(text=badge)
                set_widget_state(chk, "normal" if editable else "disabled")
            has_detected = any(det for _, det, _ in self.active.detected_sources)
            set_widget_state(self.select_detected_button, "normal" if editable and has_detected else "disabled")
            win_choices = tuple(self._window_label(d) for d in WINDOW_DAY_CHOICES)
            if tuple(self.window_picker.cget("values")) != win_choices:
                self.window_picker.configure(values=win_choices)
            set_widget_state(self.window_picker, "normal" if editable else "disabled")
            if not self.window_days.get():
                self.window_days.set(self._window_label(self.active.window_days))
            prof_choices = tuple(self._hermes_profile_label(p) for p in self.active.hermes_profiles)
            if tuple(self.hermes_profile_picker.cget("values")) != prof_choices:
                self.hermes_profile_picker.configure(values=prof_choices)
            set_widget_state(self.hermes_profile_picker, "readonly" if editable else "disabled")
        elif loading_source:
            for key, chk in self.source_checks.items():
                name = t(SOURCE_LABELS[key])
                if chk.cget("text") != name:
                    chk.configure(text=name)
                set_widget_state(chk, "disabled")
            set_widget_state(self.select_detected_button, "disabled")
            set_widget_state(self.window_picker, "disabled")
            set_widget_state(self.hermes_profile_picker, "disabled")
        set_visible(self.source_fields, show_source)
        chosen_sources = self.selected_source_clients()
        has_hermes = any(client.kind == "hermes" and client.installed for client, _ in self.app.rows.values()) or (
            self.profile() / "state.db"
        ).is_file()
        show_hermes_profile = show_source and (
            (loading_source and has_hermes) or ("hermes" in chosen_sources and (backend == "example" or has_hermes))
        )
        set_visible(self.profile_box, show_hermes_profile)
        set_widget_state(self.api_url, "normal" if editable and provider == "chat-api" else "readonly")
        set_widget_state(self.api_key, "normal" if editable else "disabled")
        if editable and not self.effort_picker.cget("values"):
            self.set_efforts()
        self.render_schedule()

    def save(self):
        if self.app.busy or self.active is None or self.vault != self.app.vault:
            return
        prior, vault, profile = self.active, self.vault, self.profile()
        model, provider, effort = self.model_id(), self.provider_key(), self.selected_effort()
        base_url, key_env = self.api_values()
        hermes_profile = self.selected_hermes_profile()
        selected_sources = self.selected_source_clients()
        if prior.backend in ("cm1b", "example") and not selected_sources:
            self.app.notice_text("Select at least one conversation source to include in maintenance.", error=True)
            return
        source_client = legacy_source_client(selected_sources) if selected_sources else "hermes"
        try:
            window_days = self.selected_window_days()
        except ValueError as err:
            self.app.notice_text(str(err), error=True)
            self.window_picker.focus_set()
            return
        if prior.backend in ("guarded", "cm1b") and (provider != prior.provider or base_url != prior.base_url):
            if not messagebox.askyesno(self.app.t("Change maintenance provider"), self.app.t(
                    "Allow scheduled archive maintenance to send its checked context to {provider}?",
                    provider=base_url or PROVIDERS.get(provider, provider)), parent=self.app.root):
                return

        def work():
            if prior.backend == "example":
                value = replace(prior, model=model, provider=provider, effort=effort,
                                source_client=source_client, selected_sources=selected_sources,
                                window_days=window_days)
                self.examples[vault] = value
                return value
            if prior.backend == "cm1b":
                return save_model_settings(vault, profile, prior, model, provider, effort,
                                           base_url=base_url, key_env=key_env,
                                           hermes_profile=hermes_profile, source_client=source_client,
                                           source_clients=selected_sources, window_days=window_days)
            return save_model_settings(vault, profile, prior, model, provider, effort,
                                       base_url=base_url, key_env=key_env)

        def show(result):
            if self.vault == vault:
                self.set_active(result)
                self.app.notice_text("Maintenance model saved. The next archive run uses this setting.")

        self.app.run(work, show, "Saving the archive model…", "Could not save the archive model settings.")
