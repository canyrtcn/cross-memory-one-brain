"""CLI and desktop helper for CM1B Project Context Bindings & Managed Project Maps."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from payload.mcp.project_bindings import (
    NOTE_FEEDBACK_FLAGS,
    add_binding,
    bindings_path,
    build_project_context,
    clear_note_feedback,
    format_session_orientation,
    list_bindings,
    list_note_feedback,
    preview_legacy_migration,
    record_note_feedback,
    refresh_project_map,
    remove_binding,
    resolve_workspace,
)
from payload.mcp import knowledge_schema, vault_ops
from payload.mcp.vault_triage import vault_triage

__all__ = [
    "NOTE_FEEDBACK_FLAGS",
    "vault_triage",
    "add_binding",
    "bindings_path",
    "build_project_context",
    "canonical_project_choices",
    "clear_note_feedback",
    "format_session_orientation",
    "list_bindings",
    "list_note_feedback",
    "preview_legacy_migration",
    "record_note_feedback",
    "refresh_project_map",
    "remove_binding",
    "resolve_workspace",
]


def canonical_project_choices(vault: Path) -> list[dict[str, str]]:
    """Return bindable canonical project/area/goal notes (excluding external-managed boards)."""
    vault = vault.expanduser().resolve(strict=True)
    eidx = vault_ops.build_entity_index(vault)
    ext = eidx.get("external_managed_paths", frozenset())
    out: list[dict[str, str]] = []
    for rel, meta in sorted(eidx.get("by_path", {}).items()):
        if rel in ext or meta.get("external_managed"):
            continue
        role = str(meta.get("role") or meta.get("type") or "note")
        if role not in knowledge_schema.CANONICAL_HOME_ROLES:
            continue
        if knowledge_schema.effective_status(meta.get("status")) != "active":
            continue
        out.append({
            "path": rel,
            "title": str(meta.get("title") or Path(rel).stem),
            "role": role,
        })
    out.sort(key=lambda item: (item["role"] != "project", item["title"].casefold(), item["path"]))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CM1B Project Context Bindings & Managed Maps")
    parser.add_argument("--vault", required=True, type=Path, help="Obsidian vault directory")
    parser.add_argument("--state-root", type=Path, default=None, help="Override CM1B private state root")
    parser.add_argument("--session-start", action="store_true",
                        help="Emit a compact read-only session-start project orientation brief for --workspace")
    parser.add_argument("--workspace", default="", help="Workspace directory path (used with --session-start)")
    parser.add_argument("--format", choices=("text", "json"), default="text", help="Output format for --session-start")
    parser.add_argument("--max-chars", type=int, default=1200, help="Orientation character limit for --session-start")
    sub = parser.add_subparsers(dest="cmd", required=False)

    p_bind = sub.add_parser("bind", help="Bind a local workspace directory to a vault project note")
    p_bind.add_argument("--workspace", required=True, help="Absolute local workspace directory")
    p_bind.add_argument("--project", required=True, help="Vault project path or canonical title")
    p_bind.add_argument("--no-worktrees", action="store_true", help="Do not match sibling Git worktrees")

    p_unbind = sub.add_parser("unbind", help="Remove a binding by ID or workspace path")
    p_unbind.add_argument("target", help="Binding ID or workspace path")

    sub.add_parser("list", help="List all workspace bindings for this vault")

    p_ctx = sub.add_parser("context", help="Print compact project context for a workspace or project")
    p_ctx.add_argument("--workspace", default="", help="Workspace directory path")
    p_ctx.add_argument("--project", default="", help="Explicit vault project path or title")
    p_ctx.add_argument("--max-chars", type=int, default=1500, help="Context brief character limit")

    p_ctx.add_argument("--session", default="", help="Optional session ID (hashed locally)")
    p_triage = sub.add_parser("triage", help="Read-only vault review and recent write digest")
    p_triage.add_argument("--stale-days", type=int, default=180)

    p_orient = sub.add_parser("session-start", help="Emit bounded session-start orientation for a workspace")
    p_orient.add_argument("--session", default="", help="Optional session ID (hashed locally)")
    p_orient.add_argument("--workspace", required=True, help="Workspace directory path")
    p_orient.add_argument("--format", choices=("text", "json"), default="text", help="Output format")
    p_orient.add_argument("--max-chars", type=int, default=1200, help="Orientation character limit")

    p_legacy = sub.add_parser("legacy-preview", help="Read-only migration preview for legacy Git project memory")
    p_legacy.add_argument("--workspace", required=True, help="Workspace directory path")

    p_map = sub.add_parser("refresh-map", help="Regenerate <!-- cm1b:map:start/end --> on a canonical project note")
    p_map.add_argument("--project", required=True, help="Vault project path or canonical title")
    p_map.add_argument("--dry-run", action="store_true", help="Preview map without writing")

    p_flag = sub.add_parser("flag-note", help="Record a private quality flag on a vault note")
    p_flag.add_argument("--note", required=True, help="Relative vault note path")
    p_flag.add_argument("--flag", required=True, choices=NOTE_FEEDBACK_FLAGS, help="Structured quality flag")
    p_flag.add_argument("--session", default="", help="Optional session ID (hashed locally)")
    p_flag.add_argument("--reason", default="", help="Optional short explanation")

    p_lfb = sub.add_parser("list-feedback", help="List recorded quality feedback flags")
    p_lfb.add_argument("--note", default="", help="Optional relative note path filter")

    p_cfb = sub.add_parser("clear-feedback", help="Clear recorded quality feedback flags for a note")
    p_cfb.add_argument("--note", required=True, help="Relative vault note path")
    p_cfb.add_argument("--flag", default="", help="Optional specific flag to clear")

    args = parser.parse_args(argv)
    if args.session_start or args.cmd == "session-start":
        # P1: Resolve relative workspace (e.g. `--workspace .` from SessionStart hooks!) cleanly against cwd!
        raw_ws = (args.workspace or ".").strip()
        try:
            ws_abs = str(Path(raw_ws).expanduser().resolve())
        except OSError:
            ws_abs = str(Path.cwd().resolve())
        text = format_session_orientation(
            args.vault, ws_abs, fmt=args.format, max_chars=args.max_chars, state_root=args.state_root,
            session=getattr(args, "session", ""),
        )
        if text:
            print(text)
        return 0
    if not args.cmd:
        parser.error("specify a subcommand or --session-start")
    if args.cmd == "bind":
        out = add_binding(
            args.vault, args.workspace, args.project,
            include_worktrees=not args.no_worktrees, state_root=args.state_root,
        )
    elif args.cmd == "unbind":
        out = remove_binding(args.vault, args.target, state_root=args.state_root)
    elif args.cmd == "list":
        out = {"bindings": list_bindings(args.vault, state_root=args.state_root)}
    elif args.cmd == "context":
        out = build_project_context(
            args.vault, workspace=args.workspace, project=args.project,
            max_chars=args.max_chars, state_root=args.state_root, session=args.session,
        )
    elif args.cmd == "triage":
        out = vault_triage(args.vault, state_root=args.state_root, stale_days=args.stale_days)
    elif args.cmd == "legacy-preview":
        out = preview_legacy_migration(args.vault, args.workspace, state_root=args.state_root)
    elif args.cmd == "flag-note":
        out = record_note_feedback(args.vault, args.note, args.flag, note=args.reason, session=args.session, state_root=args.state_root)
    elif args.cmd == "list-feedback":
        out = {"entries": list_note_feedback(args.vault, note_path=args.note, state_root=args.state_root)}
    elif args.cmd == "clear-feedback":
        out = clear_note_feedback(args.vault, args.note, flag=args.flag, state_root=args.state_root)
    else:
        out = refresh_project_map(args.vault, args.project, dry_run=args.dry_run)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
