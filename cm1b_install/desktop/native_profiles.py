"""Adapt client-specific stdio settings to the common CM1B registration shape."""
from __future__ import annotations

import codecs
import io

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
import yaml

PLUGIN = "@deepseek-ai/dsh-mcp-client"
PLUGIN_ID = "mcp-cm1b"


def opencode_server(entry):
    if not isinstance(entry, dict) or entry.get("type") != "local":
        return None
    command = entry.get("command")
    if (not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command)
            or {"args", "env"} & entry.keys() or not isinstance(entry.get("environment", {}), dict)):
        return None
    server = dict(entry, command=command[0], args=command[1:])
    if "environment" in server:
        server["env"] = server.pop("environment")
    return server


def opencode_entry(server):
    entry = dict(server, type="local")
    entry["command"] = [entry["command"], *entry.pop("args")]
    if "env" in entry:
        entry["environment"] = entry.pop("env")
    return entry


class HarnessConfig:
    """Edit only the matching stdio plugin in the Desktop profile patch."""

    def __init__(self, text):
        self.editor = YAML()
        self.editor.preserve_quotes = True
        self.editor.width = 1_000_000
        self.text = text
        try:
            self.document = self.editor.load(text)
            self.original = yaml.safe_load(text)
        except (YAMLError, yaml.YAMLError) as error:
            raise ValueError("Review the DeepSeek Harness profile patch before connecting.") from error
        if self.document is None and not text.strip():
            self.document, self.original = [], []
        if not isinstance(self.document, list):
            raise ValueError("Expected a list of plugins in cordis.patch.yml.")
        self.servers = {}
        self.indices = {}
        for index, row in enumerate(self.document):
            if not isinstance(row, dict):
                raise ValueError("Review the DeepSeek Harness plugin list.")
            config = row.get("config")
            is_mcp = row.get("name") == PLUGIN and isinstance(config, dict)
            name = config.get("serverName") if is_mcp else None
            if row.get("id") == PLUGIN_ID and name != "cm1b":
                raise ValueError("The profile already uses the CM1B plugin ID.")
            if not isinstance(name, str):
                continue
            if name not in ("cm1b", "obsidian"):
                self.servers[name] = dict(config)
                continue
            if name in self.servers or config.get("transport") != "stdio" or row.get("disabled"):
                raise ValueError("Review the existing DeepSeek Harness MCP server first.")
            self.indices[name] = index
            self.servers[name] = dict(config)

    def edit(self, name, entry, before):
        index = self.indices.get(name)
        expected = self.original.copy()
        if entry is None:
            if index is None:
                return before
            row = self.document[index]
            if set(row) != {"name", "id", "config"} or row["id"] != PLUGIN_ID:
                raise ValueError("Disable this custom plugin in DeepSeek Harness.")
            del self.document[index]
            del expected[index]
        else:
            config = dict(entry, transport="stdio", serverName=name)
            if index is None:
                if name != "cm1b":
                    raise ValueError("Reconnect this custom server in DeepSeek Harness.")
                plugin = {"id": PLUGIN_ID, "name": PLUGIN, "config": config}
                self.document.append(plugin)
                expected.append(plugin)
            else:
                if self.servers[name] == config:
                    return before
                self.document[index]["config"].update(config)
                expected[index] = dict(expected[index], config=config)
        stream = io.StringIO()
        self.editor.dump(self.document, stream)
        text = stream.getvalue()
        if yaml.safe_load(text) != expected:
            raise ValueError("The edit would change other DeepSeek Harness settings.")
        if "\r\n" in self.text:
            text = text.replace("\n", "\r\n")
        return (codecs.BOM_UTF8 if (before or b"").startswith(codecs.BOM_UTF8) else b"") + text.encode("utf-8")
