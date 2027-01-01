"""Prepare a vault or install the MCP integration in an existing Hermes profile."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import datetime as dt
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from textwrap import indent
from typing import Callable, NamedTuple

import yaml

from cm1b_install.maintenance import manage as manage_daily_backup, parse_time
from payload.scripts import vault_backup
from payload.scripts.osb_platform import cm1b_state_root, file_lock, hermes_cli, hermes_home, remove_empty_directory
from tools.release_manifest import check_manifest

PKG = Path(__file__).resolve().parents[1]
PAYLOAD = PKG / "payload"
MARK_BEGIN = "<!-- BEGIN OBSIDIAN-BRAIN -->"
MARK_END = "<!-- END OBSIDIAN-BRAIN -->"
VAULT_DIRS = ("Inbox", "wiki", "boards", "Logs")
CORE_MCP_TOOLS = ("obsidian_search", "obsidian_read_note", "obsidian_save_note")
HERMES_DIRECT_TOOL_NAMES = tuple(f"mcp__obsidian__{name}" for name in CORE_MCP_TOOLS)
CRON_JOBS = (
    ("Obsidian daily maintenance", "30 22 * * *", "agent", "maintenance_prompt.txt"),
    ("Obsidian vault backup", "15 23 * * *", "script", "vault_backup.py"),
)
# Existing job names are persistent identifiers in older profiles.
LEGACY_CRON_NAMES = {
    "Obsidian daily maintenance": "Obsidian gunluk hafiza bakimi",
    "Obsidian vault backup": "Vault otomatik yedek",
}
LEGACY_PROMPT_DIGESTS = {
    "2208cf0f20cee68ec1071820822b3bea76d12ad25d5fb6c804e0dedaf2d07fc8": "1.2.1",
    "15697ae249e5f7d713659428735ba43c482275c78c85b81d5476ac40d6a85a09": "v11",
    "16eb0e0e38f66e253a682c5ddf9fae8d29e4a135569664e67d9d4cb8e382a29d": "v12",
}
# Hermes stores per-job inference settings independently of the chat model.
CRON_INFERENCE_FIELDS = {"--model": "model", "--provider": "provider",
                         "--reasoning-effort": "reasoning_effort"}
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
SESSION_SCRIPT = "scripts/session_dedupe.py"
COMMAND_PREFIX = "Session command (JSON): "
# PowerShell treats straight and typographic apostrophes as string delimiters.
POWERSHELL_APOSTROPHES = str.maketrans({quote: quote * 2 for quote in "'\u2018\u2019\u201a\u201b"})


class FileChange(NamedTuple):
    path: Path
    before: bytes | None
    after: bytes


def payload_mapping(home: Path) -> list[tuple[Path, Path]]:
    skill = home / "skills/obsidian-brain"
    server = skill / "integrations/obsidian-mcp-server"
    return [
        *((PAYLOAD / "mcp" / name, server / name) for name in
          ("server.py", "vault_ops.py", "write_history.py", "live_capture.py", "embedding_client.py",
           "search_engine.py", "knowledge_schema.py", "knowledge_router.py", "project_bindings.py",
           "project_git.py", "vault_triage.py", "activity.py", "playbooks.py")),
        (PAYLOAD / "skills/scripts/osb_env.py", skill / "scripts/osb_env.py"),
        (PAYLOAD / "scripts/osb_platform.py", skill / "scripts/osb_platform.py"),
        (PAYLOAD / "scripts/review_queue.py", skill / "scripts/review_queue.py"),
        *((PAYLOAD / "scripts" / name, home / "scripts" / name)
          for name in ("coverage_gate.py", "osb_platform.py", "review_queue.py", "session_dedupe.py",
                       "vault_backup.py", "vault_drive_backup.py")),
    ]


def read_existing(path: Path) -> bytes | None:
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"Writing through a link is unsupported: {path}")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def backup_file(path: Path, content: bytes) -> Path:
    stamp = dt.datetime.now()
    while True:
        backup = path.with_name(path.name + stamp.strftime(".%Y%m%d_%H%M%S.bak"))
        try:
            with backup.open("xb") as stream:
                stream.write(content)
            break
        except FileExistsError:
            stamp += dt.timedelta(seconds=1)
    shutil.copystat(path, backup)
    return backup


def atomic_write(path: Path, content: bytes) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".install-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if path.is_file():
            shutil.copymode(path, temp_name)
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


def add_directory(path: Path, created: list[Path]) -> None:
    if not path.is_dir():
        add_directory(path.parent, created)
        path.mkdir()
        created.append(path)


def command_output(cmd: list[str], home: Path | None = None, *, overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    if home is not None:
        env["HERMES_HOME"] = str(home)
    if overrides:
        env.update(overrides)
    return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=90,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)


def resolve_python(command: str) -> str | None:
    return shutil.which(os.path.expanduser(command)) if isinstance(command, str) else None


def mcp_runtime(command: str) -> tuple[bool, str]:
    exe = resolve_python(command)
    if not exe:
        return False, "Python executable not found"
    result = command_output([exe, "-B", "-c", "import yaml; from mcp.server.fastmcp import FastMCP"])
    return result.returncode == 0, f"Python dependency check (exit {result.returncode})"


def stdio_target(entry: object) -> tuple[Path, int, Path] | None:
    """Read the script and vault selected by a local MCP registration."""
    if not isinstance(entry, dict) or any(key in entry for key in ("url", "serverUrl", "httpUrl")):
        return None
    args, env = entry.get("args"), entry.get("env", {})
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args) or not isinstance(env, dict):
        return None
    index = next((i for i, arg in enumerate(args) if not arg.startswith("-")), len(args))
    if index == len(args):
        return None
    script = Path(args[index]).expanduser()
    if not script.is_absolute():
        return None
    from_env = env.get("OBSIDIAN_VAULT_PATH")
    tail = args[index + 1:]
    if not tail:
        selected = from_env
    elif len(tail) == 2 and tail[0] == "--vault":
        selected = tail[1]
    elif len(tail) == 1 and tail[0].startswith("--vault="):
        selected = tail[0].split("=", 1)[1]
    else:
        return None
    if not isinstance(selected, str) or not Path(selected).expanduser().is_absolute():
        return None
    vault = Path(selected).expanduser().resolve()
    if from_env is not None:
        if not isinstance(from_env, str):
            return None
        env_vault = Path(from_env).expanduser()
        if not env_vault.is_absolute() or env_vault.resolve() != vault:
            return None
    return script, index, vault


def checkout_server(script: Path) -> bool:
    """Identify the checkout layout used by the desktop and quick start."""
    return (script == PAYLOAD / "mcp/server.py"
            or (tuple(part.casefold() for part in script.parts[-3:]) == ("payload", "mcp", "server.py")
                and all((script.parent / name).is_file()
                        for name in ("server.py", "vault_ops.py", "write_history.py"))))


def config_entry(config: dict, vault: Path, server: Path, *, allow_checkout: bool = False) -> dict | None:
    servers = config.get("mcp_servers")
    if servers is None:
        return None
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers must be a YAML mapping")
    if "obsidian" not in servers:
        return None
    entry = servers["obsidian"]
    target = stdio_target(entry)
    if target is None:
        raise ValueError("Check the existing obsidian launcher and its vault settings")
    script, _, selected = target
    if selected != vault:
        raise ValueError("The existing obsidian entry is linked to another vault")
    if script.resolve() != server and not (allow_checkout and checkout_server(script)):
        raise ValueError("The existing obsidian entry does not point to the managed MCP server")
    return entry


def yaml_child(node, key: str):
    if isinstance(node, yaml.MappingNode):
        return next((value for name, value in node.value if name.value == key), None)
    return None


def config_with_server(text: str, vault: Path, python_exe: str, server: Path, *, upgrade: bool = False) -> str:
    config = yaml.safe_load(text)
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("config.yaml must be a YAML mapping")
    existing = config_entry(config, vault, server, allow_checkout=True)
    if existing is not None:
        previous = existing.get("command")
        script, index, _ = stdio_target(existing)
        command_change = previous != python_exe and upgrade
        script_change = script.resolve() != server
        if script_change and ("cwd" in existing
                              or {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"} & existing.get("env", {}).keys()
                              or any(arg not in ("-B", "-u") for arg in existing["args"][:index])):
            raise ValueError("Review the custom MCP launch settings before adopting this checkout connection")
        if previous != python_exe and not upgrade:
            if not mcp_runtime(previous)[0]:
                raise ValueError("The existing MCP Python command failed. Use --upgrade to update it")
        if not (command_change or script_change):
            return text
        node = yaml_child(yaml_child(yaml.compose(text), "mcp_servers"), "obsidian")
        entry = dict(existing)
        changes = []
        if command_change:
            command = yaml_child(node, "command")
            if not isinstance(command, yaml.ScalarNode):
                raise ValueError("Set the MCP command field to a single YAML value")
            changes.append((command.start_mark.index, command.end_mark.index, python_exe))
            entry["command"] = python_exe
        if script_change:
            args = yaml_child(node, "args")
            if not isinstance(args, yaml.SequenceNode) or not isinstance(args.value[index], yaml.ScalarNode):
                raise ValueError("Set the MCP args field to a YAML list of strings")
            item = args.value[index]
            changes.append((item.start_mark.index, item.end_mark.index, str(server)))
            entry["args"] = list(existing["args"])
            entry["args"][index] = str(server)
        updated = text
        for start, end, value in sorted(changes, reverse=True):
            updated = updated[:start] + json.dumps(value, ensure_ascii=False) + updated[end:]
    else:
        entry = {"command": python_exe, "args": [str(server)],
                 "env": {"OBSIDIAN_VAULT_PATH": str(vault)}, "timeout": 120}
        newline = "\r\n" if "\r\n" in text else "\n"
        block = indent(yaml.safe_dump({"obsidian": entry}, allow_unicode=True, sort_keys=False), "  ")
        block = block.replace("\n", newline)
        root = yaml.compose(text)
        namespace = yaml_child(root, "mcp_servers")
        header = re.search(r"(?m)^(?:\ufeff)?mcp_servers:[ \t]*(\{\}|null|~)?[ \t]*(?:#[^\r\n]*)?(?=\r?$)", text)
        if isinstance(namespace, yaml.MappingNode) and namespace.flow_style:
            updated = yaml_with_key(text, namespace, "obsidian", entry)
        elif isinstance(root, yaml.MappingNode) and root.flow_style and config.get("mcp_servers") is None:
            updated = yaml_with_key(text, root, "mcp_servers", {"obsidian": entry})
        elif header:
            line = header[0]
            if header[1]:
                start, stop = header.span(1)
                line = text[header.start():start] + text[stop:header.end()]
            rest = text[header.end():].removeprefix(newline)
            updated = text[:header.start()] + line + newline + block + rest
        elif "mcp_servers" not in config:
            gap = newline if text and not text.endswith("\n") else ""
            updated = text + gap + "mcp_servers:" + newline + block
        else:
            raise ValueError("Convert mcp_servers to a block mapping")
    expected = {**config, "mcp_servers": {**(config.get("mcp_servers") or {}), "obsidian": entry}}
    if yaml.safe_load(updated) != expected:
        raise ValueError("The proposed MCP edit changed other YAML values")
    return updated


def tool_search_settings(config: dict) -> dict:
    tools = config.get("tools")
    if tools is None:
        return {}
    if not isinstance(tools, dict):
        raise ValueError("tools must be a YAML mapping")
    search = tools.get("tool_search")
    if search is None:
        return {}
    if isinstance(search, bool):
        return {"enabled": search}
    if not isinstance(search, dict):
        raise ValueError("tools.tool_search must be a YAML mapping or boolean")
    return search


def tool_search_is_off(settings: dict) -> bool:
    return str(settings.get("enabled", "auto")).strip().lower() in {"off", "false", "no", "0"}


def direct_tools_missing(keep: list[str]) -> list[str]:
    if not isinstance(keep, list) or not all(isinstance(pattern, str) for pattern in keep):
        raise ValueError("tools.tool_search.keep must be a YAML list of tool names or patterns")
    return [name for name in HERMES_DIRECT_TOOL_NAMES
            if not any(fnmatchcase(name, pattern.strip()) for pattern in keep)]


def yaml_with_key(text: str, mapping: yaml.MappingNode, key: str, value) -> str:
    """Edit one mapping field while retaining the surrounding YAML."""
    existing = yaml_child(mapping, key)
    if existing is not None:
        start, end = existing.start_mark.index, existing.end_mark.index
        leading_space = " " if start == end else ""
        return text[:start] + leading_space + json.dumps(value, ensure_ascii=False) + text[end:]
    if mapping.flow_style:
        start = text.index("{", mapping.start_mark.index, mapping.end_mark.index) + 1
        insertion = f"{key}: {json.dumps(value, ensure_ascii=False)}"
        return text[:start] + insertion + (", " if mapping.value else " ") + text[start:]
    first = mapping.value[0][0].start_mark
    start = first.index - first.column
    # A byte order mark may precede the first key in a profile.
    if start == 0 and text.startswith("\ufeff"):
        start = 1
    newline = "\r\n" if "\r\n" in text else "\n"
    block = indent(yaml.safe_dump({key: value}, allow_unicode=True, sort_keys=False), " " * first.column)
    return text[:start] + block.replace("\n", newline) + text[start:]


def yaml_with_tool_patterns(text: str, sequence: yaml.SequenceNode, patterns: list[str]) -> str:
    """Insert missing patterns without rewriting the existing list or its comments."""
    start, end = sequence.start_mark.index, sequence.end_mark.index
    token_type = yaml.FlowSequenceStartToken if sequence.flow_style else yaml.BlockEntryToken
    token = next(token for token in yaml.scan(text)
                 if isinstance(token, token_type) and start <= token.start_mark.index < end)
    if sequence.flow_style:
        start = token.end_mark.index
        block = ", ".join(json.dumps(pattern) for pattern in patterns)
        block += ", " if sequence.value else " "
    else:
        start = token.start_mark.index
        newline = "\r\n" if "\r\n" in text else "\n"
        padding = " " * token.start_mark.column
        block = "".join(f"- {json.dumps(pattern)}{newline}{padding}" for pattern in patterns)
    return text[:start] + block + text[start:]


def config_with_direct_tools(text: str, mode: str) -> str:
    config = yaml.safe_load(text)
    settings = tool_search_settings(config)
    if tool_search_is_off(settings):
        return text

    field, value, missing = "enabled", "off", []
    if mode == "core":
        keep = settings.get("keep")
        keep = [] if keep is None else keep
        missing = direct_tools_missing(keep)
        if not missing:
            return text
        field, value = "keep", [*missing, *keep]

    root = yaml.compose(text)
    tools = yaml_child(root, "tools")
    search = yaml_child(tools, "tool_search")
    new_search = {**settings, field: value}
    new_tools = {**(config.get("tools") or {}), "tool_search": new_search}
    if not isinstance(tools, yaml.MappingNode):
        updated = yaml_with_key(text, root, "tools", new_tools)
    elif not isinstance(search, yaml.MappingNode):
        updated = yaml_with_key(text, tools, "tool_search", new_search)
    else:
        keep_node = yaml_child(search, "keep")
        updated = (yaml_with_tool_patterns(text, keep_node, missing)
                   if missing and isinstance(keep_node, yaml.SequenceNode)
                   else yaml_with_key(text, search, field, value))
    expected = {**config, "tools": new_tools}
    if yaml.safe_load(updated) != expected:
        raise ValueError("The proposed Tool Search edit changed other YAML values")
    return updated


def config_with_capture_tool(text: str, server_name: str = "obsidian") -> str:
    """Keep obsidian_capture discoverable when selective Tool Search keep is configured."""
    config = yaml.safe_load(text)
    if not isinstance(config, dict):
        return text
    settings = tool_search_settings(config)
    if tool_search_is_off(settings):
        return text
    keep = settings.get("keep")
    if not isinstance(keep, list) or not all(isinstance(pattern, str) for pattern in keep):
        return text
    tool = f"mcp__{server_name}__obsidian_capture"
    if any(fnmatchcase(tool, pattern.strip()) for pattern in keep):
        return text
    root = yaml.compose(text)
    tools = yaml_child(root, "tools")
    search = yaml_child(tools, "tool_search")
    keep_node = yaml_child(search, "keep")
    if not isinstance(keep_node, yaml.SequenceNode):
        return text
    updated = yaml_with_tool_patterns(text, keep_node, [tool])
    expected = {**config, "tools": {**(config.get("tools") or {}),
                                    "tool_search": {**settings, "keep": [tool, *keep]}}}
    if yaml.safe_load(updated) != expected:
        raise ValueError("The proposed Tool Search edit changed other YAML values")
    return updated


def soul_with_block(text: str) -> str:
    snippet = (PAYLOAD / "soul/soul_snippet.md").read_text(encoding="utf-8").strip()
    newline = "\r\n" if "\r\n" in text else "\n"
    snippet = snippet.replace("\n", newline)
    if MARK_BEGIN in text or MARK_END in text:
        if text.count(MARK_BEGIN) != 1 or text.count(MARK_END) != 1 or text.index(MARK_BEGIN) > text.index(MARK_END):
            raise ValueError("Invalid Obsidian block markers in SOUL.md")
        start, end = text.index(MARK_BEGIN), text.index(MARK_END) + len(MARK_END)
        return text[:start] + snippet + text[end:]
    return text + (newline if text.endswith("\n") else newline * 2 if text else "") + snippet + newline


def plan_files(home: Path, vault: Path, python_exe: str, *, upgrade: bool, skip_soul: bool,
               direct_tools: str | None = None):
    changes: list[FileChange] = []

    def add(path: Path, before: bytes | None, after: bytes) -> None:
        if before != after:
            changes.append(FileChange(path, before, after))

    config = home / "config.yaml"
    original = read_existing(config)
    if original is None:
        raise ValueError("Hermes config.yaml not found. Initialize the Hermes profile first")
    server = payload_mapping(home)[0][1]
    updated = config_with_server(original.decode("utf-8"), vault, python_exe, server, upgrade=upgrade)
    if direct_tools is not None:
        updated = config_with_direct_tools(updated, direct_tools)
    for source, dest in payload_mapping(home):
        previous, incoming = read_existing(dest), source.read_bytes()
        if previous is not None and previous != incoming and not upgrade:
            raise ValueError(f"Installed file differs: {dest.name}. Preview changes with --upgrade.")
        add(dest, previous, incoming)

    settings_path = home / "scripts" / vault_backup.SETTINGS_NAME
    previous = read_existing(settings_path)
    settings = vault_backup.read_settings(settings_path)
    if settings and vault_backup.vault_id(Path(settings["vault"])) != vault_backup.vault_id(vault):
        raise ValueError("The backup settings are linked to another vault")
    if previous is None:
        add(settings_path, None, (json.dumps({"vault": str(vault)}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    custom_base = settings.get("backup_dir")
    backup = vault_backup.backup_destination(vault, Path(custom_base) if custom_base else None)
    if not skip_soul:
        soul = home / "SOUL.md"
        previous = read_existing(soul)
        add(soul, previous, soul_with_block((previous or b"").decode("utf-8")).encode("utf-8"))
    add(config, original, updated.encode("utf-8"))
    return changes, backup


def cron_jobs(home: Path) -> list[dict]:
    raw = read_existing(home / "cron/jobs.json")
    if raw is None:
        return []
    data = json.loads(raw.decode("utf-8-sig"))
    jobs = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(jobs, list) or any(not isinstance(job, dict) or not isinstance(job.get("id"), str)
                                         or not job["id"] for job in jobs):
        raise ValueError("Check the format of Hermes cron/jobs.json")
    if len({job["id"] for job in jobs}) != len(jobs):
        raise ValueError("Hermes cron/jobs.json contains duplicate job IDs")
    return jobs


def render_session_command(home: Path, python_exe: str) -> str:
    argv = [Path(python_exe).as_posix(), "-B", (home / SESSION_SCRIPT).as_posix(),
            "--hermes-home", home.as_posix()]
    powershell = "& " + " ".join(f"'{arg.translate(POWERSHELL_APOSTROPHES)}'" for arg in argv)
    command = {"argv": argv, "bash": shlex.join(argv), "powershell": powershell}
    return json.dumps(command, ensure_ascii=False)


def render_prompt(home: Path, python_exe: str, payload: Path = PAYLOAD) -> str:
    template = (payload / "cron/maintenance_prompt.txt").read_text(encoding="utf-8")
    return template.replace("__SESSION_COMMAND__", render_session_command(home, python_exe))


def maintenance_prompt_matches(payload: Path, home: Path, prompt: str, *, has_soul: bool = True) -> tuple[bool, str]:
    if not isinstance(prompt, str):
        return False, "Maintenance prompt must be text"
    prompt = prompt.strip()
    for line in prompt.split("\n"):
        if line.startswith(COMMAND_PREFIX):
            try:
                python = json.loads(line.removeprefix(COMMAND_PREFIX))["argv"][0]
                if isinstance(python, str) and prompt == render_prompt(home, python, payload).strip():
                    return mcp_runtime(python)
                if isinstance(python, str) and line == COMMAND_PREFIX + render_session_command(home, python):
                    normalized = prompt.replace(line, COMMAND_PREFIX + "__SESSION_COMMAND__", 1)
                    if hashlib.sha256(normalized.encode("utf-8")).hexdigest() == "7a612bb018513894d7b0737f0da905162746e4d02eb026b8e3fa65ac629aea61":
                        return mcp_runtime(python)
            except (ValueError, TypeError, KeyError, IndexError):
                break
    # Verify historical templates after restoring their two path placeholders.
    script = (home / SESSION_SCRIPT).as_posix()
    match = re.search(r'"([^"\r\n]+)" "' + re.escape(script) + r'" candidates\b', prompt)
    if match:
        python = match[1]
        normalized = prompt.replace(f'"{python}" "{script}"',
                                    '"__PYTHON_EXE__" "__HERMES_HOME__/scripts/session_dedupe.py"')
        legacy = LEGACY_PROMPT_DIGESTS.get(hashlib.sha256(normalized.encode("utf-8")).hexdigest())
        if legacy:
            if legacy == "v11" and not has_soul:
                return False, "The v11 cron requires the managed SOUL block"
            ok, detail = mcp_runtime(python)
            return ok, legacy if ok else detail
    return False, "Check the maintenance prompt and its Python executable"


def cron_job_matches(home: Path, job: dict, kind: str, payload: str, *, has_soul: bool) -> tuple[bool, str]:
    schedule = job.get("schedule")
    if not isinstance(schedule, dict) or schedule.get("kind") != "cron" or not isinstance(job.get("enabled"), bool):
        return False, "Invalid cron schedule or enabled state"
    if kind == "agent":
        if job.get("no_agent") or job.get("script") or job.get("monitor_script") or job.get("monitor_url"):
            return False, "The maintenance job must run in agent mode"
        return maintenance_prompt_matches(PAYLOAD, home, job.get("prompt"), has_soul=has_soul)
    script = job.get("script")
    scripts = home / "scripts"
    if (job.get("no_agent") is not True or not isinstance(script, str)
            or (scripts / script).resolve() != scripts / payload
            or job.get("monitor_script") or job.get("monitor_url")):
        return False, "The backup job must run the installed script in no-agent mode"
    return True, ""


def matching_cron_jobs(jobs: list[dict], name: str) -> list[dict]:
    return [job for job in jobs if job.get("name") in (name, LEGACY_CRON_NAMES[name])]


def parse_inference_choice(value: str) -> str:
    if not value or value != value.strip() or not value.isprintable() or value.startswith("-"):
        raise argparse.ArgumentTypeError("Use a non-empty provider or model identifier")
    return value


def cron_inference(args: list[str]) -> dict[str, str]:
    return {field: args[args.index(flag) + 1] for flag, field in CRON_INFERENCE_FIELDS.items()
            if flag in args}


def plan_crons(home: Path, python_exe: str, deliver: str, *, has_soul: bool, executable: Path | None,
               maintenance_time: str | None = None, maintenance_model: str | None = None,
               maintenance_provider: str | None = None, maintenance_effort: str | None = None):
    existing = cron_jobs(home)
    commands = []
    inference = []
    for flag, value in (("--model", maintenance_model), ("--provider", maintenance_provider),
                        ("--reasoning-effort", maintenance_effort)):
        if value is not None:
            inference.extend([flag, value])
    requested = cron_inference(inference)
    for name, schedule, kind, payload in CRON_JOBS:
        matches = matching_cron_jobs(existing, name)
        if matches:
            if len(matches) != 1:
                raise ValueError(f"Duplicate cron name: {name}")
            valid, detail = cron_job_matches(home, matches[0], kind, payload, has_soul=has_soul)
            if not valid:
                raise ValueError(f"{name}: {detail}")
            if kind == "agent":
                print(f"Keeping existing Hermes archive job {matches[0]['id']} at {matches[0]['schedule']['expr']}.")
                for key in CRON_INFERENCE_FIELDS.values():
                    print(f"  {key.replace('_', ' ')}: {matches[0].get(key) or 'Hermes default'}")
                if requested and any(matches[0].get(key) != value for key, value in requested.items()):
                    # Setup and upgrades intentionally preserve existing scheduler jobs.
                    # Hermes' native editor can change an existing inference route.
                    command = ["hermes", "cron", "edit", matches[0]["id"], *inference]
                    print(f"Keeping the existing inference settings for archive job {matches[0]['id']}. "
                          "The installation options set a new job's model. "
                          "Use the Hermes scheduled task editor or cron edit in this profile to change this job.")
                    print("  Bash: " + shlex.join(command))
                    print("  PowerShell: & " + " ".join(
                        f"'{arg.translate(POWERSHELL_APOSTROPHES)}'" for arg in command))
            continue
        if kind == "agent" and maintenance_time:
            hour, minute = map(int, parse_time(maintenance_time).split(":"))
            schedule = f"{minute} {hour} * * *"
        args = ["create", schedule]
        if kind == "agent":
            args.append(render_prompt(home, python_exe))
            args.extend(inference)
        else:
            args.extend(["--no-agent", "--script", payload])
        commands.append((name, args + ["--name", name, "--catch-up", "on", "--deliver", deliver]))

    if not commands:
        return None, {job["id"] for job in existing}, commands
    candidates = hermes_cli(home, executable)
    if not candidates:
        raise ValueError("Hermes CLI not found. Check PATH before configuring cron")
    # Some Hermes versions briefly hold package-manager leases after --help exits.
    # Cleanup of the disposable probe must not override its capability result.
    with tempfile.TemporaryDirectory(prefix="obsidian-cron-probe-", ignore_cleanup_errors=True) as isolated:
        flags = {"--name", "--catch-up", "--deliver", "--script", "--no-agent"}
        flags.update(flag for _, args in commands for flag in CRON_INFERENCE_FIELDS if flag in args)
        closest_missing = None
        for cli in candidates:
            try:
                create = command_output([cli, "cron", "create", "--help"], Path(isolated))
                if create.returncode:
                    continue
                options = set(re.findall(r"(?<![\w-])--[\w-]+", create.stdout + "\n" + create.stderr))
                missing = flags - options
                if closest_missing is None or len(missing) < len(closest_missing):
                    closest_missing = missing
                if missing:
                    continue
                remove = command_output([cli, "cron", "remove", "--help"], Path(isolated))
                if remove.returncode == 0:
                    return cli, {job["id"] for job in existing}, commands
            except (OSError, subprocess.SubprocessError):
                continue
    if closest_missing is None:
        requirement = "a CLI that can run cron create --help"
    elif closest_missing:
        requirement = f"cron create options {', '.join(sorted(closest_missing))}"
    else:
        requirement = "cron remove"
    raise ValueError(f"Hermes scheduling requires {requirement}. "
                     "Upgrade Hermes, choose a compatible executable with --hermes-cli, "
                     "or install without --with-cron")


def apply_install(home: Path | None, folders: list[Path], changes: list[FileChange], cli: str | None,
                  old_job_ids: set[str], cron_commands: list, verify_cmd: list[str] | None,
                  on_verified: Callable[[], object] | None = None) -> None:
    created_dirs: list[Path] = []
    applied: list[FileChange] = []
    snapshots: list[Path] = []
    attempted: set[str] = set()
    try:
        for folder in folders:
            add_directory(folder, created_dirs)
        for change in changes:
            if read_existing(change.path) != change.before:
                raise RuntimeError(f"Changed after planning: {change.path}")
            add_directory(change.path.parent, created_dirs)
            if change.before is not None:
                snapshots.append(backup_file(change.path, change.before))
            atomic_write(change.path, change.after)
            applied.append(change)
        if cron_commands:
            store = home / "cron/jobs.json"
            original_jobs = read_existing(store)
            if original_jobs is not None:
                snapshots.append(backup_file(store, original_jobs))
        for name, args in cron_commands:
            attempted.add(name)
            result = command_output([cli, "cron", *args], home)
            saved = [job for job in cron_jobs(home) if job.get("name") == name and job["id"] not in old_job_ids]
            if (result.returncode or len(saved) != 1 or saved[0].get("enabled") is not True
                    or saved[0].get("schedule", {}).get("expr") != args[1]):
                raise RuntimeError(f"Could not verify cron job: {name} (exit {result.returncode})")
            requested = cron_inference(args)
            if any(saved[0].get(key) != value for key, value in requested.items()):
                raise RuntimeError(f"Hermes did not save the requested inference settings for {name}")
        if verify_cmd:
            result = command_output(verify_cmd)
            print(result.stdout.strip() or result.stderr.strip())
            if result.returncode:
                raise RuntimeError("Installation verification failed")
        if on_verified:
            on_verified()
    except (Exception, KeyboardInterrupt) as error:
        remaining = []
        if attempted:
            try:
                added = [job for job in cron_jobs(home)
                         if job["id"] not in old_job_ids and job.get("name") in attempted]
                for job in reversed(added):
                    try:
                        command_output([cli, "cron", "remove", job["id"]], home)
                    except (OSError, subprocess.SubprocessError):
                        pass
                active = {job["id"] for job in cron_jobs(home)}
                remaining.extend(f"cron {job['id']}" for job in added if job["id"] in active)
            except (OSError, ValueError, subprocess.SubprocessError):
                remaining.append("cron/jobs.json")
        for change in reversed(applied):
            try:
                if read_existing(change.path) != change.after:
                    raise RuntimeError("Another process changed the file")
                if change.before is None:
                    change.path.unlink()
                else:
                    atomic_write(change.path, change.before)
            except (OSError, ValueError, RuntimeError):
                remaining.append(str(change.path))
        if not remaining:
            for path in snapshots:
                try:
                    path.unlink()
                except OSError:
                    remaining.append(str(path))
        cleanup_deadline = time.monotonic() + 0.25
        for directory in reversed(created_dirs):
            try:
                remove_empty_directory(directory, deadline=cleanup_deadline)
            except FileNotFoundError:
                pass
            except OSError:
                remaining.append(str(directory))
        if remaining:
            raise RuntimeError(f"{error}. Review these items to finish rollback: " + ", ".join(remaining)) from error
        raise RuntimeError(f"{error}. Installation changes were rolled back.") from error
    for path in snapshots:
        print(f"Backup: {path}")


def check_vault_location(vault: Path, state: Path) -> None:
    """Use the same resolved target boundaries in the CLI and desktop."""
    if vault.name.casefold() == ".obsidian":
        raise ValueError("Choose the vault folder that contains .obsidian.")
    if vault.exists() and not vault.is_dir():
        raise ValueError("Choose an existing folder for your Obsidian vault.")
    state = state.resolve()
    if vault.is_relative_to(state) or state.is_relative_to(vault):
        raise ValueError("Keep the vault separate from CM1B settings.")
    if vault.is_relative_to(PKG) or PKG.is_relative_to(vault):
        raise ValueError("Choose a vault outside the CM1B source folder.")


def check_vault_folders(folders: list[Path]) -> None:
    for folder in folders:
        if folder.is_symlink() or folder.resolve() != folder:
            raise ValueError("Choose vault directories without links.")
        if folder.exists() and not folder.is_dir():
            raise ValueError("A required vault folder is already a file.")


def print_mcp_config(vault: Path) -> None:
    entry = {"command": sys.executable, "args": ["-B", str(PAYLOAD / "mcp/server.py"), "--vault", str(vault)]}
    print(json.dumps({"mcpServers": {"obsidian": entry}}, indent=2, ensure_ascii=False))


def main() -> int:
    ap = argparse.ArgumentParser(description="Set up an Obsidian vault and the Hermes MCP integration")
    ap.add_argument("--vault", required=True, type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Apply the installation")
    mode.add_argument("--dry-run", dest="apply", action="store_false", help="Preview the installation (default)")
    ap.set_defaults(apply=False)
    target = ap.add_mutually_exclusive_group()
    target.add_argument("--vault-only", action="store_true", help="Prepare the vault directories only")
    target.add_argument("--print-mcp-config", action="store_true", help="Print stdio client settings as JSON")
    target.add_argument("--quick-start", action="store_true",
                        help="Prepare and verify the vault, or install into an explicit Hermes profile")
    ap.add_argument("--hermes-home", type=Path)
    ap.add_argument("--hermes-cli", type=Path, help="Hermes executable to use for cron")
    ap.add_argument("--upgrade", "--force", action="store_true", help="Back up and update installer-managed files")
    cron = ap.add_mutually_exclusive_group()
    cron.add_argument("--with-cron", action="store_true", help="Schedule Hermes maintenance and local backups")
    cron.add_argument("--skip-cron", dest="with_cron", action="store_false")
    ap.set_defaults(with_cron=False)
    ap.add_argument("--hermes-maintenance-time", type=parse_time, metavar="HH:MM",
                    help="Local start time for a new Hermes archive job created with --with-cron")
    ap.add_argument("--hermes-maintenance-model", type=parse_inference_choice, metavar="MODEL",
                    help="Optional model for a new Hermes archive job (otherwise follow Hermes configuration)")
    ap.add_argument("--hermes-maintenance-provider", type=parse_inference_choice, metavar="PROVIDER",
                    help="Optional configured provider for a new Hermes archive job")
    ap.add_argument("--hermes-maintenance-effort", choices=REASONING_EFFORTS, metavar="LEVEL",
                    help="Optional reasoning effort for a new Hermes archive job")
    ap.add_argument("--daily-backup", type=parse_time, metavar="HH:MM",
                    help="Schedule a verified local backup for this vault with the host scheduler")
    ap.add_argument("--deliver", default="local", help="Delivery target for new cron jobs")
    ap.add_argument("--skip-soul", action="store_true")
    ap.add_argument("--hermes-direct-tools", nargs="?", const="core", choices=("core", "all"),
                    help="Load core CM1B tools directly using Hermes Tool Search keep. "
                         "Use all to turn off Tool Search for this profile.")
    args = ap.parse_args()
    if args.print_mcp_config and args.apply:
        ap.error("--print-mcp-config cannot be combined with --apply")
    if args.print_mcp_config and args.daily_backup:
        ap.error("--daily-backup requires an installation, not --print-mcp-config")
    if args.hermes_maintenance_time and not args.with_cron:
        ap.error("--hermes-maintenance-time requires --with-cron")
    if any(value is not None for value in (args.hermes_maintenance_model, args.hermes_maintenance_provider,
                                          args.hermes_maintenance_effort)):
        if not args.with_cron or args.vault_only or args.print_mcp_config:
            ap.error("Hermes maintenance inference options require --with-cron and a Hermes profile installation")
    if args.hermes_direct_tools and (args.vault_only or args.print_mcp_config):
        ap.error("--hermes-direct-tools requires a Hermes profile installation")
    if args.quick_start and args.hermes_home is None and (
        args.hermes_cli is not None or args.upgrade or args.with_cron or args.skip_soul
        or args.hermes_direct_tools or args.deliver != "local"
    ):
        ap.error("Hermes options in quick start require --hermes-home")
    try:
        check_manifest(PKG)
        vault = args.vault.expanduser().resolve()
        check_vault_location(vault, cm1b_state_root())
        if args.print_mcp_config:
            print_mcp_config(vault)
            return 0
        if args.daily_backup:
            manage_daily_backup(vault, "set", args.daily_backup, preview=True)
        folders = [vault / name for name in VAULT_DIRS]
        profile = None
        if args.quick_start:
            profile = args.hermes_home
        elif not args.vault_only:
            profile = args.hermes_home or hermes_home()
        home = profile.expanduser().resolve() if profile is not None else None
        if any(
            left.is_relative_to(right) or right.is_relative_to(left)
            for left, right in ((PKG, vault), (PKG, home), (vault, home)) if right is not None
        ):
            raise ValueError("Choose separate directories for the CM1B source, vault, and Hermes profile")
        with ExitStack() as locks:
            if args.apply:
                # A standalone install and a profile install can prepare the same vault.
                scopes = {os.path.normcase(str(path)) for path in (vault, home) if path is not None}
                for scope in sorted(scopes):
                    token = hashlib.sha256(scope.encode("utf-8")).hexdigest()
                    locks.enter_context(file_lock(Path(tempfile.gettempdir()) / f"obsidian-setup-{token}.lock"))
            check_vault_folders(folders)
            changes, cli, prior_ids, commands = [], None, set(), []
            verifier = ([sys.executable, "-B", str(PKG / "verify.py"), "--vault", str(vault)]
                        if args.quick_start or home is not None else None)
            if home is not None:
                if not mcp_runtime(sys.executable)[0]:
                    raise ValueError("Install Python dependencies with uv sync --locked")
                changes, backup = plan_files(home, vault, sys.executable, upgrade=args.upgrade,
                                             skip_soul=args.skip_soul, direct_tools=args.hermes_direct_tools)
                folders.append(backup)
                verifier.extend(["--hermes", str(home)])
                if args.with_cron:
                    soul = home / "SOUL.md"
                    has_soul = not args.skip_soul or (soul.is_file() and MARK_BEGIN in soul.read_text(encoding="utf-8"))
                    cli, prior_ids, commands = plan_crons(
                        home, sys.executable, args.deliver, has_soul=has_soul, executable=args.hermes_cli,
                        maintenance_time=args.hermes_maintenance_time,
                        maintenance_model=args.hermes_maintenance_model,
                        maintenance_provider=args.hermes_maintenance_provider,
                        maintenance_effort=args.hermes_maintenance_effort)
                    verifier.append("--with-cron")
                if args.skip_soul:
                    verifier.append("--skip-soul")
                if args.hermes_direct_tools:
                    verifier.extend(["--hermes-direct-tools", args.hermes_direct_tools])
            elif verifier is not None:
                verifier.append("--vault-only")
            for path in [*folders, *(change.path.parent for change in changes)]:
                invalid = next((part for part in (path, *path.parents) if part.exists() and not part.is_dir()), None)
                if invalid is not None:
                    raise ValueError(f"Expected a directory but found a file: {invalid}")
            print(f"{'Apply' if args.apply else 'Preview'} | vault: {vault}")
            if home is not None:
                print(f"Hermes profile: {home}")
            if args.hermes_direct_tools == "core":
                print("Direct Hermes tools | " + ", ".join(CORE_MCP_TOOLS))
                print("Selective loading with Tool Search on requires Hermes support for tools.tool_search.keep.")
            elif args.hermes_direct_tools == "all":
                print("Direct Hermes tools | Tool Search off for this profile")
            for path in folders:
                if not path.is_dir():
                    print(f"Directory: {path}")
            for change in changes:
                print(f"{'Update' if change.before is not None else 'Create'}: {change.path}")
            for name, cron_args in commands:
                print(f"Cron: {name} | {cron_args[1]}")
                if name == CRON_JOBS[0][0]:
                    selected = cron_inference(cron_args)
                    for key in CRON_INFERENCE_FIELDS.values():
                        print(f"  {key.replace('_', ' ')}: {selected.get(key, 'Hermes default')}")
            if args.daily_backup:
                print(f"Daily local backup: {args.daily_backup} (local time)")
            if args.apply:
                def schedule_backup():
                    manage_daily_backup(vault, "set", args.daily_backup)

                apply_install(home, folders, changes, cli, prior_ids, commands, verifier,
                              schedule_backup if args.daily_backup else None)
        if not args.apply:
            print("Preview complete. Add --apply to install.")
        elif verifier is None:
            print("Vault directories prepared. Run verify.py with --vault-only to test the MCP server.")
        else:
            print("Installation verified.")
            if args.quick_start and home is None:
                print("\nMCP client settings")
                print_mcp_config(vault)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def run_cli() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    return main()


if __name__ == "__main__":
    raise SystemExit(run_cli())
