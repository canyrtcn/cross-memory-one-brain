"""Per-user startup settings, single-instance activation and recoverable tray visibility."""
from __future__ import annotations

from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import plistlib
from queue import Empty, SimpleQueue
import subprocess
import sys
import threading
import time
from uuid import uuid4

from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import (ReviewError, filesafe, private_directory,
                                         read_private, replace_private)

DEFAULTS = dict(login=False, hidden=False, close=False, notifications=False, pending=False, maintenance=False, connections=True)
# Existing profiles keep their choices. The sandbox never registers a login command.
FIRST_RUN = dict(DEFAULTS, login=True, hidden=True, close=True, notifications=True)
LABELS = dict(login="Start CM1B when I sign in", hidden="Start in the tray at sign-in",
              close="Close to tray", notifications="Desktop notifications",
              pending="Notify me about pending notes",
              maintenance="Notify me when maintenance finishes",
              connections="Notify me when connections need attention")
REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
REG_NAME = "CM1B Desktop"
IDENTIFIER = "com.cm1b.desktop.login"


def options(desktop):
    if desktop.sandbox:
        return DEFAULTS.copy()
    try:
        raw = read_private(desktop.state_dir / "desktop/background.json")
        if raw is None:
            return FIRST_RUN.copy()
        data = json.loads(raw)
        prefs = {k: data.get(k, default) is True for k, default in DEFAULTS.items()}
        if "notifications" not in data:
            prefs["notifications"] = prefs["pending"] or prefs["maintenance"]
        return prefs
    except (OSError, ValueError, AttributeError, ReviewError):
        return DEFAULTS.copy()


def tray_args(language):
    host = Path(__file__).with_name("tray_host.py")
    source = host.resolve().parents[2]
    if sys.platform == "win32" and source.name == "app":
        binary = source.parent / "CM1B.exe"
        if binary.is_file():
            return [str(binary), "--tray-tr" if language == "tr" else "--tray-en"]
    return [sys.executable, "-IB", "-Xutf8", str(host), language]


def launch_args(desktop):
    source = Path(__file__).resolve().parents[2]
    if source.name == "app":
        binary = {"win32": source.parent / "CM1B.exe",
                  "darwin": source.parents[1] / "MacOS/CM1B"}.get(desktop.platform, source.parent / "CM1B")
        if binary.is_file():
            return [str(binary), "--login"]
    python = Path(sys.executable).absolute()
    if desktop.platform == "win32" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    return [str(python), "-EsB", "-Xutf8", str(source / "try_setup.py"), "--login"]


def login_file(desktop, args):
    if any("\r" in arg or "\n" in arg for arg in args):
        raise ValueError("Invalid startup path.")
    if desktop.platform == "darwin":
        path = desktop.home / "Library/LaunchAgents" / (IDENTIFIER + ".plist")
        return path, plistlib.dumps(dict(Label=IDENTIFIER, ProgramArguments=args, RunAtLoad=True))
    def quote(arg):
        value = arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace(chr(96), "\\" + chr(96))
        return '"' + value.replace("%", "%%").replace("\\", "\\\\") + '"'
    command = " ".join(quote(a) for a in args)
    return (desktop.roaming / "autostart/cm1b.desktop",
            f"[Desktop Entry]\nType=Application\nName=CM1B\nExec={command}\nTerminal=false\n".encode("utf8"))


def set_login(desktop, enabled: bool, previous):
    if desktop.sandbox:
        raise ValueError("Sandbox")
    args = launch_args(desktop)
    if desktop.platform == "win32":
        import winreg
        command = subprocess.list2cmdline(args)
        if len(command) > 260:
            raise ValueError("The startup command is too long.")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY) as key:
            try:
                current, kind = winreg.QueryValueEx(key, REG_NAME)
            except FileNotFoundError:
                current = None
            if current is not None and (kind != winreg.REG_SZ or current not in (command, subprocess.list2cmdline(previous))):
                raise ValueError("Unrecognized startup entry.")
            if enabled:
                winreg.SetValueEx(key, REG_NAME, 0, winreg.REG_SZ, command)
            elif current is not None:
                winreg.DeleteValue(key, REG_NAME)
    else:
        path, content = login_file(desktop, args)
        if path.resolve() != path or path.is_symlink():
            raise ValueError("Redirected startup entry.")
        if path.exists():
            if not path.is_file() or path.read_bytes() not in (content, login_file(desktop, previous)[1]):
                raise ValueError("Unrecognized startup entry.")
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            replace_private(path, content)
        elif path.is_file():
            path.unlink()


def save(desktop, prefs):
    if desktop.sandbox:
        return
    path = private_directory(desktop.state_dir / "desktop") / "background.json"
    raw = json.loads(read_private(path) or b"{}")
    old = raw.get("command") or []
    if not isinstance(old, list) or not all(isinstance(x, str) for x in old):
        raise ValueError("Invalid startup settings.")
    args = launch_args(desktop)
    changed = prefs["login"] != bool(raw.get("login")) or (prefs["login"] and args != old)
    if changed:
        set_login(desktop, prefs["login"], old or args)
    try:
        replace_private(path, json.dumps({**raw, **prefs, "command": args if prefs["login"] else []}).encode())
    except Exception:
        if changed:
            set_login(desktop, bool(raw.get("login")), args)
        raise


def newer_than_owner(desktop, version):
    """Only called while the profile is locked. Pre-1.32.4 apps left just the update policy."""
    from .updates import version_key
    directory = desktop.state_dir / "desktop"
    try:
        receipt = read_private(directory / "instance-version")
        if receipt is not None:
            previous = receipt.decode("ascii")
        else:
            policy = json.loads(read_private(directory / "connection-updates.json") or b"{}")
            previous = policy.get("version") if isinstance(policy, dict) else None
        return isinstance(previous, str) and version_key(previous) < version_key(version)
    except (OSError, ReviewError, ValueError, RuntimeError):
        return False


@contextmanager
def instance(desktop, login, *, wait_for_exit=None):
    directory = private_directory(desktop.state_dir / "desktop")
    while True:
        lock = file_lock(filesafe(directory / "instance.lock"), timeout=0)
        try:
            lock.__enter__()
            break
        except TimeoutError:
            # Only a normal second launch raises the previous window. Showing
            # the old Integrations page behind a pending upgrade is misleading.
            waiting = wait_for_exit() if wait_for_exit is not None else None
            if waiting:
                continue
            if not login and waiting is None:
                replace_private(directory / "show", uuid4().hex.encode("ascii"))
            yield False
            return
    try:
        from .updates import ROOT, project_data
        owner = directory / "instance-version"
        replace_private(owner, project_data(ROOT)[1].encode("ascii"))
        try:
            yield True
        finally:
            filesafe(owner).unlink(missing_ok=True)
    finally:
        lock.__exit__(None, None, None)


class Background:
    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.prefs = options(app.desktop)
        self.process = None
        self.ready = False
        self.events = SimpleQueue()
        self.pending = 0
        self.write_lock = threading.Lock()
        self.notice_lock = threading.Lock()
        self.ack = threading.Event()
        self.delivered = False
        self.defer_hide = False
        self.timer = None
        self.signal = app.desktop.state_dir / "desktop/show"
        self.last_signal = self.signal.stat().st_mtime_ns if self.signal.is_file() else 0
        self.connection_notices = set()
        self.maintenance_receipt = None
        self.check_at = 0.0

    def start(self, login):
        if login and not self.prefs["login"]:
            return False
        if self.prefs["login"]:
            try:
                save(self.app.desktop, self.prefs)
            except (OSError, ReviewError, ValueError):
                self.prefs.update(login=False, hidden=False)
                self.app.notice_text("Could not update startup settings.", error=True)
        self.defer_hide = login and self.prefs["hidden"]
        if self.needs_tray():
            self.connect()
        self.tick()
        if not self.defer_hide:
            self.show()
        return True

    def needs_tray(self):
        return self.prefs["close"] or self.prefs["hidden"] or (
            sys.platform == "win32" and self.prefs["notifications"])

    def connection_review(self, keys):
        """Announce a new unresolved connection once, including after a busy-client retry."""
        self.connection_notices.intersection_update(keys)
        if (self.app.desktop.sandbox or not self.prefs["notifications"] or not self.prefs["connections"]
                or (sys.platform == "win32" and not self.ready) or not keys - self.connection_notices):
            return
        self.connection_notices.update(keys)
        self.app.worker.submit(self.notify, "connections")

    def notify(self, event):
        """Run in a worker. A failed delivery must not consume a draft notification."""
        if self.app.desktop.sandbox or not self.prefs["notifications"]:
            return False
        if event.startswith("drafts:") and not self.prefs["pending"]:
            return False
        if event == "connections" and not self.prefs["connections"]:
            return False
        if event == "maintenance" and not self.prefs["maintenance"]:
            return False
        if sys.platform != "win32":
            from .tray_host import notify
            try:
                return notify(event, self.app.language == "tr")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                return False
        process = self.process
        if not self.ready or not process:
            return False
        try:
            with self.notice_lock:
                if process is not self.process:
                    return False
                self.ack.clear()
                self.send_line(process, event)
                return self.ack.wait(4) and self.delivered and process is self.process
        except (OSError, ValueError):
            return False

    def send_line(self, process, text):
        with self.write_lock:
            process.stdin.write(text + "\n")
            process.stdin.flush()

    def connect(self):
        if self.process or self.app.desktop.sandbox:
            return
        self.ready = False
        self.deadline = time.monotonic() + 12
        try:
            process = subprocess.Popen(tray_args(self.app.language), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, encoding="utf8",
                                       creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        except OSError:
            self.failed()
            return
        self.process = process
        def receive():
            with process.stdout:
                for line in process.stdout:
                    verb = line.strip()
                    if verb in ("notice-sent", "notice-failed") and process is self.process:
                        self.delivered = verb == "notice-sent"
                        self.ack.set()
                    else:
                        self.events.put((process, verb))
            self.events.put((process, "gone"))
        threading.Thread(target=receive, daemon=True).start()

    def send(self, text):
        if self.ready and self.process:
            try:
                self.send_line(self.process, text)
            except (ValueError, OSError):
                self.failed()

    def show(self):
        self.defer_hide = False
        self.root.deiconify()
        self.root.lift()

    def failed(self):
        self.disconnect()
        self.show()
        self.app.notice_text("Tray unavailable. CM1B will stay accessible.", error=True)

    def disconnect(self):
        process, self.process = self.process, None
        self.ack.set()
        self.ready = False
        if process:
            try:
                process.stdin.close()
            except OSError:
                pass
            def finish():
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait()
            threading.Thread(target=finish, daemon=True).start()

    def stop(self):
        if self.timer:
            self.root.after_cancel(self.timer)
            self.timer = None
        self.disconnect()

    def apply(self, prefs):
        try:
            save(self.app.desktop, prefs)
        except (OSError, ValueError, ReviewError):
            self.app.notice_text("Could not update startup settings.", error=True)
            return
        self.prefs = prefs
        if self.app.desktop.sandbox:
            return
        if self.needs_tray():
            self.connect()
        else:
            self.disconnect()
        self.app.notice_text("Settings saved.")

    def hide_or_close(self):
        if self.prefs["close"] and self.ready and self.process and self.process.poll() is None:
            self.root.withdraw()
        elif self.prefs["close"] and self.process:
            self.app.notice_text("Waiting for the tray icon.")
        else:
            self.app.close()

    def update_pending(self, count):
        if self.pending != count:
            self.pending = count
            self.send(str(count))

    def check_receipt(self):
        if not self.prefs["notifications"] or not self.prefs["maintenance"] or self.app.vault is None:
            self.maintenance_receipt = None
            return
        from ..archive_schedule import _scope
        path = _scope(self.app.vault)[2] / "last-run.json"
        try:
            stamp = path.stat().st_mtime_ns
        except FileNotFoundError:
            stamp = 0
        old = self.maintenance_receipt
        self.maintenance_receipt = (path, stamp)
        if stamp and old and old[0] == path and old[1] != stamp:
            self.app.worker.submit(self.notify, "maintenance")

    def tick(self):
        self.timer = self.root.after(600, self.tick)
        try:
            stamp = self.signal.stat().st_mtime_ns if self.signal.is_file() else 0
            if stamp and self.last_signal != stamp:
                self.show()
            self.last_signal = stamp
            if time.monotonic() > self.check_at:
                self.check_at = time.monotonic() + 20
                self.check_receipt()
        except (OSError, ValueError):
            pass
        if self.process and not self.ready and time.monotonic() > self.deadline:
            self.failed()
        while True:
            try:
                process, verb = self.events.get_nowait()
            except Empty:
                break
            if process is self.process:
                self.handle(verb)

    def handle(self, verb):
        if verb == "ready":
            self.ready = True
            self.send(str(self.pending))
            self.app.updates.announce_connections()
            self.defer_hide = False
            return
        if verb == "gone":
            self.failed()
            return
        if verb == "quit":
            if self.app.busy:
                self.show()
            self.app.close()
            return
        self.show()
        if self.app.busy:
            return
        if verb in ("review", "settings"):
            self.app.open_view(getattr(self.app, verb))
        elif verb == "maintenance":
            self.app.open_view(self.app.history)
            self.root.after_idle(self.app.history.run_manual_maintenance)
        elif verb == "backup" and self.app.vault:
            from .. import maintenance
            vault = self.app.vault
            def work():
                dest = maintenance.backup_folder(vault)
                with maintenance.backup_scope(vault, dest), redirect_stdout(StringIO()):
                    return maintenance.vault_backup.backup(include_profile_state=False)[1]
            self.app.run(work, lambda code: self.app.notice_text("Backup verified." if code == 0 else
                         "Check the vault backup.", error=bool(code)), "Backing up…", "Check the vault backup.")
        elif verb == "vault" and self.app.vault:
            if sys.platform == "win32":
                os.startfile(self.app.vault)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(self.app.vault)])
