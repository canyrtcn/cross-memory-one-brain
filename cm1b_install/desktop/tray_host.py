"""Private tray process. Its only inputs are language, counts and control verbs."""
from __future__ import annotations

from base64 import b64decode
from io import BytesIO
from pathlib import Path
from threading import Thread
import sys


def main():
    from PIL import Image
    import pystray
    tr = sys.argv[1] == "tr"
    image = Image.open(BytesIO(b64decode(Path(__file__).with_name("assets").joinpath(
        "cm1b-app-icon.png.b64").read_bytes()))).convert("RGBA")
    image.thumbnail((64, 64))
    count = 0

    def send(verb):
        print(verb, flush=True)

    def action(verb):
        return lambda icon, item: send(verb)

    def item(en, turkish, verb, **kw):
        return pystray.MenuItem(turkish if tr else en, action(verb), **kw)

    def pending(_):
        return ("Bekleyen notlar" if tr else "Pending Notes") + (f" ({count})" if count else "")

    menu = pystray.Menu(
        item("Open CM1B", "CM1B’yi aç", "open", default=True),
        pystray.MenuItem(pending, action("review")),
        item("Open vault", "Kasayı aç", "vault"),
        pystray.Menu.SEPARATOR,
        item("Archive maintenance", "Arşiv bakımı", "maintenance"),
        item("Back up now", "Şimdi yedekle", "backup"),
        item("Settings", "Ayarlar", "settings"),
        pystray.Menu.SEPARATOR,
        item("Quit CM1B", "Tamamen çık", "quit"),
    )
    icon = pystray.Icon("CM1B", image, "CM1B", menu)

    def watch():
        nonlocal count
        try:
            for line in sys.stdin:
                value = line.strip()
                if value == "quit":
                    break
                if value == "maintenance":
                    message = "Bakım tamamlandı." if tr else "Maintenance finished."
                    if icon.HAS_NOTIFICATION:
                        icon.notify(message, "CM1B")
                    elif sys.platform == "darwin":
                        import subprocess
                        subprocess.run(["/usr/bin/osascript", "-e",
                                        f'display notification "{message}" with title "CM1B"'], timeout=8)
                    else:
                        import subprocess
                        subprocess.run(["notify-send", "CM1B", message], timeout=8)
                if value.isdecimal():
                    count = int(value)
                    icon.title = f"CM1B ({count})" if count else "CM1B"
                    if icon.HAS_MENU:
                        icon.update_menu()
        finally:
            icon.stop()

    def connected(icon):
        try:
            icon.visible = True
            if sys.platform.startswith("linux") and not icon.HAS_MENU:
                if not getattr(icon, "_systray_manager", None):
                    raise RuntimeError("No XEmbed tray.")
            if sys.platform == "win32":
                from ctypes import windll
                if not windll.user32.FindWindowW("Shell_TrayWnd", None):
                    raise RuntimeError("No Explorer tray.")
            send("ready")
            Thread(target=watch, daemon=True).start()
        except Exception:
            icon.stop()

    icon.run(setup=connected)


if __name__ == "__main__":
    main()
