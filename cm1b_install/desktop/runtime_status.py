"""Read-only runtime evidence for Integrations, collected off the UI thread."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import re

import psutil

from . import codex_restart, connections as c
from .clients import Client
from ..maintenance import hermes_profiles


def profiles(desktop, client, status):
    """Offer only existing, enabled registrations in the selected vault. Never enroll a profile."""
    if client.kind != "hermes" or not client.installed or status.state != "Connected" or not status.vault:
        return status
    root = client.config.parent
    if root.parent.name == "profiles" or not (root / "profiles").is_dir():
        return status
    updates, issues = [], []
    try:
        folder = root / "profiles"
        if folder.resolve() != folder or folder.is_relative_to(status.vault):
            return replace(status, profile_issues=("profiles",))
        names = hermes_profiles(root)[1:]
    except (OSError, RuntimeError, ValueError):
        return replace(status, profile_issues=("profiles",))
    for name in names:
        path = folder / name / "config.yaml"
        try:
            if not path.is_file():
                continue
            if path.resolve() != path or path.is_relative_to(status.vault):
                issues.append(name)
                continue
            member = Client("hermes", "Hermes", name, path, True)
            config = c.Configuration(member)
            _, route = c.locate_connection(member, config, None)
            if not route:
                # A modified shared skill isn't an authorized migration source.
                entry = config.servers.get("obsidian")
                target = c.setup.stdio_target(entry)
                if target and target[0] == c.setup.payload_mapping(root)[0][1] and target[2] == status.vault:
                    issues.append(name)
                continue
            if not route.enabled or route.vault != status.vault:
                continue
            current = c.client_status(desktop, member)
            if (current.state != "Connected" or current.guarded_upgrade
                    or current.backup_vault not in (None, status.vault)):
                issues.append(name)
            elif current.upgrade_available:
                updates.append((member, current))
        except (OSError, RuntimeError, ValueError):
            issues.append(name)
    return replace(status, profile_updates=tuple(updates), profile_issues=tuple(issues))


def _version(script, started, shared):
    # Do not run an old package, or present an on-disk replacement as a running version.
    if not script.is_absolute() or (script not in shared and not c.setup.checkout_server(script)):
        return ""
    if script.stat().st_mtime > started:
        return ""
    with script.open("rb") as stream:
        found = re.search(rb"""^SERVER_VERSION\s*=\s*["'](\d{1,6}\.\d{1,6}\.\d{1,6})["']""",
                          stream.read(16384), re.MULTILINE)
    return found[1].decode("ascii") if found else ""


def _previous_route(script, proc, shared):
    """Compare canonical launch paths, never the human-readable release alone.

    Hermes can launch the same shared script from two different portable runtimes.
    A profile copy or a system Python alone isn't evidence of an old package.
    """
    if script not in shared:
        actual = script.resolve(strict=True)
        if actual != c.SERVER.resolve(strict=True):
            return sha256(os.fsencode(os.path.normcase(str(actual)))).hexdigest()
    try:
        exe = Path(proc.exe()).resolve(strict=True)
        runtime = exe.parent.parent if exe.parent.name == "bin" else exe.parent
        if runtime.name == "runtime":
            app = runtime.parent / "app"
            if app != c.setup.PKG.resolve() and (app / "payload/mcp/server.py").is_file():
                return sha256(os.fsencode(os.path.normcase(str(runtime)))).hexdigest()
    except (OSError, ValueError, RuntimeError, psutil.Error):
        pass
    return ""


def _live(entries):
    """Old MCP servers predate discovery receipts. Match script, owner and vault, never PID alone."""
    from .auto_connections import client_processes
    homes = {cl.config.parent for cl, _ in entries if cl.kind == "hermes"}
    shared = {c.setup.payload_mapping(home)[0][1] for home in homes}
    keys = {cl: c.connection_id(cl, s.vault) for cl, s in entries if s.vault}
    user = psutil.Process().username()
    for proc in psutil.process_iter(["name"]):
        try:
            if not (proc.info.get("name") or "").lower().startswith("python"):
                continue
            if proc.username() != user:
                continue
            args = proc.cmdline()[1:]
            if not any(arg.replace("\\", "/").endswith("/server.py") for arg in args[:3]):
                continue
            env = proc.environ()
            parsed = c.setup.stdio_target({"args": args, "env": env})
            if not parsed:
                continue
            script, _, vault = parsed
            version = _version(script, proc.create_time(), shared)
            if not version:
                continue
            parent = proc.parent()
            if not parent:
                continue
            # On Windows a venv redirector can be the immediate parent.
            if parent.name().lower().startswith("python") and str(script) in parent.cmdline():
                parent = parent.parent()
            if not parent:
                continue
            command = parent.cmdline()
            kinds = client_processes(parent.name(), command)
            token = env.get("CM1B_CONNECTION_ID")
            home = Path(env.get("HERMES_HOME") or ".")
            matches = []
            for client, status in entries:
                if status.vault != vault or status.state != "Connected":
                    continue
                if client.kind == "hermes":
                    root = client.config.parent
                    if home != root and home.parent != root / "profiles":
                        continue
                    if not token and "hermes" not in kinds and "gateway" not in command:
                        continue
                    if token and token != keys[client]:
                        child = replace(client, config=home / "config.yaml")
                        if token != c.connection_id(child, vault):
                            continue
                    label = home.name if home != root else ""
                else:
                    if token and token != keys[client]:
                        continue
                    if not token and (client.kind not in kinds or len(kinds) != 1):
                        continue
                    label = ""
                matches.append((client, label))
            if len(matches) == 1 and proc.is_running():
                client, label = matches[0]
                previous = (_previous_route(script, proc, shared)
                            if version == c._package_version(c.setup.PKG) else "")
                host = None
                if client.kind == "codex":
                    label, host = codex_restart.identify(client, parent, command, version,
                                                        previous_route=previous)
                yield client, label, version, host, previous
        except (psutil.Error, ValueError, RuntimeError, OSError, IndexError):
            continue


def observe(desktop, entries):
    """Never modify routes or use this snapshot to decide which processes to stop."""
    entries = [(cl, profiles(desktop, cl, status)) for cl, status in entries]
    evidence = {cl: [] for cl, _ in entries}
    previous = {cl: set() for cl, _ in entries}
    hosts = {cl: set() for cl, _ in entries}
    if not desktop.sandbox and desktop.home == Path.home().resolve():
        for client, label, version, host, old_route in _live(entries):
            if (label, version) not in evidence[client]:
                evidence[client].append((label, version))
            if old_route:
                previous[client].add(label)
            if host:
                hosts[client].add(host)
    return [(cl, replace(status, sessions=tuple(sorted(evidence[cl], reverse=True)),
                         previous_package=tuple(sorted(previous[cl])),
                         codex_hosts=tuple(sorted(hosts[cl]))))
            for cl, status in entries]


def refresh_profiles(desktop, client, expected):
    """Re-check membership before saving. A partial update must never trigger a restart."""
    from .auto_connections import refresh_one, _package_probe
    snapshot = profiles(desktop, client, c.client_status(desktop, client))
    if (snapshot != expected or snapshot.profile_updates != expected.profile_updates
            or snapshot.profile_issues or not snapshot.profile_updates):
        raise ValueError("Review Hermes profiles again before updating.")
    probe = _package_probe()
    for member, registration in snapshot.profile_updates:
        refresh_one(desktop, member, registration, probe=probe)
    if snapshot.upgrade_available:
        refresh_one(desktop, client, snapshot, probe=probe)
    return profiles(desktop, client, c.client_status(desktop, client))
