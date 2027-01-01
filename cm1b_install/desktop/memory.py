"""Local, read-only vault inspection. Never produces or sends a session brief."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

from payload.mcp import activity, knowledge_schema, project_bindings, vault_ops
from payload.scripts import review_queue as state
from .clients import Client
from .connections import Configuration, connection_id, locate_connection
from .. import note_review, shortcuts
from ..maintenance import hermes_profiles
from ..project_context import canonical_project_choices

PAGE_SIZE = 20_000


class MemoryErrorMessage(ValueError):
    """An intentionally user-visible message with a desktop translation."""


@dataclass(frozen=True)
class Entry:
    path: str
    title: str
    group: str
    detail: str = ""
    line: int = 0
    offset: int = 0
    revision: str = ""


def catalog(vault, root):
    idx = vault_ops.build_entity_index(vault)
    if idx.get("partial"):
        raise MemoryErrorMessage("Incomplete scan")
    graph = idx["graph"]
    linked = {row.get("project_path") for row in project_bindings.list_bindings(vault, state_root=root)}
    projects = canonical_project_choices(vault)
    homes = {p["path"] for p in projects}
    # Keep a directly bound subproject accessible. Do not infer a hierarchy
    # from the words in a title. A cycle or ambiguous owner remains visible.
    def root_of(path):
        seen = set()
        while path not in linked:
            if path in seen:
                return None
            seen.add(path)
            owners = graph.owners.get(path, set())
            if len(owners) != 1 or not owners <= homes:
                break
            path = next(iter(owners))
        return path

    grouped = {}
    for row in projects:
        path = row["path"]
        parent = root_of(path)
        if parent and parent != path:
            grouped.setdefault(parent, []).append(row)
    projects = [p for p in projects if root_of(p["path"]) in (p["path"], None)]
    projects.sort(key=lambda p: p["path"] not in linked)
    return projects, grouped, note_review.scan(vault, idx)


def project_entries(vault, project, nested):
    idx = vault_ops.build_entity_index(vault)
    if idx.get("partial") or project_bindings._target_eligibility_error(vault, project, idx):
        raise MemoryErrorMessage("Choose a current project.")
    with vault_ops.bind_vault(vault):
        data = project_bindings._collect_project_children(vault, project, idx)
    result = [Entry(project, Path(project).stem, "Project note")]
    used = {project}
    for row in nested:
        result.append(Entry(row["path"], row["title"], "Subprojects"))
        used.add(row["path"])
    flagged = {p for issue in idx["graph"].issues if issue.verb in ("part_of", "supersedes")
               for p in (issue.source, issue.target)}
    flagged.update(row["path"] for row in data["due_reviews"])
    for key, group in (
        ("active_decisions", "Decisions"), ("rules_and_preferences", "Preferences"),
        ("recent_captured_decisions", "Awaiting review"), ("recent_project_facts", "Awaiting review"),
        ("related_notes", "Related notes"), ("protected_boards", "Read-only boards"),
    ):
        for row in data[key]:
            path = row["path"]
            if path in used:
                continue
            used.add(path)
            label = "Check source" if path in flagged or len(idx["graph"].owners.get(path, ())) > 1 else group
            result.append(Entry(path, row.get("title") or Path(path).stem, label))
    for rel, text, home, _ in note_review.capture_home_candidates(vault, idx):
        if home == project and rel not in used:
            title = knowledge_schema.parse_frontmatter_scalars(text).get("title") or Path(rel).stem
            result.append(Entry(rel, title, "Project link to review"))
    return result


def read_page(vault, path, offset=0, rev=None):
    with vault_ops.bind_vault(vault):
        note = vault_ops.read_note(path, offset=offset, limit=PAGE_SIZE)
    if not note.get("rev") or note.get("path") != path or (rev and rev != note["rev"]):
        raise MemoryErrorMessage("Note unavailable or changed. Refresh and select it again.")
    return note


def semantic_option(vault, state_dir):
    from tools.build_supplemental_index import active_model
    try:
        if (state_dir != vault_ops.cm1b_state_root() or (vault / vault_ops._SEMANTIC_INDEX_FILE).exists()
                or os.environ.get("OBSIDIAN_SUPPLEMENTAL_EMBED_URL")):
            return None
        info = active_model(vault, state_dir)
        if info:
            return info["provider"], info["model"], info["endpoint"]
    except (OSError, KeyError, AttributeError, TypeError, ValueError, state.ReviewError):
        pass
    return None


def _excerpt(text, terms):
    """Select a matching line from the actual body, never YAML or a synthetic answer."""
    _, body, _ = knowledge_schema.split_frontmatter(text)
    offset = text.count("\n") - body.count("\n")
    best, snippet, line = 0, "", 0
    for i, raw in enumerate(body.splitlines(), offset + 1):
        if not raw.strip() or raw.startswith("<!--"):
            continue
        folded = vault_ops._fold(raw)
        score = sum(t in folded for t in terms)
        if score > best:
            pos = min((folded.find(t) for t in terms if t in folded), default=0)
            start = max(0, pos - 54)
            snippet = ("…" if start else "") + raw[start:start + 190].strip().lstrip("#-* ")
            if start + 190 < len(raw):
                snippet += "…"
            best, line = score, i
    return snippet, line


def search_notes(vault, root, query, *, provider=None):
    query = query.strip()
    if not query or len(query) > 200:
        raise MemoryErrorMessage("Enter a short question without private details.")
    if provider and provider != semantic_option(vault, root):
        raise MemoryErrorMessage("Settings changed. Check again.")
    terms = set(vault_ops._query_terms(query)) or {vault_ops._fold(query)}
    results = []
    with vault_ops.bind_vault(vault):
        for hit in vault_ops.search(query, limit=15, semantic=bool(provider)):
            path = hit["path"]
            target = vault_ops._resolve_in_vault(vault, path)
            text = vault_ops._read_safe(target) if target else None
            if not text or text.read_truncated:
                continue
            snippet, line = _excerpt(text, terms)
            position = sum(map(len, text.splitlines(keepends=True)[:line - 1])) if line else 0
            results.append(Entry(path, hit.get("title") or Path(path).stem, "", snippet, line,
                                 (position // PAGE_SIZE) * PAGE_SIZE, vault_ops._text_rev(text)))
    return results


def profiles(clients, vault):
    """Map only verified, enabled registrations for this vault to their own receipts."""
    candidates = list(clients)
    for client in clients:
        home = client.config.parent
        if client.kind == "hermes" and home.parent.name != "profiles" and (home / "profiles").is_dir():
            try:
                if (home / "profiles").resolve() != home / "profiles" or home.is_relative_to(vault):
                    continue
                for profile in hermes_profiles(home)[1:]:
                    path = home / "profiles" / profile / "config.yaml"
                    if path.resolve() == path and path.is_file():
                        candidates.append(Client("hermes", f"Hermes · {profile}", profile, path, True))
            except (ValueError, RuntimeError, OSError):
                continue
    found = {}
    for client in candidates:
        try:
            if not client.installed or not client.config.is_file() or client.config.is_relative_to(vault):
                continue
            _, con = locate_connection(client, Configuration(client), None)
            if not con or not con.enabled or con.vault != vault:
                continue
            key = connection_id(client, vault)
            if con.entry.get("env", {}).get("CM1B_CONNECTION_ID") == key:
                found[key] = client.name
        except (OSError, ValueError, RuntimeError, AttributeError, TypeError):
            continue
    return found


def history(vault, root, key, enabled=None):
    if enabled is not None:
        activity.configure(vault, key, enabled, root)
    return activity.read(vault, key, root)


def change_options(desktop, client, vault, option, *, confirm=None):
    """Compute a preview and recheck the exact change on confirmation."""
    if option == "shortcuts":
        path, installed = shortcuts.inspect(desktop, client, vault)
        change = (str(path), installed)
        if confirm is not None:
            if change != confirm:
                raise MemoryErrorMessage("Settings changed. Check again.")
            shortcuts.change(desktop, client, vault, remove=installed)
        return change
    raise MemoryErrorMessage("Use the portable prompt for this app.")
