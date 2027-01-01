"""Release updates in the CM1B desktop workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from subprocess import SubprocessError
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from payload.scripts.review_queue import ReviewError
from . import auto_connections
from .updates import LINUX, MACOS_ARM64, MACOS_X64, ONE_DAY, RELEASES, WINDOWS, WINDOWS_SETUP, UpdateError, Updater
from .window import CARD, INK, MUTED, PAPER, RULE


ASSET_LABELS = {
    WINDOWS_SETUP: "Windows x64 installer",
    WINDOWS: "Windows x64",
    LINUX: "Linux x64",
    MACOS_ARM64: "macOS Apple Silicon",
    MACOS_X64: "macOS Intel",
}


class UpdatesPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app, self.root = app, app.root
        self.updater = Updater(app.desktop.state_dir, app.desktop.platform)
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.sandbox = app.desktop.sandbox is not None
        self.release = self.prepared = None
        self.checked_ts = 0
        self.future = self.check_timer = None
        self.connection_deadline = 0.0
        self.status = tk.StringVar()
        self.checked = tk.StringVar()
        self.version = tk.StringVar()
        self.installed_var = tk.StringVar()
        self.auto = tk.BooleanVar(value=self.updater.automatic())

        px = app.px
        self.columnconfigure(0, weight=1)
        self.heading = heading = app.page_heading(self, "Updates")
        self.check_button = app.caption(
            ttk.Button(heading, style="Quiet.TButton", command=lambda: self.check(manual=True)),
            "Check now",
        )
        self.check_button.grid(row=0, column=1, rowspan=2, sticky="e")
        app.label(heading, variable=self.installed_var, size=11, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(px(5), 0)
        )

        surface = tk.Frame(self, background=CARD, padx=px(22), pady=px(20),
                           highlightbackground=RULE, highlightthickness=1)
        surface.grid(row=1, column=0, sticky="ew")
        surface.columnconfigure(0, weight=1)
        app.label(surface, variable=self.version, size=22, display=True, color=INK, background=CARD).grid(
            row=0, column=0, sticky="ew"
        )
        detail = app.label(surface, variable=self.status, size=11, color=MUTED, background=CARD)
        detail.grid(row=1, column=0, sticky="ew", pady=(px(8), px(16)))
        detail.bind("<Configure>", lambda event: app.wrap(detail, event.width))
        actions = tk.Frame(surface, background=CARD)
        actions.grid(row=2, column=0, sticky="w")
        self.install_button = ttk.Button(actions, text=app.t("Download update"), style="Update.TButton",
                                         command=self.install)
        self.install_button.grid(row=0, column=0, padx=(0, px(8)))
        self.notes_button = app.caption(
            ttk.Button(actions, style="CardQuiet.TButton", command=self.notes),
            "Release notes",
        )
        self.notes_button.grid(row=0, column=1)
        self.auto_check = app.caption(
            ttk.Checkbutton(self, variable=self.auto, command=self.toggle, style="Updates.TCheckbutton"),
            "Automatically check for updates",
        )
        self.auto_check.grid(row=2, column=0, sticky="w", pady=(px(16), px(4)))
        app.label(self, variable=self.checked, color=MUTED, size=9, background=PAPER).grid(
            row=3, column=0, sticky="w"
        )
        self.paths = ttk.Button(self, style="Quiet.TButton", command=self.review_paths)
        self.paths.grid(row=4, column=0, sticky="w", pady=(px(6), 0))
        self.connection_timer = None
        self.retrying = False
        self.follow = tk.BooleanVar(value=not self.sandbox and auto_connections.enabled(app.desktop))
        self.follow_check = app.caption(
            ttk.Checkbutton(self, variable=self.follow, command=self.toggle_connections, style="Updates.TCheckbutton"),
            "Keep existing MCP connections up to date",
        )
        self.follow_check.grid(row=5, column=0, sticky="w", pady=(px(12), px(3)))
        self.connection_text = tk.StringVar()
        hint = app.label(self, variable=self.connection_text, color=MUTED, size=9, background=PAPER)
        hint.grid(row=6, column=0, sticky="ew")
        hint.bind("<Configure>", lambda event: app.wrap(hint, event.width))
        self.result = None
        self.relabel()
        self.timer = None if self.sandbox else self.root.after(1200, self.periodic)

    def describe_connections(self):
        t, result = self.app.t, self.result
        if not self.follow.get():
            message = t("After clients close, back up and update MCP paths, Hermes files and standard Codex names. Review custom settings manually.")
        elif result is None:
            message = t("CM1B checks existing connections on launch and when apps refresh.")
        else:
            parts = []
            for names, template in (
                (result.updated, "Updated · {names}"),
                (result.waiting, "Automatic retry pending · {names}"),
                (result.review, "Review manually · {names}"),
            ):
                if names:
                    parts.append(t(template, names=", ".join(names)))
            message = "  •  ".join(parts) or t("No automatic changes needed.")
        if self.app.desktop.platform == "win32":
            message += " " + t("This option also keeps the archive schedule on the active Windows package.")
        self.connection_text.set(message)

    def toggle_connections(self):
        if self.sandbox:
            self.follow.set(False)
            return
        try:
            auto_connections.configure(self.app.desktop, self.follow.get())
        except (OSError, ValueError, RuntimeError, ReviewError):
            self.follow.set(auto_connections.enabled(self.app.desktop))
            self.connection_text.set(self.app.t("Could not save the update preference. Try again."))
            return
        self.result = None
        self.describe_connections()
        self.schedule_connections()
        self.announce_connections()

    def schedule_connections(self, delay=800, *, retry=False):
        if self.connection_timer is not None:
            self.root.after_cancel(self.connection_timer)
            self.connection_timer = None
        self.retrying = retry
        if self.follow.get() and not self.sandbox:
            self.connection_timer = self.root.after(delay, self.update_connections)

    def update_connections(self):
        self.connection_timer = None
        app = self.app
        if not self.follow.get() or self.sandbox:
            return
        if app.busy or app.connection_prompt is not None:
            self.schedule_connections(5000, retry=self.retrying)
            return
        if self.retrying and self.result and self.result.still_busy():
            self.schedule_connections(30000, retry=True)
            return
        entries = list(app.rows.values())
        vault = app.vault
        schedule = app.t("Archive schedule")

        def work():
            from .connections import client_status
            result = auto_connections.reconcile(app.desktop, entries)
            if vault and app.desktop.platform == "win32" and auto_connections.enabled(app.desktop):
                from ..archive_schedule import refresh_runtime
                try:
                    if refresh_runtime(vault):
                        result.updated.append(schedule)
                except TimeoutError:
                    result.waiting.append(schedule)
                    result.blockers.append(())
                except (OSError, ValueError, RuntimeError, SubprocessError, ImportError, TypeError, KeyError):
                    result.review.append(schedule)
            # The user may have repaired a connection while we waited for a client to exit.
            refreshed = [(client, client_status(app.desktop, client)) for client, _ in entries]
            from .runtime_status import observe
            return result, observe(app.desktop, refreshed)

        def done(data):
            self.result, rows = data
            if rows and (rows != entries or any(
                    (s.sessions, s.previous_package, s.codex_hosts, s.active_version, s.profile_updates, s.profile_issues) !=
                    (old.sessions, old.previous_package, old.codex_hosts, old.active_version, old.profile_updates, old.profile_issues)
                    for (_, s), (_, old) in zip(rows, entries))):
                app.set_rows(rows)
            self.describe_connections()
            if self.result.waiting:
                delay = 30000 if all(self.result.blockers) else 120000
                self.schedule_connections(delay, retry=True)
            elif self.pending_paths() and not self.result.review:
                self.connection_text.set(app.t("Check the last tool discovery in Integrations."))

        app.run(work, done, "", "Automatic connection update stopped. Review connections.")

    def relabel(self):
        self.describe_connections()
        self.installed_var.set(self.app.t("Installed version {version}", version=self.updater.current))
        self.show(self.release, self.checked_ts)

    def pending_paths(self):
        return [item for item, (client, status) in self.app.rows.items()
                if client.installed and (
                    status.state in ("Needs repair", "Check settings") or
                    ((status.upgrade_available or status.name_update or status.needs_switch
                      or status.profile_updates or status.profile_issues) and status.vault in self.app.vaults))]

    def announce_connections(self):
        # Give the automatic pass a chance to fix a stale route before notifying.
        if self.app.busy or (self.connection_timer is not None and not self.retrying):
            return
        rows = self.app.rows
        pending = {(rows[i][0].kind, rows[i][0].config) for i in self.pending_paths()
                   if rows[i][1].state != "Disabled"}
        self.app.background.connection_review(pending)

    def review_paths(self):
        # Navigate to the saved vault. Only the existing, verified per-client
        # action may edit a profile, including a disabled or guarded connection.
        items = self.pending_paths()
        if not items or self.app.busy:
            return
        app = self.app
        # Keep every pending client reachable even when the first one is guarded.
        selected = app.selected() if app.active_view is app.integrations else None
        if selected and selected[0] in items:
            item = items[(items.index(selected[0]) + 1) % len(items)]
        else:
            item = next((i for i in items if app.rows[i][1].vault == app.vault), items[0])
        app.open_view(app.integrations)
        app.apps.selection_set(item)
        app.apps.focus(item)
        app.apps.see(item)
        saved = app.rows[item][1].vault
        if saved in app.vaults:
            app.set_vault(saved)
        app.render_controls()

    def controls(self):
        self.announce_connections()
        pending = self.pending_paths()
        if pending:
            self.paths.configure(text=self.app.t("Review connections ({count})", count=len(pending)))
            self.paths.state(["disabled"] if self.app.busy else ["!disabled"])
            self.paths.grid()
        else:
            self.paths.grid_remove()
        self.check_button.state(["disabled"] if self.sandbox or self.future else ["!disabled"])
        self.follow_check.state(["disabled"] if self.sandbox or self.app.busy else ["!disabled"])
        self.auto_check.state(["disabled"] if self.sandbox or self.future else ["!disabled"])
        managed_block = self.updater.install_kind in ("deb", "mounted_dmg", "translocated")
        available = (
            self.release is not None
            and self.release.asset is not None
            and not managed_block
            and not self.app.busy
            and not self.sandbox
        )
        self.install_button.state(["!disabled"] if available else ["disabled"])
        self.install_button.configure(text=self.app.t("Open updated app" if self.prepared else "Download update"))

    def show(self, release, checked):
        t = self.app.t
        if release != self.release:
            self.prepared = None
        self.release = release
        self.checked_ts = checked
        self.version.set(t("CM1B {version} is available", version=release.version) if release else t("Stable releases"))
        if self.sandbox:
            message = t("Update checks are paused in the sandbox.")
        elif release and release.asset:
            size = release.asset.size / (1024 * 1024)
            package = t(ASSET_LABELS.get(release.asset.name, "Source package"))
            if self.updater.install_kind == "deb":
                deb_arch = "arm64" if self.updater.machine.lower() in ("arm64", "aarch64") else "x64"
                message = t(
                    "CM1B is installed via .deb package. Download CM1B-Linux-{arch}.deb from Releases "
                    "and run: sudo apt install ./CM1B-Linux-{arch}.deb",
                    arch=deb_arch,
                )
            elif self.updater.install_kind == "mounted_dmg":
                message = t("Drag CM1B.app from the mounted disk image into /Applications before updating.")
            elif self.updater.install_kind == "translocated":
                message = t("Move CM1B.app into /Applications before preparing an update.")
            elif release.asset.name == WINDOWS_SETUP:
                message = t(
                    "{package} · {size:.1f} MiB. Install the new version alongside your current one.",
                    package=package, size=size,
                )
            else:
                message = t(
                    "{package} · {size:.1f} MiB. Open the new app and review remaining connections in Integrations.",
                    package=package, size=size,
                )
        elif release:
            message = t("The release page is available. A verified package for this computer is pending.")
        elif checked:
            message = t("You have the latest stable release.")
        else:
            message = t("Check for the latest stable release.")
        self.status.set(message)
        if checked:
            stamp = datetime.fromtimestamp(checked).strftime("%d.%m.%Y %H:%M" if self.app.language == "tr" else "%Y-%m-%d %H:%M")
            self.checked.set(t("Last checked {stamp}", stamp=stamp))
        else:
            self.checked.set("")
        if self in getattr(self.app, "navigation", {}):
            self.app.navigation[self].configure(text="Updates (1)" if release else "Updates")
        self.controls()

    def periodic(self):
        self.timer = self.root.after(ONE_DAY * 1000 // 24, self.periodic)
        self.check()

    def toggle(self):
        try:
            self.updater.configure(self.auto.get())
        except (OSError, ValueError, ReviewError):
            self.auto.set(self.updater.automatic())
            self.status.set(self.app.t("Could not save the update preference. Try again."))
            return
        if self.auto.get():
            self.check()

    def check(self, *, manual=False):
        if self.sandbox or self.future:
            return
        self.future = self.worker.submit(self.updater.check, manual=manual)
        self.controls()
        if manual:
            self.status.set(self.app.t("Checking GitHub for updates…"))
        self.check_timer = self.root.after(80, self.finish_check)

    def finish_check(self):
        if not self.future.done():
            self.check_timer = self.root.after(80, self.finish_check)
            return
        checked, self.future = self.future, None
        self.check_timer = None
        try:
            self.show(*checked.result())
        except (OSError, ValueError, ReviewError, UpdateError, OverflowError):
            self.status.set(self.app.t("Could not check for updates. Select Check now to retry."))
            self.controls()

    def notes(self):
        try:
            if webbrowser.open_new_tab(self.release.notes if self.release else RELEASES):
                return
        except (OSError, webbrowser.Error):
            pass
        self.status.set(self.app.t("Could not open the release page in your browser."))

    def install(self):
        if self.sandbox or self.app.busy or self.release is None or self.release.asset is None:
            return
        t = self.app.t
        release = self.release
        ready = self.prepared
        opened = ready is not None
        if not opened:
            confirm_body = (
                t(
                    "Download and verify the CM1B {version} installer?\n\n"
                    "Setup installs the new version in a separate folder. Open connections keep using the previous version.",
                    version=release.version,
                )
                if release.asset.name == WINDOWS_SETUP
                else t(
                    "Download and verify CM1B {version}?\n\n"
                    "The new version opens from a separate folder. Your current app remains available for rollback. "
                    "Check Integrations for any connections still awaiting review.",
                    version=release.version,
                )
            )
            if release.asset.name == WINDOWS_SETUP:
                confirm_body += "\n\n" + t("Keep working. When ready, open the new CM1B from the Start menu and check Integrations.")
            if not messagebox.askokcancel(t("Prepare CM1B update"), confirm_body, parent=self.root):
                return

        def work():
            try:
                if opened:
                    self.updater.open(ready)
                    return ready, ""
                return self.updater.prepare(release), ""
            except UpdateError as error:
                return None, str(error)

        def done(result):
            prepared, error = result
            if error:
                self.status.set(t(error))
            elif release == self.release:
                self.prepared = prepared
                if not opened:
                    message = "The package is ready. Open the updated app to review your connections."
                elif release.asset.name == WINDOWS_SETUP:
                    message = "Setup started. Connected apps can stay open. When ready, exit this CM1B window and open the new version from Start."
                else:
                    message = ("Connected apps can stay open. Exit this CM1B version when ready. "
                               "Keep the old folder until you check your connections and schedules.")
                self.status.set(t(message))

        self.app.run(work, done, "Opening the verified update…" if opened else "Downloading and verifying the update…",
                     "The update could not complete.")

    def close(self):
        for timer in (self.timer, self.check_timer, self.connection_timer):
            if timer is not None:
                try:
                    self.root.after_cancel(timer)
                except tk.TclError:
                    pass
        self.worker.shutdown(wait=False, cancel_futures=True)
