"""Local consistency checks. No chats, model calls, writes or version inference from dates."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from pathlib import PurePosixPath
import re

from payload.mcp import knowledge_schema as schema, vault_ops as ops
from payload.scripts.review_queue import SENSITIVE


@dataclass(frozen=True)
class Finding:
    path: str
    kind: str
    line: int
    evidence: str
    source: str = ""
    old: str = ""
    replacement: str = ""
    also_check: tuple[int, ...] = ()


def private_note(text):
    fields, _, parsed = schema.split_frontmatter(text)
    if not parsed and text.lstrip("\ufeff").startswith("---"):
        return True
    return bool(re.search(
        r"(?im)^\s*['\"]?(?:private|sensitive)['\"]?\s*:\s*['\"]?(?:true|yes|on|1)\b"
        r"|^\s*['\"]?(?:visibility|privacy|tags?)['\"]?\s*:.*\b(?:private|confidential|sensitive)\b"
        r"|^\s*-\s*['\"]?(?:private|confidential|sensitive)['\"]?\s*$", "\n".join(fields)))


# Only complete standalone fields can produce a correction. Free prose remains evidence for a human.
_VERSION = r"[vV]?\d{1,5}\.\d{1,5}\.\d{1,5}"
_VALUE = rf"{_VERSION}|\d{{1,6}}(?:\.\d+)?(?: (?:ms|GB|MB|days|hours|minutes|gün|saat|dakika))?|" \
         r"(?:[01]\d|2[0-3]):[0-5]\d|enabled|disabled|on|off|true|false|açık|kapalı"
_FIELD = re.compile(
    rf"^(?:[-*] )?(?P<label>[\w .()/+-]{{2,72}}):\s+(?P<tick>\x60?)(?P<value>{_VALUE})(?P=tick)"
    r"\.?(?: \((?P<date>\d{4}-\d{2}-\d{2})\))?\.? *$", re.I)
_STATUS = re.compile(
    r"(?:^| )(?:installed version|published version|released version|current version|latest release|"
    r"kurulu sürüm|yayımlanan sürüm|yayınlanan sürüm|güncel sürüm|kurulu (?:güncel )?paket|"
    r"backup time|yedekleme saati|maintenance time|bakım saati|port|retention|saklama süresi|"
    r"notifications|bildirimler|timeout|zaman aşımı|daily limit|günlük limit)$", re.I)
_EXCLUDE = re.compile(
    r"\b(?:old|previous|former|history|archive|target|planned|candidate|example|draft|proposed|"
    r"eski|önceki|geçmiş|arşiv|hedef|planlanan|aday|örnek|taslak|önerilen)\b", re.I)
_CURRENT = re.compile(r"\b(?:latest|current|currently installed|installed version|kurulu|güncel)\b", re.I)
_UPDATES = {"updates", "güncellemeler", "guncellemeler", "änderungen", "aenderungen",
            "mises à jour", "mises a jour", "actualizaciones", "обновления", "更新履歴"}
_HISTORY = re.compile(r"\b(?:history|changelog|archive|examples?|geçmişi?|arşiv|örnekler|plan|roadmap|versions|sürümler|planned|proposed|old|eski|hedef|target|taslak|draft|template|şablon)\b", re.I)


def _version(value):
    return tuple(map(int, value.lstrip("vV").split(".")))


def _valid_day(value):
    try:
        day = date.fromisoformat(value or "")
        return day if day <= date.today() else None
    except ValueError:
        return None


def state_field(line):
    """Only explicit present-state labels, never narrative text or examples."""
    match = _FIELD.fullmatch(line)
    if (match and _STATUS.search(match["label"]) and not _EXCLUDE.search(match["label"])
            and not SENSITIVE.search(line)):
        return match
    return None


def inspect_text(rel, text, *, successor=None):
    """Compare same-scope labels to strictly dated Updates. Ambiguity forbids edits."""
    if not text or private_note(text) or getattr(text, "read_truncated", False):
        return []
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    _, body, _ = schema.split_frontmatter(norm)
    offset = norm.count("\n") - body.count("\n")
    fields, updates = defaultdict(list), defaultdict(list)
    sections = []
    update_count = 0
    fence = None
    comment = False
    flags = []
    current, latest, references = [], [], []
    for num, raw in enumerate(body.splitlines(), offset + 1):
        stripped = raw.strip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{%d,}" % len(fence), stripped):
                fence = None
            continue
        marked = "<!--" in raw
        if comment or marked:
            hidden = comment
            comment = raw.rfind("<!--") > raw.rfind("-->") if "-->" in raw else True
            if hidden or not successor or comment:
                continue
            # A literal comment marker may follow a visible version in prose.
            # Inspect only its prefix for hints, never as a field or heading.
            raw = raw.partition("<!--")[0].rstrip()
            stripped = raw.strip()
            if stripped.startswith(("#", "`", "~")):
                continue
        code = re.match(r"^(\x60{3,}|~{3,})", stripped)
        if code:
            fence = code[1]
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", raw)
        if heading:
            level = len(heading[1])
            sections = [(i, h) for i, h in sections if i < level]
            name = heading[2].strip().casefold()
            sections.append((level, name))
            if level == 2 and name in _UPDATES:
                update_count += 1
            continue
        if not stripped or raw.startswith((" ", "\t", ">", "|")) or len(raw) > 1200:
            continue
        in_updates = bool(sections and sections[-1][0] == 2 and sections[-1][1] in _UPDATES)
        historical = any(_HISTORY.search(h) or h in _UPDATES for _, h in sections)
        mixed = bool(sections and _CURRENT.search(sections[-1][1]))
        if successor and not in_updates and (not historical or mixed):
            # A local receipt path may follow a public version. Never read the path or export it.
            private = SENSITIVE.search(raw)
            hint = raw[:private.start()] if private else raw
            versions = re.findall(rf"(?<![\w.]){_VERSION}(?!\w|\.\d|[-+]\w)", hint)
            if versions and _version(versions[-1]) < successor[0]:
                if _CURRENT.search(hint) and not _EXCLUDE.search(raw):
                    if len(versions) == 1:
                        current.append((num, versions[0]))
                    elif len(versions) == 2 and re.search(r"\blatest\b", hint.split(versions[-1])[-1], re.I):
                        latest.append((num, versions[-1]))
                elif (sections and sections[-1][1] in {"for future agent", "for future agents", "summary", "özet"}
                      and re.search(r"\b(?:version history|sürüm geçmişi)\b", hint, re.I)):
                    references.append((num, versions[-1]))
        if marked:
            continue
        m = state_field(raw)
        if not m:
            continue
        label = m["label"].casefold()
        if in_updates:
            updates[label].append((num, m))
        elif not historical:
            fields[label].append((num, m))

    # A newer linked release is a prompt to review, never proof of installation.
    # Group references to the same version without flagging historical ranges alone.
    if successor:
        primary = current or latest
        if primary:
            number, old = primary[0]
            related = tuple(n for n, v in sorted(current + latest + references)
                            if n != number and _version(v) == _version(old))
            flags.append(Finding(rel, "linked", number, successor[1], successor[2], old=old, also_check=related))

    # Restrict correction to one physical line in a simple Markdown document.
    simple = (not fence and not comment and not re.search(r"[\x00-\x08\x0b-\x1f\u2028\u2029]", norm)
              and not re.search(r"(?m)^(?:[ \t]*<[^!]|:::|---[ \t]*$)", body))
    for label, old_rows in fields.items():
        rows = updates.get(label)
        if not rows:
            continue
        if len(old_rows) > 1:
            flags.append(Finding(rel, "ambiguous", old_rows[0][0], rows[-1][1][0], old=old_rows[0][1][0]))
            continue
        for number, old in old_rows:
            later = [(n, m) for n, m in rows if n > number]
            if not later:
                continue
            ordered = sorted(later, key=lambda pair: pair[1]["date"] or "")
            latest = ordered[-1][1]
            values = {m["value"].casefold() for _, m in later if m["date"] == latest["date"]}
            if values == {old["value"].casefold()}:
                continue
            when = _valid_day(latest["date"])
            prior = _valid_day(old["date"])
            if prior and when and prior > when:
                continue
            safe = (len(old_rows) == update_count == len(values) == 1 and when
                    and all(_valid_day(m["date"]) for _, m in later)
                    and prior and prior < when and len(later) == len(rows)
                    and simple and norm.count(old[0]) == 1)
            # Exact label, compatible value type and units. Do not mix candidate strings with releases.
            def category(value):
                if re.fullmatch(_VERSION, value):
                    return "version"
                if ":" in value:
                    return "clock"
                if value[0].isdigit():
                    return "number:" + value.partition(" ")[2].casefold()
                return "switch"
            safe = safe and all(category(old["value"]) == category(m["value"]) for _, m in later)
            replacement = ""
            if safe:
                replacement = old[0][:old.start("value")] + latest["value"] + old[0][old.end("value"):]
                if old["date"]:
                    replacement = replacement.replace("(" + old["date"] + ")", "(" + latest["date"] + ")")
            flags.append(Finding(rel, "field" if safe else "ambiguous", number, latest[0].strip(),
                                 old=old[0], replacement=replacement))
    return flags


def _read(vault, rel):
    path = ops._resolve_in_vault(vault, rel)
    return ops._read_safe(path) if path else None


def capture_home_hint(vault, index, rel, text):
    """A local review candidate only. A mention must never grant project ownership."""
    graph = index["graph"]
    if (not ops._is_live_capture_path(rel) or graph.statuses.get(rel) != "captured"
            or index.get("partial") or graph.owners.get(rel) or rel in index["external_managed_paths"]
            or not text or getattr(text, "read_truncated", False) or private_note(text)):
        return None
    from payload.mcp import live_capture
    fields, body, valid = schema.split_frontmatter(text)
    fm = schema.parse_frontmatter_scalars(text)
    related = fm.get("related", "")
    tags = {value for _, value in schema.frontmatter_values(fields, {"tags"})}
    if (not valid or fm.get("origin") != "live-capture" or fm.get("source") != live_capture.SOURCE
            or any(schema.frontmatter_values(fields, {"project", "parent", "supersedes"}))
            or not live_capture._SINGLE_LINK_VALUE_RE.fullmatch(related)
            or not (fm.get("type") == "decision" or
                    (fm.get("type") == "note" and "project-fact" in tags))):
        return None
    sentence = body.strip().splitlines()[-1] if body.strip() else ""
    if (not sentence or len(sentence) > 512 or SENSITIVE.search(sentence)
            or body.strip() != ops._prepare_note_content(sentence).strip()
            or sha256(live_capture._identity(sentence).encode()).hexdigest() != fm.get("capture-digest")):
        return None
    paths = graph.resolve(related[2:-2], rel)
    if len(paths) != 1:
        return None
    target = next(iter(paths))
    if (index["note_roles"].get(target) != "project" or graph.statuses.get(target) != "active"
            or target in index["external_managed_paths"] or schema.is_inbox_path(target)
            or graph.incomplete_ancestry(target)):
        return None
    # Require independent agreement between a single stored link and a strong
    # leading name. Do not shorten "Atlas Pro" to "Atlas" or accept an alias collision.
    tokens = ops._entity_key(sentence).split()
    for n in range(min(len(tokens), index["max_ngram"]), 0, -1):
        key = " ".join(tokens[:n])
        if key not in index["key_to_paths"]:
            continue
        entry = index["unique_keys"].get(key)
        if not entry or entry.cls != "strong" or entry.path != target:
            return None
        if entry.require_upper and not sentence.split()[0].isupper():
            return None
        original = _read(vault, target)
        if original and not getattr(original, "read_truncated", False) and not private_note(original):
            return target, sentence[:160]
        break
    return None


def capture_home_candidates(vault, index):
    for rel, status in index["graph"].statuses.items():
        if status == "captured" and ops._is_live_capture_path(rel):
            text = _read(vault, rel)
            hint = capture_home_hint(vault, index, rel, text)
            if hint:
                yield rel, text, *hint


def scan(vault, index=None):
    """Index a vault locally. Do not assume similar names imply ownership."""
    idx = index if index is not None else ops.build_entity_index(vault)
    graph = idx["graph"]
    linked = {}
    candidates = []
    for rel, doc in graph.documents.items():
        if (graph.statuses.get(rel) != "active" or doc.external or doc.role in schema.PROTECTED_EXTERNAL_ROLES
                or ops._is_graph_hub(rel) or ops._is_bookkeeping_surface(rel) or ops._is_live_capture_path(rel)
                or rel.casefold().startswith("inbox/review/")):
            continue
        candidates.append(rel)
        parents = graph.owners.get(rel, ())
        name = PurePosixPath(rel).stem
        versions = re.findall(rf"(?<![\w.]){_VERSION}(?![\w.]|-\w)", name)
        if len(parents) == 1 and doc.role == "project" and len(versions) == 1 and not _EXCLUDE.search(name):
            parent = next(iter(parents))
            title = (idx["by_path"].get(parent) or {}).get("title") or PurePosixPath(parent).stem
            common = set(ops._query_terms(title)) & set(ops._query_terms(name))
            if not any(len(t) >= 4 and not t.isnumeric() for t in common):
                continue
            source = _read(vault, rel)
            if source and not private_note(source) and not getattr(source, "read_truncated", False):
                linked[parent] = max(linked.get(parent, ()), (_version(versions[0]), versions[0], rel))
    findings = []
    for rel in sorted(candidates):
        text = _read(vault, rel)
        findings.extend(inspect_text(rel, text, successor=linked.get(rel)))
    return findings


def repairs(rel, text):
    """Only unambiguous local field replacements may enter a Gardener diff."""
    rows = [row for row in inspect_text(rel, text) if row.replacement]
    return rows if len(rows) == 1 else []


def field_subject(field):
    status = _STATUS.search(field["label"])
    return field["label"][:status.start()].strip() if status else ""


def automatic_refresh(rel, text, heading, facts, observations, *, index=None):
    """Reuse Gardener's strict diff on the projected update. Keep weaker matches review-only."""
    fields = [f for f in facts if state_field(f)]
    if (len(fields) != 1 or fields[0] not in observations or heading.casefold() not in _UPDATES
            or private_note(text)):
        return None
    fact = fields[0]
    field = state_field(fact)
    subject = field_subject(field)
    title = schema.parse_frontmatter_scalars(text).get("title") or PurePosixPath(rel).stem
    names = [title, *ops._frontmatter_aliases(text)]
    # Neither a bare 'installed version' nor a partial product name identifies its owner.
    if not any(len(name.strip()) >= 3 and subject.casefold() == name.strip().casefold() for name in names):
        return None
    if (not index or index.get("partial") or index["graph"].statuses.get(rel) != "active"
            or index["graph"].names.get(schema._link_key(subject), frozenset()) - {rel}
            or index["key_to_paths"].get(ops._entity_key(subject)) != {rel}):
        return None
    _, body, _ = ops._split_frontmatter(text)
    if "%%" in body:
        return None
    merge = ops._merge_section_append(body, heading, "- " + fact)
    if merge.get("error") or merge.get("action") == "noop":
        return None
    rows = inspect_text(rel, merge["body"])
    if len(rows) != 1 or not rows[0].replacement or rows[0].evidence != "- " + fact:
        return None
    # Only top-level fields and known summary sections. An identical label under
    # Staging, another project, a nested example or an HTML comment is not global.
    prefix = merge["body"].splitlines()[:rows[0].line - 1]
    sections = []
    for _, line in schema.markdown_lines(prefix):
        if "<!--" in line or "-->" in line:
            return None
        match = re.match(r"^(#{1,6})\s+(.+)$", line)
        if match:
            level = len(match[1])
            sections = [(n, h) for n, h in sections if n < level]
            sections.append((level, match[2].strip().casefold()))
        elif re.fullmatch(r"[-=]{3,}", line.strip()):
            return None
    allowed = {"for future agent", "for future agents", "summary", "özet", "current status",
               "güncel durum", title.casefold(), subject.casefold()}
    if any(name not in allowed for _, name in sections):
        return None
    return rows[0]
