"""Read Obsidian settings from process variables and a local environment file."""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["config_dir", "env_file", "env_value", "vault_path"]


def config_dir() -> Path:
    return Path.home() / ".config" / "obsidian-second-brain"


def env_file() -> Path:
    override = os.environ.get("OBSIDIAN_ENV_FILE", "").strip()
    path = Path(override) if override else config_dir() / ".env"
    return path.expanduser()


def env_value(name: str, default: str = "") -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value

    try:
        contents = env_file().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default

    prefix = "export "
    for line in reversed(contents.splitlines()):
        line = line.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        if line.startswith(prefix):
            line = line[len(prefix):].lstrip()

        key, equals, value = line.partition("=")
        key = key.strip()
        if not equals or not key or key != name:
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1].strip()
        return value or default

    return default


def vault_path() -> str:
    return env_value("OBSIDIAN_VAULT_PATH")
