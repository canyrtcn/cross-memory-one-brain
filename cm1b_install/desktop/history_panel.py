"""Maintenance History workspace page showing all scheduled and manual maintenance runs."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from payload.scripts.osb_platform import hermes_home
from .. import archive_maintenance, archive_schedule, maintenance
from ..maintenance_history import detail_segments, read_history, record_run, short_summary, status_category
from .appearance import set_widget_state
from .window import CARD, INK, MUTED, PAPER, RULE

FILTER_KEYS = ("all", "archive", "local_backup", "drive_backup")
FILTER_LABELS = {
    "all": "All runs",
    "archive": "Archive maintenance",
    "local_backup": "Local backups",
    "drive_backup": "Google Drive backups",
}
KIND_SHORT = {
    "archive": "Archive",
    "local_backup": "Local ZIP",
    "drive_backup": "Drive",
}
STATUS_SHORT = {
    "completed": "Completed",
    "completed_with_errors": "Warnings",
    "verified": "Verified",
    "held": "Held",
    "failed": "Failed",
    "skipped_unconfigured": "Skipped",
    "skipped_no_state_db": "Skipped",
    "skipped_no_sources": "Skipped",
    "dry_run": "Dry run",
}


class HistoryPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app = app
        self.vault: Path | None = None
        self.entries: list[dict] = []
        self.rows: dict[str, dict] = {}
        self.sandbox_entries: dict[Path, list[dict]] = {}
        self.filter_var = tk.StringVar()
        self.count_var = tk.StringVar()

        px = app.px
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        self.heading = heading = app.page_heading(self, "Maintenance History")
        head_actions = tk.Frame(heading, background=PAPER)
        head_actions.grid(row=0, column=1, rowspan=2, sticky="e")
        self.run_now_button = app.caption(
            ttk.Button(head_actions, command=self.run_manual_maintenance, style="Update.TButton"),
            "Run maintenance now",
        )
        self.run_now_button.grid(row=0, column=0, padx=(0, px(8)))
        self.refresh_button = app.caption(
            ttk.Button(head_actions, command=self.refresh, style="Quiet.TButton"),
            "Refresh",
        )
        self.refresh_button.grid(row=0, column=1)
        self.subtitle = app.label(
            heading,
            "Review every scheduled and manual archive run, backup result, changed note, and error.",
            size=11, color=MUTED, background=PAPER,
        )
        self.subtitle.grid(row=1, column=0, sticky="w", pady=(px(4), 0))

        toolbar = tk.Frame(self, background=PAPER)
        toolbar.grid(row=1, column=0, sticky="ew", pady=(0, px(10)))
        toolbar.columnconfigure(2, weight=1)
        app.label(toolbar, "Filter", size=9, bold=True, background=PAPER).grid(row=0, column=0, sticky="w", padx=(0, px(8)))
        self.filter_picker = ttk.Combobox(
            toolbar, textvariable=self.filter_var, width=22, state="readonly", style="Vault.TCombobox"
        )
        self.filter_picker.grid(row=0, column=1, sticky="w")
        self.filter_picker.bind("<<ComboboxSelected>>", lambda _: self.render_rows())
        app.label(toolbar, variable=self.count_var, size=9, color=MUTED, background=PAPER).grid(
            row=0, column=2, sticky="w", padx=(px(12), 0)
        )
        self.report_button = app.caption(
            ttk.Button(toolbar, command=self.open_selected_report, style="Quiet.TButton"),
            "View report",
        )
        self.report_button.grid(row=0, column=3, sticky="e")

        body = tk.Frame(self, background=PAPER)
        body.grid(row=2, column=0, sticky="nsew")
        body.columnconfigure(0, weight=5, uniform="hist")
        body.columnconfigure(1, weight=6, uniform="hist")
        body.rowconfigure(0, weight=1)

        list_card = tk.Frame(body, background=CARD, padx=px(10), pady=px(10),
                             highlightbackground=RULE, highlightthickness=1)
        list_card.grid(row=0, column=0, sticky="nsew", padx=(0, px(12)))
        list_card.columnconfigure(0, weight=1)
        list_card.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            list_card,
            columns=("trigger", "status", "summary"),
            show="tree headings",
            selectmode="browse",
            style="History.Treeview",
        )
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.heading("#0", text="Time & Type", anchor="w")
        self.tree.heading("trigger", text="Trigger", anchor="w")
        self.tree.heading("status", text="Status", anchor="w")
        self.tree.heading("summary", text="Outcome", anchor="w")
        self.tree.column("#0", width=px(124), minwidth=px(108), stretch=False, anchor="w")
        self.tree.column("trigger", width=px(64), minwidth=px(56), stretch=False, anchor="w")
        self.tree.column("status", width=px(72), minwidth=px(62), stretch=False, anchor="w")
        self.tree.column("summary", width=px(110), minwidth=px(84), stretch=True, anchor="w")
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.render_detail())
        list_scroll = ttk.Scrollbar(list_card, orient="vertical", command=self.tree.yview,
                                    style="Apps.Vertical.TScrollbar")
        list_scroll.grid(row=0, column=1, sticky="ns", padx=(px(6), 0))
        self.tree.configure(yscrollcommand=list_scroll.set)

        detail_card = tk.Frame(body, background=CARD, padx=px(16), pady=px(14),
                               highlightbackground=RULE, highlightthickness=1)
        detail_card.grid(row=0, column=1, sticky="nsew")
        detail_card.columnconfigure(0, weight=1)
        detail_card.rowconfigure(0, weight=1)
        self.detail = tk.Text(
            detail_card,
            wrap="word",
            background=CARD,
            foreground=INK,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=(app.family, 10),
            padx=px(4),
            pady=px(2),
            state="disabled",
            cursor="arrow",
        )
        self.detail.grid(row=0, column=0, sticky="nsew")
        detail_scroll = ttk.Scrollbar(detail_card, orient="vertical", command=self.detail.yview,
                                      style="Apps.Vertical.TScrollbar")
        detail_scroll.grid(row=0, column=1, sticky="ns", padx=(px(6), 0))
        self.detail.configure(yscrollcommand=detail_scroll.set)
        self.detail.tag_configure("title", font=(app.display_family, 18), foreground=INK, spacing3=px(6))
        self.detail.tag_configure("section", font=(app.family, 9, "bold"), foreground=MUTED, spacing1=px(6), spacing3=px(3))
        self.detail.tag_configure("label", font=(app.family, 10, "bold"), foreground=INK)
        self.detail.tag_configure("normal", font=(app.family, 10), foreground=INK)
        self.detail.tag_configure("muted", font=(app.family, 10), foreground=MUTED)
        self.detail.tag_configure("ok", font=(app.family, 10, "bold"), foreground="#2B6A45")
        self.detail.tag_configure("warn", font=(app.family, 10, "bold"), foreground="#9A5D16")
        self.detail.tag_configure("err", font=(app.family, 10, "bold"), foreground="#A63228")

        self.filter_var.set(app.t(FILTER_LABELS["all"]))
        self.relabel()

    def _sandbox_seed(self, vault: Path) -> list[dict]:
        if vault not in self.sandbox_entries:
            now = datetime.now(timezone.utc).isoformat()
            self.sandbox_entries[vault] = [
                {
                    "id": "sandbox-archive-1",
                    "kind": "archive",
                    "trigger": "scheduled",
                    "status": "completed",
                    "started_at": now,
                    "finished_at": now,
                    "duration_seconds": 14.2,
                    "provider": "agy",
                    "model": "gemini-helium-high",
                    "effort": "high",
                    "sources_selected": ["hermes", "codex", "antigravity"],
                    "sources_scanned": ["hermes", "codex", "antigravity"],
                    "profiles_scanned": ["default", "brain"],
                    "eligible_count": 3,
                    "scanned": 3,
                    "created": 1,
                    "updated": 1,
                    "staged": 0,
                    "noop": 1,
                    "opted_out": 0,
                    "redactions": 1,
                    "rejected_proposals": 0,
                    "created_notes": ["Inbox/automatic-notes/Release Strategy.md"],
                    "updated_notes": ["wiki/projects/CM1B.md"],
                    "staged_notes": [],
                    "errors": [],
                },
                {
                    "id": "sandbox-backup-1",
                    "kind": "local_backup",
                    "trigger": "scheduled",
                    "status": "verified",
                    "started_at": now,
                    "finished_at": now,
                    "duration_seconds": 1.1,
                    "archive": f"{vault.name}-2026-12-25.zip",
                    "bytes": 1_840_000,
                    "exit_code": 0,
                },
            ]
        return list(self.sandbox_entries[vault])

    def selected_filter(self) -> str:
        displayed = self.filter_var.get().strip()
        for key in FILTER_KEYS:
            if self.app.t(FILTER_LABELS[key]) == displayed or key == displayed:
                return key
        return "all"

    def relabel(self) -> None:
        t = self.app.t
        current_key = self.selected_filter()
        values = tuple(t(FILTER_LABELS[k]) for k in FILTER_KEYS)
        self.filter_picker.configure(values=values)
        self.filter_var.set(t(FILTER_LABELS[current_key]))
        self.tree.heading("#0", text=t("Time & Type"), anchor="w")
        self.tree.heading("trigger", text=t("Trigger"), anchor="w")
        self.tree.heading("status", text=t("Status"), anchor="w")
        self.tree.heading("summary", text=t("Outcome"), anchor="w")
        self.render_rows()

    def sync(self, force: bool = False) -> None:
        vault = self.app.vault
        changed = vault != self.vault
        if changed:
            self.vault = vault
            self.entries = []
        if vault is None:
            self.render_rows()
            return
        if (changed or force) and not self.app.busy:
            self.refresh()
        else:
            self.render_rows()

    def refresh(self) -> None:
        vault = self.app.vault
        if vault is None or self.app.busy:
            self.render_rows()
            return
        self.vault = vault

        def work():
            if self.app.desktop.sandbox is not None:
                return self._sandbox_seed(vault)
            return read_history(vault, limit=150)

        def show(rows):
            if vault != self.vault:
                return
            self.entries = rows
            self.render_rows()
            self.app.notice_text("")

        self.app.run(work, show, "Reading maintenance history…", "Could not read maintenance history.")

    def _format_row_time(self, iso: str | None) -> str:
        if not iso:
            return "—"
        try:
            dt = datetime.fromisoformat(iso).astimezone()
            return dt.strftime("%d.%m %H:%M" if self.app.language == "tr" else "%m-%d %H:%M")
        except (ValueError, TypeError, OverflowError, OSError):
            return str(iso)[:16]

    def render_rows(self, *, select_first: bool = False) -> None:
        t = self.app.t
        selected_id = None
        if not select_first:
            sel = self.tree.selection()
            if sel and sel[0] in self.rows:
                selected_id = self.rows[sel[0]].get("id")

        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        filt = self.selected_filter()
        visible = [e for e in self.entries if filt == "all" or e.get("kind") == filt]
        self.count_var.set(t("{count} runs", count=len(visible)) if self.vault else "")

        reselect = None
        for idx, entry in enumerate(visible):
            kind = entry.get("kind", "archive")
            label = f"{self._format_row_time(entry.get('finished_at') or entry.get('started_at'))} · {t(KIND_SHORT.get(kind, kind))}"
            trig = t("Manual" if entry.get("trigger") == "manual" else "Scheduled")
            status = t(STATUS_SHORT.get(entry.get("status", ""), str(entry.get("status") or "")))
            summ = short_summary(entry, self.app.language)
            iid = f"run-{idx}-{entry.get('id', idx)}"
            self.tree.insert("", "end", iid=iid, text=label, values=(trig, status, summ))
            self.rows[iid] = entry
            if selected_id and entry.get("id") == selected_id:
                reselect = iid

        children = self.tree.get_children()
        if reselect:
            self.tree.selection_set(reselect)
            self.tree.focus(reselect)
        elif children:
            self.tree.selection_set(children[0])
            self.tree.focus(children[0])
        self.render_detail()
        self.render_controls()

    def _selected_entry(self) -> dict | None:
        sel = self.tree.selection()
        return self.rows.get(sel[0]) if sel else None

    def render_controls(self) -> None:
        idle = not self.app.busy
        has_vault = self.app.vault is not None
        set_widget_state(self.refresh_button, "normal" if idle and has_vault else "disabled")
        set_widget_state(self.run_now_button, "normal" if idle and has_vault else "disabled")
        set_widget_state(self.filter_picker, "readonly" if idle else "disabled")
        entry = self._selected_entry()
        rep = entry.get("report_path") if entry else None
        has_rep = bool(rep and Path(str(rep)).is_file())
        set_widget_state(self.report_button, "normal" if idle and has_rep else "disabled")

    def render_detail(self) -> None:
        t = self.app.t
        entry = self._selected_entry()
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        if self.vault is None:
            self.detail.insert("end", t("Choose a vault to view its maintenance history."), "muted")
        elif entry is None:
            self.detail.insert("end", t("No maintenance runs recorded for this vault yet."), "muted")
        else:
            for text, tag in detail_segments(entry, self.app.language):
                self.detail.insert("end", text, tag)
        self.detail.configure(state="disabled")
        self.render_controls()

    def open_selected_report(self) -> None:
        entry = self._selected_entry()
        if not entry or self.app.busy:
            return
        rep = entry.get("report_path")
        if not rep or not Path(str(rep)).is_file():
            self.app.notice_text("No maintenance report saved yet.")
            return
        try:
            if sys.platform == "win32":
                os.startfile(str(rep))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(rep)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", str(rep)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.app.notice_text("Could not open the maintenance report.", error=True)

    def run_manual_maintenance(self) -> None:
        vault = self.app.vault
        if vault is None or self.app.busy:
            return
        t = self.app.t
        if self.app.desktop.sandbox is None:
            if not messagebox.askyesno(
                t("Run archive maintenance now?"),
                t("CM1B will scan unprocessed conversations from your selected sources and update {vault}.",
                  vault=vault.name),
                parent=self.app.root,
            ):
                return

        def work():
            if self.app.desktop.sandbox is not None:
                now = datetime.now(timezone.utc).isoformat()
                entry = {
                    "id": f"sandbox-manual-{len(self.sandbox_entries.get(vault, [])) + 1}",
                    "kind": "archive",
                    "trigger": "manual",
                    "status": "completed",
                    "started_at": now,
                    "finished_at": now,
                    "duration_seconds": 3.4,
                    "provider": "agy",
                    "model": "example-model",
                    "effort": "high",
                    "sources_selected": ["hermes", "codex", "antigravity"],
                    "sources_scanned": ["hermes", "codex"],
                    "profiles_scanned": ["default"],
                    "eligible_count": 1,
                    "scanned": 1,
                    "created": 1,
                    "updated": 0,
                    "staged": 0,
                    "noop": 0,
                    "opted_out": 0,
                    "redactions": 0,
                    "rejected_proposals": 0,
                    "created_notes": ["Inbox/automatic-notes/Manual Run Preview.md"],
                    "updated_notes": [],
                    "staged_notes": [],
                    "errors": [],
                }
                self._sandbox_seed(vault)
                self.sandbox_entries[vault].insert(0, entry)
                return entry, list(self.sandbox_entries[vault])

            loaded = maintenance.read_archive_full_config(vault)
            if loaded is None:
                raise RuntimeError("Configure a maintenance model in Settings first.")
            selection, report_profile, source_client = loaded
            source_clients = maintenance.read_archive_source_clients(vault)
            window_days = maintenance.read_archive_window_days(vault)
            _, _, sched_root = archive_schedule._scope(vault)
            receipt_path = sched_root / "last-run.json"
            try:
                res = archive_maintenance.run_configured_maintenance(
                    vault,
                    selection,
                    source_client=source_client,
                    source_clients=source_clients,
                    hermes_home_dir=hermes_home(),
                    report_profile=report_profile,
                    window_days=window_days,
                    receipt_path=receipt_path,
                    trigger="manual",
                )
            except Exception as err:
                now = datetime.now(timezone.utc).isoformat()
                fail = {
                    "started_at": now,
                    "finished_at": now,
                    "status": "failed",
                    "trigger": "manual",
                    "error": type(err).__name__,
                    "detail": str(err)[:240],
                }
                record_run(vault, "archive", fail, trigger="manual")
                raise
            return res, read_history(vault, limit=150)

        def done(payload):
            result, rows = payload
            if vault != self.vault:
                return
            self.entries = rows
            self.render_rows(select_first=True)
            status = result.get("status", "completed")
            if status == "completed":
                self.app.notice_text("Manual archive maintenance completed.")
            elif status == "completed_with_errors":
                self.app.notice_text("Manual archive maintenance completed with warnings.", error=True)
            else:
                self.app.notice_text("Manual archive maintenance finished.")

        self.app.run(work, done, "Running archive maintenance…", "Manual archive maintenance failed.")

    def close(self) -> None:
        pass
