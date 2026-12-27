"""Verify the installed files and run a stdio MCP smoke test in a temporary vault."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import yaml

from payload.scripts import vault_backup
from tools.release_manifest import check_manifest

from . import setup_cli as setup

results: list[bool] = []


def check(condition: bool, label: str, detail: str = "") -> None:
    results.append(bool(condition))
    print(f"  {'PASS' if condition else 'FAIL'} {label}{(' — ' + detail) if detail and not condition else ''}")


async def call_tool(client: ClientSession, name: str, arguments: dict) -> dict:
    result = await client.call_tool(name, arguments)
    if result.isError:
        raise RuntimeError(f"MCP tool error: {name}")
    return json.loads(result.content[0].text)


def soul_matches(payload: Path, home: Path, *, include_legacy: bool = False) -> bool:
    soul = home / "SOUL.md"
    if not soul.is_file():
        return False
    text = soul.read_text(encoding="utf-8")
    if text.count(setup.MARK_BEGIN) != 1 or text.count(setup.MARK_END) != 1:
        return False
    start, end = text.index(setup.MARK_BEGIN), text.index(setup.MARK_END) + len(setup.MARK_END)
    block = text[start:end]
    if block == (payload / "soul/soul_snippet.md").read_text(encoding="utf-8").strip():
        return True
    return include_legacy and hashlib.sha256(block.encode("utf-8")).hexdigest() == (
        "cd270d2487223db6185dc2c174eb26956069d6a2041f17faa605ddae37c25c60")


async def smoke(exe: str, server: Path, root: Path, env: dict[str, str]) -> None:
    vault = root / "example vault"
    vault.mkdir()
    params = StdioServerParameters(command=exe, args=["-B", str(server), "--vault", str(vault)], env=env)
    path = "Inbox/example.md"
    alias = "İstanbul şehir belleği"
    content = "Example content from İstanbul."
    note = {"title": "Temporary test note", "content": f"- {content}",
            "aliases": [alias], "path": path}

    EXPECTED_TOOLS = {
        "obsidian_search", "obsidian_read_note", "obsidian_save_note", "obsidian_update_note",
        "obsidian_replace_text", "obsidian_capture", "obsidian_move_note", "obsidian_backlinks",
        "obsidian_validate_note", "obsidian_vault_health", "obsidian_list_skills", "obsidian_get_skill",
        "obsidian_undo_operation", "obsidian_prepare_write", "obsidian_project_context",
    }
    EXPECTED_RO_TOOLS = {
        "obsidian_search", "obsidian_read_note", "obsidian_backlinks", "obsidian_validate_note",
        "obsidian_vault_health", "obsidian_list_skills", "obsidian_get_skill",
        "obsidian_prepare_write", "obsidian_project_context",
    }

    with anyio.fail_after(45):
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            listed = (await client.list_tools()).tools
            tools_by_name = {tool.name: tool for tool in listed}
            tools = set(tools_by_name)
            save_props = (tools_by_name.get("obsidian_save_note").inputSchema or {}).get("properties", {}) if "obsidian_save_note" in tools_by_name else {}
            cap_props = (tools_by_name.get("obsidian_capture").inputSchema or {}).get("properties", {}) if "obsidian_capture" in tools_by_name else {}
            schema_ok = (
                EXPECTED_TOOLS <= tools
                and len(tools) >= 15
                and {"project", "relations"} <= set(save_props)
                and "project_ref" in cap_props
            )
            check(schema_ok, f"MCP stdio tools ({len(tools)})", "missing v1.31 curation tools or schema fields")
            saved = await call_tool(client, "obsidian_save_note", note)
            check(saved.get("saved") == path, "save_note wrote to the test vault")

        ro_params = StdioServerParameters(
            command=exe, args=["-B", str(server), "--vault", str(vault)],
            env={**env, "OBSIDIAN_READ_ONLY": "1"},
        )
        async with stdio_client(ro_params) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            ro_tools = {tool.name for tool in (await client.list_tools()).tools}
            check(ro_tools == EXPECTED_RO_TOOLS, f"MCP read-only tools ({len(ro_tools)})", f"got {sorted(ro_tools)}")

        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            search = await call_tool(client, "obsidian_search", {"query": alias, "limit": 5})
            check(any(hit["path"] == path for hit in search["results"]), "A second MCP process found the note by alias")
            read = await call_tool(client, "obsidian_read_note", {"path": path})
            check(content in read.get("content", "") and bool(read.get("rev")),
                  "A second MCP process read the note and revision")
            duplicate_path = "Inbox/duplicate.md"
            duplicate = await call_tool(client, "obsidian_save_note", {**note, "path": duplicate_path})
            check(duplicate.get("blocked") is True and not (vault / duplicate_path).exists(),
                  "Duplicate detection blocked a second note")


def smoke_runtime(exe: str, server: Path, session_script: Path | None = None) -> None:
    with tempfile.TemporaryDirectory(prefix="obsidian-verify-") as directory:
        root = Path(directory).resolve()
        env = {
            "HERMES_HOME": str(root / "hermes"),
            "HOME": str(root), "USERPROFILE": str(root),
            "APPDATA": str(root / "roaming"), "LOCALAPPDATA": str(root / "local"),
            "XDG_CONFIG_HOME": str(root / "config"), "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_DATA_HOME": str(root / "data"), "XDG_STATE_HOME": str(root / "state"),
            "OBSIDIAN_VAULT_PATH": str(root / "example vault"),
            "OBSIDIAN_LOG_DIR": str(root / "logs"),
            "OBSIDIAN_ENV_FILE": str(root / ".env"),
            "OBSIDIAN_SESSION_STATE": str(root / "sessions.json"),
            "HERMES_STATE_DB": str(root / "state.db"),
            "OBSIDIAN_SEARCH_SEMANTIC": "0",
            "OBSIDIAN_POST_WRITE_CMD": "",
            "OBSIDIAN_POST_WRITE_ARGV": "",
            "PYTHONIOENCODING": "utf-8",
        }
        if session_script is not None:
            session = setup.command_output([exe, "-B", str(session_script), "list"], overrides=env)
            check(session.returncode == 0, "Session script ran in the temporary profile", session.stderr.strip())
        anyio.run(smoke, exe, server, root, env)


def main() -> int:
    results.clear()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", required=True, type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--hermes", type=Path, help="Verify an installed Hermes profile")
    scope.add_argument("--vault-only", action="store_true", help="Verify the vault skeleton and standalone MCP server")
    parser.add_argument("--mcp-server", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--with-cron", action="store_true")
    parser.add_argument("--skip-soul", action="store_true")
    parser.add_argument("--hermes-direct-tools", nargs="?", const="core", choices=("core", "all"),
                        help="Verify the Hermes Tool Search settings for direct loading")
    args = parser.parse_args()
    if args.hermes_direct_tools and args.vault_only:
        parser.error("--hermes-direct-tools requires verifying a Hermes profile")
    if args.mcp_server and not args.vault_only:
        parser.error("--mcp-server requires --vault-only")
    home = (args.hermes or setup.hermes_home()).expanduser().resolve() if not args.vault_only else None
    vault = args.vault.expanduser().resolve()

    try:
        manifest = check_manifest(setup.PKG)
        check(True, f"Release manifest ({len(manifest['files'])} SHA-256)")
        if args.mcp_server:
            smoke_runtime(sys.executable, args.mcp_server)
            return summary()
        for name in setup.VAULT_DIRS:
            check((vault / name).is_dir(), f"Vault directory: {name}")
        if home is None:
            if all(results):
                smoke_runtime(sys.executable, setup.PAYLOAD / "mcp/server.py")
            return summary()
        mapping = setup.payload_mapping(home)
        for source, installed in mapping:
            check(installed.is_file() and installed.read_bytes() == source.read_bytes(),
                  f"Installed file matches the package: {installed.name}")
        config = yaml.safe_load((home / "config.yaml").read_bytes())
        entry = setup.config_entry(config, vault, mapping[0][1])
        check(entry is not None, "The Hermes MCP entry points to the vault and installed server")
        if args.hermes_direct_tools:
            settings = setup.tool_search_settings(config)
            direct = setup.tool_search_is_off(settings)
            if not direct and args.hermes_direct_tools == "core":
                keep = settings.get("keep")
                direct = keep is not None and not setup.direct_tools_missing(keep)
            check(direct, "Hermes Tool Search settings for direct loading")
        exe = setup.resolve_python(entry.get("command")) if entry else None
        check(bool(exe), "MCP Python executable is available")

        settings = vault_backup.read_settings(home / "scripts" / vault_backup.SETTINGS_NAME)
        check(bool(settings) and vault_backup.vault_id(Path(settings["vault"])) == vault_backup.vault_id(vault),
              "Backup settings are linked to the same vault")
        base = Path(settings["backup_dir"]) if settings.get("backup_dir") else None
        check(vault_backup.backup_destination(vault, base).is_dir(), "Vault-specific backup directory")
        if not args.skip_soul:
            check(soul_matches(setup.PAYLOAD, home), "Managed SOUL.md block")
        if args.with_cron:
            jobs = setup.cron_jobs(home)
            has_soul = soul_matches(setup.PAYLOAD, home, include_legacy=True)
            for name, _, kind, payload in setup.CRON_JOBS:
                matches = setup.matching_cron_jobs(jobs, name)
                check(len(matches) == 1, f"One cron job: {name}")
                if len(matches) == 1:
                    valid, detail = setup.cron_job_matches(home, matches[0], kind, payload, has_soul=has_soul)
                    check(valid, f"Cron execution mode: {name}", detail)
        if exe and all(results):
            smoke_runtime(exe, mapping[0][1], home / setup.SESSION_SCRIPT)
    except (Exception, KeyboardInterrupt) as exc:
        check(False, "Installation verification", f"{type(exc).__name__}: {exc}")

    return summary()


def summary() -> int:
    print(f"Verification: {sum(results)} passed, {results.count(False)} failed")
    return int(not all(results))


def run_cli() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    return main()


if __name__ == "__main__":
    raise SystemExit(run_cli())
