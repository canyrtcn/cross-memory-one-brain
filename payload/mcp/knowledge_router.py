"""Retrieval-driven write preparation, evidence pack builder, and strict proposal validator.

Pure stdlib module shared by the standalone MCP server (`obsidian_prepare_write`),
archive maintenance (`cm1b_install/archive_maintenance.py`), and the Wiki Gardener
(`cm1b_install/wiki_gardener.py`).

Design invariants:
- Never modifies the vault; strictly read-only preparation and validation.
- Treats external-managed files (kanban boards, task boards, generated dashboards) as
  protected read-only targets: they are surfaced explicitly under `protected_targets`
  and can NEVER be chosen as canonical parents or automated update targets.
- Sanitizes every title, heading, and excerpt before embedding into LLM prompt packs.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
import json
import importlib.util as _importlib_util
import os
from pathlib import Path, PurePosixPath
import re
import sys
import unicodedata
from typing import Any, Dict, List, Optional, Tuple


def _load_sibling(module_name: str, filename: str):
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    path = Path(__file__).with_name(filename)
    if not path.is_file():
        return None
    spec = _importlib_util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        return None
    mod = _importlib_util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


if __package__:
    from . import knowledge_schema, vault_ops
else:
    vault_ops = _load_sibling("vault_ops", "vault_ops.py")
    knowledge_schema = vault_ops._knowledge_schema

ROUTING_ACTIONS = ("noop", "update", "create", "supersede", "link", "move", "review")


def _project_bindings_mod():
    try:
        if __package__:
            from . import project_bindings
            return project_bindings
        return _load_sibling("project_bindings", "project_bindings.py")
    except Exception:
        return None


_PEM_COMPLETE_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_PEM_UNTERMINATED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*\Z",
    re.IGNORECASE,
)
_SECRET_SNIP_RE = re.compile(
    r"\b(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|"
    r"ghs_[A-Za-z0-9]{16,}|AIza[A-Za-z0-9_-]{24,}|xox[baprs]-[A-Za-z0-9-]{16,})\b"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{16,}\b"
    r"|\b(?:api[ _-]?key|client[ _-]?secret|access[ _-]?token|refresh[ _-]?token|"
    r"password|passwd|private[ _-]?key)\s*[:=]\s*['\"]?[^\s'\",;]{4,}['\"]?",
    re.IGNORECASE,
)
_EMAIL_OR_LOCAL_PATH_RE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    r"|(?:\\\\[A-Za-z0-9._-]+\\[^\s\"']+)"
    r"|(?:(?<![A-Za-z0-9_])[A-Za-z]:[/\\][^\s\"']+)"
    r"|(?:(?<=[\s(\"'=:])/(?:Users|home|var|etc|opt|mnt|Volumes|private|root)/[^\s\"']+)"
    r"|(?:^/(?:Users|home|var|etc|opt|mnt|Volumes|private|root)/[^\s\"']+)",
    re.IGNORECASE | re.MULTILINE,
)
_CID_FULL_RE = re.compile(r"^[A-Z]\d{1,3}$", re.IGNORECASE)
_INJECTION_LINE_RE = re.compile(r"(?i)\b(?:ignore previous|system prompt|call tool|execute command)\b")


def redact_sensitive_text(text: str) -> str:
    """Shared sanitizer redacting complete/unterminated PEM private keys, credentials, emails, and local paths."""
    cleaned = unicodedata.normalize("NFC", str(text or ""))
    cleaned = _PEM_COMPLETE_RE.sub("[redacted-key]", cleaned)
    cleaned = _PEM_UNTERMINATED_RE.sub("[redacted-key]", cleaned)
    cleaned = _SECRET_SNIP_RE.sub("[redacted]", cleaned)
    cleaned = _EMAIL_OR_LOCAL_PATH_RE.sub("[local-ref]", cleaned)
    return cleaned


@contextmanager
def _bound_vault(vault: Path):
    with vault_ops.bind_vault(vault):
        yield


def _sanitize_snippet(text: str, max_chars: int = 160) -> str:
    cleaned = redact_sensitive_text(text)
    cleaned = re.sub(r"[\r\n\t|]+", " ", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if _INJECTION_LINE_RE.search(cleaned):
        cleaned = _INJECTION_LINE_RE.sub("[quoted]", cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars - 1].rstrip() + "…"
    return cleaned


def _extract_excerpt(text: str, *, max_chars: int = 160) -> str:
    """Extract the opening preamble/body summary of a note after redacting complete key blocks."""
    safe_full = redact_sensitive_text(text)
    if knowledge_schema is not None:
        _, body, _ = knowledge_schema.split_frontmatter(safe_full)
    else:
        _, body, _ = vault_ops._split_frontmatter(safe_full)
    lines: List[str] = []
    in_fence = False
    for raw in body.splitlines():
        s = raw.strip()
        if s.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or not s or s.startswith("<!--"):
            continue
        if re.match(r"^#{1,6}[ \t]+", s):
            if lines:
                break
            continue
        lines.append(s)
        if sum(len(x) for x in lines) >= max_chars:
            break
    return _sanitize_snippet(" ".join(lines), max_chars=max_chars)


def _note_metadata_card(
    vault: Path | vault_ops._VaultReadRoot,
    rel: str,
    *,
    source_role: str,
    eidx: Dict[str, Any],
    match_reasons: List[str],
    excerpt_chars: int = 160,
) -> Optional[Dict[str, Any]]:
    target = vault_ops._resolve_in_vault(vault, rel)
    if target is None:
        return None
    text = vault_ops._read_safe(target)
    if text is None or getattr(text, "read_truncated", False):
        return None
    by_path = eidx.get("by_path", {})
    ext_paths = eidx.get("external_managed_paths", frozenset())
    stem_counts = eidx.get("stem_counts", {})

    meta = by_path.get(rel) or {}
    ext_managed = (rel in ext_paths) or (
        knowledge_schema.is_external_managed(rel, text) if knowledge_schema is not None else False
    )
    role = (
        meta.get("role")
        or (knowledge_schema.classify_document_role(rel, text) if knowledge_schema is not None else meta.get("type", "note"))
    )
    fm = knowledge_schema.parse_frontmatter_scalars(text) if knowledge_schema is not None else {}
    status = eidx["graph"].statuses.get(
        rel, knowledge_schema.effective_status(fm.get("status"), role=role, allow_in_flight=True)
    )
    is_stale = status != "active"
    review = knowledge_schema.review_date(fm) if knowledge_schema else ""
    title = str(meta.get("title") or fm.get("title") or PurePosixPath(rel).stem)
    headings = knowledge_schema.extract_headings(text, max_headings=8) if knowledge_schema is not None else []
    safe_headings = [_sanitize_snippet(h, max_chars=48) for h in headings if _sanitize_snippet(h, max_chars=48)]
    in_inbox = (
        knowledge_schema.is_inbox_path(rel)
        if knowledge_schema is not None
        else rel.lower().startswith("inbox/")
    )
    can_parent = (
        knowledge_schema.can_be_parent(role, source_role, target_external_managed=ext_managed)
        if knowledge_schema is not None
        else (not ext_managed and role in ("project", "area", "concept", "goal"))
    ) and not is_stale and not in_inbox and not eidx["graph"].incomplete_ancestry(rel)
    can_update = (not ext_managed) and (not vault_ops._is_graph_hub(rel)) and (not is_stale)

    return {
        "path": rel,
        "title": _sanitize_snippet(title, max_chars=96),
        "link": vault_ops.format_canonical_link(rel, stem_counts=stem_counts),
        "role": role,
        "status": status,
        "stale": is_stale,
        **({"review_after": review} if review else {}),
        "external_managed": ext_managed,
        "can_be_parent": can_parent,
        "can_update": can_update,
        "expected_rev": vault_ops._text_rev(text),
        "owners": sorted(eidx["graph"].owners.get(rel, ())),
        "relevant_sections": safe_headings,
        "excerpt": _extract_excerpt(text, max_chars=excerpt_chars),
        "match_reasons": list(dict.fromkeys(match_reasons)),
    }


_NEGATIVE_TITLE_GUARD_RE = re.compile(
    r"\b(?:"
    r"not|no(?!\s*\.\s*\d|\s+\d)|isn'?t|aren'?t|wasn'?t|never|without|no\s+longer|reject(?:ed|ing)?|avoid(?:ed|ing)?|skip(?:ped)?"
    r"|instead\s+of|alternative(?:s)?\s+to|vs\.?|versus|unlike|unrelated\s+to|dropped|replaced"
    r"|degil|yerine|olmadan|haric|disinda|vazgectik|reddettik|ilgisiz"
    r"|nicht|kein(?:e[nmrs]?)?|statt|ohne|abgelehnt"
    r"|ne|pas|jamais|aucun(?:e)?|sans|plutot\s+que|rejete|contrairement"
    r"|sin|en\s+lugar\s+de|rechazado|alternativas"
    r"|не|без|вместо|альтернатив\w*|отказ\w*"
    r")\b|(?:使わない|不要|なし|除外|代わり|以外|ではない|じゃない)",
    re.IGNORECASE,
)


def _title_has_negative_or_comparative_framing(title: str) -> bool:
    return bool(_NEGATIVE_TITLE_GUARD_RE.search(vault_ops._fold(title or "")))
def _collect_ambiguous_and_stem_hits(
    text: str,
    title: str,
    eidx: Dict[str, Any],
) -> Dict[str, List[str]]:
    """Surface colliding note stems and ambiguous multi-path entity keys (e.g. Pinlist.md vs Pinlist Projesi.md).

    Distinguishes title-leading project prefixes (`title_project_prefix_match`) from body-only mentions
    (`body_project_prefix_match`) so a note titled "Pinlist Arayüz Kararları" routes cleanly to
    `wiki/projects/Pinlist Projesi.md` while a WhatsApp note merely mentioning "Pinlist" in the body
    or a negative/comparative title ("Pinlist is not involved...", "Alternatives to Atlas") is never auto-parented.
    """
    hits: Dict[str, List[str]] = {}
    title_toks = vault_ops._entity_key(title).split()
    body_toks = vault_ops._entity_key(text[:1200]).split()
    toks = title_toks + body_toks
    if not toks:
        return hits

    key_to_paths = eidx.get("key_to_paths", {})
    all_note_stems = eidx.get("all_note_stems", {})
    ext_paths = eidx.get("external_managed_paths", frozenset())
    generic = vault_ops._GENERIC_ENTITY_KEYS | vault_ops._STOPWORDS
    negative_title = _title_has_negative_or_comparative_framing(title)

    # Check 1- to 3-word phrases against all_note_stems and key_to_paths.
    seen_phrases: set[str] = set()
    n = len(toks)
    for i in range(n):
        for span in (3, 2, 1):
            if i + span > n:
                continue
            phrase = " ".join(toks[i:i + span])
            if phrase in seen_phrases:
                continue
            seen_phrases.add(phrase)
            if span == 1 and (len(phrase) < 4 or phrase in generic or phrase.isdigit()):
                continue
            if phrase in key_to_paths:
                for p in key_to_paths[phrase]:
                    hits.setdefault(p, []).append("entity_key_match")
            if phrase in all_note_stems:
                for p in all_note_stems[phrase]:
                    hits.setdefault(p, []).append("stem_match")

    # Build a map of leading distinctive token -> active canonical projects (excluding external boards!),
    # recording each project's full set of distinctive stem tokens so a 1-word prefix (e.g. "hermes")
    # matches a single-distinctive-token project ("Pinlist Projesi" -> {"pinlist"}) cleanly,
    # while NEVER falsely parenting an unrelated note ("Hermes STT") onto a multi-word sub-project
    # ("Hermes Antigravity OAuth Kurulum Asistanı") unless >=2 distinctive tokens align!
    container_suffixes = frozenset({
        "project", "projects", "proje", "projesi", "app", "application",
        "uygulama", "uygulamasi", "tool", "arac", "araci", "system", "sistem", "sistemi",
        "hub", "home", "not", "notu", "notlari", "notes", "note",
    })
    workflow_nouns = frozenset({
        "onay", "kural", "kurali", "tercih", "tercihi", "tercihleri", "ayar", "ayari", "ayarlari",
        "karar", "karari", "kararlari", "akisi", "calismasi", "plani", "plan", "pr",
        "approval", "rule", "rules", "policy", "workflow", "config", "preference", "preferences",
        "decision", "decisions", "fix", "issue", "guide",
    })
    by_path = eidx.get("by_path", {})
    unique_keys = eidx.get("unique_keys", {})
    prefix_to_projects: Dict[str, List[Tuple[str, set[str], set[str]]]] = {}
    acronym_to_projects: Dict[str, List[Tuple[str, bool, bool]]] = {}
    for cpath, meta in by_path.items():
        if meta.get("is_person") or cpath in ext_paths:
            continue
        role = meta.get("role") or meta.get("type") or ""
        if role not in ("project", "area"):
            continue
        if eidx["graph"].statuses.get(cpath) != "active":
            continue
        c_stem_toks = vault_ops._entity_key(meta.get("stem") or "").split()
        # Preserve original project specificity (`non_container`) separately from workflow-stripped `distinct_stem`
        # so "Hermes Approval Workflow" never collapses to 1 token `{hermes}`!
        non_container = {
            t for t in c_stem_toks
            if len(t) >= 3 and t not in generic and t not in container_suffixes and not t.isdigit()
        }
        distinct_stem = non_container - workflow_nouns
        if c_stem_toks and len(c_stem_toks[0]) >= 4 and c_stem_toks[0] not in generic and not c_stem_toks[0].isdigit():
            prefix_to_projects.setdefault(c_stem_toks[0], []).append((cpath, non_container, distinct_stem))
        for ac in (meta.get("acronyms") or ()):
            if ac and " " not in ac and ac not in generic:
                ke = unique_keys.get(ac)
                is_unique_verified = bool(ke is not None and ke.path == cpath and ke.cls == "strong")
                req_upper = len(ac) <= 4 and ac.isalpha()
                acronym_to_projects.setdefault(ac, []).append((cpath, req_upper, is_unique_verified))

    # Check title-leading tokens first (first 3 title tokens -> strong project prefix signal ONLY when
    # either the project has 1 non-container token like "Pinlist Projesi", >=2 non-workflow distinctive tokens
    # covering >=60% of the project's non-container stem align, OR a unique verified acronym leads the title!).
    title_tok_set = set(title_toks)
    title_lead_toks = [t for t in title_toks[:3] if len(t) >= 4 and t not in generic and not t.isdigit()]
    title_matched_projects: set[str] = set()
    for tok in title_lead_toks:
        if tok in all_note_stems:
            for p in all_note_stems[tok]:
                hits.setdefault(p, []).append("stem_match")
        matched_projs = prefix_to_projects.get(tok, [])
        qualified = [
            cpath for cpath, nc_set, dset in matched_projs
            if len(nc_set) <= 1 or (
                len(dset & title_tok_set) >= 2
                and (len(dset & title_tok_set) / len(nc_set)) >= 0.6
            )
        ]
        if len(qualified) == 1:
            cpath = qualified[0]
            if negative_title:
                hits.setdefault(cpath, []).append("body_project_prefix_match")
            else:
                hits.setdefault(cpath, []).append("title_project_prefix_match")
                title_matched_projects.add(cpath)
        elif len(qualified) > 1:
            for cpath in qualified:
                hits.setdefault(cpath, []).append("ambiguous_project_prefix_match")

    raw_title_toks = vault_ops._raw_surface_tokens(title)
    exact_title_toks = vault_ops._exact_entity_form(title).split()
    same_raw_t = len(raw_title_toks) == len(title_toks)
    same_ex_t = len(exact_title_toks) == len(title_toks)
    if same_raw_t:
        for idx_t, (tok, raw_tok) in enumerate(zip(title_toks[:3], raw_title_toks[:3])):
            acro_projs = acronym_to_projects.get(tok, [])
            if not acro_projs:
                continue
            # Symmetric diacritic guard: `AŞK` must never match `ASK`
            if same_ex_t and exact_title_toks[idx_t] != tok:
                continue
            matched_acro = [
                (cpath, is_uniq) for cpath, req_upper, is_uniq in acro_projs
                if (not req_upper) or raw_tok.isupper()
            ]
            if len(matched_acro) == 1 and matched_acro[0][1]:
                cpath = matched_acro[0][0]
                if cpath not in title_matched_projects:
                    if negative_title:
                        hits.setdefault(cpath, []).append("body_project_prefix_match")
                    else:
                        hits.setdefault(cpath, []).append("title_project_prefix_match")
                        title_matched_projects.add(cpath)
            elif matched_acro:
                # Colliding stem (e.g. Inbox/MAP.md) or multiple competing projects -> strictly ambiguous!
                for cpath, _ in matched_acro:
                    hits.setdefault(cpath, []).append("ambiguous_project_prefix_match")

    # Remaining tokens in title/body only emit body_project_prefix_match (candidate discovery, NOT auto-parent).
    raw_body_toks = vault_ops._raw_surface_tokens(text[:1200])
    exact_body_toks = vault_ops._exact_entity_form(text[:1200]).split()
    if len(raw_body_toks) == len(body_toks):
        same_ex_b = len(exact_body_toks) == len(body_toks)
        for idx_b, (tok, raw_tok) in enumerate(zip(body_toks, raw_body_toks)):
            if same_ex_b and exact_body_toks[idx_b] != tok:
                continue
            for cpath, req_upper, _is_uniq in acronym_to_projects.get(tok, ()):
                if cpath not in title_matched_projects and ((not req_upper) or raw_tok.isupper()):
                    if "body_project_prefix_match" not in hits.get(cpath, ()):
                        hits.setdefault(cpath, []).append("body_project_prefix_match")
    for tok in set(toks):
        if len(tok) < 4 or tok in generic or tok.isdigit():
            continue
        if tok in all_note_stems:
            for p in all_note_stems[tok]:
                if "stem_match" not in hits.get(p, ()):
                    hits.setdefault(p, []).append("stem_match")
        for cpath, _nc, _dset in prefix_to_projects.get(tok, ()):
            if cpath not in title_matched_projects:
                hits.setdefault(cpath, []).append("body_project_prefix_match")
    return hits


def resolve_project_ref(
    vault: Path,
    *,
    project_hint: str = "",
    workspace: str = "",
    eidx: Optional[Dict[str, Any]] = None,
    state_root: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve an active canonical project note from explicit project_hint or local workspace binding."""
    idx = eidx if eidx is not None else vault_ops.build_entity_index(vault)
    ext_paths = idx.get("external_managed_paths", frozenset())
    stem_counts = idx.get("stem_counts", {})
    by_path = idx.get("by_path", {})

    def _pack(rel: str, source: str) -> Optional[Dict[str, Any]]:
        if not rel or rel in ext_paths:
            return None
        target = vault_ops._resolve_in_vault(vault, rel)
        if target is None or not target.is_file():
            return None
        text = vault_ops._read_safe(target, limit=8_000) or ""
        if knowledge_schema is not None and knowledge_schema.is_external_managed(rel, text):
            return None
        meta = by_path.get(rel) or {}
        role = meta.get("role") or (
            knowledge_schema.classify_document_role(rel, text) if knowledge_schema is not None else "project"
        )
        if role not in knowledge_schema.CANONICAL_HOME_ROLES or idx["graph"].statuses.get(rel) != "active":
            return None
        return {
            "path": rel,
            "title": _sanitize_snippet(str(meta.get("title") or PurePosixPath(rel).stem), max_chars=96),
            "link": vault_ops.format_canonical_link(rel, stem_counts=stem_counts),
            "role": role,
            "source": source,
        }

    if project_hint and project_hint.strip():
        resolved, _ = vault_ops._resolve_vault_note_ref(vault, project_hint.strip(), idx)
        if resolved:
            packed = _pack(resolved, "project_hint")
            if packed:
                return packed

    if workspace and workspace.strip():
        pb = _project_bindings_mod()
        if pb is not None:
            try:
                bound = pb.resolve_workspace(vault, workspace.strip(), state_root=state_root)
                if bound and bound.get("project_path"):
                    packed = _pack(bound["project_path"], "workspace_binding")
                    if packed:
                        packed["binding_id"] = bound.get("id")
                        return packed
            except Exception:
                pass
    return None


def prepare_write(
    vault: Path,
    text: str,
    *,
    title: str = "",
    note_type: str = "note",
    project_hint: str = "",
    workspace: str = "",
    exclude_path: str = "",
    limit: int = 6,
    semantic: bool = False,
    session: str = "",
    track_usage: bool = True,
    eidx: Optional[Dict[str, Any]] = None,
    state_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read-only write preparation returning candidate canonical targets, protected docs, and placement guidance."""
    vault = vault.expanduser().resolve()
    title = (title or "").strip()
    text = (text or "").strip()
    exclude_cf = vault_ops._link_key(exclude_path) if exclude_path else ""
    limit = max(1, min(int(limit), 12))
    source_role = (
        knowledge_schema.classify_document_role("Inbox/draft.md", f"---\ntype: {note_type or 'note'}\n---\n")
        if knowledge_schema is not None
        else (note_type or "note")
    )

    with _bound_vault(vault):
        idx = eidx if eidx is not None else vault_ops.build_entity_index(vault)
        project_info = resolve_project_ref(
            vault, project_hint=project_hint, workspace=workspace, eidx=idx, state_root=state_root,
        )

        # Gather candidate scores from: workspace/project binding, entity index, stem collisions, and vault search.
        scores: Dict[str, float] = {}
        reasons: Dict[str, List[str]] = {}

        def _add(rel: str, weight: float, reason: str) -> None:
            if not rel or vault_ops._is_graph_hub(rel) or vault_ops._is_bookkeeping_surface(rel):
                return
            if exclude_cf and vault_ops._link_key(rel) == exclude_cf:
                return
            if rel.lower().startswith("inbox/live-captures/"):
                return
            scores[rel] = scores.get(rel, 0.0) + weight
            reasons.setdefault(rel, []).append(reason)

        if project_info:
            _add(project_info["path"], 12.0, project_info["source"])

        if title:
            exact = vault_ops.resolve_exact_entity(vault, title, exclude=exclude_path, eidx=idx)
            if exact.get("status") == "unique" and exact.get("path"):
                _add(exact["path"], 15.0, "exact_title_entity")
            elif exact.get("status") == "ambiguous":
                for cp in exact.get("candidates") or ():
                    _add(cp, 8.0, "ambiguous_title_entity")

        discovered = vault_ops.discover_related_notes(
            vault, title, text[:8_000], exclude=exclude_path, limit=8,
            title_from_body=not bool(title), eidx=idx,
        )
        for item in discovered:
            bonus = {"canonical_exact": 14.0, "canonical_parent": 9.0, "body_related": 5.0}.get(item["reason"], 3.0)
            if not item.get("persistable"):
                bonus *= 0.5
            _add(item["path"], bonus, item["reason"])

        for rel, hit_reasons in _collect_ambiguous_and_stem_hits(text, title, idx).items():
            for hr in hit_reasons:
                w = {
                    "title_project_prefix_match": 9.5,
                    "entity_key_match": 4.0,
                    "stem_match": 3.0,
                    "body_project_prefix_match": 2.5,
                    "ambiguous_project_prefix_match": 2.0,
                }.get(hr, 2.5)
                _add(rel, w, hr)

        # Strip frontmatter and sanitize credentials/local paths before passing query to vault_ops.search.
        body_for_query = (
            knowledge_schema.split_frontmatter(text)[1] if knowledge_schema is not None else text
        )
        safe_q_title = redact_sensitive_text(title)
        safe_q_body = redact_sensitive_text(body_for_query[:600])
        query = " ".join(part for part in (safe_q_title, safe_q_body[:400]) if part).strip()
        if query:
            try:
                search_hits = vault_ops.search(query, limit=max(10, limit * 2), semantic=semantic)
            except Exception:
                search_hits = []
            for rank, hit in enumerate(search_hits):
                hpath = str(hit.get("path") or "")
                if not hpath:
                    continue
                _add(hpath, max(1.0, 7.0 - 0.5 * rank), f"search_rank_{rank + 1}")

        # Build cards and separate protected external-managed files from writable/parentable candidates.
        ranked_paths = sorted(scores.keys(), key=lambda p: (-scores[p], p))
        candidates: List[Dict[str, Any]] = []
        protected_targets: List[Dict[str, Any]] = []

        reader = vault_ops._VaultReadRoot(vault)
        for rel in ranked_paths:
            card = _note_metadata_card(
                reader, rel, source_role=source_role, eidx=idx, match_reasons=reasons.get(rel, []),
            )
            if card is None:
                continue
            if card["external_managed"]:
                protected_targets.append({
                    "path": card["path"],
                    "title": card["title"],
                    "link": card["link"],
                    "role": card["role"],
                    "external_managed": True,
                    "can_update": False,
                    "can_be_parent": False,
                    "reason": "external_managed_document",
                })
                continue
            # Person precision guard: never surface a person note purely from a nickname/search hit
            # unless explicitly targeted or matched by its multi-word full-name strong key.
            if card["role"] == "person":
                allowed_person_reasons = {"project_hint", "exact_title_entity", "canonical_exact", "canonical_parent", "body_related"}
                if not (set(card["match_reasons"]) & allowed_person_reasons):
                    continue
            if len(candidates) < limit:
                candidates.append(card)

        for idx_num, card in enumerate(candidates, start=1):
            card["ref"] = f"C{idx_num}"

        # Compute shared deterministic placement decision.
        recommendation = decide_placement(
            title=title,
            source_role=source_role,
            candidates=candidates,
            project_info=project_info,
        )
        if project_info is None:
            top_parent = next((c for c in candidates if c["can_be_parent"] and c["role"] == "project"), None)
            if top_parent and any(
                r in ("canonical_parent", "canonical_exact", "exact_title_entity", "title_project_prefix_match")
                for r in top_parent["match_reasons"]
            ):
                project_info = {
                    "path": top_parent["path"],
                    "title": top_parent["title"],
                    "link": top_parent["link"],
                    "role": top_parent["role"],
                    "source": "entity_match",
                }

        pb = _project_bindings_mod() if track_usage else None
        if pb is not None:
            signals = pb.quality_signals(vault, state_root=state_root)
            delivered = [*candidates, *protected_targets[:6]]
            if project_info:
                delivered.append(project_info)
            for card in delivered:
                signal = signals.get(pb._usage_key(card["path"]), {})
                for field in ("surfaced_count", "last_surfaced_at", "quality_advisory"):
                    if field in signal:
                        card[field] = signal[field]
                if signal.get("feedback"):
                    card["quality_feedback"] = [{k: row.get(k, "") for k in ("flag", "note", "at")}
                                                for row in signal["feedback"][-3:]]
                if card.get("review_after") and card["review_after"] <= date.today().isoformat():
                    due = f"Review due {card['review_after']}."
                    card["quality_advisory"] = (card.get("quality_advisory", "") + " " + due).strip()

        result = {
            "source_role": source_role,
            "project": project_info,
            "candidates": candidates,
            "protected_targets": protected_targets[:6],
            "available_actions": list(ROUTING_ACTIONS),
            "supersession_conflicts": idx["graph"].diagnostics(verb="supersedes"),
            "allowed_relation_verbs": list(knowledge_schema.RELATION_VERBS) if knowledge_schema else [],
            "recommendation": recommendation,
        }
        if pb is not None:
            # Keep references intact. Omit optional detail first, never truncate an edit path.
            if len(json.dumps(result)) > 32768:
                result["detail_omitted"] = True
                result["supersession_conflicts"]["sample"] = []
                for card in delivered:
                    for field in ("excerpt", "relevant_sections", "quality_feedback"):
                        card.pop(field, None)
                if len(json.dumps(result)) > 32768:
                    return {"error": "Candidate metadata exceeds the response budget. Reduce limit or narrow the query.",
                            "candidates": [], "protected_targets": [], "project": None}
            pb.record_surfacing(vault, [c["path"] for c in delivered], session=session, state_root=state_root)
        return result


def decide_placement(
    *,
    title: str,
    source_role: str,
    candidates: List[Dict[str, Any]],
    project_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Unified deterministic placement decision shared by prepare_write, Gardener, Archive, and Live Capture.

    Derives verifiable confidence (`high` | `medium` | `low`) strictly from evidence signals:
    - `high`: explicit project/workspace binding, unique exact canonical match, verified `canonical_parent`,
      or unique leading title prefix matching a single active canonical project (ignoring external boards).
    - `low` (`requires_review=True`): body-only prefix mentions (e.g. a note about WhatsApp mentioning Pinlist
      as a task board) or competing/ambiguous candidates — NEVER auto-parented!
    """
    exact_writable = [
        c for c in candidates
        if c["can_update"] and any(
            r in ("exact_title_entity", "canonical_exact") for r in c["match_reasons"]
        )
    ]
    # H1: Prevent cross-project routing leak when explicit project context is given.
    if project_info and exact_writable:
        proj_path = project_info["path"]
        same_project_exact = []
        cross_project_exact = []
        unowned_exact = []
        for c in exact_writable:
            owners = set(c.get("owners") or ())
            if c["path"] == proj_path or proj_path in owners:
                same_project_exact.append(c)
            elif owners:
                cross_project_exact.append(c)
            else:
                unowned_exact.append(c)
        if len(same_project_exact) == 1:
            top = same_project_exact[0]
            return {
                "action": "update",
                "target_ref": top["ref"],
                "target_path": top["path"],
                "parent_ref": None,
                "parent_path": None,
                "confidence": "high",
                "requires_review": False,
                "reason": "exact_canonical_match",
            }
        if len(same_project_exact) > 1:
            return {
                "action": "review",
                "target_ref": None,
                "target_path": None,
                "parent_ref": None,
                "parent_path": None,
                "confidence": "low",
                "requires_review": True,
                "reason": "multiple_exact_candidates",
            }
        if cross_project_exact:
            bound = next((c for c in candidates if c["path"] == proj_path and c["can_be_parent"]), None)
            return {
                "action": "review",
                "target_ref": None,
                "target_path": None,
                "parent_ref": bound["ref"] if bound else None,
                "parent_path": bound["path"] if bound else proj_path,
                "conflicting_target": cross_project_exact[0]["path"],
                "confidence": "low",
                "requires_review": True,
                "reason": "cross_project_exact_title_conflict",
            }
        exact_writable = unowned_exact

    if len(exact_writable) == 1:
        top = exact_writable[0]
        if any(r in ("ambiguous_title_entity", "ambiguous_project_prefix_match") for r in top["match_reasons"]):
            return {
                "action": "review",
                "target_ref": None,
                "target_path": None,
                "parent_ref": None,
                "parent_path": None,
                "confidence": "low",
                "requires_review": True,
                "reason": "ambiguous_exact_candidate",
            }
        return {
            "action": "update",
            "target_ref": top["ref"],
            "target_path": top["path"],
            "parent_ref": None,
            "parent_path": None,
            "confidence": "high",
            "requires_review": False,
            "reason": "exact_canonical_match",
        }
    if len(exact_writable) > 1:
        return {
            "action": "review",
            "target_ref": None,
            "target_path": None,
            "parent_ref": None,
            "parent_path": None,
            "confidence": "low",
            "requires_review": True,
            "reason": "multiple_exact_candidates",
        }

    # 1. Explicit project hint or workspace binding
    if project_info:
        bound = next((c for c in candidates if c["path"] == project_info["path"] and c["can_be_parent"]), None)
        if bound is not None:
            return {
                "action": "create",
                "target_ref": None,
                "target_path": None,
                "parent_ref": bound["ref"],
                "parent_path": bound["path"],
                "confidence": "high",
                "requires_review": False,
                "reason": project_info.get("source") or "workspace_binding",
            }

    # 2. High-confidence canonical parent: verified canonical_parent OR unique title-leading project prefix!
    # Phase 5C: Guard against negative/comparative/rejection titles ("Atlas is not involved...", "Alternatives to Atlas")!
    strong_parents = [
        c for c in candidates
        if c["can_be_parent"] and any(
            r in ("canonical_parent", "title_project_prefix_match") for r in c["match_reasons"]
        )
    ]
    if strong_parents and _title_has_negative_or_comparative_framing(title):
        return {
            "action": "create",
            "target_ref": None,
            "target_path": None,
            "parent_ref": None,
            "parent_path": None,
            "suggested_review_parent": strong_parents[0]["path"],
            "confidence": "low",
            "requires_review": True,
            "reason": "negative_or_comparative_title_requires_review",
        }
    if len(strong_parents) == 1:
        top_p = strong_parents[0]
        sig = "canonical_parent" if "canonical_parent" in top_p["match_reasons"] else "unique_title_project_prefix"
        return {
            "action": "create",
            "target_ref": None,
            "target_path": None,
            "parent_ref": top_p["ref"],
            "parent_path": top_p["path"],
            "confidence": "high",
            "requires_review": False,
            "reason": sig,
        }
    if len(strong_parents) > 1:
        return {
            "action": "review",
            "target_ref": None,
            "target_path": None,
            "parent_ref": None,
            "parent_path": None,
            "confidence": "low",
            "requires_review": True,
            "reason": "competing_canonical_parents",
        }

    # 2b. Ambiguous project prefix / colliding acronym -> explicitly surface for human review!
    ambig_parents = [
        c for c in candidates
        if c["can_be_parent"] and "ambiguous_project_prefix_match" in c["match_reasons"]
    ]
    if ambig_parents:
        return {
            "action": "review",
            "target_ref": None,
            "target_path": None,
            "parent_ref": None,
            "parent_path": None,
            "confidence": "low",
            "requires_review": True,
            "reason": "ambiguous_project_prefix",
        }

    # 3. Body-only mentions (e.g. task-board reference) stay low-confidence and NEVER auto-parent!
    body_only = [
        c for c in candidates
        if c["can_be_parent"] and any(
            r in ("body_project_prefix_match", "entity_key_match", "body_related") for r in c["match_reasons"]
        )
    ]
    if body_only:
        return {
            "action": "create",
            "target_ref": None,
            "target_path": None,
            "parent_ref": None,
            "parent_path": None,
            "suggested_review_parent": body_only[0]["path"],
            "confidence": "low",
            "requires_review": True,
            "reason": "body_mention_requires_review",
        }

    if source_role == "troubleshooting":
        return {
            "action": "create",
            "target_ref": None,
            "target_path": None,
            "parent_ref": None,
            "parent_path": None,
            "confidence": "high",
            "requires_review": False,
            "reason": "standalone_troubleshooting_allowed",
        }
    return {
        "action": "create",
        "target_ref": None,
        "target_path": None,
        "parent_ref": None,
        "parent_path": None,
        "confidence": "low",
        "requires_review": False,
        "reason": "no_existing_canonical_home",
    }


def _recommend_placement(
    *,
    title: str,
    source_role: str,
    candidates: List[Dict[str, Any]],
    project_info: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    return decide_placement(
        title=title, source_role=source_role, candidates=candidates, project_info=project_info,
    )


def build_routing_evidence_pack(
    vault: Path,
    query_text: str,
    *,
    title: str = "",
    workspace: str = "",
    limit: int = 8,
    include_top_hubs: int = 12,
    eidx: Optional[Dict[str, Any]] = None,
    state_root: Optional[Path] = None,
    allow_candidate=None,
) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    """Build a compact retrieval-driven candidate evidence pack for LLM routing in maintenance & gardener."""
    vault = vault.expanduser().resolve()
    with _bound_vault(vault):
        idx = eidx if eidx is not None else vault_ops.build_entity_index(vault)
        prep = prepare_write(
            vault, query_text, title=title, workspace=workspace, limit=limit, eidx=idx, state_root=state_root, track_usage=False,
        )
        candidates: List[Dict[str, Any]] = list(prep["candidates"])
        seen_paths = {c["path"] for c in candidates}

        # Supplement with top canonical hubs (projects/areas/decisions/concepts) so broad sessions see active homes.
        by_path = idx.get("by_path", {})
        hub_rows: List[Tuple[int, str]] = []
        for rel, meta in by_path.items():
            if rel in seen_paths or meta.get("external_managed"):
                continue
            if knowledge_schema.effective_status(meta.get("status")) != "active":
                continue
            role = meta.get("role") or meta.get("type") or "note"
            if role not in knowledge_schema.CANONICAL_HOME_ROLES | {"decision", "preference"}:
                continue
            prio = int(meta.get("inbound", 0)) + (10 if role == "project" else 5 if role in ("area", "decision") else 0)
            hub_rows.append((prio, rel))
        hub_rows.sort(key=lambda row: (-row[0], row[1]))

        reader = vault_ops._VaultReadRoot(vault)
        for _, rel in hub_rows[:include_top_hubs]:
            card = _note_metadata_card(
                reader, rel, source_role="note", eidx=idx, match_reasons=["top_canonical_hub"], excerpt_chars=100,
            )
            if card is None or card["external_managed"]:
                continue
            candidates.append(card)
            seen_paths.add(rel)

        candidate_map: Dict[str, Dict[str, Any]] = {}
        lines: List[str] = []
        for i, card in enumerate(candidates, start=1):
            if allow_candidate is not None and not allow_candidate(card):
                continue
            cid = f"C{i}"
            card["ref"] = cid
            candidate_map[cid] = card
            sections = f" | sections: {', '.join(card['relevant_sections'][:4])}" if card.get("relevant_sections") else ""
            excerpt = f" | excerpt: {card['excerpt']}" if card.get("excerpt") else ""
            flags = []
            if card["can_be_parent"]:
                flags.append("parent-ok")
            if card["can_update"]:
                flags.append("update-ok")
            if card["stale"]:
                flags.append(f"status={card['status']}")
            flag_s = f" | [{', '.join(flags)}]" if flags else ""
            lines.append(f"{cid} | {card['title']} | role={card['role']}{flag_s}{sections}{excerpt}")

        for j, prot in enumerate(prep.get("protected_targets") or (), start=1):
            if allow_candidate is not None and not allow_candidate(prot):
                continue
            pid = f"X{j}"
            candidate_map[pid] = prot
            lines.append(
                f"{pid} | {prot['title']} | role={prot['role']} | [PROTECTED EXTERNAL-MANAGED: DO NOT update or set as parent]"
            )

        if not lines:
            return "", {}
        pack = (
            "\n\nVAULT CANONICAL NOTES — CANDIDATE EVIDENCE PACK (reference ONLY exact IDs like C1; NEVER invent paths or edit X* protected docs):\n"
            + "\n".join(lines)
        )
        return pack, candidate_map


def _norm_ref_id(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s or s.lower() in ("null", "none"):
        return ""
    return s.upper() if _CID_FULL_RE.fullmatch(s) else ""


def validate_routing_proposal(
    vault: Path,
    proposal: Dict[str, Any],
    candidate_map: Dict[str, Dict[str, Any]],
    source_text: str,
    *,
    source_rel: str = "",
    source_role: str = "note",
    require_evidence: bool = False,
    eidx: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Strictly validate an LLM routing/gardener proposal against schema, cycles, evidence, and protection rules."""
    errors: List[str] = []
    if not isinstance(proposal, dict):
        return {"ok": False, "errors": ["proposal_not_dict"], "resolved": {}}

    action = str(proposal.get("action") or "").strip().lower()
    if action not in ROUTING_ACTIONS:
        errors.append(f"invalid_action:{action}")
        return {"ok": False, "errors": errors, "resolved": {}}

    if action in ("noop", "review"):
        return {"ok": True, "errors": [], "resolved": {"action": action}}

    idx = eidx if eidx is not None else vault_ops.build_entity_index(vault)
    ext_paths = idx.get("external_managed_paths", frozenset())
    parent_graph: Dict[str, set] = {
        k: set(v) for k, v in (idx.get("parent_graph") or {}).items()
    }

    target_id = _norm_ref_id(proposal.get("target"))
    project_id = _norm_ref_id(proposal.get("project") or proposal.get("parent"))
    resolved_target: Optional[Dict[str, Any]] = None
    resolved_project: Optional[Dict[str, Any]] = None

    graph = idx["graph"]

    def validate_successor(cand, evidence):
        path = cand["path"]
        target_role = idx["note_roles"].get(path, cand.get("role", "note"))
        ok, reason = knowledge_schema.validate_relation(source_role, target_role, "supersedes",
                                                        target_external_managed=path in ext_paths)
        if not ok:
            errors.append(reason)
        if graph.statuses.get(path) != "active":
            errors.append("inactive_supersession_endpoint")
        elif source_rel:
            sdoc = graph.documents.get(source_rel)
            if graph.statuses.get(source_rel) != "active" or (sdoc is not None and not sdoc.supersession_eligible):
                errors.append("inactive_supersession_endpoint")
        else:
            src_fm_s = knowledge_schema.parse_frontmatter_scalars(source_text) if knowledge_schema is not None else {}
            if knowledge_schema is not None and knowledge_schema.effective_status(
                src_fm_s.get("status", ""), role=source_role, allow_in_flight=False
            ) != "active":
                errors.append("inactive_supersession_endpoint")
        if source_rel and knowledge_schema.would_create_parent_cycle(source_rel, path, graph.supersedes):
            errors.append("supersession_cycle_detected")
        if require_evidence and path in graph.documents:
            names = [PurePosixPath(path).stem, cand.get("title", ""), *graph.documents[path].aliases]
            quote = vault_ops._entity_key(evidence)
            if not any(vault_ops._entity_key(name) and f" {vault_ops._entity_key(name)} " in f" {quote} "
                       for name in names):
                errors.append("supersession_evidence_missing_target")

    if action in ("update", "supersede"):
        if not target_id or target_id not in candidate_map:
            errors.append(f"unknown_target_id:{proposal.get('target')}")
        else:
            cand = candidate_map[target_id]
            if cand.get("external_managed") or cand.get("path") in ext_paths:
                errors.append(f"protected_external_target:{cand.get('path')}")
            elif graph.statuses.get(cand["path"]) != "active" or not cand.get("can_update", True):
                errors.append(f"target_not_updatable:{cand.get('path')}")
            else:
                resolved_target = cand
                if action == "supersede":
                    validate_successor(cand, str(proposal.get("evidence") or ""))

    if project_id:
        if project_id not in candidate_map:
            errors.append(f"unknown_project_id:{proposal.get('project') or proposal.get('parent')}")
        else:
            pcand = candidate_map[project_id]
            t_ext = bool(pcand.get("external_managed") or pcand.get("path") in ext_paths)
            t_role = idx["note_roles"].get(pcand["path"], "note")
            if graph.incomplete_ancestry(pcand["path"]):
                errors.append("unresolved_parent_chain")
            if graph.statuses.get(pcand["path"]) != "active":
                errors.append("inactive_project")
            if knowledge_schema is not None:
                ok, reason = knowledge_schema.validate_relation(
                    source_role, t_role, "part_of", target_external_managed=t_ext,
                )
                if not ok:
                    errors.append(f"invalid_project:{reason}")
                elif source_rel and knowledge_schema.would_create_parent_cycle(source_rel, pcand["path"], parent_graph):
                    errors.append("parent_cycle_detected")
                else:
                    if source_rel:
                        parent_graph.setdefault(source_rel, set()).add(pcand["path"])
                    resolved_project = pcand
            elif t_ext:
                errors.append("invalid_project:external_managed")
            else:
                resolved_project = pcand

    _, source_body_only, _ = (
        knowledge_schema.split_frontmatter(source_text)
        if knowledge_schema is not None
        else vault_ops._split_frontmatter(source_text)
    )

    def _quote_relates_to_target(cand: Dict[str, Any], quote: str) -> bool:
        """M13: Confirm target entity tokens or unique verified acronyms appear in actual cleaned source body."""
        path = str(cand.get("path") or "")
        meta = idx.get("by_path", {}).get(path) or {}
        acronyms = tuple(meta.get("acronyms") or ())
        acro_set = set(acronyms)
        names = [
            vault_ops._PAREN_ACRONYM_RE.sub(" ", PurePosixPath(path).stem),
            vault_ops._PAREN_ACRONYM_RE.sub(" ", str(cand.get("title") or "")),
        ]
        # Only include non-acronym verified aliases in plain token matching; short/acronym aliases and
        # parenthesized acronyms `(MAP)` MUST pass the strict unique_keys + surface-case check below!
        for al in (meta.get("aliases") or ()):
            ak = vault_ops._entity_key(al)
            if ak and ak not in acro_set and not (" " not in ak and len(ak) <= 4 and ak.isalpha()):
                names.append(al)
        cleaned_body = vault_ops._clean_text_for_matching(source_body_only[:4000]).strip()
        q_toks = set(vault_ops._entity_key(quote).split())
        src_toks = set(vault_ops._entity_key(cleaned_body).split())
        generic = vault_ops._GENERIC_ENTITY_KEYS | vault_ops._STOPWORDS
        target_toks = {
            t for nm in names for t in vault_ops._entity_key(nm).split()
            if len(t) >= 2 and t not in generic and t not in acro_set and not t.isdigit()
        }
        if not target_toks and not acronyms:
            return True
        if (q_toks & target_toks) or (src_toks & target_toks):
            return True
        # Allow ONLY unique, verified acronyms actually present in the cleaned source body (preserving surface case,
        # so fabricated uppercase quotes, ambiguous acronyms, and frontmatter-only tags NEVER pass!).
        unique_keys = idx.get("unique_keys", {})
        if acronyms:
            raw_src = vault_ops._raw_surface_tokens(cleaned_body)
            exact_src = vault_ops._exact_entity_form(cleaned_body).split()
            same_ex = len(raw_src) == len(exact_src)
            upper_src = {
                vault_ops._entity_key(tok)
                for j, tok in enumerate(raw_src)
                if tok.isupper() and (not same_ex or exact_src[j] == vault_ops._entity_key(tok))
            }
            for ac in acronyms:
                ke = unique_keys.get(ac)
                if ke is None or ke.path != path or ke.cls != "strong":
                    continue
                if ke.require_upper:
                    if ac in upper_src:
                        return True
                elif ac in src_toks:
                    return True
        return False

    evidence_quote = str(proposal.get("evidence") or "").strip()
    if require_evidence:
        if knowledge_schema is None or not knowledge_schema.verify_evidence_quote(source_body_only, evidence_quote):
            errors.append("evidence_quote_not_found_in_source")
        elif resolved_project is not None and not _quote_relates_to_target(resolved_project, evidence_quote):
            errors.append("evidence_unrelated_to_project_target")
    elif evidence_quote and knowledge_schema is not None:
        if not knowledge_schema.verify_evidence_quote(source_body_only, evidence_quote):
            errors.append("evidence_quote_not_found_in_source")

    validated_relations: List[Dict[str, str]] = []
    raw_rels = proposal.get("relations")
    if raw_rels is not None:
        if not isinstance(raw_rels, list):
            errors.append("relations_not_list")
        else:
            for rel_item in raw_rels[:8]:
                if not isinstance(rel_item, dict):
                    errors.append("relation_item_not_dict")
                    continue
                verb = str(rel_item.get("verb") or "").strip().lower()
                rid = _norm_ref_id(rel_item.get("target"))
                if not rid or rid not in candidate_map:
                    errors.append(f"unknown_relation_target:{rel_item.get('target')}")
                    continue
                rcand = candidate_map[rid]
                t_ext = bool(rcand.get("external_managed") or rcand.get("path") in ext_paths)
                t_role = idx["note_roles"].get(rcand["path"], "note")
                if verb == "part_of" and graph.incomplete_ancestry(rcand["path"]):
                    errors.append("unresolved_parent_chain")
                if verb == "part_of" and graph.statuses.get(rcand["path"]) != "active":
                    errors.append("inactive_parent")
                if verb == "supersedes" and not (action == "supersede" and rid == target_id):
                    validate_successor(rcand, str(rel_item.get("evidence") or evidence_quote))
                if source_rel and vault_ops._link_key(rcand["path"]) == vault_ops._link_key(source_rel):
                    errors.append("self_relation_forbidden")
                    continue
                if knowledge_schema is not None:
                    ok, reason = knowledge_schema.validate_relation(
                        source_role, t_role, verb, target_external_managed=t_ext,
                    )
                    if not ok:
                        errors.append(f"invalid_relation:{reason}")
                        continue
                    if verb == "part_of" and source_rel and knowledge_schema.would_create_parent_cycle(
                        source_rel, rcand["path"], parent_graph
                    ):
                        errors.append("parent_cycle_detected")
                        continue
                    if verb == "part_of" and source_rel:
                        parent_graph.setdefault(source_rel, set()).add(rcand["path"])
                rel_ev = str(rel_item.get("evidence") or evidence_quote).strip()
                if require_evidence and knowledge_schema is not None:
                    if not knowledge_schema.verify_evidence_quote(source_body_only, rel_ev):
                        errors.append(f"relation_evidence_missing:{verb}->{rid}")
                        continue
                    if verb == "part_of" and not _quote_relates_to_target(rcand, rel_ev):
                        errors.append("evidence_unrelated_to_project_target")
                        continue
                validated_relations.append({
                    "verb": verb,
                    "target_id": rid,
                    "target_path": rcand["path"],
                    "link": rcand.get("link") or vault_ops.format_canonical_link(rcand["path"], stem_counts=idx["stem_counts"]),
                    "evidence": rel_ev,
                })

    if action == "link" and not resolved_project and not validated_relations:
        errors.append("link_action_has_no_valid_targets")

    return {
        "ok": not errors,
        "errors": errors,
        "resolved": {
            "action": action,
            "target": resolved_target,
            "project": resolved_project,
            "relations": validated_relations,
            "evidence": evidence_quote,
        },
    }
