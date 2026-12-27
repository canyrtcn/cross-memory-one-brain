"""Pending Notes screen in the CM1B desktop workspace."""
from __future__ import annotations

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
from tkinter import messagebox, ttk

from payload.scripts.osb_platform import hermes_home
from payload.scripts.review_queue import ReviewError, target_path
from ..guarded_review import ARCHIVE_WRITE_UNAVAILABLE, GuardedReview
from ..review import Draft, Preview, Review, archive_title, draft_order, resulting_note
from .. import wiki_gardener
from .appearance import round_panel
from .window import ASH, BRIGHT, CARD, COPPER, DARK_LINE, GRAPHITE, INK, MUTED, OBSIDIAN, PAPER, SELECTED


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


class NotePicker(tk.Toplevel):
    def __init__(self, panel):
        super().__init__(panel.root)
        self.panel = panel
        self.app = app = panel.app
        self.configure(background=PAPER, padx=app.px(16), pady=app.px(14))
        self.title(app.t("Find an existing note"))
        self.transient(panel.root)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.query = tk.StringVar(master=self)
        self.count = tk.StringVar(master=self)
        app.label(self, "Find an existing note", size=19, display=True, background=PAPER).grid(row=0, column=0, sticky="w")
        app.label(self, "Search by note name or folder", size=10, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(app.px(7), app.px(3)))
        self.entry = ttk.Entry(self, textvariable=self.query, style="Backup.TEntry", font=(app.family, 11))
        self.entry.grid(row=2, column=0, sticky="ew", pady=(0, app.px(8)))
        frame = tk.Frame(self, background=PAPER)
        frame.grid(row=3, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.results = tk.Listbox(frame, height=9, font=(app.family, 11), exportselection=False,
                                  background=CARD, foreground=INK, selectbackground=SELECTED, selectforeground=INK,
                                  relief="flat", highlightthickness=1, selectmode="browse", activestyle="dotbox")
        self.results.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, command=self.results.yview, orient="vertical")
        scroll.grid(row=0, column=1, sticky="ns")
        self.results.configure(yscrollcommand=scroll.set)
        app.label(self, variable=self.count, size=9, color=MUTED, background=PAPER).grid(
            row=4, column=0, sticky="w", pady=(app.px(6), 0))
        self.choose_button = ttk.Button(self, text=app.t("Select note"), command=self.choose, style="Primary.TButton")
        self.choose_button.grid(row=5, column=0, sticky="e", pady=(app.px(8), 0))
        self.results.bind("<Double-Button-1>", self.choose)
        self.results.bind("<Return>", self.choose)
        self.results.bind("<<ListboxSelect>>", lambda _: self.update_selection())
        self.entry.bind("<Down>", lambda _: self.results.focus_set())
        self.entry.bind("<Return>", self.choose)
        self.bind("<Escape>", lambda _: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.query.trace_add("write", lambda *_: self.refresh())
        self.minsize(app.px(370), app.px(290))
        self.geometry(f"{app.px(620)}x{app.px(430)}")
        self.refresh()
        self.grab_set()
        self.entry.focus_set()

    def refresh(self):
        previous = self.results.get(self.results.curselection()[0]) if self.results.curselection() else None
        paths, suggestions = self.panel.eligible_notes()
        matches = matching_notes(paths, self.query.get(), suggestions)
        self.results.delete(0, "end")
        visible = matches[:200]
        if visible:
            self.results.insert("end", *visible)
            index = visible.index(previous) if previous in visible else 0
            self.results.selection_set(index)
            self.results.activate(index)
        self.count.set(self.app.t("{shown} of {total} matching notes", shown=len(visible), total=len(matches)))
        self.update_selection()

    def update_selection(self):
        self.choose_button.configure(state="normal" if self.results.curselection() else "disabled")

    def choose(self, _event=None):
        indices = self.results.curselection()
        if indices and self.panel.selected_kind() == "existing":
            self.panel.path.set(self.results.get(indices[0]))
            self.close()
        return "break"

    def close(self):
        self.panel.note_picker = None
        for widget in tuple(self.app._captions):
            if str(widget).startswith(str(self) + "."):
                self.app._captions.pop(widget)
        self.destroy()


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


class GardenPlansDialog(tk.Toplevel):
    """Review-first Wiki Gardener dialog for inspecting, approving, dismissing, and undoing link plans."""

    _MODE_SPECS = (
        ("ambiguous", "Smart review (AI — Recommended)"),
        ("quick", "Quick scan (local)"),
        ("semantic", "Full semantic review (AI — Advanced)"),
    )
    _DISMISS_REASON_LABELS = (
        ("wrong_project", "Wrong project"),
        ("mention_only", "Mention only"),
        ("person_mismatch", "Person mismatch"),
        ("external_board", "External board"),
        ("already_covered", "Already covered"),
        ("standalone", "Keep standalone"),
    )

    def __init__(self, panel):
        super().__init__(panel.root)
        self.panel = panel
        self.app = app = panel.app
        self.vault = panel.vault
        self.sandbox = app.desktop.sandbox is not None
        self.state_root = app.desktop.state_dir if self.sandbox else None
        self.plans: list[dict] = []
        self.batches: list[dict] = []
        self.latest_batch_blocked: str = ""
        self.recovery_batches: list[dict] = []
        self.op_index: dict[str, tuple[str, dict]] = {}
        self._ordered_keys: list[str] = []
        self.status_var = tk.StringVar(master=self)
        self.nudge_var = tk.StringVar(master=self)

        # Smart default: preselect `ambiguous` (Smart review) whenever a Maintenance Model is configured,
        # unless the user explicitly chose `quick` (still requires explicit consent before first model call!).
        self._mode_ids = [mid for mid, _ in self._MODE_SPECS]
        self._mode_labels = [app.t(lbl) for _, lbl in self._MODE_SPECS]
        initial_mode = "quick"
        if self.vault is not None:
            try:
                from cm1b_install import maintenance
                sel = None if self.sandbox else maintenance.read_archive_model(self.vault)
                prefs = wiki_gardener.read_gardener_preferences(self.vault, selection=sel, state_root=self.state_root)
                if prefs.get("explicit_mode") in self._mode_ids:
                    initial_mode = prefs["explicit_mode"] if (prefs["explicit_mode"] == "quick" or sel is not None) else "quick"
                elif sel is not None:
                    initial_mode = "ambiguous"
            except Exception:
                initial_mode = "quick"
        self.scan_mode_var = tk.StringVar(master=self, value=self._mode_labels[self._mode_ids.index(initial_mode)])

        # L4: Localized dismissal reason labels mapped back to internal keys!
        self._reason_ids = [rid for rid, _ in self._DISMISS_REASON_LABELS]
        self._reason_labels = [app.t(lbl) for _, lbl in self._DISMISS_REASON_LABELS]
        self.dismiss_reason_var = tk.StringVar(master=self, value=self._reason_labels[0])

        px = app.px
        self.configure(background=PAPER, padx=px(16), pady=px(14))
        self.title(app.t("Wiki Gardener"))
        self.transient(panel.root)
        self.columnconfigure(0, weight=1)
        self.digest = {}

        header = tk.Frame(self, background=PAPER)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        app.label(header, "Wiki Gardener", size=19, display=True, background=PAPER).grid(row=0, column=0, sticky="w")
        self.mode_picker = ttk.Combobox(
            header,
            textvariable=self.scan_mode_var,
            state="readonly",
            width=32,
            values=self._mode_labels,
        )
        self.mode_picker.grid(row=0, column=1, padx=(px(8), 0))
        self.scan_btn = ttk.Button(header, text=app.t("Scan vault"), command=self.scan_vault, style="Primary.TButton")
        self.scan_btn.grid(row=0, column=2, padx=(px(6), 0))
        self.recover_btn = ttk.Button(header, text=app.t("Resume recovery"), command=self.resume_recovery, style="Quiet.TButton")
        self.recover_btn.grid(row=0, column=3, padx=(px(6), 0))
        self.inspect_conflict_btn = ttk.Button(header, text=app.t("Inspect conflict"), command=self.inspect_conflict, style="Quiet.TButton")
        self.inspect_conflict_btn.grid(row=0, column=4, padx=(px(6), 0))
        self.undo_btn = ttk.Button(header, text=app.t("Undo last batch"), command=self.undo_last_batch, style="Quiet.TButton")
        self.undo_btn.grid(row=0, column=5, padx=(px(6), 0))

        app.label(self, variable=self.status_var, size=10, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(px(4), px(2)))
        strip = tk.Frame(self, background=PAPER)
        strip.grid(row=2, column=0, sticky="ew", pady=(0, px(6)))
        strip.columnconfigure(0, weight=1)
        app.label(strip, variable=self.nudge_var, size=9, color=COPPER, background=PAPER).grid(
            row=0, column=0, sticky="w")
        ttk.Button(strip, text=app.t("Vault triage"), command=self.show_triage, style="Quiet.TButton").grid(
            row=0, column=1)

        self.rowconfigure(2, weight=0)
        self.rowconfigure(3, weight=1)
        body = tk.Frame(self, background=PAPER)
        body.grid(row=3, column=0, sticky="nsew")
        body.columnconfigure(0, weight=2)
        body.columnconfigure(1, weight=3)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, background=PAPER)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(10)))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self.op_list = tk.Listbox(left, font=(app.family, 10), exportselection=False,
                                  background=CARD, foreground=INK, selectbackground=SELECTED, selectforeground=INK,
                                  relief="flat", highlightthickness=1, selectmode="browse")
        self.op_list.grid(row=0, column=0, sticky="nsew")
        lscroll = ttk.Scrollbar(left, orient="vertical", command=self.op_list.yview)
        lscroll.grid(row=0, column=1, sticky="ns")
        self.op_list.configure(yscrollcommand=lscroll.set)
        self.op_list.bind("<<ListboxSelect>>", self.show_selected)

        right = tk.Frame(body, background=OBSIDIAN, padx=px(12), pady=px(10))
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.diff_view = tk.Text(right, wrap="word", font=(app.family, 10), background=GRAPHITE, foreground=BRIGHT,
                                 relief="flat", padx=px(10), pady=px(8), state="disabled")
        self.diff_view.grid(row=0, column=0, sticky="nsew")
        rscroll = ttk.Scrollbar(right, orient="vertical", command=self.diff_view.yview)
        rscroll.grid(row=0, column=1, sticky="ns")
        self.diff_view.configure(yscrollcommand=rscroll.set)

        footer = tk.Frame(self, background=PAPER)
        footer.grid(row=4, column=0, sticky="ew", pady=(px(10), 0))
        footer.columnconfigure(0, weight=1)
        self.reason_picker = ttk.Combobox(
            footer,
            textvariable=self.dismiss_reason_var,
            state="readonly",
            width=20,
            values=self._reason_labels,
        )
        self.reason_picker.grid(row=0, column=1, padx=(0, px(6)))
        self.dismiss_btn = ttk.Button(footer, text=app.t("Dismiss"), command=self.dismiss_selected, style="Quiet.TButton")
        self.dismiss_btn.grid(row=0, column=2, padx=(0, px(6)))
        self.apply_one_btn = ttk.Button(footer, text=app.t("Apply selected"), command=self.apply_selected, style="Quiet.TButton")
        self.apply_one_btn.grid(row=0, column=3, padx=(0, px(6)))
        self.apply_all_btn = ttk.Button(footer, text=app.t("Apply this plan"), command=self.apply_all, style="Primary.TButton")
        self.apply_all_btn.grid(row=0, column=4)

        self.bind("<Escape>", lambda _: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.minsize(px(680), px(440))
        self.geometry(f"{px(880)}x{px(540)}")
        self.reload()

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

    def _set_diff(self, text: str) -> None:
        self.diff_view.configure(state="normal")
        self.diff_view.delete("1.0", "end")
        self.diff_view.insert("1.0", text)
        self.diff_view.configure(state="disabled")

    @staticmethod
    def _load_snapshot(vault: Path, state_root: Path | None):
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
        return plans, undoable, latest_blocked, recovery, digest

    def show_triage(self):
        if not self.digest:
            return
        self.op_list.selection_clear(0, "end")
        self.show_selected()
        self.apply_all_btn.configure(state="disabled")
        t, data = self.app.t, self.digest
        lines = [t("Vault triage")]
        for key, label in (("reviews", "Review priority"), ("inbox", "Inbox"),
                           ("broken_links", "Broken links"), ("orphans", "Isolated notes"),
                           ("ownership_conflicts", "Ownership conflicts"),
                           ("consolidation_candidates", "Possible duplicates")):
            section = data[key]
            lines.append(f"\n{t(label)} · {section['count']}")
            for row in section["sample"]:
                if isinstance(row, str):
                    lines.append(row)
                    continue
                parts = [row.get("path") or row.get("source") or t("Pending Notes")]
                parts.extend(str(row[k]) for k in ("other", "link", "target", "review_after", "created") if row.get(k))
                parts.extend(row.get("flags", ()))
                for field, label in (("age_days", "{count} days old"), ("days_since_edit", "{count} days since edit"),
                                     ("overdue_days", "{count} days overdue")):
                    if row.get(field):
                        parts.append(t(label, count=row[field]))
                if row.get("surfaced_count"):
                    parts.append(t("Shown {count} times", count=row["surfaced_count"]))
                lines.append(" · ".join(parts))
        lines.append("\n" + t("Recent changes"))
        for row in data["recent_writes"] or ():
            status = t("Undo available") if row["rollback_available"] else t("Check history")
            lines.append(f"{row['at'][:10]} · {', '.join(row.get('paths', []))} · {status}")
            if row["rollback_available"]:
                lines.append(row["operation"])
        for key, label in (("local", "Local Vault Backup"), ("drive", "Google Drive Backup")):
            backup = data["backups"][key]
            lines.append(f"\n{t(label)} · {backup['status']} · {backup.get('snapshot_created_at', '')}")
        if data["backups"]["drive_covers_local"] is False:
            lines.append(t("Drive snapshot is older than the local backup."))
        for client, status in data["session_start"].items():
            lines.append(f"SessionStart · {client} · {status}")
        self._set_diff("\n".join(lines))

    def _render_snapshot(self, snapshot) -> None:
        if not self.winfo_exists():
            return
        self.plans, self.batches, self.latest_batch_blocked, self.recovery_batches, self.digest = snapshot
        reviews = self.digest.get("reviews", {})
        nudges = {"due_reviews": reviews.get("due"), "quality_warnings": reviews.get("flagged"),
                  "ownership_conflicts": self.digest.get("ownership_conflicts", {}).get("count")}
        self.op_list.delete(0, "end")
        self.op_index.clear()
        keys: list[str] = []
        seen_pairs: set[tuple[str, str, str, str, str]] = set()
        for plan in self.plans:
            pid = plan.get("plan_id", "")
            for op in plan.get("operations") or ():
                if op.get("status") != "pending":
                    continue
                # M15/M32: Include plan_id AND verb in dedup key so distinct verbs/plans never collapse!
                dedup = (
                    pid,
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
                label = f"[{op.get('action')}] {op.get('source_title')} → {op.get('target_title')}"
                self.op_list.insert("end", label)
        self._ordered_keys = keys
        pending = len(keys)
        status_msg = self.app.t(
            "{pending} pending link proposals · {batches} undoable batches",
            pending=pending, batches=len(self.batches),
        )
        if self.latest_batch_blocked:
            status_msg += " · " + self.app.t("Latest batch cannot be undone cleanly")
        if self.recovery_batches:
            status_msg += f" · {len(self.recovery_batches)} " + self.app.t("recovery pending")
        self.status_var.set(status_msg)

        nudge_parts: list[str] = []
        if nudges.get("due_reviews"):
            nudge_parts.append(self.app.t("{count} notes due for review", count=nudges["due_reviews"]))
        if nudges.get("quality_warnings"):
            nudge_parts.append(self.app.t("{count} notes with quality warnings", count=nudges["quality_warnings"]))
        if nudges.get("ownership_conflicts"):
            nudge_parts.append(self.app.t("{count} ownership conflicts", count=nudges["ownership_conflicts"]))
        if reviews.get("sample"):
            nudge_parts.append("→ " + reviews["sample"][0]["path"][:42])
        if not self.digest or self.digest["partial"]:
            nudge_parts.append(self.app.t("Incomplete scan"))
        self.nudge_var.set(" · ".join(nudge_parts))
        self.undo_btn.configure(state="normal" if (self.batches and not self.sandbox and not self.recovery_batches) else "disabled")
        self.recover_btn.configure(state="normal" if (self.recovery_batches and not self.sandbox) else "disabled")
        self.inspect_conflict_btn.configure(state="normal" if self.recovery_batches else "disabled")
        self.apply_all_btn.configure(state="normal" if (pending and not self.sandbox and not self.recovery_batches) else "disabled")
        if pending:
            self.op_list.selection_set(0)
            self.show_selected()
        else:
            self._set_diff(self.app.t("No pending Wiki Gardener proposals. Select Scan vault to inspect disconnected notes."))
            self.dismiss_btn.configure(state="disabled")
            self.apply_one_btn.configure(state="disabled")

    def reload(self) -> None:
        if self.vault is None:
            return
        vault, state_root = self.vault, self.state_root
        # M31: Run undo-chain eligibility check asynchronously so the Tk UI never stalls!
        if not self.app.busy:
            self.status_var.set(self.app.t("Checking Wiki Gardener plans…"))
            self.app.run(
                lambda: GardenPlansDialog._load_snapshot(vault, state_root),
                self._render_snapshot,
                "Checking Wiki Gardener plans…",
                "Could not load Wiki Gardener plans.",
            )
        else:
            self.after(100, self.reload)

    def _selected_entry(self):
        sel = self.op_list.curselection()
        if not sel:
            return None, None
        idx = sel[0]
        if idx >= len(self._ordered_keys):
            return None, None
        return self.op_index[self._ordered_keys[idx]]

    def show_selected(self, _event=None) -> None:
        pid, op = self._selected_entry()
        if op is None:
            self.dismiss_btn.configure(state="disabled")
            self.apply_one_btn.configure(state="disabled")
            return
        self.apply_all_btn.configure(state="normal" if not self.sandbox and not self.recovery_batches else "disabled")
        self.dismiss_btn.configure(state="normal" if not self.sandbox else "disabled")
        self.apply_one_btn.configure(state="normal" if (not self.sandbox and not self.recovery_batches) else "disabled")
        t = self.app.t
        lines = [
            f"{t('Plan')}: {pid}",
            f"{t('Source')}: {op.get('source_path')} ({op.get('source_role')})",
            f"{t('Action')}: {op.get('action')} ({op.get('verb')}) -> {op.get('target_path')}",
            f"{t('Evidence')}: \"{op.get('evidence')}\"",
            f"{t('Rationale')}: {op.get('rationale')}",
            "",
            op.get("diff_preview") or "",
        ]
        if op.get("combined_source_diff"):
            lines.extend(["", "--- Combined full-plan preview for this note ---", op["combined_source_diff"]])
        self._set_diff("\n".join(lines))

    def scan_vault(self) -> None:
        if self.vault is None or self.app.busy:
            return
        vault = self.vault
        state_root = self.state_root
        sandbox = self.sandbox
        mode = self._selected_mode_id()
        sel = None
        save_consent = False
        fallback_notice = ""

        # Consent-aware Smart default: if AI mode requested & model configured, check route-bound consent BEFORE calling model!
        if mode in ("ambiguous", "semantic"):
            from cm1b_install import maintenance
            sel = None if sandbox else maintenance.read_archive_model(vault)
            if sel is None:
                if mode == "ambiguous":
                    # Graceful automatic fallback to local Quick scan when no Maintenance Model is configured!
                    mode = "quick"
                    fallback_notice = " (" + self.app.t("no model configured — ran local Quick scan") + ")"
                else:
                    self.app.notice_text(
                        self.app.t("Configure a Maintenance Model in Settings before running AI review."), error=True,
                    )
                    return
            else:
                prefs = wiki_gardener.read_gardener_preferences(vault, selection=sel, state_root=state_root)
                if not prefs.get("ai_consented"):
                    is_local = sel.provider in wiki_gardener._LOCAL_PROVIDERS
                    locality = self.app.t("local") if is_local else self.app.t("remote")
                    msg = self.app.t(
                        "Wiki Gardener will send bounded note excerpts (up to 10 topic packets) to {provider} / {model} ({locality}) for review. "
                        "No vault notes are modified until you inspect and approve the plan.\n\nContinue?",
                        provider=sel.provider, model=sel.model, locality=locality,
                    )
                    if not messagebox.askyesno(self.app.t("Confirm AI vault scan"), msg, parent=self):
                        return
                    save_consent = True

        def work():
            # Persist preferences inside worker thread so Tk UI never waits on file lock!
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
                dry_run=sandbox, state_root=state_root,
            )

        def done(plan):
            if not self.winfo_exists():
                return
            self.reload()
            disc = plan.get("model_disclosure") or {}
            errs = plan.get("errors") or []
            extra = fallback_notice
            if disc.get("packets_sent"):
                loc = self.app.t("local") if disc.get("is_local") else self.app.t("remote")
                extra += f" ({disc.get('provider')}/{disc.get('model')}, {loc}, {disc.get('packets_sent')} pkts)"
            if errs:
                extra += f" · {len(errs)} " + self.app.t("provider warnings")
            self.app.notice_text(
                self.app.t("Wiki Gardener found {count} verified proposals.", count=len(plan.get("operations") or ())) + extra,
                error=bool(errs and not plan.get("operations")),
            )

        self.app.run(
            work,
            done,
            "Scanning vault with Wiki Gardener…",
            "Could not scan vault with Wiki Gardener.",
        )

    def dismiss_selected(self) -> None:
        pid, op = self._selected_entry()
        if op is None or self.vault is None or self.app.busy or self.sandbox:
            return
        vault, state_root, oid = self.vault, self.state_root, op["op_id"]
        reason = self._selected_reason_id()
        reason_label = self.dismiss_reason_var.get()

        def done(_res):
            if self.winfo_exists():
                self.reload()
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
            if pid == target_plan_id and op.get("op_id")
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
            self.reload()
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
        if not self.recovery_batches or self.vault is None or self.app.busy:
            return
        batch = self.recovery_batches[0]
        bid = batch.get("batch_id", "")
        vault, state_root = self.vault, self.state_root

        def show(plan_info):
            if not self.winfo_exists():
                return
            lines = [
                f"Recovery batch: {bid}",
                f"Status: {batch.get('status')}",
                f"Last error: {batch.get('last_error') or plan_info.get('error') or 'none'}",
                f"Remaining undoable steps: {plan_info.get('eligible', 0)}",
                "",
                "Operations:",
            ]
            for op in batch.get("operations") or ():
                lines.append(
                    f"- {op.get('source_path')} ({op.get('action')}) -> undo_status={op.get('undo_status', 'pending')}"
                    + (f" [{op.get('undo_error')}]" if op.get("undo_error") else "")
                )
            self._set_diff("\n".join(lines))

        self.app.run(
            lambda: wiki_gardener.undo_garden_batch(vault, bid, apply=False, state_root=state_root),
            show,
            "Inspecting Wiki Gardener conflict…",
            "Could not inspect Wiki Gardener conflict.",
        )

    def resume_recovery(self) -> None:
        if not self.recovery_batches or self.vault is None or self.app.busy or self.sandbox:
            return
        batch_id = self.recovery_batches[0]["batch_id"]
        vault, state_root = self.vault, self.state_root

        def done(res):
            if self.winfo_exists():
                self.reload()
            if res.get("error"):
                self.app.notice_text(str(res["error"]), error=True)
            else:
                self.app.notice_text(self.app.t("Recovered {count} Wiki Gardener steps.", count=res.get("undone", 0)))

        self.app.run(
            lambda: wiki_gardener.undo_garden_batch(vault, batch_id, apply=True, state_root=state_root),
            done,
            "Resuming Wiki Gardener recovery…",
            "Could not complete Wiki Gardener recovery.",
        )

    def undo_last_batch(self) -> None:
        if not self.batches or self.recovery_batches or self.vault is None or self.app.busy or self.sandbox:
            return
        batch_id = self.batches[0]["batch_id"]
        vault, state_root = self.vault, self.state_root

        def done(res):
            if self.winfo_exists():
                self.reload()
            self.app.notice_text(
                self.app.t("Undid {count} Wiki Gardener changes.", count=res.get("undone", 0))
                if not res.get("error") else str(res["error"]),
                error=bool(res.get("error")),
            )

        self.app.run(
            lambda: wiki_gardener.undo_garden_batch(vault, batch_id, apply=True, state_root=state_root),
            done,
            "Undoing Wiki Gardener batch…",
            "Could not undo Wiki Gardener batch.",
        )

    def close(self) -> None:
        self.panel.gardener_dialog = None
        for widget in tuple(self.app._captions):
            if str(widget).startswith(str(self) + "."):
                self.app._captions.pop(widget)
        self.destroy()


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
        self.gardener_dialog = None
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
        self.title_width = None
        self.show_list_status = True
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
        self.gardener_button = ttk.Button(heading, text="Wiki Gardener", command=self.open_gardener, style="Quiet.TButton")
        self.gardener_button.grid(row=0, column=2, rowspan=2, padx=(0, app.px(8)))
        self.backup_button = ttk.Button(heading, text="Back up drafts", command=self.backup, style="Quiet.TButton")
        self.backup_button.grid(row=0, column=3, rowspan=2)
        app.label(heading, variable=self.missing, size=11, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(app.px(5), 0))
        self.hold_status = app.label(self, "", size=10, color=MUTED, background=PAPER)
        self.hold_status.grid(row=1, column=0, sticky="ew", pady=(0, app.px(8)))
        self.hold_status.grid_remove()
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
        self.detail.bind("<Configure>", self.title_size)
        source = tk.Frame(self.detail, background=OBSIDIAN)
        source.grid(row=1, column=0, sticky="ew", pady=(px(3), px(12)))
        source.columnconfigure(0, weight=1)
        app.label(source, variable=self.origin, color=ASH, size=9, background=OBSIDIAN).grid(row=0, column=0, sticky="ew")
        self.current_button = ttk.Button(source, text="Full current note", command=self.toggle_current,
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
        self.body.tag_configure("section", font=(app.family, 10, "bold"), foreground=COPPER, spacing1=px(9))
        self.body.tag_configure("context", foreground=ASH, spacing3=0)
        self.body.tag_configure("addition", background="#342B2C", lmargin1=px(8), lmargin2=px(8),
                                rmargin=px(4), spacing1=px(1), spacing3=px(2))

        destination = tk.Frame(self.detail, background=OBSIDIAN, pady=px(8))
        destination.grid(row=3, column=0, sticky="ew")
        destination.columnconfigure(1, weight=1)
        destination_label = app.label(destination, variable=self.destination_hint, size=9, bold=True,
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

        actions = tk.Frame(self.detail, background=OBSIDIAN)
        actions.grid(row=4, column=0, sticky="ew")
        actions.columnconfigure(0, weight=1)
        self.preview_button = ttk.Button(actions, text="Review changes", command=self.preview, style="Reader.TButton")
        self.preview_button.grid(row=0, column=1, padx=(0, px(6)))
        self.approve_button = ttk.Button(actions, text="Approve", command=self.approve, style="Reader.TButton")
        self.approve_button.grid(row=0, column=2, padx=(0, px(6)))
        self.save_button = ttk.Button(actions, text="Save", command=self.save, style="Reader.TButton")
        self.save_button.grid(row=0, column=3)
        for button, label in ((self.refresh_button, "Refresh"), (self.gardener_button, "Wiki Gardener"),
                              (self.backup_button, "Back up drafts"),
                              (self.preview_button, "Review changes"), (self.approve_button, "Approve"),
                              (self.save_button, "Save")):
            app.caption(button, label)
        self.reset_detail()
        self.refresh_controls()

    def relabel(self) -> None:
        selection = max(0, self.kind_picker.current())
        self.kind_picker.configure(values=(self.app.t("Create note"), self.app.t("Append to note")))
        kind = self.kind_picker["values"][selection]
        self.reset_detail((kind, self.path.get()))
        for row in self.rows.values():
            self.list.set(row.id, "status", self.app.t(row.status.title()))
        self.render_rows(list(self.rows.values()), self.archive_warning)

    def layout(self, event) -> None:
        px = self.app.px
        self.app.wrap(self.hold_status, event.width)
        # A short, narrow window still needs room for the draft and its actions.
        stacked = event.width < px(705) and event.height >= px(410)
        show_status = stacked or event.width >= px(760)
        if show_status != self.show_list_status:
            self.show_list_status = show_status
            self.list.configure(displaycolumns=("status",) if show_status else ())
            self.fit_titles()
        if self.stacked == stacked:
            return
        self.stacked = stacked
        gap = px(18)
        inbox_height = px(108) if stacked else 0
        # The draft list scrolls. Its natural row height must not consume the preview on short displays.
        self.inbox.grid_propagate(not stacked)
        self.inbox.configure(height=inbox_height)
        uniform = "" if stacked else "review"
        self.panes.columnconfigure(0, weight=1 if stacked else 2, minsize=0 if stacked else px(200), uniform=uniform)
        self.panes.columnconfigure(1, weight=0 if stacked else 3, uniform=uniform)
        self.panes.rowconfigure(0, weight=0 if stacked else 1, minsize=inbox_height)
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

    def caption_width(self) -> int:
        status_width = int(self.list.column("status", "width")) if self.show_list_status else 0
        return max(1, self.list.winfo_width() - status_width - self.app.px(45))

    def fit_titles(self, _event=None) -> None:
        width = self.caption_width()
        if width == self.title_width:
            return
        self.title_width = width
        for row in self.rows.values():
            caption = self.app.fit_caption(row.title, width)
            if self.list.item(row.id, "text") != caption:
                self.list.item(row.id, text=caption)

    def title_size(self, event) -> None:
        width = event.width - 2 * self.app.px(20)
        size = 16 if width < self.app.px(370) else 21
        if size != self.display_title_size:
            self.display_title_size = size
            self.display_title.configure(font=(self.app.display_family, size))
        self.app.wrap(self.display_title, width)

    def render_text(self, *sections: tuple[str, str, str]) -> str:
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        start = "1.0"
        for label, content, style in sections:
            if self.body.index("end-1c") != "1.0":
                self.body.insert("end-1c", "\n")
            if label:
                self.body.insert("end-1c", label + "\n", "section")
            start = self.body.index("end-1c")
            self.body.insert("end-1c", content, style)
            for index, line in enumerate(content.splitlines()):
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
        if row.status == "saved":
            self.render_text(("", self.app.t("Saved to {path}", path=row.path), "context"))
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
        if (self.selected_kind() != "existing" or not self.rows.get(self.selected_id) or self.app.busy):
            return
        if self.note_picker is not None:
            self.note_picker.lift()
            return
        self.note_picker = NotePicker(self)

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
        if not self.vault or not row or self.selected_kind() != "existing" or row.status == "saved":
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
                return self.app.t("Add this text to the selected note. You can choose another note.")
            if row.recommendation == "new":
                return self.app.t("Create a new note at the path below. You can edit the name.")
            if row.recommendation == "inbox":
                return self.app.t("Suggested · create an inbox note because this draft has no assigned destination")
            return self.app.t("Choose the destination · there is no single verified match")
        return self.app.t("Checking the note and its destination…")

    def reset_detail(self, destination=None) -> None:
        if self.note_picker is not None:
            self.note_picker.close()
        self.plan = None
        self.show_current = False
        self.current_button.grid_remove()
        row = self.rows.get(self.selected_id)
        if row is None:
            self.title.set(self.app.t("Choose a draft"))
            self.origin.set("")
            self.path_picker.configure(values=())
            kind, path = self.app.t("Create note"), ""
            self.render_text()
        else:
            self.title.set(row.title)
            status = row.status.title() if row.verified or row.status == "saved" else "Unverified"
            self.origin.set(f"{self.app.t(row.origin)}  ·  {self.app.t(status)}")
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
                if preview.kind == "existing" and preview.current:
                    self.current_button.configure(text=self.app.t("Full current note"))
                    self.current_button.grid()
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
            self.plan = None
            self.show_current = False
            self.current_button.grid_remove()
            if row is not None:
                self.render_draft(row)
            self.meta.set("Destination changed. Review changes again before approving.")
        self.refresh_controls()

    def selected_kind(self) -> str:
        return "new" if self.kind.get() == self.app.t("Create note") else "existing"

    def review_matches(self, plan: Preview | None) -> bool:
        return (plan is not None and plan.id == self.selected_id and plan.kind == self.selected_kind()
                and plan.path == self.path.get().strip())

    def refresh_controls(self) -> None:
        waiting = self.app.busy
        row = self.rows.get(self.selected_id)
        hint = self.explain_destination(row) if row is not None else self.app.t("Destination")
        if hint != self.destination_hint.get():
            self.destination_hint.set(hint)
        guarded = row is not None and row.id.startswith("guarded:")
        editable = not waiting and row is not None and row.status != "saved"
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
            (self.gardener_button, not waiting and self.vault is not None),
            (self.backup_button, not waiting and not self.polling and self.read_cancel is None and self.vault is not None),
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
        if guarded and self.save_button.winfo_manager():
            self.save_button.grid_remove()
        elif not guarded and not self.save_button.winfo_manager():
            self.save_button.grid()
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
            removed = previous.keys() - updated.keys()
            if removed:
                self.list.delete(*removed)
            width = self.caption_width()
            for row in rows:
                if row.id not in previous:
                    self.list.insert("", "end", iid=row.id, text=self.app.fit_caption(row.title, width),
                                     image=self.app.images["draft", False], values=(self.app.t(row.status.title()),))
                elif previous[row.id] != row:
                    self.list.item(row.id, text=self.app.fit_caption(row.title, width), values=(self.app.t(row.status.title()),))
            if tuple(updated) != self.list.get_children():
                self.list.set_children("", *updated)
            selected = self.selected_id
            self.rows = updated
            self.selected_id = selected if selected in updated else next(iter(updated), "")
            if selected != self.selected_id and self.selected_id:
                self.list.selection_set(self.selected_id)
                self.list.see(self.selected_id)
            before = previous.get(selected)
            if before != updated.get(self.selected_id):
                destination = self.kind.get(), self.path.get()
                self.reset_detail(destination if before is not None and selected == self.selected_id
                                  and destination != self.draft_destination(before) else None)
        pending = sum(row.status == "pending" for row in rows)
        approved = sum(row.status == "approved" for row in rows)
        saved = sum(row.status == "saved" for row in rows)
        self.missing.set(self.app.t("{pending} to review   ·   {approved} approved   ·   {saved} saved",
                                    pending=pending, approved=approved, saved=saved) if rows else self.app.t(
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
            if self.gardener_dialog is not None and self.gardener_dialog.winfo_exists():
                self.gardener_dialog.close()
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
            self.missing.set("Choose a target vault to see its drafts.")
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
            # A local approval or save may have completed during either stage.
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
                if pending and pending != self.alerts:
                    safe_rows = [row for row in rows if row.verified]
                    self.poll_worker.submit(service.notify, safe_rows)
                self.alerts = pending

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

    def open_gardener(self) -> None:
        if self.vault is None or self.app.busy:
            return
        if self.gardener_dialog is not None and self.gardener_dialog.winfo_exists():
            self.gardener_dialog.lift()
            return
        self.gardener_dialog = GardenPlansDialog(self)

    def close(self) -> None:
        if self.gardener_dialog is not None and self.gardener_dialog.winfo_exists():
            self.gardener_dialog.close()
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
                self.meta.set(value)
                self.app.notice_text(value, error=True)

        self.app.run(safe, complete, message, "Could not complete the review action.")

    def prioritize(self, job, applicable) -> bool:
        if self.poll_cancel is None:
            return False
        self.after_poll = lambda: job() if applicable() else None
        self.poll_cancel.set()
        self.meta.set("Opening the selected draft…")
        self.refresh_controls()
        return True

    def preview(self) -> None:
        row = self.rows.get(self.selected_id)
        vault, path = self.vault, self.path.get().strip()
        if not row or not path or row.status == "saved" or self.app.busy:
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
        self.plan = None
        self.show_current = False
        self.current_button.grid_remove()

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
            self.title.set(plan.title)
            self.origin.set(f"{row.origin}  ·  Verified preview")
            if not self.render_comparison(plan):
                failed("The note format needs attention before it can be saved.")
                return
            if plan.kind == "existing" and plan.current:
                self.current_button.configure(text="Full current note")
                self.current_button.grid()
            self.plan = plan
            if guarded:
                self.archive_warning = self.read_error = ""
                self.rows[row.id] = replace(item, title=plan.title, body=plan.body, verified=True,
                                            fingerprint=plan.fingerprint or item.fingerprint,
                                            suggested_preview=plan)
                self.list.item(row.id, text=self.app.fit_caption(plan.title, self.caption_width()))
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

    def render_comparison(self, plan: Preview) -> bool:
        t = self.app.t
        try:
            document, addition = resulting_note(plan)
        except ValueError:
            self.render_text((t("Proposed note text"), plan.body, ""),
                             ("", t("The note format needs attention before it can be saved."), "context"))
            return False
        action = ("Create a new note at this location." if plan.kind == "new" else
                  "Append the highlighted text at the end. Existing paragraphs are kept, and the updated date is refreshed.")
        line = self.render_text((t("Destination"), plan.path, "context"), ("", t(action), "context"),
                                (t("Complete note after saving"), document, ""))
        if addition is not None:
            # The prefix ends on a line boundary for appends. Highlight the
            # actual addition in its final location, and scroll to it.
            start = self.body.index(f"{line} + {document[:addition].count(chr(10))} lines")
            self.body.tag_add("addition", start, "end-1c")
            self.body.see(start)
        return True

    def toggle_current(self) -> None:
        plan = self.plan
        if plan is None or plan.kind != "existing" or not self.review_matches(plan):
            return
        self.show_current = not self.show_current
        if self.show_current:
            self.render_text((self.app.t("Full current note"), plan.current or self.app.t("Empty note"), "context"))
        else:
            self.render_comparison(plan)
        self.current_button.configure(text=self.app.t("Show result" if self.show_current else "Full current note"))
        self.refresh_controls()

    def approve(self) -> None:
        plan = self.plan
        row = self.rows.get(self.selected_id)
        if (plan is None or row is None or row.status == "saved" or self.app.busy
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

        self.current_button.grid_remove()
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
