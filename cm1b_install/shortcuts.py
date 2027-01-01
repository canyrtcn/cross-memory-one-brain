"""Explicit, reversible local shortcuts. Rendering or previewing never executes a recipe."""
from __future__ import annotations

import argparse
from pathlib import Path

from payload.mcp.playbooks import SHORTCUTS, instructions
from payload.scripts.review_queue import filesafe
from .desktop.clients import Desktop, find_clients

SUPPORTED = ("codex", "claude-code", "opencode", "hermes")


def invocation(kind, name):
    return ("$" if kind == "codex" else "/") + name


def _root(desktop, client):
    if client.kind == "codex":
        return desktop.home / ".agents/skills"
    if client.kind == "claude-code":
        override = desktop.env.get("CLAUDE_CONFIG_DIR")
        return (Path(override).expanduser() if override else desktop.home / ".claude") / "skills"
    if client.kind == "opencode":
        return client.config.parent / "commands"
    if client.kind == "hermes":
        return client.config.parent / "skills"
    raise ValueError("Use the portable prompt for this app.")


def plan(desktop, client, vault=None):
    root = _root(desktop, client)
    if not root.is_absolute() or (desktop.sandbox and not root.is_relative_to(desktop.sandbox)):
        raise ValueError("Check the app's settings folder.")
    filesafe(root)
    targets = {}
    for name, (description, _) in SHORTCUTS.items():
        header = f"---\ndescription: {description}\n"
        body = instructions(name)
        if client.kind == "opencode":
            path = root / (name + ".md")
            body += "\n\nUser request: $ARGUMENTS"
        else:
            path = root / name / "SKILL.md"
            header += f"name: {name}\n"
            if client.kind == "claude-code":
                header += "disable-model-invocation: true\n"
            if client.kind == "codex":
                targets[path.parent / "agents/openai.yaml"] = b"policy:\n  allow_implicit_invocation: false\n"
        targets[path] = (header + "---\n\n<!-- CM1B shortcut -->\n" + body + "\n").encode("utf8")
    for path in targets:
        filesafe(path)
        if vault and path.is_relative_to(vault):
            raise ValueError("Choose a settings folder outside the vault.")
    return root, targets


def _exists(path, content):
    filesafe(path)
    if not path.exists():
        return False
    if not path.is_file() or path.stat().st_size != len(content) or path.read_bytes() != content:
        raise ValueError("A shortcut was edited or already exists. No files changed.")
    return True


def inspect(desktop, client, vault=None):
    root, targets = plan(desktop, client, vault)
    present = [_exists(p, data) for p, data in targets.items()]
    return root, all(present)


def change(desktop, client, vault=None, *, remove=False):
    root, targets = plan(desktop, client, vault)
    changes = [(p, data) for p, data in targets.items() if _exists(p, data) == remove]
    done = []
    try:
        for path, content in changes:
            if remove:
                if _exists(path, content):
                    path.unlink()
                    done.append((path, content))
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with filesafe(path).open("xb") as f:
                    done.append((path, content))
                    f.write(content)
    except (OSError, ValueError, RuntimeError):
        for path, content in reversed(done):
            try:
                if remove:
                    with filesafe(path).open("xb") as f:
                        f.write(content)
                elif _exists(path, content):
                    path.unlink()
            except (OSError, ValueError, RuntimeError):
                pass
        raise
    return root


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list", "show", "install", "remove"])
    parser.add_argument("name", nargs="?", choices=SHORTCUTS)
    parser.add_argument("--client", choices=SUPPORTED)
    parser.add_argument("--apply", action="store_true", help="Apply a previewed install or removal")
    args = parser.parse_args(argv)
    if args.action == "list":
        for name, (description, _) in SHORTCUTS.items():
            print(name, description)
    elif args.action == "show":
        if not args.name:
            parser.error("choose a shortcut")
        print(instructions(args.name))
    else:
        if args.name or not args.client:
            parser.error("select --client to manage the six shortcuts together")
        desktop = Desktop.current()
        client = next((c for c in find_clients(desktop) if c.kind == args.client), None)
        if client is None or not client.installed:
            parser.error("client not detected")
        root, _ = inspect(desktop, client)
        print(args.action, root)
        if args.apply:
            change(desktop, client, remove=args.action == "remove")
        else:
            print("Preview only. Use --apply to confirm.")


if __name__ == "__main__":
    main()
