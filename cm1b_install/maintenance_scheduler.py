"""Register owned, user-scoped daily backup schedules with the host OS."""

from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
import time


def write_bytes(path: Path, content: bytes) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def owned_bytes(path: Path) -> bytes | None:
    if path.resolve() != path or path.is_symlink():
        raise ValueError("The schedule file is redirected")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def command(args: list[str], *, check: bool = True, data: str | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run(args, input=data, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=30,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if check and result.returncode:
        if Path(args[0]).name.lower() == "powershell.exe":
            known = next((line for line in result.stderr.splitlines() if line.startswith("CM1B: ")), None)
            if known:
                raise RuntimeError(known.removeprefix("CM1B: "))
            if "PSSecurityException" in result.stderr:
                raise RuntimeError("Windows PowerShell policy prevents the CM1B scheduler script from running")
        raise RuntimeError(f"{Path(args[0]).name} could not complete the user schedule operation")
    return result


def windows(operation, previous, updated, job_id):
    def wire(plan):
        return {**plan, "arguments": subprocess.list2cmdline(plan["argv"][1:])} if plan else None

    payload = {"operation": operation, "before": wire(previous), "after": wire(updated), "id": job_id}
    script = Path(__file__).with_name("maintenance_windows.ps1")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = command([str(powershell), "-NoProfile", "-NonInteractive", "-File", str(script)],
                     data=json.dumps(payload, ensure_ascii=True))
    return json.loads(result.stdout)


def _systemd_quote(arg: str) -> str:
    if any(char in arg for char in ("\r", "\n", "\x00")):
        raise ValueError("Scheduler paths cannot contain line breaks")
    value = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return '"' + value + '"'


def _paths(job_id):
    if sys.platform == "darwin":
        return (Path.home().resolve() / "Library/LaunchAgents" / f"io.cm1b.{job_id}.plist",)
    if sys.platform.startswith("linux"):
        override = Path(os.environ.get("XDG_CONFIG_HOME", ""))
        config = (override if override.is_absolute() else Path.home() / ".config").resolve()
        root = config / "systemd/user"
        return root / f"{job_id}.service", root / f"{job_id}.timer"
    raise ValueError("Daily local backups need Task Scheduler, systemd or launchd")


FREQUENCIES = ("daily", "twice_daily", "weekly", "monthly")
WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def _definition(plan, job_id):
    hour, minute = map(int, plan["time"].split(":"))
    freq = plan.get("frequency") or "daily"
    weekday = plan.get("weekday") or "Sun"
    day = int(plan.get("day") or 1)
    prefix = plan.get("description") or "CM1B daily backup"
    description = f"{prefix} {plan['owner']}"
    if sys.platform == "darwin":
        if freq == "twice_daily":
            calendar = [{"Hour": hour, "Minute": minute}, {"Hour": (hour + 12) % 24, "Minute": minute}]
        elif freq == "weekly":
            calendar = {"Weekday": WEEKDAYS.index(weekday), "Hour": hour, "Minute": minute}
        elif freq == "monthly":
            calendar = {"Day": day, "Hour": hour, "Minute": minute}
        else:
            calendar = {"Hour": hour, "Minute": minute}
        return (plistlib.dumps({
            "Label": f"io.cm1b.{job_id}", "ProgramArguments": plan["argv"],
            "StartCalendarInterval": calendar,
            "ProcessType": "Background", "Umask": 0o077,
        }),)
    exec_start = " ".join(map(_systemd_quote, plan["argv"]))
    if freq == "twice_daily":
        cal_lines = (f"OnCalendar=*-*-* {hour:02d}:{minute:02d}:00\n"
                     f"OnCalendar=*-*-* {(hour + 12) % 24:02d}:{minute:02d}:00\n")
    elif freq == "weekly":
        cal_lines = f"OnCalendar={weekday} *-*-* {hour:02d}:{minute:02d}:00\n"
    elif freq == "monthly":
        cal_lines = f"OnCalendar=*-*-{day:02d} {hour:02d}:{minute:02d}:00\n"
    else:
        cal_lines = f"OnCalendar=*-*-* {hour:02d}:{minute:02d}:00\n"
    return (
        (f"[Unit]\nDescription={description}\n"
         f"[Service]\nType=oneshot\nExecStart={exec_start}\nUMask=0077\n").encode(),
        (f"[Unit]\nDescription={description}\n"
         f"[Timer]\n{cal_lines}"
         "AccuracySec=1s\nPersistent=true\n"
         f"Unit={job_id}.service\n[Install]\nWantedBy=timers.target\n").encode(),
    )


def _unix_status(job_id):
    if sys.platform == "darwin":
        proc = command(["/bin/launchctl", "print", f"gui/{os.getuid()}/io.cm1b.{job_id}"], check=False)
        if proc.returncode:
            if "could not find service" in proc.stderr.casefold():
                return {"registered": False}
            raise RuntimeError("The macOS graphical user session is unavailable")
        path = re.search(r"(?m)^\s*path = (.+)$", proc.stdout)
        if path is None:
            raise RuntimeError("Could not verify the loaded LaunchAgent path")
        return {"registered": True, "fragment": path.group(1).strip()}
    fields = ("LoadState", "FragmentPath", "ActiveState", "UnitFileState", "DropInPaths",
              "NextElapseUSecRealtime", "LastTriggerUSec")
    proc = command(["systemctl", "--user", "show", f"{job_id}.timer", f"--property={','.join(fields)}"], check=False)
    values = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
    if "LoadState" not in values:
        raise RuntimeError("A running systemd user manager is required")
    service = command(["systemctl", "--user", "show", f"{job_id}.service", "--property=FragmentPath,DropInPaths"],
                      check=False)
    service_values = dict(line.split("=", 1) for line in service.stdout.splitlines() if "=" in line)
    if values.get("DropInPaths") or service_values.get("DropInPaths"):
        raise ValueError("A scheduler override uses this job name")
    return {"registered": values["LoadState"] != "not-found", "active": values.get("ActiveState") == "active",
            "enabled": values.get("UnitFileState") == "enabled", "service_fragment": service_values.get("FragmentPath"),
            "fragment": values.get("FragmentPath"), "next_run": values.get("NextElapseUSecRealtime") or None,
            "last_trigger": values.get("LastTriggerUSec") or None}


def _unix_deactivate(job_id, status):
    if sys.platform == "darwin":
        if status["registered"]:
            command(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/io.cm1b.{job_id}"])
            deadline = time.monotonic() + 5
            while _unix_status(job_id)["registered"]:
                if time.monotonic() > deadline:
                    raise RuntimeError("The macOS scheduler is still unloading the backup")
                time.sleep(0.1)
    else:
        command(["systemctl", "--user", "disable", "--now", f"{job_id}.timer"], check=status["active"])


def _unix_activate(job_id, paths):
    if sys.platform == "darwin":
        command(["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(paths[0])])
    else:
        command(["systemctl", "--user", "daemon-reload"])
        command(["systemctl", "--user", "enable", "--now", f"{job_id}.timer"])


def unix(operation, previous, updated, job_id):
    paths = _paths(job_id)
    recorded = tuple(map(owned_bytes, paths))
    status = _unix_status(job_id)
    for name, path in (("fragment", paths[-1]), ("service_fragment", paths[0])):
        if status.get(name) and Path(status[name]).resolve() != path:
            raise ValueError("A different scheduler definition uses this name")
    if any(item is not None for item in recorded):
        if previous is None or recorded != _definition(previous, job_id):
            raise ValueError("A different or edited scheduler job uses this name")
    elif status["registered"]:
        raise ValueError("A running scheduler job uses this name without CM1B ownership")
    if operation == "status":
        return status
    if (operation == "set" and previous == updated and status.get("active", status["registered"])
            and status.get("enabled", True)):
        return status

    expected = _definition(updated, job_id) if updated else (None,) * len(paths)
    changed = []
    inactive = False
    try:
        if status["registered"]:
            _unix_deactivate(job_id, status)
            inactive = True
        for path, before, after in zip(paths, recorded, expected):
            if owned_bytes(path) != before:
                raise ValueError("A scheduler definition changed while applying the request")
            changed.append((path, before, after))
            if after is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                write_bytes(path, after)
        if updated:
            _unix_activate(job_id, paths)
        elif sys.platform.startswith("linux"):
            command(["systemctl", "--user", "daemon-reload"])
        result = _unix_status(job_id)
        if bool(updated) != result.get("active", result["registered"]):
            raise RuntimeError("Could not verify the applied scheduler state")
        return result
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        try:
            if changed and all(owned_bytes(path) == after for path, _before, after in changed):
                _unix_deactivate(job_id, _unix_status(job_id))
            for path, before, after in reversed(changed):
                current = owned_bytes(path)
                if current not in (before, after):
                    raise RuntimeError("A schedule file changed during rollback")
                if before is None:
                    path.unlink(missing_ok=True)
                else:
                    write_bytes(path, before)
            if inactive and status.get("active", status["registered"]):
                _unix_activate(job_id, paths)
            elif sys.platform.startswith("linux"):
                command(["systemctl", "--user", "daemon-reload"])
                if inactive and status["enabled"]:
                    command(["systemctl", "--user", "enable", f"{job_id}.timer"])
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as rollback:
            raise RuntimeError(f"Schedule rollback needs review: {rollback}") from error
        raise


def scheduler(operation, previous, updated, job_id):
    implementation = windows if sys.platform == "win32" else unix
    return implementation(operation, previous, updated, job_id)
