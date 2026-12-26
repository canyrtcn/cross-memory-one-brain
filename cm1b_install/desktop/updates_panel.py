"""Release updates in the CM1B desktop workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from payload.scripts.review_queue import ReviewError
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
        self.relabel()
        self.timer = None if self.sandbox else self.root.after(1200, self.periodic)

    def relabel(self):
        self.installed_var.set(self.app.t("Installed version {version}", version=self.updater.current))
        self.show(self.release, self.checked_ts)

    def controls(self):
        self.check_button.state(["disabled"] if self.sandbox or self.future else ["!disabled"])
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
                    "{package} · {size:.1f} MiB. Run the verified installer to upgrade CM1B in place and keep your shortcuts.",
                    package=package, size=size,
                )
            else:
                message = t(
                    "{package} · {size:.1f} MiB. Open the new app and update your connections from Integrations.",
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
                    "The installer upgrades this installation in place while keeping your Obsidian vaults, settings, and shortcuts intact.",
                    version=release.version,
                )
                if release.asset.name == WINDOWS_SETUP
                else t(
                    "Download and verify CM1B {version}?\n\n"
                    "The new version opens from a separate folder. Your current app remains available for rollback. "
                    "Update each connection from Integrations in the new app.",
                    version=release.version,
                )
            )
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
                self.status.set(t("The new app was launched. Review your connections from Integrations." if opened else
                                  "The package is ready. Open the updated app to review your connections."))

        self.app.run(work, done, "Opening the verified update…" if opened else "Downloading and verifying the update…",
                     "The update could not complete.")

    def close(self):
        for timer in (self.timer, self.check_timer):
            if timer is not None:
                try:
                    self.root.after_cancel(timer)
                except tk.TclError:
                    pass
        self.worker.shutdown(wait=False, cancel_futures=True)
