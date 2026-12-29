"""Private tray process. Its only inputs are language, counts and control verbs."""
from __future__ import annotations

from base64 import b64decode
from io import BytesIO
from pathlib import Path
from threading import Thread
import sys
import subprocess
from tempfile import TemporaryDirectory

LOGO = Path(__file__).with_name("assets") / "cm1b-app-icon.png.b64"


def notice_text(event, tr):
    if event == "test":
        return "Bildirimler açık." if tr else "Notifications are on."
    if event == "connections":
        return ("Bazı bağlantılarınızı kontrol edin. CM1B’de Bağlantılar’ı açın. Çalışmanızı bölmeden güncelleyebilirsiniz." if tr else
                "Some connections need attention. Open Integrations in CM1B to update them without closing your apps.")
    if event == "maintenance":
        return "Bakım sona erdi. Sonucu Bakım Geçmişi’nde inceleyin." if tr else (
            "Maintenance finished. See Maintenance History for the result.")
    if event.startswith("drafts:") and event[7:].isascii() and event[7:].isdecimal() and len(event) <= 16:
        n = int(event[7:])
        if n:
            return f"{n} taslak inceleme bekliyor." if tr else (
                "1 draft is ready for review." if n == 1 else f"{n} drafts are ready for review.")
    raise ValueError("Unknown notification")


def notify(event, tr, icon=None):
    """Only predefined copy and integer counts reach the desktop notification service."""
    text = notice_text(event, tr)
    if sys.platform == "win32":
        if icon is None:
            return False
        from pystray._util import win32
        handle = getattr(icon, "_icon_handle", None)
        window = getattr(icon, "_hwnd", None)
        if handle and window:
            # The pinned pystray backend registers its window with uID 0.
            # NIIF_USER | NIIF_LARGE_ICON | NIIF_RESPECT_QUIET_TIME
            import ctypes
            data = win32.NOTIFYICONDATAW(
                cbSize=ctypes.sizeof(win32.NOTIFYICONDATAW), hWnd=window, uID=0,
                uFlags=win32.NIF_INFO, szInfo=text, szInfoTitle="CM1B",
                dwInfoFlags=0x04 | 0x20 | 0x80, hBalloonIcon=handle)
            return bool(win32.Shell_NotifyIcon(win32.NIM_MODIFY, data))
        icon.notify(text, "CM1B")
    elif sys.platform == "darwin":
        subprocess.run(["/usr/bin/osascript", "-e", f'display notification "{text}" with title "CM1B"'],
                       timeout=8, check=True)
    else:
        with TemporaryDirectory(prefix="cm1b-icon-") as folder:
            path = Path(folder) / "cm1b.png"
            path.write_bytes(b64decode(LOGO.read_bytes()))
            subprocess.run(["notify-send", "--app-name=CM1B", "--icon", str(path), "CM1B", text],
                           timeout=8, check=True)
    return True


def register_sender():
    """Give the unpackaged Windows app ID a readable notification header."""
    if sys.platform != "win32":
        return
    import winreg
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\AppUserModelId\com.cm1b.desktop") as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "CM1B")
    except OSError:
        # Restricted accounts may still use the tray and receive notifications.
        pass


def main():
    from PIL import Image
    import pystray
    register_sender()
    tr = sys.argv[1] == "tr"
    image = Image.open(BytesIO(b64decode(LOGO.read_bytes()))).convert("RGBA")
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
                if value in ("test", "maintenance", "connections") or value.startswith("drafts:"):
                    try:
                        sent = notify(value, tr, icon)
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                        sent = False
                    send("notice-sent" if sent else "notice-failed")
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
