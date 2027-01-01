"""Dedicated Wiki Gardener sidebar view for reviewing vault health, triage, and link plans."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import tkinter as tk
from threading import Event
from tkinter import ttk

from .appearance import refresh_surface, round_panel, set_visible, set_widget_state
from .window import (
    ASH, BRIGHT, CARD, CLAY, CLAY_DEEP, COPPER, DARK_LINE, DARK_WELL,
    GRAPHITE, INK, MUTED, OBSIDIAN, PAPER, RULE as LINE, SELECTED,
)

HOVER_BG = "#F6EDE2"
HOVER_ACCENT = "#D7B49B"

# Crisp editorial badges for action categories on light proposal cards.
ACTION_BADGES: dict[str, tuple[str, str, str]] = {
    "set_parent": ("Link to project", "#8C3B22", "#FBECE6"),
    "add_relation": ("Add relation", "#226843", "#E6F4EC"),
    "supersede": ("Supersede", "#8F560F", "#FDF1DC"),
    "promote_note": ("Promote", "#2E5377", "#E7F0F8"),
    "repair_conflict": ("Fix conflict", "#9E2F29", "#FCE8E6"),
    "refresh_state": ("Check current value", "#813F1C", "#F6E2D5"),
}

# Accent colors for dark inspector badges & diff lines.
DARK_OK = "#8CD9A3"
DARK_WARN = "#F2C17D"
DARK_ERR = "#F29999"
DIFF_ADD_BG = "#1B2E26"
DIFF_DEL_BG = "#321E23"

STATUS_OK_FG = "#226843"
STATUS_WARN_FG = "#8F560F"
STATUS_ERR_FG = "#9E2F29"
RECOVERY_BG = "#FDF1DC"
RECOVERY_BORDER = "#D9A441"


class GardenerPanel(tk.Frame):
    """First-class left-sidebar view for Wiki Gardener plans, vault triage, and grouped undo."""

    _MODE_SPECS = (
        ("ambiguous", "Smart review (AI)"),
        ("quick", "Quick scan (local)"),
        ("semantic", "Full review (AI)"),
    )
    _DISMISS_REASON_LABELS = (
        ("wrong_project", "Wrong project"),
        ("mention_only", "Mention only"),
        ("person_mismatch", "Person mismatch"),
        ("external_board", "External board"),
        ("already_covered", "Already covered"),
        ("standalone", "Keep standalone"),
    )

    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app = app
        self.root = app.root
        self.vault: Path | None = None
        self.sandbox = app.desktop.sandbox is not None
        self.state_root = app.desktop.state_dir if self.sandbox else None

        self._worker = ThreadPoolExecutor(max_workers=1)
        self._ai_stop = None
        self._load_seq = 0
        self._loading = False
        self._loaded_vault: Path | None = None
        self._poll_timer: str | None = None

        self.plans: list[dict] = []
        self.batches: list[dict] = []
        self.latest_batch_blocked: str = ""
        self.recovery_batches: list[dict] = []
        self.digest: dict = {}
        self.last_scan: dict = {}
        self.op_index: dict[str, tuple[str, dict]] = {}
        self._ordered_keys: list[str] = []
        self.selected_key: str | None = None
        self._inspector_mode: str = "empty"  # "proposal" | "triage" | "conflict" | "empty"
        self._conflict_payload: tuple[dict, dict] | None = None
        self._stacked: bool | None = None

        # Place-based card list state (eliminates Win32 Canvas scroll ghosting).
        self._cards: dict[str, dict] = {}
        self._wrap_labels: list[tk.Label] = []
        self._hovered_key: str | None = None
        self._scroll_y: int = 0
        self._pending_scroll_y: int | None = None
        self._scroll_job: str | None = None
        self._wheel_accum: float = 0.0
        self._viewport_width: int = 0
        try:
            self._windowing = str(self.root.tk.call("tk", "windowingsystem"))
        except tk.TclError:
            self._windowing = ""

        self._mode_ids = [mid for mid, _ in self._MODE_SPECS]
        self._mode_labels = [app.t(lbl) for _, lbl in self._MODE_SPECS]
        self.scan_mode_var = tk.StringVar(master=self, value=self._mode_labels[1])
        self._reason_ids = [rid for rid, _ in self._DISMISS_REASON_LABELS]
        self._reason_labels = [app.t(lbl) for _, lbl in self._DISMISS_REASON_LABELS]
        self.dismiss_reason_var = tk.StringVar(master=self, value=self._reason_labels[0])

        self.subtitle_var = tk.StringVar(master=self, value=app.t("Choose a vault above to inspect note links and vault health."))
        self.nudge_var = tk.StringVar(master=self)
        self.list_count_var = tk.StringVar(master=self, value="0")
        self.detail_badge_var = tk.StringVar(master=self, value="")
        self.detail_plan_var = tk.StringVar(master=self, value="")
        self.detail_title_var = tk.StringVar(master=self, value=app.t("Wiki Gardener"))
        self.detail_meta_var = tk.StringVar(master=self, value="")
        self.evidence_var = tk.StringVar(master=self, value="")
        self.rationale_var = tk.StringVar(master=self, value="")
        self.recovery_msg_var = tk.StringVar(master=self, value="")

        px = app.px
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        # ── Row 0: Editorial Page Header + Compact Scan Toolbar ────────────────
        self.heading = heading = app.page_heading(self, "Wiki Gardener")
        toolbar = tk.Frame(heading, background=PAPER)
        toolbar.grid(row=0, column=1, rowspan=2, sticky="e", padx=(px(12), 0))
        self.mode_picker = ttk.Combobox(
            toolbar,
            textvariable=self.scan_mode_var,
            state="readonly",
            width=29,
            style="Vault.TCombobox",
            values=self._mode_labels,
        )
        self.mode_picker.grid(row=0, column=0, padx=(0, px(8)))
        self.scan_btn = app.caption(
            ttk.Button(toolbar, command=self.scan_vault, style="PaperPrimary.TButton"),
            "Scan vault",
        )
        self.scan_btn.grid(row=0, column=1)
        self.mode_picker.bind("<<ComboboxSelected>>", lambda _: self._update_status_texts(len(self._ordered_keys)))

        self.subtitle_label = app.label(heading, variable=self.subtitle_var, size=11, color=MUTED, background=PAPER)
        # The loaded summary has a second line for the scan mode. Reserve
        # it while loading so the list and inspector do not jump mid-paint.
        heading.rowconfigure(1, minsize=2 * self.subtitle_label.winfo_reqheight() + px(4))
        self.subtitle_label.grid(row=1, column=0, sticky="ew", pady=(px(4), 0))
        self.subtitle_label.bind("<Configure>", lambda e: app.wrap(self.subtitle_label, e.width))

        # ── Row 1: Compact Vault Health & Triage Metric Strip ──────────────────
        strip_border = tk.Frame(self, background=LINE, padx=1, pady=1)
        strip_border.grid(row=1, column=0, sticky="ew", pady=(0, px(10)))
        strip_border.columnconfigure(0, weight=1)
        strip = tk.Frame(strip_border, background=CARD, padx=px(12), pady=px(8))
        strip.grid(row=0, column=0, sticky="ew")
        strip.columnconfigure(0, weight=1)

        metrics_row = tk.Frame(strip, background=CARD)
        metrics_row.grid(row=0, column=0, sticky="w")
        self._metric_pills: dict[str, tuple[tk.Label, tk.Label]] = {}
        for col, (mkey, mlabel) in enumerate((
            ("broken", "Broken links"),
            ("reviews", "Due for review"),
            ("conflicts", "Ownership conflicts"),
            ("isolated", "Isolated notes"),
        )):
            cell = tk.Frame(metrics_row, background=CARD)
            cell.grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else px(10), 0))
            dot = tk.Label(cell, text="●", foreground=MUTED, background=CARD, font=app.face(8), padx=0, pady=0)
            dot.grid(row=0, column=0, padx=(0, px(5)))
            lbl = tk.Label(cell, text=f"0 {app.t(mlabel)}", foreground=INK, background=CARD, font=app.face(9), padx=0, pady=0)
            lbl.grid(row=0, column=1)
            self._metric_pills[mkey] = (dot, lbl)

        strip_actions = tk.Frame(strip, background=CARD)
        strip_actions.grid(row=0, column=1, sticky="e", padx=(px(10), 0))
        self.triage_btn = app.caption(
            ttk.Button(strip_actions, command=self.show_triage, style="CardQuiet.TButton"),
            "Vault triage",
        )
        self.triage_btn.grid(row=0, column=0)
        self.undo_btn = app.caption(
            ttk.Button(strip_actions, command=self.undo_last_batch, style="CardQuiet.TButton"),
            "Undo last batch",
        )
        self.undo_btn.grid(row=0, column=1, padx=(px(6), 0))
        self.strip, self.strip_actions = strip, strip_actions
        self._strip_columns = 4
        strip.bind("<Configure>", self._fit_strip)
        strip_actions.bind("<Configure>", self._fit_strip)

        # ── Row 2: Contextual Recovery Alert Banner (only shown when needed) ───
        self.recovery_banner = tk.Frame(self, background=RECOVERY_BORDER, padx=1, pady=1)
        self.recovery_banner.grid(row=2, column=0, sticky="ew", pady=(0, px(10)))
        self.recovery_banner.columnconfigure(0, weight=1)
        rec_inner = tk.Frame(self.recovery_banner, background=RECOVERY_BG, padx=px(12), pady=px(8))
        rec_inner.grid(row=0, column=0, sticky="ew")
        rec_inner.columnconfigure(0, weight=1)
        self.recovery_label = tk.Label(
            rec_inner, textvariable=self.recovery_msg_var, foreground=STATUS_WARN_FG, background=RECOVERY_BG,
            font=app.face(9, bold=True), anchor="w", justify="left", padx=0, pady=0,
        )
        self.recovery_label.grid(row=0, column=0, sticky="ew")
        self.recovery_label.bind("<Configure>", lambda e: app.wrap(self.recovery_label, e.width))
        rec_btns = tk.Frame(rec_inner, background=RECOVERY_BG)
        rec_btns.grid(row=0, column=1, sticky="e", padx=(px(10), 0))
        self.inspect_conflict_btn = app.caption(
            ttk.Button(rec_btns, command=self.inspect_conflict, style="CardQuiet.TButton"),
            "Inspect conflict",
        )
        self.inspect_conflict_btn.grid(row=0, column=0)
        self.recover_btn = app.caption(
            ttk.Button(rec_btns, command=self.resume_recovery, style="CardQuiet.TButton"),
            "Resume recovery",
        )
        self.recover_btn.grid(row=0, column=1, padx=(px(6), 0))
        self.recovery_banner.grid_remove()

        # ── Row 3: Split Workspace (Proposals Card List | Dark Obsidian Reader) ─
        self.panes = tk.Frame(self, background=PAPER)
        self.panes.grid(row=3, column=0, sticky="nsew")
        self.panes.bind("<Configure>", self._layout_panes)

        # Left Pane: Clean bordered card list with smooth place-based scrolling
        self.list_outer = tk.Frame(self.panes, background=LINE, padx=1, pady=1)
        self.list_outer.columnconfigure(0, weight=1)
        self.list_outer.rowconfigure(0, weight=1)
        list_surface = tk.Frame(self.list_outer, background=CARD)
        list_surface.grid(row=0, column=0, sticky="nsew")
        list_surface.columnconfigure(0, weight=1)
        list_surface.rowconfigure(2, weight=1)

        list_hdr = tk.Frame(list_surface, background=CARD, padx=px(12), pady=px(10))
        list_hdr.grid(row=0, column=0, columnspan=2, sticky="ew")
        list_hdr.columnconfigure(0, weight=1)
        app.label(list_hdr, "Link proposals", size=11, bold=True, color=INK, background=CARD).grid(row=0, column=0, sticky="w")
        self.list_badge = tk.Label(
            list_hdr, textvariable=self.list_count_var, foreground=CLAY_DEEP, background=SELECTED,
            font=app.face(8, bold=True), padx=px(8), pady=px(2),
        )
        self.list_badge.grid(row=0, column=1, sticky="e")
        tk.Frame(list_surface, height=1, background=LINE).grid(row=1, column=0, columnspan=2, sticky="ew")

        self.list_viewport = tk.Frame(list_surface, background=CARD, highlightthickness=0, takefocus=True)
        self.list_viewport.grid(row=2, column=0, sticky="nsew")
        self.list_scroll = ttk.Scrollbar(
            list_surface, orient="vertical", command=self._scrollbar_yview, style="Apps.Vertical.TScrollbar",
        )
        self.list_scroll.grid(row=2, column=1, sticky="ns")
        self._list_inner = tk.Frame(self.list_viewport, background=CARD)
        self._list_inner.columnconfigure(0, weight=1)
        self._list_inner.place(x=0, y=0, relwidth=1.0)
        self._list_inner.bind("<Configure>", self._on_content_configure)
        self.list_viewport.bind("<Configure>", self._on_viewport_configure)
        for target in (self.list_viewport, self._list_inner):
            target.bind("<MouseWheel>", self._on_mousewheel, add="+")
            target.bind("<Button-4>", lambda _e: self._scroll_steps(-3), add="+")
            target.bind("<Button-5>", lambda _e: self._scroll_steps(3), add="+")
            target.bind("<Up>", lambda _e: self._step_selection(-1), add="+")
            target.bind("<Down>", lambda _e: self._step_selection(1), add="+")
            target.bind("<Control-Tab>", app.switch_view, add="+")
            target.bind("<Control-Shift-Tab>", app.switch_view, add="+")

        # Right Pane: Signature Rounded Dark Obsidian Inspector
        self.detail = tk.Frame(self.panes, background=OBSIDIAN, padx=px(20), pady=px(16))
        round_panel(self.detail, px(17), PAPER)
        self.detail.columnconfigure(0, weight=1)
        self.detail.rowconfigure(4, weight=1)

        meta_top = tk.Frame(self.detail, background=OBSIDIAN)
        self.meta_top = meta_top
        self.detail.bind("<Configure>", self._fit_detail)
        meta_top.grid(row=0, column=0, sticky="ew", pady=(0, px(6)))
        meta_top.columnconfigure(1, weight=1)
        self.detail_badge = tk.Label(
            meta_top, textvariable=self.detail_badge_var, foreground=COPPER, background=DARK_WELL,
            font=app.face(8, bold=True), padx=px(8), pady=px(2),
        )
        self.detail_badge.grid(row=0, column=0, sticky="w")
        self.detail_plan_lbl = tk.Label(
            meta_top, textvariable=self.detail_plan_var, foreground=ASH, background=OBSIDIAN,
            font=app.face(8), anchor="e", padx=0, pady=0,
        )
        self.detail_plan_lbl.grid(row=0, column=1, sticky="e")

        self.detail_title = app.label(
            self.detail, variable=self.detail_title_var, size=18, display=True, color=BRIGHT, background=OBSIDIAN,
        )
        self.detail_title.grid(row=1, column=0, sticky="ew")
        self.detail_title.bind("<Configure>", lambda e: app.wrap(self.detail_title, e.width))

        self.detail_meta = app.label(
            self.detail, variable=self.detail_meta_var, size=9, color=ASH, background=OBSIDIAN,
        )
        self.detail_meta.grid(row=2, column=0, sticky="ew", pady=(px(3), px(10)))
        self.detail_meta.bind("<Configure>", lambda e: app.wrap(self.detail_meta, e.width))

        # Evidence & Rationale Callout Box (proposal mode only)
        self.evidence_box = tk.Frame(self.detail, background=GRAPHITE)
        self.evidence_box.grid(row=3, column=0, sticky="ew", pady=(0, px(10)))
        self.evidence_box.columnconfigure(1, weight=1)
        stripe = tk.Frame(self.evidence_box, width=px(3), background=COPPER)
        stripe.grid(row=0, column=0, sticky="ns")
        stripe.grid_propagate(False)
        ev_inner = tk.Frame(self.evidence_box, background=GRAPHITE, padx=px(11), pady=px(8))
        ev_inner.grid(row=0, column=1, sticky="ew")
        ev_inner.columnconfigure(0, weight=1)
        self.evidence_lbl = tk.Label(
            ev_inner, textvariable=self.evidence_var, foreground=BRIGHT, background=GRAPHITE,
            font=app.face(10), anchor="w", justify="left", padx=0, pady=0,
        )
        self.evidence_lbl.grid(row=0, column=0, sticky="ew")
        self.evidence_lbl.bind("<Configure>", lambda e: app.wrap(self.evidence_lbl, e.width))
        self.rationale_lbl = tk.Label(
            ev_inner, textvariable=self.rationale_var, foreground=ASH, background=GRAPHITE,
            font=app.face(9), anchor="w", justify="left", padx=0, pady=0,
        )
        self.rationale_lbl.grid(row=1, column=0, sticky="ew", pady=(px(4), 0))
        self.rationale_lbl.bind("<Configure>", lambda e: app.wrap(self.rationale_lbl, e.width))
        self.evidence_box.grid_remove()
        self.triage_tabs = tk.Frame(self.detail, bg=OBSIDIAN)
        self.triage_tabs.grid(row=3, column=0, sticky="ew", pady=(0, px(6)))
        self.triage_tabs.grid_remove()
        self.triage_page = 0
        self.tabs = []
        for i, caption in enumerate(("Priorities", "Changes", "Backups")):
            btn = app.caption(ttk.Button(self.triage_tabs, style="Reader.TButton",
                                         command=lambda n=i: self.show_triage(n)), caption)
            btn.grid(row=0, column=i, padx=(0, px(4)))
            self.tabs.append(btn)

        # Rich Diff / Triage Text Viewer
        viewer_wrap = tk.Frame(self.detail, background=GRAPHITE)
        viewer_wrap.grid(row=4, column=0, sticky="nsew")
        viewer_wrap.columnconfigure(0, weight=1)
        viewer_wrap.columnconfigure(1, minsize=px(9))
        viewer_wrap.rowconfigure(0, weight=1)
        self.diff_view = tk.Text(
            viewer_wrap, wrap="word", width=1, height=4, padx=px(12), pady=px(10), undo=False,
            background=GRAPHITE, foreground=BRIGHT, relief="flat", borderwidth=0, takefocus=True,
            highlightbackground=GRAPHITE, highlightcolor=COPPER, highlightthickness=1,
            font=app.face(10), spacing1=px(1), spacing3=px(2),
            selectbackground=DARK_LINE, selectforeground=BRIGHT, state="disabled",
        )
        self.diff_view.grid(row=0, column=0, sticky="nsew")
        diff_scroll = ttk.Scrollbar(
            viewer_wrap, orient="vertical", command=self.diff_view.yview, style="Ink.Vertical.TScrollbar",
        )
        diff_scroll.grid(row=0, column=1, sticky="ns")
        self.diff_view.configure(yscrollcommand=lambda start, end: app.show_scrollbar(diff_scroll, start, end))
        self.diff_view.bind("<Control-Tab>", app.switch_view)
        self.diff_view.bind("<Control-Shift-Tab>", app.switch_view)
        self.diff_view.tag_configure("heading", font=app.face(13, display=True), foreground=BRIGHT, spacing3=px(4))
        self.diff_view.tag_configure("section", font=app.face(10, bold=True), foreground=COPPER, spacing1=px(8), spacing3=px(2))
        self.diff_view.tag_configure("muted", foreground=ASH)
        self.diff_view.tag_configure("ok", foreground=DARK_OK)
        self.diff_view.tag_configure("warn", foreground=DARK_WARN)
        self.diff_view.tag_configure("err", foreground=DARK_ERR)
        self.diff_view.tag_configure("diff_add", foreground=DARK_OK, background=DIFF_ADD_BG)
        self.diff_view.tag_configure("diff_del", foreground=DARK_ERR, background=DIFF_DEL_BG)
        self.diff_view.tag_configure("diff_hunk", foreground=COPPER, font=app.face(9, bold=True), spacing1=px(4))

        # Inspector Bottom Action Bar (dark-styled controls on OBSIDIAN)
        self.action_divider = tk.Frame(self.detail, height=1, background=DARK_LINE)
        self.action_divider.grid(row=5, column=0, sticky="ew", pady=(px(12), px(10)))
        self.action_bar = tk.Frame(self.detail, background=OBSIDIAN)
        self.action_bar.grid(row=6, column=0, sticky="ew")
        self.action_bar.columnconfigure(2, weight=1)
        self.reason_picker = ttk.Combobox(
            self.action_bar,
            textvariable=self.dismiss_reason_var,
            state="readonly",
            width=18,
            style="Reader.TCombobox",
            values=self._reason_labels,
        )
        self.reason_picker.grid(row=0, column=0, padx=(0, px(6)))
        self.dismiss_btn = app.caption(
            ttk.Button(self.action_bar, command=self.dismiss_selected, style="Reader.TButton"),
            "Dismiss",
        )
        self.dismiss_btn.grid(row=0, column=1)
        self.apply_one_btn = app.caption(
            ttk.Button(self.action_bar, command=self.apply_selected, style="Reader.TButton"),
            "Apply selected",
        )
        self.apply_one_btn.grid(row=0, column=3, padx=(0, px(6)))
        self.apply_all_btn = app.caption(
            ttk.Button(self.action_bar, command=self.apply_all, style="Primary.TButton"),
            "Apply this plan",
        )
        self.apply_all_btn.grid(row=0, column=4)

        self._layout_panes()
        self.render_controls()

    # ── Responsive Pane Layout ─────────────────────────────────────────────────

    def _fit_detail(self, _event=None):
        px = self.app.px
        small = self._inspector_mode == "triage" and self.detail.winfo_height() < px(325)
        set_visible(self.meta_top, not small)
        set_visible(self.detail_meta, not small)
        self.detail_title.configure(font=self.app.face(14 if small else 18, display=True))
        self.detail.configure(padx=px(11 if small else 20), pady=px(9 if small else 16))

    def _layout_panes(self, _event=None) -> None:
        width = self.panes.winfo_width() or self.root.winfo_width()
        stacked = width < self.app.px(620)
        if stacked == self._stacked:
            return
        self._stacked = stacked
        px = self.app.px
        if stacked:
            self.panes.columnconfigure(0, weight=1, minsize=0)
            self.panes.columnconfigure(1, weight=0, minsize=0)
            self.panes.rowconfigure(0, weight=1, minsize=px(170))
            self.panes.rowconfigure(1, weight=2, minsize=px(210))
            self.list_outer.grid(row=0, column=0, sticky="nsew", padx=0, pady=(0, px(12)))
            self.detail.grid(row=1, column=0, sticky="nsew", padx=0, pady=0)
        else:
            self.panes.columnconfigure(0, weight=2, minsize=px(270))
            self.panes.columnconfigure(1, weight=3, minsize=px(330))
            self.panes.rowconfigure(0, weight=1, minsize=0)
            self.panes.rowconfigure(1, weight=0, minsize=0)
            self.list_outer.grid(row=0, column=0, sticky="nsew", padx=(0, px(16)), pady=0)
            self.detail.grid(row=0, column=1, sticky="nsew", padx=0, pady=0)

    # ── Place-Based Smooth Scrolling ───────────────────────────────────────────

    def _content_height(self) -> int:
        return max(0, self._list_inner.winfo_reqheight())

    def _max_scroll(self) -> int:
        return max(0, self._content_height() - self.list_viewport.winfo_height())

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
            self._viewport_width or self.list_viewport.winfo_width() or self.app.px(270)
        )
        return max(self.app.px(140), width - self.app.px(32))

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
            for lbl in self._wrap_labels:
                if lbl.winfo_exists():
                    lbl.configure(wraplength=wrap)
        self._on_content_configure()

    def _ensure_visible(self, key: str) -> None:
        info = self._cards.get(key)
        if not info or not info["wrap"].winfo_exists():
            return
        top = info["wrap"].winfo_y()
        bottom = top + info["wrap"].winfo_height()
        visible = self.list_viewport.winfo_height()
        if visible <= 1:
            return
        if top < self._scroll_y:
            self._set_scroll(top)
        elif bottom > self._scroll_y + visible:
            self._set_scroll(bottom - visible)

    def _step_selection(self, delta: int) -> str:
        if not self._ordered_keys:
            return "break"
        if self.selected_key in self._ordered_keys:
            idx = self._ordered_keys.index(self.selected_key)
            next_idx = max(0, min(len(self._ordered_keys) - 1, idx + delta))
        else:
            next_idx = 0
        self.select_operation(self._ordered_keys[next_idx], ensure_visible=True)
        return "break"

    def _apply_card_style(self, key: str) -> None:
        info = self._cards.get(key)
        if not info or not info["card"].winfo_exists():
            return
        is_sel = key == self.selected_key
        is_hov = key == self._hovered_key and not is_sel
        bg = SELECTED if is_sel else (HOVER_BG if is_hov else CARD)
        accent_bg = CLAY if is_sel else (HOVER_ACCENT if is_hov else bg)
        info["accent"].configure(background=accent_bg)
        for widget in info["surface"]:
            if widget.winfo_exists():
                widget.configure(background=bg)

    def _on_card_enter(self, key: str) -> None:
        prev = self._hovered_key
        if prev == key:
            return
        self._hovered_key = key
        if prev:
            self._apply_card_style(prev)
        self._apply_card_style(key)

    def _on_card_leave(self, key: str, event=None) -> None:
        if self._hovered_key != key:
            return
        info = self._cards.get(key)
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
        self._hovered_key = None
        self._apply_card_style(key)

    def _bind_card_events(self, widget: tk.Widget, key: str) -> None:
        widget.bind("<Button-1>", lambda _e, k=key: self.select_operation(k, focus_list=True), add="+")
        widget.bind("<Enter>", lambda _e, k=key: self._on_card_enter(k), add="+")
        widget.bind("<Leave>", lambda e, k=key: self._on_card_leave(k, e), add="+")
        widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
        widget.bind("<Button-4>", lambda _e: self._scroll_steps(-3), add="+")
        widget.bind("<Button-5>", lambda _e: self._scroll_steps(3), add="+")
        widget.bind("<Up>", lambda _e: self._step_selection(-1), add="+")
        widget.bind("<Down>", lambda _e: self._step_selection(1), add="+")
        for child in widget.winfo_children():
            self._bind_card_events(child, key)

    def _build_card(self, row_index: int, key: str, op: dict, *, is_last: bool) -> None:
        px = self.app.px
        t = self.app.t
        action = str(op.get("action") or "set_parent")
        badge_text, badge_fg, badge_bg = ACTION_BADGES.get(action, (action, INK, SELECTED))
        verb = str(op.get("verb") or "")
        src_title = str(op.get("source_title") or op.get("source_path") or "")
        tgt_title = str(op.get("target_title") or op.get("target_path") or "")
        wrap_w = self._card_wrap_width()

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

        top = tk.Frame(content, background=CARD, cursor="hand2")
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)
        pill = tk.Label(
            top, text=t(badge_text), foreground=badge_fg, background=badge_bg,
            font=self.app.face(8, bold=True), padx=px(7), pady=px(1), cursor="hand2",
        )
        pill.grid(row=0, column=0, sticky="w")
        verb_lbl = tk.Label(
            top, text=verb, foreground=MUTED, background=CARD,
            font=self.app.face(8), anchor="e", padx=0, pady=0, cursor="hand2",
        )
        verb_lbl.grid(row=0, column=1, sticky="e", padx=(px(6), 0))

        src_lbl = tk.Label(
            content, text=src_title, foreground=INK, background=CARD,
            font=self.app.face(10, bold=True), anchor="w", justify="left", wraplength=wrap_w,
            padx=0, pady=0, cursor="hand2",
        )
        src_lbl.grid(row=1, column=0, sticky="ew", pady=(px(5), px(2)))

        tgt_lbl = tk.Label(
            content, text=f"→ {tgt_title}", foreground=MUTED, background=CARD,
            font=self.app.face(9), anchor="w", justify="left", wraplength=wrap_w,
            padx=0, pady=0, cursor="hand2",
        )
        tgt_lbl.grid(row=2, column=0, sticky="ew")
        self._wrap_labels.extend((src_lbl, tgt_lbl))

        if not is_last:
            tk.Frame(wrap, height=1, background=LINE).grid(row=1, column=0, sticky="ew")

        self._cards[key] = {
            "wrap": wrap,
            "card": card,
            "accent": accent,
            "surface": (card, content, top, verb_lbl, src_lbl, tgt_lbl),
        }
        self._bind_card_events(card, key)

    def _clear_cards(self) -> None:
        self._cards.clear()
        self._wrap_labels.clear()
        self._hovered_key = None
        for child in self._list_inner.winfo_children():
            child.destroy()
        self._scroll_y = 0
        self._pending_scroll_y = None
        self._list_inner.place_configure(y=0)

    def _render_no_suggestions(self) -> None:
        t = self.app.t
        scan = self.last_scan
        try:
            stamp = datetime.fromisoformat(scan["at"]).astimezone()
            when = stamp.strftime("%d.%m.%Y %H:%M" if self.app.language == "tr" else "%Y-%m-%d %H:%M")
            mode = self._mode_labels[self._mode_ids.index(scan["mode"])]
            lines = [t("Last scan · {time}", time=when), mode,
                     t("New suggestions · {count}", count=int(scan["suggestions"]))]
            for key, label in (
                ("requests", "AI requests · {count}"), ("unchanged", "Unchanged groups · {count}"),
                ("filtered", "Filtered suggestions · {count}"), ("warnings", "Scan warnings · {count}"),
                ("deferred", "Groups left for next scan · {count}"),
            ):
                if int(scan[key]):
                    lines.append(t(label, count=int(scan[key])))
            if scan["warnings"] or scan["deferred"]:
                lines.append(t("Scan again to retry unfinished groups."))
            text = "\n".join(lines)
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            text = t("Select Scan vault to look for useful links.")
        self._render_empty_list(t("No pending link suggestions"), text)

    def _render_empty_list(self, heading: str, body: str) -> None:
        px = self.app.px
        # The shared card wrap calculation reserves 32 logical pixels in total.
        box = tk.Frame(self._list_inner, background=CARD, padx=px(14), pady=px(28))
        box.grid(row=0, column=0, sticky="ew")
        box.columnconfigure(0, weight=1)
        h_lbl = tk.Label(
            box, text=heading, foreground=INK, background=CARD,
            font=self.app.face(11, bold=True), anchor="center", justify="center", padx=0, bd=0,
            wraplength=self._card_wrap_width(),
        )
        h_lbl.grid(row=0, column=0, sticky="ew")
        b_lbl = tk.Label(
            box, text=body, foreground=MUTED, background=CARD,
            font=self.app.face(9), anchor="center", justify="center", padx=0, bd=0,
            wraplength=self._card_wrap_width(),
        )
        b_lbl.grid(row=1, column=0, sticky="ew", pady=(px(6), 0))
        self._wrap_labels.extend((h_lbl, b_lbl))

    # ── Selection & Helpers ────────────────────────────────────────────────────

    def _selected_mode_id(self) -> str:
        idx = self.mode_picker.current()
        if 0 <= idx < len(self._mode_ids):
            return self._mode_ids[idx]
        cur = self.scan_mode_var.get()
        if cur in self._mode_labels:
            return self._mode_ids[self._mode_labels.index(cur)]
        return "quick"

    def _selected_reason_id(self) -> str:
        idx = self.reason_picker.current()
        if 0 <= idx < len(self._reason_ids):
            return self._reason_ids[idx]
        cur = self.dismiss_reason_var.get()
        if cur in self._reason_labels:
            return self._reason_ids[self._reason_labels.index(cur)]
        return "wrong_project"

    def _selected_entry(self) -> tuple[str | None, dict | None]:
        if self.selected_key and self.selected_key in self.op_index:
            return self.op_index[self.selected_key]
        return None, None

    def _clear_diff(self) -> None:
        self.diff_view.configure(state="normal")
        self.diff_view.delete("1.0", "end")
        self.diff_view.configure(state="disabled")

    def _write_styled_lines(self, entries: list[tuple[str, str | None]]) -> None:
        self.diff_view.configure(state="normal")
        self.diff_view.delete("1.0", "end")
        for text, tag in entries:
            if tag:
                self.diff_view.insert("end", text, (tag,))
            else:
                self.diff_view.insert("end", text)
        self.diff_view.configure(state="disabled")

    # ── Async Snapshot Loading (Non-Blocking!) ─────────────────────────────────

    @staticmethod
    def _load_snapshot(vault: Path, state_root: Path | None, *, sandbox: bool = False):
        from .. import wiki_gardener
        from payload.mcp.vault_triage import vault_triage
        plans = wiki_gardener.list_garden_plans(vault, state_root=state_root)
        all_batches = wiki_gardener.list_garden_batches(vault, state_root=state_root)
        # P1 Undo Last safety: check ONLY the newest applied batch — never silently jump to an older batch!
        undoable: list[dict] = []
        latest_blocked = ""
        latest_applied = next((b for b in all_batches if b.get("status") == "applied"), None)
        if latest_applied is not None:
            chk = wiki_gardener.undo_garden_batch(vault, latest_applied["batch_id"], apply=False, state_root=state_root)
            if not chk.get("error") and int(chk.get("eligible") or 0) > 0:
                undoable.append(latest_applied)
            else:
                latest_blocked = str(chk.get("error") or "latest batch modified externally")
        recovery = [
            b for b in all_batches
            if b.get("status") in ("reconcile_required", "undo_in_progress", "in_progress")
        ]
        try:
            digest = vault_triage(vault, state_root=state_root, home=state_root)
        except (OSError, ValueError, RuntimeError):
            digest = {}

        initial_mode = "quick"
        last_scan = {}
        try:
            from cm1b_install import maintenance
            sel = None if sandbox else maintenance.read_archive_model(vault)
            prefs = wiki_gardener.read_gardener_preferences(vault, selection=sel, state_root=state_root)
            last_scan = prefs.get("last_scan", {})
            explicit = prefs.get("explicit_mode")
            if explicit in ("ambiguous", "quick", "semantic"):
                initial_mode = explicit if (explicit == "quick" or sel is not None) else "quick"
            elif sel is not None:
                initial_mode = "ambiguous"
        except Exception:
            initial_mode = "quick"

        return plans, undoable, latest_blocked, recovery, digest, initial_mode, last_scan

    def _cancel_inflight_load(self) -> None:
        self._load_seq += 1
        self._loading = False
        if self._poll_timer is not None:
            try:
                self.after_cancel(self._poll_timer)
            except tk.TclError:
                pass
            self._poll_timer = None

    def _clear_vault_state(self) -> None:
        self.triage_page = 0
        self._loaded_vault = None
        self.selected_key = None
        self._inspector_mode = "empty"
        self._conflict_payload = None
        self.plans, self.batches, self.recovery_batches, self.digest = [], [], [], {}
        self.last_scan = {}
        self.latest_batch_blocked = ""
        self.op_index.clear()
        self._ordered_keys.clear()
        self.list_count_var.set("0")
        self.nudge_var.set("")
        self.app.show_gardener_count(0)
        self._update_metrics_strip()
        set_visible(self.recovery_banner, False)
        self._clear_cards()
        self._show_empty_detail()

    def set_vault(self, vault: Path | None) -> None:
        changed = vault != self.vault
        self.vault = vault
        if changed:
            self._cancel_inflight_load()
            self._clear_vault_state()
            if vault is None:
                self._render_empty_vault()
            elif self.app.active_view is self:
                self.sync(force=True)
            else:
                # Lightweight background count sync when switching vault so sidebar badge stays accurate.
                self.sync(force=True, background=True)

    def sync(self, *, force: bool = False, background: bool = False) -> None:
        if self.vault is None:
            self._cancel_inflight_load()
            self._render_empty_vault()
            return
        if not force and self._loaded_vault == self.vault and not self._loading:
            self.render_controls()
            return
        vault = self.vault
        state_root = self.state_root
        sandbox = self.sandbox
        self._cancel_inflight_load()
        seq = self._load_seq
        self._loading = True
        if not background:
            self.subtitle_var.set(self.app.t("Checking Wiki Gardener plans…"))
        self.render_controls()

        future = self._worker.submit(GardenerPanel._load_snapshot, vault, state_root, sandbox=sandbox)

        def poll():
            if not self.winfo_exists() or seq != self._load_seq or vault != self.vault:
                return
            if not future.done():
                self._poll_timer = self.after(20, poll)
                return
            self._poll_timer = None
            self._loading = False
            try:
                snapshot = future.result()
            except Exception:
                if not background:
                    self.subtitle_var.set(self.app.t("Could not load Wiki Gardener plans."))
                self.render_controls()
                return
            if vault != self.vault:
                return
            self._loaded_vault = vault
            self._render_snapshot(snapshot, update_mode=(self._loaded_vault == vault))

        self._poll_timer = self.after(16, poll)

    def _render_empty_vault(self) -> None:
        t = self.app.t
        self.subtitle_var.set(t("Choose a vault above to inspect note links and vault health."))
        self.nudge_var.set("")
        self.list_count_var.set("0")
        self._update_metrics_strip()
        set_visible(self.recovery_banner, False)
        self._clear_cards()
        self._render_empty_list(t("No vault selected"), t("Choose a target vault above to scan note links."))
        self._show_empty_detail()
        self.render_controls()

    def _update_status_texts(self, pending: int) -> None:
        t = self.app.t
        status_msg = t("Suggestions {pending} · Undoable batches {batches}", pending=pending, batches=len(self.batches))
        if self.latest_batch_blocked:
            status_msg += " · " + t("Latest batch cannot be undone cleanly")
        if self.recovery_batches:
            status_msg += f" · {len(self.recovery_batches)} " + t("recovery pending")
        tips = {"quick": "Local scan, no model calls.", "ambiguous": "AI checks unclear matches only.",
                "semantic": "AI checks all candidates. Uses more tokens."}
        self.subtitle_var.set(status_msg + "\n" + t(tips[self._selected_mode_id()]))

        reviews = self.digest.get("reviews", {})
        nudge_parts: list[str] = []
        if reviews.get("due"):
            nudge_parts.append(t("{count} notes due for review", count=reviews["due"]))
        if reviews.get("flagged"):
            nudge_parts.append(t("{count} notes with quality warnings", count=reviews["flagged"]))
        if self.digest.get("ownership_conflicts", {}).get("count"):
            nudge_parts.append(t("{count} ownership conflicts", count=self.digest["ownership_conflicts"]["count"]))
        if reviews.get("sample"):
            nudge_parts.append("→ " + reviews["sample"][0]["path"][:42])
        if not self.digest or self.digest.get("partial"):
            nudge_parts.append(t("Incomplete scan"))
        self.nudge_var.set(" · ".join(nudge_parts))

        if self.recovery_batches:
            self.recovery_msg_var.set(
                t("{count} unfinished Gardener batch needs recovery before applying new plans.",
                  count=len(self.recovery_batches)),
            )
        else:
            self.recovery_msg_var.set("")

    def _fit_strip(self, event=None):
        cells = [dot.master for dot, _ in self._metric_pills.values()]
        widths = [cell.winfo_reqwidth() for cell in cells]
        gap = self.app.px(10)
        available = self.strip.winfo_width() - self.strip_actions.winfo_reqwidth() - self.app.px(36)
        # Keep the actions vertically centred beside two short metric columns.
        columns = 4 if sum(widths) + 3 * gap <= available else 2
        if columns == 2 and max(widths[::2]) + max(widths[1::2]) + gap > available:
            columns = 1
        if self._strip_columns == columns:
            return
        self._strip_columns = columns
        for i, cell in enumerate(cells):
            cell.grid_configure(row=i // columns, column=i % columns,
                                padx=(gap if i % columns else 0, 0))

    def _update_metrics_strip(self) -> None:
        t = self.app.t
        data = self.digest or {}
        broken = int((data.get("broken_links") or {}).get("count") or 0)
        reviews = int((data.get("reviews") or {}).get("due") or 0)
        conflicts = int((data.get("ownership_conflicts") or {}).get("count") or 0)
        isolated = int((data.get("orphans") or {}).get("count") or 0)

        specs = {
            "broken": (broken, "Broken links", STATUS_ERR_FG if broken else STATUS_OK_FG),
            "reviews": (reviews, "Due for review", STATUS_WARN_FG if reviews else MUTED),
            "conflicts": (conflicts, "Ownership conflicts", STATUS_ERR_FG if conflicts else STATUS_OK_FG),
            "isolated": (isolated, "Isolated notes", CLAY if isolated else MUTED),
        }
        for mkey, (count, label, color) in specs.items():
            dot, lbl = self._metric_pills[mkey]
            dot.configure(foreground=color if data else MUTED)
            lbl.configure(text=f"{t(label)}  {count}", foreground=INK if data else MUTED)
        self._fit_strip()

    def _render_snapshot(self, snapshot, *, update_mode: bool = True) -> None:
        if not self.winfo_exists():
            return
        plans, batches, blocked, recovery, digest, initial_mode, self.last_scan = snapshot
        self.plans = plans
        self.batches = batches
        self.latest_batch_blocked = blocked
        self.recovery_batches = recovery
        self.digest = digest
        if update_mode and initial_mode in self._mode_ids and self._inspector_mode == "empty":
            self.scan_mode_var.set(self._mode_labels[self._mode_ids.index(initial_mode)])

        prev_selected = self.selected_key
        self.op_index.clear()
        keys: list[str] = []
        seen_pairs: set[tuple[str, str, str, str]] = set()
        for plan in self.plans:
            pid = plan.get("plan_id", "")
            for op in plan.get("operations") or ():
                if op.get("status") != "pending":
                    continue
                dedup = (
                    str(op.get("source_path") or ""),
                    str(op.get("action") or ""),
                    str(op.get("verb") or ""),
                    str(op.get("target_path") or ""),
                )
                if dedup in seen_pairs:
                    continue
                seen_pairs.add(dedup)
                oid = op.get("op_id", "")
                key = f"{pid}:{oid}"
                self.op_index[key] = (pid, op)
                keys.append(key)
        self._ordered_keys = keys
        pending = len(keys)
        self.list_count_var.set(str(pending))
        self.app.show_gardener_count(pending)
        self._update_status_texts(pending)
        self._update_metrics_strip()

        if self.recovery_batches:
            set_visible(self.recovery_banner, True)
        else:
            set_visible(self.recovery_banner, False)

        self._clear_cards()
        if pending:
            last_idx = pending - 1
            for idx, key in enumerate(keys):
                _, op = self.op_index[key]
                self._build_card(idx, key, op, is_last=(idx == last_idx))
            next_key = prev_selected if prev_selected in self.op_index else keys[0]
            self.select_operation(next_key, ensure_visible=False)
        else:
            self.selected_key = None
            self._render_no_suggestions()
            if self.digest:
                self.show_triage()
            else:
                self._show_empty_detail()

        self._on_content_configure()
        self.render_controls()
        refresh_surface(self)

    # ── Inspector Modes (Proposal / Triage / Conflict / Empty) ─────────────────

    def _show_empty_detail(self) -> None:
        t = self.app.t
        self._inspector_mode = "empty"
        self.detail_badge_var.set(t("WIKI GARDENER"))
        self.detail_plan_var.set("")
        self.detail_title_var.set(t("Wiki Gardener"))
        self.detail_meta_var.set(t("Wiki Gardener reviews existing notes. You choose which changes to apply."))
        set_visible(self.evidence_box, False)
        self._write_styled_lines([
            (t("No pending Wiki Gardener proposals. Select Scan vault to inspect disconnected notes.") + "\n", "muted"),
        ])
        self.render_controls()

    def select_operation(self, key: str | None, *, ensure_visible: bool = False, focus_list: bool = False) -> None:
        prev = self.selected_key
        self.selected_key = key if key in self.op_index else None
        if prev and prev != self.selected_key:
            self._apply_card_style(prev)
        if self.selected_key:
            self._apply_card_style(self.selected_key)
            if ensure_visible:
                self._ensure_visible(self.selected_key)
        if focus_list:
            try:
                self.list_viewport.focus_set()
            except tk.TclError:
                pass
        if self.selected_key:
            self._render_selected_proposal()
        else:
            self._show_empty_detail()
        self.render_controls()

    def _render_selected_proposal(self) -> None:
        pid, op = self._selected_entry()
        if op is None:
            self._show_empty_detail()
            return
        t = self.app.t
        self._inspector_mode = "proposal"
        action = str(op.get("action") or "set_parent")
        badge_text = ACTION_BADGES.get(action, (action, "", ""))[0]
        self.detail_badge_var.set(t(badge_text).upper())
        self.detail_plan_var.set(f"{t('Plan')} · {pid}")
        src_title = str(op.get("source_title") or op.get("source_path") or "")
        tgt_title = str(op.get("target_title") or op.get("target_path") or "")
        self.detail_title_var.set(src_title if action == "refresh_state" else f"{src_title} → {tgt_title}")
        role = str(op.get("source_role") or "")
        verb = str(op.get("verb") or "")
        meta_parts = [f"{op.get('source_path') or ''}" + (f" ({role})" if role else "")]
        if verb:
            meta_parts.append(verb)
        if op.get("target_path") and action != "refresh_state":
            meta_parts.append(str(op["target_path"]))
        self.detail_meta_var.set("  ·  ".join(meta_parts))

        ev = str(op.get("evidence") or "").strip()
        rat = str(op.get("rationale") or "").strip()
        if op.get("packet_id") == "pkt-capture-home":
            rat = t("Link only if this belongs to the project. It will appear as a recent capture, not an approved rule.")
        if action == "refresh_state":
            rat = t("Check the dated entry. Apply this change separately. History stays intact.")
        if action == "promote_note" and op.get("target_path"):
            rat = t("This note already has an owner. Move it to {folder}.",
                    folder=str(op["target_path"]).rsplit("/", 1)[0])
        if ev or rat:
            self.evidence_var.set(f"{t('Evidence')}: \"{ev}\"" if ev else "")
            self.rationale_var.set(f"{t('Rationale')}: {rat}" if rat else "")
            set_visible(self.evidence_lbl, bool(ev))
            set_visible(self.rationale_lbl, bool(rat))
            set_visible(self.evidence_box, True)
        else:
            set_visible(self.evidence_box, False)

        styled: list[tuple[str, str | None]] = []
        if op.get("target_evidence"):
            styled.append((t("Matching text in the other note") + "\n", "section"))
            styled.append((op["target_evidence"] + "\n\n", None))
        diff = str(op.get("diff_preview") or "")
        if diff:
            styled.append((t("Proposed change preview") + "\n", "section"))
            self._append_diff_lines(styled, diff)
        if op.get("combined_source_diff"):
            styled.append(("\n" + t("Combined full-plan preview for this note") + "\n", "section"))
            self._append_diff_lines(styled, str(op["combined_source_diff"]))
        if not styled:
            styled.append((t("No diff preview available for this proposal.") + "\n", "muted"))
        self._write_styled_lines(styled)

    @staticmethod
    def _append_diff_lines(out: list[tuple[str, str | None]], diff_text: str) -> None:
        for line in diff_text.splitlines():
            if line.startswith("@@"):
                out.append((line + "\n", "diff_hunk"))
            elif line.startswith("+") and not line.startswith("+++"):
                out.append((line + "\n", "diff_add"))
            elif line.startswith("-") and not line.startswith("---"):
                out.append((line + "\n", "diff_del"))
            elif line.startswith(("---", "+++")):
                out.append((line + "\n", "muted"))
            else:
                out.append((line + "\n", None))

    def show_triage(self, page=None) -> None:
        if not self.digest:
            return
        prev = self.selected_key
        self.selected_key = None
        if prev:
            self._apply_card_style(prev)
        self._inspector_mode = "triage"
        t = self.app.t
        data = self.digest
        if page is not None:
            self.triage_page = page
        for i, button in enumerate(self.tabs):
            button.configure(style="Primary.TButton" if i == self.triage_page else "Reader.TButton",
                             padding=(self.app.px(6), self.app.px(4)))
        self.detail_badge_var.set(t("Vault triage").upper())
        self.detail_plan_var.set(t("Incomplete scan") if data.get("partial") else t("Local scan"))
        self.detail_title_var.set(t(("Review priority", "Recent changes", "Backup status")[self.triage_page]))
        self.detail_meta_var.set(t(("Local findings only. Scanning does not change notes.",
                                    "Recent writes and their undo status.", "Last recorded backup for each location.")[self.triage_page]))
        set_visible(self.evidence_box, False)

        styled: list[tuple[str, str | None]] = []
        sections = (
            ("broken_links", "Broken links"),
            ("ownership_conflicts", "Ownership conflicts"),
            ("reviews", "Due for review"),
            ("consolidation_candidates", "Possible duplicates"),
            ("inbox", "Inbox"),
            ("orphans", "Isolated notes"),
        )
        help_text = {"broken_links":"Check the linked title or missing file.",
                     "ownership_conflicts":"Check which project owns the note.",
                     "reviews":"Check dates, older notes and warnings.",
                     "consolidation_candidates":"Compare these notes before merging.",
                     "inbox":"Choose a destination for these notes.",
                     "orphans":"Add a link if it helps. Standalone notes are fine."}
        for key, label in sections:
            section = data.get(key) or {"count": 0, "sample": []}
            sample = section.get("sample") or ()
            cnt = section.get("count", len(sample))
            if not cnt:
                continue
            heading = t("Notes to check") if key == "reviews" else t(label)
            styled.append((f"{heading} · {cnt}\n", "section"))
            if key == "inbox" and section.get("drafts"):
                styled.append((t("Open Pending Notes to review {n} drafts.", n=section["drafts"]) + "\n", "muted"))
                sample = [r for r in sample if not isinstance(r, dict) or r.get("kind") != "draft"]
                cnt -= section["drafts"]
                if not cnt:
                    continue
            styled.append((t(help_text[key]) + "\n", "muted"))
            for row in sample[:4]:
                if isinstance(row, str):
                    styled.append((f"  • {row}\n", None))
                    continue
                parts = [row.get("path") or row.get("source") or t("Pending Notes")]
                parts.extend(str(row[k]) for k in ("other", "link", "target", "review_after", "created") if row.get(k))
                parts.extend(row.get("flags", ()))
                for field, fmt in (
                    ("age_days", "{count} days old"),
                    ("days_since_edit", "{count} days since edit"),
                    ("overdue_days", "{count} days overdue"),
                ):
                    if row.get(field):
                        parts.append(t(fmt, count=row[field]))
                if row.get("surfaced_count"):
                    parts.append(t("Shown {count} times", count=row["surfaced_count"]))
                tag = "warn" if key in ("broken_links", "ownership_conflicts") else None
                styled.append(("  • " + " · ".join(parts) + "\n", tag))

            if sample and cnt > min(4, len(sample)):
                styled.append((t("Showing {n} examples", n=min(4,len(sample))) + "\n", "muted"))
        if not styled:
            styled.append((t("Incomplete scan" if data.get("partial") else "No issues found.") + "\n", "muted"))
        priorities, styled = styled, []
        writes = data.get("recent_writes") or ()
        if not writes:
            styled.append(("  " + t("None") + "\n", "muted"))
        else:
            for row in writes:
                ok = bool(row.get("rollback_available"))
                status = t("Undo available") if ok else t("Check history")
                styled.append((f"  • {row['at'][:10]} · {', '.join(row.get('paths', []))} · {status}\n", "ok" if ok else "muted"))
        changes, styled = styled, []
        hooks = data.get("session_start") or {}
        if hooks:
            changes.append(("\n" + t("SessionStart hooks") + "\n", "section"))
            for client, status in hooks.items():
                changes.append((f"{client} · {t(status)}\n", "ok" if status == "ready" else "muted"))
        backups = data.get("backups") or {}
        if backups:
            for key, label in (("local", "Local Vault Backup"), ("drive", "Google Drive Backup")):
                backup = backups.get(key) or {}
                b_status = str(backup.get("status") or "—")
                tag = "ok" if b_status in ("ok", "healthy", "verified", "synced") else "muted"
                snap = backup.get("snapshot_created_at") or ""
                styled.append((t(label) + "\n", "section"))
                styled.append((t(b_status) + (f" · {snap[:16].replace('T', ' ')}" if snap else "") + "\n", tag))
            if backups.get("drive_covers_local") is False:
                styled.append(("  ! " + t("Drive snapshot is older than the local backup.") + "\n", "warn"))

        self._write_styled_lines((priorities, changes, styled or [(t("No backup record."), "muted")])[self.triage_page])
        self.diff_view.yview_moveto(0)
        self.render_controls()

    # ── Write Actions (Preserving 100% Consent, Safety, Preflight & Undo) ──────

    def scan_vault(self, consent=None) -> None:
        from .. import wiki_gardener
        if self.vault is None or self.app.busy:
            return
        vault = self.vault
        state_root = self.state_root
        sandbox = self.sandbox
        mode = self._selected_mode_id()
        sel = None
        save_consent = False
        fallback_notice = ""

        if consent and (self.app.active_view is not self or consent[:2] != (vault, mode)):
            return
        # Consent-aware Smart default: if AI mode requested & model configured, check route-bound consent BEFORE calling model!
        if mode in ("ambiguous", "semantic"):
            from cm1b_install import maintenance
            sel = None if sandbox else maintenance.read_archive_model(vault)
            if sel is None:
                if mode == "ambiguous":
                    mode = "quick"
                    fallback_notice = " (" + self.app.t("no model configured — ran local Quick scan") + ")"
                else:
                    self.app.notice_text(
                        self.app.t("Configure a Maintenance Model in Settings before running AI review."), error=True,
                    )
                    return
            else:
                prefs = wiki_gardener.read_gardener_preferences(vault, selection=sel, state_root=state_root)
                scope = (vault, mode, sel.route)
                if consent == scope:
                    save_consent = True
                elif not prefs.get("ai_consented") or prefs["explicit_mode"] != mode or consent:
                    t = self.app.t
                    where = t("local" if sel.provider in wiki_gardener._LOCAL_PROVIDERS else "remote")
                    details = t("Only unclear matches are sent." if mode == "ambiguous"
                                else "All eligible groups are reviewed.")
                    self.app.ask_connection(
                        "AI vault scan",
                        t("Short excerpts and note titles will be sent to {model} ({location}).",
                          model=f"{sel.provider} / {sel.model}", location=where)
                        + " " + details + "\n\n" + t("Large vaults may use more requests. You can stop AI review at any time. "
                        "No notes change without your approval. CM1B remembers this choice for this vault and model."),
                        [("Start scan", lambda: self.scan_vault(scope))], gardener=True, vault=vault)
                    return

        stop = self._ai_stop = Event() if sel is not None else None
        progress = [None]

        def report(position, total, calls):
            progress[0] = (position, total, calls)

        def show_progress():
            if progress[0] is not None:
                i, total, calls = progress[0]
                progress[0] = None
                self.app.notice_text(self.app.t("Reviewing group {i} of {total} ? {calls} AI requests",
                                               i=i, total=total, calls=calls))

        def work():
            if not sandbox:
                if mode in ("ambiguous", "semantic") and sel is not None:
                    wiki_gardener.save_gardener_preferences(
                        vault, mode=mode, ai_consented=True if save_consent else None,
                        provider=sel.provider, model=sel.model, route=sel.route, state_root=state_root,
                    )
                elif not fallback_notice:
                    wiki_gardener.save_gardener_preferences(vault, mode="quick", state_root=state_root)
            return wiki_gardener.plan_garden(
                vault, selection=sel, mode=mode, include_promotions=True, include_conflict_repairs=True,
                dry_run=sandbox, state_root=state_root, stop_ai=stop, progress=report,
            )

        def done(plan):
            if not self.winfo_exists():
                return
            self.sync(force=True)
            disc = plan.get("model_disclosure") or {}
            errs = plan.get("errors") or []
            extra = fallback_notice
            if disc.get("packets_sent"):
                extra += " · " + self.app.t("{count} AI requests", count=disc["packets_sent"])
            if disc.get("unchanged"):
                extra += " · " + self.app.t("{count} groups unchanged", count=disc["unchanged"])
            if disc.get("deferred"):
                extra += " · " + self.app.t("{count} groups left for next scan", count=disc["deferred"])
            if disc.get("pause_reason") == "quota":
                extra += " · " + self.app.t("AI quota reached")
            if errs:
                extra += f" · {len(errs)} " + self.app.t("provider warnings")
            self.app.notice_text(
                self.app.t("New suggestions from Wiki Gardener · {count}", count=len(plan.get("operations") or ())) + extra,
                error=bool(errs and not plan.get("operations")),
            )

        self.app.run(
            work,
            done,
            "Scanning vault with Wiki Gardener…",
            "Could not scan vault with Wiki Gardener.", on_progress=show_progress,
        )

    def dismiss_selected(self) -> None:
        from .. import wiki_gardener
        pid, op = self._selected_entry()
        if op is None or self.vault is None or self.app.busy or self.sandbox:
            return
        vault, state_root, oid = self.vault, self.state_root, op["op_id"]
        reason = self._selected_reason_id()
        reason_label = self.dismiss_reason_var.get()

        def done(_res):
            if self.winfo_exists():
                self.sync(force=True)
            self.app.notice_text(self.app.t("Proposal dismissed ({reason}).", reason=reason_label))

        self.app.run(
            lambda: wiki_gardener.dismiss_garden_operation(
                vault, pid, oid, reason=reason, state_root=state_root,
            ),
            done,
            "Dismissing Wiki Gardener proposal…",
            "Could not dismiss Wiki Gardener proposal.",
        )

    def apply_selected(self) -> None:
        from .. import wiki_gardener
        pid, op = self._selected_entry()
        if op is None or self.vault is None or self.app.busy or self.sandbox:
            return
        vault, state_root, oid = self.vault, self.state_root, op["op_id"]
        self.app.run(
            lambda: wiki_gardener.apply_garden_plan(vault, pid, op_ids=[oid], state_root=state_root),
            self._after_apply,
            "Applying Wiki Gardener change…",
            "Could not apply Wiki Gardener change.",
        )

    def apply_all(self) -> None:
        """Apply ONLY the visible pending ops of the currently selected plan (M32)."""
        from .. import wiki_gardener
        if self.vault is None or self.app.busy or self.sandbox or not self.plans:
            return
        sel_pid, _ = self._selected_entry()
        target_plan_id = sel_pid or next(
            (p["plan_id"] for p in self.plans if any(o.get("status") == "pending" for o in p.get("operations") or ())),
            None,
        )
        if not target_plan_id:
            return
        visible_op_ids = [
            op["op_id"]
            for key in self._ordered_keys
            for pid, op in (self.op_index[key],)
            if pid == target_plan_id and op.get("op_id") and op.get("action") != "refresh_state"
        ]
        if not visible_op_ids:
            return
        vault, state_root = self.vault, self.state_root
        self.app.run(
            lambda: wiki_gardener.apply_garden_plan(
                vault, target_plan_id, op_ids=visible_op_ids, state_root=state_root,
            ),
            self._after_apply,
            "Applying Wiki Gardener plan…",
            "Could not apply Wiki Gardener plan.",
        )

    def _after_apply(self, res: dict) -> None:
        if self.winfo_exists():
            self.sync(force=True)
        errs = res.get("errors") or []
        if res.get("preflight_failed") and not res.get("applied"):
            self.app.notice_text("Some notes changed since scanning. Scan vault again before applying.", error=True)
        elif res.get("applied") and not errs and not res.get("preflight_failed"):
            self.app.notice_text(self.app.t("Applied {count} Wiki Gardener changes.", count=res["applied"]))
        elif res.get("applied"):
            self.app.notice_text(
                self.app.t("Applied {count} Wiki Gardener changes.", count=res["applied"]) + f" ({len(errs)} issues)",
                error=True,
            )
        else:
            self.app.notice_text(str(res.get("error") or (errs[0] if errs else "No changes applied.")), error=True)

    def inspect_conflict(self) -> None:
        from .. import wiki_gardener
        if not self.recovery_batches or self.vault is None or self.app.busy:
            return
        batch = self.recovery_batches[0]
        bid = batch.get("batch_id", "")
        vault, state_root = self.vault, self.state_root

        def show(plan_info):
            if not self.winfo_exists():
                return
            self._conflict_payload = (batch, plan_info)
            self._render_conflict(batch, plan_info)

        self.app.run(
            lambda: wiki_gardener.undo_garden_batch(vault, bid, apply=False, state_root=state_root),
            show,
            "Inspecting Wiki Gardener conflict…",
            "Could not inspect Wiki Gardener conflict.",
        )

    def _render_conflict(self, batch: dict, plan_info: dict) -> None:
        t = self.app.t
        self._inspector_mode = "conflict"
        bid = batch.get("batch_id", "")
        self.detail_badge_var.set(t("RECOVERY").upper())
        self.detail_plan_var.set(bid)
        self.detail_title_var.set(t("Unfinished batch recovery"))
        self.detail_meta_var.set(
            f"{batch.get('status')} · {t('Remaining undoable steps')}: {plan_info.get('eligible', 0)}"
        )
        set_visible(self.evidence_box, False)
        styled: list[tuple[str, str | None]] = [
            (f"{t('Last error')}: {batch.get('last_error') or plan_info.get('error') or t('None')}\n", "warn"),
            (f"\n{t('Operations')}\n", "section"),
        ]
        for op in batch.get("operations") or ():
            err_suffix = f" [{op.get('undo_error')}]" if op.get("undo_error") else ""
            styled.append((
                f"  • {op.get('source_path')} ({op.get('action')}) → {op.get('undo_status', 'pending')}{err_suffix}\n",
                "err" if op.get("undo_error") else None,
            ))
        self._write_styled_lines(styled)
        self.render_controls()

    def resume_recovery(self) -> None:
        from .. import wiki_gardener
        if not self.recovery_batches or self.vault is None or self.app.busy or self.sandbox:
            return
        batch_id = self.recovery_batches[0]["batch_id"]
        vault, state_root = self.vault, self.state_root

        def done(res):
            if self.winfo_exists():
                self.sync(force=True)
            if res.get("error"):
                self.app.notice_text(str(res["error"]), error=True)
            else:
                self.app.notice_text(self.app.t("Recovered {count} Wiki Gardener steps.", count=res.get("undone", 0)))

        self.app.run(
            lambda: wiki_gardener.undo_garden_batch(
                vault, batch_id, apply=True, state_root=state_root, require_recovery=True,
            ),
            done,
            "Resuming Wiki Gardener recovery…",
            "Could not complete Wiki Gardener recovery.",
        )

    def undo_last_batch(self) -> None:
        from .. import wiki_gardener
        if not self.batches or self.recovery_batches or self.vault is None or self.app.busy or self.sandbox:
            return
        batch_id = self.batches[0]["batch_id"]
        vault, state_root = self.vault, self.state_root

        def done(res):
            if self.winfo_exists():
                self.sync(force=True)
            self.app.notice_text(
                self.app.t("Undid {count} Wiki Gardener changes.", count=res.get("undone", 0))
                if not res.get("error") else str(res["error"]),
                error=bool(res.get("error")),
            )

        self.app.run(
            lambda: wiki_gardener.undo_garden_batch(
                vault, batch_id, apply=True, state_root=state_root, require_latest_applied=True,
            ),
            done,
            "Undoing Wiki Gardener batch…",
            "Could not undo Wiki Gardener batch.",
        )

    # ── Controls, Relabel & Shutdown ───────────────────────────────────────────

    def _stop_review(self):
        if self._ai_stop is not None:
            self._ai_stop.set()
            self.render_controls()
            self.app.notice_text("Finishing the current request. No more requests will be sent.")

    def render_controls(self) -> None:
        busy = self.app.busy or self._loading
        has_vault = self.vault is not None
        has_sel = self.selected_key is not None and self.selected_key in self.op_index and self._inspector_mode == "proposal"
        can_write = has_vault and not busy and not self.sandbox and not self.recovery_batches

        set_widget_state(self.mode_picker, "readonly" if (has_vault and not busy) else "disabled")
        if not self.app.busy:
            self._ai_stop = None
        if self._ai_stop is not None:
            self.scan_btn.configure(text=self.app.t("Stop AI"), command=self._stop_review)
            set_widget_state(self.scan_btn, "disabled" if self._ai_stop.is_set() else "normal")
        else:
            self.scan_btn.configure(text=self.app.t("Scan vault"), command=self.scan_vault)
            set_widget_state(self.scan_btn, "normal" if (has_vault and not busy) else "disabled")
        set_widget_state(self.triage_btn, "normal" if (has_vault and not busy and bool(self.digest)) else "disabled")
        set_widget_state(self.undo_btn, "normal" if (can_write and bool(self.batches)) else "disabled")
        set_widget_state(self.recover_btn, "normal" if (has_vault and not busy and not self.sandbox and bool(self.recovery_batches)) else "disabled")
        set_widget_state(self.inspect_conflict_btn, "normal" if (has_vault and not busy and bool(self.recovery_batches)) else "disabled")

        set_visible(self.triage_tabs, self._inspector_mode == "triage")
        self._fit_detail()
        set_visible(self.action_divider, has_sel)
        set_visible(self.action_bar, has_sel)
        set_widget_state(self.reason_picker, "readonly" if (has_sel and not busy and not self.sandbox) else "disabled")
        set_widget_state(self.dismiss_btn, "normal" if (has_sel and not busy and not self.sandbox) else "disabled")
        set_widget_state(self.apply_one_btn, "normal" if (has_sel and can_write) else "disabled")
        pid, _ = self._selected_entry()
        requires_review = any(p == pid and op.get("action") == "refresh_state"
                              for p, op in self.op_index.values())
        set_widget_state(self.apply_all_btn, "normal" if has_sel and can_write and not requires_review else "disabled")

    def relabel(self) -> None:
        t = self.app.t
        cur_mode = self._selected_mode_id()
        cur_reason = self._selected_reason_id()
        self._mode_labels = [t(lbl) for _, lbl in self._MODE_SPECS]
        self._reason_labels = [t(lbl) for _, lbl in self._DISMISS_REASON_LABELS]
        self.mode_picker.configure(values=self._mode_labels)
        self.scan_mode_var.set(self._mode_labels[self._mode_ids.index(cur_mode)])
        self.reason_picker.configure(values=self._reason_labels)
        self.dismiss_reason_var.set(self._reason_labels[self._reason_ids.index(cur_reason)])

        if self.vault is None:
            self._render_empty_vault()
            return
        self._update_status_texts(len(self._ordered_keys))
        self._update_metrics_strip()
        if self._ordered_keys:
            self._clear_cards()
            last_idx = len(self._ordered_keys) - 1
            for idx, key in enumerate(self._ordered_keys):
                _, op = self.op_index[key]
                self._build_card(idx, key, op, is_last=(idx == last_idx))
            if self.selected_key:
                self._apply_card_style(self.selected_key)
        else:
            self._clear_cards()
            self._render_no_suggestions()
        if self._inspector_mode == "proposal" and self.selected_key:
            self._render_selected_proposal()
        elif self._inspector_mode == "triage" and self.digest:
            self.show_triage()
        elif self._inspector_mode == "conflict" and self._conflict_payload is not None:
            self._render_conflict(*self._conflict_payload)
        else:
            self._show_empty_detail()
        self.render_controls()

    def close(self) -> None:
        if self._ai_stop is not None:
            self._ai_stop.set()
        self._load_seq += 1
        if self._poll_timer is not None:
            try:
                self.after_cancel(self._poll_timer)
            except tk.TclError:
                pass
            self._poll_timer = None
        if self._scroll_job is not None:
            try:
                self.after_cancel(self._scroll_job)
            except tk.TclError:
                pass
            self._scroll_job = None
        self._worker.shutdown(wait=False, cancel_futures=True)
