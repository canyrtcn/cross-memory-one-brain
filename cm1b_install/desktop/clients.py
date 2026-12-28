"""Locate supported desktop clients and vaults without starting the clients."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


@dataclass(frozen=True)
class Client:
    kind: str
    name: str
    scope: str
    config: Path
    installed: bool


@dataclass(frozen=True)
class Desktop:
    home: Path
    roaming: Path
    local_data: Path
    platform: str
    env: Mapping[str, str]
    sandbox: Path | None = None

    @classmethod
    def current(cls) -> Desktop:
        home = Path.home().resolve()
        if sys.platform == "win32":
            roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
            local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        elif sys.platform == "darwin":
            roaming = local = home / "Library/Application Support"
        else:
            roaming = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
            local = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
        return cls(home, roaming.resolve(), local.resolve(), sys.platform, dict(os.environ))

    @property
    def state_dir(self) -> Path:
        return self.local_data / "CM1B"

    def command_exists(self, name: str, *places: Path) -> bool:
        path = self.env.get("PATH")
        if path and shutil.which(name, path=path):
            return True
        suffixes = (".exe", ".cmd", ".bat") if self.platform == "win32" else ("",)
        folders = (self.home / ".local/bin", self.roaming / "npm", *places)
        return any((folder / (name + suffix)).is_file() for folder in folders for suffix in suffixes)

    def vaults(self) -> list[Path]:
        try:
            settings = json.loads((self.roaming / "obsidian/obsidian.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return []
        entries = settings.get("vaults") if isinstance(settings, dict) else None
        if not isinstance(entries, dict):
            return []
        paths = set()
        for entry in entries.values():
            value = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(value, str):
                continue
            try:
                path = Path(value).expanduser()
                if path.is_absolute() and path.is_dir():
                    resolved = path.resolve()
                    if self.sandbox is None or resolved.is_relative_to(self.sandbox):
                        paths.add(resolved)
            except (OSError, ValueError, RuntimeError):
                continue
        return sorted(paths, key=lambda path: (path.name.casefold(), str(path).casefold()))


def windows_apps() -> tuple[set[str], list[str]]:
    """Get relevant current-user Start entries and Claude package families."""
    query = r"""
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$apps = @(Get-StartApps -ErrorAction SilentlyContinue |
    Where-Object Name -Match '^(Claude( Code| Desktop)?|Codex|ChatGPT|Hermes( Agent)?|(Google )?Antigravity( App| IDE| CLI)?|OpenClaw)$' |
    ForEach-Object { $_.Name })
$claude = @(Get-AppxPackage -Name 'Claude*' -ErrorAction SilentlyContinue |
    ForEach-Object { $_.PackageFamilyName })
@{apps = $apps; claude = $claude} | ConvertTo-Json -Compress
"""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", query],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=6, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        registered = json.loads(result.stdout)
        return {name.casefold() for name in registered["apps"]}, registered["claude"]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return set(), []


def find_clients(desktop: Desktop) -> list[Client]:
    home, roaming, local, env = desktop.home, desktop.roaming, desktop.local_data, desktop.env
    windows = desktop.platform == "win32"
    names, packages = windows_apps() if windows and desktop.sandbox is None else (set(), [])
    programs = [local / "Programs", *(Path(env[k]) for k in ("ProgramFiles", "ProgramFiles(x86)") if env.get(k))]

    def executable(name: str, *folders: str) -> bool:
        return desktop.command_exists(name, *(path / folder for path in programs for folder in folders))

    def mac_app(*names: str) -> bool:
        if desktop.platform != "darwin":
            return False
        folders = [home / "Applications"]
        if desktop.sandbox is None:
            folders.append(Path("/Applications"))
        return any((folder / f"{name}.app").is_dir() for folder in folders for name in names)

    code_config = (Path(env["CLAUDE_CONFIG_DIR"]).expanduser() if env.get("CLAUDE_CONFIG_DIR") else home)
    claude_code = Client(
        "claude-code", "Claude Code", "All projects", code_config.absolute() / ".claude.json",
        executable("claude", "nodejs") or "claude code" in names,
    )
    desktop_config = roaming / "Claude/claude_desktop_config.json"
    claude_desktop = (
        bool(names & {"claude", "claude desktop"} or packages)
        or any((path / folder / "Claude.exe").is_file()
               for path in programs for folder in ("Claude", "Anthropic/Claude"))
        or mac_app("Claude")
    )
    for package in sorted(packages):
        if not package.casefold().startswith("claude_"):
            continue
        candidates = (
            local / "Claude-Data" / package / desktop_config.name,
            local / "Packages" / package / "LocalCache/Roaming/Claude" / desktop_config.name,
        )
        # Older MSIX releases redirected Roaming to LocalCache.
        desktop_config = next((path for path in candidates if path.is_file()),
                              next((path for path in candidates if path.parent.is_dir()), desktop_config))
        break
    if not desktop_config.is_file() and (local / "Claude-3p" / desktop_config.name).is_file():
        desktop_config = local / "Claude-3p" / desktop_config.name
    claude_app = Client("claude-desktop", "Claude", "Desktop app", desktop_config, claude_desktop)
    clients = [client for client in (claude_app, claude_code) if client.installed or client.config.is_file()]
    if not clients:
        clients.append(claude_app)

    codex_home = Path(env.get("CODEX_HOME") or home / ".codex").expanduser().absolute()
    codex = executable("codex", "OpenAI/Codex", "Codex") or bool(names & {"codex", "chatgpt"}) or mac_app("Codex", "ChatGPT")
    clients.append(Client("codex", "Codex", "User settings", codex_home / "config.toml", codex))

    hermes_home = local / "hermes" if windows else home / ".hermes"
    if windows and not (hermes_home / "config.yaml").is_file() and (home / ".hermes/config.yaml").is_file():
        hermes_home = home / ".hermes"
    hermes_home = Path(env.get("HERMES_HOME") or hermes_home).expanduser().absolute()
    hermes = (desktop.command_exists("hermes", hermes_home / "bin", local / "hermes/bin")
              or bool(names & {"hermes", "hermes agent"}) or mac_app("Hermes", "Hermes Agent"))
    clients.append(Client("hermes", "Hermes", "Local profile", hermes_home / "config.yaml", hermes))

    google_home = home / ".gemini"
    standard = google_home / "config/mcp_config.json"
    desktop_mcp = google_home / "antigravity/mcp_config.json"
    antigravity_cli = (
        desktop.command_exists("agy", local / "agy/bin")
        or executable("agy", "Antigravity", "Google/Antigravity") or "antigravity cli" in names
    )
    antigravity_gui = (
        executable("antigravity", "Antigravity", "Google/Antigravity", "Antigravity IDE")
        or any("antigravity" in name and "cli" not in name for name in names)
        or mac_app("Antigravity", "Antigravity IDE")
    )
    clients.append(Client("antigravity", "Antigravity", "Global settings", standard,
                          antigravity_cli or antigravity_gui))
    if antigravity_gui and desktop_mcp.is_file():
        clients.append(Client("antigravity", "Antigravity", "Legacy IDE settings", desktop_mcp, True))
    config_root = Path(env.get("XDG_CONFIG_HOME") or home / ".config").expanduser().absolute()
    oc = config_root / "opencode"
    config = next((oc / filename for filename in ("opencode.json", "opencode.jsonc", "config.json")
                   if (oc / filename).exists()), oc / "opencode.json")
    opencode = (executable("opencode", "OpenCode", "@opencode-aidesktop") or mac_app("OpenCode")
                or "opencode" in names or desktop.command_exists("opencode", home / ".opencode/bin"))
    if windows:
        opencode = opencode or executable("OpenCode", "@opencode-aidesktop", "OpenCode")
    clients.append(Client("opencode", "OpenCode", "Global settings", config, opencode))
    profile = Path(env.get("DSH_HOME") or home / ".dsh").expanduser().absolute() / "profiles/desktop"
    dsh = (executable("DeepSeek Harness", "DeepSeek Harness") or mac_app("DeepSeek Harness")
           or "deepseek harness" in names or (profile / "cordis.yml").is_file())
    clients.append(Client("deepseek", "DeepSeek Harness", "Desktop profile", profile / "cordis.patch.yml", dsh))
    claw_home = Path(env.get("OPENCLAW_HOME") or home).expanduser()
    openclaw_home = Path(env.get("OPENCLAW_STATE_DIR") or claw_home / ".openclaw").expanduser().absolute()
    openclaw_cfg = (
        Path(env["OPENCLAW_CONFIG_PATH"]).expanduser().absolute()
        if env.get("OPENCLAW_CONFIG_PATH")
        else openclaw_home / "openclaw.json"
    )
    openclaw = (executable("openclaw", "OpenClaw") or mac_app("OpenClaw") or "openclaw" in names
                or desktop.command_exists("openclaw", openclaw_home / "bin") or openclaw_cfg.is_file())
    clients.append(Client("openclaw", "OpenClaw", "Global settings", openclaw_cfg, openclaw))
    return clients
