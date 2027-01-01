"""A vault-scoped project view, activity receipts, local checks and optional shortcuts."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from .. import shortcuts
from payload.mcp import knowledge_schema
from payload.mcp.playbooks import SHORTCUTS
from .appearance import round_panel
from . import memory
from .window import ASH, BRIGHT, CARD, CLAY, COPPER, GRAPHITE, INK, MUTED, PAPER, RAIL, RULE, SELECTED


LABELS = {
    "cm1b-recall": "Find a decision",
    "cm1b-resume": "Continue my project",
    "cm1b-correct": "Correct a note",
    "cm1b-challenge": "Check a proposal",
    "cm1b-synthesize": "Summarize notes",
    "cm1b-review": "Review the project",
}
REQUESTS = {
    "cm1b-recall": "Find my current decision and show the source. Ask which subject I mean.",
    "cm1b-resume": "Summarize my project’s current decisions and the next recorded step.",
    "cm1b-correct": "Ask what was wrong. Show the exact change and wait for my approval before writing.",
    "cm1b-challenge": "Ask for my proposal. Compare it with previous decisions and show the strongest objection.",
    "cm1b-synthesize": "Ask which notes to summarize. Cite the sources and flag disagreements without editing.",
    "cm1b-review": "Check the project for stale decisions and missing evidence. Make no changes.",
}
_OPERATIONS = {
    "search": "Search", "read_note": "Read note", "project_context": "Project context",
    "prepare_write": "Check destination", "save_note": "Save note", "capture": "Capture",
    "update_note": "Update note", "replace_text": "Edit text", "move_note": "Move note",
    "validate_note": "Validate note", "backlinks": "Backlinks", "vault_health": "Vault health",
    "get_skill": "Get recipe", "list_skills": "List recipes", "undo_operation": "Undo",
}
_RESULTS = {
    "returned": "Result returned", "failed": "Could not complete", "empty": "No matches",
    "bound": "Project found", "short": "Shortened brief", "unbound": "No project assigned",
    "invalid": "Check the project binding", "queued": "Draft awaiting review",
    "review": "Needs review · queue not confirmed", "duplicate": "Already recorded",
    "skipped": "Skipped", "written": "Saved", "unchanged": "No change",
    "unverified": "Check the note before retrying",
}


class MemoryPanel(tk.Frame):
    def __init__(self, app):
        super().__init__(app.memory, background=PAPER)
        self.app, self.t, self.px = app, app.t, app.px
        self.vault = app.vault
        self.state_dir = app.desktop.state_dir
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        bar = tk.Frame(self, background=PAPER)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, self.px(14)))
        bar.columnconfigure(0, weight=1)
        self.label(bar, "Memory", size=22, display=True).grid(row=0, column=0, sticky="w")
        self.tabs = []
        for i, title in enumerate(("Projects", "Activity", "Find note", "Shortcuts")):
            button = self.button(bar, title, lambda n=i: self.select_tab(n))
            button.grid(row=0, column=i + 1, padx=(0, self.px(5)))
            self.tabs.append(button)
        self.body = None
        self.tab = None
        self.projects = []
        self.watch_job = None

    def label(self, parent, text, **kwargs):
        widget = self.app.label(parent, background=PAPER, **kwargs)
        widget.configure(text=self.t(text))
        return widget

    def button(self, parent, title, command, primary=False):
        return ttk.Button(parent, text=self.t(title), command=command,
                          style="PaperPrimary.TButton" if primary else "Quiet.TButton")

    def destroy(self):
        if self.watch_job:
            self.after_cancel(self.watch_job)
        super().destroy()

    def select_tab(self, index, *, force=False):
        if self.app.busy or (index == self.tab and not force):
            return
        if self.watch_job:
            self.after_cancel(self.watch_job)
            self.watch_job = None
        self.tab = index
        for i, button in enumerate(self.tabs):
            button.configure(style="PaperPrimary.TButton" if i == index else "Quiet.TButton")
        if self.body:
            self.body.destroy()
        self.body = tk.Frame(self, background=PAPER)
        self.body.grid(row=1, column=0, sticky="nsew")
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(2, weight=1)
        self.top = tk.Frame(self.body, background=PAPER)
        self.top.grid(row=0, column=0, sticky="ew")
        self.top.columnconfigure(0, weight=1)
        self.info = self.label(self.body, "", color=MUTED)
        self.info.grid(row=1, column=0, sticky="ew", pady=self.px(10))
        self.info.bind("<Configure>", lambda e: self.app.wrap(self.info, e.width))
        self.bottom = tk.Frame(self.body, background=PAPER)
        self.bottom.grid(row=3, column=0, sticky="ew", pady=(self.px(10), 0))
        self.bottom.columnconfigure(0, weight=1)
        self.message = self.label(self.bottom, "", color=CLAY, size=9)
        self.message.grid(row=0, column=0, sticky="ew")
        self.message.bind("<Configure>", lambda e: self.app.wrap(self.message, e.width))
        (self.overview, self.activity, self.find_notes, self.shortcuts)[index]()

    def load(self, work, done):
        if self.app.busy:
            return
        body = self.body
        def guarded():
            try:
                return True, work()
            except memory.MemoryErrorMessage as exc:
                return False, str(exc)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                return False, "Could not complete this action."

        def apply(outcome):
            if self.app.memory_panel is not self or self.app.vault != self.vault or self.body is not body:
                return
            self.app.notice_text("")
            ok, value = outcome
            if ok:
                done(value)
            else:
                if self.tab in (0, 1):
                    self.picker.configure(state="readonly")
                self.app.notice_text(self.t(value), error=True)

        self.app.run(guarded, apply, "Reading local data…", "Could not complete this action.")

    def picker_box(self, command):
        self.picker = ttk.Combobox(self.top, width=1, state="disabled", style="Vault.TCombobox",
                                   font=self.app.face(10))
        self.picker.grid(row=0, column=0, sticky="ew", padx=(0, self.px(7)))
        self.picker.bind("<<ComboboxSelected>>", lambda _: command())

    def card(self, parent, column, title, dark=False):
        bg = GRAPHITE if dark else CARD
        box = tk.Frame(parent, bg=bg, padx=self.px(17), pady=self.px(16))
        box.grid(row=0, column=column, sticky="nsew", padx=(self.px(12) if column else 0, 0))
        box.grid_propagate(False)
        round_panel(box, self.px(14), PAPER)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)
        tk.Label(box, bg=bg, fg=COPPER if dark else CLAY, text=self.t(title),
                 font=self.app.face(10, bold=True), anchor="w").grid(row=0, column=0, sticky="ew")
        text = tk.Text(box, width=1, height=2, wrap="word", bg=bg, relief="flat", borderwidth=0,
                       highlightthickness=0, fg=BRIGHT if dark else INK, font=self.app.face(11),
                       selectbackground=CLAY, selectforeground=BRIGHT, spacing3=self.px(5), state="disabled")
        text.grid(row=1, column=0, sticky="nsew", pady=(self.px(10), 0))
        scrollbar = ttk.Scrollbar(box, style="Apps.Vertical.TScrollbar", command=text.yview)
        scrollbar.grid(row=1, column=1, sticky="ns", padx=(self.px(4), 0), pady=(self.px(10), 0))
        def scroll(first, last):
            scrollbar.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                scrollbar.grid_remove()
            else:
                scrollbar.grid()
        text.configure(yscrollcommand=scroll)
        text.tag_configure("title", font=self.app.face(14, bold=True), spacing3=self.px(7))
        text.tag_configure("path", font=self.app.face(9), foreground=ASH if dark else MUTED,
                           spacing3=self.px(12))
        return text

    def columns(self):
        pair = tk.Frame(self.body, bg=PAPER)
        pair.grid(row=2, column=0, sticky="nsew")
        pair.rowconfigure(0, weight=1)
        for i in (0, 1):
            pair.columnconfigure(i, weight=1, uniform="pair")
        return pair

    @staticmethod
    def write(widget, title, text, items=()):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        if title:
            widget.insert("end", title + "\n", "title")
        if text:
            widget.insert("end", text + "\n")
        for path, claim in items:
            if claim:
                widget.insert("end", claim + "\n")
            widget.insert("end", path + "\n", "path")
        widget.configure(state="disabled")
        widget.yview_moveto(0)

    def library(self, title):
        pair = self.columns()
        self.listing = self.card(pair, 0, title)
        self.reader = self.card(pair, 1, "Note reader", dark=True)
        self.entries = []
        self.listing.configure(cursor="arrow", takefocus=True)
        self.listing.tag_configure("group", foreground=CLAY, font=self.app.face(10, bold=True),
                                   spacing1=self.px(8), spacing3=self.px(4))
        self.listing.tag_configure("item", font=self.app.face(11, bold=True), spacing1=self.px(4))
        self.listing.tag_configure("detail", foreground=MUTED, font=self.app.face(10), spacing3=self.px(11))
        self.listing.tag_configure("chosen", background=SELECTED)
        self.listing.tag_configure("match", foreground=CLAY, underline=True)
        self.reader.tag_configure("match", background=CLAY, foreground=BRIGHT)
        for key, step in (("<Down>", 1), ("<Up>", -1)):
            self.listing.bind(key, lambda _, n=step: self.open_note(self.current + n))
        self.previous = self.button(self.bottom, "Previous page", lambda: self.open_note(self.current, self.offset - memory.PAGE_SIZE))
        self.more = self.button(self.bottom, "Next page", lambda: self.open_note(self.current, self.next_offset))
        self.previous.grid(row=0, column=1, padx=self.px(6))
        self.more.grid(row=0, column=2)
        self.clear_reader()

    def clear_reader(self):
        for tag in self.listing.tag_names():
            if tag.startswith("row_"):
                self.listing.tag_delete(tag)
        self.current = -1
        self.offset = self.next_offset = 0
        self.entries = []
        self.previous.grid_remove()
        self.more.grid_remove()
        self.write(self.listing, "", "")
        self.write(self.reader, "", "")
        self.message.configure(text="")

    def highlight(self, widget, terms, start="1.0"):
        for term in terms:
            pos = start
            for _ in range(40):
                pos = widget.search(term, pos, stopindex="end", nocase=True, exact=True)
                if not pos:
                    break
                end = f"{pos}+{len(term)}c"
                widget.tag_add("match", pos, end)
                pos = end

    def show_entries(self, rows, terms=()):
        self.clear_reader()
        self.entries = rows
        self.terms = terms
        listing = self.listing
        listing.configure(state="normal")
        last = None
        counts = Counter(row.group for row in rows)
        for i, row in enumerate(rows):
            if row.group and last != row.group:
                last = row.group
                listing.insert("end", self.t(last) + "  ·  " + str(counts[last]) + "\n", "group")
            tag = f"row_{i}"
            listing.insert("end", row.title + "\n", (tag, "item"))
            detail = row.detail or (row.path if row.group else self.t("Title or related match · open to verify"))
            listing.insert("end", detail + "\n", (tag, "detail"))
            listing.tag_bind(tag, "<Button-1>", lambda _, index=i: self.open_note(index))
            listing.tag_bind(tag, "<Enter>", lambda _: listing.configure(cursor="hand2"))
            listing.tag_bind(tag, "<Leave>", lambda _: listing.configure(cursor="arrow"))
        listing.configure(state="disabled")
        self.highlight(listing, terms)
        if rows:
            self.open_note(0)

    def open_note(self, index, offset=None):
        if self.app.busy or index < 0 or index >= len(self.entries):
            return "break"
        entry = self.entries[index]
        rev = self.rev if offset is not None and index == self.current else entry.revision
        offset = entry.offset if offset is None else max(offset, 0)
        self.current = index
        marks = self.listing.tag_ranges(f"row_{index}")
        self.listing.tag_remove("chosen", "1.0", "end")
        self.listing.tag_add("chosen", marks[0], marks[-1])
        self.listing.see(marks[0])
        self.previous.grid_remove()
        self.more.grid_remove()
        self.message.configure(text="")
        self.write(self.reader, "", "")
        def ready(note):
            self.rev = note["rev"]
            self.offset = note["offset"]
            self.next_offset = note["next_offset"]
            if self.offset:
                self.previous.grid()
            if self.next_offset is not None:
                self.more.grid()
            text = note["content"]
            if not self.offset:
                text = knowledge_schema.split_frontmatter(text)[1]
            reader = self.reader
            reader.configure(state="normal")
            reader.insert("end", entry.title + "\n", "title")
            reader.insert("end", entry.path + "\n", "path")
            start = reader.index("end-1c")
            for line in text.splitlines(keepends=True):
                if line.startswith(("# ", "## ", "### ")):
                    reader.insert("end", line.lstrip("# "), "title")
                else:
                    reader.insert("end", line)
            self.highlight(reader, self.terms, start)
            reader.configure(state="disabled")
            reader.yview_moveto(0)
            if entry.line:
                raw = note["content"].splitlines()
                if not offset and entry.line <= len(raw):
                    pos = reader.search(raw[entry.line - 1].strip(), start, exact=True, stopindex="end")
                    if pos:
                        reader.see(pos)
                        if self.tab == 0:
                            reader.tag_add("match", pos, f"{pos} lineend")
                elif reader.tag_ranges("match"):
                    reader.see(reader.tag_ranges("match")[0])
            self.message.configure(text=self.t("Read only · {n} of {total} characters",
                                               n=offset + len(note["content"]), total=note["total_chars"]))
        self.load(lambda: memory.read_page(self.vault, entry.path, offset, rev), ready)
        return "break"

    def overview(self):
        self.picker_box(self.refresh_project)
        self.button(self.top, "Refresh", lambda: self.select_tab(0, force=True)).grid(row=0, column=1)
        self.review = self.button(self.top, "Review", self.review_notes, True)
        self.review.grid(row=0, column=2, padx=(self.px(6), 0))
        self.review.configure(state="disabled")
        self.library("Notes")
        self.projects = []
        self.reviewing = False

        def ready(data):
            self.projects, self.nested, self.findings = data
            self.review.configure(text=self.t("Review ({n})", n=len(self.findings)),
                                  state="normal" if self.findings else "disabled")
            if not self.projects:
                self.write(self.listing, self.t("No active projects in this vault."),
                           self.t("You can still search notes and see activity."))
                if self.findings:
                    self.review_notes()
                return
            labels = [p["title"] for p in self.projects]
            self.picker.configure(values=[p["path"] if labels.count(p["title"]) > 1 else p["title"]
                                          for p in self.projects], state="readonly")
            self.picker.current(next((i for i, row in enumerate(self.projects)
                                      if row["path"] == self.app.memory_project), 0))
            self.refresh_project()

        self.load(lambda: memory.catalog(self.vault, self.state_dir), ready)

    def review_notes(self):
        if self.app.busy:
            return
        if self.reviewing:
            self.refresh_project()
            return
        self.reviewing = True
        self.picker.configure(state="disabled")
        self.review.configure(text=self.t("Back to project"), state="normal" if self.projects else "disabled")
        self.info.configure(text=self.t("Across the vault · check the sources. Only dated, unambiguous changes can be proposed in Wiki Gardener."))
        rows = []
        for row in self.findings:
            if row.kind == "linked":
                detail = self.t("This note says {old}. A related note mentions {version}. Verify the current version.",
                                version=row.evidence, old=row.old)
            else:
                detail = row.old + "\n" + row.evidence
            rows.append(memory.Entry(row.path, Path(row.path).stem, "Check source", detail, row.line))
            for line in row.also_check:
                detail = self.t("Also check {version} on line {line}. Keep historical dates intact.",
                                version=row.old, line=line)
                rows.append(memory.Entry(row.path, Path(row.path).stem, "Check source", detail, line))
            if row.source:
                rows.append(memory.Entry(row.source, Path(row.source).stem, "Related notes", row.source))
        self.show_entries(rows)

    def refresh_project(self):
        if self.app.busy or self.picker.current() < 0:
            return
        self.reviewing = False
        self.review.configure(text=self.t("Review ({n})", n=len(self.findings)))
        self.picker.configure(state="disabled")
        self.clear_reader()
        path = self.projects[self.picker.current()]["path"]
        self.app.memory_project = path
        def ready(rows):
            self.picker.configure(state="readonly")
            paths = {entry.path for entry in rows}
            issues = any(row.path in paths for row in self.findings)
            if any(row.group == "Project link to review" for row in rows):
                hint = self.t("Some notes mention this project. Review their project links in Wiki Gardener.")
            elif issues:
                hint = self.t("This project has information to check. Choose Review to compare sources.")
            else:
                hint = self.t("Select a note to read it here. Review covers the entire vault.")
            self.info.configure(text=hint)
            self.show_entries(rows)
        self.load(lambda: memory.project_entries(self.vault, path, self.nested.get(path, ())), ready)

    def shortcuts(self):
        self.clients = [c for c, _ in self.app.rows.values() if c.installed]
        self.picker_box(self.show_command)
        self.picker.configure(values=[self.t("Any assistant")] + [c.name for c in self.clients], state="readonly")
        self.picker.current(0)
        self.install = self.button(self.top, "Set up shortcuts", lambda: self.options("shortcuts"))
        self.install.grid(row=0, column=1)
        columns = self.columns()
        tasks = tk.Frame(columns, bg=CARD, padx=self.px(10), pady=self.px(10))
        tasks.grid(row=0, column=0, sticky="nsew")
        tasks.columnconfigure(0, weight=1)
        round_panel(tasks, self.px(14), PAPER)
        self.buttons = {}
        for i, name in enumerate(SHORTCUTS):
            tasks.rowconfigure(i, weight=1)
            btn = self.button(tasks, LABELS[name], lambda key=name: self.show_command(key))
            btn.grid(row=i, column=0, sticky="ew", padx=self.px(5), pady=self.px(1))
            self.buttons[name] = btn
        self.preview = self.card(columns, 1, "How to use it", dark=True)
        self.back = self.button(self.bottom, "Cancel", self.show_command)
        self.action = self.button(self.bottom, "Copy request", self.copy_command, True)
        self.action.grid(row=0, column=2)
        self.command = "cm1b-resume"
        self.show_command()

    def show_command(self, name=None):
        if name:
            self.command = name
        index = self.picker.current()
        self.client = self.clients[index - 1] if index > 0 else None
        kind = self.client.kind if self.client else ""
        self.info.configure(text=self.t("Copy a request into your assistant. Installing shortcuts is optional."))
        for key, button in self.buttons.items():
            button.configure(style="Update.TButton" if key == self.command else "CardQuiet.TButton")
        if kind in shortcuts.SUPPORTED:
            self.install.grid()
        else:
            self.install.grid_remove()
        self.back.grid_remove()
        self.action.configure(text=self.t("Copy request"), command=self.copy_command)
        title = (shortcuts.invocation(kind, self.command) if kind in shortcuts.SUPPORTED else
                 self.t(LABELS[self.command]))
        self.request = self.t(REQUESTS[self.command]) + "\n\n" + self.t(
            "Use the CM1B guide {name} via obsidian_get_skill. If unavailable, ask before proceeding.",
            name=self.command)
        self.write(self.preview, title, self.request)
        self.message.configure(text=self.t("Only the request is copied. No notes are included."))

    def copy_command(self):
        self.clipboard_clear()
        self.clipboard_append(self.request)
        self.message.configure(text=self.t("Copied. Paste into the assistant you choose."))

    def options(self, option):
        client = self.client
        def ready(change):
            if client != self.client:
                return
            path, remove = change[:2]
            label = "Remove shortcuts" if remove else "Install six shortcuts"
            detail = ("Remove only the six unchanged CM1B shortcuts." if remove else
                      "Add six optional shortcuts for this app. No notes or conversations are copied.")
            self.info.configure(text=self.t("Review the change before applying it."))
            self.write(self.preview, self.t(label), self.t(detail), [(path, "")])
            self.message.configure(text=client.name)
            self.back.grid(row=0, column=1, padx=self.px(6))
            def saved(_):
                self.show_command()
                self.message.configure(text=self.t("Settings saved. Start a new session when ready."))
            def apply():
                self.load(lambda: memory.change_options(self.app.desktop, client, self.vault, option,
                                                        confirm=change), saved)
            self.action.configure(text=self.t(label), command=apply)
        self.load(lambda: memory.change_options(self.app.desktop, client, self.vault, option), ready)

    def table(self, columns):
        frame = tk.Frame(self.body, background=PAPER, highlightbackground=RULE, highlightthickness=1)
        frame.grid(row=2, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        heading = tk.Frame(frame, background=RAIL)
        heading.grid(row=0, column=0, columnspan=2, sticky="ew")
        tree = self.tree = ttk.Treeview(frame, columns=[name for name, _ in columns], show="",
                                        height=2, style="Memory.Treeview", selectmode="browse")
        self.headings = {}
        for i, (name, weight) in enumerate(columns):
            tree.column(name, width=1, minwidth=1, stretch=False, anchor="w")
            heading.columnconfigure(i, weight=weight, uniform="col")
            label = tk.Label(heading, text=self.t(name), background=RAIL, foreground=INK, anchor="w",
                             width=1, font=self.app.face(9, bold=True), padx=self.px(9), pady=self.px(9))
            label.grid(row=0, column=i, sticky="ew")
            self.headings[name] = label
        total = sum(width for name, width in columns)
        def fit(event):
            for name, weight in columns:
                tree.column(name, width=max(1, event.width * weight // total))
        tree.bind("<Configure>", fit)
        tree.grid(row=1, column=0, sticky="nsew", padx=self.px(7))
        scroll = ttk.Scrollbar(frame, style="Apps.Vertical.TScrollbar", command=tree.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        tree.configure(yscrollcommand=scroll.set)
        self.empty = tk.Label(self.body, bg=CARD, fg=MUTED, font=self.app.face(12, bold=True),
                              justify="center", wraplength=self.px(420))
        tree.bind("<<TreeviewSelect>>", self.row_selected)

    def row_selected(self, _event):
        if self.tab != 1 or _event.widget is not self.tree:
            return
        selected = self.tree.selection()
        if not selected:
            return
        if self.confirm:
            return
        status = self.outcomes.get(selected[0])
        help_text = {
            "unbound": "Choose the workspace and project in Settings if you want to link them.",
            "invalid": "Review the workspace binding in Settings before using this project.",
            "empty": "Search in Find note to see the matching lines.",
            "queued": "Open Pending Notes to review this draft. It has not been saved yet.",
            "short": "Only part of the project was returned. Open Projects for all linked notes.",
            "failed": "Test the connection. Before repeating a write, check the note.",
        }.get(status)
        if help_text:
            self.message.configure(text=self.t(help_text))
            return
        values = self.tree.item(selected[0], "values")
        self.message.configure(text=" · ".join(values))

    def placeholder(self, text):
        self.empty.configure(text=self.t(text))
        self.empty.grid(row=2, column=0, sticky="nsew")
        self.empty.lift()

    def activity(self):
        self.picker_box(self.refresh_history)
        self.reload = self.button(self.top, "Refresh", self.refresh_history)
        self.reload.grid(row=0, column=1)
        self.table([("Local time", 120), ("Version", 66), ("Action", 128), ("Outcome", 230)])
        self.toggle = self.button(self.bottom, "Enable history", self.toggle_history, True)
        self.toggle.grid(row=0, column=1, padx=(self.px(8), 0))
        self.toggle.configure(state="disabled")
        self.info.configure(text=self.t("Keep the last 30 tool results for one connection on this device. "
                                        "Only time, version, action, outcome and counts are stored."))
        self.profile_keys = []
        clients = [client for client, _ in self.app.rows.values()]
        self.outcomes = {}
        self.cancel = self.button(self.bottom, "Cancel", self.refresh_history)
        selected = self.app.selected()
        if selected:
            clients.sort(key=lambda c: c != selected[1])

        def ready(profiles):
            self.profile_keys = list(profiles)
            if not profiles:
                self.placeholder("No tracked connection for this vault.")
                self.message.configure(text=self.t("Connect an app or refresh its settings in Integrations."))
                return
            self.picker.configure(values=list(profiles.values()), state="readonly")
            self.picker.current(0)
            self.refresh_history()
        self.load(lambda: memory.profiles(clients, self.vault), ready)

    def toggle_history(self):
        if self.app.busy:
            return
        if self.enabled and not self.confirm:
            self.confirm = True
            self.message.configure(text=self.t("This deletes only this connection’s history. Your notes stay unchanged."))
            self.toggle.configure(text=self.t("Confirm removal"))
            self.cancel.grid(row=0, column=2, padx=(self.px(6), 0))
            return
        self.refresh_history(not self.enabled)

    def refresh_history(self, enabled=None):
        if self.app.busy or not self.profile_keys or self.picker.current() < 0:
            return
        if self.watch_job:
            self.after_cancel(self.watch_job)
            self.watch_job = None
        self.confirm = False
        self.cancel.grid_remove()
        self.outcomes.clear()
        self.tree.delete(*self.tree.get_children())
        self.message.configure(text="")
        self.empty.grid_remove()
        self.picker.configure(state="disabled")
        self.toggle.configure(state="disabled")
        key = self.profile_keys[self.picker.current()]

        def ready(rows):
            self.enabled = rows is not None
            self.picker.configure(state="readonly")
            self.toggle.configure(text=self.t("Turn off and clear" if self.enabled else "Enable history"),
                                  state="normal", style="Quiet.TButton" if self.enabled else "PaperPrimary.TButton")
            self.message.configure(text=self.t("Activity shows tool responses, not what the assistant used.")
                                   if self.enabled else self.t("Enable history to see new requests."))
            if not rows:
                self.placeholder("No calls observed yet." if self.enabled else "Activity history is off.")
            self.tree.tag_configure("issue", foreground=CLAY, background=SELECTED)
            for row in rows or ():
                stamp = datetime.fromisoformat(row["at"]).astimezone().strftime("%d.%m · %H:%M")
                status = self.t(_RESULTS[row["status"]])
                if row["size"]:
                    status += " · " + self.t("{n} results" if row["tool"] == "search" else "{n} characters", n=row["size"])
                item = self.tree.insert("", "end", values=(stamp, row["version"], self.t(_OPERATIONS[row["tool"]]), status))
                self.outcomes[item] = row["status"]
                if row["status"] in {"failed", "invalid", "unverified", "unbound"}:
                    self.tree.item(item, tags=("issue",))
            if self.enabled:
                self.watch_job = self.after(3000, self.watch, key, rows)
        self.load(lambda: memory.history(self.vault, self.state_dir, key, enabled), ready)

    def watch(self, key, rows):
        # A bounded private journal, only while this tab is visible. No vault scan.
        self.watch_job = None
        if self.tab != 1 or not self.enabled:
            return
        if not self.confirm and not self.app.busy and self.winfo_viewable():
            try:
                if memory.history(self.vault, self.state_dir, key) != rows:
                    self.refresh_history()
                    return
            except (OSError, RuntimeError, ValueError, TypeError):
                self.message.configure(text=self.t("Could not read activity. Try refreshing."))
                return
        self.watch_job = self.after(3000, self.watch, key, rows)

    def find_notes(self):
        self.question = ttk.Entry(self.top, style="Backup.TEntry", width=1, font=self.app.face(10))
        self.question.grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        self.question.bind("<Return>", lambda _: self.search())
        self.find = self.button(self.top, "Search notes", self.search, True)
        self.find.grid(row=0, column=1)
        self.semantic = self.button(self.top, "Try semantic search", lambda: self.search(self.provider))
        self.library("Matching notes")
        self.write(self.listing, self.t("Find a note"), self.t("Type a few words, for example “backup time”, then press Enter."))
        self.info.configure(text=self.t("Keyword search stays on this device."))
        self.question.focus_set()
        def ready(provider):
            self.provider = provider
            if provider:
                self.semantic.grid(row=0, column=2, padx=(self.px(6), 0))
                self.info.configure(text=self.t("Only semantic search sends the question to {provider}. Keyword search stays local.",
                                                provider=provider[0]))
        self.load(lambda: memory.semantic_option(self.vault, self.state_dir), ready)

    def search(self, provider=None):
        query = self.question.get().strip()
        if self.app.busy:
            return
        self.clear_reader()
        if not query:
            self.message.configure(text=self.t("Enter your question first."))
            self.question.focus_set()
            return
        def ready(rows):
            if self.question.get().strip() != query:
                return
            if not rows:
                self.write(self.listing, self.t("No matches"), self.t("Try a shorter phrase or a different spelling."))
                return
            self.show_entries(rows, [word for word in query.split() if len(word) > 1][:10])
        self.load(lambda: memory.search_notes(self.vault, self.state_dir, query, provider=provider), ready)
