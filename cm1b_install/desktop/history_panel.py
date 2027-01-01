"""Maintenance History workspace page showing all scheduled and manual maintenance runs."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from payload.scripts.osb_platform import hermes_home
from .. import archive_maintenance, archive_schedule, maintenance
from ..maintenance_history import detail_segments, read_additions, read_history, record_run, short_summary, status_category
from .appearance import set_visible, set_widget_state
from .window import CARD, CLAY, INK, MUTED, PAPER, RULE, SELECTED

FILTER_KEYS = ("all", "archive", "local_backup", "drive_backup")
FILTER_LABELS = {
    "all": "All runs",
    "archive": "Archive maintenance",
    "local_backup": "Local backups",
    "drive_backup": "Google Drive backups",
}
KIND_TITLES = {
    "archive": "Archive Maintenance",
    "local_backup": "Local Vault Backup",
    "drive_backup": "Google Drive Backup",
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
STATUS_STYLE = {
    "ok": ("#2B6A45", "#E6F2EB"),
    "warn": ("#9A5D16", "#F8EEDB"),
    "err": ("#A63228", "#F9E4E2"),
}
TRIGGER_STYLE = {
    "manual": ("#824128", "#F1E3D8"),
    "scheduled": ("#6D615C", "#EFEAE2"),
}
HOVER_BG = "#F6F1EA"
HOVER_ACCENT = "#D9C7B7"


def _compact_duration(seconds: float | int | None, language: str) -> str:
    if seconds is None:
        return ""
    try:
        sec = max(0.0, float(seconds))
    except (TypeError, ValueError):
        return ""
    if sec < 60:
        return f"{sec:.1f} sn" if language == "tr" else f"{sec:.1f}s"
    mins = int(sec // 60)
    rem = int(sec % 60)
    return f"{mins} dk {rem} sn" if language == "tr" else f"{mins}m {rem}s"


class HistoryPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app = app
        self.vault: Path | None = None
        self.entries: list[dict] = []
        self.rows: dict[str, dict] = {}
        self.row_order: list[str] = []
        self.selected_iid: str | None = None
        self.files_only = False
        self._preview = None
        self._preview_job = None
        self._hovered_iid: str | None = None
        self._cards: dict[str, dict] = {}
        self._outcome_labels: list[tk.Label] = []
        self.sandbox_entries: dict[Path, list[dict]] = {}
        self.filter_var = tk.StringVar()
        self.count_var = tk.StringVar()

        self._scroll_y = 0
        self._pending_scroll_y: int | None = None
        self._scroll_job: str | None = None
        self._wheel_accum = 0.0
        self._viewport_width = 0
        self._windowing = str(app.root.tk.call("tk", "windowingsystem"))

        px = app.px
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        self.heading = heading = app.page_heading(self, "Maintenance History")
        head_actions = tk.Frame(heading, background=PAPER)
        head_actions.grid(row=0, column=1, sticky="e")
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
            "Maintenance looks for lasting information in selected chats and updates notes. Wiki Gardener suggests how to organize existing notes.",
            size=11, color=MUTED, background=PAPER,
        )
        self.subtitle.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(4), 0))
        self.subtitle.bind("<Configure>", lambda e: app.wrap(self.subtitle, e.width))

        toolbar = tk.Frame(self, background=PAPER)
        self.confirmation = tk.Frame(self, background=CARD, padx=px(10), pady=px(7))
        self.confirmation.columnconfigure(0, weight=1)
        self.confirm_target = None
        self.description = app.label(self.confirmation, "", size=10)
        self.description.grid(row=0, column=0, sticky="ew", padx=(0, px(5)))
        self.description.bind("<Configure>", lambda event: app.wrap(self.description, event.width))
        app.caption(ttk.Button(self.confirmation, style="CardQuiet.TButton",
                               command=self.cancel_run), "Cancel").grid(row=0, column=1)
        app.caption(ttk.Button(self.confirmation, style="Update.TButton",
                               command=self.confirm_run), "Run now").grid(row=0, column=2, padx=(px(5), 0))
        toolbar.grid(row=1, column=0, sticky="ew", pady=(0, px(10)))
        toolbar.columnconfigure(2, weight=1)
        app.label(toolbar, "Filter", size=9, bold=True, background=PAPER).grid(
            row=0, column=0, sticky="w", padx=(0, px(8))
        )
        self.filter_picker = ttk.Combobox(
            toolbar, textvariable=self.filter_var, width=22, state="readonly", style="Vault.TCombobox"
        )
        self.filter_picker.grid(row=0, column=1, sticky="w")
        self.filter_picker.bind("<<ComboboxSelected>>", lambda _: self.render_rows())
        app.label(toolbar, variable=self.count_var, size=9, color=MUTED, background=PAPER).grid(
            row=0, column=2, sticky="w", padx=(px(12), 0)
        )
        self.settings_button = app.caption(
            ttk.Button(toolbar, command=self.open_settings, style="Quiet.TButton"), "Maintenance settings")
        self.settings_button.grid(row=0, column=3, sticky="e")

        body = tk.Frame(self, background=PAPER)
        body.grid(row=2, column=0, sticky="nsew")
        body.columnconfigure(0, weight=5, minsize=px(270), uniform="hist")
        body.columnconfigure(1, weight=6, minsize=px(290), uniform="hist")
        body.rowconfigure(0, weight=1)

        list_card = tk.Frame(body, background=CARD, highlightbackground=RULE, highlightthickness=1)
        list_card.grid(row=0, column=0, sticky="nsew", padx=(0, px(12)))
        list_card.columnconfigure(0, weight=1)
        list_card.rowconfigure(0, weight=1)

        self.list_viewport = tk.Canvas(
            list_card, background=CARD, highlightthickness=0, borderwidth=0, takefocus=1
        )
        self.list_viewport.grid(row=0, column=0, sticky="nsew", padx=(px(1), 0), pady=px(1))
        self.list_scroll = ttk.Scrollbar(
            list_card, orient="vertical", command=self._scrollbar_yview, style="Apps.Vertical.TScrollbar"
        )
        list_card.columnconfigure(1, minsize=self.list_scroll.winfo_reqwidth() + px(6))
        self.list_scroll.grid(row=0, column=1, sticky="ns", padx=(px(2), px(4)), pady=px(6))
        self.list_viewport.configure(yscrollcommand=lambda _s, _e: None)

        self._list_inner = tk.Frame(self.list_viewport, background=CARD)
        self._list_inner.place(x=0, y=0, relwidth=1)
        self._list_inner.columnconfigure(0, weight=1)
        self._list_inner.bind("<Configure>", self._on_content_configure)
        self.list_viewport.bind("<Configure>", self._on_viewport_configure)
        self.list_viewport.bind("<MouseWheel>", self._on_mousewheel)
        self.list_viewport.bind("<Button-4>", lambda _: self._scroll_steps(-3))
        self.list_viewport.bind("<Button-5>", lambda _: self._scroll_steps(3))
        self.list_viewport.bind("<Up>", lambda _: self._step_selection(-1))
        self.list_viewport.bind("<Down>", lambda _: self._step_selection(1))

        detail_card = tk.Frame(body, background=CARD, padx=px(16), pady=px(14),
                               highlightbackground=RULE, highlightthickness=1)
        detail_card.grid(row=0, column=1, sticky="nsew")
        detail_card.columnconfigure(0, weight=1)
        detail_card.rowconfigure(1, weight=1)
        self.tabs = tk.Frame(detail_card, background=CARD)
        self.tabs.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, px(9)))
        self.report_button = app.caption(
            ttk.Button(self.tabs, command=lambda: self.select_tab(False)), "Run report")
        self.report_button.grid(row=0, column=0)
        self.files_button = app.caption(
            ttk.Button(self.tabs, command=lambda: self.select_tab(True)), "Changed files")
        self.files_button.grid(row=0, column=1, padx=(px(5), 0))
        self.detail = tk.Text(
            detail_card,
            wrap="word",
            background=CARD,
            foreground=INK,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=app.face(10),
            padx=px(4),
            pady=px(2),
            state="disabled",
            cursor="arrow",
        )
        self.detail.grid(row=1, column=0, sticky="nsew")
        detail_scroll = ttk.Scrollbar(detail_card, orient="vertical", command=self.detail.yview,
                                      style="Apps.Vertical.TScrollbar")
        detail_scroll.grid(row=1, column=1, sticky="ns", padx=(px(6), 0))
        self.detail.configure(yscrollcommand=detail_scroll.set)
        self.detail.tag_configure("title", font=app.face(18, display=True), foreground=INK, spacing3=px(6))
        self.detail.tag_configure("section", font=app.face(9, bold=True), foreground=MUTED, spacing1=px(6), spacing3=px(3))
        self.detail.tag_configure("label", font=app.face(10, bold=True), foreground=INK)
        self.detail.tag_configure("normal", font=app.face(10), foreground=INK)
        self.detail.tag_configure("muted", font=app.face(10), foreground=MUTED)
        self.detail.tag_configure("source", font=app.face(9, bold=True), foreground=CLAY)
        self.detail.tag_configure("addition", font=app.face(10), foreground="#205D42", background="#E5F1E8",
                                  lmargin1=px(8), lmargin2=px(22), rmargin=px(8), spacing1=px(5), spacing3=px(5))
        self.detail.tag_configure("ok", font=app.face(10, bold=True), foreground="#2B6A45")
        self.detail.tag_configure("warn", font=app.face(10, bold=True), foreground="#9A5D16")
        self.detail.tag_configure("err", font=app.face(10, bold=True), foreground="#A63228")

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

    def _content_height(self) -> int:
        req = self._list_inner.winfo_reqheight()
        return req if req > 1 else self._list_inner.winfo_height()

    def _max_scroll(self) -> int:
        total = self._content_height()
        visible = self.list_viewport.winfo_height()
        return max(0, total - visible) if visible > 1 else 0

    def _sync_scrollbar(self) -> None:
        total = max(1, self._content_height())
        visible = max(1, self.list_viewport.winfo_height())
        if visible >= total:
            self.app.show_scrollbar(self.list_scroll, "0.0", "1.0")
            return
        start = max(0.0, min(1.0, self._scroll_y / total))
        end = max(start, min(1.0, (self._scroll_y + visible) / total))
        self.app.show_scrollbar(self.list_scroll, str(start), str(end))

    def _set_scroll(self, target_y: int) -> None:
        clamped = max(0, min(self._max_scroll(), int(target_y)))
        self._pending_scroll_y = None
        if clamped != self._scroll_y:
            self._scroll_y = clamped
            self._list_inner.place_configure(y=-clamped)
        self._sync_scrollbar()

    def _queue_scroll(self, target_y: int) -> None:
        clamped = max(0, min(self._max_scroll(), int(target_y)))
        if self._scroll_job is None:
            self._set_scroll(clamped)
            self._scroll_job = self.after(16, self._flush_scroll)
        else:
            self._pending_scroll_y = clamped

    def _flush_scroll(self) -> None:
        self._scroll_job = None
        if not self.winfo_exists():
            return
        if self._pending_scroll_y is not None:
            target = self._pending_scroll_y
            self._pending_scroll_y = None
            if target != self._scroll_y:
                self._set_scroll(target)
                self._scroll_job = self.after(16, self._flush_scroll)

    def _scrollbar_yview(self, action, *args) -> None:
        if action == "moveto" and args:
            total = max(1, self._content_height())
            self._queue_scroll(round(float(args[0]) * total))
        elif action == "scroll" and len(args) >= 2:
            count = int(args[0])
            what = args[1]
            step = (
                max(24, self.list_viewport.winfo_height() - self.app.px(40))
                if what == "pages"
                else max(18, self.app.px(26))
            )
            base = self._pending_scroll_y if self._pending_scroll_y is not None else self._scroll_y
            self._queue_scroll(base + count * step)

    def _scroll_steps(self, steps: int) -> str:
        if self._max_scroll() <= 0:
            return "break"
        base = self._pending_scroll_y if self._pending_scroll_y is not None else self._scroll_y
        self._queue_scroll(base + steps * max(16, self.app.px(22)))
        return "break"

    def _on_mousewheel(self, event) -> str:
        delta = getattr(event, "delta", 0)
        if not delta:
            return "break"
        if self._windowing == "aqua":
            steps = -int(delta) or (-1 if delta > 0 else 1)
        else:
            self._wheel_accum += -delta / 40.0
            steps = int(self._wheel_accum)
            if steps == 0:
                return "break"
            self._wheel_accum -= steps
        return self._scroll_steps(steps)

    def _card_wrap_width(self, viewport_width: int | None = None) -> int:
        width = viewport_width if viewport_width is not None else (
            self._viewport_width or self.list_viewport.winfo_width() or self.app.px(320)
        )
        return max(self.app.px(160), width - self.app.px(32))

    def _on_content_configure(self, _event=None) -> None:
        if self._scroll_y > self._max_scroll():
            self._set_scroll(self._max_scroll())
        else:
            self._sync_scrollbar()

    def _on_viewport_configure(self, event) -> None:
        width = max(1, int(getattr(event, "width", 0)))
        if abs(width - self._viewport_width) >= 2:
            self._viewport_width = width
            wrap = self._card_wrap_width(width)
            for lbl in self._outcome_labels:
                if lbl.winfo_exists():
                    lbl.configure(wraplength=wrap)
        self._on_content_configure()

    def _ensure_visible(self, iid: str) -> None:
        info = self._cards.get(iid)
        if not info:
            return
        wrap = info["wrap"]
        if not wrap.winfo_exists():
            return
        top = wrap.winfo_y()
        bottom = top + wrap.winfo_height()
        visible = self.list_viewport.winfo_height()
        if visible <= 1:
            return
        if top < self._scroll_y:
            self._set_scroll(top)
        elif bottom > self._scroll_y + visible:
            self._set_scroll(bottom - visible)

    def _step_selection(self, delta: int) -> str:
        if not self.row_order:
            return "break"
        if self.selected_iid in self.row_order:
            idx = self.row_order.index(self.selected_iid)
            next_idx = max(0, min(len(self.row_order) - 1, idx + delta))
        else:
            next_idx = 0
        target = self.row_order[next_idx]
        self.select_row(target, ensure_visible=True)
        return "break"

    def _apply_card_style(self, iid: str) -> None:
        info = self._cards.get(iid)
        if not info or not info["card"].winfo_exists():
            return
        is_sel = iid == self.selected_iid
        is_hov = iid == self._hovered_iid and not is_sel
        bg = SELECTED if is_sel else (HOVER_BG if is_hov else CARD)
        accent_bg = CLAY if is_sel else (HOVER_ACCENT if is_hov else bg)
        info["accent"].configure(background=accent_bg)
        for widget in info["surface"]:
            if widget.winfo_exists():
                widget.configure(background=bg)

    def _on_card_enter(self, iid: str) -> None:
        prev = self._hovered_iid
        if prev == iid:
            return
        self._hovered_iid = iid
        if prev:
            self._apply_card_style(prev)
        self._apply_card_style(iid)

    def _on_card_leave(self, iid: str, event=None) -> None:
        if self._hovered_iid != iid:
            return
        info = self._cards.get(iid)
        if event is not None and info is not None and info["card"].winfo_exists():
            try:
                under = self.winfo_containing(event.x_root, event.y_root)
            except tk.TclError:
                under = None
            card = info["card"]
            cur = under
            while cur is not None:
                if cur is card:
                    return
                cur = getattr(cur, "master", None)
        self._hovered_iid = None
        self._apply_card_style(iid)

    def select_row(self, iid: str | None, *, ensure_visible: bool = False, focus_list: bool = False) -> None:
        prev = self.selected_iid
        self.selected_iid = iid if iid in self.rows else None
        if prev and prev != self.selected_iid:
            self._apply_card_style(prev)
        if self.selected_iid:
            self._apply_card_style(self.selected_iid)
            if ensure_visible:
                self._ensure_visible(self.selected_iid)
        if focus_list:
            try:
                self.list_viewport.focus_set()
            except tk.TclError:
                pass
        self.render_detail()

    def _bind_card_events(self, widget: tk.Widget, iid: str) -> None:
        widget.bind("<Button-1>", lambda _e, i=iid: self.select_row(i, focus_list=True), add="+")
        widget.bind("<Enter>", lambda _e, i=iid: self._on_card_enter(i), add="+")
        widget.bind("<Leave>", lambda e, i=iid: self._on_card_leave(i, e), add="+")
        widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
        widget.bind("<Button-4>", lambda _e: self._scroll_steps(-3), add="+")
        widget.bind("<Button-5>", lambda _e: self._scroll_steps(3), add="+")
        widget.bind("<Up>", lambda _e: self._step_selection(-1), add="+")
        widget.bind("<Down>", lambda _e: self._step_selection(1), add="+")
        for child in widget.winfo_children():
            self._bind_card_events(child, iid)

    def _build_card(self, row_index: int, iid: str, entry: dict, *, is_last: bool) -> None:
        px = self.app.px
        t = self.app.t
        kind = entry.get("kind", "archive")
        status_raw = str(entry.get("status") or "")
        cat = status_category(status_raw)
        status_fg, status_bg = STATUS_STYLE.get(cat, (MUTED, PAPER))
        trig_key = "manual" if entry.get("trigger") == "manual" else "scheduled"
        trig_fg, trig_bg = TRIGGER_STYLE[trig_key]

        wrap = tk.Frame(self._list_inner, background=CARD)
        wrap.grid(row=row_index, column=0, sticky="ew")
        wrap.columnconfigure(0, weight=1)

        card = tk.Frame(wrap, background=CARD, cursor="hand2")
        card.grid(row=0, column=0, sticky="ew")
        card.columnconfigure(1, weight=1)

        accent = tk.Frame(card, width=px(3), background=CARD)
        accent.grid(row=0, column=0, sticky="ns")
        accent.grid_propagate(False)

        content = tk.Frame(card, background=CARD, padx=px(11), pady=px(9), cursor="hand2")
        content.grid(row=0, column=1, sticky="ew")
        content.columnconfigure(0, weight=1)

        # Row 1: status dot + kind title (left) + compact timestamp (right)
        top = tk.Frame(content, background=CARD, cursor="hand2")
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)

        dot = tk.Label(
            top, text="●", foreground=status_fg, background=CARD,
            font=self.app.face(8), padx=0, pady=0, cursor="hand2",
        )
        dot.grid(row=0, column=0, sticky="w", padx=(0, px(6)))

        title_lbl = tk.Label(
            top, text=t(KIND_TITLES.get(kind, kind)), foreground=INK, background=CARD,
            font=self.app.face(10, bold=True), anchor="w", padx=0, pady=0, cursor="hand2",
        )
        title_lbl.grid(row=0, column=1, sticky="ew")

        time_lbl = tk.Label(
            top, text=self._format_row_time(entry.get("finished_at") or entry.get("started_at")),
            foreground=MUTED, background=CARD, font=self.app.face(9), anchor="e",
            padx=0, pady=0, cursor="hand2",
        )
        time_lbl.grid(row=0, column=2, sticky="e", padx=(px(8), 0))

        # Row 2: crisp status pill + trigger pill (left) + duration (right)
        meta = tk.Frame(content, background=CARD, cursor="hand2")
        meta.grid(row=1, column=0, sticky="ew", pady=(px(5), px(5)))
        meta.columnconfigure(2, weight=1)

        status_text = t(STATUS_SHORT.get(status_raw, status_raw or "—"))
        status_pill = tk.Label(
            meta, text=status_text, foreground=status_fg, background=status_bg,
            font=self.app.face(8, bold=True), padx=px(7), pady=px(1), cursor="hand2",
        )
        status_pill.grid(row=0, column=0, sticky="w", padx=(0, px(6)))

        trig_text = t("Manual" if trig_key == "manual" else "Scheduled")
        trig_pill = tk.Label(
            meta, text=trig_text, foreground=trig_fg, background=trig_bg,
            font=self.app.face(8, bold=True), padx=px(7), pady=px(1), cursor="hand2",
        )
        trig_pill.grid(row=0, column=1, sticky="w")

        dur_text = _compact_duration(entry.get("duration_seconds"), self.app.language)
        dur_lbl = tk.Label(
            meta, text=dur_text, foreground=MUTED, background=CARD,
            font=self.app.face(8), anchor="e", padx=0, pady=0, cursor="hand2",
        )
        dur_lbl.grid(row=0, column=2, sticky="e", padx=(px(8), 0))

        # Row 3: full-width wrapped outcome summary (never clips or breaks borders)
        summary_text = short_summary(entry, self.app.language)
        outcome_lbl = tk.Label(
            content,
            text=summary_text,
            foreground=MUTED if cat == "ok" else INK,
            background=CARD,
            font=self.app.face(9),
            anchor="w",
            justify="left",
            wraplength=self._card_wrap_width(),
            padx=0,
            pady=0,
            cursor="hand2",
        )
        outcome_lbl.grid(row=2, column=0, sticky="ew")
        self._outcome_labels.append(outcome_lbl)

        if not is_last:
            sep = tk.Frame(wrap, height=1, background=RULE)
            sep.grid(row=1, column=0, sticky="ew", padx=px(12))

        self._cards[iid] = {
            "wrap": wrap,
            "card": card,
            "accent": accent,
            "surface": (wrap, card, content, top, dot, title_lbl, time_lbl, meta, dur_lbl, outcome_lbl),
        }
        self._bind_card_events(card, iid)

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
        self.render_rows()

    def sync(self, force: bool = False) -> None:
        vault = self.app.vault
        changed = vault != self.vault
        if changed:
            self.cancel_run()
            self.files_only = False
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
        previous_entry_id = None
        if not select_first and self.selected_iid and self.selected_iid in self.rows:
            previous_entry_id = self.rows[self.selected_iid].get("id")

        for child in self._list_inner.winfo_children():
            child.destroy()
        self.rows.clear()
        self.row_order.clear()
        self._cards.clear()
        self._outcome_labels.clear()
        self._hovered_iid = None

        filt = self.selected_filter()
        visible = [e for e in self.entries if filt == "all" or e.get("kind") == filt]
        self.count_var.set(t("{count} runs", count=len(visible)) if self.vault else "")

        reselect = None
        if not visible:
            empty_msg = (
                t("Choose a vault to view its maintenance history.")
                if self.vault is None
                else t("No matching runs.") if self.entries
                else t("No maintenance runs recorded for this vault yet.")
            )
            empty_lbl = tk.Label(
                self._list_inner, text=empty_msg, foreground=MUTED, background=CARD,
                font=self.app.face(10), anchor="w", justify="left",
                wraplength=self._card_wrap_width(), padx=self.app.px(14), pady=self.app.px(18),
            )
            empty_lbl.grid(row=0, column=0, sticky="ew")
            self._outcome_labels.append(empty_lbl)
        else:
            last_idx = len(visible) - 1
            for idx, entry in enumerate(visible):
                iid = f"run-{idx}-{entry.get('id', idx)}"
                self.rows[iid] = entry
                self.row_order.append(iid)
                self._build_card(idx, iid, entry, is_last=(idx == last_idx))
                if previous_entry_id and entry.get("id") == previous_entry_id:
                    reselect = iid

        if reselect:
            self.selected_iid = reselect
        elif self.row_order:
            self.selected_iid = self.row_order[0]
        else:
            self.selected_iid = None

        if self.selected_iid:
            self._apply_card_style(self.selected_iid)
        if select_first or self._scroll_y > self._max_scroll():
            self._set_scroll(0 if select_first else self._max_scroll())
        else:
            self._sync_scrollbar()
        self.render_detail()
        self.render_controls()

    def _selected_entry(self) -> dict | None:
        return self.rows.get(self.selected_iid) if self.selected_iid else None

    def open_settings(self):
        self.app.open_view(self.app.settings)
        self.app.root.after(0, self.app.settings.show_maintenance)

    def render_controls(self) -> None:
        idle = not self.app.busy
        set_widget_state(self.settings_button, "normal" if idle else "disabled")
        has_vault = self.app.vault is not None
        set_widget_state(self.refresh_button, "normal" if idle and has_vault else "disabled")
        set_widget_state(self.run_now_button, "normal" if idle and has_vault else "disabled")
        set_widget_state(self.filter_picker, "readonly" if idle else "disabled")

    def select_tab(self, files_only: bool) -> None:
        self.files_only = files_only
        self.render_detail()

    def _cancel_preview(self) -> None:
        if self._preview_job is not None:
            self.after_cancel(self._preview_job)
            self._preview_job = None
        if self._preview is not None:
            self._preview.cancel()
            self._preview = None

    def render_detail(self) -> None:
        t = self.app.t
        self._cancel_preview()
        entry = self._selected_entry()
        archive = bool(entry and entry.get("kind") == "archive")
        set_visible(self.tabs, archive)
        for tab, active in ((self.report_button, not self.files_only), (self.files_button, self.files_only)):
            tab.configure(style="Update.TButton" if active else "CardQuiet.TButton")
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        if self.vault is None:
            self.detail.insert("end", t("Choose a vault to view its maintenance history."), "muted")
        elif entry is None:
            self.detail.insert("end", t("No maintenance runs recorded for this vault yet."), "muted")
        elif self.files_only and archive and entry.get("line_ids"):
            self.detail.insert("end", t("Checking added lines…"), "muted")
            vault = self.vault
            self._preview = future = self.app.worker.submit(read_additions, vault, entry)

            def show():
                if self._preview is not future:
                    return
                self._preview_job = None
                if (self.vault != vault or self.app.vault != vault or entry is not self._selected_entry()
                        or not self.files_only):
                    self._cancel_preview()
                    return
                if not future.done():
                    self._preview_job = self.after(40, show)
                    return
                self._preview = None
                lines = {} if future.cancelled() or future.exception() else future.result()
                self.detail.configure(state="normal")
                self.detail.delete("1.0", "end")
                for text, tag in detail_segments(entry, self.app.language, files_only=True, additions=lines):
                    self.detail.insert("end", text, tag)
                self.detail.yview_moveto(0)
                self.detail.configure(state="disabled")

            self._preview_job = self.after(15, show)
        else:
            for text, tag in detail_segments(entry, self.app.language, files_only=self.files_only and archive,
                                              additions={}):
                self.detail.insert("end", text, tag)
        self.detail.yview_moveto(0)
        self.detail.configure(state="disabled")
        self.render_controls()

    def cancel_run(self):
        self.confirm_target = None
        self.confirmation.grid_remove()

    def confirm_run(self):
        vault = self.confirm_target
        self.cancel_run()
        if vault and vault == self.app.vault:
            self.run_manual_maintenance(confirmed=True)

    def run_manual_maintenance(self, *, confirmed=False) -> None:
        vault = self.app.vault
        if vault is None or (self.app.busy and confirmed):
            return
        t = self.app.t
        if self.app.desktop.sandbox is None and not confirmed:
            self.confirm_target = vault
            self.description.configure(text=t(
                "CM1B will scan unprocessed conversations from your selected sources and update {vault}.",
                vault=vault.name))
            self.confirmation.grid(row=1, column=0, sticky="ew")
            self.confirmation.lift()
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
        self._cancel_preview()
        if self._scroll_job is not None:
            try:
                self.after_cancel(self._scroll_job)
            except tk.TclError:
                pass
            self._scroll_job = None
