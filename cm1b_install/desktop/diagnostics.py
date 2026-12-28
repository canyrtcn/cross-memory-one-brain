"""On-demand stdio verification. A probe is not evidence of a running host session."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
from time import monotonic

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from payload.scripts import review_queue
from tools.release_manifest import check_manifest
from .. import setup_cli as setup
from ..verify_installation import EXPECTED_RO_TOOLS, EXPECTED_TOOLS
from .connections import (
    Configuration,
    connection_id,
    integration_python,
    locate_connection,
    needs_upgrade,
    validate_vault,
)


def last_discovery(desktop, client, vault):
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
        ):
            return None
        return stamp.strftime("%Y-%m-%d %H:%M"), version, data.get("capture"), data.get("read_only") is True
    except (OSError, ValueError, KeyError, TypeError, OverflowError, review_queue.ReviewError):
        return None


def filtered_tools(kind, entry, tools):
    allow, deny = None, []
    if kind == "codex":
        allow, deny = entry.get("enabled_tools"), entry.get("disabled_tools", [])
    elif kind == "hermes":
        config = entry.get("tools", {})
        if not isinstance(config, dict):
            raise ValueError("Check tool access in the client settings.")
        allow, deny = config.get("include"), config.get("exclude", [])
    elif kind == "antigravity":
        deny = entry.get("disabledTools", [])
    if (not isinstance(deny, list) or (allow is not None and not isinstance(allow, list))
            or not all(isinstance(name, str) for name in deny + (allow or []))):
        raise ValueError("Check tool access in the client settings.")
    available = set(tools) if allow is None else set(tools).intersection(allow)
    return sorted(set(tools) - available.difference(deny))


async def _probe(params, expected, version):
    start = monotonic()
    with open(os.devnull, "w", encoding="utf8") as sink, anyio.fail_after(15):
        async with (
            stdio_client(params, errlog=sink) as (reader, writer),
            ClientSession(reader, writer) as session,
        ):
            greeting = await session.initialize()
            await session.send_ping()
            tools = (await session.list_tools()).tools
            names = {tool.name for tool in tools}
            if (
                greeting.serverInfo.name != "CM1B"
                or greeting.serverInfo.version != version
                or names != expected
                or len(tools) != len(expected)
            ):
                raise RuntimeError("Unexpected server identity or tool inventory.")
            for tool in tools:
                if not tool.annotations or tool.annotations.readOnlyHint != (tool.name in EXPECTED_RO_TOOLS):
                    raise RuntimeError("Unexpected tool access.")
            return round((monotonic() - start) * 1000), bool(
                "live capture is enabled" in (greeting.instructions or "").lower()
                or "only for new confirmed" in (greeting.instructions or "").lower()
            )


def diagnose(desktop, client, vault: Path, language="en") -> str:
    """Verify a known package, never execute an arbitrary command copied from settings."""
    from .localization import translate

    def t(key, **values):
        return translate(language, key, **values)

    vault = validate_vault(desktop, vault)
    _, con = locate_connection(client, Configuration(client), None)
    if not con or not con.enabled or con.vault != vault:
        raise ValueError("Refresh apps and choose the enabled connection for this vault.")
    if needs_upgrade(client, con) or Path(con.entry["command"]).absolute() != integration_python().absolute():
        raise ValueError("Update the connection before testing it.")
    expected_version = check_manifest(setup.PKG)["version"]
    env = con.entry.get("env", {})
    if not isinstance(env, dict) or any(
        not isinstance(key, str) or key.upper() in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"} for key in env
    ):
        raise ValueError("Review the custom Python environment before upgrading this connection.")
    ro = env.get("OBSIDIAN_READ_ONLY") == "1"
    expected = EXPECTED_RO_TOOLS if ro else EXPECTED_TOOLS
    restricted = filtered_tools(client.kind, con.entry, expected)
    # Never forward tokens, custom startup commands, connection IDs or provider secrets.
    safe = {key: env[key] for key in ("OBSIDIAN_LIVE_CAPTURE", "OBSIDIAN_READ_ONLY") if key in env}
    safe.update(OBSIDIAN_VAULT_PATH=str(vault), OBSIDIAN_SEARCH_SEMANTIC="0", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="cm1b-mcp-check-") as tmp:
        safe["OBSIDIAN_ENV_FILE"] = str(Path(tmp) / "empty.env")
        params = StdioServerParameters(
            command=str(integration_python()), args=con.entry["args"], env=safe, cwd=tmp
        )
        try:
            elapsed, capture = anyio.run(_probe, params, expected, expected_version)
        except Exception as exc:
            raise RuntimeError("MCP verification failed. Reload or repair the connection.") from exc
    lines = [
        f"{client.name} · CM1B {expected_version}",
        t("Local MCP check passed · {count} tools · {ms} ms", count=len(expected), ms=elapsed),
        t("Read-only") if ro else t("Read and write"),
        t("Chat capture")
        + " · "
        + (
            t("Review first")
            if capture and env.get("OBSIDIAN_LIVE_CAPTURE") == "review"
            else t("Decisions and projects only")
            if capture and env.get("OBSIDIAN_LIVE_CAPTURE") == "economical"
            else t("Automatic")
            if capture
            else t("Manual")
        ),
    ]
    if restricted:
        lines.append(t("Restricted by client settings") + " · " + ", ".join(restricted))
    seen = last_discovery(desktop, client, vault)
    if seen:
        stamp, version, prior_capture, prior_ro = seen
        lines.append(t("Last tool discovery") + f" · {stamp} · CM1B {version}")
        mode = env.get("OBSIDIAN_LIVE_CAPTURE", "1") if capture else "0"
        if (version, prior_capture, prior_ro) != (expected_version, mode, ro):
            lines.append(t("Reload the client to pick up the new settings."))
    else:
        lines.append(t("No tool discovery recorded for this profile."))
    lines.append(t("This checks a separate server. Confirm the tools in your active session."))
    return "\n".join(lines)
