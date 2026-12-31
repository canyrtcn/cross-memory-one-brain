"""Read and update each client's CM1B stdio registration."""
from __future__ import annotations

import codecs
from datetime import datetime
from functools import lru_cache
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
import tomlkit
import yaml

from payload.scripts import review_queue
from tools.release_manifest import check_manifest, project_data

from .. import setup_cli as setup
from ..guarded_review import GuardedReview
from .clients import Client, Desktop
from .live_instructions import instruction_file, sync_instruction_bytes
from .native_profiles import HarnessConfig, opencode_entry, opencode_server

SERVER = setup.PAYLOAD / "mcp/server.py"
FORMATS = {"codex": "toml", "hermes": "yaml"}
# Claude has no user-wide on/off flag for this configuration. Keep its disabled
# server in CM1B's local state, outside the client's active server list.
DISABLE_FLAGS = {
    "opencode": ("disabled", True),
    "openclaw": ("enabled", False),
    "codex": ("enabled", False),
    "hermes": ("enabled", False),
    "antigravity": ("disabled", True),
}


@dataclass(frozen=True)
class Status:
    state: str
    vault: Path | None = None
    detail: str = ""
    backup_vault: Path | None = None
    upgrade_available: bool = False
    guarded_upgrade: bool = False
    capture: str = "profile"
    read_only: bool = False
    server_name: str = ""
    profile_update: bool = False
    # The server key is part of Codex tool IDs. A rename requires consent,
    # independently of launcher upgrades and automatic path tracking.
    name_update: bool = False
    # A discovery receipt is historical evidence, never proof a process is running.
    last_other_version: str = ""
    # Display evidence, never part of the configuration change guard.
    active_version: str = field(default="", compare=False)
    # Observations only. Never use a process snapshot as authorization to write.
    sessions: tuple[tuple[str, str], ...] = field(default=(), compare=False)
    # Labels whose live MCP route differs even though the release number matches.
    previous_package: tuple[str, ...] = field(default=(), compare=False)
    codex_hosts: tuple = field(default=(), compare=False)
    profile_updates: tuple = field(default=(), compare=False)
    profile_issues: tuple[str, ...] = field(default=(), compare=False)

    @property
    def other_version(self):
        return self.last_other_version or next(
            (v for _, v in self.sessions if v != _package_version(setup.PKG)),
            _package_version(setup.PKG) if self.previous_package else "")

    def labels_for(self, version):
        """Keep a current CLI (or another profile) out of a stale build's caption."""
        if self.previous_package and version == _package_version(setup.PKG):
            return set(self.previous_package)
        return {key for key, value in self.sessions if value == version}

    @property
    def needs_switch(self):
        return bool(self.other_version)


@dataclass(frozen=True)
class Connection:
    name: str
    entry: dict
    vault: Path
    script: Path
    enabled: bool


def json_object(fields: list[tuple[str, object]]) -> dict:
    value = dict(fields)
    if len(value) != len(fields):
        raise ValueError("Duplicate keys in JSON settings.")
    return value


def json_bytes(data) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


class Configuration:
    def __init__(self, client: Client):
        self.kind = client.kind
        self.format = FORMATS.get(client.kind, "json")
        self.namespace = "mcpServers" if self.format == "json" else "mcp_servers"
        if client.kind == "opencode":
            self.namespace = "servers"
            if client.config.name != "opencode.jsonc" and (client.config.parent / "opencode.jsonc").exists():
                raise ValueError("Multiple OpenCode profiles found. Select the active file first.")
        elif client.kind == "openclaw":
            self.namespace = "servers"
        self.before = setup.read_existing(client.config)
        self.text = (self.before or b"").decode("utf-8-sig")
        if self.kind == "deepseek":
            self.harness = HarnessConfig(self.text)
            self.servers = self.harness.servers
            return
        try:
            if self.format == "toml":
                self.document = tomlkit.parse(self.text)
            elif self.format == "yaml":
                self.editor = YAML()
                self.editor.preserve_quotes = True
                # Reflowing quoted scalars can change long Windows paths.
                self.editor.width = sys.maxsize
                self.document = self.editor.load(self.text)
            elif self.kind in ("opencode", "openclaw"):
                from .profile_json import ProfileJSON
                self.profile = ProfileJSON(self.text or "{}", allow_keys=self.kind == "openclaw")
                self.document = self.profile.value
            else:
                self.document = json.loads(self.text or "{}", object_pairs_hook=json_object)
            self.value = self.parse(self.text)
        except (ValueError, tomlkit.exceptions.ParseError, YAMLError, yaml.YAMLError) as error:
            raise ValueError(f"Check the format of {client.config.name}.") from error
        if self.document is None:
            self.document = {}
        settings = self.value
        if self.kind == "opencode":
            settings = self.value.get("mcp", {})
            if not isinstance(settings, dict) or any(
                    isinstance(value, dict) and value.get("type") in ("local", "remote")
                    for key, value in settings.items() if key != "servers"):
                raise ValueError("OpenCode v2 requires mcp.servers. Migrate the legacy configuration first.")
        elif self.kind == "openclaw":
            settings = self.value.get("mcp", {})
            if not isinstance(settings, dict):
                raise ValueError("OpenClaw requires an mcp object with mcp.servers.")
        self.servers = settings.get(self.namespace)
        if self.servers is None:
            self.servers = {}
        if not isinstance(self.servers, dict):
            raise ValueError(f"{self.namespace} must contain named server entries.")

    def parse(self, text: str) -> dict:
        if self.format == "toml":
            value = tomlkit.parse(text).unwrap()
        elif self.format == "yaml":
            value = yaml.safe_load(text)
        elif self.kind in ("opencode", "openclaw"):
            from .profile_json import ProfileJSON
            value = ProfileJSON(text or "{}", allow_keys=self.kind == "openclaw").value
        else:
            value = json.loads(text or "{}", object_pairs_hook=json_object)
        if value is None and self.format == "yaml":
            return {}
        if not isinstance(value, dict):
            raise ValueError("Expected an object in the client settings.")
        return value

    def edit(self, name: str, entry: dict | None) -> bytes | None:
        if self.kind == "deepseek":
            return self.harness.edit(name, entry, self.before)
        if self.kind == "opencode" and entry is not None:
            entry = opencode_entry(entry)
        expected = dict(self.servers)
        if entry is None:
            expected.pop(name, None)
        else:
            expected[name] = entry
        if expected == self.servers:
            return self.before
        if self.kind in ("opencode", "openclaw"):
            if entry is None:
                raise ValueError("Disable the connection in the client.")
            text = self.profile.merge(("mcp", "servers", name), entry)
            verified = {**self.value, "mcp": {**self.value.get("mcp", {}), "servers": expected}}
            if self.parse(text) != verified:
                raise ValueError("This edit would change settings outside the CM1B entry. Review the app settings.")
            return (codecs.BOM_UTF8 if (self.before or b"").startswith(codecs.BOM_UTF8) else b"") + text.encode("utf-8")
        section = self.document
        if section.get(self.namespace) is None:
            section[self.namespace] = {}
        servers = section[self.namespace]
        if entry is None:
            del servers[name]
        elif isinstance(servers.get(name), dict):
            # Keep unchanged fields and their comments inside an existing entry.
            for key, value in entry.items():
                if self.servers[name].get(key) != value or key not in self.servers[name]:
                    if (key == "env" and self.format in ("toml", "yaml") and isinstance(value, dict)
                            and isinstance(servers[name].get(key), dict) and set(servers[name][key]) <= set(value)):
                        for var, item in value.items():
                            if var not in servers[name][key] or servers[name][key][var] != item:
                                servers[name][key][var] = item
                    else:
                        servers[name][key] = value
        else:
            servers[name] = entry

        if self.format == "toml":
            text = tomlkit.dumps(self.document)
        elif self.format == "yaml":
            stream = io.StringIO()
            self.editor.dump(self.document, stream)
            text = stream.getvalue()
        else:
            text = json_bytes(self.document).decode("utf-8")
        if "\r\n" in self.text:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        verified = {**self.value, self.namespace: expected}
        if self.parse(text) != verified:
            raise ValueError("This edit would change settings outside the CM1B entry. Review the app settings.")
        bom = codecs.BOM_UTF8 if (self.before or b"").startswith(codecs.BOM_UTF8) else b""
        return bom + text.encode("utf-8")

    def codex_display_name(self, entry: dict | None = None) -> bytes:
        """Opt-in only. Keep TOML comments, scoped tool settings and the user's other tables."""
        if self.kind != "codex" or "cm1b" not in self.servers or "CM1B" in self.servers:
            raise ValueError("Check the existing CM1B server name before connecting.")
        expected = dict(self.servers)
        expected["CM1B"] = expected.pop("cm1b")
        text = self.text
        if entry is not None and entry != expected["CM1B"]:
            text = self.edit("cm1b", entry).decode("utf-8-sig")
            expected["CM1B"] = entry
        # Match table headers only, including quoted keys and nested tool settings.
        header = r"""(?m)^([ \t]*\[[ \t]*(?:"mcp_servers"|'mcp_servers'|mcp_servers)[ \t]*\.[ \t]*)(['"]?)cm1b\2(?=[ \t]*[.\]])"""
        updated = re.sub(header, r"\1\2CM1B\2", text)
        if self.parse(updated) != {**self.value, "mcp_servers": expected}:
            raise ValueError("Review the Codex server name manually.")
        return (codecs.BOM_UTF8 if self.before.startswith(codecs.BOM_UTF8) else b"") + updated.encode("utf-8")


def shared_hermes_script(client, script):
    """Older named profiles can explicitly point at the parent Hermes skill."""
    if client.kind != "hermes" or client.config.parent.parent.name != "profiles":
        return False
    root = client.config.parent.parent.parent
    if script != setup.payload_mapping(root)[0][1]:
        return False
    try:
        if script.resolve(strict=True) != script or client.config.resolve(strict=True) != client.config:
            return False
        data = setup.read_existing(script)
        known = json.loads(Path(__file__).with_name("managed_releases.json").read_bytes())
        return bool(data and (data == SERVER.read_bytes() or sha256(data).hexdigest()
                              in known.get("payload/mcp/server.py", ())))
    except (ValueError, OSError, RuntimeError):
        return False


def existing_connection(client: Client, name: str, entry) -> Connection | None:
    if client.kind == "opencode":
        entry = opencode_server(entry)
    target = setup.stdio_target(entry)
    if target is None:
        return None
    script, index, vault = target
    if any(arg not in ("-B", "-u") for arg in entry["args"][:index]):
        return None
    parts = tuple(part.casefold() for part in script.parts)
    from_checkout = setup.checkout_server(script) or (
        parts[-3:] == ("payload", "mcp", "server.py")
        and not script.is_file() and (parts[-4:-3] == ("cross-memory-one-brain",) or name.casefold() == "cm1b")
    )
    from_profile = client.kind == "hermes" and script == setup.payload_mapping(client.config.parent)[0][1]
    if not (from_checkout or from_profile or (name == "obsidian" and shared_hermes_script(client, script))):
        return None
    key, value = DISABLE_FLAGS.get(client.kind, (None, None))
    enabled = key is None or entry.get(key) is not value
    if client.kind == "openclaw" and entry.get("disabled") is True:
        enabled = False  # Respect the legacy CM1B switch until explicit re-enable.
    return Connection(name, entry, vault, script, enabled)


def parked_path(desktop: Desktop, client: Client) -> Path:
    scope = sha256(os.path.normcase(str(client.config)).encode("utf-8")).hexdigest()[:16]
    return desktop.state_dir / f"{client.kind}-{scope}.json"


def connection_id(client: Client, vault: Path) -> str:
    scope = "\0".join((client.kind, os.path.normcase(str(client.config.resolve())),
                        os.path.normcase(str(vault.resolve()))))
    return sha256(scope.encode("utf-8")).hexdigest()[:24]


_server_alive = review_queue.discovery_alive


def last_discovery(desktop, client, vault, *, active_only=False):
    """Never display paths, client-supplied text, or the contents of a previous message."""
    path = desktop.state_dir / "connections" / (connection_id(client, vault) + ".json")
    try:
        if path.resolve().is_relative_to(vault.resolve()):
            return None
        data = json.loads(review_queue.read_private(path) or b"{}")
        stamp = datetime.fromisoformat(data["at"]).astimezone()
        version = data["version"]
        if (
            not isinstance(version, str)
            or not all(i.isdecimal() for i in version.split("."))
            or len(version) > 24
            or (active_only and not _server_alive(data))
        ):
            return None
        return stamp.strftime("%Y-%m-%d %H:%M"), version, data.get("capture"), data.get("read_only") is True
    except (OSError, ValueError, KeyError, TypeError, OverflowError, review_queue.ReviewError):
        return None


@lru_cache(maxsize=2)
def _package_version(root):
    return project_data(root)[1]


def _active_version(desktop, client, connection):
    """Prefer a live mismatch over a newer discovery for the same profile."""
    key = connection_id(client, connection.vault)
    if connection.entry.get("env", {}).get("CM1B_CONNECTION_ID") != key:
        return ""
    try:
        path = desktop.state_dir / "connections" / (key + ".json")
        if path.resolve().is_relative_to(connection.vault.resolve()):
            return ""
        data = json.loads(review_queue.read_private(path) or b"{}")
        if not isinstance(data, dict):
            return ""
        peers = data.get("peers")
        current = _package_version(setup.PKG)
        seen = ""
        for row in [data, *(peers[:32] if isinstance(peers, list) else [])]:
            version = row.get("version") if isinstance(row, dict) else None
            if (isinstance(version, str) and version != seen
                    and re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", version)
                    and _server_alive(row)):
                if version != current:
                    return version
                seen = version
        return seen
    except (OSError, ValueError, IndexError, TypeError, RuntimeError, review_queue.ReviewError):
        pass
    return ""


def launcher_available(desktop: Desktop, connection: Connection) -> bool:
    command = connection.entry.get("command")
    if not connection.script.is_file() or not isinstance(command, str) or not command:
        return False
    executable = Path(command)
    if executable.is_absolute():
        return executable.is_file()
    search_path = desktop.env.get("PATH")
    return bool(search_path and executable.name == command and shutil.which(command, path=search_path))


def locate_connection(client: Client, config: Configuration, parked: bytes | None) -> tuple[str, Connection | None]:
    primary = {"hermes": "obsidian", "codex": "CM1B"}.get(client.kind, "cm1b")
    names = ("CM1B", "cm1b", "obsidian") if client.kind == "codex" else ("cm1b", "obsidian")
    matches = [match for key in names if key in config.servers
               if (match := existing_connection(client, key, config.servers[key])) is not None]
    if client.kind == "codex" and sum(k.casefold() == "cm1b" for k in config.servers) > 1:
        raise ValueError("Check the existing CM1B server name before connecting.")
    if len(matches) > 1:
        raise ValueError("Two CM1B entries are present. Choose the entry to keep in the app settings.")
    if matches:
        return matches[0].name, matches[0]
    if parked is not None:
        saved = json.loads(parked, object_pairs_hook=json_object)
        if saved is not None:
            if not isinstance(saved, dict) or saved.get("name") not in ("cm1b", "obsidian"):
                raise ValueError("Check the saved integration settings.")
            name = saved["name"]
            if name in config.servers:
                raise ValueError(f"The app already uses the {name} server name.")
            match = existing_connection(client, name, saved.get("entry"))
            if match is None:
                raise ValueError("Check the saved integration settings.")
            return name, Connection(name, match.entry, match.vault, match.script, False)
    if client.kind == "codex" and any(k.casefold() == "cm1b" for k in config.servers):
        raise ValueError("Check the existing CM1B server name before connecting.")
    if primary not in config.servers:
        return primary, None
    if client.kind == "hermes" and "cm1b" not in config.servers:
        return "cm1b", None
    raise ValueError(f"The app already uses the {primary} server name.")


def backup_vault(client: Client) -> Path | None:
    if client.kind == "hermes":
        path = client.config.parent / "scripts" / setup.vault_backup.SETTINGS_NAME
        settings = setup.vault_backup.read_settings(path)
        if settings:
            return Path(settings["vault"]).expanduser().resolve()
    return None


def integration_python() -> Path:
    python = Path(sys.executable)
    return python.with_name("python.exe") if python.name.casefold() == "pythonw.exe" else python


def managed_hermes(client: Client, connection: Connection) -> bool:
    return (client.kind == "hermes" and connection.name == "obsidian"
            and connection.script == setup.payload_mapping(client.config.parent)[0][1])


def managed_runtime(client: Client):
    """The MCP runtime lives in the skill. Profile jobs have a separate upgrade lifecycle."""
    home = client.config.parent
    return [(src, dest) for src, dest in setup.payload_mapping(home) if dest.is_relative_to(home / "skills")]


def upgrade_checks(client: Client, connection: Connection) -> tuple[bool, bool]:
    """Check the launcher and managed files independently, even after in-place updates."""
    command = setup.resolve_python(connection.entry.get("command"))
    moved = command is None or Path(command).absolute() != integration_python().absolute()
    if not managed_hermes(client, connection):
        return moved or connection.script != SERVER, False
    changed = any(setup.read_existing(target) != source.read_bytes()
                  for source, target in managed_runtime(client))
    return moved or changed, changed


def needs_upgrade(client: Client, connection: Connection) -> bool:
    return upgrade_checks(client, connection)[0]


def guarded_profile(client: Client) -> bool:
    return client.kind == "hermes" and (client.config.parent / GuardedReview.MANIFEST).is_file()


def _missing_tracking(client, connection):
    return (connection.enabled and not managed_hermes(client, connection)
            and not (client.kind == "codex" and connection.name == "cm1b")
            and connection.entry.get("env", {}).get("CM1B_CONNECTION_ID") != connection_id(client, connection.vault))


def client_status(desktop: Desktop, client: Client) -> Status:
    try:
        config = Configuration(client)
        backup = backup_vault(client)
        parked = setup.read_existing(parked_path(desktop, client)) if client.kind not in DISABLE_FLAGS else None
        _, connection = locate_connection(client, config, parked)
        if connection:
            has_vault = connection.vault.is_dir()
            update, profile_update = upgrade_checks(client, connection) if has_vault else (False, False)
            guarded = update and guarded_profile(client)
            if not connection.enabled:
                return Status("Disabled", connection.vault, backup_vault=backup,
                              upgrade_available=update, guarded_upgrade=guarded, profile_update=profile_update)
            mode = connection.entry.get("env", {}).get("OBSIDIAN_LIVE_CAPTURE", "profile")
            state = "Connected" if has_vault and launcher_available(desktop, connection) else "Needs repair"
            if state == "Connected" and not update and _missing_tracking(client, connection):
                update, guarded = True, guarded_profile(client)
            active = _active_version(desktop, client, connection) if state == "Connected" else ""
            return Status(state, connection.vault, backup_vault=backup, capture=mode,
                          read_only=connection.entry.get("env", {}).get("OBSIDIAN_READ_ONLY") == "1",
                          server_name=connection.name, profile_update=profile_update,
                          active_version=active,
                          last_other_version=active if active and active != _package_version(setup.PKG) else "",
                          name_update=client.kind == "codex" and state == "Connected" and connection.name == "cm1b",
                          upgrade_available=update, guarded_upgrade=guarded)
        if not client.installed:
            return Status("App not detected")
        if client.kind == "hermes" and config.before is None:
            return Status("Setup needed", detail="Initialize your Hermes profile first.")
        return Status("Ready to install", backup_vault=backup)
    except (OSError, ValueError, RuntimeError) as error:
        return Status("Check settings", detail=str(error))


def validate_vault(desktop: Desktop, vault: Path) -> Path:
    try:
        resolved = vault.expanduser().resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError) as error:
        raise ValueError("Choose an existing folder for your Obsidian vault.") from error
    if not resolved.is_dir():
        raise ValueError("Choose an existing folder for your Obsidian vault.")
    if desktop.sandbox is not None and not resolved.is_relative_to(desktop.sandbox):
        raise ValueError("Choose a vault folder inside the CM1B sandbox.")
    setup.check_vault_location(resolved, desktop.state_dir)
    return resolved


def integration_entry(client: Client, vault: Path, connection: Connection | None) -> tuple[Path, dict]:
    python = integration_python()
    entry = dict(connection.entry) if connection else {}
    server = SERVER
    if client.kind == "hermes" and connection:
        managed = setup.payload_mapping(client.config.parent)[0][1]
        if connection.script == managed and managed.is_file():
            server = managed
    entry.update(command=str(python), args=["-B", str(server), "--vault", str(vault)])
    if client.kind == "claude-code":
        entry["type"] = "stdio"
    if "OBSIDIAN_VAULT_PATH" in entry.get("env", {}):
        entry["env"] = {**entry["env"], "OBSIDIAN_VAULT_PATH": str(vault)}
    if client.kind in DISABLE_FLAGS:
        flag, value = DISABLE_FLAGS[client.kind]
        if flag in entry:
            entry[flag] = not value
    return python, entry


def _instruction_change(rule: Path | None, mode: str | None) -> setup.FileChange | None:
    if rule is None or mode not in ("1", "economical", "review", "0"):
        return None
    before = setup.read_existing(rule)
    after = sync_instruction_bytes(before, mode, rule.name)
    if after is None or after == before:
        return None
    return setup.FileChange(rule, before, after)


def upgrade_hermes(desktop: Desktop, client: Client, vault: Path, folders: list[Path],
                   capture_mode: str | None = None) -> None:
    home = client.config.parent
    if vault.is_relative_to(home) or home.is_relative_to(setup.PKG) or setup.PKG.is_relative_to(home):
        raise ValueError("Choose separate directories for the CM1B source, vault, and Hermes profile.")
    check_manifest(setup.PKG)
    soul_path = home / "SOUL.md"
    soul = setup.read_existing(soul_path) or b""
    skip_soul = not any(mark.encode("utf-8") in soul for mark in (setup.MARK_BEGIN, setup.MARK_END))
    python = str(integration_python())
    changes, backup = setup.plan_files(home, vault, python, upgrade=True, skip_soul=skip_soul)
    if capture_mode in ("1", "economical", "review"):
        soul_index = next((index for index, change in enumerate(changes) if change.path == soul_path), None)
        if soul_index is not None:
            existing = changes[soul_index]
            updated = sync_instruction_bytes(existing.after, capture_mode, soul_path.name)
            if updated is None or updated == existing.before:
                changes.pop(soul_index)
            else:
                changes[soul_index] = setup.FileChange(soul_path, existing.before, updated)
        else:
            rule_change = _instruction_change(soul_path, capture_mode)
            if rule_change is not None:
                changes.append(rule_change)
    if desktop.sandbox is not None and not backup.is_relative_to(desktop.sandbox):
        raise ValueError("Choose a backup folder inside the CM1B sandbox.")
    verify = [python, "-B", str(setup.PKG / "verify.py"), "--vault", str(vault), "--hermes", str(home)]
    if skip_soul:
        verify.append("--skip-soul")
    setup.apply_install(home, [*folders, backup], changes, None, set(), [], verify)


def _hermes_with_capture_tool(data: bytes | None, server_name: str) -> bytes | None:
    if data is None:
        return None
    bom = codecs.BOM_UTF8 if data.startswith(codecs.BOM_UTF8) else b""
    text = data[len(bom):].decode("utf-8")
    updated = setup.config_with_capture_tool(text, server_name)
    return data if updated == text else bom + updated.encode("utf-8")


@contextmanager
def integration_locks(desktop, client, vault, rule=None):
    scope = client.config.parent if client.kind == "hermes" else client.config
    lock_targets = [scope, vault]
    if rule is not None and not (client.kind == "hermes" and rule.parent == scope):
        lock_targets.append(rule)
    lock_paths = {os.path.normcase(str(path.resolve())) for path in lock_targets if path is not None}
    lock_root = desktop.sandbox / "locks" if desktop.sandbox is not None else Path(tempfile.gettempdir())
    with ExitStack() as locks:
        for path in sorted(lock_paths):
            token = sha256(path.encode("utf-8")).hexdigest()
            locks.enter_context(setup.file_lock(lock_root / f"obsidian-setup-{token}.lock"))
        yield


def change_integration(desktop: Desktop, client: Client, action: str, vault: Path | None = None,
                       *, live_capture: bool | str | None = None) -> Status:
    if action not in ("install", "connect", "enable", "disable", "upgrade", "capture",
                      "read_only", "read_write", "codex_name", "refresh_profile"):
        raise ValueError("Choose an integration action.")
    state = parked_path(desktop, client)
    rule = instruction_file(desktop, client)
    checked_paths = [client.config, state]
    if rule is not None:
        checked_paths.append(rule)
    if desktop.sandbox is not None and any(
        not path.resolve().is_relative_to(desktop.sandbox) for path in checked_paths
    ):
        raise ValueError("Choose a client configuration inside the CM1B sandbox.")
    folders = []
    if action != "disable":
        if not client.installed or vault is None:
            raise ValueError("Select an installed app and an Obsidian vault.")
        vault = validate_vault(desktop, vault)
        if client.config.is_relative_to(vault) or (rule is not None and rule.is_relative_to(vault)):
            raise ValueError("Choose a vault folder outside the app settings.")
        folders = [vault / name for name in setup.VAULT_DIRS]
    with integration_locks(desktop, client, vault, rule):
        if action in ("upgrade", "connect", "install", "enable"):
            from .auto_connections import _check_version, _load
            _check_version(_load(desktop), _package_version(setup.PKG))
        setup.check_vault_folders(folders)
        config = Configuration(client)
        if client.kind == "hermes" and config.before is None:
            raise ValueError("Initialize your Hermes profile first.")
        if vault is not None and (backup := backup_vault(client)) is not None and backup != vault:
            raise ValueError("This Hermes profile is paired with another vault for backups. "
                             "Select that vault or use a separate Hermes profile.")
        if any(folder.is_symlink() or folder.resolve() != folder for folder in folders):
            raise ValueError("Choose a vault whose CM1B folders are regular directories.")
        flag = DISABLE_FLAGS.get(client.kind)
        parked = setup.read_existing(state) if flag is None else None
        name, connection = locate_connection(client, config, parked)
        changes = []
        if action in ("read_only", "read_write", "codex_name", "refresh_profile"):
            if not connection or not connection.enabled or connection.vault != vault:
                raise ValueError("Refresh apps and choose the enabled connection for this vault.")
            if action == "codex_name":
                if name != "cm1b":
                    raise ValueError("Review the Codex server name manually.")
                after = config.codex_display_name()
            elif action == "refresh_profile":
                if needs_upgrade(client, connection):
                    raise ValueError("Update the connection before testing it.")
                env = {**connection.entry.get("env", {}), "CM1B_CONNECTION_ID": connection_id(client, vault)}
                after = config.edit(name, {**connection.entry, "env": env})
                mode = env.get("OBSIDIAN_LIVE_CAPTURE")
                if env.get("OBSIDIAN_READ_ONLY") == "1":
                    mode = "0"
                rule_change = _instruction_change(rule, mode)
                if rule_change:
                    changes.append(rule_change)
            else:
                env = {**connection.entry.get("env", {}), "OBSIDIAN_READ_ONLY": "1" if action == "read_only" else "0",
                       "OBSIDIAN_LIVE_CAPTURE": "0", "CM1B_CONNECTION_ID": connection_id(client, vault)}
                after = config.edit(name, {**connection.entry, "env": env})
                rule_change = _instruction_change(rule, "0")
                if rule_change:
                    changes.append(rule_change)
            if after != config.before:
                changes.append(setup.FileChange(client.config, config.before, after))
            if changes:
                setup.apply_install(None, [], changes, None, set(), [], None)
            return client_status(desktop, client)
        if live_capture is not None and type(live_capture) is not bool and live_capture not in ("economical", "review"):
            raise ValueError("Unknown capture mode.")
        mode = live_capture if isinstance(live_capture, str) else ("1" if live_capture else "0")
        if action == "capture":
            if (live_capture is None or connection is None or not connection.enabled or connection.vault != vault):
                raise ValueError("Refresh apps and choose the enabled connection for this vault.")
            entry = dict(connection.entry)
            env = entry.get("env", {})
            if not isinstance(env, dict) or (mode != "0" and env.get("OBSIDIAN_READ_ONLY") == "1"):
                raise ValueError("Check the server environment before enabling chat capture.")
            entry["env"] = {**env, "OBSIDIAN_LIVE_CAPTURE": mode, "CM1B_CONNECTION_ID": connection_id(client, vault)}
            after = config.edit(name, entry)
            if client.kind == "hermes" and mode in ("1", "economical", "review"):
                after = _hermes_with_capture_tool(after, name)
            capture_changes = []
            if after != config.before:
                capture_changes.append(setup.FileChange(client.config, config.before, after))
            rule_change = _instruction_change(rule, mode)
            if rule_change is not None:
                capture_changes.append(rule_change)
            if capture_changes:
                setup.apply_install(None, [], capture_changes, None, set(), [], None)
            return client_status(desktop, client)
        verifier = None
        if action == "upgrade":
            if connection is None or connection.vault != vault:
                raise ValueError("Refresh apps and choose the connection's current vault.")
            if not needs_upgrade(client, connection) and not _missing_tracking(client, connection):
                return client_status(desktop, client)
            if guarded_profile(client):
                raise ValueError("Complete the verified archive upgrade before changing this Hermes connection.")
            if {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"} & connection.entry.get("env", {}).keys():
                raise ValueError("Review the custom Python environment before upgrading this connection.")
            if managed_hermes(client, connection):
                hermes_mode = (connection.entry.get("env", {}).get("OBSIDIAN_LIVE_CAPTURE")
                               if connection.enabled else None)
                upgrade_hermes(desktop, client, vault, folders, capture_mode=hermes_mode)
                return client_status(desktop, client)
        if action == "disable":
            if connection is None or not connection.enabled:
                return client_status(desktop, client)
            if flag is None:
                changes.append(setup.FileChange(state, parked, json_bytes({"name": name, "entry": connection.entry})))
                entry = None
            else:
                entry = {**connection.entry, flag[0]: flag[1]}
        else:
            if action == "enable" and connection is None:
                raise ValueError("The saved connection is missing. Refresh apps and install it again.")
            if action in ("enable", "install") and connection and connection.vault != vault:
                raise ValueError("The app uses another vault. Refresh apps to review the connection.")
            if action == "upgrade":
                python, script = integration_python(), SERVER
                _, index, _ = setup.stdio_target(connection.entry)
                args = list(connection.entry["args"])
                args[index] = str(script)
                entry = {**connection.entry, "command": str(python), "args": args}
            else:
                python, entry = integration_entry(client, vault, connection)
                script = Path(entry["args"][1])
            if action == "enable" and connection and launcher_available(desktop, connection):
                entry = dict(connection.entry)
                if flag is not None:
                    entry[flag[0]] = not flag[1]
                python = setup.resolve_python(entry["command"])
                if python is None:
                    raise ValueError("The saved MCP Python executable could not be located.")
                script = connection.script
            verifier = [str(python), "-B", str(setup.PKG / "verify.py"), "--vault", str(vault), "--vault-only",
                        "--mcp-server", str(script)]

        # Consent belongs to the chosen vault. Never carry it to a new vault.
        if action == "connect" and connection and connection.vault != vault and live_capture is None:
            live_capture, mode = False, "0"
        if action in ("install", "connect") and live_capture is not None:
            env = entry.get("env", {})
            if not isinstance(env, dict) or (mode != "0" and env.get("OBSIDIAN_READ_ONLY") == "1"):
                raise ValueError("Check the server environment before enabling chat capture.")
            entry["env"] = {**env, "OBSIDIAN_LIVE_CAPTURE": mode}
        if action in ("install", "connect") or (action == "upgrade" and connection.enabled):
            entry["env"] = {**entry.get("env", {}), "CM1B_CONNECTION_ID": connection_id(client, vault)}
        if client.kind == "openclaw" and "disabled" in entry:
            legacy_off = entry.pop("disabled") is True
            if action not in ("connect", "enable", "install") and legacy_off:
                entry["enabled"] = False
        is_parked_upgrade = action == "upgrade" and not connection.enabled and flag is None
        after = config.before if is_parked_upgrade else config.edit(name, entry)
        if (not is_parked_upgrade and client.kind == "hermes"
                and action in ("install", "connect") and live_capture is not None
                and mode in ("1", "economical", "review")):
            after = _hermes_with_capture_tool(after, name)
        if after != config.before:
            changes.append(setup.FileChange(client.config, config.before, after))
        if action == "disable":
            rule_mode = "0"
        elif is_parked_upgrade or (action == "upgrade" and not connection.enabled):
            rule_mode = None
        else:
            env = entry.get("env", {}) if isinstance(entry, dict) else {}
            configured_mode = env.get("OBSIDIAN_LIVE_CAPTURE") if isinstance(env, dict) else None
            if action == "upgrade":
                rule_mode = configured_mode if configured_mode in ("1", "economical", "review") else None
            else:
                rule_mode = configured_mode if configured_mode in ("1", "economical", "review", "0") else None
        rule_change = _instruction_change(rule, rule_mode)
        if rule_change is not None:
            changes.append(rule_change)
        if is_parked_upgrade:
            changes.append(setup.FileChange(state, parked, json_bytes({"name": name, "entry": entry})))
        elif action != "disable" and flag is None and parked not in (None, b"null\n"):
            changes.append(setup.FileChange(state, parked, b"null\n"))
        if verifier:
            result = setup.command_output(verifier)
            print(result.stdout.strip() or result.stderr.strip())
            if result.returncode:
                raise RuntimeError("MCP server verification failed. Client settings were not changed.")
        if changes or any(not folder.is_dir() for folder in folders):
            setup.apply_install(None, folders, changes, None, set(), [], None)
        return client_status(desktop, client)
