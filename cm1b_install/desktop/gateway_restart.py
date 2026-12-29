"""Explicit, profile-scoped Hermes restart using the local gateway v1 control channel.

Hermes' generic CLI restart can reap orphan processes and escalate a timeout
to termination. Its updater's pause-for-update instead asks the gateway to
exit when idle. A supervisor or our detached Windows helper owns the relaunch.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import socket
import struct
import subprocess
import sys
import time

import psutil


_RESULTS = ("restarted", "failed", "unsupported", "stopped", "busy", "pending")
_ERRORS = (OSError, ValueError, RuntimeError, psutil.Error)
_LIMIT = 512 * 1024


@dataclass(frozen=True)
class _Target:
    process: psutil.Process
    instance: str
    launcher: Path | None
    profiles: tuple = ()

    @property
    def scope(self):
        if len(self.profiles) < 2:
            return ""
        identity = (self.instance, self.process.pid, self.profiles)
        return sha256(json.dumps(identity).encode()).hexdigest()


@dataclass(frozen=True)
class SharedGateway:
    """Second consent is specific to one instance and its exact profile set."""
    count: int
    scope: str


class _Absent(OSError):
    """No listener at this profile's endpoint."""


def _peer(pid, expected):
    process = psutil.Process(pid)
    if process.username() != psutil.Process().username() or (expected is not None and process != expected):
        raise PermissionError("Gateway owner changed")
    if expected is None:
        args = process.cmdline()
        if ("gateway" not in args or not any(
                Path(arg).name.lower() in ("hermes", "hermes.exe", "hermes_cli.main")
                or arg.replace("\\", "/").endswith("/hermes_cli/main.py")
                for arg in args[:args.index("gateway")])):
            raise PermissionError("Unrecognized gateway process")
    return process


def _pipe(home, request, expected):
    """Hermes gateway.control_socket.windows_pipe_name, with PID-pinned overlapped I/O."""
    import _winapi as win
    import ctypes

    key = sha256(os.path.normcase(str(home)).encode()).hexdigest()[:16]
    # A local named pipe in the Win32 device namespace, never a remote share.
    name = str(PureWindowsPath("//./pipe", f"hermes-gateway-{key}"))
    try:
        # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION forbids impersonation.
        handle = win.CreateFile(name, 0xC0000000, 0, win.NULL, win.OPEN_EXISTING,
                                win.FILE_FLAG_OVERLAPPED | 0x110000, win.NULL)
    except FileNotFoundError as exc:
        raise _Absent from exc
    deadline = time.monotonic() + 7

    def complete(operation):
        ms = max(1, int((deadline - time.monotonic()) * 1000))
        if win.WaitForSingleObject(operation.event, ms) != win.WAIT_OBJECT_0:
            operation.cancel()
            operation.GetOverlappedResult(True)
            raise TimeoutError
        count, error = operation.GetOverlappedResult(False)
        if error or not count:
            raise ConnectionError
        return count

    try:
        pid = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetNamedPipeServerProcessId(ctypes.c_void_p(handle), ctypes.byref(pid)):
            raise PermissionError
        process = _peer(pid.value, expected)
        if complete(win.WriteFile(handle, request, overlapped=True)[0]) != len(request):
            raise ConnectionError
        reply = bytearray()
        while b"\n" not in reply and len(reply) <= _LIMIT:
            op, _ = win.ReadFile(handle, 4096, overlapped=True)
            count = complete(op)
            reply.extend(op.getbuffer()[:count])
        return process, reply
    finally:
        win.CloseHandle(handle)


def _unix(home, request, expected):
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(7)
        try:
            channel.connect(str(home / "gateway.sock"))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            raise _Absent from exc
        if sys.platform == "darwin":
            pid = channel.getsockopt(0, 2)  # SOL_LOCAL, LOCAL_PEERPID
        elif hasattr(socket, "SO_PEERCRED"):
            pid, _, _ = struct.unpack("iII", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        else:
            raise PermissionError
        process = _peer(pid, expected)
        channel.sendall(request)
        with channel.makefile("rb") as stream:
            return process, stream.readline(_LIMIT + 1)


def _query(home, verb, expected=None):
    request = json.dumps({"protocol": 1, "verb": verb, "id": 1}).encode() + b"\n"
    process, raw = (_pipe if os.name == "nt" else _unix)(home, request, expected)
    if len(raw) > _LIMIT or not raw.endswith(b"\n"):
        raise ValueError
    reply = json.loads(raw)
    if (not isinstance(reply, dict) or reply.get("protocol") != 1 or reply.get("id") != 1
            or reply.get("ok") is not True or not isinstance(reply.get("result"), dict)):
        raise ValueError
    return process, reply["result"]


def _windows_binary(relative):
    # Never search the current directory or execute a command from profile data.
    launcher = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / relative
    if not launcher.is_absolute() or not launcher.is_file() or launcher.resolve(strict=True) != launcher:
        raise ValueError
    return launcher


def _worker_python():
    # The desktop's portable runtime must remain replaceable while Hermes drains.
    if os.name == "nt":
        return _windows_binary("hermes-agent/.venv/Scripts/python.exe")
    return Path(sys.executable)


def _supervised(owner):
    # Hermes-generated systemd units force relaunch on 75. LaunchAgents keep
    # running on unsuccessful exits. An arbitrary external manager need not.
    return ((sys.platform == "linux" and owner == "systemd")
            or (sys.platform == "darwin" and owner == "launchd"))


def _inspect(home):
    try:
        process, info = _query(home, "identify")
    except _Absent:
        # A legacy PID file or a long-path socket pointer requires another transport.
        if any((home / file).exists() for file in ("gateway.pid", "gateway.sock.path")):
            return "unsupported", None
        return "stopped", None
    profiles = info.get("served_profiles")
    instance = info.get("instance_id")
    if (info.get("kind") != "hermes-gateway" or info.get("pid") != process.pid
            or info.get("protocol") != 1 or not isinstance(instance, str) or not instance
            or info.get("sessions_only") or info.get("parked_profiles")
            or not isinstance(profiles, list) or not profiles or len(profiles) > 256
            or not isinstance(info.get("hermes_home"), str) or Path(info["hermes_home"]) != home):
        return "unsupported", None
    members = []
    for profile in profiles:
        if not isinstance(profile, dict) or not isinstance(profile.get("home"), str):
            return "unsupported", None
        path = Path(profile["home"])
        key = profile.get("profile_id", "")
        if (not path.is_absolute() or ".." in path.parts or not isinstance(key, str)
                or (len(profiles) > 1 and not key)):
            return "unsupported", None
        members.append((os.path.normcase(str(path)), key))
    if (os.path.normcase(str(home)) not in {path for path, _ in members}
            or any(len(set(column)) != len(profiles) for column in zip(*members))):
        return "unsupported", None
    if info.get("state") != "ready":
        return "busy", None
    owner = info.get("launch_supervisor")
    launcher = None
    if os.name == "nt" and owner == "manual":
        _worker_python()
        launcher = _windows_binary("bin/hermes.exe")
    elif not _supervised(owner):
        return "unsupported", None
    target = _Target(process, instance, launcher, tuple(sorted(members)))
    # No profile filter. Hermes reports live work across the entire gateway,
    # including delegations not counted by the active agent counter.
    _, state = _query(home, "status", process)
    _, work = _query(home, "active-work", process)
    if (state.get("answering_pid") != process.pid or state.get("pid") != process.pid
            or work.get("pid") != process.pid or type(work.get("active_agents")) is not int
            or not isinstance(work.get("active_work"), list)):
        return "unsupported", None
    if state.get("restart_requested") is not False or work["active_agents"] or work["active_work"]:
        return "busy", target
    return "running", target


def gateway_status(profile: Path) -> str:
    """Return running, busy, stopped or unsupported. Call off the UI thread."""
    try:
        return _inspect(profile.resolve(strict=True))[0]
    except _ERRORS:
        return "unsupported"


def _spawn(command, env):
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    options = dict(env=env, cwd=Path(command[0]).parent, shell=False, start_new_session=os.name != "nt",
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name == "nt":
        try:
            return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
        except PermissionError:
            pass  # Some Windows jobs forbid breakaway, even for a detached child.
    return subprocess.Popen(command, creationflags=flags, **options)


def _wait_for_exit(home, process):
    # As in the Hermes Windows restart watcher, budget 120s for normal exit.
    # A task admitted between the last check and the pause can delay it. Ask
    # Hermes to withdraw a still-pending pause; never interrupt that task.
    try:
        process.wait(timeout=120)
    except psutil.TimeoutExpired:
        try:
            _, reply = _query(home, "cancel-update-pause", process)
            if reply.get("pid") == process.pid and (
                    reply.get("cancelled") is True or reply.get("plan_restored") is True):
                return "busy"
        except _ERRORS:
            pass  # Teardown may have already closed the channel.
        try:
            process.wait(timeout=120)
        except psutil.TimeoutExpired:
            return "pending"
    return None


def _handoff(home, instance, scope=""):
    """Revalidate after spawning. A closed CM1B window cannot strand a paused gateway."""
    status, target = _inspect(home)
    if status != "running":
        return status
    if target.instance != instance or target.scope != scope:
        return "busy"
    process = target.process
    try:
        _, result = _query(home, "pause-for-update", process)
    except (TimeoutError, ConnectionError):
        # A lost acknowledgement can race the planned exit. Do not repeat
        # the request or relaunch on a normal user stop (exit 0).
        if not target.launcher or process.wait(timeout=120) != 75:
            return "failed"
    else:
        if (result.get("pid") != process.pid or result.get("pausing") is not True
                or result.get("force") is not False):
            return "failed"
    if target.launcher:
        waiting = _wait_for_exit(home, process)
        if waiting:
            return waiting
        try:
            _query(home, "identify")
        except _Absent:
            if _windows_binary("bin/hermes.exe") != target.launcher:
                return "failed"
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
            # Pin even the default home against the user's sticky active_profile.
            env.update(HERMES_HOME=str(home), HERMES_SUPERVISED_CHILD="1", HERMES_GATEWAY_DETACHED="1")
            _spawn([str(target.launcher), "gateway", "run"], env)
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            _, successor = _inspect(home)
        except _ERRORS:
            continue
        if successor and successor.instance != instance and successor.process != process:
            return "restarted" if successor.profiles == target.profiles else "pending"
    return "pending"


def restart_gateway(profile: Path, *, consent: bool, shared_scope: str = "") -> str | SharedGateway:
    """One explicit confirmation per attempt. A timed-out watcher keeps its restart obligation."""
    if consent is not True:
        return "cancelled"
    try:
        home = profile.resolve(strict=True)
        status, target = _inspect(home)
        if status != "running":
            return status
        if target.scope and not shared_scope:
            return SharedGateway(len(target.profiles), target.scope)
        if target.scope != shared_scope:
            return "busy"
        command = [str(_worker_python()), "-I", "-B", str(Path(__file__).resolve()),
                   "--confirmed-restart", str(home), target.instance]
        if shared_scope:
            command.append(shared_scope)
        child = _spawn(command, os.environ.copy())
        code = child.wait(timeout=45)
        return _RESULTS[code] if 0 <= code < len(_RESULTS) else "failed"
    except subprocess.TimeoutExpired:
        return "pending"
    except _ERRORS:
        return "unsupported"


if __name__ == "__main__":
    if len(sys.argv) not in (4, 5) or sys.argv[1] != "--confirmed-restart":
        sys.exit(1)
    try:
        sys.exit(_RESULTS.index(_handoff(Path(sys.argv[2]), *sys.argv[3:])))
    except _ERRORS:
        sys.exit(1)
