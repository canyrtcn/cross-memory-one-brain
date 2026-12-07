"""Pending Notes screen in the CM1B desktop workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from payload.scripts.osb_platform import hermes_home
from payload.scripts.review_queue import ReviewError
from ..review import Draft, Preview, Review
from .appearance import round_panel
from .window import ASH, BRIGHT, COPPER, DARK_LINE, GRAPHITE, MUTED, OBSIDIAN, PAPER


class ReviewPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app, self.root = app, app.root
        self.poll_worker = ThreadPoolExecutor(max_workers=1)
        self.polling = False
        self.poll_timer = None
        self.rows: dict[str, Draft] = {}
        self.plan: Preview | None = None
        self.selected_id = ""
        self.vault: Path | None = None
        self.stacked: bool | None = None
        self.signature = ()
        self.alerts = ()
        self.missing = tk.StringVar(value="Choose a target vault to see its drafts.")
        self.title = tk.StringVar(value="Choose a draft")
        self.origin = tk.StringVar()
        self.path = tk.StringVar()
        self.kind = tk.StringVar(value="Create note")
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
        app.label(heading, variable=self.missing, size=11, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(app.px(5), 0))
        hint = app.label(self, variable=self.meta, color=MUTED, background=PAPER, size=9)
        hint.grid(row=3, column=0, sticky="ew", pady=(app.px(5), 0))
        hint.bind("<Configure>", lambda event: app.wrap(hint, event.width))

        self.panes = tk.Frame(self, background=PAPER)
        self.panes.grid(row=2, column=0, sticky="nsew")
        self.panes.bind("<Configure>", self.layout)
        self.inbox = tk.Frame(self.panes, background=PAPER)
        self.inbox.columnconfigure(0, weight=1)
        self.inbox.columnconfigure(1, minsize=app.px(9))
        self.inbox.rowconfigure(1, weight=1)
        app.label(self.inbox, "Drafts", size=12, bold=True, background=PAPER).grid(
            row=0, column=0, sticky="w", padx=app.px(8), pady=(app.px(7), app.px(10)))
        self.list = ttk.Treeview(self.inbox, columns=("status",), show="tree", height=3,
                                 style="Review.Treeview", selectmode="browse")
        self.list.column("#0", width=app.px(165), minwidth=app.px(86))
        self.list.column("status", width=app.px(80), minwidth=app.px(76), stretch=False, anchor="e")
        self.list.grid(row=1, column=0, sticky="nsew")
        queue_scroll = ttk.Scrollbar(self.inbox, orient="vertical", command=self.list.yview,
                                     style="Apps.Vertical.TScrollbar")
        queue_scroll.grid(row=1, column=1, sticky="ns")
        self.list.configure(yscrollcommand=lambda start, end: app.show_scrollbar(queue_scroll, start, end))
        self.list.bind("<<TreeviewSelect>>", self.select)
        self.list.bind("<Configure>", self.fit_titles)

        px = app.px
        self.detail = tk.Frame(self.panes, background=OBSIDIAN, padx=px(20), pady=px(15))
        round_panel(self.detail, px(17), PAPER)
        self.detail.columnconfigure(0, weight=1)
        self.detail.rowconfigure(2, weight=1)
        self.display_title_size = 21
        self.display_title = app.label(self.detail, variable=self.title, size=self.display_title_size,
                                       display=True, color=BRIGHT, background=OBSIDIAN)
        self.display_title.grid(row=0, column=0, sticky="ew")
        self.display_title.bind("<Configure>", self.title_size)
        source = tk.Frame(self.detail, background=OBSIDIAN)
        source.grid(row=1, column=0, sticky="ew", pady=(px(3), px(12)))
        source.columnconfigure(0, weight=1)
        app.label(source, variable=self.origin, color=ASH, size=9, background=OBSIDIAN).grid(row=0, column=0, sticky="ew")
        self.current_button = ttk.Button(source, text="Current note", command=self.toggle_current,
                                         style="Reader.TButton")
        self.current_button.grid(row=0, column=1, sticky="e", padx=(px(5), 0))
        self.current_button.grid_remove()
        body = tk.Frame(self.detail, background=GRAPHITE)
        body.grid(row=2, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, minsize=px(9))
        body.rowconfigure(0, weight=1)
        self.body = tk.Text(body, wrap="word", width=1, height=2, padx=px(14), pady=px(10), undo=False,
                            background=GRAPHITE, foreground=BRIGHT, relief="flat", borderwidth=0, takefocus=True,
                            highlightbackground=GRAPHITE, highlightcolor=COPPER, highlightthickness=1,
                            font=(app.family, 11), spacing1=px(2), spacing3=px(3),
                            selectbackground=DARK_LINE, selectforeground=BRIGHT)
        self.body.grid(row=0, column=0, sticky="nsew")
        preview_scroll = ttk.Scrollbar(body, orient="vertical", command=self.body.yview,
                                       style="Ink.Vertical.TScrollbar")
        preview_scroll.grid(row=0, column=1, sticky="ns")
        self.body.configure(state="disabled",
                            yscrollcommand=lambda start, end: app.show_scrollbar(preview_scroll, start, end))
        self.body.bind("<Control-Tab>", app.switch_view)
        self.body.bind("<Control-Shift-Tab>", app.switch_view)
        self.body.tag_configure("heading", font=(app.display_family, 14), foreground=COPPER)
        self.body.tag_configure("markup", elide=True)

        destination = tk.Frame(self.detail, background=OBSIDIAN, pady=px(8))
        destination.grid(row=3, column=0, sticky="ew")
        destination.columnconfigure(2, weight=1)
        app.label(destination, "Save to", size=9, bold=True, color=ASH, background=OBSIDIAN).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, px(4)))
        self.kind_picker = ttk.Combobox(destination, state="readonly", width=14, textvariable=self.kind,
                                        style="Reader.TCombobox",
                                        values=("Create note", "Append to note"))
        self.kind_picker.grid(row=1, column=0, sticky="ew", padx=(0, px(6)))
        self.path_picker = ttk.Combobox(destination, textvariable=self.path, width=1, style="Reader.TCombobox")
        self.path_picker.grid(row=1, column=1, columnspan=2, sticky="ew")
        self.path_picker.bind("<<ComboboxSelected>>", self.destination_selected)
        self.path_picker.bind("<Return>", lambda _: self.preview())
        self.path.trace_add("write", self.destination_changed)
        self.kind.trace_add("write", self.destination_changed)

        actions = tk.Frame(self.detail, background=OBSIDIAN)
        actions.grid(row=4, column=0, sticky="ew")
        actions.columnconfigure(0, weight=1)
        self.preview_button = ttk.Button(actions, text="Preview", command=self.preview, style="Reader.TButton")
        self.preview_button.grid(row=0, column=1, padx=(0, px(6)))
        self.approve_button = ttk.Button(actions, text="Approve", command=self.approve, style="Reader.TButton")
        self.approve_button.grid(row=0, column=2, padx=(0, px(6)))
        self.save_button = ttk.Button(actions, text="Save", command=self.save, style="Reader.TButton")
        self.save_button.grid(row=0, column=3)
        self.reset_detail()
        self.refresh_controls()

    def layout(self, event) -> None:
        px = self.app.px
        # A short, narrow window still needs room for the draft and its actions.
        stacked = event.width < px(705) and event.height >= px(410)
        if self.stacked == stacked:
            return
        self.stacked = stacked
        gap = px(18)
        self.panes.columnconfigure(0, weight=1, minsize=0 if stacked else px(219))
        self.panes.columnconfigure(1, weight=0 if stacked else 2)
        self.panes.rowconfigure(0, weight=0 if stacked else 1, minsize=px(124) if stacked else 0)
        self.panes.rowconfigure(1, weight=1 if stacked else 0)
        self.inbox.grid(row=0, column=0, sticky="nsew", padx=(0, 0 if stacked else gap))
        self.detail.grid(row=1 if stacked else 0, column=0 if stacked else 1, sticky="nsew",
                         pady=(gap if stacked else 0, 0))

    def service(self) -> Review:
        desktop = self.app.desktop
        selected = self.vault
        if selected is None:
            raise ReviewError("Choose a target vault.")
        profile = None if desktop.sandbox is not None else hermes_home()
        return Review(selected, root=desktop.state_dir if desktop.sandbox is not None else None, profile=profile)

    def fit_titles(self, _event=None) -> None:
        width = int(self.list.column("#0", "width")) - self.app.px(60)
        for row in self.rows.values():
            caption = self.app.fit_caption(row.title, width)
            if self.list.item(row.id, "text") != caption:
                self.list.item(row.id, text=caption)

    def title_size(self, event) -> None:
        size = 16 if event.width < self.app.px(370) else 21
        if size != self.display_title_size:
            self.display_title_size = size
            self.display_title.configure(font=(self.app.display_family, size))
        self.app.wrap(self.display_title, event.width)

    def render_text(self, text: str) -> None:
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("1.0", text)
        for line_number, line in enumerate(text.splitlines(), 1):
            if line.startswith(("# ", "## ", "### ")):
                self.body.tag_add("heading", f"{line_number}.0", f"{line_number}.end")
                self.body.tag_add("markup", f"{line_number}.0", f"{line_number}.{line.index(' ') + 1}")
        self.body.configure(state="disabled")

    def reset_detail(self) -> None:
        self.plan = None
        self.show_current = False
        self.current_button.grid_remove()
        row = self.rows.get(self.selected_id)
        if row is None:
            self.title.set("Choose a draft")
            self.origin.set("")
            self.path.set("")
            self.path_picker.configure(values=())
            self.render_text("")
        else:
            self.title.set(row.title)
            self.origin.set(f"{row.origin}  ·  {row.status.title()}")
            self.path_picker.configure(values=(row.path, *row.suggestions))
            self.kind.set("Append to note" if row.path in row.suggestions or row.approved_kind == "existing"
                          else "Create note")
            self.path.set(row.path)
            text = row.body
            if row.status == "saved":
                text = f"Saved to {row.path}"
            elif row.id.startswith("guarded:"):
                text = ("Approved for the next verified maintenance run." if row.status == "approved" else
                        "Choose a destination and select Preview to read this guarded draft.")
            self.render_text(text)
        self.refresh_controls()

    def select(self, _event=None) -> None:
        current = next(iter(self.list.selection()), "")
        if current != self.selected_id:
            self.selected_id = current
            self.reset_detail()

    def destination_selected(self, _event) -> None:
        row = self.rows.get(self.selected_id)
        self.kind.set("Append to note" if row and self.path.get() in row.suggestions else "Create note")

    def destination_changed(self, *_args) -> None:
        if self.plan is not None:
            self.plan = None
            self.show_current = False
            self.current_button.grid_remove()
            self.render_text("Destination changed. Preview the draft again before approving.")
        self.refresh_controls()

    def refresh_controls(self) -> None:
        waiting = self.app.busy
        row = self.rows.get(self.selected_id)
        editable = not waiting and row is not None and row.status != "saved"
        for control, enable in (
            (self.refresh_button, not waiting and self.vault is not None),
            (self.backup_button, not waiting and self.vault is not None),
            (self.preview_button, editable and bool(self.path.get())),
            (self.approve_button, editable and self.plan is not None),
            (self.save_button, editable and row.status == "approved" and not row.id.startswith("guarded:")
             and row.path == self.path.get() and row.approved_kind ==
             ("new" if self.kind.get() == "Create note" else "existing")),
        ):
            control.state(["!disabled"] if enable else ["disabled"])
        actions = (self.save_button, self.approve_button, self.preview_button)
        next_action = next((control for control in actions if control.instate(["!disabled"])), None)
        for control in actions:
            control.configure(style="Primary.TButton" if control is next_action else "Reader.TButton")
        self.path_picker.configure(state="normal" if editable else "disabled")
        self.kind_picker.configure(state="readonly" if editable else "disabled")

    @staticmethod
    def changed_files(service: Review) -> tuple:
        paths = [service.queue.path]
        if service.guarded:
            provider = service.guarded
            paths.extend(provider.profile / part for part in (provider.MANIFEST, provider.RECEIPT))
            files = provider.profile / "cache/n15recur-release"
            paths.extend(files / (name + suffix) for name in provider.JOURNALS[:2] for suffix in ("", "-wal"))
        changed = []
        for path in paths:
            try:
                info = path.stat()
                changed.append((info.st_mtime_ns, info.st_size))
            except OSError:
                changed.append(None)
        return tuple(changed)

    def render_rows(self, rows: list[Draft], warning: str) -> None:
        changed = self.rows != {row.id: row for row in rows}
        old_selection = self.selected_id
        if changed:
            self.list.delete(*self.list.get_children())
            self.rows = {row.id: row for row in rows}
            for row in rows:
                self.list.insert("", "end", iid=row.id, text=row.title, image=self.app.images["draft", False],
                                 values=(row.status.title(),))
            self.fit_titles()
            new_selection = old_selection if old_selection in self.rows else next(iter(self.rows), "")
            if new_selection:
                self.list.selection_set(new_selection)
                self.list.see(new_selection)
            self.selected_id = new_selection
            self.reset_detail()
        pending = sum(row.status == "pending" for row in rows)
        approved = sum(row.status == "approved" for row in rows)
        saved = sum(row.status == "saved" for row in rows)
        self.missing.set(f"{pending} to review   ·   {approved} approved   ·   {saved} saved"
                         if rows else "No drafts awaiting review in this vault.")
        if approved and not warning and self.plan is None:
            warning = "Approved drafts are saved after verification."
        self.meta.set(warning)
        self.app.show_pending_count(pending)

    def refresh(self, *, force=False, background=False) -> None:
        if self.app.busy:
            return
        selected = self.app.vault
        if self.vault != selected:
            self.vault = selected
            self.signature = ()
            self.alerts = ()
            self.render_rows([], "")
        self.refresh_controls()
        if selected is None:
            self.missing.set("Choose a target vault to see its drafts.")
            return
        try:
            service = self.service()
            signature = self.changed_files(service)
        except (OSError, ValueError, ReviewError):
            self.meta.set("CM1B could not read review state for this vault.")
            return
        if not force and signature == self.signature:
            return
        if background and not any(signature):
            self.signature = signature
            return

        if self.polling:
            return

        def show(result):
            if self.app.vault == selected:
                self.signature = signature
                self.render_rows(*result)
                pending = tuple(row.id for row in result[0] if row.status == "pending")
                if self.app.desktop.sandbox is None and pending and (force or pending != self.alerts):
                    self.poll_worker.submit(service.notify, result[0])
                self.alerts = pending
                if not background:
                    self.app.notice_text("Review list refreshed.")

        if not background:
            self.run(service.list, show, "Checking for drafts…")
            return
        self.polling = True
        future = self.poll_worker.submit(service.list)

        def finish():
            self.poll_timer = None
            if not future.done():
                self.poll_timer = self.root.after(80, finish)
                return
            self.polling = False
            if self.app.busy or selected != self.app.vault:
                return
            try:
                show(future.result())
            except Exception:
                self.meta.set("CM1B could not refresh drafts. Select Refresh to retry.")

        self.poll_timer = self.root.after(80, finish)

    def close(self) -> None:
        if self.poll_timer is not None:
            self.root.after_cancel(self.poll_timer)
        self.poll_worker.shutdown(wait=False, cancel_futures=True)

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
                self.meta.set(value)
                self.app.notice_text(value, error=True)

        self.app.run(safe, complete, message, "Could not complete the review action.")

    def preview(self) -> None:
        row = self.rows.get(self.selected_id)
        if not row or not self.path.get() or row.status == "saved" or self.app.busy:
            return
        kind = "new" if self.kind.get() == "Create note" else "existing"
        service, path = self.service(), self.path.get().strip()
        self.plan = None
        self.current_button.grid_remove()

        def show(plan):
            if row.id != self.selected_id or self.path.get().strip() != path:
                return
            self.plan = plan
            self.show_current = False
            self.render_text(plan.body)
            if plan.current:
                self.current_button.configure(text="Current note")
                self.current_button.grid()
            self.meta.set("Review the text to append. Use Current note to read what is already there."
                          if plan.kind == "existing" and plan.current
                          else "Preview ready. Approve this exact draft and destination.")
            self.app.notice_text("")

        self.run(lambda: service.preview(row.id, kind, path), show, "Checking the draft and destination…")

    def toggle_current(self) -> None:
        if self.plan and self.plan.current:
            self.show_current = not self.show_current
            self.render_text(self.plan.current if self.show_current else self.plan.body)
            self.current_button.configure(text="Draft to append" if self.show_current else "Current note")

    def approve(self) -> None:
        plan = self.plan
        if plan is None or self.app.busy:
            return
        service = self.service()

        def job():
            service.approve(plan)
            return service.list()

        def show(result):
            self.render_rows(*result)
            self.app.notice_text("Approved. Waiting for guarded maintenance." if plan.id.startswith("guarded:")
                                 else "Approved. Select Save to write the note.")

        self.run(job, show, "Checking approval…")

    def save(self) -> None:
        row = self.rows.get(self.selected_id)
        if not row or row.status != "approved" or row.id.startswith("guarded:") or self.app.busy:
            return
        service = self.service()

        def job():
            warning = service.save(row.id)
            return service.list(), warning

        def show(result):
            (rows, warning), bookkeeping = result
            self.render_rows(rows, warning)
            self.app.notice_text("Note saved. Review the bookkeeping warning." if bookkeeping else "Note saved and verified.",
                                 error=bookkeeping)

        self.run(job, show, "Saving to the selected vault…")

    def backup(self) -> None:
        if self.app.busy or self.vault is None:
            return
        service = self.service()
        self.run(service.backup, lambda _: self.app.notice_text("Local draft backup created and verified."),
                 "Verifying the local draft backup…")
