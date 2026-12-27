"""Knowledge roles, relation compatibility, managed blocks, and curation health metrics.

Pure stdlib module shared by the standalone MCP server (vault_ops, knowledge_router),
archive maintenance, Wiki Gardener, and Project Context Binding.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
import json
from types import MappingProxyType
from pathlib import Path, PurePosixPath
import os
import stat
import posixpath
import re
import unicodedata
from typing import Callable, Dict, Iterable, List, Literal, NamedTuple, Optional, Tuple, get_args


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

CANONICAL_ENTITY_ROLES = CANONICAL_HOME_ROLES | {"person", "decision", "preference", "research", "troubleshooting"}
RelationVerb = Literal["part_of", "uses", "supersedes", "depends_on", "relates_to", "derived_from"]
RELATION_VERBS = get_args(RelationVerb)
RELATION_VERB_SET = frozenset(RELATION_VERBS)
READABLE_VERBS = RELATION_VERB_SET | {"applies_to", "fixes"}
STRUCTURAL_VERBS = frozenset({"part_of", "supersedes"})

UNCONFIRMED_STATUSES = frozenset({"draft", "proposed", "pending-review", "declined", "rejected"})
INACTIVE_STATUSES = UNCONFIRMED_STATUSES | frozenset({
    "superseded", "merged", "archived", "retired", "done", "deprecated", "obsolete",
    "cancelled", "closed", "parked", "inactive",
    "kapandi", "kapanmis", "bitti", "tamamlandi", "tamamlanmis",
    "iptal", "arsiv", "arsivlendi", "gecersiz", "eskidi",
    "archiviert", "veraltet", "abgebrochen", "erledigt", "ersetzt",
    "archive", "obsolete", "remplace", "annule", "termine",
    "archivado", "obsoleto", "cancelado", "reemplazado", "completado",
    "архив", "устарело", "отменено", "заменено", "завершено",
})
# Confirmed live/released lifecycle labels valid for both ownership and supersession.
CONFIRMED_ACTIVE_STATUSES = frozenset({
    "active", "live", "production", "prod",
    "released", "release", "private-release", "public-release", "internal-release",
    "shipped", "launched", "deployed", "published", "stable", "current",
    "maintaining", "maintenance", "running", "enabled",
    "aktif", "yayinda", "canli", "guncel",
    "aktiv", "produktiv", "veroffentlicht",
    "actif", "publie",
    "activo", "publicado",
    "активный", "выпущен",
    "稼働中", "公開", "有効",
})
# In-flight / pre-release lifecycle labels valid for canonical homes (project/area/concept/goal)
# to remain active owners, but NEVER permitted to approve a `supersedes` edge.
IN_FLIGHT_ACTIVE_STATUSES = frozenset({
    "in-progress", "wip", "ongoing", "open",
    "beta", "alpha", "preview", "rc", "release-candidate", "early-access",
    "private-beta", "public-beta", "internal-beta",
    "building", "development", "dev", "working",
    "devam", "devam-ediyor", "acik", "calisiyor",
    "laufend", "offen",
    "en-cours", "ouvert",
    "en-curso", "abierto",
    "в-работе", "открыт",
    "進行中",
})
ACTIVE_STATUSES = CONFIRMED_ACTIVE_STATUSES | IN_FLIGHT_ACTIVE_STATUSES
LIFECYCLE_STATUSES = INACTIVE_STATUSES | ACTIVE_STATUSES


def _strip_latin_accents(text: str) -> str:
    """Fold diacritics ONLY on Latin characters so Cyrillic `й` and other scripts stay intact."""
    out: List[str] = []
    for ch in text:
        if ord(ch) > 127 and "LATIN" in unicodedata.name(ch, ""):
            decomp = unicodedata.normalize("NFKD", ch)
            out.append("".join(c for c in decomp if not unicodedata.combining(c)))
        else:
            out.append(ch)
    return "".join(out)


def _norm_status(status: str) -> str:
    """Normalize a lifecycle status label (folding Latin diacritics & collapsing spaces/underscores to hyphens)."""
    s = _norm_key(status)
    if not s:
        return ""
    s = _strip_latin_accents(s)
    return re.sub(r"[\s_]+", "-", s).strip("-")


def effective_status(
    status: str = "",
    *,
    superseded: bool = False,
    role: str = "",
    allow_in_flight: bool = False,
) -> str:
    """Legacy notes without a status and confirmed active labels resolve to 'active'.

    In-flight labels (`beta`, `wip`, `in-progress`, etc.) resolve to 'active' ONLY for
    canonical home roles (`project`/`area`/`concept`/`goal`) when `allow_in_flight=True`;
    unknown, punctuation-only (`_`), unconfirmed, and in-flight decision labels fail closed.
    """
    raw = (status or "").strip().casefold()
    if not raw:
        return "superseded" if superseded else "active"
    norm = _norm_status(raw)
    if not norm:
        return raw
    if norm in CONFIRMED_ACTIVE_STATUSES:
        return "superseded" if superseded else "active"
    if allow_in_flight and role in CANONICAL_HOME_ROLES and norm in IN_FLIGHT_ACTIVE_STATUSES:
        return "superseded" if superseded else "active"
    if norm == "captured" and superseded:
        return "superseded"
    return raw


RELATIONS_START = "<!-- cm1b:relations:start -->"
RELATIONS_END = "<!-- cm1b:relations:end -->"
MAP_START = "<!-- cm1b:map:start -->"
MAP_END = "<!-- cm1b:map:end -->"

_FM_SPLIT_END_RE = re.compile(r"\n---[ \t]*(?:\n|$)")
_FM_SCALAR_RE = re.compile(r"""^(['"]?)([A-Za-z0-9_-]+)\1[ \t]*:[ \t]*(.*?)[ \t]*$""")
_TYPED_REL_LINE_RE = re.compile(
    r"^[ \t]*[-*+][ \t]+([a-z_]+)[ \t]+(\[\[[^\[\]\r\n]+\]\](?:[ \t]*,?[ \t]*\[\[[^\[\]\r\n]+\]\])*)"
)
_WIKILINK_TARGET_RE = re.compile(r"\[\[([^\]|#^\r\n]+)")

_FOLDER_PREFIX_RE = re.compile(r"^(?:\[?\d+(?:[.\-]\d+)*\]?[\s._\-–—]+)+")
_INBOX_FOLDER_NAMES = frozenset({
    "inbox", "gelen kutusu", "posteingang", "boite de reception", "boîte de réception",
    "bandeja", "bandeja de entrada", "входящие", "インボックス", "收件箱",
})
_BOARD_FOLDER_NAMES = frozenset({"boards", "tableros", "pizarras", "panolar", "доски", "ボード", "看板"})
_DASHBOARD_FOLDER_NAMES = frozenset({"dashboards", "panos", "tableaux", "панели"})
_LOG_FOLDER_NAMES = frozenset({"logs", "daily", "dev logs", "daily notes", "tagesnotizen", "journal", "diario", "дневник", "日報"})

_FOLDER_ROLE_MAP = {
    "projects": "project", "project": "project", "projeler": "project", "projekte": "project",
    "projets": "project", "proyectos": "project", "проекты": "project", "プロジェクト": "project", "项目": "project",
    "areas": "area", "area": "area", "alanlar": "area", "bereiche": "area",
    "domaines": "area", "áreas": "area", "области": "area", "エリア": "area", "领域": "area",
    "concepts": "concept", "concept": "concept", "kavramlar": "concept", "konzepte": "concept",
    "conceptos": "concept", "концепции": "concept", "概念": "concept",
    "decisions": "decision", "decision": "decision", "kararlar": "decision", "entscheidungen": "decision",
    "décisions": "decision", "decisiones": "decision", "решения": "decision", "決定": "decision", "决策": "decision", "adr": "decision", "adrs": "decision",
    "preferences": "preference", "preference": "preference", "tercihler": "preference", "kurallar": "preference",
    "präferenzen": "preference", "praeferenzen": "preference", "regeln": "preference",
    "préférences": "preference", "preferencias": "preference", "предпочтения": "preference",
    "troubleshooting": "troubleshooting", "issues": "troubleshooting", "sorunlar": "troubleshooting",
    "fehlerbehebung": "troubleshooting", "problèmes": "troubleshooting", "problemes": "troubleshooting",
    "problemas": "troubleshooting", "неполадки": "troubleshooting",
    "people": "person", "persons": "person", "kisiler": "person", "kişiler": "person", "insanlar": "person",
    "personen": "person", "personnes": "person", "personas": "person", "люди": "person", "人物": "person",
    "goals": "goal", "hedefler": "goal", "ziele": "goal", "objectifs": "goal",
    "objetivos": "goal", "цели": "goal", "目標": "goal",
    "research": "research", "arastirma": "research", "araştırma": "research", "forschung": "research",
    "recherche": "research", "investigación": "research", "investigacion": "research",
    "исследования": "research", "研究": "research",
    "boards": "task-board", "tableros": "task-board", "pizarras": "task-board", "доски": "task-board", "ボード": "task-board",
    "dashboards": "dashboard", "panos": "dashboard", "tableaux": "dashboard", "панели": "dashboard",
    "entities": "concept",
    "logs": "log", "daily": "log", "tagesnotizen": "log", "journal": "log", "diario": "log", "дневник": "log",
    "receipts": "receipt", "sessions": "receipt",
}


def strip_folder_prefix(folder_name: str) -> str:
    """Strip PARA / Johnny.Decimal leading numbers (`1-Projects`, `01 Projekte`, `10.01 Decisions`)."""
    raw = _nfc(folder_name).strip()
    stripped = _FOLDER_PREFIX_RE.sub("", raw).strip()
    return stripped or raw


def is_inbox_path(rel: str) -> bool:
    """Return True when a note sits under any multilingual / numbered Inbox folder."""
    norm = _nfc(rel).replace("\\", "/")
    parts = PurePosixPath(norm).parts[:-1]
    if not parts:
        return False
    first = _norm_key(strip_folder_prefix(parts[0]))
    return first in _INBOX_FOLDER_NAMES


def review_date(fields: dict) -> str:
    """Honor both review fields, choosing the earliest valid local calendar date."""
    dates = []
    for key in ("review_after", "review_at"):
        value = fields.get(key, "")
        if re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ].*)?", value):
            try:
                dates.append(date.fromisoformat(value[:10]).isoformat())
            except ValueError:
                pass
    return min(dates, default="")


def _profile_notes(root):
    def ordinary(path):
        try:
            info = path.lstat()
            linked = stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            return not linked and (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
        except OSError:
            return False

    for directory, dirs, files in os.walk(root):
        parent = Path(directory)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and ordinary(parent / d))
        for name in sorted(files):
            if name.lower().endswith(".md") and ordinary(parent / name):
                yield parent / name


def discover_vault_profile(vault: Path) -> Dict[str, object]:
    """Read-only auto-discovery of a vault's existing folder layout & update headings (PARA/flat/Zettel/multilingual)."""
    role_dirs: Dict[str, Counter] = {}
    heading_counts: Counter = Counter()
    update_heading_candidates = {
        "updates": "Updates",
        "güncellemeler": "Güncellemeler",
        "guncellemeler": "Güncellemeler",
        "änderungen": "Änderungen",
        "aenderungen": "Änderungen",
        "mises à jour": "Mises à jour",
        "mises a jour": "Mises à jour",
        "actualizaciones": "Actualizaciones",
        "обновления": "Обновления",
        "更新履歴": "更新履歴",
    }
    try:
        root = vault.expanduser().resolve()
    except OSError:
        return {"role_folders": {}, "preferred_update_heading": "Updates"}

    scanned = 0
    archive_names = frozenset({"archive", "archives", "arsiv", "archiv", "archivo", "архив"})
    for path in _profile_notes(root):
        if scanned >= 400:
            break
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        parts = PurePosixPath(rel).parts
        if any(p.startswith(".") for p in parts):
            continue
        if any(_norm_key(strip_folder_prefix(p)) in archive_names for p in parts[:-1]):
            continue
        scanned += 1
        # Only learn vault-global role folders at top-level or `wiki/<role>` depth (never project-scoped subdirs!).
        if 2 <= len(parts) <= 3 and not is_inbox_path(rel):
            parent_dir = PurePosixPath(rel).parent.as_posix()
            leaf_dir = _norm_key(strip_folder_prefix(parts[-2]))
            mapped = _FOLDER_ROLE_MAP.get(leaf_dir)
            if mapped and (len(parts) == 2 or _norm_key(strip_folder_prefix(parts[0])) in ("wiki", "knowledge", "notes", "vault")):
                role_dirs.setdefault(mapped, Counter())[parent_dir] += 1
        try:
            with path.open("r", encoding="utf-8-sig", errors="ignore") as fh:
                snippet = fh.read(4096)
        except OSError:
            continue
        for h in extract_headings(snippet, max_headings=10):
            hk = _norm_key(h)
            if hk in update_heading_candidates:
                heading_counts[update_heading_candidates[hk]] += 1

    best_folders = {
        role: counter.most_common(1)[0][0]
        for role, counter in role_dirs.items()
        if counter
    }
    preferred_update = heading_counts.most_common(1)[0][0] if heading_counts else "Updates"
    return {
        "role_folders": best_folders,
        "preferred_update_heading": preferred_update,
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
    norm = (text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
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


def _scalar(raw: str) -> str:
    if raw.startswith('"'):
        try:
            value = json.loads(raw)
            if isinstance(value, str):
                return value
        except ValueError:
            pass
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


def _fields(lines):
    for line in lines:
        match = _FM_SCALAR_RE.fullmatch(line)
        if match:
            yield match[2].lower(), _strip_yaml_inline_comment(match[3])


def parse_frontmatter_scalars(text: str) -> Dict[str, str]:
    lines, _, _ = split_frontmatter(text)
    return {key: _scalar(raw) for key, raw in _fields(lines) if raw}


class ProtectionPolicy(NamedTuple):
    folders: tuple[str, ...] = ()
    documents: frozenset[str] = frozenset()


def protection_policy(data: dict) -> ProtectionPolicy:
    """Parse optional vault-relative paths. Invalid configuration must never disable protection."""
    if not isinstance(data, dict) or set(data) - {"protected_folders", "protected_documents"}:
        raise ValueError("invalid external protection settings")

    def paths(key):
        values = data.get(key, [])
        if not isinstance(values, list):
            raise ValueError(f"invalid {key}")
        for value in values:
            name = _nfc(value).strip().replace("\\", "/").casefold().rstrip("/") if isinstance(value, str) else ""
            if ":" in name or any(p in ("", ".", "..") for p in name.split("/")):
                raise ValueError(f"invalid vault-relative path in {key}")
            yield name

    return ProtectionPolicy(tuple(sorted(p + "/" for p in paths("protected_folders"))),
                            frozenset(paths("protected_documents")))


_EXPLICIT_FALSE_VALUES = frozenset({"false", "no", "0", "off"})
_PROTECTION_KEYS = {"kanban-plugin", "cm1b_external_managed", "generated"}
_PROTECTION_HINT = re.compile(r"""(?:^|[,{?\s])['"]?(?:kanban-plugin|cm1b_external_managed|generated|kind|type)['"]?\s*:""", re.I)


def is_external_managed(rel: str, text: str, policy: ProtectionPolicy = ProtectionPolicy()) -> bool:
    """Fail closed on empty, nested, duplicate or unsupported protection declarations."""
    norm_rel = _nfc(rel).replace("\\", "/")
    path = norm_rel.casefold()
    if path.startswith(("boards/", "dashboards/", *policy.folders)) or path in policy.documents:
        return True
    # Phase 5D: Align multilingual & numbered board/dashboard folders (e.g. Tableros/, 01-Boards/) with physical protection!
    stripped_parts = [_norm_key(strip_folder_prefix(p)) for p in PurePosixPath(norm_rel).parts[:-1]]
    if any(sp in _BOARD_FOLDER_NAMES or sp in _DASHBOARD_FOLDER_NAMES for sp in stripped_parts):
        return True
    lines, _, closed = split_frontmatter(text)
    if not closed and "kanban-plugin: board" in text[:1000].lower():
        return True
    if not closed and text.lstrip("\ufeff").startswith("---"):
        lines = text.splitlines()[1:]
    seen = set()
    for line in lines:
        raw_line = _strip_yaml_inline_comment(line)
        if not _PROTECTION_HINT.search(raw_line):
            continue
        m = _FM_SCALAR_RE.fullmatch(raw_line)
        if not m or not closed:
            return True
        key = m[2].lower()
        if key not in _PROTECTION_KEYS | {"kind", "type"}:
            # Flow mappings/merges cannot safely be interpreted as scalars.
            if m[3].startswith(("{", "&", "*")):
                return True
            continue
        raw = m[3].strip()
        value = _scalar(raw).strip().casefold()
        if key in seen or not value or key == "kanban-plugin":
            return True
        seen.add(key)
        if key in _PROTECTION_KEYS:
            if value not in _EXPLICIT_FALSE_VALUES:
                return True
        elif value.startswith(("[", "{", "!", "&", "*", "|", ">", "'", '"')) or (
            _ROLE_ALIASES.get(value, value) in ("task-board", "dashboard")
        ):
            return True
    return False


def classify_document_role(rel: str, text: str = "") -> str:
    """Infer backward-compatible canonical document role from frontmatter and folder path."""
    norm_rel = _nfc(rel).replace("\\", "/")
    low_rel = norm_rel.lower()
    parts = list(PurePosixPath(norm_rel).parts[:-1])
    stripped_parts = [_norm_key(strip_folder_prefix(p)) for p in parts]
    if low_rel.startswith("inbox/live-captures/"):
        return "capture"
    if any(sp in _BOARD_FOLDER_NAMES for sp in stripped_parts):
        return "task-board"
    if any(sp in _DASHBOARD_FOLDER_NAMES for sp in stripped_parts):
        return "dashboard"
    if low_rel.startswith(("logs/", "daily/", "dev logs/")):
        return "log"

    # Preserve explicit lifecycle-bearing frontmatter roles (e.g. `type: decision` inside `Journal/`)
    # before falling back to multilingual log folder heuristics (prevents freshness rerank regression!).
    fm = parse_frontmatter_scalars(text) if text else {}
    if "kanban-plugin" in fm:
        return "task-board"
    for field in ("kind", "type"):
        val = fm.get(field, "").strip().lower()
        if not val:
            continue
        mapped = _ROLE_ALIASES.get(val, val)
        if mapped in DOCUMENT_ROLES:
            if mapped == "note":
                # Allow specialized folders (e.g. wiki/preferences/) to refine generic `type: note`.
                continue
            return mapped

    if stripped_parts and stripped_parts[0] in _LOG_FOLDER_NAMES:
        return "log"

    for part in reversed(parts):
        raw_low = part.lower()
        if raw_low in _FOLDER_ROLE_MAP:
            return _FOLDER_ROLE_MAP[raw_low]
        k = _norm_key(strip_folder_prefix(part))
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
    if v == "supersedes":
        if t_role in ("person", "task-board", "dashboard", "log", "receipt") or s_role in (
            "person", "task-board", "dashboard", "log", "receipt"
        ):
            return False, f"incompatible_supersedes_role:{s_role}->{t_role}"
        if t_role == "decision" and s_role != "decision":
            return False, f"incompatible_supersedes_role:{s_role}->{t_role}"
        if t_role == "project" and s_role != "project":
            return False, f"incompatible_supersedes_role:{s_role}->{t_role}"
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


_FENCE_LINE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def markdown_lines(lines: Iterable[str], *, require_closed: bool = False, in_comment=None):
    """Yield (index, line) outside matching Markdown fences, preserving source offsets."""
    marker = ""
    for idx, line in enumerate(lines):
        m = _FENCE_LINE_RE.match(line)
        if marker:
            if m and m[1].startswith(marker) and not line[m.end():].strip():
                marker = ""
        elif m and not (in_comment and in_comment()) and (m[1][0] == "~" or "`" not in line[m.end():]):
            marker = m[1]
        else:
            yield idx, line
    if marker and require_closed:
        raise ValueError("unclosed code fence: refusing to append")


def _list_values(raw: str):
    if raw.startswith("[") and raw.endswith("]") and not raw.startswith("[["):
        # Flat YAML flow lists, including quoted strings with embedded commas.
        items = re.findall(r""""(?:\\.|[^"\\])*"|'(?:''|[^'])*'|\[\[.*?\]\]|[^,\s][^,]*""", raw[1:-1])
        return [_scalar(item.strip()) for item in items]
    return [_scalar(raw)] if raw else []


def frontmatter_values(lines: list[str], keys: set[str]):
    """Read every declaration, including unindented and indented YAML block lists."""
    collecting = ""
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if collecting:
            item = re.match(r"^\s*-\s+(.+)", line)
            if item:
                yield collecting, _scalar(_strip_yaml_inline_comment(item[1]))
                continue
        collecting = ""
        m = _FM_SCALAR_RE.match(line)
        if m and m[2].lower() in keys:
            key = m[2].lower()
            raw = _strip_yaml_inline_comment(m[3])
            if not raw:
                collecting = key
            for value in _list_values(raw):
                yield key, value


def parse_relations(text: str) -> List[Tuple[str, str]]:
    """Read structural metadata and typed bullets, including legacy read-only verbs."""
    lines, body, _ = split_frontmatter(text)
    found = {}

    def add(verb, value):
        for raw in _WIKILINK_TARGET_RE.findall(value) or [value]:
            if raw.strip():
                found.setdefault((verb, _link_key(raw)), (verb, raw.strip()))

    for field, value in frontmatter_values(lines, {"project", "parent", "supersedes"}):
        add("supersedes" if field == "supersedes" else "part_of", value)
    comment_end = ""
    for _, line in markdown_lines(body.splitlines(), in_comment=lambda: bool(comment_end)):
        if comment_end:
            if comment_end in line:
                comment_end = ""
            continue
        stripped = line.lstrip()
        for opening, closing in (("<!--", "-->"), ("%%", "%%")):
            if stripped.startswith(opening) and closing not in stripped[len(opening):]:
                comment_end = closing
                break
        match = _TYPED_REL_LINE_RE.match(line)
        if match and match[1] in READABLE_VERBS:
            add(match[1], match[2])
    return list(found.values())


def managed_blocks(lines: List[str], *, require_closed: bool = False) -> dict[str, tuple[int, int]]:
    """Validate both marker types together, before replacing either range."""
    pairs = {RELATIONS_START: RELATIONS_END, MAP_START: MAP_END}
    markers = {*pairs, *pairs.values()}
    spans = {}
    current = None
    for idx, line in markdown_lines(lines, require_closed=require_closed):
        token = line.strip()
        if token in pairs and current is None and token not in spans:
            current, start = token, idx
        elif current and token == pairs[current]:
            spans[current] = (start, idx)
            current = None
        elif any(marker in token for marker in markers):
            raise ValueError(f"malformed_managed_block: unexpected marker on line {idx + 1}")
        elif current == RELATIONS_START:
            bullet = re.match(r"^[-*+]\s+([A-Za-z0-9_-]+)\s+\[\[", token)
            if bullet and bullet[1] not in READABLE_VERBS:
                raise ValueError(f"invalid relation verb: {bullet[1]}")
    if current:
        raise ValueError(f"malformed_managed_block: missing {pairs[current]}")
    return spans


def strip_managed_map(text: str) -> str:
    """Remove a balanced unfenced `<!-- cm1b:map:start/end -->` block for child discovery."""
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = norm.split("\n")
    try:
        span = managed_blocks(raw_lines).get(MAP_START)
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
    span = managed_blocks(raw_lines, require_closed=True).get(RELATIONS_START)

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
    headings = [(idx, line) for idx, line in markdown_lines(raw_lines) if re.match(r"^#{1,2}[ \t]+", line)]
    related = {_norm_key(name) for name in ("Related", "Relations", "Baglantilar", "Bağlantılar", "İlgili")}
    matches = [idx for idx, line in headings if line.startswith("##") and _norm_key(line[2:]) in related]
    if len(matches) == 1:
        start_idx = matches[0]
        end_idx = next((idx for idx, _ in headings if idx > start_idx), len(raw_lines))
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
    span = managed_blocks(raw_lines, require_closed=bool(map_block)).get(MAP_START)
    if map_block:
        replacement = map_block.splitlines()
        if managed_blocks(replacement, require_closed=True) != {MAP_START: (0, len(replacement) - 1)}:
            raise ValueError("malformed_managed_block: expected one map")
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
    for _, line in markdown_lines(body.splitlines()):
        m = re.match(r"^#{2,3}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", line)
        if m:
            h = m.group(1).strip()
            if h and h.lower() != "for future agent" and h not in out:
                out.append(h)
                if len(out) >= max_headings:
                    break
    return out


def link_targets(link, paths, names, source=None):
    """Resolve a note reference without guessing between colliding physical files."""
    key = _link_key(link)
    if key.startswith(("./", "../")):
        if source is None:
            return set()
        directory = _nfc(posixpath.dirname(source.replace("\\", "/"))).casefold()
        return paths.get(posixpath.normpath(posixpath.join(directory, key)), set())
    if "/" not in key:
        return names.get(key, set())
    exact = paths.get(key.removeprefix("/"))
    if exact is not None or key.startswith("/"):
        return exact or set()
    return {rel for rel in names.get(key.rsplit("/", 1)[-1], ())
            if _link_key(rel).endswith("/" + key)}


class Document(NamedTuple):
    role: str
    external: bool
    status: str
    aliases: tuple[str, ...]
    relations: tuple[tuple[str, str], ...]
    supersession_eligible: bool = True


def document(rel: str, text: str, policy: ProtectionPolicy = ProtectionPolicy()) -> Document:
    lines, _, _ = split_frontmatter(text)
    aliases = tuple(value for _, value in frontmatter_values(lines, {"aliases", "alias"}) if value)
    statuses = [_scalar(raw) for key, raw in _fields(lines) if key == "status"]
    raw_status = statuses[0] if len(statuses) == 1 and statuses[0].strip() else ("unknown" if statuses else "")
    role = classify_document_role(rel, text)
    eff = effective_status(raw_status, role=role, allow_in_flight=True)
    can_supersede = effective_status(raw_status, role=role, allow_in_flight=False) == "active"
    return Document(role, is_external_managed(rel, text, policy), eff, aliases, tuple(parse_relations(text)), can_supersede)


def _cycle_members(adj):
    """Iterative strongly connected components. A tail pointing into a cycle is not a member."""
    visited, order, reverse = set(), [], {}
    for source, targets in adj.items():
        for target in targets:
            reverse.setdefault(target, []).append(source)
        stack = [(source, False)]
        while stack:
            node, finished = stack.pop()
            if finished:
                order.append(node)
            elif node not in visited:
                visited.add(node)
                stack.append((node, True))
                stack.extend((n, False) for n in adj.get(node, ()) if n not in visited)
    cycles = set()
    for root in reversed(order):
        if root not in visited:
            continue
        component, pending = set(), [root]
        while pending:
            node = pending.pop()
            if node in visited:
                visited.remove(node)
                component.add(node)
                pending.extend(reverse.get(node, ()))
        if len(component) > 1 or root in adj.get(root, ()):
            cycles.update(component)
    return cycles


class GraphIssue(NamedTuple):
    source: str
    verb: str
    target: str
    reason: str


def _frozen_sets(values):
    return MappingProxyType({key: frozenset(items) for key, items in values.items()})


class DocumentGraph:
    """A text-free snapshot shared by write validation, curation and lifecycle readers."""

    def __init__(self, documents: dict[str, Document]):
        self.documents = MappingProxyType(documents)
        paths, names = {}, {}
        for path, doc in documents.items():
            key = _link_key(path)
            paths.setdefault(key, set()).add(path)
            names.setdefault(key.rsplit("/", 1)[-1], set()).add(path)
            for alias in doc.aliases:
                names.setdefault(_link_key(alias), set()).add(path)
        self.paths, self.names = _frozen_sets(paths), _frozen_sets(names)
        issues, edges = [], {}
        parents, successors = {}, {}
        valid_parents, claims = {}, {}
        conflicts = set()
        for src, doc in documents.items():
            for verb, ref in doc.relations:
                if verb not in STRUCTURAL_VERBS:
                    continue
                matches = self.resolve(ref, src)
                if len(matches) != 1:
                    issues.append(GraphIssue(src, verb, ref, "ambiguous" if matches else "unresolved"))
                    if verb == "supersedes":
                        conflicts.add(src)
                        conflicts.update(matches)
                    continue
                dst, = matches
                edges[src, verb, ref] = dst
                target = documents[dst]
                adj = parents if verb == "part_of" else successors
                adj.setdefault(src, set()).add(dst)
                ok, reason = validate_relation(doc.role, target.role, verb, target_external_managed=target.external)
                if src == dst:
                    ok, reason = False, "self parent cycle" if verb == "part_of" else "self-supersession"
                if not ok or doc.external:
                    issues.append(GraphIssue(src, verb, dst, reason if not ok else "external_managed_source"))
                    if verb == "supersedes":
                        conflicts.add(src)
                    continue
                if verb == "part_of":
                    valid_parents.setdefault(src, set()).add(dst)
                elif doc.status == "active" and doc.supersession_eligible:
                    claims.setdefault(dst, set()).add(src)

        for verb, adj in (("part_of", parents), ("supersedes", successors)):
            cycles = _cycle_members(adj)
            for node in sorted(cycles):
                if node not in adj[node]:
                    issues.append(GraphIssue(node, verb, min(adj[node] & cycles),
                                             "parent cycle" if verb == "part_of" else "supersession cycle"))
            if verb == "supersedes":
                conflicts.update(cycles)
            else:
                for node in cycles:
                    valid_parents.pop(node, None)

        suppressed = {}
        for dst, sources in claims.items():
            if len(sources) > 1:
                issues.extend(GraphIssue(src, "supersedes", dst, "multiple active successors")
                              for src in sorted(sources))
                conflicts.add(dst)
        for dst, sources in claims.items():
            if dst not in conflicts and sources.isdisjoint(conflicts):
                suppressed[dst] = next(iter(sources))
        self.superseded_by = MappingProxyType(suppressed)
        self.statuses = MappingProxyType({
            rel: effective_status(doc.status, superseded=rel in suppressed) for rel, doc in documents.items()
        })
        for src, targets in valid_parents.items():
            for target in tuple(targets):
                if self.statuses[target] != "active":
                    targets.remove(target)
                    issues.append(GraphIssue(src, "part_of", target, "inactive parent"))
        self.parents = _frozen_sets(parents)
        self.owners = _frozen_sets(valid_parents)
        self.supersedes = _frozen_sets(successors)
        self.edges = MappingProxyType(edges)
        self.issues = tuple(sorted(issues))
        self.unresolved_parents = frozenset(issue.source for issue in issues if issue.verb == "part_of"
                                            and issue.reason in {"ambiguous", "unresolved"})

    def incomplete_ancestry(self, path: str) -> bool:
        """Unknown parent edges in this branch make a cycle check inconclusive."""
        stack, visited = [path], set()
        while stack:
            node = stack.pop()
            if node in self.unresolved_parents:
                return True
            if node not in visited:
                visited.add(node)
                stack.extend(self.parents.get(node, ()))
        return False

    def resolve(self, ref: str, source: str = ""):
        return link_targets(ref, self.paths, self.names, source)

    def diagnostics(self, *, verb=None, unresolved=False) -> dict:
        matches = [issue for issue in self.issues if (not verb or issue.verb == verb)
                   and (not unresolved or issue.reason in {"ambiguous", "unresolved"})]
        return {"count": len(matches), "sample": [issue._asdict() for issue in matches[:10]]}


def compute_curation_metrics(
    vault: Path,
    note_rows: List[Tuple[str, List[str], bool]],
    out_peer: Dict[str, set],
    in_peer: Dict[str, set],
    *,
    is_hub_fn: Callable[[str], bool],
    read_fn: Callable[[Path], Optional[str]],
    today_iso: Optional[str] = None,
    graph: Optional[DocumentGraph] = None,
) -> Dict[str, object]:
    """Compute semantic Second Brain curation metrics alongside legacy graph stats."""
    today = today_iso or date.today().isoformat()
    if graph is None:
        graph = DocumentGraph({rel: document(rel, read_fn(vault / rel) or "") for rel, _, _ in note_rows})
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
        ext_managed = rel in graph.documents and graph.documents[rel].external
        if ext_managed:
            protected_docs.append(rel)

        has_peer = bool(out_peer.get(rel) or in_peer.get(rel))
        has_explicit_home = bool(graph.owners.get(rel))
        is_root_home = role in ("project", "area", "goal", "person") and not rel.lower().startswith("inbox/")
        if has_explicit_home or (is_root_home and not ext_managed):
            covered_total += 1

        if role == "decision":
            decision_total += 1
            if has_explicit_home:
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

        review = review_date(fm)
        if review and review <= today and graph.statuses.get(rel) == "active":
            due_reviews.append({"path": rel, "review_at": review})

    due_reviews.sort(key=lambda row: (row["review_at"], row["path"]))
    return {
        "unresolved_structural_links": graph.diagnostics(unresolved=True),
        "ownership_conflicts": graph.diagnostics(verb="part_of"),
        "supersession_conflicts": graph.diagnostics(verb="supersedes"),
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
