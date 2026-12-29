"""Opt-in desktop upgrades of existing MCP routes. Never start or stop a client."""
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


class Busy(Exception):
    """An upgrade must wait for a quiet process snapshot."""


@dataclass
class Result:
    updated: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    review: list[str] = field(default_factory=list)


def _name(value):
    name = value.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat|m?js|cjs|pyw?)$", "", name)


def _kinds(name):
    name = _name(name)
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


def running():
    """Only retain client types and server paths. Never persist a process list."""
    import psutil

    kinds, scripts = set(), set()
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
            args = process.cmdline() if wrapper else ()
            kinds.update(client_processes(name, args))
            for arg in args[1:]:
                if _name(arg) == "server" and Path(arg).is_absolute():
                    scripts.add(Path(arg))
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, PermissionError):
            # An inaccessible host must not be interpreted as "closed".
            kinds.update(native or _NAMES)
    return kinds, scripts


def _quiet(client, route):
    try:
        kinds, scripts = running()
    except (OSError, ImportError, RuntimeError) as error:
        raise Busy from error
    if client.kind in kinds or (c.managed_hermes(client, route) and route.script in scripts):
        raise Busy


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


def configure(desktop, enable):
    with _lock(desktop):
        if not enable:
            _save(desktop, {"enabled": False})
            return
        manifest = check_manifest(c.setup.PKG)
        _save(desktop, {"enabled": True, "version": manifest["version"], "target": _target(),
                        "enroll": True, "routes": {}, "runtime": {}})


def _target():
    return sha256(os.path.normcase(str(c.SERVER)).encode()).hexdigest()


def _signature(route):
    parts = (route.name, route.entry["command"], str(route.script))
    return sha256("\0".join(parts).encode()).hexdigest()


def _known(path, data, approved):
    if data is None:
        return False
    name = path.relative_to(c.setup.PKG).as_posix()
    return _digest(data) in approved.get(name, ())


def _plan(client, config, route, approved):
    """Update launcher paths and the managed skill only. No capture, jobs or SOUL edits."""
    changes = []
    if c.managed_hermes(client, route):
        for source, dest in c.managed_runtime(client):
            current, incoming = c.setup.read_existing(dest), source.read_bytes()
            if current == incoming:
                continue
            if current is not None and not _known(source, current, approved):
                raise ValueError("Modified Hermes runtime")
            changes.append(c.setup.FileChange(dest, current, incoming))
        server = route.script
    else:
        server = c.SERVER
    _, index, _ = c.setup.stdio_target(route.entry)
    args = list(route.entry["args"])
    args[index] = str(server)
    entry = {**route.entry, "command": str(c.integration_python()), "args": args}
    if entry != route.entry:
        after = config.edit(route.name, entry)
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
        if c.setup.command_output(cmd).returncode:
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
            # New direct installs already use this package. Only explicit opt-in
            # may adopt a previous installation. Never follow a changed route.
            if c.needs_upgrade(client, route):
                if saved or not policy.get("enroll"):
                    raise ValueError("Changed route")
                if not _known(c.SERVER, c.setup.read_existing(route.script), approved):
                    raise ValueError("Unrecognized server")
            policy["routes"][key] = _signature(route)
        if not c.needs_upgrade(client, route):
            return False
        changes, expected = _plan(client, config, route, approved)
        if not changes:
            return False
        _quiet(client, route)
        probe()
        _quiet(client, route)

        def verified():
            _, actual = _current(client)
            if (not actual or actual.entry != expected or actual.vault != vault or not actual.enabled
                    or c.needs_upgrade(client, actual)):
                raise RuntimeError("Connection verification failed")
            _quiet(client, actual)

        _guard(client, route, vault)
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


def reconcile(desktop, entries):
    """Run on the desktop worker after discovery. Retry only busy clients."""
    result = Result()
    if not enabled(desktop):
        return result
    with _lock(desktop):
        policy = _load(desktop)
        if policy.get("enabled") is not True:
            return result
        manifest = check_manifest(c.setup.PKG)
        version = version_key(manifest["version"])
        previous = version_key(policy["version"])
        if (version < previous or (version == previous and policy["target"] != _target())
                or install_kind(c.setup.PKG, desktop.platform) in ("mounted_dmg", "translocated")):
            raise ValueError("Review package location or version")
        # Git release payloads up to v1.32.0, plus this and the last verified
        # package. A local modification is not a trusted migration source.
        approved = json.loads(Path(__file__).with_name("managed_releases.json").read_bytes())
        runtime = {name: digest for name, digest in manifest["files"].items() if name in approved}
        for source in (policy["runtime"], runtime):
            for name, digest in source.items():
                approved.setdefault(name, []).append(digest)
        if version > previous:
            policy.update(version=manifest["version"], target=_target())
            _save(desktop, policy)
        before = json.dumps(policy, sort_keys=True)

        verified = None

        def probe():
            nonlocal verified
            if verified is None:
                verified = False
                _probe()
                verified = True
            if not verified:
                raise RuntimeError("Package verification failed")

        for client, status in entries:
            if not client.installed or not status.vault or status.state == "Disabled":
                continue
            try:
                if _update(desktop, client, status.vault, approved, policy, probe):
                    result.updated.append(client.name)
            except Busy:
                result.waiting.append(client.name)
            except (OSError, ValueError, RuntimeError, ReviewError, subprocess.SubprocessError,
                    ImportError, TypeError, KeyError, AttributeError):
                if status.upgrade_available:
                    result.review.append(client.name)
        policy["enroll"] = False
        if not result.waiting and not result.review:
            policy["runtime"] = runtime
        if json.dumps(policy, sort_keys=True) != before:
            _save(desktop, policy)
    return result
