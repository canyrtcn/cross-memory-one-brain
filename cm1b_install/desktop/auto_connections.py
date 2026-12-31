"""Verified desktop upgrades of existing MCP routes. Never start or stop a client."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import ReviewError, filesafe, private_directory, read_private, replace_private
from tools.release_manifest import check_manifest

from . import connections as c
from .updates import install_kind, version_key

# Match executable names and launcher entry points, not words in prompts, cwd or
# project paths. Claude Code and Desktop can both use a process called claude.
_NAMES = {
    "hermes": ("hermes", "hermes-agent", "hermes_cli", "hermes-gateway", "hermes agent"),
    "openclaw": ("openclaw", "openclaw-gateway", "openclaw-node"),
    "claude-code": ("claude", "claude-code", "claude code"),
    "claude-desktop": ("claude", "claude desktop"),
    "codex": ("codex", "chatgpt"),
    "antigravity": ("agy", "antigravity", "google antigravity"),
    "opencode": ("opencode", "opencode-desktop"),
    "deepseek": ("deepseek", "deepseek harness", "deepseek-harness", "dsh"),
}
_RUNNER = re.compile(r"(?:pythonw?[\d.]*|node(?:js)?|bun|deno|electron|npx|uvx?|bash|sh|zsh|cmd|pwsh|powershell)$")
_PYTHON = re.compile(r"pythonw?(?:\d+(?:\.\d+)*)?(?:\.exe)?$", re.I)
_CODEX_CLI = re.compile(r"codex(?:-(?:aarch64|x86_64)-(?:apple-darwin|unknown-linux-(?:musl|gnu)|pc-windows-msvc))?$")


class Hosts(set):
    """Retain only the process identities needed to notice a waiting host exiting."""

    def __init__(self):
        super().__init__()
        self.by_host = {}
        self.jobs = set()
        self.uncertain = set()

    def track(self, key, process):
        self.by_host.setdefault(key, []).append(process)


class Busy(Exception):
    def __init__(self, blockers=()):
        self.blockers = tuple(blockers)


@dataclass
class Result:
    updated: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    blockers: list[tuple] = field(default_factory=list, repr=False)

    def still_busy(self):
        # A process handle is just a PID and its start time. No retained cmdlines,
        # extra worker, full inventory scan or manifest read on a quiet retry.
        if not self.blockers:
            return False
        import psutil
        try:
            return all(any(p.is_running() for p in group) for group in self.blockers)
        except (OSError, psutil.Error):
            return False


def _name(value):
    name = value.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat|m?js|cjs|pyw?)$", "", name)


def _kinds(name):
    name = _name(name)
    # These helpers don't own MCP registrations. The sandbox service can
    # outlive every session and deny username/command-line inspection.
    if name in ("codex-windows-sandbox-service", "codex-code-mode-host"):
        return set()
    if name in ("claude-code", "claude code"):
        return {"claude-code"}
    if name == "claude desktop" or name.startswith("claude helper"):
        return {"claude-desktop"}
    return {kind for kind, labels in _NAMES.items()
            if any(name == label or name.startswith((label + " helper", label + "-", label + "."))
                   for label in labels)}


def client_processes(name, argv):
    """Recognize a native client, Python module, CLI shim or background gateway."""
    found = _kinds(name)
    if _RUNNER.fullmatch(_name(name)):
        for token in argv[1:]:
            if token.lower() in ("-c", "-e", "-command", "/c"):
                break
            if token.startswith("-"):
                continue
            path = token.lower().replace("\\", "/")
            found |= _kinds(path)
            for pkg, kind in (("@anthropic-ai/claude-code", "claude-code"), ("@openai/codex", "codex"),
                              ("openclaw", "openclaw"), ("hermes_cli", "hermes"),
                              ("hermes-agent", "hermes"), ("opencode-ai", "opencode")):
                if "/" + pkg + "/" in "/" + path:
                    found.add(kind)
            if _name(path) not in ("run", "tool", "exec"):
                break
    return found


def _job_kind(name, args):
    """Identify only explicit single-run commands, never search prompt text."""
    if _name(name) in ("node", "nodejs", "bun", "npx") and len(args) > 1:
        name, args = args[1], args[1:]
    if len(args) < 2:
        return None
    executable, command = _name(name), args[1]
    if _CODEX_CLI.fullmatch(executable) and command in ("exec", "e"):
        return "codex"
    if (executable in ("claude", "claude-code") or
            name.replace("\\", "/").endswith("/@anthropic-ai/claude-code/cli.js")) and command in ("-p", "--print"):
        return "claude-code"
    if executable == "opencode" and command == "run":
        return "opencode"
    if executable == "agy" and command in ("-p", "--print"):
        return "antigravity"
    return None


def running():
    """Only retain client types and server paths. Never persist a process list."""
    import psutil

    kinds, scripts = Hosts(), set()
    user = psutil.Process().username()
    for process in psutil.process_iter(["name"]):
        name = process.info["name"]
        if not name or process.pid == os.getpid():
            continue
        native = _kinds(name)
        wrapper = _RUNNER.fullmatch(_name(name))
        if not native and not wrapper:
            continue
        try:
            if process.username() != user:
                continue
            can_run_job = _CODEX_CLI.fullmatch(_name(name)) or _name(name) in ("claude", "claude-code", "opencode", "agy")
            args = process.cmdline() if wrapper or can_run_job else ()
            found = client_processes(name, args)
            job = _job_kind(name, args)
            if job in found:
                kinds.jobs.add((job, process.pid))
                if job == "claude-code":
                    found.discard("claude-desktop")
            for kind in found:
                kinds.add(kind)
                kinds.track(kind, process)
            for arg in args[1:] if wrapper else ():
                if _name(arg) == "server" and Path(arg).is_absolute():
                    scripts.add(Path(arg))
                    kinds.track(Path(arg), process)
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, PermissionError):
            # Unknown wrapper identity cannot prove that a host is idle.
            # Preserve the conservative automatic path. Explicit refresh_one
            # works independently and never writes to the running runtime.
            kinds.update(native or _NAMES)
            kinds.uncertain.update(native or _NAMES)
    return kinds, scripts


def _quiet(client, route, *, path_only=False):
    try:
        kinds, scripts = running()
    except (OSError, ImportError, RuntimeError) as error:
        raise Busy from error
    managed = c.managed_hermes(client, route)
    if client.kind in kinds or (managed and route.script in scripts):
        hosts = getattr(kinds, "by_host", {})
        blockers = list(hosts.get(client.kind, ()))
        # Single-run jobs keep their existing MCP process. Don't let one
        # hold the retry timer open after the desktop app has exited.
        if path_only and not managed and isinstance(kinds, Hosts):
            if client.kind in kinds.uncertain:
                raise Busy
            if blockers:
                blockers = [p for p in blockers if (client.kind, p.pid) not in kinds.jobs]
                if not blockers:
                    return
        if managed:
            blockers.extend(hosts.get(route.script, ()))
        raise Busy(blockers)


def _digest(data):
    return sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _key(desktop):
    return desktop.state_dir / "desktop" / "connection-updates.json"


def _load(desktop):
    obj = json.loads(read_private(_key(desktop)) or b"{}")
    if not isinstance(obj, dict):
        raise ValueError("Invalid connection update settings")
    return obj


def enabled(desktop):
    try:
        if read_private(_key(desktop)) is None:
            return desktop.sandbox is None
        return _load(desktop).get("enabled") is True
    except (OSError, ValueError, ReviewError):
        return False


def _save(desktop, value):
    path = _key(desktop)
    private_directory(path.parent)
    replace_private(path, (json.dumps(value, sort_keys=True) + "\n").encode())


def _lock(desktop):
    path = private_directory(_key(desktop).parent)
    return file_lock(filesafe(path / "connection-updates.lock"), timeout=2)


def _initial(manifest):
    return {"enabled": True, "version": manifest["version"], "target": _target(),
            "enroll": True, "routes": {}, "runtime": {}}


def configure(desktop, enable):
    with _lock(desktop):
        policy = _load(desktop)
        if not enable:
            _save(desktop, {**policy, "enabled": False})
            return
        manifest = check_manifest(c.setup.PKG)
        _check_version(policy, manifest["version"])
        _save(desktop, _initial(manifest))


def _target(server=None):
    return sha256(os.path.normcase(str(server or c.SERVER)).encode()).hexdigest()


def _active_rebuild(policy, version):
    """Accept a same-version rebuild only in the active Windows launcher slot.

    An arbitrary folder with the same version must not take over connections.
    The previous target must also belong to this very installation.
    """
    app = c.setup.PKG
    slot = app.parent
    versions = slot.parent
    if app.name != "app" or versions.name != "versions" or app.resolve() != app:
        return False
    try:
        launcher = (versions.parent / "CM1B.exe").read_bytes()
        if (slot.name != f"{version}-{sha256(launcher).hexdigest()[:16]}"
                or launcher != (slot / "CM1B.exe").read_bytes()):
            return False
        return any(re.fullmatch(re.escape(version) + "-[0-9a-f]{16}", old.name)
                   and old.resolve() == old and old.is_dir()
                   and _target(old / "app" / c.SERVER.relative_to(app)) == policy["target"]
                   for old in versions.iterdir())
    except (OSError, ValueError):
        return False


def _signature(route):
    parts = (route.name, route.entry["command"], str(route.script))
    return sha256("\0".join(parts).encode()).hexdigest()


def _check_version(policy, version):
    """A stale desktop must not move a profile back, even on a manual refresh."""
    if "version" not in policy:
        return
    current, previous = version_key(version), version_key(policy["version"])
    if (current < previous or (current == previous and policy.get("target") != _target()
                              and not _active_rebuild(policy, version))):
        raise ValueError("Review package location or version")


def _known(path, data, approved):
    if data is None:
        return False
    name = path.relative_to(c.setup.PKG).as_posix()
    return _digest(data) in approved.get(name, ())


def _plain_codex_key(client, config, route):
    """Only migrate a standard registration, never custom permissions or named tool rules."""
    if client.kind != "codex" or route.name != "cm1b":
        return False
    entry = route.entry
    allowed_env = {"OBSIDIAN_LIVE_CAPTURE", "OBSIDIAN_READ_ONLY", "CM1B_CONNECTION_ID"}
    if (set(entry) - {"command", "args", "env", "enabled"}
            or set(entry.get("env", {})) - allowed_env
            or entry["args"] != ["-B", str(route.script), "--vault", str(route.vault)]):
        return False
    try:
        rules = client.config.parent / "AGENTS.md"
        text = (c.setup.read_existing(rules) or b"").decode("utf-8-sig")
        if re.search(r"(?i)mcp__cm1b__|cm1b[/.:]obsidian_|mcp_servers[.]\W*cm1b", text):
            return False
        # The TOML editor confirms that only the key changes. A second use
        # outside its table headers can be a reference to an external rule.
        config.codex_display_name()
        return not re.search(r"(?i)mcp__cm1b__|cm1b[/.:]obsidian_", config.text)
    except (ValueError, OSError):
        return False


def _plan(client, config, route, approved, *, rename=False, link_only=False):
    """Update managed files and the launcher in one reversible transaction."""
    changes = []
    if c.managed_hermes(client, route):
        for source, dest in c.managed_runtime(client):
            current, incoming = c.setup.read_existing(dest), source.read_bytes()
            if current == incoming:
                continue
            if current is not None and not _known(source, current, approved):
                raise ValueError("Modified Hermes runtime")
            changes.append(c.setup.FileChange(dest, current, incoming))
        if link_only:
            # A running gateway can import a skill helper lazily. Never replace
            # that runtime under its feet. Only future launches use the package.
            changes.clear()
            server = c.SERVER
        else:
            server = route.script
    else:
        server = c.SERVER
    _, index, _ = c.setup.stdio_target(route.entry)
    args = list(route.entry["args"])
    args[index] = str(server)
    env = {**route.entry.get("env", {}), "CM1B_CONNECTION_ID": c.connection_id(client, route.vault)}
    entry = {**route.entry, "command": str(c.integration_python()), "args": args, "env": env}
    if rename or entry != route.entry:
        after = config.codex_display_name(entry) if rename else config.edit(route.name, entry)
        if after != config.before:
            changes.append(c.setup.FileChange(client.config, config.before, after))
    return changes, entry


def _current(client):
    config = c.Configuration(client)
    _, route = c.locate_connection(client, config, None)
    return config, route


def _guard(client, route, vault):
    if (not route or not route.enabled or route.vault != vault or c.guarded_profile(client)
            or client.config.is_relative_to(vault) or c.backup_vault(client) not in (None, vault)
            or not _PYTHON.fullmatch(Path(route.entry["command"]).name)
            or {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"} & {k.upper() for k in route.entry.get("env", {})}):
        raise ValueError("Review connection")
    if c.managed_hermes(client, route):
        home = client.config.parent
        if vault.is_relative_to(home) or c.setup.PKG.is_relative_to(home) or home.is_relative_to(c.setup.PKG):
            raise ValueError("Overlapping directories")


def _probe():
    # Always run the new package, never a command or script from a client profile.
    with tempfile.TemporaryDirectory(prefix="cm1b-upgrade-") as tmp:
        cmd = [str(c.integration_python()), "-B", str(c.setup.PKG / "verify.py"), "--vault", tmp,
               "--vault-only", "--mcp-server", str(c.SERVER)]
        # A host may inject its own Python version and site-packages into child processes.
        clean = {"PYTHONPATH": "", "PYTHONHOME": "", "PYTHONNOUSERSITE": "1"}
        if c.setup.command_output(cmd, overrides=clean).returncode:
            raise RuntimeError("Package verification failed")


def _update(desktop, client, vault, approved, policy, probe):
    vault = c.validate_vault(desktop, vault)
    if desktop.sandbox and not client.config.resolve().is_relative_to(desktop.sandbox):
        raise ValueError("Outside sandbox")
    with c.integration_locks(desktop, client, vault):
        config, route = _current(client)
        _guard(client, route, vault)
        key = c.connection_id(client, vault)
        saved = policy["routes"].get(key)
        if saved != _signature(route):
            # Adopt recognized servers on enrollment. Never follow a changed route.
            if c.needs_upgrade(client, route):
                if saved or not policy.get("enroll"):
                    raise ValueError("Changed route")
                if not _known(c.SERVER, c.setup.read_existing(route.script), approved):
                    raise ValueError("Unrecognized server")
            policy["routes"][key] = _signature(route)
        rename = _plain_codex_key(client, config, route)
        # Older upgrades changed the path but omitted the profile-scoped discovery ID.
        # Never edit a protected legacy Codex registration merely to add diagnostics.
        if (not rename and not c.needs_upgrade(client, route)
                and (route.entry.get("env", {}).get("CM1B_CONNECTION_ID") == key
                     or (client.kind == "codex" and route.name == "cm1b"))):
            return False
        changes, expected = _plan(client, config, route, approved, rename=rename)
        expected_name = "CM1B" if rename else route.name
        if not changes:
            return False
        path_only = not rename and len(changes) == 1 and changes[0].path == client.config
        _quiet(client, route, path_only=path_only)
        probe()
        _quiet(client, route, path_only=path_only)

        def verified():
            _, actual = _current(client)
            if (not actual or actual.name != expected_name or actual.entry != expected
                    or actual.vault != vault or not actual.enabled
                    or c.needs_upgrade(client, actual)):
                raise RuntimeError("Connection verification failed")
            _quiet(client, actual, path_only=path_only)

        _guard(client, route, vault)
        if rename and not _plain_codex_key(client, config, route):
            raise ValueError("Codex rules changed")
        if c.setup.read_existing(client.config) != config.before:
            raise ValueError("Profile changed")
        try:
            c.setup.apply_install(None, [], changes, None, set(), [], None, verified)
        except RuntimeError as error:
            # The installer wraps callback errors after rolling its changes back.
            if isinstance(error.__cause__, Busy) and all(
                    c.setup.read_existing(item.path) == item.before for item in changes):
                raise Busy from error
            raise
        policy["routes"][key] = _signature(_current(client)[1])
        return True


def _package_probe():
    verified = None

    def probe():
        nonlocal verified
        if verified is None:
            verified = False
            _probe()
            verified = True
        if not verified:
            raise RuntimeError("Package verification failed")
    return probe


def refresh_batch(desktop, entries, batch):
    """Individually validate and roll back each saved connection. No restarts."""
    updated, skipped = [], []
    probe = _package_probe()
    for client, status in batch:
        if ((client, status) not in entries or not status.upgrade_available or status.name_update
                or (client.kind == "codex" and status.server_name == "cm1b")):
            skipped.append(client.name)
            continue
        try:
            refresh_one(desktop, client, status, probe=probe)
        except (OSError, ValueError, RuntimeError, ReviewError, subprocess.SubprocessError,
                ImportError, KeyError, TypeError, AttributeError):
            skipped.append(client.name)
        else:
            updated.append(client.name)
    return updated, skipped, [(cl, c.client_status(desktop, cl)) for cl, _ in entries]


def refresh_one(desktop, client, status, *, probe=None):
    """Explicit user action. Change just the saved launch route, never a live process."""
    if (not client.installed or status.state not in ("Connected", "Needs repair")
            or status.guarded_upgrade or not status.vault
            or not (status.upgrade_available or status.name_update)):
        raise ValueError("Refresh apps and choose the enabled connection for this vault.")
    vault = c.validate_vault(desktop, status.vault)
    if desktop.sandbox and not client.config.resolve().is_relative_to(desktop.sandbox):
        raise ValueError("Outside sandbox")
    if install_kind(c.setup.PKG, desktop.platform) in ("mounted_dmg", "translocated"):
        raise ValueError("Review package location or version")
    manifest = check_manifest(c.setup.PKG)
    approved = json.loads(Path(__file__).with_name("managed_releases.json").read_bytes())
    for name in approved:
        if name in manifest["files"]:
            approved[name].append(manifest["files"][name])
    with _lock(desktop), c.integration_locks(desktop, client, vault):
        policy = _load(desktop)
        _check_version(policy, manifest["version"])
        config, route = _current(client)
        _guard(client, route, vault)
        if (status != c.client_status(desktop, client) or route.name != status.server_name
                or c.setup.read_existing(client.config) != config.before):
            raise ValueError("Profile changed")
        rename = client.kind == "codex" and route.name == "cm1b"
        changes, expected = _plan(client, config, route, approved, rename=rename, link_only=True)
        if len(changes) != 1 or changes[0].path != client.config:
            raise ValueError("Review connection")
        (probe or _probe)()

        def verified():
            _, actual = _current(client)
            if (not actual or actual.name != ("CM1B" if rename else route.name)
                    or actual.entry != expected or actual.vault != vault or not actual.enabled
                    or c.needs_upgrade(client, actual)):
                raise RuntimeError("Connection verification failed")
            # Persist the verified route before committing the profile. A failed policy
            # write must roll the client back, not leave an unrecognized registration.
            if policy.get("enabled") is True:
                policy.update(version=manifest["version"], target=_target())
                policy["routes"][c.connection_id(client, vault)] = _signature(actual)
                _save(desktop, policy)

        _guard(client, route, vault)
        if c.setup.read_existing(client.config) != config.before:
            raise ValueError("Profile changed")
        c.setup.apply_install(None, [], changes, None, set(), [], None, verified)
        return c.client_status(desktop, client)


def reconcile(desktop, entries):
    """Run on the desktop worker after discovery. Retry only busy clients."""
    result = Result()
    if not enabled(desktop):
        return result
    with _lock(desktop):
        manifest = check_manifest(c.setup.PKG)
        if read_private(_key(desktop)) is None and desktop.sandbox is None:
            _save(desktop, _initial(manifest))
        policy = _load(desktop)
        if policy.get("enabled") is not True:
            return result
        version = version_key(manifest["version"])
        previous = version_key(policy["version"])
        moved = version == previous and policy["target"] != _target()
        _check_version(policy, manifest["version"])
        if install_kind(c.setup.PKG, desktop.platform) in ("mounted_dmg", "translocated"):
            raise ValueError("Review package location or version")
        # Git release payloads up to v1.32.3, plus this and the last verified
        # package. A local modification is not a trusted migration source.
        approved = json.loads(Path(__file__).with_name("managed_releases.json").read_bytes())
        runtime = {name: digest for name, digest in manifest["files"].items() if name in approved}
        for source in (policy["runtime"], runtime):
            for name, digest in source.items():
                approved.setdefault(name, []).append(digest)
        if version > previous or moved:
            policy.update(version=manifest["version"], target=_target())
            _save(desktop, policy)
        before = json.dumps(policy, sort_keys=True)

        probe = _package_probe()
        for client, status in entries:
            if not client.installed or not status.vault or status.state == "Disabled":
                continue
            try:
                if _update(desktop, client, status.vault, approved, policy, probe):
                    result.updated.append(client.name)
                if status.name_update and c.client_status(desktop, client).name_update:
                    result.review.append(client.name)
            except Busy as exc:
                result.waiting.append(client.name)
                result.blockers.append(exc.blockers)
            except (OSError, ValueError, RuntimeError, ReviewError, subprocess.SubprocessError,
                    ImportError, TypeError, KeyError, AttributeError):
                if status.upgrade_available or status.name_update:
                    result.review.append(client.name)
        policy["enroll"] = False
        if not result.waiting and not result.review:
            policy["runtime"] = runtime
        if json.dumps(policy, sort_keys=True) != before:
            _save(desktop, policy)
    return result
