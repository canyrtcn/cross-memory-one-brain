"""Open the CM1B desktop workspace."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

from .clients import Desktop, find_clients
from .connections import integration_entry


def sandbox_desktop(root: Path) -> Desktop:
    root = root.resolve()
    desktop = Desktop(root / "home", root / "roaming", root / "local", sys.platform, {}, root)
    executables = desktop.home / ".local/bin"
    executables.mkdir(parents=True)
    suffix = ".exe" if desktop.platform == "win32" else ""
    for name in ("claude", "codex", "hermes", "agy", "opencode", "DeepSeek Harness", "openclaw"):
        (executables / (name + suffix)).touch()
    vaults = [root / "Personal Vault", root / "Project Notes"]
    for vault in vaults:
        (vault / ".obsidian").mkdir(parents=True)
    obsidian = desktop.roaming / "obsidian/obsidian.json"
    obsidian.parent.mkdir(parents=True)
    obsidian.write_text(json.dumps({"vaults": {str(i): {"path": str(v)} for i, v in enumerate(vaults)}}),
                        encoding="utf-8")
    clients = {client.kind: client for client in find_clients(desktop)}
    codex = clients["codex"]
    _, entry = integration_entry(codex, vaults[0], None)
    codex.config.parent.mkdir(parents=True)
    codex.config.write_text("[mcp_servers.cm1b]\n"
                            f"command = {json.dumps(entry['command'], ensure_ascii=False)}\n"
                            f"args = {json.dumps(entry['args'], ensure_ascii=False)}\n", encoding="utf-8")
    hermes = clients["hermes"]
    hermes.config.parent.mkdir(parents=True)
    _, entry = integration_entry(hermes, vaults[0], None)
    hermes.config.write_text(json.dumps({"mcp_servers": {"obsidian": {**entry, "enabled": False}}},
                                        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return desktop


class UpdateHandoff:
    """Reuse the incoming app's root while the previous version owns the profile."""

    def __init__(self, root, desktop):
        self.root, self.desktop = root, desktop
        self.frame = None

    def wait(self):
        import tkinter as tk
        from tkinter import ttk
        from .appearance import button_style, center_window
        from .localization import read_language, translate
        from .typography import Typography
        from .updates import ROOT, project_data
        from .window import CARD, CLAY, INK, MUTED, PAPER, RAIL, RULE, SELECTED, brand_window

        if self.frame is None:
            language = read_language(self.desktop.state_dir)
            typography = Typography(self.root)

            def px(value):
                return round(value * typography.scale)

            def t(message, **values):
                return translate(language, message, **values)

            root = self.root
            self.resume = tk.BooleanVar(root)
            self.logo = brand_window(root, px(42))
            root.configure(bg=PAPER)
            self.frame = tk.Frame(root, bg=PAPER, padx=px(24), pady=px(20))
            self.frame.pack(fill="both", expand=True)
            title = t("Switch to CM1B {version}", version=project_data(ROOT)[1])
            root.title(title)
            width = min(px(430), max(px(240), root.winfo_screenwidth() - px(100)))

            def line(parent, text, size, color=INK, *, bold=False, inset=0):
                return tk.Label(parent, bg=parent["bg"], fg=color, text=text, anchor="w",
                                font=typography.face(size, bold=bold), padx=0, pady=0,
                                wraplength=width - px(inset), justify="left")

            header = tk.Frame(self.frame, bg=PAPER)
            header.pack(fill="x")
            tk.Label(header, image=self.logo, bg=PAPER, borderwidth=0).pack(side="left", padx=(0, px(13)))
            line(header, title, 15, bold=True, inset=60).pack(fill="x")
            line(header, t("The previous version is still open."), 10, CLAY, inset=60).pack(fill="x")
            steps = tk.Frame(self.frame, bg=CARD, padx=px(14), pady=px(12),
                             highlightbackground=RULE, highlightthickness=1)
            steps.pack(fill="x", pady=(px(18), px(12)))
            steps.columnconfigure(1, weight=1)
            if sys.platform == "win32":
                first = t("Right-click the CM1B icon by the clock. If it is hidden, open the ^ menu.")
            elif sys.platform == "darwin":
                first = t("Click the CM1B icon in the menu bar at the top of your screen.")
            else:
                first = t("Open the CM1B menu in the system tray.")
            for i, message in enumerate((first, t("Choose Quit CM1B. If there is no tray icon, close the previous CM1B window."))):
                pad = (px(10) if i else 0, 0)
                line(steps, str(i + 1), 11, CLAY, bold=True).grid(row=i, column=0, sticky="nw", padx=(0, px(12)), pady=pad)
                line(steps, message, 11, inset=56).grid(row=i, column=1, sticky="ew", pady=pad)
            line(self.frame, t("Keep this window open. The new version will start automatically. "
                               "Codex and Hermes can stay open."), 10, MUTED).pack(fill="x")
            cancel = lambda: self.resume.set(False)
            style = ttk.Style(self.root)
            style.theme_use("clam")
            surfaces = ((None, RAIL, RAIL, 0), ("focus", CARD, CLAY, 2), ("active", SELECTED, SELECTED, 0))
            self.images = button_style(style, self.root, "Handoff", px(10), (px(13), px(8)),
                                       typography.face(10, bold=True), INK, surfaces, outer=PAPER)
            self.defer = ttk.Button(self.frame, text=t("Not now"), command=cancel, style="Handoff.TButton")
            self.defer.pack(anchor="e", pady=(px(14), 0))
            root.protocol("WM_DELETE_WINDOW", cancel)
            root.bind("<Escape>", lambda event: cancel())
            root.update_idletasks()
            w, h = root.winfo_reqwidth(), root.winfo_reqheight()
            x, y = (root.winfo_screenwidth() - w) // 2, (root.winfo_screenheight() - h) // 2
            root.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
            root.minsize(w, h)
            if sys.platform == "win32":
                root.attributes("-alpha", 0)
            root.deiconify()
            root.update_idletasks()
            if sys.platform == "win32":
                try:
                    center_window(root)
                finally:
                    root.attributes("-alpha", 1)
            root.lift()
        timer = self.root.after(700, self.resume.set, True)
        try:
            self.root.wait_variable(self.resume)
            return self.resume.get()
        finally:
            self.root.after_cancel(timer)

    def finish(self):
        if self.frame is not None:
            self.root.withdraw()
            self.root.unbind("<Escape>")
            self.frame.destroy()


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m cm1b_install.desktop", description=__doc__)
    parser.add_argument("--sandbox", action="store_true", help="Use disposable app settings and vault folders")
    parser.add_argument("--login", action="store_true", help="Apply the saved sign-in preferences")
    parser.add_argument("--sandbox-smoke", action="store_true", help="Verify the packaged GUI in a disposable vault and exit")
    args = parser.parse_args()
    try:
        import tkinter as tk
        from .typography import register_fonts
        from .window import IntegrationWindow
    except ImportError:
        print("Install Python with Tk support to open CM1B.", file=sys.stderr)
        return 1
    try:
        register_fonts()
        root = tk.Tk(className="CM1B")
    except tk.TclError as error:
        print(f"CM1B could not open its window. Start it in a graphical session with working Tk support. {error}",
              file=sys.stderr)
        return 1
    root.withdraw()
    if args.sandbox or args.sandbox_smoke:
        with tempfile.TemporaryDirectory(prefix="cm1b-desktop-") as path:
            from payload.scripts.review_queue import Queue

            desktop = sandbox_desktop(Path(path))
            queue = Queue(desktop.sandbox / "Personal Vault", desktop.state_dir)
            queue.add("Parser compatibility decision",
                      "Keep the existing input format during the migration.\n\n"
                      "## Verification\n\n- Replay the old fixtures against the new parser.\n"
                      "- Document the deprecation window before changing defaults.", {"kind": "local"})
            queue.add("Release documentation checklist",
                      "Check the upgrade and rollback instructions before creating a release package.",
                      {"kind": "local"})
            window = IntegrationWindow(root, desktop)
            root.update_idletasks()
            root.deiconify()
            if args.sandbox_smoke:
                root.update_idletasks()
                if not root.winfo_viewable() or root.tk.call("tk", "windowingsystem") not in ("win32", "aqua", "x11"):
                    root.destroy()
                    return 1
                print("CM1B desktop sandbox opened")
                root.after(200, window.close)
            root.mainloop()
    else:
        from .background import instance, newer_than_owner, options
        desktop = Desktop.current()
        if args.login and not options(desktop)["login"]:
            root.destroy()
            return 0
        from .updates import ROOT, launched_by_updater, project_data
        handoff = UpdateHandoff(root, desktop)

        def on_conflict():
            # A manual start of a newer package must not silently reopen the old tray app.
            if (handoff.frame is not None or launched_by_updater(desktop.state_dir, desktop.env)
                    or newer_than_owner(desktop, project_data(ROOT)[1])):
                return handoff.wait()
            return None

        with instance(desktop, args.login, wait_for_exit=None if args.login else on_conflict) as first:
            if not first:
                root.destroy()
                return 0
            handoff.finish()
            window = IntegrationWindow(root, desktop)
            root.update_idletasks()
            window.background.start(args.login)
            root.mainloop()
    return 0
