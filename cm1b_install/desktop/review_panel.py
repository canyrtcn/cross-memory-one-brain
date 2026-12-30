"""Pending Notes screen in the CM1B desktop workspace."""
from __future__ import annotations

import sys

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from hashlib import sha256
import os
import stat
import unicodedata
from threading import Event
from time import monotonic
import tkinter as tk
from tkinter import font, ttk

from payload.scripts.osb_platform import hermes_home
from payload.scripts.review_queue import ReviewError, target_path
from ..guarded_review import ARCHIVE_WRITE_UNAVAILABLE, GuardedReview
from ..review import Draft, Preview, Review, archive_title, draft_order, resulting_note
from .appearance import round_panel
from .review_cards import CardList, draft_status, wrapped_title
from .window import (ASH, BRIGHT, CARD, CLAY_DEEP, COPPER, DARK_LINE, GRAPHITE,
                     MUTED, OBSIDIAN, PAPER, RULE, SELECTED)


# The archive writer admits these wiki note categories only. Its preview
# remains authoritative for permissions, content, duplicates and revisions.
ARCHIVE_FOLDERS = frozenset(("projects", "decisions", "concepts", "people",
                             "research", "goals", "finances", "health"))
NOTE_MENU_LIMIT = 30


def note_search_key(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    return "".join(char for char in folded if not unicodedata.combining(char))


def matching_notes(paths, query, suggestions=()):
    """Match every search word against names and folders, ranking titles first."""
    words = note_search_key(query.strip()).split()
    recommended = set(suggestions)
    matches = []
    for path in dict.fromkeys(paths):
        name = note_search_key(Path(path).stem)
        key = note_search_key(path)
        if all(word in key for word in words):
            matches.append((not all(word in name for word in words), path not in recommended,
                            not name.startswith(" ".join(words)), key, path))
    return tuple(row[-1] for row in sorted(matches))


class NoteBrowser(tk.Frame):
    """Search the current draft's eligible paths without leaving the inspector."""

    def __init__(self, panel):
        super().__init__(panel.detail, background=OBSIDIAN)
        self.panel, self.app = panel, panel.app
        app, px = panel.app, panel.app.px
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.query = tk.StringVar(master=self)
        self.count = tk.StringVar(master=self)
        header = tk.Frame(self, background=OBSIDIAN)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        app.label(header, "Find an existing note", size=18, display=True, color=BRIGHT,
                  background=OBSIDIAN).grid(row=0, column=0, sticky="w")
        self.back_button = app.caption(ttk.Button(header, command=self.close, style="Reader.TButton"), "Back")
        self.back_button.grid(row=0, column=1, sticky="e")
        app.label(self, "Search by note name or folder", size=9, color=ASH, background=OBSIDIAN).grid(
            row=1, column=0, sticky="w", pady=(px(10), px(4)))
        search = tk.Frame(self, background=GRAPHITE, highlightbackground=DARK_LINE, highlightthickness=1)
        search.grid(row=2, column=0, sticky="ew", pady=(0, px(10)))
        self.entry = tk.Entry(search, textvariable=self.query, font=app.face(11), width=1, bd=0,
                              highlightthickness=0, bg=GRAPHITE, fg=BRIGHT, insertbackground=COPPER,
                              selectbackground=DARK_LINE, selectforeground=BRIGHT)
        self.entry.pack(fill="x", padx=px(10), pady=px(8))
        self.entry.bind("<FocusIn>", lambda _: search.configure(highlightbackground=COPPER))
        self.entry.bind("<FocusOut>", lambda _: search.configure(highlightbackground=DARK_LINE))
        frame = tk.Frame(self, background=GRAPHITE)
        frame.grid(row=3, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.results = CardList(frame, app, choose=self.choose)
        self.results.grid(row=0, column=0, sticky="nsew")
        self.results.scroll.grid(row=0, column=1, sticky="ns")
        footer = tk.Frame(self, background=OBSIDIAN)
        footer.grid(row=4, column=0, sticky="ew", pady=(px(10), 0))
        footer.columnconfigure(0, weight=1)
        app.label(footer, variable=self.count, size=9, color=ASH, background=OBSIDIAN).grid(row=0, column=0, sticky="w")
        self.choose_button = app.caption(ttk.Button(footer, command=self.choose, style="Primary.TButton"), "Select note")
        self.choose_button.grid(row=0, column=1)
        self.entry.bind("<Down>", lambda _: self.results.step(1))
        self.entry.bind("<Up>", lambda _: self.results.step(-1))
        self.entry.bind("<Return>", self.choose)
        for widget in (self.entry, self.results, self.results.scroll, self.back_button, self.choose_button):
            widget.bind("<Escape>", self.close)
        self.query.trace_add("write", lambda *_: self.refresh())

    def open(self):
        self.panel.note_picker = self
        self.panel.reader.grid_remove()
        self.grid(row=0, column=0, sticky="nsew")
        self.query.set("")
        self.entry.focus_set()

    def refresh(self):
        paths, suggestions = self.panel.eligible_notes()
        matches = matching_notes(paths, self.query.get(), suggestions)
        self.results.set_items(matches, self.results.selected, suggestions)
        self.count.set(self.app.t("{shown} of {total} matching notes", shown=len(matches), total=len(paths)))
        self.choose_button.configure(state="normal" if matches else "disabled")

    def choose(self, _event=None):
        path = self.results.selected
        if path and self.panel.note_picker is self and self.panel.selected_kind() == "existing":
            self.close()
            self.panel.path.set(path)
        return "break"

    def close(self, _event=None):
        self.grid_remove()
        self.panel.note_picker = None
        self.panel.reader.grid()
        self.results.set_items(())
        if str(self.focus_get()).startswith(str(self) + "."):
            self.panel.find_button.focus_set()
        return "break"


def note_choices(vault: Path, guarded: bool, cancel: Event) -> tuple[str, ...]:
    """Enumerate names off the UI thread without opening notes or following links."""
    results = []
    todo = [vault]
    while todo and not cancel.is_set():
        parent = todo.pop()
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if cancel.is_set():
                        return ()
                    if entry.name.startswith("."):
                        continue
                    path = Path(entry.path)
                    relative = path.relative_to(vault)
                    parts = relative.parts
                    if guarded and (parts[0] != "wiki" or len(parts) > 1 and parts[1] not in ARCHIVE_FOLDERS):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            todo.append(path)
                        elif stat.S_ISREG(info.st_mode) and path.lstat().st_nlink == 1:
                            if guarded and (len(parts) < 3 or relative.suffix != ".md"):
                                continue
                            if relative.suffix.lower() == ".md":
                                results.append(target_path(relative.as_posix()))
                    except (OSError, ReviewError):
                        continue
        except OSError:
            continue
    return tuple(sorted(results, key=str.casefold))


def new_destination(row: Draft) -> str:
    if row.path and (row.approved_kind or row.recommendation) != "existing":
        return row.path
    if not row.verified or row.status != "pending" or not row.body:
        return ""
    # Never use an untrusted chat title as a path. This is only an editable proposal.
    folder = "wiki/research/Maintenance review" if row.id.startswith("guarded:") else "Inbox"
    return f"{folder}/Capture {sha256(row.id.encode()).hexdigest()[:12]}.md"


class ReviewPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app, self.root = app, app.root
        self.poll_worker = ThreadPoolExecutor(max_workers=1)
        self.note_worker = ThreadPoolExecutor(max_workers=1)
        self.note_scan = None
        self.note_timer = None
        self.note_names = ()
        self.note_picker = None
        self.last_kind = "new"
        self.polling = False
        self.poll_timer = None
        self.poll_cancel: Event | None = None
        self.after_poll = None
        self.read_cancel: Event | None = None
        self.read_timer = None
        self.read_error = ""
        self.rows: dict[str, Draft] = {}
        self.plan: Preview | None = None
        self.selected_id = ""
        self.vault: Path | None = None
        self.stacked: bool | None = None
        self.signature = ()
        self.authority = ()
        self.retry_at = 0.0
        self.archive_warning = ""
        self.archive_holds = (0, 0)
        self.raw = False
        self.local_revision = 0
        self.alerts = ()
        self.missing = tk.StringVar(value="Choose a target vault to see its drafts.")
        self.title = tk.StringVar(value="Choose a draft")
        self.origin = tk.StringVar()
        self.path = tk.StringVar()
        self.kind = tk.StringVar(value="Create note")
        self.destination_hint = tk.StringVar()
        self.setting_destination = False
        self.meta = tk.StringVar()
        self.show_current = False

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.heading = heading = app.page_heading(self, "Pending Notes")
        self.refresh_button = ttk.Button(heading, text="Refresh", command=lambda: self.refresh(force=True),
                                         style="Quiet.TButton")
        self.refresh_button.grid(row=0, column=1, rowspan=2, padx=(0, app.px(8)))
        self.backup_button = ttk.Button(heading, text="Back up drafts", command=self.backup, style="Quiet.TButton")
        self.backup_button.grid(row=0, column=2, rowspan=2)
        self.archive_button = app.caption(ttk.Button(heading, command=self.open_rejected,
                                                      style="Quiet.TButton"), "Rejected & archive")
        self.archive_button.grid(row=0, column=3, padx=(app.px(6), 0))
        for button in (self.refresh_button, self.backup_button):
            button.grid_configure(rowspan=1)
        summary = app.label(heading, variable=self.missing, size=10, color=MUTED, background=PAPER)
        summary.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(app.px(4), 0))
        summary.bind("<Configure>", lambda e: app.wrap(summary, e.width))
        self.hold_status = app.label(self, "", size=10, color=MUTED, background=PAPER)
        self.hold_status.grid(row=1, column=0, sticky="ew", pady=(0, app.px(8)))
        self.hold_status.grid_remove()
        self.hint = hint = app.label(self, variable=self.meta, color=MUTED, background=PAPER, size=9)
        hint.grid(row=3, column=0, sticky="ew", pady=(app.px(5), 0))
        hint.bind("<Configure>", lambda event: app.wrap(hint, event.width))

        self.panes = tk.Frame(self, background=PAPER)
        self.panes.grid(row=2, column=0, sticky="nsew")
        self.panes.bind("<Configure>", self.layout)
        px = app.px
        self.inbox = tk.Frame(self.panes, background=RULE, padx=1, pady=1)
        self.inbox.columnconfigure(0, weight=1)
        self.inbox.rowconfigure(2, weight=1)
        self.list_header = header = tk.Frame(self.inbox, background=CARD, padx=px(12), pady=px(10))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.columnconfigure(0, weight=1)
        app.label(header, "Drafts", size=11, bold=True).grid(row=0, column=0, sticky="w")
        self.list_badge = tk.Label(header, text="0", fg=CLAY_DEEP, bg=SELECTED,
                                   font=app.face(8, bold=True), padx=px(8), pady=px(2))
        self.list_badge.grid(row=0, column=1, sticky="e")
        self.ai = None
        self.ai_button = app.caption(ttk.Button(header, command=self.open_ai, style="CardQuiet.TButton"), "AI review")
        self.ai_button.grid(row=0, column=2, padx=(px(6), 0))
        tk.Frame(self.inbox, height=1, bg=RULE).grid(row=1, column=0, columnspan=2, sticky="ew")
        self.list = CardList(self.inbox, app, select=self.select)
        self.list.bind("<Control-a>", self.review_all)
        if self.list.aqua:
            self.list.bind("<Command-a>", self.review_all)
        self.list.grid(row=2, column=0, sticky="nsew")
        self.list.scroll.grid(row=2, column=1, sticky="ns")
        self.list.set_items(self.rows)

        self.detail = tk.Frame(self.panes, background=OBSIDIAN, padx=px(18), pady=px(14))
        round_panel(self.detail, px(17), PAPER)
        self.detail.columnconfigure(0, weight=1)
        self.detail.rowconfigure(0, weight=1)
        self.detail.grid_propagate(False)
        self.reader = tk.Frame(self.detail, background=OBSIDIAN)
        self.reader.grid(row=0, column=0, sticky="nsew")
        self.reader.columnconfigure(0, weight=1)
        self.reader.rowconfigure(3, weight=1)
        self.title_font = font.Font(root=self, family=app.display_family, size=app.font_size(19))
        self.display_title = tk.Label(self.reader, font=self.title_font, fg=BRIGHT, bg=OBSIDIAN,
                                      anchor="w", justify="left", padx=0, pady=0)
        self.display_title.grid(row=1, column=0, sticky="ew", pady=(0, px(7)))
        self.reader.bind("<Configure>", self.title_size)
        self.title.trace_add("write", self.title_size)
        source = tk.Frame(self.reader, background=OBSIDIAN)
        source.grid(row=0, column=0, sticky="ew", pady=(0, px(4)))
        source.columnconfigure(0, weight=1)
        self.origin_label = app.label(source, variable=self.origin, color=COPPER, bold=True, size=8, background=OBSIDIAN)
        self.origin_label.grid(row=0, column=0, sticky="ew")
        self.origin_label.bind("<Configure>", lambda event: app.wrap(self.origin_label, event.width))
        self.current_button = ttk.Button(source, command=self.toggle_current, style="Reader.TButton",
                                         padding=(px(8), px(4)))
        self.current_button.grid(row=0, column=1, sticky="e")
        self.raw_button = ttk.Button(source, command=self.toggle_raw, style="Reader.TButton", padding=(px(8), px(4)))
        self.raw_button.grid(row=0, column=2, sticky="e", padx=(px(5), 0))

        self.banner = tk.Frame(self.reader, background=GRAPHITE)
        self.banner.grid(row=2, column=0, sticky="ew", pady=(0, px(5)))
        self.banner.columnconfigure(2, weight=1)
        tk.Frame(self.banner, width=px(3), bg=COPPER).grid(row=0, column=0, rowspan=2, sticky="ns")
        self.banner_action = tk.Label(self.banner, fg=COPPER, bg="#49352E", font=app.face(8, bold=True),
                                      padx=px(6), pady=px(1))
        self.banner_action.grid(row=0, column=1, sticky="w", padx=px(10), pady=(px(7), 0))
        self.banner_summary = app.label(self.banner, size=9, color=ASH, background=GRAPHITE)
        self.banner_summary.grid(row=0, column=2, sticky="ew", padx=(0, px(8)), pady=(px(7), 0))
        self.banner_summary.bind("<Configure>", lambda event: app.wrap(self.banner_summary, event.width))
        self.banner_path = app.label(self.banner, size=10, bold=True, color=BRIGHT, background=GRAPHITE)
        self.banner_path.grid(row=1, column=1, columnspan=2, sticky="ew", padx=px(11), pady=(px(3), px(7)))
        self.banner_path.bind("<Configure>", lambda event: app.wrap(self.banner_path, event.width))
        # On short displays keep the full path selectable and horizontally scrollable.
        self.short_path = tk.Entry(self.banner, textvariable=self.path, state="readonly", width=1,
                                   readonlybackground=GRAPHITE, fg=BRIGHT, font=app.face(9, bold=True),
                                   bd=0, highlightthickness=0, selectbackground=DARK_LINE, selectforeground=BRIGHT)

        body = tk.Frame(self.reader, background=GRAPHITE)
        body.grid(row=3, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, minsize=px(9))
        body.rowconfigure(0, weight=1)
        self.body = tk.Text(body, wrap="word", width=1, height=2, padx=px(14), pady=px(10), undo=False,
                            background=GRAPHITE, foreground=BRIGHT, relief="flat", borderwidth=0, takefocus=True,
                            highlightbackground=GRAPHITE, highlightcolor=COPPER, highlightthickness=1,
                            font=app.face(11), spacing1=px(2), spacing3=px(3),
                            selectbackground=DARK_LINE, selectforeground=BRIGHT)
        self.body.grid(row=0, column=0, sticky="nsew")
        preview_scroll = ttk.Scrollbar(body, orient="vertical", command=self.body.yview,
                                       style="Ink.Vertical.TScrollbar")
        preview_scroll.grid(row=0, column=1, sticky="ns")
        self.body.configure(state="disabled",
                            yscrollcommand=lambda start, end: app.show_scrollbar(preview_scroll, start, end))
        self.body.bind("<Control-Tab>", app.switch_view)
        self.body.bind("<Control-Shift-Tab>", app.switch_view)
        self.body.bind("<Configure>", self.scroll_to_addition)
        self.body.tag_configure("heading", font=app.face(14, display=True), foreground=COPPER)
        self.body.tag_configure("markup", elide=True)
        self.body.tag_configure("section", font=app.face(10, bold=True), foreground=COPPER, spacing1=px(9))
        self.body.tag_configure("context", foreground=ASH, spacing3=0)
        self.body.tag_configure("addition", background="#1B2E26", foreground="#8CD9A3",
                                lmargin1=px(10), lmargin2=px(10), rmargin=px(6), spacing1=px(3), spacing3=px(3))
        self.body.tag_configure("raw", font="TkFixedFont")
        self.body.tag_configure("new", font=app.face(10, bold=True), foreground="#8CD9A3",
                                spacing1=px(5), spacing3=px(5))

        tk.Frame(self.reader, height=1, bg=DARK_LINE).grid(row=4, column=0, sticky="ew")
        self.destination_row = destination = tk.Frame(self.reader, background=OBSIDIAN, pady=px(7))
        destination.grid(row=5, column=0, sticky="ew")
        destination.columnconfigure(1, weight=1)
        self.destination_label = destination_label = app.label(destination, variable=self.destination_hint, size=9, bold=True,
                                      color=ASH, background=OBSIDIAN)
        destination_label.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, px(4)))
        destination_label.bind("<Configure>", lambda event: app.wrap(destination_label, event.width))
        self.kind_picker = ttk.Combobox(destination, state="readonly", width=14, textvariable=self.kind,
                                        style="Reader.TCombobox",
                                        values=(app.t("Create note"), app.t("Append to note")))
        self.kind_picker.grid(row=1, column=0, sticky="ew", padx=(0, px(6)))
        self.path_picker = ttk.Combobox(destination, textvariable=self.path, width=1, style="Reader.TCombobox")
        self.path_picker.grid(row=1, column=1, sticky="ew")
        self.path_picker.bind("<<ComboboxSelected>>", self.destination_selected)
        self.path_picker.bind("<Return>", lambda _: self.preview())
        self.path_picker.configure(postcommand=lambda: self.sync_choices(self.rows.get(self.selected_id)))
        self.find_button = app.caption(ttk.Button(destination, command=self.find_note, style="Reader.TButton"), "Find note")
        self.find_button.grid(row=1, column=2, padx=(px(6), 0))
        self.find_button.grid_remove()
        self.path.trace_add("write", self.destination_changed)
        self.kind.trace_add("write", self.destination_changed)

        self.actions = actions = tk.Frame(self.reader, background=OBSIDIAN)
        actions.grid(row=6, column=0, sticky="ew")
        actions.columnconfigure(0, weight=1)
        self.reject_button = app.caption(ttk.Button(actions, command=self.reject, style="Reader.TButton"), "Reject")
        self.reject_button.grid(row=0, column=0, sticky="w")
        self.manage_button = app.caption(ttk.Button(actions, command=self.open_rejected,
                                                    style="Reader.TButton"), "Manage rejection")
        self.manage_button.grid(row=0, column=0, columnspan=4, sticky="w")
        self.manage_button.grid_remove()
        self.preview_button = ttk.Button(actions, text="Review changes", command=self.preview, style="Reader.TButton")
        self.preview_button.grid(row=0, column=1, padx=(0, px(6)))
        self.approve_button = ttk.Button(actions, text="Approve", command=self.approve, style="Reader.TButton")
        self.approve_button.grid(row=0, column=2, padx=(0, px(6)))
        self.save_button = ttk.Button(actions, text="Save", command=self.save, style="Reader.TButton")
        self.save_button.grid(row=0, column=3)
        for button, label in ((self.refresh_button, "Refresh"),
                              (self.backup_button, "Back up drafts"),
                              (self.preview_button, "Review changes"), (self.approve_button, "Approve"),
                              (self.save_button, "Save")):
            app.caption(button, label)
        self.browser = NoteBrowser(self)
        self.reset_detail()
        self.refresh_controls()

    def review_all(self, event=None):
        self.open_ai()
        if self.ai:
            self.ai.select_everything(event)
        return "break"

    def open_latest(self, key):
        if not self.ai and not self.app.busy:
            self.open_ai()
            if self.ai:
                self.ai.open_latest(key)
        return "break"

    def open_rejected(self):
        self.open_ai(rejected=True)

    def open_ai(self, *, rejected=False):
        if self.app.busy or not self.vault or self.ai is not None:
            return
        from .ai_panel import ReviewAssistant
        self.cancel_read()
        if self.note_picker is not None:
            self.note_picker.close()
        self.ai = ReviewAssistant(self, rejected=rejected)
        self.ai.grid(row=2, column=0, sticky="nsew")
        self.ai.lift()
        self.app.notice_text("")

    def relabel(self) -> None:
        if self.ai:
            self.ai.dismiss()
        selection = max(0, self.kind_picker.current())
        self.setting_destination = True
        try:
            self.kind_picker.configure(values=(self.app.t("Create note"), self.app.t("Append to note")))
            self.kind_picker.current(selection)
        finally:
            self.setting_destination = False
        self.list.set_items(self.rows, self.selected_id)
        self.render_rows(list(self.rows.values()), self.archive_warning)
        row = self.rows.get(self.selected_id)
        if row is None:
            self.reset_detail()
        elif self.plan:
            self.render_comparison(self.plan)
            self.meta.set(self.app.t(self.comparison_notice(self.plan)))
        else:
            self.render_draft(row)
        if self.note_picker is not None:
            self.note_picker.refresh()
        self.refresh_controls()

    def layout(self, event) -> None:
        px = self.app.px
        self.app.wrap(self.hold_status, event.width)
        stacked = event.width < px(705) and event.height >= px(410)
        gap = px(9 if stacked else 16)
        height = min(px(145), max(px(105), event.height - px(345))) if stacked else 0
        if self.stacked == stacked and self.panes.rowconfigure(0, "minsize") == height:
            return
        self.stacked = stacked
        self.list_header.configure(pady=px(4 if stacked else 10))
        self.inbox.grid_propagate(False)
        self.inbox.configure(height=height)
        self.panes.columnconfigure(0, weight=1 if stacked else 2, uniform="" if stacked else "review")
        self.panes.columnconfigure(1, weight=0 if stacked else 3, uniform="" if stacked else "review")
        self.panes.rowconfigure(0, weight=0 if stacked else 1, minsize=height)
        self.panes.rowconfigure(1, weight=1 if stacked else 0)
        self.inbox.grid(row=0, column=0, sticky="nsew", padx=(0, 0 if stacked else gap))
        self.detail.grid(row=1 if stacked else 0, column=0 if stacked else 1, sticky="nsew",
                         pady=(gap if stacked else 0, 0))

    def service(self, vault: Path | None = None) -> Review:
        desktop = self.app.desktop
        selected = vault if vault is not None else self.vault
        if selected is None:
            raise ReviewError("Choose a target vault.")
        profile = None if desktop.sandbox is not None else hermes_home()
        return Review(selected, root=desktop.state_dir, profile=profile)

    def title_size(self, *_args) -> None:
        px = self.app.px
        width, height = self.reader.winfo_width(), self.reader.winfo_height()
        compact = height < px(375) or width < px(430)
        size = self.app.font_size(15 if compact else 19)
        if self.title_font.cget("size") != size:
            self.title_font.configure(size=size)
        title = wrapped_title(self.title.get(), self.title_font, max(width - px(4), px(180)),
                              lines=1 if height < px(325) else 2 if compact else 3)
        self.display_title.configure(text=title)
        self.fit_preview()
        for button in (self.reject_button, self.preview_button, self.approve_button, self.save_button):
            button.configure(padding=(px(5 if compact else 12), px(5 if compact else 8)))

    def fit_preview(self):
        px = self.app.px
        short = self.reader.winfo_height() < px(375)
        # Leave room for the addition when the translated destination hint wraps.
        # Only change spacing inside the fixed reader, never the outer viewport.
        self.display_title.grid_configure(pady=(0, px(4 if short else 7)))
        self.destination_row.configure(pady=px(4 if short else 7))
        if short and self.banner.winfo_manager():
            self.banner_path.grid_remove()
            self.banner_summary.grid_remove()
            self.banner_action.grid_configure(pady=px(3))
            self.short_path.grid(row=0, column=2, sticky="ew", padx=(0, px(6)))
            self.destination_label.configure(textvariable="", text=self.banner_summary.cget("text"))
        else:
            self.short_path.grid_remove()
            self.banner_action.grid_configure(pady=(px(7), 0))
            self.banner_path.grid()
            self.banner_summary.grid()
            self.destination_label.configure(textvariable=self.destination_hint)
        narrow = self.reader.winfo_width() < px(465)
        if self.show_current:
            current = "Show result"
        else:
            current = "Current" if narrow else "Full current note"
        self.current_button.configure(text=self.app.t(current))
        self.raw_button.configure(text=self.app.t(("Clean" if self.raw else "Raw") if narrow else
                                                  ("Clean preview" if self.raw else "Raw Markdown")))

    def upper(self, label):
        value = self.app.t(label)
        return (value.replace("i", "İ") if self.app.language == "tr" else value).upper()

    def clear_preview(self):
        self.plan = None
        self.raw = self.show_current = False
        self.banner.grid_remove()
        self.current_button.grid_remove()
        self.raw_button.grid_remove()
        self.fit_preview()

    def render_text(self, *sections: tuple[str, str, str]) -> str:
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        start = "1.0"
        for label, content, style in sections:
            if self.body.index("end-1c") != "1.0":
                self.body.insert("end-1c", "\n")
            if label:
                self.body.insert("end-1c", label + "\n", "new" if style == "addition" else "section")
            start = self.body.index("end-1c")
            self.body.insert("end-1c", content, style)
            if style == "raw":
                continue
            for index, line in enumerate(content.split("\n")):
                if line.startswith(("# ", "## ", "### ")):
                    line_start = f"{start}+{index}lines"
                    self.body.tag_add("heading", line_start, f"{line_start} lineend")
                    self.body.tag_add("markup", line_start, f"{line_start}+{line.index(' ') + 1}chars")
                elif line.startswith("<!-- cm1b-review:"):
                    self.body.tag_add("markup", f"{start}+{index}lines", f"{start}+{index+1}lines")
        self.body.configure(state="disabled")
        self.body.yview_moveto(0)
        return start

    def render_draft(self, row: Draft) -> None:
        self.origin.set(f"{self.upper(row.origin)}  ·  {self.upper(draft_status(row))}")
        self.title.set(row.title)
        if row.status == "saved":
            self.render_text(("", self.app.t("Saved to {path}", path=row.path), "context"))
        elif row.status == "rejected":
            self.render_text((self.app.t("Draft rejected."), row.body, "context"))
        elif row.verified and row.body:
            self.render_text((self.app.t("Proposed note text"), row.body, ""))
        elif row.verified and row.excerpt:
            self.render_text((self.app.t("Draft excerpt"), row.excerpt, ""))
        elif self.read_error:
            self.render_text((self.app.t("Draft unavailable"), self.app.t(self.read_error), "context"))
        else:
            self.render_text((self.app.t("Opening the draft"), self.app.t(
                "The draft will appear here after its source is checked."), "context"))

    def draft_destination(self, row: Draft) -> tuple[str, str]:
        existing = (row.approved_kind or row.recommendation) == "existing"
        return self.app.t("Append to note" if existing else "Create note"), (row.path if existing else new_destination(row))

    def sync_choices(self, row):
        if not row:
            self.path_picker.configure(values=())
        elif self.selected_kind() == "existing":
            paths, suggestions = self.eligible_notes()
            text = self.path.get().strip()
            # A selected path may be replaced with any other note. Partial
            # input filters immediately without opening a native popup.
            query = "" if text in paths else text
            matches = matching_notes(paths, query, suggestions)
            self.path_picker.configure(values=matches[:NOTE_MENU_LIMIT])
        else:
            self.path_picker.configure(values=tuple(filter(None, (new_destination(row),))))
        if self.note_picker is not None and self.note_picker.winfo_exists():
            self.note_picker.refresh()

    def eligible_notes(self):
        row = self.rows.get(self.selected_id)
        if row is None:
            return (), ()
        suggested = (row.path,) if row.path and (row.approved_kind or row.recommendation) == "existing" else ()
        suggested = tuple(dict.fromkeys((*suggested, *row.suggestions)))
        return tuple(dict.fromkeys((*suggested, *self.note_names))), suggested

    def find_note(self):
        row = self.rows.get(self.selected_id)
        if (self.selected_kind() == "existing" and row and row.status in ("pending", "approved")
                and not self.app.busy and self.note_picker is None):
            self.browser.open()

    def stop_scan(self):
        if self.note_scan is not None:
            self.note_scan.set()
            self.note_scan = None
        if self.note_timer is not None:
            self.root.after_cancel(self.note_timer)
            self.note_timer = None

    def scan_choices(self, row):
        self.stop_scan()
        self.note_names = ()
        self.sync_choices(row)
        if not self.vault or not row or self.selected_kind() != "existing" or row.status in ("saved", "rejected"):
            return
        cancel = self.note_scan = Event()
        future = self.note_worker.submit(note_choices, self.vault, row.id.startswith("guarded:"), cancel)

        def finish():
            if cancel.is_set():
                return
            if not future.done():
                self.note_timer = self.root.after(25, finish)
                return
            self.note_timer = self.note_scan = None
            self.note_names = future.result()
            self.sync_choices(row)
            self.refresh_controls()

        self.note_timer = self.root.after(10, finish)


    def explain_destination(self, row: Draft) -> str:
        if row.status == "rejected":
            return self.app.t("No changes will be saved.")
        if row.status == "saved":
            return self.app.t("Saved destination")
        if row.status == "approved" and row.path:
            return self.app.t("Approved destination")
        if self.selected_kind() == "existing" and not self.path.get().strip():
            if self.note_scan is not None:
                return self.app.t("Finding notes in this vault…")
            if not self.path_picker.cget("values"):
                return self.app.t("No eligible notes found. Enter a path or choose Create note.")
            return self.app.t("Search by name or folder, or select Find note.")
        if row.verified:
            if not row.path and self.selected_kind() == "new":
                return self.app.t("Edit the proposed path if needed, then select Review changes.")
            if (self.kind.get(), self.path.get()) != self.draft_destination(row):
                return self.app.t("Your selection · review the change before approving")
            if row.recommendation == "existing":
                return self.app.t("Add this text to the selected note.")
            if row.recommendation == "new":
                return self.app.t("Create a new note at the path below.")
            if row.recommendation == "inbox":
                return self.app.t("Suggested inbox path · edit as needed")
            return self.app.t("Choose the destination · there is no single verified match")
        return self.app.t("Checking the note and its destination…")

    def reset_detail(self, destination=None) -> None:
        if self.note_picker is not None:
            self.note_picker.close()
        self.clear_preview()
        row = self.rows.get(self.selected_id)
        if row is None:
            self.title.set(self.app.t("Choose a draft"))
            self.origin.set("")
            self.path_picker.configure(values=())
            kind, path = self.app.t("Create note"), ""
            self.render_text()
        else:
            self.title.set(row.title)
            kind, path = destination or self.draft_destination(row)
        self.setting_destination = True
        try:
            self.kind.set(kind)
            self.path.set(path)
        finally:
            self.setting_destination = False
        self.last_kind = self.selected_kind()
        self.choices = {self.last_kind: self.path.get()}
        self.scan_choices(row)
        if row is not None:
            preview = row.suggested_preview if row.verified and row.status == "pending" else None
            if self.review_matches(preview):
                if self.render_comparison(preview):
                    self.plan = preview
            else:
                self.render_draft(row)
        self.refresh_controls()

    def select(self, _event=None) -> None:
        current = next(iter(self.list.selection()), "")
        if current != self.selected_id:
            self.cancel_read()
            self.selected_id = current
            self.read_error = ""
            self.reset_detail()
            if self.plan and self.plan.id.startswith("guarded:"):
                self.meta.set(self.app.t(self.comparison_notice(self.plan)))
            else:
                message = self.archive_warning
                if message == ARCHIVE_WRITE_UNAVAILABLE:
                    message = "Choose a destination and review the change to enable approval."
                self.meta.set(self.app.t(message))
            self.read_archive()

    def destination_selected(self, _event) -> None:
        # A chosen vault note is still an append even when it was not a suggestion.
        self.refresh_controls()

    def destination_changed(self, *_args) -> None:
        if self.setting_destination:
            return
        row = self.rows.get(self.selected_id)
        self.cancel_read()
        self.read_error = ""
        if row and self.last_kind != self.selected_kind():
            if self.note_picker is not None:
                self.note_picker.close()
            self.choices[self.last_kind] = self.path.get()
            self.last_kind = self.selected_kind()
            existing = (row.approved_kind or row.recommendation) == "existing"
            self.setting_destination = True
            try:
                default = new_destination(row) if self.last_kind == "new" else row.path if existing else ""
                self.path.set(self.choices.get(self.last_kind, default))
            finally:
                self.setting_destination = False
            self.scan_choices(row)
        else:
            self.sync_choices(row)
        if row and self.plan is None:
            self.meta.set(self.app.t("Choose a destination and review the change to enable approval."))
        if self.plan is not None:
            self.clear_preview()
            if row is not None:
                self.render_draft(row)
            self.meta.set(self.app.t("Destination changed. Review changes again before approving."))
        self.refresh_controls()

    def selected_kind(self) -> str:
        return "new" if self.kind.get() == self.app.t("Create note") else "existing"

    def review_matches(self, plan: Preview | None) -> bool:
        return (plan is not None and plan.id == self.selected_id and plan.kind == self.selected_kind()
                and plan.path == self.path.get().strip())

    def refresh_controls(self) -> None:
        waiting = self.app.busy
        self.ai_button.configure(state="normal" if self.vault and not waiting else "disabled")
        self.archive_button.configure(state="normal" if self.vault and not waiting else "disabled")
        row = self.rows.get(self.selected_id)
        hint = self.explain_destination(row) if row is not None else self.app.t("Destination")
        if hint != self.destination_hint.get():
            self.destination_hint.set(hint)
        guarded = row is not None and row.id.startswith("guarded:")
        editable = not waiting and row is not None and row.status in ("pending", "approved")
        reviewed = self.review_matches(self.plan)
        try:
            has_destination = bool(target_path(self.path.get().strip()))
        except ReviewError:
            has_destination = False
        archive_idle = self.after_poll is None and self.read_cancel is None
        can_confirm = not guarded or (row.status == "pending" and row.verified and not self.polling
                                      and not self.transient_review_warning(self.archive_warning)
                                      and not self.read_error and bool(self.plan and self.plan.confirmation))
        for control, enable in (
            (self.refresh_button, not waiting and not self.polling and self.vault is not None),
            (self.backup_button, not waiting and not self.polling and self.read_cancel is None and self.vault is not None),
            (self.reject_button, editable and not guarded),
            (self.preview_button, editable and has_destination and archive_idle),
            (self.approve_button, editable and not self.show_current and reviewed and can_confirm),
            (self.save_button, editable and row.status == "approved" and not guarded
             and row.path == self.path.get() and row.approved_kind == self.selected_kind()),
        ):
            if control.instate(["disabled"]) == bool(enable):
                control.state(["!disabled"] if enable else ["disabled"])
        actions = (self.save_button, self.approve_button, self.preview_button)
        next_action = next((control for control in actions if control.instate(["!disabled"])), None)
        for control in actions:
            style = "Primary.TButton" if control is next_action else "Reader.TButton"
            if control.cget("style") != style:
                control.configure(style=style)
        rejected = bool(row and row.status == "rejected")
        for button in (self.reject_button, self.preview_button, self.approve_button, self.save_button):
            show = not rejected and not (guarded and button is self.save_button)
            if show != bool(button.winfo_manager()):
                button.grid() if show else button.grid_remove()
        if rejected:
            self.manage_button.grid()
            self.manage_button.configure(state="disabled" if waiting else "normal")
        else:
            self.manage_button.grid_remove()
        for picker, state in ((self.path_picker, "normal"), (self.kind_picker, "readonly")):
            target = state if editable else "disabled"
            if str(picker.cget("state")) != target:
                picker.configure(state=target)
        self.find_button.configure(state="normal" if editable else "disabled")
        if editable and self.selected_kind() == "existing":
            self.find_button.grid()
        else:
            self.find_button.grid_remove()

    @staticmethod
    def comparison_notice(plan: Preview) -> str:
        if plan.confirmation is None:
            return ARCHIVE_WRITE_UNAVAILABLE
        if plan.id.startswith("guarded:"):
            return "Approve to save this change at the next maintenance."
        return "Approve the change, then select Save."

    def render_rows(self, rows: list[Draft], warning: str) -> None:
        previous = self.rows
        by_id = {row.id: row for row in rows}
        order = dict.fromkeys((*previous, *by_id))
        updated = {key: by_id[key] for key in order if key in by_id}
        if tuple(previous) != tuple(updated) or previous != updated:
            selected = self.selected_id
            self.rows = updated
            self.selected_id = selected if selected in updated else next(iter(updated), "")
            self.list.set_items(updated, selected if selected in updated else None)
            before = previous.get(selected)
            if before != updated.get(self.selected_id):
                destination = self.kind.get(), self.path.get()
                self.cancel_read()
                self.reset_detail(destination if before is not None and selected == self.selected_id
                                  and updated[selected].status in ("pending", "approved")
                                  and destination != self.draft_destination(before) else None)
        pending = sum(row.status == "pending" for row in rows)
        approved = sum(row.status == "approved" for row in rows)
        saved = sum(row.status == "saved" for row in rows)
        rejected = sum(row.status == "rejected" for row in rows)
        self.list_badge.configure(text=str(pending))
        self.app.background.update_pending(pending)
        summary = self.app.t("{pending} to review   ·   {approved} approved   ·   {saved} saved",
                             pending=pending, approved=approved, saved=saved)
        if rejected:
            summary += "   ·   " + self.app.t("{rejected} rejected", rejected=rejected)
        self.missing.set(summary if rows else self.app.t(
            "Checking for drafts…" if self.polling else
            "Draft status unavailable." if warning else "No drafts awaiting review in this vault."))
        if warning in ("", ARCHIVE_WRITE_UNAVAILABLE) and self.plan and self.plan.id.startswith("guarded:"):
            warning = self.comparison_notice(self.plan)
        elif warning == ARCHIVE_WRITE_UNAVAILABLE and pending:
            warning = "Choose a destination and review the change to enable approval."
        elif approved and not warning and self.plan is None:
            warning = "Approved drafts are saved after verification."
        self.meta.set(self.app.t(warning))
        self.app.show_pending_count(pending)
        content, source = self.archive_holds
        if content or source:
            self.hold_status.configure(text=self.app.t(
                "Last maintenance held archive records for verification · Content {content} · Source {source}",
                content=content, source=source))
            if not self.hold_status.winfo_manager():
                self.hold_status.grid()
        elif self.hold_status.winfo_manager():
            self.hold_status.grid_remove()

    def keep_archive(self, rows: list[Draft], *, approved=None) -> list[Draft]:
        """Apply a local queue update without replacing a verified archive view."""
        archive = {key: row for key, row in self.rows.items() if key.startswith("guarded:")}
        for row in rows:
            if row.id == approved and row.id.startswith("guarded:"):
                previous = archive.get(row.id)
                if previous is not None and previous.fingerprint == row.fingerprint:
                    row = replace(row, title=previous.title, excerpt=previous.excerpt, body=previous.body)
                archive[row.id] = replace(row, verified=True)
        combined = [row for row in rows if not row.id.startswith("guarded:")] + list(archive.values())
        return sorted(combined, key=draft_order)

    def refresh(self, *, force=False, background=False) -> None:
        selected = self.app.vault
        if self.vault != selected:
            if self.ai:
                self.ai.dismiss()
            self.cancel_read()
            self.read_error = ""
            if self.poll_cancel is not None:
                self.poll_cancel.set()
            self.after_poll = None
            self.vault = selected
            self.signature = self.authority = ()
            self.retry_at = 0.0
            self.archive_warning = ""
            self.archive_holds = (0, 0)
            self.alerts = ()
            self.render_rows([], "")
        self.refresh_controls()
        if selected is None:
            self.missing.set(self.app.t("Choose a target vault to see its drafts."))
            return
        if force:
            self.scan_choices(self.rows.get(self.selected_id))
            self.cancel_read()
            self.read_error = ""
        if self.polling and not background and self.after_poll is None:
            # An earlier background snapshot may predate this visit to the screen.
            def refresh_on_entry():
                if self.app.active_view is self:
                    self.refresh(force=force)
            self.after_poll = refresh_on_entry
        if self.polling or self.app.busy or self.read_cancel is not None:
            return

        self.polling = True
        cancel = self.poll_cancel = Event()
        local_revision = self.local_revision
        self.refresh_controls()

        def snapshot():
            service = self.service(selected)
            signature = service.guarded.signature() if service.guarded else ()
            rows, warning = service.list_cached()
            holds = service.guarded.maintenance_holds() if service.guarded and not warning else (0, 0)
            return service, signature, rows, warning, holds

        def preserve_local(rows):
            if local_revision == self.local_revision:
                return rows
            # A local approval, rejection or save may have completed during either stage.
            archive = [row for row in rows if row.id.startswith("guarded:")]
            local = [row for row in self.rows.values() if not row.id.startswith("guarded:")]
            return sorted(archive + local, key=draft_order)

        def finish(rows, warning, service):
            self.polling = False
            self.poll_cancel = None
            rows = preserve_local(rows)
            self.render_rows(rows, warning)
            self.refresh_controls()
            followup, self.after_poll = self.after_poll, None
            if followup is not None:
                followup()
            if not background or not self.read_error:
                self.read_archive(warning=warning, automatic=True)
            if service is not None and self.app.desktop.sandbox is None:
                pending = tuple(row.id for row in rows if row.verified and row.status == "pending")
                bg = self.app.background
                enabled = bg.prefs["notifications"] and bg.prefs["pending"]
                ready = sys.platform != "win32" or bg.ready
                if enabled and ready and pending and pending != self.alerts:
                    safe_rows = [row for row in rows if row.verified]
                    self.poll_worker.submit(service.notify, safe_rows, lambda n: bg.notify(f"drafts:{n}"))
                self.alerts = pending if enabled and ready else ()

        def checked(result, service, signature, same_authority):
            rows, warning, verified = result
            same_archive = signature == self.signature
            if verified and same_authority:
                retained = []
                for row in rows:
                    old = self.rows.get(row.id)
                    if (not row.body and row.verified and row.status == "pending" and old is not None
                            and old.body and old.verified and row.fingerprint and all(row.fingerprint)
                            and row.fingerprint == old.fingerprint):
                        preview = old.suggested_preview if same_archive and row.path == old.path else None
                        row = replace(row, title=old.title, body=old.body, suggested_preview=preview)
                    retained.append(row)
                rows = retained
            transient = not verified and same_authority and self.transient_review_warning(warning)
            if transient:
                rows = self.keep_archive(rows)
            self.archive_warning = warning
            self.signature = signature if verified or transient else ()
            self.retry_at = 0.0 if verified else monotonic() + 60
            finish(rows, warning, service)

        def show(result):
            service, signature, rows, warning, self.archive_holds = result
            authority = GuardedReview.authority_signature(signature)
            same_authority = bool(authority and authority == self.authority and not warning)
            self.authority = authority
            retry = self.retry_at and monotonic() >= self.retry_at
            changed = signature != self.signature and not self.retry_at
            if signature and (force or changed or retry):
                visible = self.keep_archive(rows) if same_authority else rows
                self.render_rows(preserve_local(visible), "Checking for changes…")
                self.refresh_controls()
                future = self.poll_worker.submit(service.list_checked, cancel=cancel)
                wait_for(future, lambda value: checked(value, service, signature, same_authority))
            else:
                if same_authority:
                    rows = self.keep_archive(rows)
                finish(rows, warning or (self.archive_warning if signature else ""), service)

        def wait_for(future, receive):
            self.poll_timer = None
            if not future.done() or self.app.busy:
                self.poll_timer = self.root.after(16 if not self.app.busy else 40, wait_for, future, receive)
                return
            if cancel.is_set() or selected != self.app.vault:
                self.polling = False
                self.poll_cancel = None
                followup, self.after_poll = self.after_poll, None
                if followup is not None and selected == self.app.vault:
                    self.meta.set(self.archive_warning)
                    followup()
                elif selected != self.app.vault:
                    self.refresh(background=background)
                self.refresh_controls()
                return
            try:
                receive(future.result())
            except Exception:
                self.signature = self.authority = ()
                self.retry_at = monotonic() + 60
                self.archive_warning = "CM1B could not refresh drafts. Select Refresh to retry."
                self.archive_holds = (0, 0)
                finish([replace(row, verified=False, title=archive_title(row.id.removeprefix("guarded:")),
                                body="", excerpt="", suggested_preview=None)
                        if row.id.startswith("guarded:") else row for row in self.rows.values()],
                       self.archive_warning, None)

        future = self.poll_worker.submit(snapshot)
        self.poll_timer = self.root.after(16, wait_for, future, show)

    @staticmethod
    def transient_review_warning(warning: str) -> bool:
        return warning.startswith(("Guarded maintenance is running.", "Archive verification timed out."))

    def close(self) -> None:
        if self.note_picker is not None:
            self.note_picker.close()
        self.cancel_read()
        self.stop_scan()
        self.note_worker.shutdown(wait=False, cancel_futures=True)
        if self.poll_cancel is not None:
            self.poll_cancel.set()
        if self.poll_timer is not None:
            self.root.after_cancel(self.poll_timer)
        self.poll_worker.shutdown(wait=False, cancel_futures=True)

    def cancel_read(self) -> None:
        if self.read_cancel is not None:
            self.read_cancel.set()
            self.read_cancel = None
        if self.read_timer is not None:
            self.root.after_cancel(self.read_timer)
            self.read_timer = None

    def inspect(self, request, applicable, success, failure) -> None:
        """Run a cancellable read without taking the window's write-operation lock."""
        cancel = self.read_cancel = Event()
        future = self.poll_worker.submit(request, cancel)
        self.refresh_controls()

        def finish():
            self.read_timer = None
            if cancel is not self.read_cancel:
                return
            if not future.done():
                self.read_timer = self.root.after(24, finish)
                return
            self.read_cancel = None
            if applicable():
                try:
                    result = future.result()
                except ReviewError as error:
                    failure(str(error))
                except Exception:
                    failure("The draft could not be opened. Refresh to try again.")
                else:
                    success(result)
            self.refresh_controls()

        self.read_timer = self.root.after(16, finish)

    def run(self, job, show, message):
        def safe():
            try:
                return True, job()
            except ReviewError as error:
                return False, str(error)
            except Exception:
                return False, "CM1B could not complete the review action. Refresh before retrying."

        def complete(result):
            ok, value = result
            if ok:
                show(value)
            else:
                self.meta.set(self.app.t(value))
                self.app.notice_text(value, error=True)

        self.app.run(safe, complete, message, "Could not complete the review action.")

    def prioritize(self, job, applicable) -> bool:
        if self.poll_cancel is None:
            return False
        self.after_poll = lambda: job() if applicable() else None
        self.poll_cancel.set()
        self.meta.set(self.app.t("Opening the selected draft…"))
        self.refresh_controls()
        return True

    def preview(self) -> None:
        row = self.rows.get(self.selected_id)
        vault, path = self.vault, self.path.get().strip()
        if not row or not path or row.status not in ("pending", "approved") or self.app.busy:
            return
        if self.plan and self.review_matches(self.plan):
            if self.show_current:
                self.toggle_current()
                return
            if self.plan.confirmation is not None:
                return
        kind = self.selected_kind()
        guarded = row.id.startswith("guarded:")

        def applicable():
            return (vault == self.vault == self.app.vault and self.app.active_view is self
                    and row.id in self.rows
                    and row.id == self.selected_id and kind == self.selected_kind() and path == self.path.get().strip())

        if guarded and self.polling:
            self.after_poll = lambda: self.preview() if applicable() else None
            self.meta.set(self.app.t("Checking the draft before showing the change…"))
            self.refresh_controls()
            return
        if self.read_cancel is not None:
            return
        self.clear_preview()

        def failed(message):
            self.read_error = message
            if guarded and not self.transient_review_warning(message):
                item = self.rows[row.id]
                if message.startswith(("The guarded archive", "The archive setup", "The draft source changed")):
                    self.render_rows([replace(item, title=archive_title(row.id.removeprefix("guarded:")), body="",
                                              excerpt="", verified=False, suggested_preview=None)
                                      if other.id == row.id else other for other in self.rows.values()], message)
            self.meta.set(self.app.t(message))
            self.app.notice_text(message, error=True)

        def show(plan):
            if not self.review_matches(plan):
                failed("The preview did not match this draft and destination.")
                return
            item = self.rows[row.id]
            if (guarded and item.fingerprint and all(item.fingerprint) and plan.fingerprint
                    and item.fingerprint != plan.fingerprint):
                failed("The draft source changed during review. Select Refresh.")
                return
            if not self.render_comparison(plan):
                failed("The note format needs attention before it can be saved.")
                return
            self.plan = plan
            if guarded:
                self.archive_warning = self.read_error = ""
                self.rows[row.id] = replace(item, title=plan.title, body=plan.body, verified=True,
                                            fingerprint=plan.fingerprint or item.fingerprint,
                                            suggested_preview=plan)
                self.list.set_items(self.rows, self.selected_id)
            self.meta.set(self.app.t(self.comparison_notice(plan)))
            self.app.notice_text("")

        self.meta.set(self.app.t("Checking the destination and approval. This can take a few minutes." if guarded
                                 else "Checking the draft before showing the change…"))
        self.inspect(lambda cancel: self.service(vault).preview(row.id, kind, path, cancel=cancel),
                     applicable, show, failed)

    def read_archive(self, *, warning="", automatic=False) -> None:
        row, vault = self.rows.get(self.selected_id), self.vault
        if (row is None or not row.id.startswith("guarded:") or row.status == "saved" or self.app.busy
                or self.app.active_view is not self or self.read_cancel is not None
                or self.review_matches(self.plan)
                or row.verified and row.body or self.read_error):
            return
        if (automatic and not row.verified and warning.startswith((
                "The guarded archive refused review.", "The archive setup changed after verification.",
                "Guarded maintenance is running."))):
            self.read_error = warning
            self.render_draft(row)
            return
        if self.polling:
            # An explicit first selection can recover an old provider's slow list.
            # A refresh of an already verified list continues its shared check.
            if not automatic and not self.signature:
                self.prioritize(self.read_archive, lambda: self.selected_id == row.id)
            return
        self.render_draft(row)

        def applicable():
            return (self.app.active_view is self and vault == self.vault == self.app.vault
                    and self.selected_id == row.id and self.rows.get(row.id) == row)

        def show(opened):
            if opened.id != row.id or not opened.verified or not opened.body:
                failed("The verified draft did not match the selected item. Refresh to try again.")
                return
            self.render_rows([opened if other.id == row.id else other for other in self.rows.values()], "")

        def failed(message):
            self.read_error = message
            closed = replace(row, title=archive_title(row.id.removeprefix("guarded:")), body="", excerpt="",
                             verified=False, recommendation="", suggested_preview=None)
            self.render_rows([closed if other.id == row.id else other for other in self.rows.values()], message)
            self.render_draft(closed)

        self.inspect(lambda cancel: self.service(vault).open_archive(row, cancel=cancel), applicable, show, failed)

    def scroll_to_addition(self, _event=None):
        # The banner may shrink the reader after Tk lays out the comparison.
        if self.body.tag_ranges("new"):
            self.body.yview("new.first")

    def render_comparison(self, plan: Preview) -> bool:
        t = self.app.t
        try:
            document, addition = resulting_note(plan)
        except ValueError:
            self.clear_preview()
            self.render_text((t("Proposed note text"), plan.body, ""),
                             ("", t("The note format needs attention before it can be saved."), "context"))
            return False

        self.title.set(plan.title)
        row = self.rows[plan.id]
        status = "Current note" if self.show_current else "Verified preview" if plan.confirmation else "Read-only preview"
        self.origin.set(f"{self.upper(row.origin)}  ·  {self.upper(status)}")
        existing = plan.kind == "existing"
        if existing:
            self.current_button.grid()
        if self.show_current:
            self.banner.grid_remove()
            self.raw_button.grid_remove()
            self.fit_preview()
            self.render_text(("", plan.current or t("Empty note"), "raw"))
            return True

        self.raw_button.grid()
        self.banner_action.configure(text=self.upper("Append to note" if existing else "Create note"))
        self.banner_path.configure(text=plan.path)
        summary = ("Create a new note at this location." if not existing else
                   "This addition is already present." if addition is None else
                   "Append the highlighted text at the end.")
        self.banner_summary.configure(text=t(summary))
        self.banner.grid()
        self.fit_preview()
        if self.raw:
            self.render_text(("", document, "raw"))
            return True

        # Split the writer's exact Markdown before hiding any frontmatter or
        # review receipts. The plan and revision used for approval stay intact.
        from payload.mcp.vault_ops import _split_frontmatter
        _, content, _ = _split_frontmatter(document)
        if existing and addition is not None:
            start = addition - (len(document) - len(content))
            context = content[:start].strip("\n")
            sections = [("", context, "context")] if context else []
            self.render_text(*sections, (t("+ New addition"), content[start:], "addition"))
            self.scroll_to_addition()
        else:
            self.render_text(("", content.lstrip("\n"), "context" if existing else ""))
        return True

    def toggle_raw(self) -> None:
        if not self.show_current and self.review_matches(self.plan):
            self.raw = not self.raw
            self.render_comparison(self.plan)
            self.refresh_controls()

    def toggle_current(self) -> None:
        if self.review_matches(self.plan) and self.plan.kind == "existing":
            self.show_current = not self.show_current
            self.render_comparison(self.plan)
            self.refresh_controls()

    def reject(self) -> None:
        row = self.rows.get(self.selected_id)
        if (not row or row.status not in ("pending", "approved") or row.id.startswith("guarded:")
                or self.app.busy):
            return
        self.cancel_read()
        vault = self.vault

        def job():
            service = self.service(vault)
            service.reject(row.id)
            return service.list_cached(last_maintenance=False)

        def show(result):
            rows, warning = result
            self.local_revision += 1
            self.render_rows(self.keep_archive(rows), warning or self.archive_warning)
            self.app.notice_text("Draft rejected.")

        self.run(job, show, "Rejecting draft…")

    def approve(self) -> None:
        plan = self.plan
        row = self.rows.get(self.selected_id)
        if (plan is None or row is None or row.status not in ("pending", "approved") or self.app.busy
                or self.show_current or not self.review_matches(plan) or not self.approve_button.instate(["!disabled"])):
            return
        vault = self.vault

        def job():
            service = self.service(vault)
            service.approve(plan)
            return service.list_cached(last_maintenance=False)

        def show(result):
            rows, warning = result
            if not plan.id.startswith("guarded:"):
                self.local_revision += 1
            self.render_rows(self.keep_archive(rows, approved=plan.id), warning or self.archive_warning)
            self.app.notice_text("Approved. Waiting for guarded maintenance." if plan.id.startswith("guarded:")
                                 else "Approved. Select Save to write the note.")

        self.run(job, show, "Recording your approval…")

    def save(self) -> None:
        row = self.rows.get(self.selected_id)
        if not row or row.status != "approved" or row.id.startswith("guarded:") or self.app.busy:
            return
        vault = self.vault

        def job():
            service = self.service(vault)
            warning = service.save(row.id)
            return service.list_cached(last_maintenance=False), warning

        def show(result):
            (rows, warning), bookkeeping = result
            self.local_revision += 1
            self.render_rows(self.keep_archive(rows), warning or self.archive_warning)
            self.app.notice_text("Note saved. Review the bookkeeping warning." if bookkeeping else "Note saved and verified.",
                                 error=bookkeeping)

        self.run(job, show, "Saving to the selected vault…")

    def backup(self) -> None:
        if self.app.busy or self.polling or self.read_cancel is not None or self.vault is None:
            return
        vault = self.vault
        self.run(lambda: self.service(vault).backup(),
                 lambda _: self.app.notice_text("Local draft backup created and verified."),
                 "Verifying the local draft backup…")
