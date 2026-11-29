"""Read local configuration with the standard library and environment overrides."""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["config_dir", "env_file", "env_value", "vault_path"]


def config_dir() -> Path:
    """Return the toolkit's config directory under the user's home directory."""
    return Path.home() / ".config" / "obsidian-second-brain"


def env_file() -> Path:
    """Return the config file path, honoring OBSIDIAN_ENV_FILE."""
    override = os.environ.get("OBSIDIAN_ENV_FILE", "").strip()
    return Path(override or (config_dir() / ".env")).expanduser()


def _file_values() -> dict[str, str]:
    """Parse assignments as data, with the last value for each key taking precedence.

    Accept leading whitespace, an `export ` prefix, CRLF endings, comments,
    and single- or double-quoted values.
    """
    values: dict[str, str] = {}
    try:
        text = env_file().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        if not key:
            continue
        value = value.strip().rstrip("\r")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def env_value(name: str, default: str = "") -> str:
    """A config key: the environment first, then the config file, then `default`.

    An empty environment variable counts as unset, so `OBSIDIAN_VAULT_PATH=`
    left behind by a half-finished shell profile does not shadow a working
    value in the file.
    """
    from_env = os.environ.get(name, "").strip()
    if from_env:
        return from_env
    return _file_values().get(name, "").strip() or default


def vault_path() -> str:
    """Return the configured vault path or an empty string."""
    return env_value("OBSIDIAN_VAULT_PATH")
