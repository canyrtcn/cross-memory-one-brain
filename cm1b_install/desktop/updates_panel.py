"""Release updates in the CM1B desktop workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from payload.scripts.review_queue import ReviewError
from .updates import ONE_DAY, RELEASES, WINDOWS, UpdateError, Updater
from .window import CARD, INK, MUTED, PAPER, RULE


class UpdatesPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, background=PAPER)
        self.app, self.root = app, app.root
        self.updater = Updater(app.desktop.state_dir, app.desktop.platform)
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.sandbox = app.desktop.sandbox is not None
        self.release = self.prepared = None
        self.future = self.check_timer = None
        self.status = tk.StringVar(value="Check for the latest stable release.")
        self.checked = tk.StringVar()
        self.version = tk.StringVar()
        self.auto = tk.BooleanVar(value=self.updater.automatic())

        px = app.px
        self.columnconfigure(0, weight=1)
        self.heading = heading = app.page_heading(self, "Updates")
        self.check_button = ttk.Button(heading, text="Check now", style="Quiet.TButton",
                                       command=lambda: self.check(manual=True))
        self.check_button.grid(row=0, column=1, rowspan=2, sticky="e")
        app.label(heading, f"Installed version {self.updater.current}", size=11, color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(px(5), 0))

        surface = tk.Frame(self, background=CARD, padx=px(22), pady=px(20),
                           highlightbackground=RULE, highlightthickness=1)
        surface.grid(row=1, column=0, sticky="ew")
        surface.columnconfigure(0, weight=1)
        app.label(surface, variable=self.version, size=22, display=True, color=INK, background=CARD).grid(
            row=0, column=0, sticky="ew")
        detail = app.label(surface, variable=self.status, size=11, color=MUTED, background=CARD)
        detail.grid(row=1, column=0, sticky="ew", pady=(px(8), px(16)))
        detail.bind("<Configure>", lambda event: app.wrap(detail, event.width))
        actions = tk.Frame(surface, background=CARD)
        actions.grid(row=2, column=0, sticky="w")
        self.install_button = ttk.Button(actions, text="Download update", style="Update.TButton",
                                          command=self.install)
        self.install_button.grid(row=0, column=0, padx=(0, px(8)))
        ttk.Button(actions, text="Release notes", style="CardQuiet.TButton", command=self.notes).grid(row=0, column=1)
        self.auto_check = ttk.Checkbutton(self, text="Automatically check for updates", variable=self.auto,
                                         command=self.toggle, style="Updates.TCheckbutton")
        self.auto_check.grid(row=2, column=0, sticky="w", pady=(px(16), px(4)))
        app.label(self, variable=self.checked, color=MUTED, size=9, background=PAPER).grid(
            row=3, column=0, sticky="w")
        self.show(None, 0)
        self.timer = None if self.sandbox else self.root.after(1200, self.periodic)

    def controls(self):
        self.check_button.state(["disabled"] if self.sandbox or self.future else ["!disabled"])
        self.auto_check.state(["disabled"] if self.sandbox or self.future else ["!disabled"])
        available = self.release is not None and self.release.asset is not None and not self.app.busy and not self.sandbox
        self.install_button.state(["!disabled"] if available else ["disabled"])
        self.install_button.configure(text="Open updated app" if self.prepared else "Download update")

    def show(self, release, checked):
        if release != self.release:
            self.prepared = None
        self.release = release
        self.version.set(f"CM1B {release.version} is available" if release else "Stable releases")
        if self.sandbox:
            message = "Update checks are paused in the sandbox."
        elif release and release.asset:
            size = release.asset.size / (1024 * 1024)
            package = "Windows x64" if release.asset.name == WINDOWS else "Source package"
            message = f"{package} · {size:.1f} MiB. Open the new app and update your connections from Integrations."
        elif release:
            message = "The release page is available. A verified package for this computer is pending."
        elif checked:
            message = "You have the latest stable release."
        else:
            message = "Check for the latest stable release."
        self.status.set(message)
        self.checked.set(datetime.fromtimestamp(checked).strftime("Last checked %x at %H:%M") if checked else "")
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
            self.status.set("Could not save the update preference. Try again.")
            return
        if self.auto.get():
            self.check()

    def check(self, *, manual=False):
        if self.sandbox or self.future:
            return
        self.future = self.worker.submit(self.updater.check, manual=manual)
        self.controls()
        if manual:
            self.status.set("Checking GitHub for updates…")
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
            self.status.set("Could not check for updates. Select Check now to retry.")
            self.controls()

    def notes(self):
        try:
            if webbrowser.open_new_tab(self.release.notes if self.release else RELEASES):
                return
        except (OSError, webbrowser.Error):
            pass
        self.status.set("Could not open the release page in your browser.")

    def install(self):
        if self.sandbox or self.app.busy or self.release is None or self.release.asset is None:
            return
        release = self.release
        ready = self.prepared
        opened = ready is not None
        if not opened and not messagebox.askokcancel(
                "Prepare CM1B update",
                f"Download and verify CM1B {release.version}?\n\n"
                "The new version opens from a separate folder. Your current app remains available for rollback. "
                "Update each connection from Integrations in the new app.",
                parent=self.root):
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
                self.status.set(error)
            elif release == self.release:
                self.prepared = prepared
                self.status.set("The new app was launched. Review your connections from Integrations." if opened else
                                "The package is ready. Open the updated app to review your connections.")

        self.app.run(work, done, "Opening the verified update…" if opened else "Downloading and verifying the update…",
                     "The update could not complete.")

    def close(self):
        for timer in (self.timer, self.check_timer):
            if timer is not None:
                self.root.after_cancel(timer)
        self.worker.shutdown(wait=False, cancel_futures=True)
