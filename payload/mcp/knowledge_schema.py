"""Knowledge roles, relation compatibility, managed blocks, and curation health metrics.

Pure stdlib module shared by the standalone MCP server (vault_ops, knowledge_router),
archive maintenance, Wiki Gardener, and Project Context Binding.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path, PurePosixPath
import posixpath
import re
import unicodedata
from typing import Callable, Dict, Iterable, List, Optional, Tuple


DOCUMENT_ROLES = (
    "project",
    "area",
    "concept",
    "decision",
    "preference",
    "troubleshooting",
    "person",
    "goal",
    "research",
    "note",
    "capture",
    "receipt",
    "task-board",
    "dashboard",
    "log",
)

CANONICAL_HOME_ROLES = frozenset({"project", "area", "concept", "goal"})
PROTECTED_EXTERNAL_ROLES = frozenset({"task-board", "dashboard", "receipt", "log"})
INBOX_TRANSIENT_ROLES = frozenset({"capture", "receipt"})

RELATION_VERBS = (
    "part_of",
    "applies_to",
    "uses",
    "fixes",
    "supersedes",
    "relates_to",
)
RELATION_VERB_SET = frozenset(RELATION_VERBS)

LIFECYCLE_STATUSES = frozenset({
    "draft", "active", "superseded", "merged", "rejected", "archived",
    "done", "retired", "deprecated", "obsolete", "declined", "cancelled", "closed", "parked", "inactive",
})
INACTIVE_STATUSES = frozenset({
    "superseded", "merged", "rejected", "archived", "retired",
    "deprecated", "obsolete", "declined", "cancelled", "closed", "parked", "inactive",
})

RELATIONS_START = "<!-- cm1b:relations:start -->"
RELATIONS_END = "<!-- cm1b:relations:end -->"
MAP_START = "<!-- cm1b:map:start -->"
MAP_END = "<!-- cm1b:map:end -->"

_FM_SPLIT_END_RE = re.compile(r"\n---[ \t]*(?:\n|$)")
_FM_SCALAR_RE = re.compile(r"^([A-Za-z0-9_-]+):[ \t]*(.*?)[ \t]*$")
_TYPED_REL_LINE_RE = re.compile(
    r"^[ \t]*[-*+][ \t]+([a-z_]+)[ \t]+(\[\[[^\[\]\r\n]+\]\])(?:[ \t]*(?:\([^)\r\n]*\)|—.*|-.*))?[ \t]*$"
)
_WIKILINK_TARGET_RE = re.compile(r"\[\[([^\]|#^\r\n]+)")
_REVIEW_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

_FOLDER_ROLE_MAP = {
    "projects": "project",
    "areas": "area",
    "concepts": "concept",
    "decisions": "decision",
    "preferences": "preference",
    "troubleshooting": "troubleshooting",
    "issues": "troubleshooting",
    "people": "person",
    "persons": "person",
    "kisiler": "person",
    "kişiler": "person",
    "insanlar": "person",
    "goals": "goal",
    "research": "research",
    "boards": "task-board",
    "logs": "log",
    "daily": "log",
    "receipts": "receipt",
    "sessions": "receipt",
}

_ROLE_ALIASES = {
    "issue": "troubleshooting",
    "bug": "troubleshooting",
    "error": "troubleshooting",
    "workaround": "troubleshooting",
    "rule": "preference",
    "rules": "preference",
    "entity": "concept",
    "tool": "concept",
    "company": "concept",
    "topic": "concept",
    "artifact": "task-board",
    "board": "task-board",
    "kanban": "task-board",
    "idea": "note",
    "moc": "area",
    "hub": "area",
    "index": "dashboard",
}

_PERSON_BLOCKED_VERBS = frozenset({"part_of", "fixes", "uses", "supersedes"})
_EXTERNAL_BLOCKED_VERBS = frozenset({"part_of", "applies_to", "supersedes"})


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def _norm_key(text: str) -> str:
    s = _nfc(text).replace("I\u0307", "i").replace("i\u0307", "i")
    s = s.replace("İ", "i").replace("I", "i").replace("ı", "i")
    return " ".join(s.casefold().split())


def _link_key(link: str) -> str:
    clean = _nfc(link).strip().replace("\\", "/")
    if clean.startswith("[[") and clean.endswith("]]"):
        clean = clean[2:-2]
    clean = clean.partition("|")[0].partition("#")[0].partition("^")[0].strip()
    return clean.casefold().removesuffix(".md")


def split_frontmatter(text: str) -> Tuple[List[str], str, bool]:
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if norm.startswith("---\n"):
        m = _FM_SPLIT_END_RE.search(norm, 3)
        if m:
            fm = norm[4:m.start()].strip("\n")
            body = norm[m.end():]
            return fm.splitlines(), body, True
    return [], norm, False


def _strip_yaml_inline_comment(raw: str) -> str:
    """Strip an unquoted YAML `# comment` safely without corrupting quoted values like `"C#"`."""
    in_quote = ""
    escaped = False
    for idx, ch in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if in_quote:
            if ch == "\\" and in_quote == '"':
                escaped = True
            elif ch == in_quote:
                in_quote = ""
            continue
        if ch in ('"', "'"):
            in_quote = ch
        elif ch == "#" and (idx == 0 or raw[idx - 1].isspace()):
            return raw[:idx].rstrip()
    return raw.strip()


def parse_frontmatter_scalars(text: str) -> Dict[str, str]:
    """Extract simple scalar frontmatter fields safely with quote-aware comment handling."""
    fm_lines, _, had_fm = split_frontmatter(text)
    if not had_fm:
        return {}
    out: Dict[str, str] = {}
    for line in fm_lines:
        if line.startswith((" ", "\t", "-")):
            continue
        m = _FM_SCALAR_RE.match(line)
        if not m:
            continue
        key = m.group(1).lower()
        raw = _strip_yaml_inline_comment(m.group(2).strip())
        if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
            raw = raw[1:-1].replace('\\"', '"')
        elif raw.startswith("'") and raw.endswith("'") and len(raw) >= 2:
            raw = raw[1:-1]
        if raw:
            out[key] = raw
    return out


_EXPLICIT_FALSE_VALUES = frozenset({"false", "no", "0", "off"})


def is_external_managed(rel: str, text: str) -> bool:
    """Return True for notes managed by external apps or plugins (task boards, kanban, generated files).

    Fails closed on ambiguous protection markers (e.g. `cm1b_external_managed:` with
    any non-false value, or any `kanban-plugin:` declaration).
    """
    norm_rel = _nfc(rel).replace("\\", "/")
    low_rel = norm_rel.lower()
    if low_rel.startswith("boards/"):
        return True
    fm = parse_frontmatter_scalars(text)
    kb_val = fm.get("kanban-plugin", "").lower()
    if kb_val and kb_val not in _EXPLICIT_FALSE_VALUES:
        return True
    if "cm1b_external_managed" in fm:
        if fm["cm1b_external_managed"].lower() not in _EXPLICIT_FALSE_VALUES:
            return True
    if fm.get("generated", "").lower() in ("true", "yes", "1"):
        return True
    declared = _ROLE_ALIASES.get(fm.get("kind", "").lower(), fm.get("kind", "").lower())
    if not declared:
        declared = _ROLE_ALIASES.get(fm.get("type", "").lower(), fm.get("type", "").lower())
    if declared in ("task-board", "dashboard"):
        return True
    if "kanban-plugin: board" in (text or "")[:1000].lower():
        return True
    return False


def classify_document_role(rel: str, text: str = "") -> str:
    """Infer backward-compatible canonical document role from frontmatter and folder path."""
    norm_rel = _nfc(rel).replace("\\", "/")
    low_rel = norm_rel.lower()
    if low_rel.startswith("inbox/live-captures/"):
        return "capture"
    if low_rel.startswith(("logs/", "daily/", "dev logs/")):
        return "log"
    if low_rel.startswith("boards/"):
        return "task-board"

    fm = parse_frontmatter_scalars(text) if text else {}
    if fm.get("kanban-plugin", "").lower() == "board":
        return "task-board"
    for field in ("kind", "type"):
        val = fm.get(field, "").strip().lower()
        if not val:
            continue
        mapped = _ROLE_ALIASES.get(val, val)
        if mapped in DOCUMENT_ROLES:
            if mapped == "note":
                # Allow specialized folders (e.g. wiki/preferences/) to refine generic `type: note`.
                break
            return mapped

    parts = [p.lower() for p in PurePosixPath(norm_rel).parts[:-1]]
    for part in reversed(parts):
        if part in _FOLDER_ROLE_MAP:
            return _FOLDER_ROLE_MAP[part]
        k = _norm_key(part)
        if k in _FOLDER_ROLE_MAP:
            return _FOLDER_ROLE_MAP[k]

    stem_low = PurePosixPath(norm_rel).stem.lower()
    if "/" not in low_rel and stem_low in ("index", "home", "dashboard"):
        return "dashboard"
    return "note"


def can_be_parent(target_role: str, source_role: str, *, target_external_managed: bool = False) -> bool:
    """Enforce the structural role compatibility matrix for primary `parent:` / `part_of` ownership."""
    if target_external_managed:
        return False
    t_role = _ROLE_ALIASES.get(target_role.lower(), target_role.lower())
    s_role = _ROLE_ALIASES.get(source_role.lower(), source_role.lower())
    if t_role not in CANONICAL_HOME_ROLES:
        return False
    if s_role in ("log", "dashboard"):
        return False
    if t_role == "goal" and s_role == "person":
        return False
    return True


def validate_relation(
    source_role: str,
    target_role: str,
    verb: str,
    *,
    target_external_managed: bool = False,
) -> Tuple[bool, str]:
    """Validate whether `(source_role) -[verb]-> (target_role)` is structurally permitted."""
    v = (verb or "").strip().lower()
    if v not in RELATION_VERB_SET:
        return False, f"unsupported_relation_verb:{v}"
    s_role = _ROLE_ALIASES.get((source_role or "note").lower(), (source_role or "note").lower())
    t_role = _ROLE_ALIASES.get((target_role or "note").lower(), (target_role or "note").lower())

    if t_role == "log":
        return False, "cannot_link_log_as_knowledge_target"
    if target_external_managed and v in _EXTERNAL_BLOCKED_VERBS:
        return False, f"external_managed_target_forbids:{v}"
    if v == "part_of":
        if not can_be_parent(t_role, s_role, target_external_managed=target_external_managed):
            return False, f"incompatible_parent_role:{s_role}->{t_role}"
        return True, "ok"
    if t_role == "person" and v in _PERSON_BLOCKED_VERBS:
        return False, f"person_target_forbids:{v}"
    if v == "fixes" and t_role not in ("troubleshooting", "project", "concept", "note"):
        return False, f"incompatible_fixes_target:{t_role}"
    if v == "supersedes" and t_role in ("person", "task-board", "dashboard", "log"):
        return False, f"incompatible_supersedes_target:{t_role}"
    return True, "ok"


def would_create_parent_cycle(
    source_rel: str,
    target_rel: str,
    parent_map: Dict[str, object],
) -> bool:
    """Detect whether adding `source_rel -> target_rel` would create a cycle in the full parent graph.

    Accepts either single-parent (`Dict[str, str]`) or multi-parent (`Dict[str, Iterable[str]]`)
    adjacency maps with complete graph traversal (no depth cutoff).
    """
    src_k = _link_key(source_rel)
    start_k = _link_key(target_rel)
    if not src_k or not start_k:
        return False
    if src_k == start_k:
        return True
    adj: Dict[str, List[str]] = {}
    for k, v in parent_map.items():
        nk = _link_key(str(k))
        if not nk or not v:
            continue
        if isinstance(v, str):
            nv = _link_key(v)
            if nv:
                adj.setdefault(nk, []).append(nv)
        else:
            for item in v:
                nv = _link_key(str(item))
                if nv:
                    adj.setdefault(nk, []).append(nv)
    visited = {src_k}
    stack = [start_k]
    while stack:
        cur = stack.pop()
        if cur in visited:
            if cur == src_k:
                return True
            continue
        visited.add(cur)
        for nxt in adj.get(cur, ()):
            if nxt == src_k:
                return True
            if nxt not in visited:
                stack.append(nxt)
    return False


def parse_relations(text: str) -> List[Tuple[str, str]]:
    """Extract normalized `(verb, raw_wikilink_target)` relations from frontmatter + body."""
    found: List[Tuple[str, str]] = []
    seen: set[Tuple[str, str]] = set()

    def _add(verb: str, target: str) -> None:
        clean = target.strip()
        if not clean:
            return
        key = (verb, _link_key(clean))
        if key not in seen:
            seen.add(key)
            found.append((verb, clean))

    fm = parse_frontmatter_scalars(text)
    for field, verb in (("project", "part_of"), ("parent", "part_of"), ("supersedes", "supersedes")):
        raw = fm.get(field, "")
        if not raw:
            continue
        matches = _WIKILINK_TARGET_RE.findall(raw)
        if matches:
            for m in matches:
                _add(verb, m)
        elif field == "project":
            _add(verb, raw)

    _, body, _ = split_frontmatter(text)
    in_fence = False
    for line in body.splitlines():
        s = line.strip()
        if s.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _TYPED_REL_LINE_RE.match(line)
        if m:
            verb = m.group(1).lower()
            if verb in RELATION_VERB_SET:
                t_match = _WIKILINK_TARGET_RE.search(m.group(2))
                if t_match:
                    _add(verb, t_match.group(1))
    return found


_FENCE_LINE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _find_managed_block_lines(
    raw_lines: List[str],
    start_marker: str,
    end_marker: str,
) -> Optional[Tuple[int, int]]:
    """Find a unique, balanced, standalone, unfenced managed marker block `(start_idx, end_idx)`.

    Returns `None` if neither marker appears outside code fences.
    Raises `ValueError("malformed_managed_block")` if markers are duplicated, nested,
    inverted, or unpaired (fail-closed so user prose can never be deleted).
    """
    starts: List[int] = []
    ends: List[int] = []
    fence_char = ""
    fence_len = 0
    for idx, line in enumerate(raw_lines):
        mf = _FENCE_LINE_RE.match(line)
        if fence_char:
            if mf and mf.group(1)[0] == fence_char and len(mf.group(1)) >= fence_len and not line[mf.end():].strip():
                fence_char, fence_len = "", 0
            continue
        if mf:
            mk = mf.group(1)
            if mk[0] == "~" or "`" not in line[mf.end():]:
                fence_char, fence_len = mk[0], len(mk)
                continue
        stripped = line.strip()
        if stripped == start_marker:
            starts.append(idx)
        elif stripped == end_marker:
            ends.append(idx)
        elif start_marker in stripped or end_marker in stripped:
            raise ValueError(f"malformed_managed_block: inline marker on line {idx + 1}")
    if not starts and not ends:
        return None
    if len(starts) == 1 and len(ends) == 1 and starts[0] < ends[0]:
        return starts[0], ends[0]
    raise ValueError(
        f"malformed_managed_block: expected 1 balanced pair of {start_marker}/{end_marker}, "
        f"found {len(starts)} start(s) and {len(ends)} end(s)"
    )


def strip_managed_map(text: str) -> str:
    """Remove a balanced unfenced `<!-- cm1b:map:start/end -->` block for child discovery."""
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = norm.split("\n")
    try:
        span = _find_managed_block_lines(raw_lines, MAP_START, MAP_END)
    except ValueError:
        return norm
    if span is None:
        return norm
    s_idx, e_idx = span
    return "\n".join(raw_lines[:s_idx] + raw_lines[e_idx + 1:])


def merge_managed_relations(
    body: str,
    additions: List[Tuple[str, str]],
    *,
    section_heading: str = "Related",
    skip_part_of_targets: Optional[Iterable[str]] = None,
) -> Tuple[str, int]:
    """Insert or update typed relations inside `<!-- cm1b:relations:start/end -->` without touching prose.

    Fails closed (`ValueError`) on malformed, duplicate, or unpaired managed markers.
    `additions` is a list of `(verb, formatted_wikilink)` pairs such as
    `("uses", "[[Tuya Akıllı Ampul Kontrolü]]")`.
    Returns `(new_body_lf, added_count)`.
    """
    norm_body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    skip_keys = {_link_key(t) for t in (skip_part_of_targets or ()) if t}

    filtered_additions: List[Tuple[str, str]] = []
    for verb, link in additions:
        v = (verb or "").strip().lower()
        lnk = (link or "").strip()
        if v not in RELATION_VERB_SET or not lnk.startswith("[[") or not lnk.endswith("]]"):
            continue
        lk = _link_key(lnk)
        if not lk:
            continue
        if v == "part_of" and lk in skip_keys:
            continue
        filtered_additions.append((v, lnk))

    if not filtered_additions:
        return norm_body, 0

    existing_keys = {(v, _link_key(t)) for v, t in parse_relations(norm_body)}
    raw_lines = norm_body.split("\n")
    span = _find_managed_block_lines(raw_lines, RELATIONS_START, RELATIONS_END)

    if span is not None:
        s_idx, e_idx = span
        lines = [ln for ln in raw_lines[s_idx + 1:e_idx] if ln.strip()]
        added = 0
        for v, lnk in filtered_additions:
            pair = (v, _link_key(lnk))
            if pair in existing_keys:
                continue
            existing_keys.add(pair)
            lines.append(f"- {v} {lnk}")
            added += 1
        if added == 0:
            return norm_body, 0
        updated_lines = raw_lines[:s_idx] + [RELATIONS_START, *lines, RELATIONS_END] + raw_lines[e_idx + 1:]
        return "\n".join(updated_lines), added

    new_lines: List[str] = []
    for v, lnk in filtered_additions:
        pair = (v, _link_key(lnk))
        if pair in existing_keys:
            continue
        existing_keys.add(pair)
        new_lines.append(f"- {v} {lnk}")
    if not new_lines:
        return norm_body, 0

    managed = RELATIONS_START + "\n" + "\n".join(new_lines) + "\n" + RELATIONS_END
    # Prefer appending inside an existing ## Related / ## Bağlantılar / ## Relations section if unique.
    rel_heading_indices: List[int] = []
    fence_char = ""
    fence_len = 0
    for idx, ln in enumerate(raw_lines):
        mf = _FENCE_LINE_RE.match(ln)
        if fence_char:
            if mf and mf.group(1)[0] == fence_char and len(mf.group(1)) >= fence_len and not ln[mf.end():].strip():
                fence_char, fence_len = "", 0
            continue
        if mf:
            mk = mf.group(1)
            if mk[0] == "~" or "`" not in ln[mf.end():]:
                fence_char, fence_len = mk[0], len(mk)
                continue
        hm = re.match(r"^##[ \t]+(.+?)[ \t]*$", ln)
        if hm and _norm_key(hm.group(1)) in ("related", "relations", "baglantilar", "bağlantılar", "ilgili"):
            rel_heading_indices.append(idx)

    if len(rel_heading_indices) == 1:
        start_idx = rel_heading_indices[0]
        end_idx = len(raw_lines)
        f_ch, f_ln = "", 0
        for idx in range(start_idx + 1, len(raw_lines)):
            mf = _FENCE_LINE_RE.match(raw_lines[idx])
            if f_ch:
                if mf and mf.group(1)[0] == f_ch and len(mf.group(1)) >= f_ln and not raw_lines[idx][mf.end():].strip():
                    f_ch, f_ln = "", 0
                continue
            if mf:
                mk = mf.group(1)
                if mk[0] == "~" or "`" not in raw_lines[idx][mf.end():]:
                    f_ch, f_ln = mk[0], len(mk)
                    continue
            if re.match(r"^#{1,2}[ \t]+", raw_lines[idx]):
                end_idx = idx
                break
        insert_at = end_idx
        while insert_at > start_idx + 1 and not raw_lines[insert_at - 1].strip():
            insert_at -= 1
        prefix = [""]
        suffix = [""] if end_idx < len(raw_lines) else []
        merged = raw_lines[:insert_at] + prefix + managed.splitlines() + suffix + raw_lines[insert_at:]
        return "\n".join(merged).rstrip("\n") + "\n", len(new_lines)

    tail = norm_body.rstrip()
    return f"{tail}\n\n## {section_heading}\n\n{managed}\n", len(new_lines)


_MAP_GROUP_LABELS = (
    ("decision", "Decisions"),
    ("preference", "Preferences & Rules"),
    ("concept", "Concepts & Architecture"),
    ("troubleshooting", "Troubleshooting"),
    ("research", "Research"),
    ("project", "Sub-projects"),
    ("task-board", "Task Boards"),
    ("note", "Related Notes"),
)


def render_managed_map(children: List[Tuple[str, str]]) -> str:
    """Deterministically render `<!-- cm1b:map:start/end -->` from `(role, formatted_wikilink)` entries."""
    grouped: Dict[str, List[str]] = {}
    seen: set[str] = set()
    for role, link in children:
        lk = _link_key(link)
        if not lk or lk in seen:
            continue
        seen.add(lk)
        norm_role = _ROLE_ALIASES.get((role or "note").lower(), (role or "note").lower())
        grouped.setdefault(norm_role, []).append(link)

    sections: List[str] = []
    used_roles: set[str] = set()
    for role_key, label in _MAP_GROUP_LABELS:
        items = sorted(grouped.get(role_key, ()), key=_norm_key)
        if items:
            used_roles.add(role_key)
            sections.append(f"### {label}\n" + "\n".join(f"- {lnk}" for lnk in items))
    leftovers: List[str] = []
    for role_key, items in grouped.items():
        if role_key not in used_roles:
            leftovers.extend(items)
    if leftovers:
        sections.append("### Other\n" + "\n".join(f"- {lnk}" for lnk in sorted(leftovers, key=_norm_key)))

    if not sections:
        return ""
    return MAP_START + "\n\n" + "\n\n".join(sections) + "\n\n" + MAP_END


def apply_managed_map(body: str, map_block: str, *, heading: str = "Related Notes") -> Tuple[str, bool]:
    """Replace or remove `<!-- cm1b:map:start/end -->` safely without altering user prose.

    Fails closed (`ValueError`) on duplicated, nested, fenced-split, or unpaired markers.
    When `map_block` is empty and a balanced block exists, removes the stale map block cleanly.
    """
    norm = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = norm.split("\n")
    span = _find_managed_block_lines(raw_lines, MAP_START, MAP_END)
    if not map_block:
        if span is None:
            return norm, False
        s_idx, e_idx = span
        before = raw_lines[:s_idx]
        after = raw_lines[e_idx + 1:]
        while before and not before[-1].strip():
            before.pop()
        if before and re.match(rf"^##[ \t]+{re.escape(heading)}[ \t]*$", before[-1]):
            if not any(ln.strip() for ln in after) or next((ln.strip() for ln in after if ln.strip()), "").startswith("#"):
                before.pop()
                while before and not before[-1].strip():
                    before.pop()
        while after and not after[0].strip():
            after.pop(0)
        joined = ("\n".join(before) + ("\n\n" + "\n".join(after) if after else "")).rstrip("\n") + "\n"
        return joined, True

    if span is not None:
        s_idx, e_idx = span
        existing = "\n".join(raw_lines[s_idx:e_idx + 1])
        if existing == map_block:
            return norm, False
        updated = raw_lines[:s_idx] + map_block.splitlines() + raw_lines[e_idx + 1:]
        return "\n".join(updated), True

    tail = norm.rstrip()
    return f"{tail}\n\n## {heading}\n\n{map_block}\n", True


def verify_evidence_quote(source_text: str, quote: str, *, min_chars: int = 8) -> bool:
    """Confirm an LLM-supplied evidence quote appears verbatim (whitespace/case-normalized) in source."""
    norm_quote = _norm_key(quote)
    if len(norm_quote) < min_chars:
        return False
    norm_source = _norm_key(source_text)
    return norm_quote in norm_source


def extract_headings(text: str, *, max_headings: int = 10) -> List[str]:
    """Return top-level H2/H3 headings outside code fences for compact write-preparation context."""
    _, body, _ = split_frontmatter(text)
    out: List[str] = []
    in_fence = False
    for line in body.splitlines():
        s = line.strip()
        if s.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^#{2,3}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", line)
        if m:
            h = m.group(1).strip()
            if h and h.lower() != "for future agent" and h not in out:
                out.append(h)
                if len(out) >= max_headings:
                    break
    return out


def compute_curation_metrics(
    vault: Path,
    note_rows: List[Tuple[str, List[str], bool]],
    out_peer: Dict[str, set],
    in_peer: Dict[str, set],
    *,
    is_hub_fn: Callable[[str], bool],
    read_fn: Callable[[Path], Optional[str]],
    today_iso: Optional[str] = None,
) -> Dict[str, object]:
    """Compute semantic Second Brain curation metrics alongside legacy graph stats."""
    today = today_iso or date.today().isoformat()
    role_counts: Counter = Counter()
    non_hub_total = 0
    covered_total = 0
    decision_total = 0
    decision_owned = 0
    unowned_decisions: List[str] = []
    inbox_auto_total = 0
    inbox_auto_isolated = 0
    inbox_capture_total = 0
    inbox_capture_isolated = 0
    protected_docs: List[str] = []
    due_reviews: List[Dict[str, str]] = []

    for rel, _, _ in note_rows:
        if is_hub_fn(rel):
            continue
        non_hub_total += 1
        text = read_fn(vault / rel) or ""
        role = classify_document_role(rel, text)
        role_counts[role] += 1
        fm = parse_frontmatter_scalars(text)
        ext_managed = is_external_managed(rel, text)
        if ext_managed:
            protected_docs.append(rel)

        has_peer = bool(out_peer.get(rel) or in_peer.get(rel))
        has_explicit_home = bool(fm.get("parent") or fm.get("project"))
        is_root_home = role in ("project", "area", "goal", "person") and not rel.lower().startswith("inbox/")
        if has_peer or has_explicit_home or is_root_home:
            covered_total += 1

        if role == "decision":
            decision_total += 1
            if has_peer or has_explicit_home:
                decision_owned += 1
            elif len(unowned_decisions) < 10:
                unowned_decisions.append(rel)

        low_rel = rel.lower()
        if low_rel.startswith("inbox/automatic-notes/"):
            inbox_auto_total += 1
            if not has_peer and not has_explicit_home:
                inbox_auto_isolated += 1
        elif low_rel.startswith("inbox/live-captures/"):
            inbox_capture_total += 1
            if not has_peer and not has_explicit_home and not fm.get("related"):
                inbox_capture_isolated += 1

        review_raw = fm.get("review_at", "")
        if review_raw:
            dm = _REVIEW_DATE_RE.search(review_raw)
            status_val = fm.get("status", "").lower()
            if dm and dm.group(1) <= today and status_val not in INACTIVE_STATUSES:
                due_reviews.append({"path": rel, "review_at": dm.group(1)})

    due_reviews.sort(key=lambda row: (row["review_at"], row["path"]))
    return {
        "canonical_coverage_pct": round(100.0 * covered_total / max(1, non_hub_total), 1),
        "decision_ownership_pct": round(100.0 * decision_owned / max(1, decision_total), 1) if decision_total else 100.0,
        "decisions": {
            "total": decision_total,
            "owned": decision_owned,
            "unowned_sample": unowned_decisions,
        },
        "inbox_backlog": {
            "automatic_notes": inbox_auto_total,
            "automatic_notes_isolated": inbox_auto_isolated,
            "live_captures": inbox_capture_total,
            "live_captures_isolated": inbox_capture_isolated,
        },
        "protected_external": {
            "count": len(protected_docs),
            "sample": sorted(protected_docs)[:10],
        },
        "due_reviews": {
            "count": len(due_reviews),
            "sample": due_reviews[:10],
        },
        "role_counts": dict(role_counts.most_common()),
    }
