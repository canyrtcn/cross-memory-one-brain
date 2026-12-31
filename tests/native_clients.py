"""Run documented installation paths against locally installed, signed-out clients."""
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from cm1b_install.desktop.clients import Desktop, find_clients
from cm1b_install.desktop.connections import Configuration
from cm1b_install.setup_cli import PKG
from cm1b_install.verify_installation import call_tool
from payload.scripts.osb_platform import file_lock
from tests.filesystem import TemporaryDirectory


CLIENTS = {"codex": "codex", "claude-code": "claude", "hermes": "hermes", "antigravity": "agy"}
CREATE_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
EXPECTED_TOOLS = {
    "obsidian_backlinks", "obsidian_capture", "obsidian_get_skill", "obsidian_list_skills",
    "obsidian_move_note", "obsidian_prepare_write", "obsidian_project_context",
    "obsidian_read_note", "obsidian_replace_text", "obsidian_save_note",
    "obsidian_search", "obsidian_undo_operation", "obsidian_update_note", "obsidian_validate_note",
    "obsidian_vault_health",
}


class RpcRejected(RuntimeError):
    def __init__(self, application: str, method: str, error: dict):
        super().__init__(f"{application} rejected {method}: {error}")
        self.method = method
        self.code = error.get("code")
        self.message = error.get("message")


def executables() -> dict[str, str]:
    commands = {}
    for kind, name in CLIENTS.items():
        command = os.environ.get(f"CM1B_TEST_{name.upper()}") or shutil.which(name)
        if not command:
            raise RuntimeError(f"Install {name} or set CM1B_TEST_{name.upper()} to its executable")
        commands[kind] = str(Path(command).absolute())
    return commands


def isolated_environment(root: Path, commands: dict[str, str]) -> dict[str, str]:
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "DISPLAY",
            "XAUTHORITY", "LD_LIBRARY_PATH", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    for name, folder in {
        "HOME": "home", "USERPROFILE": "home", "APPDATA": "roaming", "LOCALAPPDATA": "local",
        "XDG_CONFIG_HOME": "config", "XDG_STATE_HOME": "state", "XDG_CACHE_HOME": "cache",
        "XDG_DATA_HOME": "data", "XDG_RUNTIME_DIR": "runtime", "TMP": "tmp", "TEMP": "tmp", "TMPDIR": "tmp",
        "CLAUDE_CONFIG_DIR": "claude", "CODEX_HOME": "codex", "HERMES_HOME": "hermes",
        "OBSIDIAN_LOG_DIR": "logs",
    }.items():
        path = root / folder
        path.mkdir(mode=0o700, exist_ok=True)
        env[name] = str(path)
    env["PATH"] = os.pathsep.join([*(str(Path(exe).parent) for exe in commands.values()), env.get("PATH", "")])
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", CI="1", NO_COLOR="1",
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               UV_CACHE_DIR=str(root.parent / "uv-cache"), UV_NO_PROGRESS="1",
               OBSIDIAN_ENV_FILE=str(root / "unused.env"), OBSIDIAN_SEARCH_SEMANTIC="0",
               OBSIDIAN_POST_WRITE_CMD="", OBSIDIAN_POST_WRITE_ARGV="",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
    (Path(env["HERMES_HOME"]) / "config.yaml").write_text("{}\n", encoding="utf-8")
    return env


def run(argv: list[str], cwd: Path, *, timeout: int = 90) -> str:
    result = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout, creationflags=CREATE_FLAGS)
    if result.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


@contextmanager
def native_client(argv: list[str], project: Path) -> Iterator:
    with subprocess.Popen(argv, cwd=project, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                          creationflags=CREATE_FLAGS) as process:
        lines = Queue()
        executable = Path(argv[0]).name

        def receive():
            try:
                for line in process.stdout:
                    lines.put(json.loads(line))
            finally:
                lines.put(None)

        Thread(target=receive, daemon=True).start()

        def exchange(message, matches=None):
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            if matches is None:
                return None
            deadline = monotonic() + 40
            try:
                while monotonic() < deadline:
                    reply = lines.get(timeout=max(0.1, deadline - monotonic()))
                    if reply is None:
                        raise RuntimeError(f"{executable} stopped before responding")
                    if matches(reply):
                        return reply
            except Empty:
                pass
            raise TimeoutError(f"{executable} timed out waiting for a response")

        try:
            yield exchange
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@contextmanager
def native_rpc(argv: list[str], project: Path) -> Iterator:
    with native_client(argv, project) as exchange:
        def send(method, params=None, *, request=None):
            message = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                message["params"] = params
            if request is None:
                exchange(message)
                return None
            message["id"] = request
            reply = exchange(message, lambda response: response.get("id") == request)
            if "error" in reply:
                raise RpcRejected(Path(argv[0]).name, method, reply["error"])
            return reply["result"]

        yield send


def connect_manually(kind, command, project, entry):
    launcher = [entry["command"], *entry["args"]]
    if kind == "claude-code":
        run([command, "mcp", "add", "--scope", "local", "--transport", "stdio", "cm1b", "--", *launcher], project)
    elif kind == "codex":
        run([command, "mcp", "add", "cm1b", "--", *launcher], project)
    elif kind == "antigravity":
        path = Path.home() / ".gemini/config/mcp_config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"mcpServers": {"cm1b": entry}}), encoding="utf-8")


def verify_native(kind, command, project, codex_id="cm1b") -> set[str] | None:
    if kind == "codex":
        with native_rpc([command, "app-server"], project) as send:
            send("initialize", {"clientInfo": {"name": "cm1b-native-check", "version": "1"}}, request=1)
            send("initialized")
            status = send("mcpServerStatus/list", {"serverName": codex_id}, request=2)
        server = next(row for row in status["data"] if row["name"] == codex_id)
        return set(server["tools"])
    if kind == "hermes":
        # A new profile may provision its isolated Hermes runtime before MCP starts.
        result = run([command, "mcp", "test", "obsidian"], project, timeout=180)
        total = re.search(r"Tools discovered: (\d+)", result)
        tools = set(re.findall(r"(?m)^[ \t]+(obsidian_\w+)[ \t]{2,}", result))
        assert total and len(tools) == int(total.group(1)), result
        return tools
    result = run([command, "mcp", "list"], project)
    row = next((line for line in result.splitlines() if "cm1b" in line), "")
    assert row and "disabled" not in row.casefold(), result
    if kind == "antigravity":
        return verify_antigravity(command, project)
    assert re.search(r"\bConnected\s*$", row, re.IGNORECASE), result
    return verify_claude(command, project)


def verify_claude(command: str, project: Path) -> set[str]:
    # Use Claude Code's Agent SDK control transport without sending a model prompt.
    argv = [command, "--print", "--verbose", "--input-format", "stream-json",
            "--output-format", "stream-json", "--no-session-persistence", "--tools", ""]
    with native_client(argv, project) as exchange:
        def request(subtype: str) -> dict:
            identifier = uuid4().hex
            message = {"type": "control_request", "request_id": identifier,
                       "request": {"subtype": subtype}}
            reply = exchange(message, lambda row: row.get("response", {}).get("request_id") == identifier)
            response = reply["response"]
            if response["subtype"] != "success":
                raise RuntimeError(f"Claude Code rejected {subtype}: {response.get('error')}")
            return response["response"]

        request("initialize")
        deadline = monotonic() + 45
        while monotonic() < deadline:
            status = request("mcp_status")
            server = next((row for row in status["mcpServers"] if row["name"] == "cm1b"), None)
            if server and server["status"] == "connected":
                return {tool["name"] for tool in server["tools"]}
            if server and server["status"] != "pending":
                raise RuntimeError(f"Claude Code reports {server['status']} for cm1b")
            sleep(0.2)
    raise RuntimeError("Claude Code did not discover the CM1B MCP tools")


def verify_antigravity(command: str, project: Path) -> set[str] | None:
    settings = Path.home() / ".gemini"
    cache = settings / "antigravity-cli/mcp/cm1b"
    argv = [command, "acp", "--stdio", "--disable-telemetry", "--sandbox",
            "--include-default-customizations=false", "--gemini-dir", str(settings)]
    with native_rpc(argv, project) as send:
        send("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                            "clientInfo": {"name": "cm1b-native-check", "version": "1"}}, request=1)
        try:
            send("session/new", {"cwd": str(project), "mcpServers": []}, request=2)
        except RpcRejected as error:
            if (error.method, error.code, error.message) == ("session/new", -32000, "Authentication required"):
                return None
            raise
        deadline = monotonic() + 45
        while monotonic() < deadline:
            tools = {path.stem for path in cache.glob("obsidian_*.json")}
            if EXPECTED_TOOLS <= tools:
                return tools
            sleep(0.2)
    raise RuntimeError("Antigravity did not discover the CM1B MCP tools")


def register_from_desktop(clients: dict, desktop: Desktop) -> None:
    import tkinter as tk

    from cm1b_install.desktop.window import IntegrationWindow

    root = tk.Tk()
    root.withdraw()
    app = IntegrationWindow(root, desktop)
    errors = []
    root.report_callback_exception = lambda _, error, __: errors.append(error)

    def settle():
        deadline = monotonic() + 70
        while app.busy:
            root.update()
            assert monotonic() < deadline, app.feedback.get()
            sleep(0.01)
        root.update()
        assert not errors, errors

    try:
        settle()
        for kind, client in clients.items():
            assert client.installed, kind
            item = next(item for item, (candidate, _) in app.rows.items() if candidate == client)
            app.apps.selection_set(item)
            root.update()
            app.primary.invoke()
            app.connection_prompt.buttons["Connect with auto-save"].invoke()
            settle()
            assert app.app_state.get() == "Configured", app.feedback.get()
            app.disable.invoke()
            settle()
            assert app.app_state.get() == "Disabled", app.feedback.get()
            app.primary.invoke()
            settle()
            assert app.app_state.get() == "Configured", app.feedback.get()
    finally:
        app.worker.shutdown()
        root.destroy()


async def handoff(entries: dict, project: Path, vault: Path, desktop=False) -> dict[str, set[str]]:
    inventories = {}
    workspace = project / "RiverAtlas"
    workspace.mkdir()
    hint = "Inbox/automatic-notes/RiverAtlas and Bay Portal.md"
    (vault / hint).parent.mkdir(parents=True, exist_ok=True)
    (vault / hint).write_text("Synthetic context for verification.", encoding="utf-8")
    with anyio.fail_after(105):
        for index, (kind, entry) in enumerate(entries.items()):
            env = {**os.environ, **entry.get("env", {})}
            if desktop:
                assert env.get("OBSIDIAN_LIVE_CAPTURE") == "1", kind
            else:
                env["OBSIDIAN_LIVE_CAPTURE"] = "1"
            params = StdioServerParameters(command=entry["command"], args=entry["args"], cwd=project, env=env)
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
                greeting = await client.initialize()
                assert "live capture is enabled" in (greeting.instructions or "")
                response = await client.list_tools()
                assert response.nextCursor is None, f"{kind} tool list unexpectedly needs pagination"
                inventories[kind] = {tool.name for tool in response.tools}
                assert EXPECTED_TOOLS <= inventories[kind], (kind, EXPECTED_TOOLS - inventories[kind])
                context = await call_tool(client, "obsidian_project_context", {"workspace": str(workspace)})
                assert not context["bound"] and not context["active_decisions"], kind
                assert context["recovery"]["unverified_paths"] == [hint], kind
                assert "Synthetic context" not in json.dumps(context), kind
                confirmed = await call_tool(client, "obsidian_read_note", {"path": hint})
                assert "Synthetic context" in confirmed["content"], kind
                if index:
                    old = f"Inbox/example-{index - 1}.md"
                    read = await call_tool(client, "obsidian_read_note", {"path": old})
                    assert f"Independent sample {index - 1}." in read["content"], read
                path = f"Inbox/example-{index}.md"
                note = {"title": f"Fixture {index}", "path": path, "content": f"Independent sample {index}."}
                assert (await call_tool(client, "obsidian_save_note", note))["saved"] == path
                # Exercise the optional protocol using the exact registered command.
                # This is a client harness and does not assume an agent chose a tool.
                fact = {"text": "The Alpine workshop now uses linen for all presentation covers.",
                        "live_type": "decision"}
                capture = await call_tool(client, "obsidian_capture", fact)
                assert capture["status"] == "saved" and capture.get("rev"), (kind, capture)
                reread = await call_tool(client, "obsidian_read_note", {"path": capture["saved"]})
                assert fact["text"] in reread["content"]
                repeated = await call_tool(client, "obsidian_capture", fact)
                assert repeated["status"] == "already_recorded", (kind, repeated)
                undo = await call_tool(client, "obsidian_undo_operation", {
                    "operation_id": capture["undo_operation"], "apply": True,
                })
                assert undo["applied"] and not (vault / capture["saved"]).exists()
    assert len(list((vault / "Inbox").glob("example-*.md"))) == len(entries)
    return inventories


def run_route(route: str, root: Path, commands: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    env = isolated_environment(root, commands)
    project, vault = root / "work", root / "Example Vault's café & notes"
    project.mkdir()
    vault.mkdir()
    setup = [sys.executable, "-B", "setup.py", "--vault", str(vault)]
    with patch.dict(os.environ, env, clear=True):
        desktop = replace(Desktop.current(), sandbox=root)
        clients = {client.kind: client for client in find_clients(desktop) if client.kind in commands}
        if route == "desktop":
            setting = desktop.roaming / "obsidian/obsidian.json"
            setting.parent.mkdir(parents=True)
            setting.write_text(json.dumps({"vaults": {"audit": {"path": str(vault)}}}), encoding="utf-8")
            register_from_desktop(clients, desktop)
        else:
            setup += ["--quick-start" if route == "agent" else "--vault-only"]
            run([*setup, "--dry-run"], PKG)
            run([*setup, "--apply"], PKG)
            run([sys.executable, "-B", "verify.py", "--vault", str(vault), "--vault-only"], PKG)
            entry = json.loads(run([sys.executable, "-B", "setup.py", "--vault", str(vault), "--print-mcp-config"],
                                   PKG))["mcpServers"]["obsidian"]
            for kind, command in commands.items():
                connect_manually(kind, command, project, entry)
            hermes_setup = [sys.executable, "-B", "setup.py", "--vault", str(vault), "--hermes-home",
                            str(clients["hermes"].config.parent)]
            if route == "agent":
                hermes_setup += ["--quick-start", "--skip-soul"]
            run([*hermes_setup, "--dry-run"], PKG)
            run([*hermes_setup, "--apply"], PKG)

        codex_id = "CM1B" if route == "desktop" else "cm1b"
        native = {kind: verify_native(kind, command, project, codex_id) for kind, command in commands.items()}
        entries = {}
        for kind, client in clients.items():
            if kind == "claude-code" and route != "desktop":
                data = json.loads(client.config.read_bytes())["projects"]
                servers = next(row["mcpServers"] for row in data.values() if "cm1b" in row.get("mcpServers", {}))
            else:
                servers = Configuration(client).servers
            entries[kind] = servers[{"hermes": "obsidian", "codex": codex_id}.get(kind, "cm1b")]
        assert clients.keys() == commands.keys()
        inventories = anyio.run(handoff, entries, project, vault, route == "desktop")
        tools = next(iter(inventories.values()))
        results = {}
        for kind, inventory in inventories.items():
            assert inventory == tools, (kind, inventory ^ tools)
            if native[kind] is None:
                results[kind] = f"native settings read; ACP authentication required; stdio verified ({len(tools)} tools)"
            else:
                assert native[kind] == inventory, (kind, native[kind] ^ inventory)
                results[kind] = f"native MCP discovery ({len(tools)} tools)"
        return results, sorted(tools)


def main() -> None:
    commands = executables()
    with TemporaryDirectory(prefix="cm1b-native-") as directory:
        workspace = Path(directory).resolve()
        try:
            for route in ("manual", "agent", "desktop"):
                print(f"Checking {route}", flush=True)
                root = workspace / route
                root.mkdir()
                results, tools = run_route(route, root, commands)
                print(json.dumps({"platform": sys.platform, "route": route, "clients": results,
                                  "tools": tools, "cross_client_writes_and_reads": True,
                                  "opt_in_capture_read_deduplicate_undo": True}), flush=True)
        finally:
            # Hermes may finish its initial plug-in setup in a detached process.
            # Wait on the installer lock in each disposable profile before cleanup.
            for lock in workspace.glob("*/hermes/cache/default-plugins.lock"):
                if lock.is_file() and lock.resolve().is_relative_to(workspace):
                    with file_lock(lock, timeout=120):
                        pass


if __name__ == "__main__":
    main()
