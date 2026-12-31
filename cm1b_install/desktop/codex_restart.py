"""Opt-in switching for an identified local Codex host. Never replay a CLI invocation."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import time

import psutil

_APP_ID = "OpenAI.Codex_2p2nqsd0c76g0!App"
_FAILURES = (OSError, ValueError, RuntimeError, psutil.Error, subprocess.SubprocessError)


@dataclass(frozen=True, order=True)
class Host:
    kind: str
    pid: int
    start: float
    version: str
    # Pin consent to the particular stale launch route, including same-version rebuilds.
    previous_route: str = ""


def _windows_id(pid):
    import ctypes as ct
    k = ct.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ct.c_void_p
    handle = ct.c_void_p(k.OpenProcess(0x1000, False, pid))
    if not handle:
        raise PermissionError
    try:
        buf = ct.create_unicode_buffer(256)
        length = ct.c_uint(len(buf))
        if k.GetApplicationUserModelId(handle, ct.byref(length), buf):
            return ""
        return buf.value
    finally:
        k.CloseHandle(handle)


def _desktop(process):
    if sys.platform == "win32":
        return (_windows_id(process.pid) == _APP_ID and
                Path(process.exe()).name.lower() in ("chatgpt.exe", "codex.exe"))
    if sys.platform == "darwin":
        import plistlib
        path = Path(process.exe())
        if path.name != "Codex" or path.parent.name != "MacOS":
            return False
        with (path.parents[1] / "Info.plist").open("rb") as stream:
            return plistlib.load(stream).get("CFBundleIdentifier") == "com.openai.codex"
    return False


def _socket(home):
    return home / "app-server-control" / "app-server-control.sock"


def _app_server(args):
    """Skip known global options only. A prompt containing 'app-server' is not a host."""
    i = 1
    while i < len(args) and args[i] in ("-c", "--config", "--enable", "--disable"):
        i += 2
    return args[i+1:] if args[i:i+1] == ["app-server"] else None


def identify(client, parent, args, version, *, previous_route=""):
    label = "CLI"
    try:
        if not re.fullmatch(r"codex(?:-(?:aarch64|x86_64)-(?:apple-darwin|unknown-linux-(?:musl|gnu)|pc-windows-msvc))?(?:\.exe)?",
                            parent.name(), re.I):
            return "", None
        options = _app_server(args)
        if options is None:
            return label, None
        owner = parent.parent()
        if owner and owner.name().lower().removesuffix(".exe") in ("chatgpt", "codex") and not any(
                flag.startswith("--listen") for flag in options):
            label = "Desktop"
            if not _desktop(owner):
                return label, None
            process = owner
            # Electron's utility process can own the app server. Only the
            # outermost copy of the same packaged application owns the GUI.
            for ancestor in owner.parents():
                if ancestor.exe() != owner.exe() or not _desktop(ancestor):
                    break
                process = ancestor
            if any(arg.startswith("--type=") for arg in process.cmdline()[1:]):
                return label, None
        else:
            # Only the managed, local app-server socket for this exact Codex home.
            listeners = [a.partition("=")[2] if "=" in a else options[i+1]
                         for i, a in enumerate(options) if a.split("=")[0] == "--listen"]
            if len(listeners) != 1 or not listeners[0].startswith("unix://"):
                return label, None
            home = client.config.parent.resolve()
            configured = parent.environ().get("CODEX_HOME")
            if (Path(configured) if configured else Path.home() / ".codex").resolve() != home:
                return label, None
            path = _socket(home)
            if listeners[0] != "unix://" and Path(listeners[0][7:]) != path:
                return label, None
            # Windows AF_UNIX endpoints are reparse points. Verify the parent
            # and the connected peer, not a realpath of the socket itself.
            if path.parent.resolve(strict=True) != path.parent or path.is_symlink() or not path.exists():
                return label, None
            process = parent
        if process.username() != psutil.Process().username():
            return label, None
        return label, Host(label, process.pid, process.create_time(), version, previous_route)
    except (*_FAILURES, IndexError):
        return label, None


def targets(status, version):
    # One operation per host even when it serves more than one thread.
    by_process = {(h.kind, h.pid, h.start): h for h in status.codex_hosts
                  if h.version != version or h.previous_route}
    kinds = [h.kind for h in by_process.values()]
    if len(kinds) != len(set(kinds)) or any(k not in ("CLI", "Desktop") for k in kinds):
        return ()
    return tuple(sorted(by_process.values()))


def _process(host):
    process = psutil.Process(host.pid)
    if (process.create_time() != host.start or process.username() != psutil.Process().username()
            or not process.is_running()):
        raise PermissionError
    return process


def _connect(channel, path):
    """Only talk to a local control socket with verifiable OS peer credentials."""
    if sys.platform == "win32":
        import ctypes as ct
        # CPython for Windows has no AF_UNIX address conversion. Use the
        # Winsock ABI in afunix.h, including SIO_AF_UNIX_GETPEERPID.
        address = str(path).encode("utf-8")
        if len(address) >= 108:
            raise ValueError("Control socket path too long")
        addr = struct.pack("=H108s", 1, address)
        ws = ct.WinDLL("ws2_32", use_last_error=True)
        fd = ct.c_size_t(channel.fileno())
        if ws.connect(fd, addr, len(addr)):
            raise ConnectionError
        pid, count = ct.c_ulong(), ct.c_ulong()
        if (ws.WSAIoctl(fd, 0x58000100, None, 0, ct.byref(pid), ct.sizeof(pid),
                        ct.byref(count), None, None) or not pid.value):
            raise PermissionError
        return pid.value
    channel.settimeout(3)
    channel.connect(str(path))
    if sys.platform == "darwin":
        return channel.getsockopt(0, 2)  # SOL_LOCAL, LOCAL_PEERPID
    if hasattr(socket, "SO_PEERCRED"):
        peer = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        return struct.unpack("iII", peer)[0]
    raise PermissionError


def _reload_cli(host, client):
    """Ask the connected Codex daemon to reload its MCP configuration, never restart a job."""
    from wsproto import ConnectionType, WSConnection
    from wsproto.events import AcceptConnection, Ping, Request, TextMessage
    from wsproto.utilities import ProtocolError

    process = _process(host)
    if identify(client, process, process.cmdline(), host.version, previous_route=host.previous_route)[1] != host:
        return "changed"
    path = _socket(client.config.parent.resolve())
    connection = WSConnection(ConnectionType.CLIENT)
    deadline = time.monotonic() + 7
    with socket.socket(getattr(socket, "AF_UNIX", 1), socket.SOCK_STREAM) as channel:
        if _connect(channel, path) != host.pid or not process.is_running():
            raise PermissionError
        channel.settimeout(3)

        def send(message):
            channel.sendall(connection.send(TextMessage(data=json.dumps(message))))

        received, message, phase = 0, [], 0
        try:
            channel.sendall(connection.send(Request(host="localhost", target="/")))
            while time.monotonic() < deadline:
                chunk = channel.recv(16384)
                received += len(chunk)
                if not chunk or received > 1024 * 1024:
                    break
                connection.receive_data(chunk)
                for event in connection.events():
                    if isinstance(event, AcceptConnection) and phase == 0:
                        send({"method": "initialize", "id": 1,
                              "params": {"clientInfo": {"name": "cm1b", "version": "1"}}})
                        phase = 1
                    elif isinstance(event, Ping):
                        channel.sendall(connection.send(event.response()))
                    elif isinstance(event, TextMessage):
                        message.append(event.data)
                        if not event.message_finished:
                            continue
                        reply = json.loads("".join(message))
                        message.clear()
                        if not isinstance(reply, dict) or reply.get("id") != phase or "method" in reply:
                            continue
                        if "error" in reply or not isinstance(reply.get("result"), dict):
                            return "unsupported"
                        if phase == 1:
                            send({"method": "initialized"})
                            send({"method": "config/mcpServer/reload", "id": 2})
                            phase = 2
                        elif phase == 2:
                            return "queued"
                    else:
                        return "unsupported"
        except ProtocolError:
            return "unsupported"
    return "unverified"


@contextmanager
def _windows_session(process):
    """Register one GUI PID and its exact FILETIME. Reject services and other sessions."""
    import ctypes as ct
    from ctypes import wintypes as wt

    class Unique(ct.Structure):
        _fields_ = [("pid", wt.DWORD), ("started", wt.FILETIME)]

    class Info(ct.Structure):
        _fields_ = [("process", Unique), ("name", wt.WCHAR * 256), ("service", wt.WCHAR * 64),
                    ("kind", wt.DWORD), ("status", wt.DWORD), ("session", wt.DWORD), ("restartable", wt.BOOL)]

    def check(code):
        if code:
            raise OSError(code, "Windows restart request unavailable")

    k = ct.WinDLL("kernel32", use_last_error=True)
    rm = ct.WinDLL("rstrtmgr", use_last_error=True)
    k.OpenProcess.restype = wt.HANDLE
    handle = wt.HANDLE(k.OpenProcess(0x1000, False, process.pid))
    if not handle:
        raise PermissionError
    target, session_id = Unique(process.pid), wt.DWORD()
    try:
        values = [wt.FILETIME() for _ in range(3)]
        if (not k.GetProcessTimes(handle, ct.byref(target.started), *(ct.byref(t) for t in values))
                or not k.ProcessIdToSessionId(os.getpid(), ct.byref(session_id)) or not process.is_running()):
            raise PermissionError
    finally:
        k.CloseHandle(handle)
    key, session = ct.create_unicode_buffer(33), wt.DWORD()
    check(rm.RmStartSession(ct.byref(session), 0, key))
    try:
        check(rm.RmRegisterResources(session, 0, None, 1, ct.byref(target), 0, None))
        record, size, needed, reboot = Info(), wt.UINT(1), wt.UINT(), wt.DWORD()
        check(rm.RmGetList(session, ct.byref(needed), ct.byref(size), ct.byref(record), ct.byref(reboot)))
        if (size.value != 1 or bytes(record.process) != bytes(target) or record.kind != 1
                or record.session != session_id.value or reboot.value or not process.is_running()):
            raise PermissionError
        yield rm, session
    finally:
        rm.RmEndSession(session)


def _reopen(host):
    process = _process(host)
    if not _desktop(process):
        return "changed"
    if sys.platform == "win32":
        with _windows_session(process) as (rm, session):
            if not _desktop(_process(host)):
                return "changed"
            # No force flag. The app can veto shutdown or remain open.
            result = rm.RmShutdown(session, 0, None)
            if result and process.is_running():
                return "declined"
    elif sys.platform == "darwin":
        # NSRunningApplication.terminate requests normal app termination by PID.
        program = ("ObjC.import('AppKit'); function run(a) {"
                   "const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(Number(a[0]));"
                   "if (!app || ObjC.unwrap(app.bundleIdentifier) !== 'com.openai.codex' || !app.terminate)"
                   " throw Error('declined'); }")
        subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", program, str(host.pid)],
                       check=True, timeout=10, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    else:
        return "unsupported"
    try:
        process.wait(timeout=15)
    except psutil.TimeoutExpired:
        return "declined"
    if sys.platform == "win32":
        os.startfile("shell:AppsFolder\\" + _APP_ID)
    else:
        subprocess.run(["/usr/bin/open", "-b", "com.openai.codex"], check=True, timeout=10)
    return "opening"


def switch(desktop, client, expected, approved, *, consent=False):
    """Only the foreground confirmation may request this, never reconciliation."""
    from . import connections as c, runtime_status
    if (consent is not True or desktop.sandbox or client.kind != "codex" or not approved
            or not expected.vault or not client.installed):
        return "unsupported"
    try:
        version = c._package_version(c.setup.PKG)
        now = c.client_status(desktop, client)
        if (now != expected or now.state != "Connected" or now.upgrade_available or now.name_update
                or now.server_name != "CM1B"):
            return "changed"
        live = runtime_status.observe(desktop, [(client, now)])[0][1]
        if targets(live, version) != approved:
            return "changed"
        for host in approved:
            _process(host)
        done = []
        for host in approved:
            try:
                result = _reload_cli(host, client) if host.kind == "CLI" else _reopen(host)
            except _FAILURES:
                result = "unverified"
            if result not in ("queued", "opening"):
                return result if not done else "partial"
            done.append(result)
        return "both" if len(done) == 2 else done[0]
    except _FAILURES:
        return "changed"
