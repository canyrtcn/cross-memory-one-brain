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


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m cm1b_install.desktop", description=__doc__)
    parser.add_argument("--sandbox", action="store_true", help="Use disposable app settings and vault folders")
    parser.add_argument("--login", action="store_true", help="Apply the saved sign-in preferences")
    parser.add_argument("--sandbox-smoke", action="store_true", help="Verify the packaged GUI in a disposable vault and exit")
    args = parser.parse_args()
    try:
        import tkinter as tk
        from .window import IntegrationWindow
    except ImportError:
        print("Install Python with Tk support to open CM1B.", file=sys.stderr)
        return 1
    try:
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
        from .background import instance, options
        desktop = Desktop.current()
        if args.login and not options(desktop)["login"]:
            root.destroy()
            return 0
        with instance(desktop, args.login) as first:
            if not first:
                root.destroy()
                return 0
            window = IntegrationWindow(root, desktop)
            root.update_idletasks()
            window.background.start(args.login)
            root.mainloop()
    return 0
