"""Vault operations for the Obsidian Second Brain MCP server.

Pure stdlib, no MCP dependency, so the logic is unit-testable on its own. The
MCP wiring in `server.py` is a thin layer over these functions.

Every write follows the AI-first rule (references/ai-first-rules.md): frontmatter
with type/date/tags/ai-first, a `## For future agent` preamble, and a
`source: mcp` marker so notes added through the connector are distinguishable.
"""

from __future__ import annotations

import atexit
import codecs
import hashlib
import http.client
import ipaddress
import json
import math
import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import unicodedata
import urllib.request
from urllib.parse import urlsplit
from collections import Counter, OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from datetime import datetime
import difflib
from itertools import chain, zip_longest
from pathlib import Path, PurePosixPath
from threading import Lock
from types import MappingProxyType
import importlib.util as _history_importlib

try:
    import sqlite3
except ImportError:  # Bundled Python builds can omit SQLite entirely.
    sqlite3 = None

# Also supports verify.py's file-based import without changing sys.path.
_history_spec = _history_importlib.spec_from_file_location(
    "obsidian_write_history", Path(__file__).with_name("write_history.py"))
_write_history = _history_importlib.module_from_spec(_history_spec)
_history_spec.loader.exec_module(_write_history)
_embed_client_path = Path(__file__).with_name("embedding_client.py")
if _embed_client_path.is_file():
    _embed_client_spec = _history_importlib.spec_from_file_location(
        "obsidian_embedding_client", _embed_client_path)
    _embedding_client = _history_importlib.module_from_spec(_embed_client_spec)
    _embed_client_spec.loader.exec_module(_embedding_client)
else:
    _embedding_client = None
_search_engine_path = Path(__file__).with_name("search_engine.py")
if _search_engine_path.is_file():
    try:
        _search_engine_spec = _history_importlib.spec_from_file_location(
            "obsidian_search_engine", _search_engine_path)
        _search_engine = _history_importlib.module_from_spec(_search_engine_spec)
        sys.modules["obsidian_search_engine"] = _search_engine
        _search_engine_spec.loader.exec_module(_search_engine)
    except Exception:
        sys.modules.pop("obsidian_search_engine", None)
        _search_engine = None
else:
    _search_engine = None
# Graph validation and external protection are required, including in file-based installs.
if __package__:
    from . import knowledge_schema as _knowledge_schema
else:
    _ks_spec = _history_importlib.spec_from_file_location("knowledge_schema", Path(__file__).with_name("knowledge_schema.py"))
    _knowledge_schema = _history_importlib.module_from_spec(_ks_spec)
    sys.modules["knowledge_schema"] = _knowledge_schema
    _ks_spec.loader.exec_module(_knowledge_schema)
from typing import Any, Dict, List, NamedTuple, Optional

_VAULT_ENV = "OBSIDIAN_VAULT_PATH"

# Notes added via the connector land here, separate from hand-authored notes.
_NOTES_DIR = "Inbox"

# Never scanned during search (config, vcs, immutable sources, exports). `.claude`
# is a vault-local agent config dir (CLAUDE.md, commands, settings) - its markdown
# is not vault content and would inflate every result (see issue #80).
# Canonical skip set for the WHOLE search stack: semantic_search.py imports it
# and retrieval_eval.py consults it, so lexical scan, semantic index, and eval
# all search the same universe (stress-test fix 10/24).
# Mirrors scripts/vault_scan.BASE_EXCLUDE_DIRS. Kept as a literal because this
# module ships standalone in the MCP server and must not import from scripts/.
# tests/test_exclude_policy.py pins the two together so they cannot drift again.
_SKIP_DIRS = {".obsidian", ".git", ".trash", "_trash", ".claude", "_export",
              "templates", "node_modules", ".agents", ".codex", ".gemini",
              ".opencode", "__pycache__"}

# Directories no write tool may touch. `raw/` holds original sources the skill
# treats as immutable, and `templates` needs to match the conventional capital-T
# `Templates/` a bootstrapped vault actually creates - the old guard compared a
# lowercase set against un-lowercased path parts, so it never matched.
_PROTECTED_WRITE_DIRS = _SKIP_DIRS | {"raw"}

# Operational logs and immutable raw sources are rarely the *answer* to a query:
# they are long and term-dense, so without a penalty they dominate term-frequency
# ranking and bury short canonical notes (measured: 0% recall@10 before this - see
# scripts/eval/retrieval_eval.py). De-weight them so they stay findable but cannot
# outrank a real wiki note on equal terms.
# Common function words carry no retrieval signal but recur thousands of times in
# long notes, so without filtering they let any long note outscore the right one on
# "the/what/status" alone (measured: a query like "what is the status of X" returned
# 10 meeting notes, none the target). Drop them from query terms before scoring.
# Synonyms bridge vocabulary differences between queries and notes.
# Down-weight expansion terms to keep direct matches ahead.
_SYNONYMS = {
    "ampul": ["lamba", "ışık", "aydınlatma"], "lamba": ["ampul", "ışık"],
    "ışık": ["ampul", "lamba", "aydınlatma"], "aydınlatma": ["ışık", "ampul"],
    "araba": ["otomobil", "araç", "motorlu"], "otomobil": ["araba", "araç"],
    "araç": ["araba", "otomobil"], "motor": ["motorlu", "araba"],
    "mülakat": ["görüşme", "interview"],
    "doktor": ["hekim"], "hekim": ["doktor"],
    "ilaç": ["tedavi", "reçete"], "hastane": ["klinik", "sağlık"],
    "para": ["bütçe", "finans", "tasarruf"], "bütçe": ["para", "harcama", "finans"],
    "finans": ["para", "bütçe", "yatırım"], "yatırım": ["finans", "borsa"],
    "yedek": ["backup", "arşiv", "kopya"], "backup": ["yedek", "arşiv"],
    "hata": ["error", "bug", "arıza"], "arıza": ["hata", "bozuk"],
    "toplantı": ["meeting", "görüşme"], "görüşme": ["toplantı", "mülakat"],
    "telefon": ["cep", "mobil"], "bilgisayar": ["dizüstü"],
"kahve": ["espresso"],
    "bisiklet": ["vites", "pedal"], "fotoğraf": ["lens", "kamera"],
    "müzik": ["gitar", "şarkı"], "bahçe": ["bitki", "sulama"],
"yemek": ["tarif", "mutfak"],
    "spor": ["antrenman", "egzersiz"], "proje": ["plan", "görev"],
    "sunucu": ["server", "servis"], "şifre": ["parola", "password"],
    "güvenlik": ["security", "koruma"], "takvim": ["randevu", "plan"],
    "veri": ["data", "veritabanı"], "sorgu": ["query", "sql"],
    "öğrenme": ["eğitim", "çalışma"], "hafıza": ["bellek", "hatırlama"],
}

_STOPWORDS = frozenset(
    "the a an and or but of to for in on at by with from as is are was were be been "
    "being do does did doing have has had this that these those it its their there here "
    "what when where who whom which why how whose will would can could should might "
    "i you he she we they me him her us them my your his our about into over under than "
    "then so if not no yes all any some more most other into out up down off again "
    # Turkish stopwords after _query_terms applies _fold.
    "ve ile icin olan nasil gibi kadar sonra once veya ama cok daha bir bu su ne ki ya en "
    "her sey zaman kendi olarak var yok ise ancak fakat burada".split()
)

# CJK ideographs and kana/hangul are all Python `\w`, so `\W+` never splits a
# Chinese/Japanese/Korean phrase and the English `len > 2` noise filter then
# discards the result - a 2-char CJK word is a full word, not noise (issue #159).
# Match CJK runs explicitly so they can be indexed as overlapping character
# bigrams (unigram when the run is a single char) instead of being dropped.
_CJK_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\uff66-\uff9d]+"
)


def _build_fold_map() -> Dict[int, Optional[str]]:
    table: Dict[int, Optional[str]] = {c: None for c in range(0x0300, 0x0370)}
    for cp in range(0x00C0, 0x0250):
        ch = chr(cp)
        base = "".join(
            c for c in unicodedata.normalize("NFD", ch)
            if unicodedata.category(c) != "Mn"
        )
        if base and base != ch:
            table[cp] = base.lower()
    table.update({
        ord("İ"): "i", ord("I"): "i", ord("ı"): "i",
        ord("Ş"): "s", ord("ş"): "s",
        ord("Ğ"): "g", ord("ğ"): "g",
        ord("Ü"): "u", ord("ü"): "u",
        ord("Ö"): "o", ord("ö"): "o",
        ord("Ç"): "c", ord("ç"): "c",
    })
    return table


_FOLD_MAP = _build_fold_map()
_TR_LOWER_MAP = str.maketrans({"İ": "i", "I": "ı", "\u0307": None})
_ASCII_LOWER_MAP = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)


def _fold(s: str) -> str:
    """Fold Turkish and Latin diacritics to lowercase ASCII for search."""
    return s.translate(_FOLD_MAP).lower()


_TR_SUFFIXES = tuple(sorted({
    # Try combined plural, possessive, and case suffixes first.
    "larinda", "lerinde", "larindan", "lerinden", "sindan", "sinden",
    "larin", "lerin", "sinde", "sinda", "sini", "sine", "sina", "sinden",
    "lari", "leri", "lar", "ler", "nin", "nun", "nda", "nde", "ndan", "nden",
    "dan", "den", "tan", "ten", "da", "de", "ta", "te",
    "ya", "ye", "yi", "yu", "na", "ne", "miz", "muz", "niz", "nuz",
    "si", "su", "im", "um", "in", "un", "la", "le", "ki", "a", "e", "i", "u",
}, key=len, reverse=True))

_SOFTEN = {"b": "p", "d": "t", "g": "k", "ğ": "g"}


_SYN_FOLDED_CACHE: Optional[Dict[str, tuple]] = None


def _syn_lookup(term: str) -> tuple:
    """Return synonyms indexed by folded search terms."""
    global _SYN_FOLDED_CACHE
    if _SYN_FOLDED_CACHE is None:
        _SYN_FOLDED_CACHE = {
            _fold(k): tuple(_fold(x) for x in v) for k, v in _SYNONYMS.items()
        }
    return _SYN_FOLDED_CACHE.get(term, ())


@lru_cache(maxsize=32768)
def _tr_stems(word: str, depth: int = 3) -> frozenset:
    """Return immutable candidate stems after up to three suffix passes.

    Preserve at least four letters and cache repeated requests for the same term."""
    out = {word}
    frontier = {word}
    for _ in range(depth):
        nxt = set()
        for w in frontier:
            for suf in _TR_SUFFIXES:
                if w.endswith(suf) and len(w) - len(suf) >= 4:
                    cand = w[: -len(suf)]
                    if cand not in out:
                        out.add(cand)
                        nxt.add(cand)
        frontier = nxt
        if not frontier:
            break
    return frozenset(out)


def _tr_stem(word: str) -> str:
    """Approximate a Turkish stem using up to two suffix passes.

    Preserve short roots and keep at least four letters."""
    w = word
    for _ in range(2):
        for suf in _TR_SUFFIXES:
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        else:
            break
    return w


@lru_cache(maxsize=32768)
def _stems_equal(a: str, b: str, depth: int = 3) -> bool:
    if a == b:
        return True
    sa, sb = _tr_stems(a, depth), _tr_stems(b, depth)
    # Accept a four-letter shared stem only when it is one of the original words.
    if any(len(c) >= 5 or c == a or c == b for c in (sa & sb)):
        return True
    # Handle common Turkish consonant softening before a suffix.
    for x in sa:
        for y in sb:
            if x == y:
                continue          # The earlier rule already rejected this shared stem.
            if len(x) >= 4 and len(y) >= 4 and x[:-1] == y[:-1]:
                if _SOFTEN.get(x[-1], x[-1]) == _SOFTEN.get(y[-1], y[-1]):
                    return True
    return False


def _match_kind(haystack: str, term: str) -> str:
    """Classify a term match as a whole word, prefix, stem or no match."""
    if not term:
        return "none"
    start = 0
    best = "none"
    while True:
        i = haystack.find(term, start)
        if i < 0:
            break
        if i == 0 or not haystack[i - 1].isalnum():
            end = i + len(term)
            nxt = haystack[end:end + 1]
            if not nxt or not (nxt.isalnum() or nxt == "_"):
                return "exact"          # whole-word match
            best = "prefix"             # Keep looking for a whole-word match.
        start = i + 1
    return best if best != "none" else "stem"


def _exact_hit(haystack: str, term: str) -> bool:
    """Check for a whole-word match, including the trailing boundary."""
    return _match_kind(haystack, term) == "exact"


def _unique_tokens(text: str) -> tuple:
    """Return each word once, in first appearance order."""
    return tuple(dict.fromkeys(re.findall(r"[^\W_]+", text)))


_WORD_REMAINDER = re.compile(r"[^\W_]*")


def _count_term(haystack: str, term: str, tokenize=_unique_tokens) -> int:
    """Count a folded term only at word starts (Turkish suffixes still match).

    A match must begin a word. Terms under four characters must match
    a whole word.
    """
    if not term:
        return 0
    term_length = len(term)
    n = 0
    start = 0
    while True:
        i = haystack.find(term, start)
        if i < 0:
            break
        if i == 0 or not haystack[i - 1].isalnum():
            # Require stem equality for short terms to avoid unrelated prefix matches.
            if term_length >= 6:
                n += 1
            else:
                end = i + term_length
                rest = _WORD_REMAINDER.match(haystack, end).group(0)
                # Limit short-term matching to one suffix rule to avoid spurious compounds.
                if _stems_equal(term, term + rest, depth=1):
                    n += 1
        start = i + 1
    if n:
        return n
    # Try Turkish inflection matches when direct matches are absent.
    # Suffix stripping retains at least four characters and softening can only
    # change the last one. English plurals also retain the first three.
    if term_length >= 3 and term[:3] in haystack:
        depth = 1 if term_length < 6 else 3
        plural_s, plural_es = term + "s", term + "es"
        for tok in tokenize(haystack):
            if tok == plural_s or tok == plural_es:
                return 1
            if term_length >= 4 and _stems_equal(tok, term, depth=depth):
                return 1
    return n


def _tr_lower(s: str) -> str:
    """Case-fold with Turkish dotted/dotless-I rules while keeping diacritics."""
    return (
        unicodedata.normalize("NFC", s)
        .replace("I\u0307", "i")
        .replace("i\u0307", "i")
        .translate(_TR_LOWER_MAP)
        .lower()
    )


# Keep compound identifiers intact alongside the ordinary word search.
_IDENTIFIER_RE = re.compile(r"(?<![\w-])[a-z][a-z0-9]{0,15}-[0-9]{1,12}(?![\w-])")


def _query_terms(query: str, *, drop_stopwords: bool = True) -> List[str]:
    """Split a query into search terms, CJK-aware and Turkish/diacritic-folded.

    Latin/ASCII tokens keep the English rule (len > 2, minus stopwords) - two
    letters there is noise. CJK runs are indexed as overlapping character bigrams
    (`知識管理` -> 知識, 識管, 管理), with a lone character kept as a unigram, so a
    2-char word like 系統 survives and a reordered phrase still overlaps. Order is
    preserved and duplicates removed so scoring is stable."""
    q = _fold(query)
    terms: List[str] = []
    for run in _CJK_RE.findall(q):
        if len(run) == 1:
            terms.append(run)
        else:
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    non_cjk = _CJK_RE.sub(" ", q)
    for t in re.split(r"[\W_]+", non_cjk):
        if not t:
            continue
        if len(t) > 2:
            if not drop_stopwords or t not in _STOPWORDS:
                terms.append(t)
        elif len(t) == 2 and (not drop_stopwords or (_search_engine is not None and t not in _search_engine.SHORT_NOISE)):
            terms.append(t)
        elif len(t) == 1 and t.isdigit():
            terms.append(t)
    seen: set = set()
    out: List[str] = []
    for t in terms:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out

_SEARCH_DEWEIGHT_PREFIXES = ("raw/",)
_SEARCH_DEWEIGHT_FILES = {"log.md"}
# Tunable so retrieval changes can be A/B-measured (set to 1.0 to disable the penalty).
_SEARCH_DEWEIGHT_FACTOR = float(os.environ.get("OBSIDIAN_SEARCH_DEWEIGHT") or "0.15")
# Type-aware volume (stress-test fix 13/24): term-dense operational logs took #1
# on 7 of 12 audit queries, burying canonical notes. Log-ish notes fade to 0.5 -
# a moderator, not a mute: they lose ties against canon but still win when they
# are genuinely the best match. Entity dossiers (person, company, tool) get a
# modest boost (#302).
_SEARCH_LOG_WEIGHT = float(os.environ.get("OBSIDIAN_SEARCH_LOG_WEIGHT") or "0.5")
_SEARCH_ENTITY_BOOST = float(os.environ.get("OBSIDIAN_SEARCH_ENTITY_BOOST") or "1.5")
_LOG_TYPES = {"log", "dev-log", "daily", "worklog"}
_ENTITY_TYPES = {"person", "company", "tool", "entity"}
_LOG_FOLDERS = {"logs", "daily", "dev logs"}
# Freshness (stress-test fix 15/24): a "what is CURRENT" query ranked a
# superseded/declined note above the one that still holds. Two levers, lexical arm only (the
# semantic arm rejected additive nudges by measurement in fix 13):
# - a recency band: old notes lose near-ties, gently always, strongly when the
#   query itself asks about the present (current/now/still/today/latest)
# - a status fade: notes whose OWN metadata says they no longer hold
#   (superseded/declined/archived/parked/on-hold...) step back
# Demote notes with equivalent inactive statuses in Turkish.
_STALE_STATUSES = _knowledge_schema.INACTIVE_STATUSES
# The supersedes REVERSE edge (fork-insights round 2, the local-first memory
# fork): when ADR A declares `supersedes: "[[B]]"`, B should fade even if B's
# own status was never updated - the exact "vault forgot to update the old
# note" failure the freshness policy warns about.
_SUPERSEDES_RE = re.compile(r"""(?mi)^(?:['"]?supersedes['"]?\s*:|\s*[-*+]\s+supersedes\s+\[\[)""")
_DATE_RE_FM = re.compile(r"(?m)^(?:updated|date):\s*['\"]?(\d{4})-(\d{2})-(\d{2})")
_UNCONFIRMED_STATUSES = _knowledge_schema.UNCONFIRMED_STATUSES
_CURRENT_INTENT = {"current", "currently", "now", "today", "still", "latest", "actual",
                   "şimdi", "simdi", "güncel", "guncel", "hâlâ", "halen", "hala",
                   "bugün", "bugun", "artık", "artik"}
_STATUS_FADE = float(os.environ.get("OBSIDIAN_SEARCH_STATUS_FADE") or "0.6")


def _search_frontmatter(text: str) -> str:
    """Read only a delimited frontmatter header, never quoted note content."""
    if not text.startswith("---\n"):
        return ""
    end = re.search(r"(?m)^---[ \t]*(?:\n|$)", text[4:4000])
    return text[4:4 + end.start()] if end else ""


def _note_age_days(frontmatter: str, md: Path) -> float:
    """Days since the note last held true: updated: > date: > file mtime."""
    dates = _DATE_RE_FM.findall(frontmatter)
    if dates:
        y, mo, d = max(dates)
        try:
            then = datetime(int(y), int(mo), int(d))
            return max(0.0, (datetime.now() - then).days)
        except ValueError:
            pass
    try:
        return max(0.0, (datetime.now().timestamp() - md.stat().st_mtime) / 86400)
    except OSError:
        return 0.0


def _frontmatter_dates(frontmatter: str) -> Dict[str, str]:
    """Extract `date` and `updated` scalar values from YAML frontmatter when present."""
    out: Dict[str, str] = {}
    for line in frontmatter.splitlines():
        m = re.match(r"^(date|updated):\s*(.+?)\s*$", line, re.I)
        if m:
            key = m.group(1).lower()
            val = m.group(2).strip().strip("'\"")
            if val:
                out[key] = val
    return out


def _freshness_rerank(results, reader: _VaultReadRoot, current_intent: bool, sources):
    """Rerank live candidates using their own frontmatter and unambiguous links."""
    vault = reader.root
    if vault is None:
        return []
    readable = []
    has_supersession = any("supersedes" in entry.low for entry in sources.values())
    for r in results:
        path = vault / r["path"]
        try:
            info = path.lstat()
            if _linked(info) or not stat.S_ISREG(info.st_mode):
                continue
            entry = _scan_entry(_NoteFile(path, r["path"], info), reader, verify_bytes=True)
        except OSError:
            continue
        scored_entry = sources[r["path"]]
        if entry is None or entry.fingerprint != scored_entry.fingerprint:
            continue
        if entry.fingerprint is None and entry.text != scored_entry.text:
            continue
        readable.append((r, entry))

    superseded_by = {}
    if has_supersession:
        try:
            policy = _protection_policy(vault)
        except ValueError:
            # A broken private policy must not hide a search result.
            pass
        else:
            graph = _knowledge_schema.DocumentGraph({
                rel: _knowledge_schema.document(rel, entry.text, policy) for rel, entry in sources.items()
            })
            superseded_by = graph.superseded_by

    rescored = []
    for i, (r, entry) in enumerate(readable):
        for k, v in _frontmatter_dates(entry.frontmatter).items():
            r[k] = v
        weight = 1.0
        successor = superseded_by.get(r["path"])
        if entry.status:
            r["status"] = entry.status
        if successor:
            r["superseded_by"] = successor
        if successor or _fold(entry.status) in _STALE_STATUSES:
            weight *= _STATUS_FADE
        if current_intent:
            weight *= _freshness_weight(entry.age_days, True)
        rescored.append((weight / (_RRF_K + i), r, entry))
    rescored.sort(key=lambda t: t[0], reverse=True)
    return [(r, entry) for _, r, entry in rescored]


def _freshness_weight(age_days: float, current_intent: bool) -> float:
    """Multiplicative band on lexical scores. Default band [0.92, 1.0] only
    breaks near-ties (evergreen notes unharmed); current-intent queries widen
    it to [0.6, 1.0] with a ~90-day half-life - the question said "now"."""
    if current_intent:
        return 0.6 + 0.4 * math.exp(-age_days / 130.0)
    return 0.92 + 0.08 * math.exp(-age_days / 270.0)
_TYPE_RE = re.compile(r"(?m)^type:\s*[\"\']?([A-Za-z0-9_-]+)")


def _type_weight(rel: str, text: str) -> float:
    """Volume knob for a note based on its declared type (folder as fallback)."""
    m = _TYPE_RE.search(text[:400])
    ntype = m.group(1).lower() if m else ""
    if ntype in _ENTITY_TYPES:
        return _SEARCH_ENTITY_BOOST
    if ntype in _LOG_TYPES:
        return _SEARCH_LOG_WEIGHT
    if not ntype and any(part.lower() in _LOG_FOLDERS for part in rel.split("/")[:-1]):
        return _SEARCH_LOG_WEIGHT
    return 1.0

# BM25-style sublinear-TF + length normalization. Env-toggle for A/B (0 = old raw counts).
_SEARCH_LENGTH_NORM = os.environ.get("OBSIDIAN_SEARCH_LENGTHNORM", "1") != "0"

# Optional semantic (meaning-based) layer. Activates ONLY when a local embedding
# index exists at the vault root AND a local Ollama model is reachable - so it is
# opt-in by setup (build the index with scripts/eval/semantic_search.py --build).
# When present, query results are the Reciprocal-Rank-Fusion of lexical + semantic
# (measured best all-rounder). Any failure (no index, Ollama down, bad response)
# silently falls back to pure lexical, so search never breaks or hangs.
_SEMANTIC_INDEX_FILE = ".obsidian-semantic-index.json"
_SUPPLEMENTAL_INDEX_FILE = ".obsidian-supplemental-index.json"
_SUPPLEMENTAL_INDEX_LIMIT = 64 * 1024 * 1024
_SUPPLEMENTAL_MIN_RESULTS = 10
_OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
_EMBED_MODEL = os.environ.get("OBSIDIAN_EMBED_MODEL", "bge-m3")
# Backend mirrors scripts/eval/semantic_search.py: "ollama" (default, local) or
# "openai" (any OpenAI-compatible /v1/embeddings - other local runtimes or a cloud API).
_EMBED_BACKEND = os.environ.get("OBSIDIAN_EMBED_BACKEND", "ollama").lower()
_EMBED_URL = os.environ.get("OBSIDIAN_EMBED_URL", _OLLAMA_URL).rstrip("/")
_EMBED_KEY = os.environ.get("OBSIDIAN_EMBED_KEY", "")
_SEMANTIC_ENABLED = os.environ.get("OBSIDIAN_SEARCH_SEMANTIC", "1") != "0"
_RRF_K = 60
_FUSE_DEPTH = 25  # how many from each ranking feed the fusion
_RELEVANCE_HEAD = 5  # larger result sets leave room for complementary matches
_RELEVANCE_POOL = 10  # a five-result search uses the same ranking as a wider search
# Semantic votes count more than lexical ones in the fusion. Measured on the
# straightened ruler (fix 11/24): flat 1:1 fusion let noisy term-dense log
# notes demote answers pure semantic had ranked #1 (paraphrase recall@1
# 8% fused vs 50% semantic on the audit cases). Re-tuned per model on the
# measured sweep (w=3 for mxbai; w=5/10/20 each strictly better on bge-m3):
# at 20 the lexical arm is a tiebreak plus coverage for notes written since
# the last index build, and the default converges to pure-semantic quality.
_RRF_SEMANTIC_WEIGHT = float(os.environ.get("OBSIDIAN_RRF_SEMANTIC_WEIGHT") or "20.0")
# Lexical rank carries signal only near the top: on paraphrase queries the
# tail of the lexical ranking is term-frequency noise, and letting 25 noisy
# entries vote demoted semantic answers.
#
# The default does NOT cap it (#262). This is the lever for that failure, and it
# ships at _FUSE_DEPTH, so `min(_FUSE_DEPTH, _FUSE_LEX_DEPTH)` in _semantic_fuse
# is the full depth until someone sets the variable - the sweep that chose
# _RRF_SEMANTIC_WEIGHT never picked a value here. Lowering it (5-10) is the
# documented way out when a lexical tail displaces an exact match; it is not the
# default because no measured sweep has backed one, and the weight already
# converges the fusion to pure-semantic quality on the case sets that were run.
_FUSE_LEX_DEPTH = int(os.environ.get("OBSIDIAN_RRF_LEX_DEPTH") or "25")
# The semantic index is built on demand and never invalidates itself, so a note
# written after the last build is invisible to the semantic arm. On English
# queries the lexical arm covers for that; on a query in another language it
# contributes nothing (measured: on the RU/ES case set every hit came from the
# semantic arm, lexical rank was absent or in the hundreds), so an unindexed
# note is simply unfindable. Found at 29% uncovered on a real vault, silently.
# Warned, never auto-rebuilt: rebuilding mid-search would stall the query for
# minutes, and the user may not want an embedding pass running unprompted.
_INDEX_STALE_WARN_PCT = float(os.environ.get("OBSIDIAN_INDEX_STALE_WARN_PCT") or "5.0")
_STALE_WARNED_FOR: Optional[str] = None

# Bounds keep search fast and reads safe. The scan cap exists to stop a runaway
# walk on pathological trees, NOT to slice a real vault: 10k covers personal
# vaults several times over, it is env-tunable, notes iterate newest-first so a
# bite drops the oldest notes (never an arbitrary filesystem-order slice), and
# search warns when it truncates (stress-test fix 12/24 - the old silent 2000
# cap made ~342 of the maintainer's 2342 notes randomly unsearchable).
_MAX_FILES_SCANNED = int(os.environ.get("OBSIDIAN_SEARCH_MAX_FILES") or "10000")
_MAX_FILE_BYTES = 200_000
_SNIPPET_CHARS = 320
_READ_CAP = 20_000

# Platform-neutral preamble name. Legacy notes remain valid: a vault is durable
# memory, so changing the preferred label must not make years of Claude-authored
# notes fail validation when Codex, Gemini, Hermes, or another agent reads them.
_PREAMBLE_HEADING = "For future agent"
# Two accepted spellings (ai-first-rules.md rule 2): the heading every command
# writes, and the Obsidian callout form `> [!info]- For future agent` (any
# callout type, folded or not) a vault may prefer so a human sees the note
# content first (#237). The write-time hook and vault_health match the same two.
_PREAMBLE_RE = re.compile(
    r"(?mi)^(?:##[ \t]+|>[ \t]*\[![A-Za-z][\w-]*\][-+]?[ \t]+)"
    r"For future (?:agent|AI|Claude|Codex)[ \t]*$"
)
_VALIDATION_EXEMPT_ROOT_FILES = {
    "_CLAUDE.md", "AGENTS.md", "Home.md", "index.md", "log.md",
    "catchup.md", "INSTALL.md",
}


_HERE = Path(__file__).resolve().parent
_ENV_DIR = _HERE.parent / "skills" / "scripts"
_PLATFORM_DIR = _HERE.parent / "scripts"
if not (_ENV_DIR / "osb_env.py").is_file():
    _ENV_DIR = _PLATFORM_DIR = _HERE.parents[1] / "scripts"
sys.path[:0] = list(dict.fromkeys(map(str, (_ENV_DIR, _PLATFORM_DIR))))
import osb_env  # noqa: E402
from osb_platform import cm1b_state_root, vault_lock_path, vault_write_lock  # noqa: E402


_VAULT_CONTEXT: ContextVar[Optional[Path]] = ContextVar("cm1b_vault_context", default=None)


@contextmanager
def bind_vault(vault: Path):
    """Bind the active vault for the current execution context without mutating process env."""
    resolved = vault.expanduser().resolve()
    token = _VAULT_CONTEXT.set(resolved)
    try:
        yield resolved
    finally:
        _VAULT_CONTEXT.reset(token)


def resolve_vault() -> Path:
    """Resolve the vault from context-local binding, OBSIDIAN_VAULT_PATH, or the local config file."""
    bound = _VAULT_CONTEXT.get()
    if bound is not None:
        if not bound.is_dir():
            raise RuntimeError(f"vault path does not exist: {bound}")
        return bound
    raw = osb_env.env_value(_VAULT_ENV)
    if not raw:
        raise RuntimeError(
            f"{_VAULT_ENV} is not set (checked the environment and {osb_env.env_file()})"
        )
    vault = Path(raw).expanduser().resolve()
    if not vault.is_dir():
        raise RuntimeError(f"vault path does not exist: {vault}")
    return vault


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    # strict=True: a and b are already verified equal-length above, so this
    # never raises. It documents that invariant instead of letting a future
    # edit that removes the length check silently reintroduce a truncated,
    # wrong-but-plausible-looking dot product (see #164).
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _unit(v: List[float]) -> Optional[List[float]]:
    """Return v scaled to length 1, or None when it has no length."""
    n = math.sqrt(sum(x * x for x in v))
    if not n:
        return None
    return [x / n for x in v]


def _dot(a: List[float], b: List[float]) -> float:
    """Cosine for two already-normalized vectors: just the dot product.

    _cosine recomputed BOTH norms on every call. Profiled on a ~2,900-note vault
    it was called 6,455 times for a single query and recomputed the query's own
    norm - invariant across the entire loop - every one of those times. Chunk
    norms were also recomputed per query although they only change when the
    index is rebuilt. Normalizing the query once and caching normalized chunk
    vectors alongside the loaded index removes both.
    """
    if len(a) != len(b):
        return 0.0
    # strict=True: see _cosine above - this is defence in depth, not a live
    # bug fix, since the length check just above already guarantees a and b
    # match. It's called in a tight loop over every chunk in the vault, so
    # keep it a documented invariant rather than a silent truncation risk.
    if hasattr(math, "sumprod"):
        return math.sumprod(a, b)
    return sum(x * y for x, y in zip(a, b, strict=True))


def _embed_query(text: str, model: Optional[str] = None) -> Optional[List[float]]:
    """One fast embedding call for the query via the configured backend. Short
    timeout, no retries - search must stay snappy; on any failure the caller falls
    back to lexical. Supports Ollama (default) and OpenAI-compatible endpoints.
    model: pass the INDEX's model so query and note vectors share one space."""
    model = model or _EMBED_MODEL
    if _EMBED_BACKEND == "openai":
        headers = {"Content-Type": "application/json"}
        if _EMBED_KEY:
            headers["Authorization"] = f"Bearer {_EMBED_KEY}"
        body = json.dumps({"model": model, "input": text[:1200]}).encode()
        url = f"{_EMBED_URL}/v1/embeddings"
    else:
        body = json.dumps({"model": model, "prompt": text[:1200], "keep_alive": "15m"}).encode()
        url = f"{_EMBED_URL}/api/embeddings"
    req = urllib.request.Request(url, data=body, headers=headers if _EMBED_BACKEND == "openai"
                                else {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())
    if data.get("embedding"):
        return data["embedding"]
    items = data.get("data")
    if items and isinstance(items, list) and items[0].get("embedding"):
        return items[0]["embedding"]
    return None


# Keep normalized vectors in a snapshot keyed by the file's identity and metadata.
_INDEX_CACHE: Dict[str, Any] = {}
_SUPPLEMENTAL_INDEX_CACHE: Dict[str, Any] = {}
_INDEX_CACHE_LOCK = Lock()

# ── Lexical scan cache ──────────────────────────────────────────────────────
# Every search re-read, re-decoded and re-lowercased every note, then recomputed
# the per-note values that do not depend on the query at all: length norm, type
# weight, stale-status fade and age. Measured on a ~2,900-note vault, a lexical
# search is 0.62s of which roughly 0.2s is file I/O - so this is a useful win
# rather than a transformational one, and worth saying plainly. It matters most
# where searches run back to back: the eval harness does one per case, and
# /obsidian-find is interactive.
#
# Deliberately NOT an inverted term index. Scoring uses `low.count(term)`, which
# is substring matching - "run" matches "running" - so tokenizing would change
# results, and the retrieval numbers in scripts/eval/BASELINE.md are the contract.
# This caches the inputs to the existing scorer and changes no ranking.
#
# Keyed on file identity and change metadata so an edited or atomically
# replaced note is re-read on the next search.
# Bounded by total cached characters, evicting oldest-first, so a very large
# vault degrades to the previous behaviour instead of growing without limit.
class _SearchEntry(NamedTuple):
    low: str
    title: str
    length_norm: float
    weight: float
    age_days: float
    text: str
    fingerprint: Optional[str]
    modified_ns: int
    frontmatter: str
    status: str


_SCAN_CACHE: "OrderedDict[str, tuple]" = OrderedDict()
_SCAN_CACHE_MAX_CHARS = int(os.environ.get("OBSIDIAN_SCAN_CACHE_CHARS") or "40000000")
_scan_cache_chars = 0


def _scan_entry(note: _NoteFile, vault: Path | _VaultReadRoot, *, verify_bytes: bool = False):
    """Per-note scan inputs, cached until the file changes.

    Keep the fingerprint and visible text bound to the same file read.
    """
    global _scan_cache_chars
    key = str(note.path)
    st = note.info
    stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)

    hit = _SCAN_CACHE.get(key)
    same_stamp = hit is not None and hit[0] == stamp
    if same_stamp and not verify_bytes:
        _SCAN_CACHE.move_to_end(key)
        return hit[1]

    # Revalidate the path before loading any contents from disk.
    md = _resolve_in_vault(vault, note.relative)
    if md is None:
        return None
    # The scan limit is in decoded characters. Four bytes per character plus
    # a BOM and one lookahead byte bounds even a truncated UTF-8 source.
    cap = 4 * _MAX_FILE_BYTES + 4
    try:
        with md.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino, opened.st_mtime_ns, opened.st_size) != (
                    st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size):
                return None
            raw = stream.read(cap)
        current = md.lstat()
        if _linked(current) or stamp != (current.st_dev, current.st_ino, current.st_mtime_ns,
                                        current.st_ctime_ns, current.st_size):
            return None
        full = len(raw) < cap
        fingerprint = hashlib.sha256(raw).hexdigest() if full else None
        if same_stamp and fingerprint is not None and fingerprint == hit[1].fingerprint:
            _SCAN_CACHE.move_to_end(key)
            return hit[1]
        decoded = codecs.getincrementaldecoder("utf-8-sig")().decode(raw, final=full)
        text = _SafeText(decoded.replace("\r\n", "\n").replace("\r", "\n"), _MAX_FILE_BYTES)
        if not full:
            text.read_truncated = True
    except (OSError, UnicodeError):
        return None
    low = _fold(text)
    rel = note.relative
    frontmatter = _search_frontmatter(text)
    weight = 1.0
    if rel in _SEARCH_DEWEIGHT_FILES or rel.startswith(_SEARCH_DEWEIGHT_PREFIXES):
        weight *= _SEARCH_DEWEIGHT_FACTOR
    else:
        weight *= _type_weight(rel, frontmatter)
    status = _knowledge_schema.parse_frontmatter_scalars(text).get("status", "")
    if _fold(status) in _STALE_STATUSES:
        weight *= _STATUS_FADE
    # Include frontmatter aliases and the first heading in the title signal.
    title_parts = [md.stem]
    try:
        title_parts.extend(_frontmatter_aliases(text))
    except Exception:
        pass
    _h1 = re.search(r"^#\s+(.+)$", text, re.M)
    if _h1:
        title_parts.append(_h1.group(1).strip())
    entry = _SearchEntry(low, _fold("\n".join(title_parts)), 1.0 + math.log1p(len(low) / 1000.0), weight,
                         _note_age_days(frontmatter, md), text, fingerprint,
                         st.st_mtime_ns, frontmatter, status)

    if hit is not None:
        _scan_cache_chars -= len(hit[1].low)
    _SCAN_CACHE[key] = (stamp, entry)
    _SCAN_CACHE.move_to_end(key)
    _scan_cache_chars += len(low)
    while _scan_cache_chars > _SCAN_CACHE_MAX_CHARS and len(_SCAN_CACHE) > 1:
        _, old = _SCAN_CACHE.popitem(last=False)
        _scan_cache_chars -= len(old[1].low)
    return entry


def _index_key(index_path: Path) -> tuple:
    st = index_path.stat()
    return (str(index_path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _load_index_cached(index_path: Path) -> dict:
    cache = _SUPPLEMENTAL_INDEX_CACHE if index_path.name == _SUPPLEMENTAL_INDEX_FILE else _INDEX_CACHE
    key = _index_key(index_path)
    with _INDEX_CACHE_LOCK:
        snapshot = cache.get("snapshot", {})
        if snapshot.get("key") == key:
            return snapshot["index"]
        # Retire the old snapshot on the first sign of a change. A later file
        # write can reuse its timestamp and size, even after a failed refresh.
        if snapshot.get("loading") != key:
            snapshot = cache["snapshot"] = {"loading": key}

    modified_ns = index_path.stat().st_mtime_ns
    if cache is _SUPPLEMENTAL_INDEX_CACHE:
        with index_path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            # Windows can report different creation/change times from stat and
            # fstat. Compare the open identity as for a note, then recheck the
            # complete path identity before publishing the cache.
            if (opened.st_dev, opened.st_ino, opened.st_mtime_ns, opened.st_size) != (*key[1:4], key[5]):
                raise OSError("supplemental index changed before opening")
            raw = stream.read(_SUPPLEMENTAL_INDEX_LIMIT + 1)
        if len(raw) > _SUPPLEMENTAL_INDEX_LIMIT:
            raise ValueError("supplemental index is too large")
        index = json.loads(raw)
        if index.get("version") != 1:
            raise ValueError("unsupported supplemental index version")
    else:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    index["_mtime_ns"] = modified_ns
    for note in (index.get("notes") or {}).values():
        vectors = note.get("vecs") or ([note["vec"]] if note.get("vec") else [])
        note["_unit"] = [unit for unit in (_unit(vector) for vector in vectors) if unit]
    if _index_key(index_path) != key:
        raise OSError("semantic index changed while loading")
    with _INDEX_CACHE_LOCK:
        if cache.get("snapshot") is snapshot:
            cache["snapshot"] = {"key": key, "index": index}
            return index
        latest = cache.get("snapshot", {})
        if latest.get("key") == key:
            return latest["index"]
    raise OSError("a newer semantic index refresh started")


def index_coverage(vault: Path) -> Dict[str, Any]:
    """How much of the vault the semantic index actually covers.

    Shared by search (which warns) and vault_health (which reports), so the two
    can never disagree about whether an index is current.
    """
    index_path = vault / _SEMANTIC_INDEX_FILE
    managed = False
    if not index_path.exists():
        candidate = managed_embedding_index(vault)
        if candidate.is_file():
            index_path = candidate
            managed = True
        else:
            return {"index": False, "scanned": 0, "indexed": 0, "missing": 0, "pct_missing": 0.0}
    try:
        notes = (_load_index_cached(index_path).get("notes") or {})
    except Exception:
        return {"index": False, "scanned": 0, "indexed": 0, "missing": 0, "pct_missing": 0.0}
    scanned = {md.relative_to(vault).as_posix() for md in _iter_notes(vault)}
    missing = len(scanned - set(notes))
    return {
        "index": True,
        "managed": managed,
        "scanned": len(scanned),
        "indexed": len(notes),
        "missing": missing,
        "pct_missing": (100.0 * missing / len(scanned)) if scanned else 0.0,
    }


def _warn_if_index_stale(vault: Path, scanned: List[str], notes: Dict[str, Any]) -> None:
    """Warn once per index version, using the paths search already walked.

    Reuses the search loop's own scan rather than re-walking the vault, so the
    check costs a set difference and cannot slow a query down.
    """
    global _STALE_WARNED_FOR
    key = str(_INDEX_CACHE.get("snapshot", {}).get("key"))
    if _STALE_WARNED_FOR == key or not scanned:
        return
    _STALE_WARNED_FOR = key
    missing = len(set(scanned) - set(notes))
    pct = 100.0 * missing / len(scanned)
    if pct < _INDEX_STALE_WARN_PCT:
        return
    print(
        f"warning: the semantic index covers {len(notes)} of {len(scanned)} notes; "
        f"{missing} ({pct:.0f}%) are missing and will not be found by meaning, only "
        f"by literal word match. Rebuild: uv run python scripts/eval/semantic_search.py "
        f"--path \"<vault>\" --build (incremental - only new and changed notes re-embed).",
        file=sys.stderr,
    )


def _semantic_fuse(
    query: str, lexical: List[Dict[str, Any]], vault: Path, limit: int,
    enabled: Optional[bool] = None, sources: Optional[Dict[str, _SearchEntry]] = None,
    folder: Optional[Path] = None, wide_terms: Optional[List[str]] = None,
    precision_view: Optional[List[Dict[str, Any]]] = None, precision_terms: Optional[List[str]] = None,
    relevance_ranks: Optional[List[Dict[str, int]]] = None,
    *, lex_outcome: Any = None, vidx: Any = None, evidence: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """Fuse lexical results with local semantic ranking via TM2C2 + aligned chunk fusion.

    Returns None (so the caller uses pure lexical) whenever semantic is unavailable or fails.
    """
    if not (_SEMANTIC_ENABLED if enabled is None else enabled):
        return None
    index_path = vault / _SEMANTIC_INDEX_FILE
    if not index_path.exists():
        return None
    try:
        index = _load_index_cached(index_path)
        notes = index.get("notes") or {}
        if not notes:
            return None
        if sources is None:
            sources = {}
        if folder is None:
            _warn_if_index_stale(vault, list(sources), notes)
        qvec = _embed_query(query, model=index.get("model") or _EMBED_MODEL)
        if not qvec:
            return None
        qunit = _unit(qvec)
        if not qunit:
            return None

        def _note_score(n):
            units = n.get("_unit") or []
            return max((_dot(qunit, v) for v in units), default=0.0)

        fingerprints = index.get("source_sha256")
        relative_folder = folder.relative_to(vault) if folder is not None else None

        def belongs_to_scope(rel: str) -> bool:
            relative = Path(rel)
            return (not relative.anchor and relative.as_posix() == rel and ".." not in relative.parts
                    and not _excluded_note(relative)
                    and (relative_folder is None or relative.is_relative_to(relative_folder)))

        def vector_is_current(rel: str, entry: _SearchEntry) -> bool:
            if isinstance(fingerprints, dict):
                recorded = fingerprints.get(rel)
                return isinstance(recorded, str) and entry.fingerprint == recorded.lower()
            return entry.modified_ns <= index["_mtime_ns"]

        def eligible(rel: str) -> bool:
            entry = sources.get(rel)
            return vector_is_current(rel, entry) if entry is not None else belongs_to_scope(rel)

        ranked_semantic = sorted(
            ((rel, _note_score(n)) for rel, n in notes.items() if n.get("_unit") and eligible(rel)),
            key=lambda pair: pair[1], reverse=True,
        )
        eligible_dense: Dict[str, Dict[str, Any]] = {}
        late_reads = 0
        for rel, _ in ranked_semantic:
            if rel not in sources:
                if late_reads >= 4 * _FUSE_DEPTH:
                    continue
                late_reads += 1
                path = _resolve_in_vault(vault, rel)
                if path is None or (folder is not None and not path.is_relative_to(folder)):
                    continue
                try:
                    info = path.lstat()
                except OSError:
                    continue
                if _linked(info) or not stat.S_ISREG(info.st_mode):
                    continue
                entry = _scan_entry(_NoteFile(path, rel, info), vault)
                if entry is None or not vector_is_current(rel, entry):
                    continue
                sources[rel] = entry
            eligible_dense[rel] = notes[rel]

        if not eligible_dense:
            return None

        if _search_engine is not None and lex_outcome is not None:
            fused_out = _search_engine.fuse_semantic_tm2c2(
                query, lex_outcome, eligible_dense, qunit, sources, vidx,
                fold_fn=_fold, tr_stem_fn=_tr_stem, limit=limit,
                evidence=evidence, out_precise=precision_view,
            )
            return fused_out if fused_out else None

        sem = list(eligible_dense.keys())[:_FUSE_DEPTH]
        lex_rank = {r["path"]: i for i, r in enumerate(lexical[:min(_FUSE_DEPTH, _FUSE_LEX_DEPTH)])}
        sem_rank = {rel: i for i, rel in enumerate(sem)}
        if (relevance_ranks is not None and lex_rank.keys() & sem_rank.keys()
                and list(lex_rank)[:2] != sem[:2]):
            relevance_ranks.extend((
                {row["path"]: i for i, row in enumerate(lexical[:_FUSE_DEPTH + _RELEVANCE_POOL])},
                sem_rank,
            ))
        fused = []
        for p in set(lex_rank) | set(sem_rank):
            s = (1.0 / (_RRF_K + lex_rank[p]) if p in lex_rank else 0.0) \
                + (_RRF_SEMANTIC_WEIGHT / (_RRF_K + sem_rank[p]) if p in sem_rank else 0.0)
            fused.append({"path": p, "title": PurePosixPath(p).stem, "score": s})
        fused.sort(key=lambda r: (-r["score"], r["path"]))
        if wide_terms and lex_rank and limit > _RELEVANCE_HEAD:
            fused = _passage_tail(fused, lex_rank, sem_rank, sources, wide_terms)
        if precision_view is not None:
            precise = fused
            if lex_rank and precision_terms and limit > _RELEVANCE_HEAD:
                precise = _passage_tail(fused, lex_rank, sem_rank, sources, precision_terms)
            precision_view.extend(dict(row) for row in precise[:limit])
        out = fused[:limit]
        for r in out:
            r.pop("score", None)
        return out
    except Exception:
        return None  # any failure -> pure lexical, never break search


def _blend_sources(head, hybrid, lexical, limit):
    """Fill a ranked prefix with distinct results from both search lanes."""
    ordered = list(head)
    seen = {os.path.normcase(os.path.normpath(row["path"])) for row in head}
    for pair in zip_longest(hybrid, lexical):
        for result in pair:
            if result is None:
                continue
            path = os.path.normcase(os.path.normpath(result["path"]))
            if path in seen:
                continue
            seen.add(path)
            ordered.append(result)
            if len(ordered) == limit:
                return ordered
    return ordered


def _loopback_embedding_origin(endpoint: str):
    address = urlsplit(endpoint)
    host = "127.0.0.1" if address.hostname == "localhost" else address.hostname
    if (address.scheme != "http" or not ipaddress.ip_address(host or "").is_loopback
            or address.username or address.password or address.path not in ("", "/")
            or address.query or address.fragment):
        raise ValueError("The supplemental embedding endpoint must be a loopback HTTP origin")
    return host, address.port


def managed_embedding_index(vault: Path, state: Optional[Path] = None) -> Path:
    "Locate this vault's opt-in index outside the vault and the client settings."
    key = hashlib.sha256(os.path.normcase(str(vault)).encode("utf-8")).hexdigest()
    root = cm1b_state_root() if state is None else state
    return root / "embeddings" / key / _SUPPLEMENTAL_INDEX_FILE


def _local_embeddings(endpoint: str, model: str, inputs: List[str], *, timeout: float) -> List[List[float]]:
    """Call the separately configured embedding model without proxies or redirects."""
    host, port = _loopback_embedding_origin(endpoint)
    body = json.dumps({"model": model, "input": inputs}).encode("utf-8")
    client = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        client.request("POST", "/v1/embeddings", body, {"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise OSError("The supplemental embedding endpoint refused the request")
        result = json.loads(response.read(2_000_000))
    finally:
        client.close()
    ordered = sorted(result["data"], key=lambda row: row["index"])
    vectors = [row["embedding"] for row in ordered]
    if ([row["index"] for row in ordered] != list(range(len(inputs))) or not vectors
            or any(not vector or len(vector) > 4096 or len(vector) != len(vectors[0])
                   or not all(math.isfinite(value) for value in vector) for vector in vectors)):
        raise ValueError("Invalid supplemental embeddings")
    return vectors


def _supplemental_input(text: str, style: str, *, title: Optional[str] = None) -> str:
    if style in ("plain", "auto"):
        return text
    if style != "embeddinggemma":
        raise ValueError("Unsupported supplemental embedding format")
    if title is None:
        return f"task: search result | query: {text}"
    return f"title: {title} | text: {text}"


def _managed_embed_query(index: dict, index_path: Path, query: str) -> Optional[List[float]]:
    provider = index.get("provider")
    endpoint = index.get("endpoint") or ""
    model = index.get("model") or ""
    style = index.get("format") or "auto"
    key_env = str(index.get("key_env") or "")
    if not provider:
        prompt = _supplemental_input(query[:1200], style)
        embedded, = _local_embeddings(endpoint, model, [prompt], timeout=2.5)
        return embedded
    if _embedding_client is None:
        return None
    local = provider in _embedding_client.LOCAL_PROVIDERS
    embedded, = _embedding_client.embed_texts(
        provider, endpoint, model, [query[:1200]],
        purpose="query", style=style, key_env=key_env,
        index_path=index_path, timeout=4.0 if local else 6.0,
    )
    return embedded


def _managed_semantic_fuse(
    query: str, lexical: List[Dict[str, Any]], vault: Path, limit: int,
    enabled: Optional[bool] = None, sources: Optional[Dict[str, _SearchEntry]] = None,
    folder: Optional[Path] = None, wide_terms: Optional[List[str]] = None,
    precision_view: Optional[List[Dict[str, Any]]] = None, precision_terms: Optional[List[str]] = None,
    relevance_ranks: Optional[List[Dict[str, int]]] = None,
    *, lex_outcome: Any = None, vidx: Any = None, evidence: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """Run full TM2C2 + aligned chunk hybrid fusion against the user's managed embedding index."""
    if not (_SEMANTIC_ENABLED if enabled is None else enabled):
        return None
    if os.environ.get("OBSIDIAN_SUPPLEMENTAL_EMBED_URL", ""):
        return None
    index_path = managed_embedding_index(vault)
    try:
        info = index_path.lstat()
        if (_linked(info) or not stat.S_ISREG(info.st_mode)
                or info.st_size > _SUPPLEMENTAL_INDEX_LIMIT
                or index_path.resolve(strict=True) != index_path):
            return None
        index = _load_index_cached(index_path)
        dims = index.get("dimensions")
        if type(dims) is not int or not 1 <= dims <= 4096:
            return None
        notes = index.get("notes") or {}
        fingerprints = index.get("source_sha256")
        if not notes or not isinstance(fingerprints, dict):
            return None
        if sources is None:
            sources = {}
        qvec = _managed_embed_query(index, index_path, query)
        if not qvec or len(qvec) != dims:
            return None
        qunit = _unit(qvec)
        if not qunit:
            return None

        relative_folder = folder.relative_to(vault) if folder is not None else None

        def belongs_to_scope(rel: str) -> bool:
            relative = Path(rel)
            return (not relative.anchor and relative.as_posix() == rel and ".." not in relative.parts
                    and not _excluded_note(relative)
                    and (relative_folder is None or relative.is_relative_to(relative_folder)))

        def vector_is_current(rel: str, entry: _SearchEntry) -> bool:
            recorded = fingerprints.get(rel)
            return (isinstance(recorded, str) and entry.fingerprint == recorded.lower()
                    and not entry.text.read_truncated
                    and _fold(entry.status) not in _STALE_STATUSES | _UNCONFIRMED_STATUSES)

        def eligible(rel: str) -> bool:
            entry = sources.get(rel)
            return vector_is_current(rel, entry) if entry is not None else belongs_to_scope(rel)

        def _note_score(n):
            return max((_dot(qunit, v) for v in (n.get("_unit") or [])), default=0.0)

        ranked_semantic = sorted(
            ((rel, _note_score(n)) for rel, n in notes.items() if n.get("_unit") and eligible(rel)),
            key=lambda pair: pair[1], reverse=True,
        )
        eligible_dense: Dict[str, Dict[str, Any]] = {}
        late_reads = 0
        for rel, score in ranked_semantic:
            if score <= 0.0:
                continue
            if rel not in sources:
                if late_reads >= 4 * _FUSE_DEPTH:
                    continue
                late_reads += 1
                path = _resolve_in_vault(vault, rel)
                if path is None or (folder is not None and not path.is_relative_to(folder)):
                    continue
                try:
                    ninfo = path.lstat()
                except OSError:
                    continue
                if _linked(ninfo) or not stat.S_ISREG(ninfo.st_mode):
                    continue
                entry = _scan_entry(_NoteFile(path, rel, ninfo), vault)
                if entry is None or not vector_is_current(rel, entry):
                    continue
                sources[rel] = entry
            eligible_dense[rel] = notes[rel]

        if not eligible_dense:
            return None

        if _search_engine is not None and lex_outcome is not None:
            fused_out = _search_engine.fuse_semantic_tm2c2(
                query, lex_outcome, eligible_dense, qunit, sources, vidx,
                fold_fn=_fold, tr_stem_fn=_tr_stem, limit=limit,
                evidence=evidence, out_precise=precision_view,
            )
            return fused_out if fused_out else None

        sem = list(eligible_dense.keys())[:_FUSE_DEPTH]
        lex_rank = {r["path"]: i for i, r in enumerate(lexical[:min(_FUSE_DEPTH, _FUSE_LEX_DEPTH)])}
        sem_rank = {rel: i for i, rel in enumerate(sem)}
        if (relevance_ranks is not None and lex_rank.keys() & sem_rank.keys()
                and list(lex_rank)[:2] != sem[:2]):
            relevance_ranks.extend((
                {row["path"]: i for i, row in enumerate(lexical[:_FUSE_DEPTH + _RELEVANCE_POOL])},
                sem_rank,
            ))
        fused = []
        for p in set(lex_rank) | set(sem_rank):
            s = (1.0 / (_RRF_K + lex_rank[p]) if p in lex_rank else 0.0) \
                + (_RRF_SEMANTIC_WEIGHT / (_RRF_K + sem_rank[p]) if p in sem_rank else 0.0)
            fused.append({"path": p, "title": PurePosixPath(p).stem, "score": s})
        fused.sort(key=lambda r: (-r["score"], r["path"]))
        if wide_terms and lex_rank and limit > _RELEVANCE_HEAD:
            fused = _passage_tail(fused, lex_rank, sem_rank, sources, wide_terms)
        if precision_view is not None:
            precise = fused
            if lex_rank and precision_terms and limit > _RELEVANCE_HEAD:
                precise = _passage_tail(fused, lex_rank, sem_rank, sources, precision_terms)
            precision_view.extend(dict(row) for row in precise[:limit])
        out = fused[:limit]
        for r in out:
            r.pop("score", None)
        return out
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError,
            http.client.HTTPException):
        return None


def _complete_search_list(query, vault, verified, sources, current_intent):
    """Use one verified supplemental result without disturbing the leading order."""
    if len(verified) < _SUPPLEMENTAL_MIN_RESULTS or current_intent:
        return verified
    endpoint = os.environ.get("OBSIDIAN_SUPPLEMENTAL_EMBED_URL", "")
    managed = not endpoint
    index_path = managed_embedding_index(vault) if managed else vault / _SUPPLEMENTAL_INDEX_FILE
    try:
        info = index_path.lstat()
        if (_linked(info) or not stat.S_ISREG(info.st_mode) or info.st_size > _SUPPLEMENTAL_INDEX_LIMIT
                or (managed and index_path.resolve(strict=True) != index_path)):
            return verified
        index = _load_index_cached(index_path)
        if managed:
            endpoint = index["endpoint"]
            if type(index.get("dimensions")) is not int or not 1 <= index["dimensions"] <= 4096:
                return verified
        elif index.get("endpoint", endpoint) != endpoint:
            return verified
        notes, fingerprints = index["notes"], index["source_sha256"]
        reserved = {row["path"] for row, _ in verified[:-1]}
        candidates = []
        for path, entry in sources.items():
            if (path in reserved or not entry.fingerprint or entry.text.read_truncated
                    or fingerprints.get(path) != entry.fingerprint
                    or _fold(entry.status) in _STALE_STATUSES | _UNCONFIRMED_STATUSES):
                continue
            chunks = notes.get(path, {}).get("_unit", [])
            if chunks:
                candidates.append((path, chunks))
        if not candidates:
            return verified
        prompt = _supplemental_input(query[:1200], index["format"])
        if index.get("provider"):
            embedded = _managed_embed_query(index, index_path, query)
            if not embedded:
                return verified
        else:
            embedded, = _local_embeddings(endpoint, index["model"], [prompt], timeout=0.4)
        query_unit = _unit(embedded)
        if not query_unit or (managed and len(query_unit) != index["dimensions"]):
            return verified
        best_score, path = min((-max(_dot(query_unit, part) for part in chunks), path)
                               for path, chunks in candidates)
        if best_score >= 0 or path == verified[-1][0]["path"]:
            return verified
        result = {"path": path, "title": PurePosixPath(path).stem, "match": "semantic"}
        # Recheck the selected bytes and resolve any supersession declared by
        # the preceding results before exposing the supplemental match.
        shadow = [dict(row) for row, _ in verified[:-1]] + [result]
        validated = _freshness_rerank(shadow, _VaultReadRoot(vault), False, sources)
        extra = next((pair for pair in validated if pair[0]["path"] == path), None)
        if extra is not None and not extra[0].get("superseded_by"):
            return verified[:-1] + [extra]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError,
            http.client.HTTPException):
        pass
    return verified


def _passage_coverage(sources, paths, terms, width, *, support=None):
    pattern = _passage_pattern(terms)
    matches = {path: _supported_terms(sources[path], terms, pattern, width) for path in paths}
    if support is not None:
        support.update(matches)
    frequency = Counter(term for values in matches.values() for term in values)
    weights = {term: math.log1p(len(matches) / (count + 1)) for term, count in frequency.items()}
    return {path: (len(values), sum(weights[term] for term in sorted(values)))
            for path, values in matches.items()}


def _rank_supported_results(verified, ranks, sources, terms):
    """Rank the verified matches using agreement and localized query coverage."""
    if len(verified) < 2:
        return verified
    lexical, semantic = ranks
    pool = lexical.keys() | semantic.keys()
    support = {}
    coverage = _passage_coverage(sources, pool, tuple(terms[:24]), 240, support=support)
    scale = max((weight for _, weight in coverage.values()), default=0) or 1

    def relevance(pair):
        path = pair[0]["path"]
        lexical_vote = 1 / (12 + lexical[path]) if path in lexical else 0.0
        semantic_vote = 2 / (12 + semantic[path]) if path in semantic else 0.0
        return lexical_vote + semantic_vote + coverage.get(path, (0, 0.0))[1] / (12 * scale)

    ranked = sorted(verified, key=relevance, reverse=True)
    first_page = {row["path"] for row, _ in verified[:_RELEVANCE_HEAD]}
    eligible = []
    for row, entry in ranked:
        path = row["path"]
        lexical_rank = lexical.get(path, _RELEVANCE_HEAD)
        semantic_rank = semantic.get(path, _RELEVANCE_HEAD)
        nearby_terms, _ = coverage.get(path, (0, 0.0))
        # A new first-page result needs agreement or direct support from a
        # passage in a leading lexical or semantic match.
        if (path in first_page or min(lexical_rank, semantic_rank) < _RELEVANCE_HEAD
                and (nearby_terms >= 2 or max(lexical_rank, semantic_rank) < _RELEVANCE_HEAD)):
            eligible.append((row, entry))
    # Make room for one corroborated result while keeping the four leading
    # matches available as context. The rest of the shortlist stays intact.
    ordered = (*eligible[:1], *verified[:_RELEVANCE_HEAD - 1], *eligible[:_RELEVANCE_HEAD], *ranked)
    primary = list({pair[0]["path"]: pair for pair in ordered}.values())
    return _corroborated_page(primary, lexical, semantic, coverage, support)


def _corroborated_page(primary, lexical, semantic, coverage, support):
    """Promote only independently backed passages, preserving source diversity."""
    if len(primary) <= _RELEVANCE_HEAD:
        return primary
    paths = [row["path"] for row, _ in primary]

    def strength(path):
        confidence = sum(1 / (2 + lane[path]) for lane in (lexical, semantic) if path in lane)
        return coverage.get(path, (0, 0.0))[1] * confidence, path

    # Keep both leading results and protect each channel's first match.
    # Permit one swap only when the new passage covers every displaced
    # term and adds context, independently corroborated in both channels.
    for extra in sorted(paths[_RELEVANCE_HEAD:], key=strength, reverse=True):
        terms = support.get(extra, set())
        if (len(terms) < 3 or extra not in lexical or extra not in semantic
                or min(lexical[extra], semantic[extra]) >= _RELEVANCE_HEAD):
            continue
        for prior in sorted(paths[2:_RELEVANCE_HEAD], key=strength):
            if lexical.get(prior) == 0 or semantic.get(prior) == 0:
                continue
            if support.get(prior, set()) < terms and strength(extra)[0] > strength(prior)[0]:
                page = primary.copy()
                i, j = paths.index(prior), paths.index(extra)
                page[i], page[j] = page[j], page[i]
                return page
    return primary


def _passage_tail(fused, lexical, semantic, sources, terms):
    """Supplement the leading matches with passages supported by the query."""
    head = fused[:_RELEVANCE_HEAD]
    kept = {row["path"] for row in head}
    remaining = [row for row in fused if row["path"] not in kept]
    terms = tuple(terms[:32])
    coverage = _passage_coverage(sources, (row["path"] for row in fused), terms, 900)
    scale = max((weight for _, weight in coverage.values()), default=0) or 1
    # This only orders additional sources. The original leading relevance
    # scores stay in place and both rankings can surface independent evidence.
    def score(row):
        path = row["path"]
        votes = sum(8 / (8 + lane[path]) for lane in (lexical, semantic) if path in lane)
        return (-(votes + coverage[path][1] / scale), path)

    # Keep strong original matches in the expanded list while making room for
    # supporting passages the ordinary relevance order would miss.
    passage_order = sorted(remaining, key=score)
    return _blend_sources(head, remaining, passage_order, len(fused))


def _answer_source_paths(precision: List[str], evidence: List[str], limit: int) -> List[str]:
    """Give precise matches a small lead while rewarding agreement between the views."""
    ranks = [{path: i for i, path in enumerate(view)} for view in (precision[:10], evidence[:10])]
    precise, wide = ranks
    return sorted(precise.keys() | wide.keys(), key=lambda path: (
        -(1.4 / (15 + precise[path]) if path in precise else 0)
        - (1 / (15 + wide[path]) if path in wide else 0),
        precise.get(path, 99), path))[:limit]


def _reader_paths(verified, current_intent):
    return [row["path"] for row, entry in verified if _fold(entry.status) not in _UNCONFIRMED_STATUSES
            and not (current_intent and (row.get("superseded_by") or _fold(entry.status) in _STALE_STATUSES))]


_SECTION_INDEX_LIMIT = 8_000_000
_SECTION_SCOPE_LIMIT = 3
_section_lock = Lock()
_section_indexes = OrderedDict()


@atexit.register
def _close_passage_indexes() -> None:
    with _section_lock:
        while _section_indexes:
            _section_indexes.popitem()[1].db.close()


class _PassageIndex(NamedTuple):
    db: sqlite3.Connection
    documents: Dict[str, tuple[str, int, int]]
    next_row: int
    characters: int


def _refresh_passages(state, fingerprints, sources, characters):
    documents = state.documents
    removed = documents.keys() - fingerprints.keys()
    changed = [rel for rel, fingerprint in fingerprints.items()
               if rel not in documents or documents[rel][0] != fingerprint]
    if not removed and not changed:
        return state
    first = state.next_row
    updated = dict(documents)
    with state.db:
        for rel in removed.union(changed):
            if rel in updated:
                _, start, stop = updated.pop(rel)
                state.db.execute("DELETE FROM passages WHERE rowid >= ? AND rowid < ?", (start, stop))
        for rel in changed:
            entry = sources[rel]
            start = 4 + len(entry.frontmatter) + 3 if entry.frontmatter else 0
            title = PurePosixPath(rel).stem
            rows = []
            for section in re.split(r"(?m)(?=^#{1,6}\s)", entry.text[start:]):
                words = section.split()
                rows.extend(" ".join(words[i:i + 160]) for i in range(0, len(words), 120))
            state.db.executemany("INSERT INTO passages(rowid, title, body, path) VALUES (?, ?, ?, ?)",
                                 ((rowid, title, body, rel) for rowid, body in enumerate(rows, first)))
            updated[rel] = fingerprints[rel], first, first + len(rows)
            first += len(rows)
    return _PassageIndex(state.db, updated, first, characters)


def _lexical_passages(vault, scope, sources, terms, limit):
    """Query bounded in-memory indexes based on the current scoped scan."""
    size = sum(len(entry.text) for entry in sources.values())
    if sqlite3 is None or size > _SECTION_INDEX_LIMIT:
        return []
    fingerprints = {rel: entry.fingerprint for rel, entry in sources.items()}
    if any(fingerprint is None for fingerprint in fingerprints.values()):
        return []
    query = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
    key = (vault, scope)
    with _section_lock:
        state = _section_indexes.pop(key, None)
        while len(_section_indexes) >= _SECTION_SCOPE_LIMIT or (
            size + sum(index.characters for index in _section_indexes.values()) > _SECTION_INDEX_LIMIT
        ):
            _section_indexes.popitem(last=False)[1].db.close()
        db = state.db if state is not None else None
        try:
            if state is None:
                db = sqlite3.connect(":memory:", check_same_thread=False)
                db.execute("PRAGMA temp_store=MEMORY")
                db.execute("CREATE VIRTUAL TABLE passages USING fts5(title, body, path UNINDEXED, tokenize='porter unicode61')")
                state = _PassageIndex(db, {}, 1, 0)
            state = _refresh_passages(state, fingerprints, sources, size)
            ranked = db.execute("SELECT path FROM passages WHERE passages MATCH ? ORDER BY bm25(passages, 4, 1), path",
                                (query,))
            selected = {}
            for (path,) in ranked:
                selected[path] = None
                if len(selected) >= 4 * limit:
                    break
            _section_indexes[key] = state
            return list(selected)
        except sqlite3.Error:
            if db is not None:
                db.close()
            return []


def _lexical_section_tail(vault, scope, scored, sources, terms, limit):
    """Add supported passages after the leading ordinary lexical matches."""
    original = scored[:limit]
    if len(original) <= _RELEVANCE_HEAD or len(terms) < 2 or any(r["match_source"] == "title" for r in original):
        return original
    terms = tuple(terms[:32])
    passages = _lexical_passages(vault, scope, sources, terms, limit)
    if not passages:
        return original
    by_path = {row["path"]: row for row in scored}
    head = original[:_RELEVANCE_HEAD]
    leading = {row["path"] for row in head}
    section_rows = [by_path.get(rel) or {"path": rel, "title": PurePosixPath(rel).stem, "match": "keyword",
                                         "match_source": "body"} for rel in passages if rel not in leading]
    revised = _blend_sources(head, scored[_RELEVANCE_HEAD:max(20, limit * 2)], section_rows, limit)
    known = {row["path"] for row in original}
    pattern = _passage_pattern(terms)
    selected = []
    for row in revised:
        rel = row["path"]
        entry = sources[rel]
        if rel in known:
            selected.append(row)
            continue
        start = _snippet_body_start(entry)
        body = entry.low[start:] if len(entry.low) == len(entry.text) else _fold(entry.text[start:])
        if pattern.search(body):
            selected.append(row)
    if all(row["path"] in known for row in selected):
        return original
    revised = _blend_sources(selected, original, [], limit) if len(selected) < limit else selected
    # Keep the original candidate scope for lifecycle-sensitive queries. A
    # new passage must never displace a status-bearing or superseding source.
    if any(sources[row["path"]].status or _SUPERSEDES_RE.search(sources[row["path"]].frontmatter)
           for row in original + revised):
        return original
    return revised


def search(query: str, *, limit: int = 10, semantic: Optional[bool] = None,
           evidence: bool = False, folder: Optional[str] = None,
           passage: Optional[Dict[str, str]] = None,
           _answer_paths: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Bounded keyword search over vault markdown, fused with local semantic search
    when an embedding index + Ollama are available (else pure lexical).

    semantic: force fusion on/off for this call. None (the default, what the MCP
    serves) follows OBSIDIAN_SEARCH_SEMANTIC. The eval harness passes False to get
    a genuinely pure lexical ranking - before this switch existed, "--mode lexical"
    silently measured the fused blend under a false label (stress-test fix 10/24).
    Hybrid ranking considers query terms that appear together in a passage.
    Evidence mode gives multiple source notes a chance to appear when both rankings
    are available. A single result uses the ordinary relevance ranking.
    Longer default hybrid lists supplement the strongest matches with lexical
    and semantic evidence. Longer default lexical lists can add passages with
    a literal query match after the leading results.

    A vault-relative folder confines the lexical scan and semantic candidates.
    An optional passage request adds a verbatim range to eligible leading results."""
    focus = _passage_focus(passage) if passage is not None else None
    vault = resolve_vault()
    scope = _resolve_search_folder(vault, folder) if folder is not None else None
    if scope is not None and not scope.is_dir():
        return []
    q_fold = _fold(query).strip()
    identifiers = tuple(dict.fromkeys(_IDENTIFIER_RE.findall(q_fold)))
    terms = _query_terms(query)
    if not terms:
        # Query was all stopwords/short tokens - fall back to the raw terms so a
        # search like "the who" still returns something rather than nothing. (CJK
        # is already fully captured above, so this only relaxes the English side.)
        terms = _query_terms(query, drop_stopwords=False)
    if not terms and not identifiers:
        return []
    current_intent = (
        _search_engine.is_current_intent(query, _fold)
        if _search_engine is not None
        else bool(_CURRENT_INTENT & {_fold(t) for t in re.split(r"\W+", query) if t})
    )
    single_token_lookup = (len(terms) == 1 or q_fold in identifiers)
    limit = max(1, min(int(limit), 20))
    scored: List[Dict[str, Any]] = []
    identifier_priority: Dict[str, int] = {}
    sources: Dict[str, _SearchEntry] = {}
    truncated = False
    candidates: List[Any] = []
    reader = _VaultReadRoot(vault)
    if reader.root is None:
        return []
    for i, note in enumerate(_scan_notes(vault, folder=scope)):
        if i >= _MAX_FILES_SCANNED:
            truncated = True
            break
        entry = _scan_entry(note, reader)
        if entry is None or not entry.text:
            continue
        sources[note.relative] = entry
        candidates.append((note, entry))

    vidx = None
    lex_outcome = None
    score_terms = list(terms)
    if _search_engine is not None and _SEARCH_LENGTH_NORM:
        vidx = _search_engine.sync_index(
            (str(vault), str(scope or "")),
            sources,
            fold_fn=_fold,
            tr_stem_fn=_tr_stem,
            body_start_fn=_snippet_body_start,
        )
        # Keep pure lexical with supersession + RM3 + cluster regularization;
        # when semantic runs below, it handles supersession on fused scores.
        lex_outcome = _search_engine.score_lexical(
            vidx, query, sources,
            fold_fn=_fold,
            tr_stem_fn=_tr_stem,
            syn_lookup_fn=_syn_lookup,
            freshness_fn=_freshness_weight,
            current_intent=current_intent,
            apply_post_stages=True,
            apply_supersession=True,
        )
        score_terms = list(dict.fromkeys(
            [ex for ex, _, _ in lex_outcome.q_specs if not ex.startswith(("ym:", "ymd:"))] or terms
        ))
        pure_identifier_lookup = bool(q_fold and q_fold in identifiers)
        for note, entry in candidates:
            rel = note.relative
            matched_identifiers = []
            if identifiers and (any(term in entry.low or term in entry.title for term in identifiers)):
                note_identifiers = set(_IDENTIFIER_RE.findall(entry.title + "\n" + entry.low))
                matched_identifiers = [term for term in identifiers if term in note_identifiers]
            if pure_identifier_lookup and not matched_identifiers:
                continue
            sc = lex_outcome.scores.get(rel, 0.0)
            if sc > 0.0 or matched_identifiers:
                if matched_identifiers:
                    identifier_priority[rel] = len(matched_identifiers)
                exact_title_match = rel in lex_outcome.exact_title
                m_terms = lex_outcome.matched_terms.get(rel, [])
                b_terms = lex_outcome.body_matches.get(rel, [])
                scored.append(
                    {
                        "path": rel,
                        "title": note.path.stem,
                        "score": sc,
                        "_date": vidx.records[rel].date_str if rel in vidx.records else "",
                        "_snippet_terms": matched_identifiers or b_terms or terms,
                        "matched_terms": matched_identifiers + m_terms,
                        "match_source": "title" if exact_title_match else "title_alias_or_body",
                    }
                )
    else:
        exact_tr_terms: List[str] = []
        exact_ascii_terms: List[str] = []
        q_norm = unicodedata.normalize("NFC", query).replace("I\u0307", "İ").replace("i\u0307", "i").replace("\u0307", "")
        for raw_tok in re.split(r"[\W_]+", _CJK_RE.sub(" ", q_norm)):
            folded_tok = _fold(raw_tok)
            if len(folded_tok) <= 2 or folded_tok not in terms:
                continue
            if raw_tok.isascii():
                at = raw_tok.translate(_ASCII_LOWER_MAP)
                if at not in exact_ascii_terms:
                    exact_ascii_terms.append(at)
            else:
                tt = _tr_lower(raw_tok)
                if tt and tt not in exact_tr_terms:
                    exact_tr_terms.append(tt)
        total_docs = len(candidates) or 1

        def _idf_of(hits: int) -> float:
            return math.log(1.0 + (total_docs - hits + 0.5) / (hits + 0.5))

        tokenize = lru_cache(maxsize=4096)(_unique_tokens)

        @lru_cache(maxsize=32768)
        def count_term(text: str, term: str) -> int:
            return _count_term(text, term, tokenize)

        idf: Dict[str, float] = {}
        for t in terms:
            dfc = sum(1 for _m, e in candidates if count_term(e[1], t) or count_term(e[0], t))
            idf[t] = _idf_of(dfc)
        _exact_idf_cache = idf.copy()

        def _exact_idf(term: str) -> float:
            key = _fold(term)
            if key not in _exact_idf_cache:
                _dfc = sum(1 for _m, e in candidates
                           if count_term(e[1], key) or count_term(e[0], key))
                _exact_idf_cache[key] = _idf_of(_dfc)
            return _exact_idf_cache[key]
        for _t in terms:
            for _syn in (_syn_lookup(_t) or _syn_lookup(_tr_stem(_t))):
                if _syn not in idf:
                    _dfc = sum(1 for _m, e in candidates
                               if count_term(e[1], _syn) or count_term(e[0], _syn))
                    idf[_syn] = _idf_of(_dfc) * 0.55
                    score_terms.append(_syn)

        for note, entry in candidates:
            md = note.path
            low, title_low, length_norm, static_weight, age_days, text = entry[:6]
            matched_identifiers = []
            if identifiers and any(term in low or term in title_low for term in identifiers):
                note_identifiers = set(_IDENTIFIER_RE.findall(title_low + "\n" + low))
                matched_identifiers = [term for term in identifiers if term in note_identifiers]
            title_score = 0.0
            body_score = 0.0
            matches = []
            body_matches = []
            for t in score_terms:
                tc = count_term(title_low, t)
                if tc:
                    title_score += 5.0 * idf[t] * (1.0 + math.log1p(tc))
                bc = count_term(low, t)
                if tc or bc:
                    matches.append(t)
                if bc:
                    body_matches.append(t)
                    body_score += idf[t] * (1.0 + math.log1p(bc))
            score = title_score + (body_score / length_norm) if _SEARCH_LENGTH_NORM else float(
                sum(count_term(low, t) + 5 * count_term(title_low, t) for t in terms)
            )
            if score or matched_identifiers:
                if exact_tr_terms or exact_ascii_terms:
                    exact_title = 0.0
                    exact_body = 0.0
                    if exact_tr_terms:
                        tr_title = _tr_lower(md.stem)
                        tr_body = _tr_lower(text)
                        for et in exact_tr_terms:
                            tc = count_term(tr_title, et)
                            if tc:
                                exact_title += 5.0 * _exact_idf(et) * (1.0 + math.log1p(tc))
                            bc = count_term(tr_body, et)
                            if bc:
                                exact_body += _exact_idf(et) * (1.0 + math.log1p(bc))
                    if exact_ascii_terms:
                        asc_title = md.stem.translate(_ASCII_LOWER_MAP)
                        asc_body = low if text.isascii() else text.translate(_ASCII_LOWER_MAP)
                        for et in exact_ascii_terms:
                            tc = count_term(asc_title, et)
                            if tc:
                                exact_title += 5.0 * _exact_idf(et) * (1.0 + math.log1p(tc))
                            bc = count_term(asc_body, et)
                            if bc:
                                exact_body += _exact_idf(et) * (1.0 + math.log1p(bc))
                    exact_bonus = (
                        exact_title + (exact_body / length_norm)
                        if _SEARCH_LENGTH_NORM
                        else exact_body + exact_title
                    )
                    score += exact_bonus
                exact_title_match = q_fold == _fold(md.stem)
                if q_fold:
                    if exact_title_match:
                        score *= 3.0
                    elif len(q_fold) >= 5 and q_fold in title_low:
                        score *= 1.5
                rel = note.relative
                if matched_identifiers:
                    identifier_priority[rel] = len(matched_identifiers)
                score *= static_weight
                score *= _freshness_weight(age_days, current_intent)
                scored.append(
                    {
                        "path": rel,
                        "title": md.stem,
                        "score": score,
                        "_date": "",
                        "_snippet_terms": matched_identifiers or body_matches or terms,
                        "matched_terms": matched_identifiers + matches,
                        "match_source": "title" if exact_title_match else "title_alias_or_body",
                    }
                )
    if truncated:
        print(
            f"warning: search scanned only the newest {_MAX_FILES_SCANNED} notes; "
            f"raise OBSIDIAN_SEARCH_MAX_FILES to cover the whole vault",
            file=sys.stderr,
        )
    scored.sort(key=lambda r: (identifier_priority.get(r["path"], 0), r["score"], r.get("_date", ""), r["path"]), reverse=True)
    lexical_details = {r["path"]: r for r in scored}
    if semantic is None and single_token_lookup and scored:
        semantic = False
    fused = None
    used_managed_semantic = False
    used_tm2c2 = False
    precision = [] if _answer_paths is not None and evidence else None
    relevance_ranks = [] if (limit >= _RELEVANCE_HEAD and len(terms) > 1 and not current_intent and scored
                             and scored[0]["match_source"] != "title") else None
    if not identifier_priority:
        fuse_limit = max(limit, _RELEVANCE_POOL) if relevance_ranks is not None else limit
        wide_terms = terms if not evidence and fuse_limit > _RELEVANCE_HEAD else None
        common = {
            "enabled": semantic, "sources": sources, "folder": scope, "wide_terms": wide_terms,
            "lex_outcome": lex_outcome, "vidx": vidx, "evidence": evidence,
        }
        if relevance_ranks is not None:
            common["relevance_ranks"] = relevance_ranks
        if precision is not None:
            common.update(precision_view=precision, precision_terms=terms)
        fused = _semantic_fuse(query, scored, vault, fuse_limit, **common)
        if fused is None:
            fused = _managed_semantic_fuse(query, scored, vault, fuse_limit, **common)
            used_managed_semantic = fused is not None
        used_tm2c2 = bool(fused is not None and _search_engine is not None and lex_outcome is not None)
        if fused is not None and not used_tm2c2 and scored and limit > 1:
            if evidence:
                fused = _blend_sources(scored[:1], fused, scored[1:fuse_limit], fuse_limit)
    rerank = bool(fused and not used_tm2c2 and relevance_ranks and not any(
        sources[path].status or _SUPERSEDES_RE.search(sources[path].frontmatter)
        for path in relevance_ranks[0].keys() | relevance_ranks[1].keys()
    ))
    original = scored[:limit]
    selected = (fused if rerank else fused[:limit]) if fused is not None else original
    if fused is None and _search_engine is None and not identifier_priority and not current_intent and not evidence:
        selected = _lexical_section_tail(vault, scope, scored, sources, terms, limit)
    verified = _freshness_rerank(selected, reader, current_intent, sources)
    if fused is None and selected != original and len(verified) < len(selected):
        verified = _freshness_rerank(original, reader, current_intent, sources)
    if identifier_priority:
        verified.sort(key=lambda pair: identifier_priority.get(pair[0]["path"], 0), reverse=True)
    if _answer_paths is not None:
        paths = _reader_paths(verified[:limit], current_intent)
        if precision:
            precise = _reader_paths(_freshness_rerank(precision[:limit], reader, current_intent, sources), current_intent)
            _answer_paths.extend(_answer_source_paths(precise, paths, min(5, limit)))
        else:
            _answer_paths.extend(paths[:5])
    if rerank:
        width = _RELEVANCE_POOL - 1
        prefix = _rank_supported_results(verified[:width], relevance_ranks, sources, terms)
        verified = prefix + verified[width:]
    if fused is not None and not used_managed_semantic and limit >= _SUPPLEMENTAL_MIN_RESULTS and len(verified) == limit:
        verified = _complete_search_list(query, vault, verified, sources, current_intent)
    ranked = []
    for index, (result, entry) in enumerate(verified[:limit]):
        rel = result["path"]
        item = {key: value for key, value in result.items() if key not in {"score", "_snippet_terms", "_date"}}
        details = lexical_details.get(rel)
        item["snippet"] = _snippet(entry.text, details["_snippet_terms"] if details else terms, folded=entry.low)
        if (focus is not None and index < 5 and entry.fingerprint is not None
                and not entry.text.read_truncated and _fold(entry.status) not in _UNCONFIRMED_STATUSES
                and not (current_intent and (item.get("superseded_by") or _fold(entry.status) in _STALE_STATUSES))):
            start = _snippet_body_start(entry)
            found = _select_passage(entry.text[start:], (*identifiers, *terms), focus)
            if found is not None:
                left, right = found
                item["passage"] = {"text": entry.text[start + left:start + right],
                                   "start": start + left, "end": start + right,
                                   "rev": _text_rev(entry.text)}
        if details:
            item["matched_terms"] = details["matched_terms"]
            item["match_source"] = details["match_source"]
            combined = entry.title + "\n" + entry.low
            item["match"] = ("exact" if details["match_source"] == "title" or rel in identifier_priority else min(
                ("keyword" if (k := _match_kind(combined, t)) == "exact" else k for t in score_terms),
                key=lambda k: {"keyword": 0, "prefix": 1, "semantic": 1, "stem": 2, "none": 3}[k],
                default="none"))
        elif "match" not in item:
            item["match"] = "semantic"
        ranked.append(item)
    return ranked


def read_note(
    rel: str,
    *,
    offset: int = 0,
    limit: int = _READ_CAP,
) -> Dict[str, Any]:
    """Read a paginated note by vault-relative path.

    The old connector silently sliced every note at 20k characters while the
    MCP tool promised "full content". Large project dossiers therefore hid the
    newest sections from non-filesystem clients. Keep a bounded default, but
    return explicit pagination metadata so callers can read to EOF.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    if not isinstance(offset, int) or offset < 0:
        return {"error": "offset must be a non-negative integer"}
    if not isinstance(limit, int) or limit < 1 or limit > _READ_CAP:
        return {"error": f"limit must be between 1 and {_READ_CAP}"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    text = _read_safe(target)
    if text is None:
        import difflib
        # Suggest existing safe paths only; never redirect a read or write.
        reader = _VaultReadRoot(vault)
        safe_paths = [p.relative_to(vault).as_posix() for p in _iter_notes(vault)
                      if _resolve_in_vault(reader, p.relative_to(vault).as_posix()) is not None]
        candidates = difflib.get_close_matches(rel, safe_paths, n=3, cutoff=0.7)
        return {"error": f"not found: {rel}", "error_code": "note_not_found",
                "candidates": candidates, "auto_resolved": False}
    if getattr(text, "read_truncated", False):
        return {"error": "read limit exceeded; truncated text cannot be used for writing",
                "path": rel, "truncated": True, "read_truncated": True,
                "total_chars": text.total_chars, "rev": None, "write_allowed": False}
    total = len(text)
    content = text[offset:offset + limit]
    end = offset + len(content)
    return {
        "path": rel,
        "content": content,
        "offset": offset,
        "limit": limit,
        "total_chars": total,
        "truncated": end < total,
        "next_offset": end if end < total else None,
        "rev": _text_rev(text),
    }


_LEADING_FM_RE = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|$)", re.DOTALL)


def _strip_inner_preamble_headings(text: str) -> str:
    """Drop stray non-fenced `## For future agent` headings inside body text."""
    out: List[str] = []
    fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            fence = not fence
            out.append(line)
            continue
        if not fence and _PREAMBLE_RE.match(line.strip()):
            continue
        out.append(line)
    return "\n".join(out).strip()


def _prepare_note_content(content: str, summary: Optional[str] = None) -> str:
    """Return one non-empty, platform-neutral preamble plus the note body.

    Agents naturally supplied the preamble required by the skill, while the
    MCP server also generated one. That produced two or three empty headings in
    real notes. Accept legacy/model-specific headings, strip any accidental
    leading YAML frontmatter block, collapse any repeated preamble headings,
    and emit the canonical generic label exactly once.
    """
    text = content.strip()
    while True:
        fm_match = _LEADING_FM_RE.match(text)
        if not fm_match:
            break
        text = text[fm_match.end():].strip()

    had_heading = False
    while True:
        match = _PREAMBLE_RE.match(text)
        if not match:
            break
        had_heading = True
        text = text[match.end():].lstrip("\r\n \t")

    if summary is not None:
        preamble = summary.strip()
        rest = _strip_inner_preamble_headings(text)
        if rest:
            blocks = re.split(r"\n[ \t]*\n", rest, maxsplit=1)
            normalize = lambda s: re.sub(r"\s+", " ", s).strip()
            if normalize(blocks[0]) == normalize(preamble):
                rest = blocks[1].strip() if len(blocks) == 2 else ""
    elif had_heading:
        # The caller already structured the content: after removing duplicate
        # labels, the first paragraph is the preamble and remains in place.
        preamble = ""
        rest = _strip_inner_preamble_headings(text)
    else:
        # Check if a preamble heading appears after a leading # H1 title line;
        # strip any inner preamble headings so we never emit two preambles.
        cleaned = _strip_inner_preamble_headings(text)
        blocks = re.split(r"\n[ \t]*\n", cleaned, maxsplit=1)
        preamble = blocks[0].strip()
        rest = blocks[1].strip() if len(blocks) == 2 else ""
        if preamble.startswith("# ") and rest:
            h1_line = preamble
            sub_blocks = re.split(r"\n[ \t]*\n", rest, maxsplit=1)
            if not sub_blocks[0].strip().startswith("##"):
                preamble = sub_blocks[0].strip()
                tail = sub_blocks[1].strip() if len(sub_blocks) == 2 else ""
                rest = f"{h1_line}\n\n{tail}".strip() if tail else h1_line

    if had_heading and summary is None:
        first = next((line.strip() for line in rest.splitlines() if line.strip()), "")
        if not first or first.startswith("##"):
            raise ValueError("the preamble is empty; add 2-3 summary sentences after the heading")
        return f"## {_PREAMBLE_HEADING}\n{rest}\n"

    if not preamble or preamble.startswith("##"):
        raise ValueError("summary must be a non-empty prose paragraph")
    body = f"## {_PREAMBLE_HEADING}\n{preamble}\n"
    if rest:
        body += f"\n{rest}\n"
    return body


# ---- service-side bookkeeping ---------------------------------------------------
# A write through the MCP server used to end at _write_atomic: the note existed,
# but the vault's own rules - one operation-log line per write, an index entry
# for a new note, a validation pass - were left to the calling agent, which from
# another project may only capture into Inbox/ and cannot touch anything else.
# The service does that bookkeeping now and reports each part separately, so
# "saved" never implies "logged", "indexed", or "validated". Anything beyond the
# vault (a git commit, a sync) stays outside the server: set
# OBSIDIAN_POST_WRITE_CMD to a command that receives <vault> <note> <action>.
_BOOKKEEPING_ENV = "OBSIDIAN_BOOKKEEPING"        # "0" turns the log line, index entry and validation off
_POST_WRITE_ENV = "OBSIDIAN_POST_WRITE_CMD"      # optional command run after every successful write
_POST_WRITE_ARGV_ENV = "OBSIDIAN_POST_WRITE_ARGV"  # JSON array, independent of shell quoting
_POST_WRITE_TIMEOUT_ENV = "OBSIDIAN_POST_WRITE_TIMEOUT"  # seconds, default 45


def _bookkeeping_enabled() -> bool:
    return os.environ.get(_BOOKKEEPING_ENV, "1").strip() != "0"


def _is_bookkeeping_surface(rel: str) -> bool:
    """The operation log and the catalog: a write to them is never logged (no loops)."""
    r = rel.replace("\\", "/").lower()
    return r.startswith("logs/") or r in {"log.md", "index.md"}


def _append_log_line(vault: Path, action: str, description: str) -> str:
    """One operation-log line, in the vault's own convention: a per-day file when
    `Logs/` exists (as /obsidian-init creates it), else a dated section in log.md."""
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    rel = f"Logs/{day}.md" if (vault / "Logs").is_dir() else "log.md"
    f = _resolve_in_vault(vault, rel)
    if f is None:
        raise OSError("unsafe log path")
    previous = f.read_text(encoding="utf-8-sig") if f.exists() else ""
    if rel.startswith("Logs/"):
        prefix = previous or f"---\ntype: log\ndate: {day}\nai-first: true\n---\n\n# {day}\n\n"
        text = prefix + f"**{now.strftime('%H:%M')}** - {action} | {description}\n"
    else:
        text = previous + f"\n## [{day}] {action} | {description}\n"
    _require_writable(vault, rel, previous, text)
    _knowledge_schema.managed_blocks(previous.splitlines(), require_closed=True)
    if not _write_atomic(f, _preserve_encoding(f, text)):
        raise OSError("log read-back mismatch; re-read before retrying")
    return rel


def _add_index_entry(vault: Path, rel: str, summary: str) -> str:
    """Append `- [[note]] - summary` under index.md's section for the note's folder
    (`## Inbox/`, `## wiki/entities/`, ...). Reports rather than guesses when the
    catalog has no such section - index layouts differ per vault."""
    idx = _resolve_in_vault(vault, "index.md")
    if idx is None:
        raise OSError("unsafe index path")
    if not idx.is_file():
        return "index.md not found; no entry added"
    if "/" not in rel:
        return "root note; index.md entries are per folder, none added"
    folder = rel.rsplit("/", 1)[0]
    text = idx.read_text(encoding="utf-8-sig")
    _require_writable(vault, "index.md", text)
    _knowledge_schema.managed_blocks(text.splitlines(), require_closed=True)
    m = re.search(rf"^##\s+{re.escape(folder)}/?\s*$", text, re.M)
    # Existing catalog uses Turkish headings and the `Wiki - ...` family.
    names = {"projects": "projeler", "decisions": "kararlar", "concepts": "kavramlar",
             "people": "kişiler", "research": "araştırma", "goals": "hedefler",
             "finances": "finans", "health": "sağlık"}
    section_title = ("Wiki - " + names.get(folder[5:], folder[5:]) if folder.startswith("wiki/")
                     else {"boards": "Panolar", "Inbox": "Inbox"}.get(folder, folder))
    if not m:
        m = re.search(rf"^##\s+{re.escape(section_title)}\s*$", text, re.M)
    if not m:
        text = text.rstrip() + f"\n\n## {section_title}\n\n"
        m = re.search(rf"^##\s+{re.escape(section_title)}\s*$", text, re.M)
    if f"[[{rel[:-3]}]]" in text or f"[[{rel[:-3]}|" in text:
        return "index.md entry already present"
    nxt = re.search(r"^## ", text[m.end():], re.M)
    end = m.end() + (nxt.start() if nxt else len(text) - m.end())
    section = text[m.end():end]
    bullet = f"- [[{rel[:-3]}]] - {summary}\n"
    bullets = list(re.finditer(r"^- \[\[.*$", section, re.M))
    if bullets:
        at = m.end() + bullets[-1].end() + 1
        new = text[:at] + bullet + text[at:]
    else:
        new = text[:end].rstrip("\n") + "\n\n" + bullet + ("\n" if nxt else "") + text[end:]
    _require_writable(vault, "index.md", new)
    if not _write_atomic(idx, _preserve_encoding(idx, new)):
        raise OSError("index.md read-back mismatch; entry was written but not verified")
    return f"index.md '## {folder}/' entry added"


def _split_post_write_cmd(cmd: str, windows: bool = os.name == "nt") -> List[str]:
    """Parse the legacy hook string and preserve native Windows backslashes."""
    if not windows:
        return shlex.split(cmd)
    parts = []
    for token in shlex.split(cmd, posix=False):
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
            token = token[1:-1]
        parts.append(token)
    return parts


def _run_post_write(vault: Path, rel: str, action: str) -> Optional[Dict[str, Any]]:
    """Run the configured hook with the vault, note path, and action as arguments."""
    argv_json = os.environ.get(_POST_WRITE_ARGV_ENV, "").strip()
    cmd = os.environ.get(_POST_WRITE_ENV, "").strip()
    if not (argv_json or cmd):
        return None
    try:
        timeout = float(os.environ.get(_POST_WRITE_TIMEOUT_ENV) or "45")
    except ValueError:
        timeout = 45.0
    if not math.isfinite(timeout) or timeout <= 0:
        timeout = 45.0
    try:
        args = json.loads(argv_json) if argv_json else _split_post_write_cmd(cmd)
        if (not isinstance(args, list) or not args
                or not all(isinstance(arg, str) and "\0" not in arg for arg in args)
                or not args[0]):
            raise ValueError
    except ValueError:
        return {"ran": False, "ok": False, "detail": "hook requires a valid argument list"}
    argv = [*args, str(vault), rel, action]
    try:
        p = subprocess.run(argv, cwd=vault, stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except FileNotFoundError:
        return {"ran": False, "ok": False, "detail": f"command not found: {argv[0]}"}
    except subprocess.TimeoutExpired:
        return {"ran": True, "ok": False, "detail": f"timed out after {timeout:.0f}s"}
    except OSError as exc:
        return {"ran": False, "ok": False, "detail": str(exc)}
    err = (p.stderr or "").strip().splitlines()
    return {"ran": True, "ok": p.returncode == 0, "detail": (err[-1] if err else "ok")[:300]}


_LIVE_CAPTURE_LEGACY_RE = re.compile(r"[0-9a-f]{64}")
_LIVE_CAPTURE_SHORT_RE = re.compile(r"[0-9a-f]{12}")
_LIVE_CAPTURE_BAD_CHARS_RE = re.compile(r'[<>:"|?*#^\[\]\x00-\x1f]')


def _is_live_capture_path(rel: str) -> bool:
    if not isinstance(rel, str) or not rel.startswith("Inbox/live-captures/") or not rel.endswith(".md"):
        return False
    stem = rel[len("Inbox/live-captures/"):-3]
    if "/" in stem or "\\" in stem or ".." in stem:
        return False
    if _LIVE_CAPTURE_LEGACY_RE.fullmatch(stem):
        return True
    prefix, sep, short = stem.rpartition(" - ")
    return (bool(sep) and bool(_LIVE_CAPTURE_SHORT_RE.fullmatch(short))
            and 1 <= len(prefix) <= 80
            and prefix == prefix.strip() and not prefix.startswith(".")
            and not _LIVE_CAPTURE_BAD_CHARS_RE.search(prefix))


def _bookkeep(vault: Path, action: str, rel: str, description: str, *, summary: Optional[str] = None,
              live_capture: bool = False) -> Dict[str, Any]:
    """A committed note stays successful even if validation/index/log/hook fails."""
    out: Dict[str, Any] = {"written": True}
    failures: Dict[str, str] = {}
    def attempt(key, fn):
        try:
            out[key] = fn()
        except Exception as exc:
            failures[key] = type(exc).__name__
    if _bookkeeping_enabled() and not _is_bookkeeping_surface(rel):
        attempt("validation", lambda: validate_note(rel))
        if isinstance(out.get("validation"), dict) and out["validation"].get("error"):
            failures["validation"] = "validation returned an error"
        # An in-turn memory has its own content address and undo record.
        # A background publisher can own the shared catalog and log.
        if not (live_capture and _is_live_capture_path(rel)):
            if summary is not None:
                attempt("index", lambda: _add_index_entry(vault, rel, summary))
            attempt("log", lambda: _append_log_line(vault, action, description))
    attempt("post_write", lambda: _run_post_write(vault, rel, action))
    if out.get("post_write") is None:
        out.pop("post_write", None)
    elif out["post_write"].get("ok") is False or out["post_write"].get("error"):
        failures["post_write"] = "post-write command failed"
    if failures:
        out["bookkeeping_error"] = failures
    return out


_H2_LINE_RE = re.compile(r"^##(?!#)[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")


def _h2_counts(note_body: str) -> Dict[str, int]:
    """Count normalized level-two headings outside code fences.

    Validation and the write gate share the same count."""
    counts: Dict[str, int] = {}
    for _, line in _knowledge_schema.markdown_lines((note_body or "").splitlines()):
        m = _H2_LINE_RE.match(line.strip())
        if not m:
            continue
        name = _heading_key(m.group(1).strip())
        counts[name] = counts.get(name, 0) + 1
    return counts


def _duplicate_h2_issues(note_body: str) -> List[str]:
    """Return `duplicate heading: <name>` for any H2 repeated outside code fences."""
    seen: Dict[str, str] = {}
    dups: List[str] = []
    reported: set = set()
    for _, line in _knowledge_schema.markdown_lines((note_body or "").splitlines()):
        m = _H2_LINE_RE.match(line.strip())
        if not m:
            continue
        raw_name = re.sub(r"\s+", " ", m.group(1)).strip()
        norm_name = _heading_key(raw_name)
        if norm_name in seen:
            if norm_name not in reported:
                reported.add(norm_name)
                dups.append(f"duplicate heading: {seen[norm_name]}")
        else:
            seen[norm_name] = raw_name
    return dups


# ---- pre-write structural gate (fail-closed) --------------------------------
# validate_note() runs AFTER a write and only reports. An update could therefore
# leave a structurally broken note on disk: a removed preamble, `ai-first`
# flipped off, a duplicated preamble. This gate refuses the write instead, so
# automated writers cannot produce an invalid note and then just report it.
# Unresolved wikilinks stay warnings on purpose: a wanted note is a feature.
def _structural_issues(rel: str, text: str) -> List[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    parts = PurePosixPath(rel).parts
    first = parts[0].lower() if parts else ""
    if any(p.lower() in _SKIP_DIRS or p.lower().endswith("templates") for p in parts[:-1]):
        return []
    if (
        (len(parts) == 1 and PurePosixPath(rel).name in _VALIDATION_EXEMPT_ROOT_FILES)
        or first in {"raw", "templates", "boards", "logs"}
        or "kanban-plugin: board" in text[:1_000]
    ):
        return []
    issues: List[str] = []
    fm_lines, note_body, had_fm = _split_frontmatter(text)
    fmtext = "\n".join(fm_lines)
    if not had_fm:
        issues.append("missing frontmatter block")
    else:
        # PyYAML ships in the skill's uv project, so the strict parse is what
        # actually runs at install time. Stdlib-only hosts skip it rather than
        # fail; the regex checks below still apply there.
        try:
            import yaml as _yaml  # noqa: PLC0415 - optional dependency
        except Exception:
            _yaml = None
        if _yaml is not None:
            try:
                parsed = _yaml.safe_load(fmtext)
                if not isinstance(parsed, dict):
                    issues.append("frontmatter is not a YAML mapping")
            except Exception as exc:
                issues.append(f"invalid YAML frontmatter: {type(exc).__name__}")
    for key in ("type", "date", "tags"):
        if not re.search(rf"(?mi)^{key}:", fmtext):
            issues.append(f"missing frontmatter key: {key}")
    # The spec says `ai-first: true`, not merely that the key exists: a note
    # flipped to false is exactly the silent opt-out the rule forbids.
    if not re.search(r"(?mi)^ai-first:", fmtext):
        issues.append("missing frontmatter key: ai-first")
    elif not re.search(r"(?mi)^ai-first:\s*(true|yes)\s*$", fmtext):
        issues.append("ai-first must be true")
    preambles = list(_PREAMBLE_RE.finditer(note_body))
    if not preambles:
        issues.append(f"missing '## {_PREAMBLE_HEADING}' preamble")
        # Report duplicate H2 headings even when the preamble is missing.
    else:
        after = note_body[preambles[0].end():]
        first_line = next((ln.strip() for ln in after.splitlines() if ln.strip()), "")
        if not first_line.lstrip(">").strip() or first_line.startswith("##"):
            issues.append("future-agent preamble is empty")
        duplicate_count, cursor = 1, preambles[0].end()
        while True:
            remainder = note_body[cursor:].lstrip("\r\n \t")
            repeated = _PREAMBLE_RE.match(remainder)
            if not repeated:
                break
            duplicate_count += 1
            cursor = len(note_body) - len(remainder) + repeated.end()
        if duplicate_count > 1:
            issues.append(f"duplicate future-agent preambles: found {duplicate_count}")
    issues.extend(_duplicate_h2_issues(note_body))
    return issues


def _refuse_if_invalid(rel: str, text: str, *, previous_text: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Fail closed on NEW structural damage, not on damage that already exists.

    A note with a duplicate H2 (or a missing preamble) used to be permanently
    unwritable — even a repair was refused, so the nightly job split the fact
    into a second note instead. Now a write is allowed when its issues are a
    subset of the issues the note already had: repairs and appends work, new
    damage is still refused.
    """
    issues = _structural_issues(rel, text)
    if not issues:
        return None
    if previous_text is not None:
        def _key(issue: str) -> str:
            return re.sub(r"\s*found\s+\d+\s*$", "", issue)

        def _sev(issue: str) -> int:
            m = re.search(r"found\s+(\d+)\s*$", issue)
            return int(m.group(1)) if m else 1

        before: Dict[str, int] = {}
        for issue in _structural_issues(rel, previous_text):
            k = _key(issue)
            before[k] = max(before.get(k, 0), _sev(issue))
        after: Dict[str, int] = {}
        for issue in issues:
            k = _key(issue)
            after[k] = max(after.get(k, 0), _sev(issue))
        # Ayni sorunun siddeti artmiyorsa gec: onarim ve normal ekleme serbest.
        if all(n <= before.get(k, 0) for k, n in after.items()):
            # Use the same heading normalization as the validator.
            old_h, new_h = _h2_counts((_split_frontmatter(previous_text)[1])), _h2_counts((_split_frontmatter(text)[1]))
            # Only an increase in duplicate headings makes this issue worse.
            if all(n <= max(old_h.get(k, 0), 1) for k, n in new_h.items()):
                return None
    return {
        "error": f"refusing to write {rel}: AI-first structure is invalid (nothing was written)",
        "issues": issues,
        "written": False,
    }


# ---- temporal (line-date) diagnostics ------------------------------------------ _TEMPORAL_RULE_APPLIED
# The vault records WHEN a note was written, not when each line was. A bullet's
# own date is the only provenance an MCP-only agent can read, because read_note
# and search return file text and no filesystem metadata. These helpers are
# DIAGNOSTIC ONLY: they never block a write and never rewrite a note.
_DATE_END_RE = re.compile(
    r"\((\d{4}-\d{2}(?:-\d{2})?)(?:\s*(?:->|\u2192)\s*(\d{4}-\d{2}(?:-\d{2})?))?[^)]*\)[.!]?\s*$")
_CLOSED_EVENT_RE = re.compile(
    r"\(\d{4}-\d{2}(?:-\d{2})?\s*(?:->|\u2192)\s*\d{4}-\d{2}(?:-\d{2})?[^)]*\)[.!]?\s*$")
_VOLATILE_HINTS = re.compile(
    r"\b(şu an\w*|şimdi\w*|son dönemde|yakın zamanda|bugün|dün|bu hafta|"
    r"geçen\s+(?:hafta|ay|sene|yıl)|önceki\s+(?:gün|hafta|ay|yıl)|"
    r"\d+\s+(?:gün|hafta|ay|yıl|sene)\s+önce|\d+\s+yaşında|"
    r"devam ediyor|kullanıyor|arıyor|bekliyor|görünüyor\w*|kotas?\w*)\b|"
    r"(?:\b\d+(?:[.,]\d+)?\s*(?:kg|TL|USD|EUR)\b|%\s*\d+|\d+\s*%)", re.I)
_STABLE_HINTS = re.compile(r"\b(doğum\w*|kan grubu|mezun\w*|alerji\w*|seri no|kimlik no)\b", re.I)


def _temporal_scan(body: str, limit: int = 5) -> Dict[str, Any]:
    """Count dated vs undated-but-volatile bullets. Never raises, never blocks."""
    fence = False
    dated = 0
    undated = 0
    samples: List[str] = []
    for line in (body or "").splitlines():
        s = line.strip()
        if s.startswith("```"):
            fence = not fence
            continue
        if fence or not s.startswith(("- ", "* ")):
            continue
        if _DATE_END_RE.search(s):
            dated += 1
        elif _VOLATILE_HINTS.search(s) and not _STABLE_HINTS.search(s):
            undated += 1
            if len(samples) < limit:
                samples.append(s[:120])
    return {"dated": dated, "undated_volatile": undated, "samples": samples}

_MAX_ALIASES = 5


def _clean_aliases(title: str, aliases: Optional[List[str]]) -> List[str]:
    """Remove aliases matching the folded title and aliases under three characters.

    Deduplicate aliases while preserving their order and cap the result."""
    if not aliases:
        return []
    t_low = _fold(title or "")
    out: List[str] = []
    seen = set()
    for raw in aliases:
        a = str(raw or "").strip().strip("'\"")
        a = re.sub(r"\s+", " ", a)
        if len(a) < 3:
            continue
        key = _fold(a)
        if not key or key == t_low or key in seen:
            continue
        seen.add(key)
        out.append(a)
        if len(out) >= _MAX_ALIASES:
            break
    return out


def _shingles(text: str, n: int = 3) -> set:
    """Return word n-grams without stopwords for Jaccard comparison."""
    words = [w for w in re.findall(r"[a-z0-9]+", _fold(text)) if len(w) > 2 and w not in _STOPWORDS]
    if len(words) < n:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


_STRICT_DUP = os.environ.get("OBSIDIAN_STRICT_DUPLICATE_GUARD", "1") != "0"
_DUPLICATE_METADATA = {"title", "aliases", "ai-first", "date", "tags", "status", "type", "source", "permalink"}
_DOCUMENT_TITLE_RE = re.compile(r"^#[ \t]+(.+?)[ \t]*$")


def _duplicate_content(text: str, title: str) -> tuple[str, tuple[str, ...]]:
    """Compare complete Markdown, ignoring the document title and generated metadata."""
    fields, body, _ = _split_frontmatter(text)
    metadata = re.split(r"(?m)(?=^[^\s:#][^:\n]*:)", "\n".join(fields))
    scope = tuple(sorted(block.strip() for block in metadata if block.strip()
                         and block.partition(":")[0].casefold() not in _DUPLICATE_METADATA))
    body = _nfc(body).strip("\n")

    def drop_title(content: str) -> str:
        first, _, rest = content.partition("\n")
        match = _DOCUMENT_TITLE_RE.fullmatch(first)
        if match and _fold(match.group(1)) == _fold(title):
            return rest.lstrip("\n")
        return content

    body = drop_title(body)
    preamble = _PREAMBLE_RE.match(body)
    if preamble:
        body = body[preamble.end():].lstrip("\n")
        parts = re.split(r"\n[ \t]*\n", body, maxsplit=1)
        if len(parts) == 2 and parts[0] and all(
            not line.lstrip().startswith(("#", "```", "~~~")) for line in parts[0].splitlines()
        ):
            # save_note may place the document title after the opening summary.
            body = f"{parts[0]}\n\n{drop_title(parts[1])}".rstrip("\n")
    return body, scope


def _title_references(title: str) -> tuple[str, ...]:
    """Retain explicit identifiers, years and dates that can differentiate records."""
    return (*_IDENTIFIER_RE.findall(_fold(title)), *re.findall(r"\d+(?:[./-]\d+)*", title))


def _duplicate_scan(vault: Path, title: str, body: str, *,
                    exclude: str = "", aliases: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Collect content matches and advisory title, alias and overlap signals."""
    t_low = _fold(title)
    content, scope = _duplicate_content(body, title)
    references = _title_references(title)
    new_sh = _shingles(content[:1200])
    alias_keys = {_fold(a) for a in (aliases or []) if a}
    out: List[Dict[str, Any]] = []
    for note in _scan_notes(vault, strict=True):
        md, rel = note.path, note.relative
        if rel == exclude:
            continue
        entry = _scan_entry(note, vault)
        if entry is None:
            raise OSError("duplicate scan: unreadable note")
        # Search can use a bounded preview. A duplicate check still rejects a
        # source that cannot be decoded in full, as it did before the read cap.
        text = entry.text if entry.fingerprint is not None else _read_safe(md, limit=_MAX_FILE_BYTES)
        if text is None:
            raise OSError("duplicate scan: unreadable note")
        stem_fold = _fold(md.stem)
        note_aliases = {_fold(a) for a in _frontmatter_aliases(text) if a}
        fields, _, _ = _split_frontmatter(text)
        declared = next((_alias_text(line.partition(":")[2]) for line in fields
                         if line.lower().startswith("title:")), "")
        _no_code = re.sub(r"```.*?```", "", text, flags=re.S)
        _h1 = re.search(r"^#\s+(.+)$", _no_code, re.M)
        h1 = _h1.group(1).strip() if _h1 else ""
        h1_fold = _fold(h1)
        names = {stem_fold, h1_fold, _fold(declared), *note_aliases}
        alias_hit = bool((t_low and t_low in names) or (alias_keys & names))
        cand_pairs = [
            (cand_name, difflib.SequenceMatcher(None, t_low, cand_name).ratio())
            for cand_name in (stem_fold, h1_fold, _fold(declared))
            if cand_name
        ] if t_low else []
        best_cand, best_title_sim = max(cand_pairs, key=lambda pair: pair[1], default=("", 0.0))
        # Entity-masked similarity: two different subtopics of the same project
        # (e.g. "CM1B Benchmark Results" vs "CM1B Installer Notes") should not be
        # flagged as title duplicates merely because they share a leading project token.
        t_sim = best_title_sim
        if t_sim >= 0.75 and not alias_hit and best_cand:
            t_words = re.findall(r"[a-z0-9]+", t_low)
            c_words = re.findall(r"[a-z0-9]+", best_cand)
            if len(t_words) >= 2 and len(c_words) >= 2 and t_words[0] == c_words[0]:
                rem_t = " ".join(t_words[1:])
                rem_c = " ".join(c_words[1:])
                if rem_t and rem_c:
                    rem_sim = difflib.SequenceMatcher(None, rem_t, rem_c).ratio()
                    if rem_sim < 0.55:
                        t_sim = min(t_sim, round(rem_sim, 2))
        previous_title = h1 or declared or md.stem
        previous_content, previous_scope = _duplicate_content(text, previous_title)
        sh = _shingles(previous_content[:1200])
        jac = (len(new_sh & sh) / len(new_sh | sh)) if (new_sh and sh) else 0.0
        if not (h1 or declared) and rel.startswith(f"{_NOTES_DIR}/"):
            previous_title = re.sub(r"^\d{4}-\d{2}-\d{2} - ", "", previous_title)
        previous_references = _title_references(previous_title)
        same_content = bool(content.strip() and content == previous_content and scope == previous_scope
                            and (not references or not previous_references or references == previous_references)
                            and not getattr(text, "read_truncated", False))
        if same_content or alias_hit or t_sim >= 0.75 or jac >= 0.30:
            out.append({
                "path": rel, "title": md.stem,
                "title_similarity": round(t_sim, 2),
                "body_overlap": round(jac, 2),
                "alias_match": alias_hit,
                "_tier1": same_content,
            })
    out.sort(key=lambda r: (r["_tier1"], r["alias_match"], r["title_similarity"] + r["body_overlap"]),
             reverse=True)
    return out[:5]


def _duplicate_gate(vault: Path, title: str, body: str, exclude: str,
                    aliases: Optional[List[str]], allow_duplicate: bool) -> Dict[str, Any]:
    """Block confirmed copies and report similarities for review."""
    try:
        cands = _duplicate_scan(vault, title, body, exclude=exclude, aliases=aliases)
    except Exception as exc:
        return {"blocked": True, "written": False, "scan_error": type(exc).__name__,
                "duplicate_candidates": [], "error": "duplicate scan incomplete; nothing was written"}
    public = [{k: v for k, v in c.items() if not k.startswith("_")} for c in cands]
    warn = [c for c, match in zip(public, cands, strict=True)
            if match["_tier1"] or c["alias_match"] or c["title_similarity"] >= 0.75 or c["body_overlap"] >= 0.45]
    if _STRICT_DUP and not allow_duplicate and cands and cands[0]["_tier1"]:
        top = public[0]
        return {
            "error": ("refusing to write: this note duplicates an existing one "
                      f"({top['path']}); read it and update it instead"),
            "written": False,
            "blocked": True,
            "duplicate_candidates": public[:3],
            "hint": ("Read the existing note with obsidian_read_note and update it with "
                     "obsidian_update_note. Use allow_duplicate=true only for a distinct topic."),
        }
    return {"candidates": warn or None}


@_write_history.tracked
def save_note(
    title: str,
    content: str,
    *,
    note_type: str = "note",
    tags: Optional[List[str]] = None,
    path: Optional[str] = None,
    summary: Optional[str] = None,
    set_fields: Optional[Dict[str, str]] = None,
    aliases: Optional[List[str]] = None,
    project: Optional[str] = None,
    relations: Optional[List[Dict[str, str]]] = None,
    allow_duplicate: bool = False,
    review_similar: bool = False,
    _live_capture: bool = False,
) -> Dict[str, Any]:
    """Write an AI-first note to Inbox or an explicit vault-relative path.

    The aliases provide alternate search terms in frontmatter. Supply
    allow_duplicate to override the duplicate gate for a distinct topic."""
    vault = resolve_vault()
    title = (title or "").strip()
    content = (content or "").strip()
    if not title or not content:
        return {"error": "title and content are required"}
    note_type = (note_type or "note").strip() or "note"
    tags = [str(t) for t in (tags or [note_type])]

    date = datetime.now().strftime("%Y-%m-%d")
    if path:
        requested = path.strip()
        target = _resolve_in_vault(vault, requested)
        if target is None:
            return {"error": "path is outside the vault"}
        if target.suffix.lower() != ".md":
            return {"error": "path must end in .md"}
        if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
            return {"error": "path is in a protected directory"}
    else:
        inbox = vault / _NOTES_DIR
        target = _resolve_in_vault(vault, f"{_NOTES_DIR}/{date} - {_inbox_name(title, date)}.md")
        if target is None:
            return {"error": "capture path is outside the vault or uses a link", "written": False}

    rel = target.relative_to(vault).as_posix()
    try:
        _require_writable(vault, rel, "")
        note_body = _prepare_note_content(content, summary)
    except ValueError as exc:
        return {"error": str(exc), "written": False}
    fm_lines = [
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"type: {_yaml_scalar(note_type)}",
        f"date: {date}",
        "tags:",
        *(f"  - {_yaml_scalar(t)}" for t in tags),
        "ai-first: true",
        "source: mcp",
    ]
    clean_aliases = _clean_aliases(title, aliases)
    if clean_aliases:
        fm_lines += ["aliases:", *("  - " + json.dumps(a, ensure_ascii=False) for a in clean_aliases)]
    extra_fields: Dict[str, str] = {}
    if set_fields:
        extra_fields = {
            str(k).strip(): str(v).strip()
            for k, v in set_fields.items()
            if str(k).strip() and str(k).strip().lower() not in ("tags", "aliases")
        }
    try:
        validated_rel_additions = _format_curation_links(vault, rel, extra_fields, project, relations)
    except (OSError, ValueError) as exc:
        return {"error": str(exc), "written": False}
    if extra_fields:
        try:
            fm_lines = _apply_fields(fm_lines, extra_fields)
        except ValueError as exc:
            return {"error": str(exc), "written": False}
    if validated_rel_additions:
        skip_parents = [v for k, v in extra_fields.items() if k.lower() in ("project", "parent")]
        try:
            note_body, _ = _knowledge_schema.merge_managed_relations(
                note_body, validated_rel_additions, skip_part_of_targets=skip_parents,
            )
        except ValueError as exc:
            return {"error": str(exc), "written": False}
    body = "---\n" + "\n".join(fm_lines) + "\n---\n\n" + note_body
    # B7: the filename is date + slug, so a second save with the same title on
    # the same day used to overwrite the first with no error and no backup.
    # Refuse and point at the tool that can actually edit an existing note.
    exists_err = {
        "error": (
            f"a note already exists at {rel}; "
            "use obsidian_update_note to append to it, or save under a different title"
        )
    }
    if target.exists():
        return exists_err
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # Same shapes as move_note (#368): a parent that is an existing file
        # raises FileExistsError, an ancestor that is one NotADirectoryError.
        return {"error": f"could not create the note folder: {exc}"}
    action = "save" if path else "capture"
    first_src = next(
        (ln for ln in note_body.splitlines() if ln.strip() and not ln.strip().startswith("##")),
        content.split("\n", 1)[0],
    )
    first = re.sub(r"\s+", " ", first_src).strip()[:140]
    tag_note = f" (tags: {', '.join(tags)})" if tags else ""
    with _vault_lock(vault):
        if target.exists():
            return exists_err
        # Check duplicates before the write to avoid creating orphaned copies.
        gate = _duplicate_gate(vault, title, body, rel, clean_aliases, allow_duplicate)
        if gate.get("blocked"):
            return gate
        if review_similar and gate.get("candidates"):
            return {"blocked": True, "written": False, "duplicate_candidates": gate["candidates"]}
        refusal = _validate_final_document(vault, rel, body) or _refuse_if_invalid(rel, body)
        if refusal:
            return refusal
        try:
            verified = _write_atomic(target, body, create_only=True)
        except FileExistsError:
            return exists_err
        if not verified:
            return _unverified_write(rel)
        result: Dict[str, Any] = {"saved": rel, "rev": _text_rev(body)}
        result.update(_bookkeep(vault, action, rel, f"{title[:80]} -> [[{rel[:-3]}]]{tag_note}" + (" | allow_duplicate=true" if allow_duplicate else ""),
                                live_capture=_live_capture,
                                summary=f"`type: {note_type}`, {action}d {datetime.now().strftime('%Y-%m-%d %H:%M')} through the MCP server. {first}"))
    if summary is not None and _PREAMBLE_RE.search(content):
        result["preamble_warning"] = (
            "embedded preamble plus explicit summary; preserve details, review repeated prose; send body only"
        )
    actual_type = next((str(v).strip() for k, v in (set_fields or {}).items()
                        if str(k).strip() == "type"), note_type)
    result["type"] = actual_type
    expected = {"people": "person", "projects": "project", "decisions": "decision",
                "concepts": "concept", "research": "research"}.get(PurePosixPath(rel).parent.name)
    if actual_type == "note" and expected:
        result["classification_warning"] = f"generic type: note in {expected} folder; verify explicit type"
    dupes = gate.get("candidates") if isinstance(gate, dict) else None
    if dupes:
        result["duplicate_candidates"] = dupes
        result["duplicate_warning"] = (
            "Review the similar notes with obsidian_read_note. For the same topic, update the "
            "existing note and mark this new one as superseded."
        )
    _temporal = _temporal_scan(body)
    if _temporal["undated_volatile"]:
        result["temporal"] = _temporal
    if not _live_capture and not _is_bookkeeping_surface(rel):
        try:
            graph = _save_graph_hints(vault, rel, title, body, aliases=clean_aliases) or {}
            for gkey in ("related_notes", "possible_related", "canonical_candidates",
                         "graph_hint", "fragmentation_warning"):
                if gkey in graph:
                    result[gkey] = graph[gkey]
        except Exception as exc:
            result["graph_hint_error"] = type(exc).__name__
    return result


def capture_idea(text: str, *, tags: Optional[List[str]] = None) -> Dict[str, Any]:
    """Quick idea capture: a lightweight idea note (type: idea) to the Inbox."""
    text = (text or "").strip()
    if not text:
        return {"error": "text is required"}
    title = text.split("\n", 1)[0][:60]
    return save_note(title, text, note_type="idea", tags=tags or ["idea", "capture"])


@_write_history.tracked
def update_note(
    rel: str,
    *,
    append: Optional[str] = None,
    heading: Optional[str] = None,
    set_fields: Optional[Dict[str, str]] = None,
    expected_rev: Optional[str] = None,
    aliases: Optional[List[str]] = None,
    project: Optional[str] = None,
    relations: Optional[List[Dict[str, str]]] = None,
    protect_external: bool = True,
    _field_change: Optional[tuple[str, str]] = None,
) -> Dict[str, Any]:
    """Guarded edit of an EXISTING vault note.

    Deliberately conservative: it appends a section and/or merges scalar
    frontmatter fields, preserving the rest of the note verbatim. The internal
    archive writer may also refresh one revision-pinned field in that same
    tracked transaction. It never creates a note (use save_note) or touches list
    frontmatter (e.g. `tags:` blocks), and refuses paths outside the vault or in
    protected dirs. Every update stamps `updated: <today>` for provenance.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    rel = target.relative_to(vault).as_posix()
    if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
        return {"error": "path is in a protected directory"}
    text = _read_safe(target)
    if text is None:
        return {"error": f"not found: {rel} (update_note only edits existing notes)"}
    if getattr(text, "read_truncated", False):
        return {"error": "refusing to update from truncated text", "read_truncated": True,
                "written": False}
    try:
        _require_writable(vault, rel, text)
    except ValueError as exc:
        return {"error": str(exc), "written": False}
    if not append and not set_fields and not aliases and not project and not relations:
        return {"error": "nothing to update: provide append, set_fields, aliases, project and/or relations"}

    fm_lines, body, _ = _split_frontmatter(text)
    fields = {str(k): str(v) for k, v in (set_fields or {}).items()
              if str(k).lower() not in ("tags", "aliases")}
    existing_fm_pre = _knowledge_schema.parse_frontmatter_scalars(text)
    has_existing_supersedes = bool(
        existing_fm_pre.get("supersedes")
        or list(_knowledge_schema.frontmatter_values(fm_lines, {"supersedes"}))
    )
    try:
        validated_rel_additions = _format_curation_links(
            vault, rel, fields, project, relations, has_existing_supersedes=has_existing_supersedes,
        )
        if append:
            _knowledge_schema.managed_blocks(body.splitlines(), require_closed=True)
    except (OSError, ValueError) as exc:
        return {"error": str(exc), "written": False}
    project_changed = any(v != existing_fm_pre.get(k.lower()) for k, v in fields.items()
                          if k.lower() in {"project", "parent", "supersedes"})
    fields.setdefault("updated", datetime.now().strftime("%Y-%m-%d"))
    try:
        fm_lines = _apply_fields(fm_lines, fields)
    except ValueError as exc:
        return {"error": str(exc), "written": False}
    if aliases:
        # Merge new aliases into the existing YAML list.
        merged = _clean_aliases(target.stem, list(_frontmatter_aliases(text)) + list(aliases))
        if merged:
            head, rest = [], []
            skipping = False
            for line in fm_lines:
                if re.match(r"^aliases:\s*", line, re.I):
                    skipping = True
                    continue
                if skipping and re.match(r"^\s*-\s+", line):
                    continue
                skipping = False
                rest.append(line)
            fm_lines = rest + ["aliases:", *("  - " + json.dumps(a, ensure_ascii=False) for a in merged)]

    norm_body = body.replace("\r\n", "\n").replace("\r", "\n")
    if _field_change is not None:
        old, new = _field_change
        lines = norm_body.split("\n")
        if (not _normalize_rev(expected_rev) or not append or not heading or lines.count(old) != 1
                or not new or len(new.splitlines()) != 1 or "\n" in new or "\r" in new):
            return {"error": "cannot verify current field", "written": False}
        lines[lines.index(old)] = new
        norm_body = "\n".join(lines)
    new_body = norm_body
    append_present = False
    section_action: Optional[str] = None
    deduped_lines = 0
    section_warning: Optional[str] = None
    if append:
        norm_append = append.replace("\r\n", "\n").replace("\r", "\n")
        if heading:
            merged = _merge_section_append(norm_body, heading, norm_append)
            if merged.get("error"):
                return {"error": merged["error"], "written": False}
            new_body = merged["body"]
            section_action = merged["action"]
            deduped_lines = int(merged.get("deduped_lines", 0))
            section_warning = merged.get("warning")
            append_present = section_action == "noop"
        else:
            section = norm_append.strip()
            tail = norm_body.rstrip()
            append_present = tail == section or tail.endswith("\n\n" + section)
            if not append_present:
                new_body = tail + f"\n\n{section}\n"

    relations_added = 0
    if validated_rel_additions:
        existing_fm = _knowledge_schema.parse_frontmatter_scalars(text)
        skip_parents = [
            v for v in (
                fields.get("project"), fields.get("parent"),
                existing_fm.get("project"), existing_fm.get("parent"),
            ) if v
        ]
        try:
            new_body, relations_added = _knowledge_schema.merge_managed_relations(
                new_body, validated_rel_additions, skip_part_of_targets=skip_parents,
            )
        except ValueError as exc:
            return {"error": str(exc), "written": False}

    norm_fm = "\n".join(line.rstrip("\r") for line in fm_lines).strip("\n")
    out_norm = "---\n" + norm_fm + "\n---\n\n" + new_body.lstrip("\n")
    with _vault_lock(vault):
        if not _unchanged_since(target, text):
            return {"error": f"{rel} {_NOTE_CHANGED_HINT}"}
        exp = _normalize_rev(expected_rev)
        if exp:
            cur_rev = _text_rev(text)
            if not cur_rev:
                return {"error": f"could not read {rel} to verify revision"}
            if cur_rev != exp:
                return {"error": f"stale revision: {rel} changed since it was read — re-read and retry",
                        "rev": cur_rev}
        if (((not append or append_present) and not set_fields and not aliases and not project_changed and relations_added == 0)
                or out_norm == text):
            noop_res: Dict[str, Any] = {
                "noop": True, "written": False, "path": rel, "rev": _text_rev(text),
                "reason": "requested exact update is already present",
            }
            if section_action is not None:
                noop_res["section_action"] = section_action
            if deduped_lines:
                noop_res["deduped_lines"] = deduped_lines
            return noop_res
        refusal = _refuse_if_invalid(rel, out_norm, previous_text=text)
        if refusal:
            return refusal
        refusal = _validate_final_document(vault, rel, out_norm, previous=text)
        if refusal:
            return refusal
        verified = _write_atomic(target, _preserve_encoding(target, out_norm))
        if not verified:
            return _unverified_write(rel)
        out: Dict[str, Any] = {"updated": rel, "set": sorted(fields.keys()), "appended": bool(append),
                               "rev": _text_rev(out_norm)}
        if relations_added:
            out["relations_added"] = relations_added
        if section_action is not None:
            out["section_action"] = section_action
        if deduped_lines:
            out["deduped_lines"] = deduped_lines
        if section_warning:
            out["warning"] = section_warning
        out.update(_bookkeep(vault, "update", rel, f"[[{rel[:-3]}]] " + ("appended" if append else "fields set: " + ", ".join(sorted(fields.keys())))))
    # Surface a retrieval-affecting change instead of making it silent: a status
    # in _STALE_STATUSES multiplies this note's score in every future search.
    new_status = _fold(str(fields.get("status", "")).strip())
    if new_status in _STALE_STATUSES:
        out["faded"] = (
            f"status '{new_status}' de-ranks this note in all future vault search "
            f"(score x{_STATUS_FADE}). Set it only if the note no longer holds."
        )
    _temporal = _temporal_scan(append or "")
    if _temporal["undated_volatile"]:
        out["temporal"] = _temporal
    return out


@_write_history.tracked
def replace_text(rel: str, old_text: str, new_text: str, *, expected_rev: Optional[str] = None,
                 expected_replacements: int = 1, _live_capture: bool = False,
                 protect_external: bool = True) -> Dict[str, Any]:
    """Replace an exact count of non-overlapping matches atomically.

    This is the MCP equivalent of a guarded patch. Requiring an exact unique
    anchor prevents a stale Codex context from rewriting the wrong occurrence,
    while still allowing repairs that append-only update_note cannot express.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    if not old_text:
        return {"error": "old_text must not be empty"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    rel = target.relative_to(vault).as_posix()
    if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
        return {"error": "path is in a protected directory"}
    text = _read_safe(target)
    if text is None:
        return {"error": f"not found: {rel}"}
    if getattr(text, "read_truncated", False):
        return {"error": "refusing to replace from truncated text", "read_truncated": True,
                "written": False}
    try:
        _require_writable(vault, rel, text)
    except ValueError as exc:
        return {"error": str(exc), "written": False}
    if type(expected_replacements) is not int or expected_replacements < 1:
        return {"error": "expected_replacements must be a positive integer"}
    if expected_replacements > 1 and not _normalize_rev(expected_rev):
        return {"error": "expected_rev is required for multiple replacements"}
    old_text = old_text.replace("\r\n", "\n").replace("\r", "\n")
    new_text_norm = new_text.replace("\r\n", "\n").replace("\r", "\n")
    count = text.count(old_text)
    if count != expected_replacements:
        wanted = "once" if expected_replacements == 1 else f"{expected_replacements} times"
        return {"error": f"old_text must match exactly {wanted}; found {count} matches"}
    projected_chars = len(text) + count * (len(new_text_norm) - len(old_text))
    if projected_chars > _MAX_FILE_BYTES:
        return {
            "error": f"replacement would exceed max editable note size ({_MAX_FILE_BYTES} chars)",
            "written": False,
        }
    with _vault_lock(vault):
        if not _unchanged_since(target, text):
            return {"error": f"{rel} {_NOTE_CHANGED_HINT}"}
        exp = _normalize_rev(expected_rev)
        if exp:
            cur_rev = _text_rev(text)
            if not cur_rev:
                return {"error": f"could not read {rel} to verify revision"}
            if cur_rev != exp:
                return {"error": f"stale revision: {rel} changed since it was read — re-read and retry",
                        "rev": cur_rev}
        replaced = text.replace(old_text, new_text_norm, count)
        if len(replaced) > _MAX_FILE_BYTES:
            return {
                "error": f"replacement would exceed max editable note size ({_MAX_FILE_BYTES} chars)",
                "written": False,
            }
        if _live_capture:
            if not exp or text != old_text or not _is_live_capture_path(rel):
                return {"blocked": True, "written": False}
            fields, _, _ = _split_frontmatter(replaced)
            title = json.loads(fields[0].partition(":")[2])
            gate = _duplicate_gate(vault, title, replaced, rel, None, False)
            if gate.get("blocked") or gate.get("candidates"):
                return {"blocked": True, "written": False}
        refusal = _refuse_if_invalid(rel, replaced, previous_text=text)
        if refusal:
            return refusal
        refusal = _validate_final_document(vault, rel, replaced, previous=text)
        if refusal:
            return refusal
        verified = _write_atomic(target, _preserve_encoding(target, replaced))
        if not verified:
            return _unverified_write(rel)
        result: Dict[str, Any] = {"updated": rel, "replacements": count, "rev": _text_rev(replaced)}
        result.update(_bookkeep(vault, "edit", rel, f"[[{rel[:-3]}]] text replaced", live_capture=_live_capture))
        _after = _read_safe(target) or ""
    _temporal = _temporal_scan(new_text)
    _closed = [l.strip()[:120] for l in old_text.splitlines()
               if _CLOSED_EVENT_RE.search(l.strip())]
    if _closed:
        _gone = [l for l in _closed if l not in _after]
        if _gone:
            _temporal["closed_events_removed"] = _gone[:5]
    if _temporal["undated_volatile"] or _temporal.get("closed_events_removed"):
        result["temporal"] = _temporal
    return result


_MOVE_LINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_MOVE_CODE_RE = re.compile(r"(```.*?```|`[^`\n]*`)", re.S)


def _plan_move_links(vault, old_rel, new_rel, *, after_move=False):
    """Render repairs against original identities before creating the destination."""
    new_noext = new_rel[:-3]
    new_stem = new_noext.rsplit("/", 1)[-1]
    entries = sorted(_scan_notes(vault, strict=True), key=lambda n: n.relative)
    paths, names = {}, {}
    policy = _protection_policy(vault)
    for entry in entries:
        relative = entry.relative
        _index_link_note(old_rel if relative == new_rel else relative, paths, names,
                         _frontmatter_aliases(_read_safe(entry.path, limit=8000) or ""))
    new_stem_collision = bool(names.get(_link_key(new_rel).rsplit("/", 1)[-1], set()) - {old_rel})
    changed_folder = posixpath.dirname(old_rel) != posixpath.dirname(new_rel)

    changes, failed = {}, []
    for entry in entries:
        candidate, rel = entry.path, entry.relative
        if after_move and rel == old_rel:
            continue
        if _resolve_in_vault(vault, rel) is None:
            failed.append(rel)
            continue
        parts = [x.lower() for x in rel.split("/")]
        if any(x.startswith(".") for x in rel.split("/")[:-1]):
            continue
        if set(parts) & {d.lower() for d in _PROTECTED_WRITE_DIRS}:
            continue
        if rel.endswith(".excalidraw.md"):
            continue
        try:
            text = candidate.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            failed.append(rel)
            continue
        if _knowledge_schema.is_external_managed(rel, text, policy):
            continue
        hits = [0]
        original_rel = old_rel if rel == new_rel else rel
        if rel == old_rel:
            rel = new_rel

        def _sub(m):
            inner = m.group(1)
            target, alias_sep, alias = inner.partition("|")
            escaped = target.endswith("\\")
            if escaped:
                target = target[:-1]
            anchor = ""
            if "#" in target:
                target, _, anchor_part = target.partition("#")
                anchor = "#" + anchor_part
            candidates = _link_targets(target, paths, names, original_rel)
            if len(candidates) != 1:
                return m.group(0)
            linked, = candidates
            key = _link_key(target)
            if linked == old_rel:
                if "/" not in key and not new_stem_collision:
                    if key == _link_key(new_rel).rsplit("/", 1)[-1]:
                        return m.group(0)
                    replacement = new_stem
                else:
                    replacement = _qualified_move_link(new_noext, rel)
            elif rel == new_rel and changed_folder and key.startswith(("./", "../")):
                replacement = _qualified_move_link(linked[:-3], rel)
            else:
                return m.group(0)
            hits[0] += 1
            return ("[[" + replacement + anchor + ("\\" if escaped else "")
                    + (alias_sep + alias if alias_sep else "") + "]]")

        lines = text.splitlines(keepends=True)
        for i, line in _knowledge_schema.markdown_lines(lines):
            segments = _MOVE_CODE_RE.split(line)
            for idx in range(0, len(segments), 2):
                segments[idx] = _MOVE_LINK_RE.sub(_sub, segments[idx])
            lines[i] = "".join(segments)
        new_text = "".join(lines)
        if hits[0] and new_text != text:
            changes[rel] = (text, new_text, hits[0])
    return changes, failed


def _rewrite_links_for_move(vault: Path, old_rel: str, new_rel: str, *, progress=None, plan=None):
    """Apply only the preflighted edits whose source revisions still match."""
    changed, failed = (progress["links_updated"], progress["failed_links"]) if progress is not None else ([], [])
    if plan is None:
        plan, skipped = _plan_move_links(vault, old_rel, new_rel, after_move=True)
        failed.extend(skipped)
    for rel, (text, new_text, hits) in plan.items():
        try:
            candidate = _resolve_in_vault(vault, rel)
            _require_writable(vault, rel, text, new_text)
            if candidate is None or not _unchanged_since(candidate, text):
                failed.append(rel)
                continue
            if not _write_atomic(candidate, _preserve_encoding(candidate, new_text)):
                failed.append(rel)
                continue
        except (OSError, ValueError):
            failed.append(rel)
            continue
        except Exception:
            failed.append(rel)
            raise
        changed.append({"path": rel, "links": hits})
    return changed, failed


def _qualified_move_link(target, source):
    if "/" in target:
        return target
    relative = posixpath.relpath(target, posixpath.dirname(source) or ".")
    return relative if relative.startswith("../") else "./" + relative


@_write_history.tracked
def move_note(source: str, destination: str, *, expected_rev: Optional[str] = None,
              protect_external: bool = True) -> Dict[str, Any]:
    """Move one note inside the vault without overwriting anything."""
    vault = resolve_vault()
    src = _resolve_in_vault(vault, (source or "").strip())
    dst = _resolve_in_vault(vault, (destination or "").strip())
    if src is None or dst is None:
        return {"error": "source and destination must stay inside the vault"}
    if src.suffix.lower() != ".md" or dst.suffix.lower() != ".md":
        return {"error": "source and destination must be markdown notes"}
    for target in (src, dst):
        if {p.lower() for p in target.relative_to(vault).parts} & _PROTECTED_WRITE_DIRS:
            return {"error": "source or destination is in a protected directory"}
    with _vault_lock(vault):
        if not src.is_file():
            return {"error": f"not found: {source}"}
        old_rel = src.relative_to(vault).as_posix()
        new_rel = dst.relative_to(vault).as_posix()
        source_text = _read_safe(src)
        if source_text is None or getattr(source_text, "read_truncated", False):
            return {"error": "could not read full source to verify move", "source_removed": False}
        try:
            _require_writable(vault, old_rel, source_text)
            _require_writable(vault, new_rel, source_text)
        except ValueError as exc:
            return {"error": str(exc), "source_removed": False, "written": False}
        exp = _normalize_rev(expected_rev)
        if exp:
            cur_rev = _text_rev(source_text)
            if not cur_rev:
                return {"error": f"could not read {source} to verify revision"}
            if cur_rev != exp:
                return {"error": f"stale revision: {source} changed since it was read — re-read and retry",
                        "rev": cur_rev}
        if dst.exists():
            return {"error": f"destination already exists: {destination}"}
        try:
            plan, skipped = _plan_move_links(vault, old_rel, new_rel)
            _, final_text, moved_hits = plan.pop(new_rel, (None, source_text, 0))
            refusal = _validate_final_document(vault, new_rel, final_text, previous=source_text,
                                                moved_from=old_rel, rewrites=plan)
            if refusal:
                return {**refusal, "source_removed": False}
            dst.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # A parent that is an existing file raises FileExistsError, an ancestor
            # that is one raises NotADirectoryError; neither may escape the tool.
            return {"error": f"could not create the destination folder: {exc}"}
        # A preflight exists() check followed by os.replace() has a race: another
        # writer can create the destination between them and be overwritten. So the
        # destination is created with O_CREAT | O_EXCL, which fails if it exists in
        # the same syscall. It is a new file, never a hard link to the source: cloud
        # sync clients (OneDrive, Dropbox, iCloud) track files by identity, and on
        # OneDrive a brief shared inode left two notes with swapped contents (#324). The
        # source is removed only after the copy reads back byte for byte and the
        # source still holds what was copied; on any failure the half-made
        # destination is removed only if it is still the file this call created.
        try:
            original_data = src.read_bytes()
            if original_data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n") != source_text:
                return {"error": "source changed before copy; re-read and retry", "source_removed": False}
            data = _preserve_encoding(src, final_text).encode("utf-8") if moved_hits else original_data
        except (OSError, UnicodeError) as exc:
            return {"error": f"could not read source: {exc}"}
        try:
            _write_history.before_write(dst, data)
            fd = os.open(str(dst), os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            return {"error": f"destination already exists: {destination}"}
        except OSError as exc:
            return {"error": f"could not create destination safely: {exc}"}
        # Raw descriptor calls, not a buffered file object: a buffered close after a
        # failed write flushes again and raises past the error return.
        open_fd = [fd]

        def close_fd():
            if open_fd:
                try:
                    os.close(open_fd.pop())
                except OSError:
                    pass

        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                if not written:
                    raise OSError("destination accepted no bytes")
                view = view[written:]
            os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            chunks = []
            while True:
                chunk = os.read(fd, 1 << 20)
                if not chunk:
                    break
                chunks.append(chunk)
            if b"".join(chunks) != data:
                raise OSError("destination did not read back identical to the source")
            if src.read_bytes() != original_data:
                raise OSError("source changed during the move; it was left in place")
        except OSError as exc:
            # While our descriptor is open its inode cannot be freed, so no other
            # file can reuse the number (ext4 reuses it at once). Windows cannot
            # unlink a file it holds open, but there no other writer can replace it
            # meanwhile either, so close first and compare. An inode of 0 (some
            # network shares) identifies nothing, so the copy is left in place.
            try:
                created = os.fstat(fd).st_ino
            except OSError:
                created = 0
            if os.name == "nt":
                close_fd()
            try:
                if created and dst.stat().st_ino == created:
                    dst.unlink()
            except OSError:
                pass
            return {"error": f"could not create destination safely: {exc}"}
        finally:
            close_fd()
        try:
            shutil.copystat(src, dst)
        except OSError:
            pass
        try:
            if src.read_bytes() != original_data:
                raise OSError("source changed before removal; original was retained")
            _write_history.before_write(src, None)
            src.unlink()
            invalidate_entity_index(vault)
        except OSError as exc:
            return {
                "error": f"destination was created but source could not be removed: {exc}",
                "destination": destination,
                "destination_created": True, "source_removed": False, "partial": True,
                "links_updated": [], "failed_links": [], "link_scan_complete": False,
            }
        progress = {"links_updated": [], "failed_links": skipped}
        if moved_hits:
            progress["links_updated"].append({"path": new_rel, "links": moved_hits})
        link_error = None
        try:
            links, failed_links = _rewrite_links_for_move(vault, old_rel, new_rel, progress=progress, plan=plan)
        except Exception as exc:
            links, failed_links = progress["links_updated"], progress["failed_links"]
            link_error = f"{type(exc).__name__}: {exc}"
        result: Dict[str, Any] = {
            "moved": source,
            "destination": destination,
            "links_updated": links,
            "failed_links": failed_links,
            "source_removed": True,
            "link_scan_complete": link_error is None,
            "rev": None,
        }
        moved_text = _read_safe(dst)
        if moved_text is not None and not getattr(moved_text, "read_truncated", False):
            result["rev"] = _text_rev(moved_text)
        if link_error or failed_links:
            result["partial"] = True
            result["error"] = "note moved, but link repair is incomplete; re-read before repairing only the missing links"
        if link_error:
            result["link_repair_error"] = link_error
        if failed_links:
            # Retain the previous field for existing clients.
            result["links_failed"] = failed_links
        if not links and not failed_links and not link_error:
            result["warning"] = "no wikilinks pointed at the old name"
        result.update(_bookkeep(vault, "move", destination, f"{source} -> [[{destination[:-3]}]]"))
    return result


def validate_note(rel: str) -> Dict[str, Any]:
    """Check a note against the AI-first rule and for unresolved wikilinks.

    Returns {path, ok, issues}. Issues cover missing frontmatter, missing
    required keys (type/date/tags/ai-first), a missing or empty AI preamble,
    and `[[wikilinks]]` whose target note does not exist in the vault.
    """
    vault = resolve_vault()
    rel = (rel or "").strip()
    if not rel:
        return {"error": "path is required"}
    target = _resolve_in_vault(vault, rel)
    if target is None:
        return {"error": "path is outside the vault"}
    text = _read_safe(target)
    if text is None:
        return {"error": f"not found: {rel}"}

    if getattr(text, "read_truncated", False):
        return {"error": "cannot validate truncated text", "path": rel, "ok": False,
                "read_truncated": True}

    parts = PurePosixPath(rel).parts
    first = parts[0].lower() if parts else ""
    # The note universe already excludes these directories (_iter_notes): a file
    # the product does not treat as a note must not be validated as one either.
    # Before this, .claude/CLAUDE.md - the import shim obsidian-init writes -
    # came back as a note missing every AI-first field.
    if any(p.lower() in _SKIP_DIRS or p.lower().endswith("templates") for p in parts[:-1]):
        return {"path": rel, "ok": True, "issues": [], "exempt": True}
    # These are documented exceptions in ai-first-rules.md, not knowledge
    # notes. The old MCP validator contradicted the spec and reported every
    # kanban board as broken because a preamble would become a phantom column.
    if (
        (len(parts) == 1 and target.name in _VALIDATION_EXEMPT_ROOT_FILES)
        or first in {"raw", "templates", "boards", "logs"}
        or "kanban-plugin: board" in text[:1_000]
    ):
        return {"path": rel, "ok": True, "issues": [], "exempt": True}

    issues: List[str] = []
    fm_lines, note_body, had_fm = _split_frontmatter(text)
    fmtext = "\n".join(fm_lines)
    if not had_fm:
        issues.append("missing frontmatter block")
    for key in ("type", "date", "tags", "ai-first"):
        if not re.search(rf"(?mi)^{key}:", fmtext):
            issues.append(f"missing frontmatter key: {key}")
    preambles = list(_PREAMBLE_RE.finditer(note_body))
    if not preambles:
        issues.append(f"missing '## {_PREAMBLE_HEADING}' preamble")
    else:
        # Count only consecutive headings at the start of this note's preamble.
        # NotebookLM bundles legitimately embed complete source notes, each with
        # its own preamble later in the body; those are not duplicates of the
        # outer note. The real corruption is repeated empty headings before the
        # first summary sentence.
        duplicate_count = 1
        cursor = preambles[0].end()
        while True:
            remainder = note_body[cursor:].lstrip("\r\n \t")
            repeated = _PREAMBLE_RE.match(remainder)
            if not repeated:
                break
            duplicate_count += 1
            cursor = len(note_body) - len(remainder) + repeated.end()
        if duplicate_count > 1:
            issues.append(f"duplicate future-agent preambles: found {duplicate_count}")
        after = note_body[cursor:]
        first_line = next((line.strip() for line in after.splitlines() if line.strip()), "")
        # A callout preamble continues on `> ` lines, so a bare `>` is as empty
        # as a blank line under a heading.
        if not first_line.lstrip(">").strip() or first_line.startswith("##"):
            issues.append("future-agent preamble is empty")
    issues.extend(_duplicate_h2_issues(note_body))
    ambiguous_links = []
    links = _wikilinks(text)
    if links:
        paths, names, _ = _link_inventory(vault)
        for link in dict.fromkeys(links):
            candidates = _link_targets(link, paths, names, rel)
            if not candidates:
                issues.append(f"unresolved wikilink: [[{link}]]")
            elif len(candidates) > 1:
                ambiguous_links.append(link)
    try:
        _knowledge_schema.managed_blocks(note_body.splitlines())
        if _knowledge_schema.parse_relations(text):
            for issue in build_entity_index(vault)["graph"].issues:
                if issue.source == rel:
                    issues.append(f"{issue.reason}: {issue.verb} {issue.target}")
    except ValueError as exc:
        issues.append(str(exc))
    _temporal = _temporal_scan(note_body)
    issues = list(dict.fromkeys(_structural_issues(rel, text) + issues))
    _result = {"path": rel, "ok": not issues, "issues": issues}
    if _temporal["undated_volatile"]:
        _result["temporal"] = _temporal
    if ambiguous_links:
        _result["ambiguous_links"] = ambiguous_links
    return _result


def backlinks(target: str) -> Dict[str, Any]:
    """Find every note that links to `target` via [[wikilink]].

    A qualified path identifies one note even when several have the same title.
    Unresolved links to a possible new note remain discoverable by their target.
    """
    vault = resolve_vault()
    key = (target or "").strip()
    if not key:
        return {"error": "target is required"}
    label = _link_key(key).rsplit("/", 1)[-1]
    paths, names, rows = _link_inventory(vault, with_links=True)
    matches = _link_targets(key, paths, names)
    if len(matches) > 1:
        return {"target": label, "ambiguous": True, "count": 0, "backlinks": []}
    path = next(iter(matches), None)
    refs = []
    for rel, links, _ in rows:
        if rel == path:
            continue
        for link in links:
            candidates = _link_targets(link, paths, names, rel)
            if (path is not None and candidates == {path} or
                    path is None and not candidates and _link_key(link) == _link_key(key)):
                refs.append(rel)
                break
    return {"target": label, "count": len(refs), "backlinks": sorted(refs)}


def vault_health() -> Dict[str, Any]:
    """Bounded structural health summary of the vault.

    Reports counts plus capped samples of orphan notes (no inbound or outbound
    links), wanted notes (a link exists but the target note does not - a
    wishlist, not an error), and notes with no frontmatter. Bounded by the same
    file cap as search so it stays fast.
    """
    vault = resolve_vault()
    paths, names, rows = _link_inventory(vault, with_links=True)
    linked_to = set()
    wanted = {"count": 0, "sample": []}
    ambiguous = {"count": 0, "sample": []}
    for rel, links, _ in rows:
        for link in links:
            candidates = _link_targets(link, paths, names, rel)
            if len(candidates) == 1:
                linked_to.update(candidates)
            else:
                report = ambiguous if candidates else wanted
                report["count"] += 1
                if len(report["sample"]) < 10:
                    report["sample"].append({"in": rel, "link": link})
    # Home.md and _CLAUDE.md are entry points nothing links to, exempt from the
    # orphan check in scripts/vault_health.py too (#344).
    orphans = [
        rel for rel, links, _ in rows
        if rel not in linked_to and not links and rel not in ("Home.md", "_CLAUDE.md")
    ]
    missing_fm = [rel for rel, _, has_frontmatter in rows
                  if not has_frontmatter and rel not in _VALIDATION_EXEMPT_ROOT_FILES]

    # Graph cohesion metrics: measure real peer-to-peer linkage excluding hub files
    # (index.md, Logs/, root entry points) so index-only islands are visible.
    peer_out: Dict[str, set] = {}
    peer_in: Dict[str, set] = {}
    eligible_peers: List[str] = []
    for rel, links, _ in rows:
        if _is_graph_hub(rel):
            continue
        eligible_peers.append(rel)
        peer_out.setdefault(rel, set())
        peer_in.setdefault(rel, set())
    eligible_set = set(eligible_peers)
    for rel, links, _ in rows:
        if rel not in eligible_set:
            continue
        for link in links:
            candidates = _link_targets(link, paths, names, rel)
            if len(candidates) == 1:
                dst = next(iter(candidates))
                if dst != rel and dst in eligible_set:
                    peer_out[rel].add(dst)
                    peer_in[dst].add(rel)
    peer_isolated = sorted(rel for rel in eligible_peers if not peer_out[rel] and not peer_in[rel])
    peer_linked_count = len(eligible_peers) - len(peer_isolated)
    cohesion_pct = round(100.0 * peer_linked_count / len(eligible_peers), 1) if eligible_peers else 100.0

    # Detect canonical entities that have unlinked notes whose title explicitly names that entity.
    fragmented_sample: List[Dict[str, Any]] = []
    fragmented_total = 0
    fragmented_error: Optional[str] = None
    try:
        eidx = build_entity_index(vault)
        by_canon: Dict[str, List[str]] = {}
        for rel in eligible_peers:
            if rel in eidx["by_path"]:
                continue
            stem_title = PurePosixPath(rel).stem
            matched_spans = _match_spans(
                stem_title, eidx, allowed_classes=frozenset({"strong"}),
                allowed_origins=frozenset({"stem", "title", "acronym", "optin"}),
            )
            for cpath in matched_spans:
                if cpath == rel:
                    continue
                if cpath not in peer_out.get(rel, set()) and rel not in peer_out.get(cpath, set()):
                    by_canon.setdefault(cpath, []).append(rel)
        ranked_frag = sorted(by_canon.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        fragmented_total = len(ranked_frag)
        for cpath, unlinked_list in ranked_frag[:10]:
            meta = eidx["by_path"].get(cpath, {})
            fragmented_sample.append({
                "entity": meta.get("title") or PurePosixPath(cpath).stem,
                "canonical_path": cpath,
                "unlinked_count": len(unlinked_list),
                "unlinked_sample": sorted(unlinked_list)[:5],
            })
    except Exception as exc:
        fragmented_error = type(exc).__name__

    fragmented_report: Dict[str, Any] = {"count": fragmented_total, "sample": fragmented_sample}
    if fragmented_error:
        fragmented_report["error"] = fragmented_error

    health: Dict[str, Any] = {
        "notes_scanned": len(rows),
        "capped": len(rows) >= _MAX_FILES_SCANNED,
        "orphans": {"count": len(orphans), "sample": sorted(orphans)[:10]},
        "peer_isolated": {"count": len(peer_isolated), "sample": peer_isolated[:10]},
        "graph_cohesion_pct": cohesion_pct,
        "fragmented_topics": fragmented_report,
        "peer_definition": "non-hub notes with at least one inbound or outbound wikilink to another non-hub note (excluding hub/log/daily/template files)",
        "wanted_notes": wanted,
        "ambiguous_links": ambiguous,
        "missing_frontmatter": {"count": len(missing_fm), "sample": missing_fm[:10]},
    }
    try:
        index = build_entity_index(vault)
        health["curation"] = _knowledge_schema.compute_curation_metrics(
            vault, rows, peer_out, peer_in, is_hub_fn=_is_graph_hub, read_fn=_read_safe, graph=index["graph"],
        )
        health["curation"]["partial"] = index["partial"]
    except (OSError, ValueError) as exc:
        health["curation"] = {"error": str(exc)}
    return health


# Commands not worth exposing over MCP: meta/setup, Claude-only Google Calendar
# connector commands, and the niche ones flagged on Issue #60 (challenge, health).
_EXCLUDED_SKILLS = {
    "create-command",
    "obsidian-init",
    "obsidian-export",
    "obsidian-visualize",
    "obsidian-challenge",
    "obsidian-health",
    "obsidian-calendar",
    "obsidian-agenda",
    "obsidian-meeting",
    "obsidian-schedule",
}


def list_skills() -> List[Dict[str, Any]]:
    """List the obsidian-second-brain commands exposable as skills (name + description)."""
    cmds = _commands_dir()
    if cmds is None or not cmds.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for md in sorted(path for path in cmds.iterdir() if path.suffix.casefold() == ".md"):
        name = md.stem
        if name in _EXCLUDED_SKILLS:
            continue
        meta, _ = _parse_command(md)
        out.append(
            {
                "name": name,
                "description": meta.get("description", ""),
                "category": meta.get("category", ""),
            }
        )
    return out


def get_skill(name: str) -> Dict[str, Any]:
    """Return a command's playbook (instructions) so the agent can run the skill."""
    name = (name or "").strip().lstrip("/")
    if not name:
        return {"error": "name is required"}
    # Path-traversal guard: skill names are flat slugs (alphanumerics, '-' and '_').
    # Rejecting separators and dots stops a crafted name like "../../etc/passwd" from
    # escaping the commands/ dir, since lstrip("/") alone does not remove ".." segments.
    if not all(c.isalnum() or c in "-_" for c in name):
        return {"error": f"unknown skill: {name}"}
    if name in _EXCLUDED_SKILLS:
        return {"error": f"skill '{name}' is not exposed over MCP"}
    cmds = _commands_dir()
    md = (cmds / f"{name}.md") if cmds else None
    if md is None or not md.is_file():
        return {"error": f"unknown skill: {name}"}
    meta, body = _parse_command(md)
    note = (
        "Run this skill using the MCP tools on this server for vault I/O: "
        "obsidian_search (find/recall), obsidian_read_note (paginated read to EOF), "
        "obsidian_backlinks (graph), "
        "obsidian_update_note (append to, or set frontmatter on, an EXISTING note - "
        "use this whenever a step says update, rewrite, or integrate), "
        "obsidian_replace_text (exact guarded patch of an EXISTING note), "
        "obsidian_move_note (graduate an Inbox note without overwriting), "
        "obsidian_save_note / obsidian_capture (create a NEW note, with optional path), "
        "obsidian_validate_note (check a note before or after a write). "
        "For broad rewrites, use multiple exact patches or report that the operation "
        "needs direct filesystem access; never approximate it with a duplicate note. "
        "Follow the steps below."
    )
    return {
        "name": name,
        "description": meta.get("description", ""),
        "instructions": f"{note}\n\n{body.strip()}",
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _skip_note_component(name: str) -> bool:
    lowered = name.lower()
    return lowered in _SKIP_DIRS or lowered.endswith("templates")


def _excluded_note(relative: Path) -> bool:
    return any(_skip_note_component(part) for part in relative.parts) or relative.name.endswith(".excalidraw.md")


def _linked(info: os.stat_result) -> bool:
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


class _NoteFile(NamedTuple):
    path: Path
    relative: str
    info: os.stat_result


def _scan_notes(vault: Path, *, strict: bool = False, folder: Optional[Path] = None) -> List[_NoteFile]:
    """Walk ordinary directories and collect current note identities, newest first."""
    found = []
    stack = [(vault, "")] if folder is None else [(folder, folder.relative_to(vault).as_posix() + "/")]
    while stack:
        directory, prefix = stack.pop()
        children = []
        try:
            info = directory.lstat()
            if _linked(info) or not stat.S_ISDIR(info.st_mode):
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    name = entry.name
                    if ":" in name or _skip_note_component(name):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        children.append((Path(entry.path), f"{prefix}{name}/"))
                        continue
                    if not name.casefold().endswith(".md") or name.casefold().endswith(".excalidraw.md"):
                        continue
                    try:
                        # Windows DirEntry.stat can omit device/inode identity.
                        info = os.lstat(entry.path)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        if strict:
                            raise
                        continue
                    if stat.S_ISREG(info.st_mode) and not _linked(info):
                        found.append(_NoteFile(Path(entry.path), prefix + name, info))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            if strict:
                raise
        stack.extend(reversed(children))
    found.sort(key=lambda note: note.info.st_mtime, reverse=True)
    return found


def _iter_notes(vault: Path):
    """Yield validated paths in scan order for tools that read their own contents."""
    reader = _VaultReadRoot(vault)
    if reader.root is None:
        return
    for note in _scan_notes(vault):
        if _resolve_in_vault(reader, note.relative) is not None:
            yield note.path


def _commands_dir() -> Optional[Path]:
    """Locate the skill's commands/ dir: env override, else repo root relative to this file."""
    env = os.environ.get("OBSIDIAN_COMMANDS_DIR", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_dir() else None
    # this file: <repo>/integrations/obsidian-mcp-server/vault_ops.py
    candidate = Path(__file__).resolve().parents[2] / "commands"
    return candidate if candidate.is_dir() else None


def _parse_command(md: Path):
    """Split a command file into (frontmatter dict, body). Minimal YAML, no deps."""
    text = _read_safe(md) or ""
    meta: Dict[str, Any] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            fm = text[3:end]
            body = text[end + 4 :]
            for line in fm.splitlines():
                if ":" in line and not line.lstrip().startswith(("-", "#", "[")):
                    key, _, val = line.partition(":")
                    meta[key.strip()] = val.strip().strip('"').strip("'")
    return meta, body


@lru_cache(maxsize=128)
def _passage_pattern(terms: tuple[str, ...]) -> re.Pattern:
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
    return re.compile(r"(?<!\w)(?:" + alternatives + r")(?!\w)", re.I)


_LITERAL_CASE_EQUIVALENTS = re.compile("[İıſK]")
_WORD_CHARACTER = re.compile(r"\w")


@lru_cache(maxsize=128)
def _literal_passage_pattern(terms: tuple[str, ...]) -> Optional[re.Pattern]:
    if not terms or not all(term.isascii() and term.isalnum() and term == term.lower() for term in terms):
        return None
    alternatives = "|".join(sorted(terms, key=len, reverse=True))
    return re.compile(r"(?:%s)(?!\w)" % alternatives)


def _supported_terms(entry: _SearchEntry, terms: tuple[str, ...],
                     pattern: re.Pattern, width: int) -> set[str]:
    """Collect whole terms in the strongest local passage in one scan."""
    body = _snippet_body_start(entry)
    low = entry.low[body:] if len(entry.low) == len(entry.text) else _fold(entry.text[body:])
    if not any(term in low for term in terms):
        return set()
    # Let the regex engine skip ahead to a literal, then check the left
    # word boundary. Keep the original matcher for Unicode case equivalents.
    literal = _literal_passage_pattern(terms)
    if literal is not None and (low.isascii() or not _LITERAL_CASE_EQUIVALENTS.search(low)):
        matches = (match for match in literal.finditer(low) if not match.start()
                   or not _WORD_CHARACTER.search(low, match.start() - 1, match.start()))
    else:
        matches = pattern.finditer(low)
    if len(low) <= width:
        return {match[0] for match in matches}
    pending = deque()
    counts: Dict[str, int] = {}
    letters = 0
    best = (0, 0, 0)
    support: set[str] = set()
    for match in matches:
        term = match[0]
        if match.end() - match.start() > width:
            continue
        pending.append((match.start(), term))
        if term not in counts:
            letters += len(term)
        counts[term] = counts.get(term, 0) + 1
        while match.end() - pending[0][0] > width:
            _, old = pending.popleft()
            counts[old] -= 1
            if counts[old] == 0:
                del counts[old]
                letters -= len(old)
        start = pending[0][0]
        span = match.end() - start
        score = (len(counts), letters, -span)
        if score > best:
            best = score
            support = set(counts)
            if len(support) == len(terms):
                break
    return support


def _snippet_body_start(entry: _SearchEntry) -> int:
    if entry.frontmatter:
        separator = entry.text.find("\n", 4 + len(entry.frontmatter))
        return len(entry.text) if separator < 0 else separator + 1
    return 0


_PASSAGE_BLOCK = re.compile(r"\S.*?(?=\n[ \t]*\n|\Z)", re.S)
_PASSAGE_SENTENCE = re.compile(r"\S.*?(?:[.!?]+(?=\s|$)|[。！？]+|$)")
_PASSAGE_FIELDS = frozenset({"person", "event", "time"})
_PASSAGE_BYTES = 1200


def _passage_focus(passage: Dict[str, str]) -> tuple[re.Pattern, ...]:
    if not isinstance(passage, dict) or not passage or passage.keys() - _PASSAGE_FIELDS:
        raise ValueError("passage requires at least one of person, event, or time")
    focus = []
    for value in passage.values():
        if not isinstance(value, str) or not 1 <= len(value) <= 80 or value.splitlines() != [value] or not any(
                c.isalnum() for c in value):
            raise ValueError("Passage anchors must be literal phrases of 1 to 80 characters")
        # Check literal neighbors and spacing. Do not strip accents or infer
        # that two people, ticket numbers, or dates are equivalent.
        anchor = unicodedata.normalize("NFC", value.strip().casefold())
        left = "" if _CJK_RE.match(anchor) else r"(?<![\w-])"
        right = "" if _CJK_RE.search(anchor[-1]) else r"(?![\w-])"
        focus.append(re.compile(left + re.escape(anchor) + right))
    return tuple(focus)


def _select_passage(body: str, terms: tuple[str, ...], focus: tuple[re.Pattern, ...],
                    *, byte_limit: int = _PASSAGE_BYTES) -> Optional[tuple[int, int]]:
    """Find an intact paragraph with the anchors together on a source line."""
    terms = tuple(dict.fromkeys(terms))[:24]
    query_pattern = _passage_pattern(terms) if terms else None
    best_score, best_span = None, None
    for block in _PASSAGE_BLOCK.finditer(body):
        left, right = block.span()
        # Preserve the leading list, quotation or speaker marker. A longer
        # block needs a normal read so its context is available.
        if right - left > byte_limit:
            continue
        quote = block[0]
        if len(quote.encode("utf-8")) > byte_limit:
            continue
        paragraph = unicodedata.normalize("NFC", quote.casefold())
        if not any(all(pattern.search(sentence[0]) for pattern in focus)
                   for line in paragraph.splitlines() for sentence in _PASSAGE_SENTENCE.finditer(line)):
            continue
        shared = set(query_pattern.findall(_fold(quote))) if query_pattern else set()
        score = (sum(len(term) for term in shared), not quote.rstrip().endswith("?"))
        if best_score is None or score > best_score:
            best_score, best_span = score, (left, right)
    return best_span


def _snippet(text: str, terms: List[str], *, folded: Optional[str] = None) -> str:
    low = _fold(text) if folded is None else folded
    pos = min((low.find(t) for t in terms if low.find(t) >= 0), default=-1)
    if pos < 0:
        # Match inflected words when selecting a snippet so it shows the relevant line.
        for m in re.finditer(r"[^\W_]+", low):
            if any(_stems_equal(m.group(0), t) for t in terms):
                pos = m.start()
                break
    if pos < 0:
        return text.strip()[:_SNIPPET_CHARS]
    start = max(0, pos - _SNIPPET_CHARS // 2)
    return text[start : start + _SNIPPET_CHARS].replace("\n", " ").strip()


def _text_rev(text: str) -> str:
    """Short content hash exposed as `rev` so a writer can detect a stale read.

    Read-Reason-Write: the agent read the note, thought for 30 s, then wrote.
    A file lock only covers the write itself; this hash covers the thinking gap.
    Always computed from the SAME text the caller got back — reading the file a
    second time (as an earlier version did) could hand out a fresh rev for stale
    content when Obsidian saved in between.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _normalize_rev(value: Optional[str]) -> str:
    return (value or "").strip()


def _note_rev(path: Path) -> str:
    """File-based rev, kept for callers that only have a path."""
    try:
        return _text_rev(path.read_text(encoding="utf-8-sig"))
    except OSError:
        return ""


def _unverified_write(rel: str) -> Dict[str, Any]:
    return {"error": "write committed but read-back failed; re-read before retrying",
            "path": rel, "written": True, "verified": False, "rev": None,
            "write_warning": "read-back sha256 mismatch after write; verify the note"}


def _preserve_encoding(path: Path, text: str) -> str:
    """Keep the original UTF-8 BOM and line ending on rewrites, using LF for revisions."""
    if not path.exists():
        return text
    with path.open("rb") as stream:
        prefix = stream.read(8192)
    bom = "\ufeff" if prefix.startswith(codecs.BOM_UTF8) else ""
    eol = "\r\n" if b"\r\n" in prefix else "\n"
    return bom + text.lstrip("\ufeff").replace("\r\n", "\n").replace("\n", eol)


def _write_atomic(path: Path, text: str, *, create_only: bool = False) -> bool:
    """Write via temp file + os.replace, preserving the target's mode.

    Cooperating note/log/index write paths use the shared vault lock in their
    callers. Atomic writes avoid partially written files; Obsidian and external
    editors are not constrained by that lock.
    Mirrors scripts/note_io.write_exact, which the vault scripts already use.
    """
    import hashlib as _hashlib
    import tempfile
    import time as _time
    keep_mode = None
    try:
        keep_mode = path.stat().st_mode
    except OSError:
        pass
    _write_history.before_write(path, text.encode("utf-8"))
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".{}.".format(path.name), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if keep_mode is not None:
            Path(tmp).chmod(keep_mode)
        for attempt in range(5):
            try:
                if create_only:
                    # Publish the fully fsynced new inode without replacing an existing note.
                    os.link(tmp, path)
                else:
                    os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                _time.sleep(0.05 * (attempt + 1))
        if create_only:
            try:
                Path(tmp).unlink()
            except OSError:
                pass  # committed note still requires read-back; stale temp is harmless
    except BaseException:
        try:
            Path(tmp).unlink()
        except OSError:
            pass
        raise
    read_back = _read_safe(path, limit=max(4_000_000, len(text) + 1))
    expected_norm = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    actual_hash = (
        _hashlib.sha256(read_back.encode("utf-8")).hexdigest()
        if read_back is not None
        else None
    )
    expected_hash = _hashlib.sha256(expected_norm.encode("utf-8")).hexdigest()
    if actual_hash != expected_hash:
        # The write has committed. Report the verification failure without replaying it.
        return False
    global _scan_cache_chars
    cached = _SCAN_CACHE.pop(str(path), None)
    if cached is not None:
        _scan_cache_chars = max(0, _scan_cache_chars - len(cached[1].low))
    invalidate_entity_index()
    return True


def _held_vault_locks() -> set[str]:
    """Thread-local held vault lock registry immune to dual module imports (payload.mcp.vault_ops vs vault_ops)."""
    th = threading.current_thread()
    held = getattr(th, "_cm1b_held_vault_locks", None)
    if held is None:
        held = set()
        setattr(th, "_cm1b_held_vault_locks", held)
    return held


def _lock_path(vault: Path) -> Path:
    return vault_lock_path(vault)


@contextmanager
def vault_transaction(vault: Path, *, timeout: float = 10.0):
    """Hold the cross-process vault lock across an entire multi-operation batch."""
    resolved = Path(vault).resolve()
    key = os.path.normcase(str(resolved))
    held = _held_vault_locks()
    if key in held:
        yield
        return
    with vault_write_lock(resolved, timeout=timeout):
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)


@contextmanager
def _vault_lock(vault: Path):
    resolved = Path(vault).resolve()
    key = os.path.normcase(str(resolved))
    if key in _held_vault_locks():
        yield
        return
    with vault_write_lock(resolved, timeout=10.0):
        yield


# Mirrors scripts/note_io.NoteChangedError and write_exact_if_unchanged (#217).
# Kept as a copy for the same reason as the skip set above: this module ships
# standalone in the MCP server and must not import from scripts/.
# tests/test_concurrent_writes.py pins the two together so they cannot drift.
_NOTE_CHANGED_HINT = (
    "changed on disk since this tool read it - refusing to overwrite. Another "
    "writer (a scheduled agent, a second session, or a sync client) edited it; "
    "read the note again and redo the change."
)


def _unchanged_since(path: Path, expected: str) -> bool:
    """Does the note still hold the text this call read?

    The window inside one tool call is short, but it is enough: two calls that
    overlap both read the old note, both build a new one from it, and both
    writes succeed - the second silently discards the first. Whichever call
    writes second now sees the other's bytes on disk and refuses, so the loss
    is reported to the caller that can still redo it rather than vanishing.

    Compared through _read_safe so both reads normalise identically (utf-8-sig).
    A truncated reread is never considered unchanged. This check covers the note;
    the shared vault lock serializes note, index.md, and log.md writes by
    cooperating processes. Obsidian and external editors are not constrained
    by that lock.
    """
    current = _read_safe(path)
    return current is not None and not getattr(current, "read_truncated", False) and current == expected


def _resolve_search_folder(vault: Path, folder: str) -> Path:
    relative = folder.replace("\\", "/").rstrip("/")
    parts = relative.split("/")
    if any(part in ("", ".", "..") or _skip_note_component(part) for part in parts):
        raise ValueError("folder must be a visible vault-relative directory")
    scope = _resolve_in_vault(vault, relative, markdown_only=False)
    if scope is None or scope == vault:
        raise ValueError("folder must be a visible vault-relative directory")
    return scope


def _strip_win_extended_prefix(path: Path, reference: Optional[Path] = None) -> Path:
    """Strip Windows `\\\\?\\<drive>:\\` prefix unless the reference already carries it."""
    if os.name != "nt":
        return path
    s_path = str(path)
    ref_str = str(reference) if reference is not None else ""
    if (s_path.startswith("\\\\?\\") and not ref_str.startswith("\\\\?\\")
            and len(s_path) >= 7 and s_path[4].isalpha() and s_path[5:7] == ":\\"):
        return Path(s_path[4:])
    return path


def _is_allowed_macos_system_link(path: Path) -> bool:
    if sys.platform != "darwin" or str(path) not in ("/var", "/tmp"):
        return False
    try:
        return os.path.realpath(str(path)) == f"/private{path}"
    except OSError:
        return False


def _canonical_vault_root(vault: Path) -> Optional[Path]:
    """Return a validated canonical vault root without following arbitrary redirects.

    Allows Windows 8.3 short paths / drive-case normalization and verified macOS
    system aliases (`/var` -> `/private/var`, `/tmp` -> `/private/tmp`) while
    refusing symlinked or junctioned vault paths — including uncollapsed
    `symlink/..` traversals before lexical normalization. Uses `os.path.realpath`
    directly so tests mocking `Path.resolve` on candidates cannot spoof the root.
    """
    try:
        raw_str = os.path.expanduser(str(vault))
        raw_path = Path(raw_str)
        # Validate progressive uncollapsed segments BEFORE abspath() so lexical
        # `symlink/..` normalization on POSIX cannot hide a symlinked prefix.
        uncollapsed = raw_path if raw_path.is_absolute() else Path(os.getcwd()) / raw_path
        cur: Optional[Path] = None
        for part in uncollapsed.parts:
            if cur is None:
                cur = Path(part)
            elif part in ("", "."):
                continue
            elif part == "..":
                cur = cur.parent
                continue
            else:
                cur = cur / part
            try:
                info = cur.lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                return None
            if _linked(info) and not _is_allowed_macos_system_link(cur):
                return None

        expanded = Path(os.path.abspath(raw_str))
        real = _strip_win_extended_prefix(Path(os.path.realpath(str(expanded))), expanded)
    except (OSError, RuntimeError, ValueError):
        return None
    if real == expanded:
        return expanded
    for ancestor in (expanded, *expanded.parents):
        try:
            info = ancestor.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return None
        if _linked(info) and not _is_allowed_macos_system_link(ancestor):
            return None
    return real


class _VaultReadRoot:
    """Validate the root once per read pass. Never cache across operations or use for writes."""

    def __init__(self, vault: Path):
        self.root = _canonical_vault_root(vault)
        if self.root is not None:
            try:
                self._info = self.root.lstat()
                if _linked(self._info) or not stat.S_ISDIR(self._info.st_mode):
                    self.root = None
            except OSError:
                self.root = None

    def current(self) -> Optional[Path]:
        """Reject a replaced root even when its new spelling resolves inside the vault."""
        if self.root is not None:
            info = self.root.lstat()
            if not _linked(info) and os.path.samestat(self._info, info):
                return self.root
        return None


def _resolve_in_vault(vault: Path | _VaultReadRoot, rel: str, *, markdown_only: bool = True) -> Optional[Path]:
    """Resolve a vault-relative path, refusing anything that escapes the vault.

    A security boundary, so it lives in exactly one place. It was previously
    inlined identically in read_note, update_note, and validate_note; the next
    tool to forget a line would have reintroduced traversal silently.
    """
    raw = Path(rel)
    if raw.is_absolute() or ":" in rel or "\x00" in rel or (markdown_only and raw.suffix.lower() != ".md"):
        return None
    try:
        reading = isinstance(vault, _VaultReadRoot)
        vault_root = vault.current() if reading else _canonical_vault_root(vault)
        if vault_root is None:
            return None
        candidate = vault_root / raw
        for part in chain((candidate,), candidate.parents):
            if part == vault_root:
                break
            try:
                info = part.lstat()
            except (FileNotFoundError, NotADirectoryError):
                # A new note or its parents may not exist yet.
                continue
            if _linked(info):
                return None
        # Reads require an existing, fully resolved path, including any changed ancestors.
        target = _strip_win_extended_prefix(candidate.resolve(strict=True) if reading else candidate.resolve(), vault_root)
    except (OSError, RuntimeError, ValueError):
        return None
    if vault_root != target and vault_root not in target.parents:
        return None
    return target


class _SafeText(str):
    """String-compatible read carrying whether the source exceeded the read cap."""

    def __new__(cls, text: str, limit: int):
        value = super().__new__(cls, text[:limit])
        value.read_truncated = len(text) > limit
        value.total_chars = len(text)
        return value


def _read_safe(path: Path, *, limit: int = 4_000_000) -> Optional[str]:
    # utf-8-sig, matching every sibling reader (vault_health, vault_stats,
    # link_graph, export_okf). Plain utf-8 leaves a BOM glued to the first line,
    # which breaks frontmatter detection and shows up in every snippet this
    # server surfaces. Windows editors and several sync tools emit BOMs.
    try:
        if not path.is_file():
            return None
        return _SafeText(path.read_text(encoding="utf-8-sig"), limit)
    except (OSError, UnicodeError):
        return None


_INBOX_UNSAFE_RE = re.compile(r'[<>:"/\\|?*#^\[\]\x00-\x1f]')


def _inbox_name(title: str, date: str, limit: int = 72) -> str:
    """Build a readable, safe Inbox filename stem without hyphen-slugging or double dates."""
    text = unicodedata.normalize("NFC", " ".join((title or "").split()))
    esc = re.escape(date)
    text = re.sub(rf"^(?:\({esc}\)|\[{esc}\]|{esc})(?:[\s\-–—:|]+|$)", "", text)
    text = re.sub(rf"(?:^|[\s\-–—:|]+)(?:\({esc}\)|\[{esc}\]|{esc})$", "", text)
    text = text.replace("->", " ").replace("=>", " ")
    text = _INBOX_UNSAFE_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .-–—_")
    if len(text) > limit:
        cut = text.rfind(" ", 0, limit + 1)
        head = text[:cut] if cut >= max(12, limit // 2) else text[:limit]
        text = head.rstrip(" ,;:-–—'’\"([{/._") or text[:limit].strip(" .-–—_")
    return text or "untitled"


def _slug(text: str) -> str:
    s = re.sub(r"[^\w\s-]", "", text).strip().lower()
    s = re.sub(r"[\s_-]+", "-", s)
    return s[:80] or "untitled"


_WIKILINK_RE = re.compile(r"(!?)\[\[([^\]|#^\n]+)(?:[|#^][^\[\]\n]*)?\]\]")
_ATTACHMENT_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".heic", ".avif",
    ".pdf", ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".webm", ".mov", ".mkv",
    ".csv", ".tsv", ".xls", ".xlsx", ".doc", ".docx", ".ppt", ".pptx", ".zip", ".tar",
    ".gz", ".7z", ".json", ".yaml", ".yml", ".xml", ".html", ".canvas", ".base", ".excalidraw",
})


def _strip_inline_code(line: str) -> str:
    """Strip inline backtick code spans without quadratic backtracking."""
    if "`" not in line:
        return line
    out: List[str] = []
    i, n = 0, len(line)
    while i < n:
        if line[i] == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            ticks = line[i:j]
            end = line.find(ticks, j)
            while end != -1 and (
                (end > j and line[end - 1] == "`")
                or (end + len(ticks) < n and line[end + len(ticks)] == "`")
            ):
                end = line.find(ticks, end + 1)
            if end != -1:
                i = end + len(ticks)
                out.append(" ")
                continue
            out.append(ticks)
            i = j
            continue
        out.append(line[i])
        i += 1
    return "".join(out)


def _strip_non_link_regions(text: str) -> str:
    """Single-pass line state machine stripping ```/~~~ fences FIRST, then %%comments%%, HTML comments, and inline code."""
    kept: List[str] = []
    in_obs_comment = False
    in_html_comment = False
    for _, raw_line in _knowledge_schema.markdown_lines(
        text.splitlines(), in_comment=lambda: in_obs_comment or in_html_comment
    ):
        line = _strip_inline_code(raw_line)
        # Process Obsidian %%...%% and HTML <!--...--> comments strictly outside code fences.
        cleaned_chars: List[str] = []
        pos, length = 0, len(line)
        while pos < length:
            if in_obs_comment:
                close_at = line.find("%%", pos)
                if close_at == -1:
                    pos = length
                else:
                    in_obs_comment = False
                    pos = close_at + 2
                continue
            if in_html_comment:
                close_at = line.find("-->", pos)
                if close_at == -1:
                    pos = length
                else:
                    in_html_comment = False
                    pos = close_at + 3
                continue
            if line.startswith("%%", pos):
                in_obs_comment = True
                pos += 2
                continue
            if line.startswith("<!--", pos):
                in_html_comment = True
                pos += 4
                continue
            cleaned_chars.append(line[pos])
            pos += 1
        kept.append("".join(cleaned_chars))
    return "\n".join(kept)


def _is_attachment_target(target: str) -> bool:
    low = target.strip().lower()
    if "." not in low.rsplit("/", 1)[-1]:
        return False
    ext = "." + low.rsplit(".", 1)[-1]
    return ext in _ATTACHMENT_EXTS


def _wikilinks(text: str) -> List[str]:
    """Return the raw note target of each [[wikilink]] or markdown note embed (before | alias, # heading, ^ block),
    ignoring links inside ```/~~~ code fences, inline code spans, %%comments%%, HTML comments,
    and non-markdown attachment embeds (![[image.png]], [[file.pdf]])."""
    stripped = _strip_non_link_regions(text)
    out: List[str] = []
    for m in _WIKILINK_RE.finditer(stripped):
        raw = m.group(2).strip().rstrip("\\").strip()
        if not raw or raw.startswith(("http://", "https://")) or _is_attachment_target(raw):
            continue
        out.append(raw)
    return out


def _nfc(s: str) -> str:
    """Canonical Unicode form, matching vault_health._nfc.

    macOS stores filenames decomposed (NFD) while a typed wikilink is usually
    composed (NFC), so an accented title compares unequal without this and the
    note is reported as a false orphan. Fixed in vault_health and link_graph by
    PR #161; this server had the same gap.
    """
    return unicodedata.normalize("NFC", s)


def _link_key(link: str) -> str:
    return _nfc(link.strip().replace("\\", "/")).casefold().removesuffix(".md")


_link_targets = _knowledge_schema.link_targets

def _alias_text(value: str) -> str:
    value = value.strip()
    if value.startswith('"'):
        try:
            decoded = json.loads(value)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    return value.strip("'\"")


def _frontmatter_aliases(text: str) -> List[str]:
    """Parse scalar, inline-list, and block-list aliases without PyYAML."""
    fm_lines, _, had_fm = _split_frontmatter(text)
    if not had_fm:
        return []
    aliases: List[str] = []
    collecting = False
    for line in fm_lines:
        if collecting:
            item = re.match(r"^[ \t]*-[ \t]+(.+?)\s*$", line)
            if item:
                aliases.append(_alias_text(item.group(1)))
                continue
            if line.strip() and not line.startswith((" ", "\t")):
                collecting = False
        match = re.match(r"^aliases:\s*(.*?)\s*$", line, re.I)
        if not match:
            continue
        raw = match.group(1).strip()
        if not raw:
            collecting = True
        elif raw.startswith("[") and raw.endswith("]"):
            aliases.extend(
                item.strip().strip("'\"")
                for item in raw[1:-1].split(",")
                if item.strip()
            )
        else:
            aliases.append(_alias_text(raw))
    return [alias for alias in aliases if alias]


def _index_link_note(rel, paths, names, aliases=()):
    key = _link_key(rel)
    paths.setdefault(key, set()).add(rel)
    names.setdefault(key.rsplit("/", 1)[-1], set()).add(rel)
    for alias in aliases:
        names.setdefault(_link_key(alias), set()).add(rel)


def _link_inventory(vault: Path, *, with_links=False):
    """Index bounded note paths, title collisions, and aliases with one content read per note."""
    paths, names, rows = {}, {}, []
    for i, md in enumerate(_iter_notes(vault)):
        if i >= _MAX_FILES_SCANNED:
            break
        rel = md.relative_to(vault).as_posix()
        text = _read_safe(md, limit=_MAX_FILE_BYTES if with_links else 8_000) or ""
        fields, _, _ = _knowledge_schema.split_frontmatter(text)
        _index_link_note(rel, paths, names, (value for _, value in _knowledge_schema.frontmatter_values(fields, {"aliases", "alias"})))
        if with_links:
            rows.append((rel, _wikilinks(text), text.lstrip().startswith("---")))
    return paths, names, rows


def _split_frontmatter(text: str):
    """Split into (frontmatter_lines, body, had_frontmatter).

    frontmatter_lines excludes the --- fences; body is everything after them.
    Preserves raw lines so unknown/list keys survive a round-trip untouched.
    """
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            fm = text[3:end].strip("\n")
            body = text[end + 4 :]
            return fm.splitlines(), body, True
    return [], text, False


def _yaml_scalar(value: str) -> str:
    # Keep established booleans/dates/numbers; quote text that YAML would truncate
    # at a comment or interpret as structure/escapes instead of the supplied value.
    if (not value or value[0] in "-?:,[]{}#&*!|>'\"%@`" or
            any(c in value for c in ("\n", "\r", "\t", " #", ": "))):
        return json.dumps(value, ensure_ascii=False)
    return value


def _apply_fields(fm_lines: List[str], fields: Dict[str, str]) -> List[str]:
    """Set/replace scalar frontmatter keys, preserving every other line as-is."""
    lines = list(fm_lines)
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", k) for k in fields):
        raise ValueError("frontmatter field names must be single scalar keys")
    remaining = dict(fields)
    for i, line in enumerate(lines):
        m = _knowledge_schema._FM_SCALAR_RE.match(line)
        if m and m[2] in remaining:
            key = m[2]
            if i + 1 < len(lines) and (lines[i + 1].startswith((" ", "\t", "- "))):
                raise ValueError("refusing to replace a non-scalar frontmatter field")
            lines[i] = f"{m[1]}{key}{m[1]}: {_yaml_scalar(remaining.pop(key))}"
    for k, v in remaining.items():
        lines.append(f"{k}: {_yaml_scalar(v)}")
    return lines


# ---- Write Quality v2.1: hardened section-merge, precision entity index & graph cohesion ----

_GRAPH_HUB_ROOT_FILES = frozenset({
    "index.md", "log.md", "home.md", "_claude.md", "agents.md", "catchup.md", "install.md",
})
_GRAPH_HUB_FOLDERS = frozenset({
    "logs", "daily", "dev logs", "templates", "raw", "günlük", "gunluk",
})
_TR_APOSTROPHE_SUFFIX_RE = re.compile(
    r"['’ʼ](?:nin|nın|nun|nün|in|ın|un|ün|den|dan|ten|tan|deki|daki|teki|taki|"
    r"nde|nda|nden|ndan|de|da|te|ta|ler|lar|dir|dır|dur|dür|tir|tır|tur|tür|"
    r"yle|yla|le|la|ye|ya|yi|yı|yu|yü|ni|nı|nu|nü|ne|na|e|a|i|ı|u|ü|s|m)\b",
    re.IGNORECASE,
)
_PAREN_ACRONYM_RE = re.compile(r"\(([^()]{2,32})\)")
_TOP_BULLET_RE = re.compile(r"^([-*+])[ \t]+(.*)$")
_TRAILING_DATE_TAG_RE = re.compile(r"(?:\s*<!--\s*cm1b:[^>]+-->|\s*\(\d{4}-\d{2}(?:-\d{2})?\))+\s*$")
_ATX_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_VERSIONISH_RE = re.compile(r"v?\d+(?:\.\d+)*|\d{4}|q[1-4]|\d+(?:k|gb|mb|tb|hz|khz|mhz|ghz|w|mm|cm|kg|mah|ms|p)$")
_ALNUM_IDENT_RE = re.compile(r"(?=[a-z0-9]*[a-z])(?=[a-z0-9]*\d)[a-z0-9]{3,}$")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_HASHTAG_RE = re.compile(r"(?<!\w)#[A-Za-z0-9_/-]+")
_SEGMENT_SPLIT_RE = re.compile(r"[\r\n]+|(?<=[.!?;:])\s+|\s[-–—•|]\s")
_RELATED_SECTION_RE = re.compile(r"(?mi)^##[ \t]+(?:Related|İlgili|Ilgili)[ \t]*$.*?(?=^##[ \t]+|\Z)", re.DOTALL)
_AUTO_BLOCK_RE = re.compile(r"<!--\s*cm1b:auto\b[^>]*-->.*?(?=\n##[ \t]+|\Z)", re.DOTALL)
_RELATIONAL_ALIASES = frozenset({
    "kardesim", "annem", "babam", "esim", "abim", "ablam", "arkadasim", "hocam", "patronum",
    "brother", "sister", "mom", "dad", "mother", "father", "wife", "husband", "boss", "friend", "bestie",
})
_GENERIC_ACRONYMS = frozenset({
    "WIP", "TBD", "MVP", "FAQ", "PDF", "URL", "URI", "API", "SQL", "CLI", "GUI", "TUI",
    "CPU", "GPU", "RAM", "SSD", "HDD", "USB", "HDMI", "HTTP", "HTTPS", "JSON", "YAML",
    "HTML", "CSS", "XML", "CSV", "UTF", "EOF", "TODO", "NOTE", "INFO", "WARN", "README",
    "LLM", "MCP", "RAG", "SDK", "SSH", "DNS", "VPN", "JWT", "ORM", "STT", "TTS", "OCR",
    "NLP", "AWS", "GCP", "TLS", "SSL", "TCP", "UDP", "FTP", "CORS", "CRUD", "REST", "GRPC",
    "TOML", "INI", "PNG", "JPG", "JPEG", "SVG", "GIF", "MP3", "MP4", "WAV", "ZIP", "TAR",
    "EXE", "MSI", "DMG", "PKG", "DEB", "RPM", "ISO", "IOS", "MAC", "WIN", "WSL", "IDE",
    "GIT", "VCS", "UTC", "GMT", "BOM", "EOL", "CRLF", "SSO", "IAM", "SLA", "SLO", "KPI",
    "OKR", "ROI", "ALL", "ANY", "NEW", "OLD", "MAX", "MIN", "AVG", "SUM", "LOG", "DOC",
    "DEV", "OPS", "SEC", "NET", "WEB", "APP", "BOT", "HUB", "LAB", "PRO", "RUN", "FIX",
    "BUG", "END", "TOP", "LOW", "MID", "KEY", "TAG", "REF", "SRC", "DST", "TMP", "ENV",
    "VAR", "ARG", "OPT", "ERR", "MSG", "REQ", "RES",
})
_INITIALISM_CONNECTORS = frozenset({
    "and", "of", "the", "for", "in", "on", "to", "with", "by", "at", "from", "ve", "ile", "icin",
    "der", "die", "das", "und", "fur", "de", "du", "la", "le", "les", "et", "pour",
    "y", "en", "el", "los", "las", "para", "и", "в", "на", "для", "с",
})
_INITIALISM_SUFFIXES = frozenset({
    "project", "projects", "proje", "projesi", "app", "application", "uygulama", "uygulamasi",
    "tool", "arac", "araci", "system", "sistem", "sistemi", "hub", "home",
    "notes", "note", "not", "notu", "notlari",
})
_GENERIC_ENTITY_KEYS = frozenset({
    "note", "notes", "not", "notlar", "project", "proje", "projects", "projeler",
    "decision", "karar", "concept", "kavram", "plan", "test", "todo", "task", "gorev",
    "update", "updates", "guncelleme", "guncellemeler", "summary", "ozet", "log", "logs",
    "daily", "inbox", "wiki", "home", "index", "readme", "setup", "config", "guide",
    "data", "veri", "code", "kod", "app", "tool", "system", "sistem", "model", "agent",
    "ajan", "local", "lokal", "desktop", "mobile", "web", "server", "client", "vault",
    "kasa", "backup", "yedek", "error", "hata", "status", "durum", "review", "draft",
    "hook", "hooks", "portfoy", "portfolio", "transkripsiyon", "sarsinti", "mikrodenetleyici",
    "overview", "genel", "ayarlar", "settings", "kaynak", "source", "sources", "history",
    "gecmis", "related", "ilgili", "hardware", "donanim", "software", "yazilim", "network",
})


class _EntityKeyEntry(NamedTuple):
    path: str
    key: str
    origin: str   # stem | title | h1 | acronym | base | alias | optin
    cls: str      # strong | alias_multi | title_only | never
    is_person: bool
    exact_form: str
    require_upper: bool = False


def _is_graph_hub(rel: str) -> bool:
    low = _nfc(rel).replace("\\", "/").lower()
    if "/" not in low and low in _GRAPH_HUB_ROOT_FILES:
        return True
    first = low.split("/", 1)[0]
    return first in _GRAPH_HUB_FOLDERS


def _heading_key(text: str) -> str:
    """Case-insensitive, NFC-normalized heading key that maps Turkish İ/I/ı -> i while preserving non-Latin scripts."""
    s = unicodedata.normalize("NFC", str(text or "")).replace("I\u0307", "i").replace("i\u0307", "i")
    s = s.replace("İ", "i").replace("I", "i").replace("ı", "i")
    return " ".join(s.casefold().split())


_CJK_ENTITY_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\uff66-\uff9d]+"
)
_ZETTEL_PREFIX_RE = re.compile(r"^\d{12,14}[\s_-]+")


def _exact_entity_form(text: str) -> str:
    """Normalized form preserving diacritics and non-Latin scripts for homograph protection."""
    cleaned = unicodedata.normalize("NFKC", str(text or "")).replace("I\u0307", "i").replace("i\u0307", "i")
    cleaned = _TR_APOSTROPHE_SUFFIX_RE.sub("", cleaned)
    cleaned = cleaned.replace("İ", "i").replace("I", "i").replace("ı", "i").casefold()
    spaced = _CJK_ENTITY_RE.sub(lambda m: f" {m.group(0)} ", cleaned)
    return " ".join(re.findall(r"[^\W_]+", spaced, re.UNICODE))


def _entity_key(text: str) -> str:
    """Normalize an entity name or phrase across Latin (EN/TR/DE/FR/ES), Cyrillic, Greek, Arabic, and CJK scripts.

    Strips Turkish apostrophe suffixes (e.g. CM1B'nin -> cm1b), folds Latin diacritics,
    and preserves Cyrillic/Greek/Arabic/CJK runs so non-Latin entities never collide."""
    cleaned = unicodedata.normalize("NFKC", str(text or "")).replace("I\u0307", "i").replace("i\u0307", "i")
    cleaned = _TR_APOSTROPHE_SUFFIX_RE.sub("", cleaned)
    folded = _fold(cleaned)
    spaced = _CJK_ENTITY_RE.sub(lambda m: f" {m.group(0)} ", folded)
    return " ".join(re.findall(r"[^\W_]+", spaced, re.UNICODE))


def _classify_entity_key(
    key: str,
    raw: str,
    origin: str,
    *,
    is_person: bool,
    stem_key: str,
    title_key: str,
) -> str:
    """Assign precision class (`strong | alias_multi | title_only | never | reject`) to one key."""
    if not key:
        return "reject"
    toks = key.split()
    content = [t for t in toks if t not in _STOPWORDS and len(t) > 1]
    if not content or key in _RELATIONAL_ALIASES or all(t.isdigit() for t in toks):
        return "reject"
    if _VERSIONISH_RE.fullmatch(key):
        return "reject"
    if all(t in _GENERIC_ENTITY_KEYS for t in content):
        return "reject"

    raw_s = unicodedata.normalize("NFC", str(raw or "")).strip()
    is_acro = (
        " " not in raw_s
        and 3 <= len(raw_s) <= 10
        and raw_s.isupper()
        and raw_s not in _GENERIC_ACRONYMS
        and any(c.isalpha() for c in raw_s)
    )
    is_ident = bool(" " not in key and _ALNUM_IDENT_RE.fullmatch(key) and not _VERSIONISH_RE.fullmatch(key))
    is_camel = (
        " " not in raw_s
        and len(raw_s) >= 5
        and any(c.isupper() for c in raw_s[1:])
        and any(c.islower() for c in raw_s)
    )
    multi = len(content) >= 2

    if origin == "optin":
        return "strong"
    if is_person:
        # Person notes ONLY auto-match via multi-word full names from stem or title;
        # short nicknames/aliases (e.g. "bood", "kardeşim", "yönetmen arkadaş") are NEVER auto-matched.
        return "strong" if (origin in ("stem", "title") and multi) else "never"
    if origin == "h1":
        return "strong" if (key in (stem_key, title_key) and (multi or is_acro or is_ident or is_camel)) else "never"
    if origin in ("alias", "base"):
        if is_acro or is_ident:
            return "strong"
        return "alias_multi" if multi else "never"
    if origin == "acronym":
        return "strong" if (is_acro or is_ident) else "reject"
    # origin in ("stem", "title")
    if multi or is_acro or is_ident or is_camel:
        return "strong"
    return "title_only"


def _top_bullet_dedup_key(line: str) -> Optional[str]:
    """Exact-meaning dedup key for top-level bullets only (preserves symbols, checkboxes, and non-Latin scripts)."""
    m = _TOP_BULLET_RE.match(line)
    if not m:
        return None
    content = _TRAILING_DATE_TAG_RE.sub("", m.group(2).strip()).rstrip(". ")
    if not content:
        return None
    return " ".join(unicodedata.normalize("NFC", content).casefold().split())


def _merge_section_append(body: str, heading: str, append: str) -> Dict[str, Any]:
    """Append under an existing H2 section (deduplicating top-level bullets outside code fences)
    or create a new H2 at EOF. Works strictly on LF-normalized text."""
    if "\n" in heading or "\r" in heading:
        return {"error": "heading must be a single line"}
    clean_heading = re.sub(r"^#{1,6}[ \t]+", "", heading.strip())
    clean_heading = re.sub(r"[ \t]+#+[ \t]*$", "", clean_heading).strip()
    if not clean_heading:
        return {"error": "heading must not be empty"}
    target_key = _heading_key(clean_heading)
    norm_body = body.replace("\r\n", "\n").replace("\r", "\n")
    append_clean = append.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not append_clean:
        return {"body": norm_body, "action": "noop", "deduped_lines": 0}

    raw_lines = norm_body.split("\n")

    # Single-pass scan tracking fences, multi-line %%comments%%, and <!-- cm1b:...:start/end --> ranges.
    matches: List[int] = []
    heading_levels: Dict[int, int] = {}
    protected_ranges: List[tuple[int, int]] = []
    in_obs_comment = False
    obs_start = -1
    managed_start = -1
    for idx, line in _knowledge_schema.markdown_lines(raw_lines, in_comment=lambda: in_obs_comment):
        stripped = line.strip()
        if in_obs_comment:
            if "%%" in stripped:
                in_obs_comment = False
                protected_ranges.append((obs_start, idx + 1))
                obs_start = -1
            continue
        if stripped.startswith("%%"):
            if stripped.count("%%") >= 2:
                protected_ranges.append((idx, idx + 1))
                continue
            in_obs_comment = True
            obs_start = idx
            continue
        if re.match(r"^<!--\s*cm1b:[^:>]+:start\s*-->$", stripped):
            managed_start = idx
            continue
        if managed_start != -1 and re.match(r"^<!--\s*cm1b:[^:>]+:end\s*-->$", stripped):
            protected_ranges.append((managed_start, idx + 1))
            managed_start = -1
            continue
        if re.match(r"^<!--\s*cm1b:[^>]+-->$", stripped) and managed_start == -1:
            protected_ranges.append((idx, idx + 1))
            continue
        hm = _ATX_HEADING_RE.match(line)
        if hm:
            lvl = len(hm.group(1))
            heading_levels[idx] = lvl
            if lvl == 2 and _heading_key(hm.group(2).strip()) == target_key:
                matches.append(idx)

    if len(matches) > 1:
        return {"error": f"ambiguous heading: '## {clean_heading}' appears {len(matches)} times in this note"}

    if not matches:
        section = f"## {clean_heading}\n\n{append_clean}"
        tail = norm_body.rstrip()
        if tail == section or tail.endswith("\n\n" + section):
            return {"body": norm_body, "action": "noop", "deduped_lines": 0}
        return {"body": tail + f"\n\n{section}\n", "action": "created", "deduped_lines": 0}

    start_idx = matches[0]
    end_idx = len(raw_lines)
    for idx in range(start_idx + 1, len(raw_lines)):
        if idx in heading_levels and heading_levels[idx] <= 2:
            end_idx = idx
            break

    section_slice = raw_lines[start_idx + 1:end_idx]
    # Collect existing top-level bullets strictly outside code fences and protected ranges.
    existing_bullets: set = set()
    for offset, ln in _knowledge_schema.markdown_lines(section_slice):
        abs_idx = start_idx + 1 + offset
        if any(a <= abs_idx < b for a, b in protected_ranges):
            continue
        bk = _top_bullet_dedup_key(ln)
        if bk is not None:
            existing_bullets.add(bk)

    section_text_norm = "\n".join(section_slice).strip()
    incoming_lines = append_clean.split("\n")
    non_blank_in = sum(1 for ln in incoming_lines if ln.strip())
    if section_text_norm == append_clean or section_text_norm.endswith("\n\n" + append_clean):
        return {"body": norm_body, "action": "noop", "deduped_lines": non_blank_in}

    # Deduplicate ONLY top-level bullets outside code fences; if a parent bullet is deduped,
    # skip its indented child lines too so children never reattach to the wrong parent.
    kept_lines: List[str] = []
    deduped = 0
    visible = {idx for idx, _ in _knowledge_schema.markdown_lines(incoming_lines)}
    skip_subtree = False
    for idx, ln in enumerate(incoming_lines):
        if idx not in visible:
            skip_subtree = False
            kept_lines.append(ln)
            continue
        if skip_subtree:
            if ln.startswith((" ", "\t")) and ln.strip():
                deduped += 1
                continue
            skip_subtree = False
        bkey = _top_bullet_dedup_key(ln)
        if bkey is not None and bkey in existing_bullets:
            deduped += 1
            skip_subtree = True
            continue
        kept_lines.append(ln)

    if not any(ln.strip() for ln in kept_lines):
        return {"body": norm_body, "action": "noop", "deduped_lines": deduped}

    # Insert before trailing blank lines and BEFORE complete trailing managed/comment ranges
    # (never stepping INSIDE a multi-line comment or managed start..end block!).
    insert_at = end_idx
    while insert_at > start_idx + 1 and not raw_lines[insert_at - 1].strip():
        insert_at -= 1
    while True:
        matched_range = next(
            (rng for rng in protected_ranges if rng[0] > start_idx and rng[1] == insert_at),
            None,
        )
        if matched_range is None:
            break
        insert_at = matched_range[0]
        while insert_at > start_idx + 1 and not raw_lines[insert_at - 1].strip():
            insert_at -= 1
    # Guard against landing inside a managed/comment block that contained an inner heading.
    for rng_a, rng_b in protected_ranges:
        if rng_a < insert_at < rng_b and rng_a > start_idx:
            insert_at = rng_a
            while insert_at > start_idx + 1 and not raw_lines[insert_at - 1].strip():
                insert_at -= 1

    prev_line = raw_lines[insert_at - 1] if insert_at > start_idx else ""
    both_bullets = (_top_bullet_dedup_key(prev_line) is not None and _top_bullet_dedup_key(kept_lines[0]) is not None)
    both_table = (prev_line.lstrip().startswith("|") and kept_lines[0].lstrip().startswith("|"))
    prefix_blank = [] if (both_bullets or both_table) else [""]
    if insert_at == start_idx + 1:
        prefix_blank = [""]
    suffix_blank = [""] if (end_idx < len(raw_lines) and insert_at == end_idx) else []
    new_lines = raw_lines[:insert_at] + prefix_blank + kept_lines + suffix_blank + raw_lines[insert_at:]
    merged_text = "\n".join(new_lines).rstrip("\n") + "\n"
    return {"body": merged_text, "action": "appended", "deduped_lines": deduped}


_INDEX_SCHEMA = "entity-index/6"
_ENTITY_LOCK = Lock()
_BUILD_LOCKS: Dict[str, Lock] = {}
_ENTITY_INDEX_CACHE: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_ENTITY_CACHE_MAX_VAULTS = 4
_FM_TYPE_ANCHORED_RE = re.compile(r"(?mi)^type:\s*['\"]?([A-Za-z0-9_-]+)['\"]?\s*$")
_FM_UNVERIFIED_ALIAS_RE = re.compile(r"(?mi)^cm1b_alias_unverified:\s*true\s*$")


def _vault_build_lock(vkey: str) -> Lock:
    with _ENTITY_LOCK:
        lk = _BUILD_LOCKS.get(vkey)
        if lk is None:
            lk = Lock()
            _BUILD_LOCKS[vkey] = lk
        return lk


def _vault_cache_key(vault: Path) -> str:
    try:
        resolved = vault.resolve()
    except OSError:
        resolved = vault
    return os.path.normcase(str(resolved))


def invalidate_entity_index(vault: Optional[Path] = None) -> None:
    """Clear cached entity index for one vault or all vaults on any write/move/rollback."""
    with _ENTITY_LOCK:
        if vault is None:
            _ENTITY_INDEX_CACHE.clear()
        else:
            _ENTITY_INDEX_CACHE.pop(_vault_cache_key(vault), None)


def protection_path(vault: Path) -> Path:
    """Vault-scoped sibling of the private project bindings registry."""
    resolved = vault.resolve()
    key = hashlib.sha256(os.path.normcase(str(resolved)).encode("utf-8")).hexdigest()[:24]
    return cm1b_state_root() / "projects" / key / "protection.json"


def _protection_policy(vault: Path):
    path = protection_path(vault)
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            return _knowledge_schema.ProtectionPolicy()
        if path.resolve().is_relative_to(vault.resolve()) or any(_linked(p.lstat()) for p in (path, *path.parents)):
            raise ValueError("unsafe protection path")
        return _knowledge_schema.protection_policy(json.loads(path.read_text(encoding="utf-8-sig")))
    except (ValueError, OSError, RuntimeError) as exc:
        raise ValueError("cannot verify external protection settings") from exc


def _index_signature(notes: List[_NoteFile]) -> str:
    h = hashlib.blake2b(digest_size=16)
    h.update(_INDEX_SCHEMA.encode("ascii"))
    for n in sorted(notes, key=lambda item: item.relative):
        st = n.info
        h.update(f"{n.relative}\0{st.st_ino}\0{st.st_ctime_ns}\0{st.st_mtime_ns}\0{st.st_size}\n".encode("utf-8", "surrogatepass"))
    return h.hexdigest()


def _frontmatter_list_field(text: str, field_name: str) -> List[str]:
    """Parse a YAML list or scalar field (e.g. cm1b-link-keys) from frontmatter."""
    fm_lines, _, had_fm = _split_frontmatter(text)
    if not had_fm:
        return []
    out: List[str] = []
    collecting = False
    pat = re.compile(rf"^{re.escape(field_name)}:\s*(.*?)\s*$", re.I)
    for line in fm_lines:
        if collecting:
            item = re.match(r"^[ \t]*-[ \t]+(.+?)\s*$", line)
            if item:
                out.append(_alias_text(item.group(1)))
                continue
            if line.strip() and not line.startswith((" ", "\t")):
                collecting = False
        m = pat.match(line)
        if not m:
            continue
        raw = m.group(1).strip()
        if not raw:
            collecting = True
        elif raw.startswith("[") and raw.endswith("]"):
            out.extend(item.strip().strip("'\"") for item in raw[1:-1].split(",") if item.strip())
        else:
            out.append(_alias_text(raw))
    return [val for val in out if val]


def _clean_text_for_matching(text: str) -> str:
    """Strip frontmatter, code, comments, ## Related blocks, URLs, #tags, and existing [[wikilinks]]."""
    _, body, had_fm = _split_frontmatter(text)
    src = body if had_fm else text
    src = _RELATED_SECTION_RE.sub(" ", src)
    src = _AUTO_BLOCK_RE.sub(" ", src)
    src = _strip_non_link_regions(src)
    src = _WIKILINK_RE.sub(" ", src)
    src = _URL_RE.sub(" ", src)
    src = _HASHTAG_RE.sub(" ", src)
    return src


def _raw_surface_tokens(text: str) -> List[str]:
    """Tokenize preserving original letter case (NFC-normalized, apostrophe suffixes stripped) for strict acronym matching."""
    cleaned = unicodedata.normalize("NFC", unicodedata.normalize("NFKC", str(text or "")))
    cleaned = _TR_APOSTROPHE_SUFFIX_RE.sub("", cleaned)
    spaced = _CJK_ENTITY_RE.sub(lambda m: f" {m.group(0)} ", cleaned)
    return re.findall(r"[^\W_]+", spaced, re.UNICODE)


def _confirmed_project_initialisms(
    stem: str,
    title: str,
    fm_block: str,
    body_text: str,
    aliases: Iterable[str],
) -> List[str]:
    """Derive 3..8-letter project/area initialisms that are explicitly confirmed by the project note itself.

    Confirmation checks frontmatter tags and aliases first (fast path), scanning the cleaned body
    ONLY for remaining unconfirmed candidates. Normalizes NFD inputs to NFC before tokenization.
    """
    candidates: set[str] = set()
    for raw_name in (stem, title):
        if not raw_name:
            continue
        cleaned = _PAREN_ACRONYM_RE.sub(" ", unicodedata.normalize("NFC", raw_name))
        words = re.findall(r"[^\W_]+", cleaned, re.UNICODE)
        sig = [w for w in words if _fold(w) not in _INITIALISM_CONNECTORS and not w.isdigit()]
        sig_ns = [w for w in sig if _fold(w) not in _INITIALISM_SUFFIXES]
        for seq in (sig, sig_ns):
            if not (3 <= len(seq) <= 8):
                continue
            ini = "".join(_fold(w)[0] for w in seq if _fold(w)).upper()
            if 3 <= len(ini) <= 8 and ini.isascii() and ini.isalpha() and ini not in _GENERIC_ACRONYMS:
                candidates.add(ini)
    if not candidates:
        return []
    note_tags = {_fold(t) for t in _frontmatter_list_field(fm_block, "tags")}
    note_aliases = {_fold(a) for a in aliases}
    confirmed: List[str] = []
    remaining: List[str] = []
    for ini in sorted(candidates):
        ini_low = ini.lower()
        if ini_low in note_tags or ini_low in note_aliases:
            confirmed.append(ini)
        else:
            remaining.append(ini)
    if remaining and body_text:
        snippet = body_text[:12_000]
        # Fast C-level precheck: skip body cleaning/tokenizing when no remaining uppercase initialism can match.
        if any(ini in snippet for ini in remaining) or any(ord(ch) > 127 and ch.isupper() for ch in snippet):
            body_clean = _clean_text_for_matching(snippet)
            body_upper_folded = {_fold(tok) for tok in _raw_surface_tokens(body_clean) if tok.isupper()}
            for ini in remaining:
                if ini.lower() in body_upper_folded:
                    confirmed.append(ini)
    return sorted(confirmed)


def _match_spans(
    text: str,
    eidx: Dict[str, Any],
    *,
    allowed_classes: frozenset,
    allowed_origins: Optional[frozenset] = None,
) -> Dict[str, List[_EntityKeyEntry]]:
    """Segment-bounded, longest-match-first, non-overlapping entity matcher."""
    unique_keys: Dict[str, _EntityKeyEntry] = eidx["unique_keys"]
    if not unique_keys or not text:
        return {}
    cleaned = _clean_text_for_matching(text)
    max_ng = eidx["max_ngram"]
    out: Dict[str, List[_EntityKeyEntry]] = {}
    for seg in _SEGMENT_SPLIT_RE.split(cleaned):
        seg = seg.strip()
        if not seg:
            continue
        toks = _entity_key(seg).split()
        exact_toks = _exact_entity_form(seg).split()
        raw_toks: Optional[List[str]] = None
        same_len = len(toks) == len(exact_toks)
        i, n = 0, len(toks)
        while i < n:
            hit_span = 0
            hit_entry: Optional[_EntityKeyEntry] = None
            for span in range(min(max_ng, n - i), 0, -1):
                phrase = " ".join(toks[i:i + span])
                entry = unique_keys.get(phrase)
                if entry is None:
                    continue
                if entry.cls not in allowed_classes:
                    continue
                if allowed_origins is not None and entry.origin not in allowed_origins:
                    continue
                # Guard short pure-alpha acronyms (e.g. CMI/DRL/MAP): lazily check ALL-CAPS surface token
                # so lowercase prose words ("map", "car", "fan") never false-match and zero cost when unused!
                if span == 1 and entry.require_upper:
                    if raw_toks is None:
                        raw_toks = _raw_surface_tokens(seg)
                    if not (len(raw_toks) == n and raw_toks[i].isupper()):
                        continue
                # Symmetric single-word cross-language diacritic homograph guard ("ask" vs "aşk", "ASK" vs "AŞK"):
                if span == 1 and same_len and (entry.exact_form != entry.key or exact_toks[i] != toks[i]):
                    if exact_toks[i] != entry.exact_form:
                        continue
                hit_span = span
                hit_entry = entry
                break
            if hit_entry is not None:
                out.setdefault(hit_entry.path, []).append(hit_entry)
                i += hit_span
            else:
                i += 1
    return out


def build_entity_index(vault: Path) -> Dict[str, Any]:
    """Build a thread-safe, cached, self-calibrated canonical entity index over the vault.

    Shared single source of truth for archive_maintenance, live_capture,
    save_note graph hints, and vault_health fragmentation analysis.
    """
    reader = _VaultReadRoot(vault)
    if reader.root is None:
        return _build_entity_index_uncached(reader, [], False, _protection_policy(vault))
    vault = reader.root
    all_notes = _scan_notes(vault)
    partial = len(all_notes) > _MAX_FILES_SCANNED
    notes = all_notes[:_MAX_FILES_SCANNED]
    vkey = _vault_cache_key(vault)
    policy = _protection_policy(vault)
    sig = (_index_signature(notes), policy, partial)
    with _ENTITY_LOCK:
        cached = _ENTITY_INDEX_CACHE.get(vkey)
        if cached is not None and cached["sig"] == sig:
            _ENTITY_INDEX_CACHE.move_to_end(vkey)
            return cached["data"]

    with _vault_build_lock(vkey):
        with _ENTITY_LOCK:
            cached = _ENTITY_INDEX_CACHE.get(vkey)
            if cached is not None and cached["sig"] == sig:
                _ENTITY_INDEX_CACHE.move_to_end(vkey)
                return cached["data"]
        data = _build_entity_index_uncached(reader, notes, partial, policy)
        with _ENTITY_LOCK:
            _ENTITY_INDEX_CACHE[vkey] = {"sig": sig, "data": data}
            _ENTITY_INDEX_CACHE.move_to_end(vkey)
            while len(_ENTITY_INDEX_CACHE) > _ENTITY_CACHE_MAX_VAULTS:
                _ENTITY_INDEX_CACHE.popitem(last=False)
        return data


def _build_entity_index_uncached(reader: _VaultReadRoot, notes: List[_NoteFile], partial: bool, policy) -> MappingProxyType:
    by_path: Dict[str, Dict[str, Any]] = {}
    raw_candidates: Dict[str, List[_EntityKeyEntry]] = {}
    stem_counts: Dict[str, int] = Counter()
    all_note_stems: Dict[str, set] = {}
    documents = {}
    inbound_counts: Dict[str, int] = Counter()
    external_managed_paths: set = set()
    note_roles: Dict[str, str] = {}

    # Pass 1: collect canonical entities and complete stem inventory.
    # Preserve raw physical relative paths (`note.relative`) for disk I/O across NFD/NFC hosts!
    entries: List[tuple[str, str, _SearchEntry]] = []
    for note in notes:
        rel = note.relative
        stem = PurePosixPath(rel).stem
        skey = _link_key(stem)
        stem_counts[skey] += 1
        all_note_stems.setdefault(skey, set()).add(rel)
        entry = _scan_entry(note, reader)
        if entry is None:
            partial = True
            continue
        text = _read_safe(note.path) if entry.text.read_truncated else entry.text
        if text is None or getattr(text, "read_truncated", False):
            partial = True
            continue
        doc = documents[rel] = _knowledge_schema.document(rel, text, policy)
        note_roles[rel] = doc.role
        if doc.external:
            external_managed_paths.add(rel)
        if rel.lower().startswith("inbox/live-captures/"):
            continue
        entries.append((rel, stem, entry))
        if doc.external or _is_graph_hub(rel):
            continue
        folder = posixpath.dirname(rel).lower()
        tm = _FM_TYPE_ANCHORED_RE.search(entry.frontmatter)
        ntype = tm.group(1).lower() if tm else ""
        if _knowledge_schema.is_inbox_path(rel) or doc.role not in _knowledge_schema.CANONICAL_ENTITY_ROLES:
            continue
        is_person = doc.role == "person"
        fm_lines, body_only, had_fm = _split_frontmatter(text)
        fm_block = ("---\n" + "\n".join(fm_lines) + "\n---\n") if had_fm else ""
        fm_scalars = _knowledge_schema.parse_frontmatter_scalars(fm_block) if had_fm else {}
        declared = fm_scalars.get("title") or ""
        unverified_aliases = fm_scalars.get("cm1b_alias_unverified", "").strip().casefold() == "true"
        aliases = () if unverified_aliases else tuple(_frontmatter_aliases(fm_block))
        optin_keys = tuple(_frontmatter_list_field(fm_block, "cm1b-link-keys"))
        h1_m = re.search(r"^#[ \t]+(.+)$", _strip_non_link_regions(body_only[:4_000]), re.M)
        h1 = h1_m.group(1).strip() if h1_m and "{{" not in h1_m.group(1) else ""
        display_title = declared or stem
        stem_k = _entity_key(stem)
        title_k = _entity_key(declared) if declared else stem_k
        zettel_stem = _ZETTEL_PREFIX_RE.sub("", stem).strip()

        # Extract candidate keys with explicit origin tags.
        origin_pairs: List[tuple[str, str]] = [
            (stem, "stem"),
            *([(zettel_stem, "stem")] if zettel_stem and zettel_stem != stem else []),
            *([(declared, "title")] if declared else []),
            *([(h1, "h1")] if h1 else []),
            *((al, "alias") for al in aliases),
            *((ok, "optin") for ok in optin_keys),
        ]
        for base_name in (stem, declared):
            if not base_name:
                continue
            for paren in _PAREN_ACRONYM_RE.findall(base_name):
                origin_pairs.append((paren.strip(), "acronym"))
            without_paren = _PAREN_ACRONYM_RE.sub("", base_name).strip(" -–—:")
            if without_paren and without_paren != base_name:
                origin_pairs.append((without_paren, "base"))
        if not is_person and doc.role in ("project", "area"):
            for ini in _confirmed_project_initialisms(stem, declared, fm_block, body_only, aliases):
                origin_pairs.append((ini, "acronym"))

        cls_rank = {"strong": 3, "alias_multi": 2, "title_only": 1, "never": 0}
        origin_rank = {"optin": 6, "stem": 5, "title": 4, "acronym": 3, "h1": 2, "base": 1, "alias": 0}
        per_note_keys: Dict[str, _EntityKeyEntry] = {}
        for raw_name, origin in origin_pairs:
            k = _entity_key(raw_name)
            cls = _classify_entity_key(
                k, raw_name, origin,
                is_person=is_person, stem_key=stem_k, title_key=title_k,
            )
            if cls == "reject":
                continue
            req_upper = (
                origin in ("acronym", "alias")
                and cls == "strong"
                and " " not in k
                and len(k) <= 4
                and k.isalpha()
            )
            prev = per_note_keys.get(k)
            cand = _EntityKeyEntry(rel, k, origin, cls, is_person, _exact_entity_form(raw_name), req_upper)
            if prev is None or (cls_rank[cls], origin_rank[origin]) > (cls_rank[prev.cls], origin_rank[prev.origin]):
                per_note_keys[k] = cand

        if per_note_keys:
            for k, ke in per_note_keys.items():
                raw_candidates.setdefault(k, []).append(ke)
            acronyms = tuple(sorted({
                ke.key for ke in per_note_keys.values()
                if ke.cls == "strong" and not is_person and " " not in ke.key and (
                    ke.origin == "acronym"
                    or ke.origin == "alias"
                    or (ke.origin in ("stem", "title") and len(ke.key) <= 4)
                )
            }))
            by_path[rel] = {
                "path": rel,
                "stem": stem,
                "title": display_title,
                "type": "person" if is_person else ntype or _folder_default_type(folder),
                "role": note_roles.get(rel, ntype or _folder_default_type(folder)),
                "external_managed": rel in external_managed_paths,
                "is_person": is_person,
                "aliases": aliases,
                "acronyms": acronyms,
                "keys": tuple(ke.key for ke in per_note_keys.values() if ke.cls != "never"),
                "strong_keys": tuple(ke.key for ke in per_note_keys.values() if ke.cls == "strong"),
                "inbound": 0,
            }

    # Build key_to_paths (all non-never keys) and unique_keys (must be unique among canonicals
    # AND must not collide with any different non-canonical note stem).
    key_to_paths: Dict[str, set] = {}
    unique_keys: Dict[str, _EntityKeyEntry] = {}
    for k, items in raw_candidates.items():
        paths_for_k = {it.path for it in items if it.cls != "never"}
        if paths_for_k:
            key_to_paths[k] = paths_for_k
        if len(items) == 1 and items[0].cls != "never":
            ke = items[0]
            stem_colliders = all_note_stems.get(_link_key(k), set()) - {ke.path}
            if not stem_colliders:
                unique_keys[k] = ke

    max_ngram = min(max((len(k.split()) for k in unique_keys), default=1), 6)

    # Pass 2: inbound peer link counts (NFC + casefold) + self-vault homonym calibration.
    # Exclude CM1B's own auto-generated Related/auto blocks so the system never self-confirms guesses.
    temp_eidx = {"unique_keys": unique_keys, "max_ngram": max_ngram}
    mentions_by_key: Dict[str, int] = Counter()
    linked_mentions_by_key: Dict[str, int] = Counter()
    total_non_hub = 0
    graph = _knowledge_schema.DocumentGraph(documents)
    for rel, _, entry in entries:
        if _is_graph_hub(rel):
            continue
        total_non_hub += 1
        manual_text = _RELATED_SECTION_RE.sub("", _AUTO_BLOCK_RE.sub("", entry.text))
        all_targets: set = set()
        manual_targets: set = set()
        for src_txt, dest_set in ((entry.text, all_targets), (manual_text, manual_targets)):
            for link in _wikilinks(src_txt):
                matches = graph.resolve(link, rel)
                if len(matches) == 1 and rel not in matches:
                    dest_set.update(matches)
        for dst in all_targets:
            if dst in by_path:
                inbound_counts[dst] += 1

        if unique_keys:
            span_hits = _match_spans(
                manual_text, temp_eidx,
                allowed_classes=frozenset({"strong", "alias_multi", "title_only"}),
            )
            seen_keys_in_doc: set = set()
            for target_path, hit_entries in span_hits.items():
                if target_path == rel:
                    continue
                for he in hit_entries:
                    if he.key in seen_keys_in_doc or he.origin == "optin":
                        continue
                    seen_keys_in_doc.add(he.key)
                    mentions_by_key[he.key] += 1
                    if target_path in manual_targets:
                        linked_mentions_by_key[he.key] += 1

    # Calibrate keys against the user's actual linking behavior:
    # - demote homonyms / noisy unlinked keys to title_only
    # - promote proven single-word proper nouns (m >= 3, link rate >= 0.67) to strong
    calibrated_keys: Dict[str, _EntityKeyEntry] = {}
    demoted_keys: set = set()
    for k, ke in unique_keys.items():
        m_cnt = mentions_by_key.get(k, 0)
        l_cnt = linked_mentions_by_key.get(k, 0)
        rate = (l_cnt + 1.0) / (m_cnt + 2.0)
        is_single = " " not in k
        high_unlinked_freq = total_non_hub >= 20 and m_cnt > 0.10 * total_non_hub and l_cnt == 0
        if ke.origin == "optin":
            calibrated_keys[k] = ke
        elif ke.cls == "title_only":
            if not ke.is_person and m_cnt >= 3 and rate >= 0.67:
                calibrated_keys[k] = _EntityKeyEntry(ke.path, ke.key, ke.origin, "strong", ke.is_person, ke.exact_form, ke.require_upper)
            else:
                calibrated_keys[k] = ke
                if m_cnt >= 3 and rate < 0.5:
                    demoted_keys.add(k)
        elif (
            (is_single and m_cnt >= 3 and rate < 0.5 and not (_ALNUM_IDENT_RE.fullmatch(k) or any(c.isupper() for c in by_path[ke.path]["stem"][1:])))
            or high_unlinked_freq
            or (ke.cls == "alias_multi" and m_cnt >= 3 and rate < 0.5)
        ):
            calibrated_keys[k] = _EntityKeyEntry(ke.path, ke.key, ke.origin, "title_only", ke.is_person, ke.exact_form, ke.require_upper)
            demoted_keys.add(k)
        else:
            calibrated_keys[k] = ke

    frozen_by_path: Dict[str, MappingProxyType] = {}
    for rel, meta in by_path.items():
        meta["status"] = graph.statuses[rel]
        meta["inbound"] = inbound_counts.get(rel, 0)
        frozen_by_path[rel] = MappingProxyType(meta)

    return MappingProxyType({
        "by_path": MappingProxyType(frozen_by_path),
        "key_to_paths": MappingProxyType({k: frozenset(v) for k, v in key_to_paths.items()}),
        "unique_keys": MappingProxyType(calibrated_keys),
        "demoted_keys": frozenset(demoted_keys),
        "stem_counts": MappingProxyType(dict(stem_counts)),
        "all_note_stems": MappingProxyType({k: frozenset(v) for k, v in all_note_stems.items()}),
        "external_managed_paths": frozenset(external_managed_paths),
        "note_roles": MappingProxyType(dict(note_roles)),
        "graph": graph,
        "parent_map": MappingProxyType({k: min(v) for k, v in graph.parents.items()}),
        "parent_graph": graph.parents,
        "supersession_graph": graph.supersedes,
        "max_ngram": max_ngram,
        "total_notes": total_non_hub,
        "partial": partial,
    })


def _resolve_vault_note_ref(vault: Path, ref: str, eidx: Dict[str, Any], source_rel: str = ""):
    """Resolve structural identities first, allowing unique display titles as input shorthand."""
    raw = (ref or "").strip()
    cands = eidx["graph"].resolve(raw, source_rel)
    if len(cands) == 1:
        return next(iter(cands)), None
    if cands:
        return None, f"ambiguous target '{ref}': {', '.join(sorted(cands)[:4])}"
    if "/" not in raw:
        exact = resolve_exact_entity(vault, raw, eidx=eidx)
        if exact.get("status") == "unique" and exact.get("path"):
            return exact["path"], None
    return None, f"unresolved target note: {ref}"


def _format_curation_links(vault, rel, fields, project, relations, *, has_existing_supersedes: bool = False):
    """Canonicalize parameter shorthand. The final document determines role and graph validity."""
    keys = {k.lower(): k for k in fields}
    if relations is not None and not isinstance(relations, list):
        raise ValueError("relations must be a list of {verb, target} objects")
    if not (project or relations or keys.keys() & {"project", "parent", "supersedes"}):
        return []
    index = build_entity_index(vault)
    graph = index["graph"]

    def formatted(ref):
        path, error = _resolve_vault_note_ref(vault, ref, index, rel)
        if error:
            raise ValueError(error)
        stem = PurePosixPath(path).stem
        if graph.resolve(stem, rel) != {path}:
            return f"[[{_qualified_move_link(path[:-3], rel)}|{stem}]]"
        return f"[[{stem}]]"

    for key in ("project", "parent", "supersedes"):
        if key in keys and fields[keys[key]]:
            fields[keys[key]] = formatted(fields[keys[key]])
    if project:
        value = formatted(project)
        key = keys.get("project", "project")
        if fields.get(key) and fields[key] != value:
            raise ValueError("conflicting project parameter and set_fields['project']")
        fields[key] = value

    pairs = []
    for item in relations or ():
        if not isinstance(item, dict) or set(item) != {"verb", "target"}:
            raise ValueError("each relation requires only 'verb' and 'target'")
        verb, ref = item["verb"], item["target"]
        if not isinstance(verb, str) or verb not in _knowledge_schema.RELATION_VERB_SET:
            raise ValueError(f"unsupported relation verb: {verb}")
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError("non-empty relation target required")
        pairs.append((verb, formatted(ref)))
    successors = {link for verb, link in pairs if verb == "supersedes"}
    if len(successors) == 1 and "supersedes" not in keys and not has_existing_supersedes:
        fields["supersedes"] = next(iter(successors))
    return pairs


def _require_writable(vault, rel, *versions):
    """Apply the same physical path and metadata policy to direct and incidental writes."""
    if _knowledge_schema is None:
        raise ValueError("knowledge_schema unavailable")
    policy = _protection_policy(vault)
    if any(_knowledge_schema.is_external_managed(rel, text, policy) for text in versions):
        raise ValueError(f"refusing to modify external-managed document: {rel}")
    return policy


def _validate_final_document(vault, rel, text, *, previous=None, moved_from=None, rewrites=None):
    """Under the vault lock validate the rendered graph, including changed incoming identities."""
    try:
        policy = _require_writable(vault, rel, text)
        if previous is not None:
            _require_writable(vault, moved_from or rel, previous)
        body = _knowledge_schema.split_frontmatter(text)[1]
        _knowledge_schema.managed_blocks(body.splitlines())
        doc = _knowledge_schema.document(rel, text, policy)
        old = _knowledge_schema.document(moved_from or rel, previous, policy) if previous is not None else None
        if not moved_from and not doc.relations and doc == old:
            return None
        index = build_entity_index(vault)
        before = index["graph"]
        if index["partial"] and (doc.relations or moved_from or doc.aliases):
            raise ValueError("cannot validate structural links on a partial vault index")
        docs = dict(before.documents)
        if moved_from:
            docs.pop(moved_from, None)
        for path, (_, after, _) in (rewrites or {}).items():
            _require_writable(vault, path, after)
            docs[path] = _knowledge_schema.document(path, after, policy)
        docs[rel] = doc
        graph = _knowledge_schema.DocumentGraph(docs)
        # Do not infer safe ancestry through missing or ambiguous edges.
        new_parents = graph.parents.get(rel, frozenset()) - before.parents.get(moved_from or rel, frozenset())
        if new_parents and graph.incomplete_ancestry(rel):
            raise ValueError(f"unresolved or ambiguous parent chain for {rel}")
        existing_issues = set(before.issues)
        for issue in graph.issues:
            if issue.source == rel or issue not in existing_issues:
                raise ValueError(f"{issue.reason}: {issue.source} {issue.verb} {issue.target}")
        for verb, ref in doc.relations:
            if verb in _knowledge_schema.STRUCTURAL_VERBS or (old and (verb, ref) in old.relations):
                continue
            matches = graph.resolve(ref, rel)
            if len(matches) != 1:
                raise ValueError(f"ambiguous or unresolved relation: {ref}")
            dst, = matches
            if dst == rel:
                raise ValueError(f"self-relation is not allowed: {rel}")
            target = docs[dst]
            ok, reason = _knowledge_schema.validate_relation(
                doc.role, target.role, verb, target_external_managed=target.external)
            if not ok:
                raise ValueError(reason)
        # A rename or alias edit must never silently retarget another document's edge.
        for (source, verb, ref), target in before.edges.items():
            if source == rel and not moved_from:
                continue
            src = rel if source == moved_from else source
            dst = rel if target == moved_from else target
            adj = graph.parents if verb == "part_of" else graph.supersedes
            if dst not in adj.get(src, ()):
                raise ValueError(f"would break structural link: {source} {verb} {ref}")
    except (ValueError, OSError) as exc:
        return {"error": str(exc), "written": False}
    return None


def _folder_default_type(folder: str) -> str:
    tail = folder.rsplit("/", 1)[-1]
    return {
        "projects": "project", "concepts": "concept", "decisions": "decision",
        "people": "person", "goals": "goal", "entities": "entity", "research": "research",
    }.get(tail, "note")


def format_canonical_link(rel: str, display: Optional[str] = None, *,
                          stem_counts: Optional[Dict[str, int]] = None) -> str:
    """Format an unambiguous Obsidian [[wikilink]] for a vault-relative .md path."""
    noext = rel[:-3] if rel.lower().endswith(".md") else rel
    stem = noext.rsplit("/", 1)[-1]
    ambiguous = bool(stem_counts and stem_counts.get(_link_key(stem), 0) > 1)
    target = noext if ambiguous else stem
    if display and display.strip() and display.strip().casefold() != stem.casefold():
        return f"[[{target}|{display.strip()}]]"
    if ambiguous:
        return f"[[{noext}|{stem}]]"
    return f"[[{stem}]]"


def _canonical_primary_keys(meta: MappingProxyType) -> set:
    """Return normalized primary keys (stem, declared title, confirmed/parenthesized acronyms) of a canonical note."""
    stem = str(meta.get("stem") or "")
    title = str(meta.get("title") or "")
    out = set()
    for raw in (stem, title):
        if raw:
            k = _entity_key(raw)
            if k:
                out.add(k)
            for paren in _PAREN_ACRONYM_RE.findall(raw):
                pk = _entity_key(paren.strip())
                if pk and paren.strip() not in _GENERIC_ACRONYMS:
                    out.add(pk)
    for ac in (meta.get("acronyms") or ()):
        if ac:
            out.add(ac)
    return out


def resolve_exact_entity(
    vault: Path,
    title: str,
    aliases: Optional[List[str]] = None,
    *,
    exclude: str = "",
    eidx: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Deterministically resolve a title (and optional aliases) against canonical entities.

    Only `strong` / `title_only` primary keys qualify for `unique`; `alias_multi` matches
    return `weak_candidate`, and `never` aliases (person nicknames, generic single words)
    never auto-resolve. If title resolves to one entity and aliases point elsewhere, returns `ambiguous`.
    """
    idx = eidx if eidx is not None else build_entity_index(vault)
    by_path = idx["by_path"]
    key_to_paths = idx["key_to_paths"]
    unique_keys: Dict[str, _EntityKeyEntry] = idx["unique_keys"]
    exclude_cf = _link_key(exclude) if exclude else ""

    def _surface_ok_for_acronym(raw_in: str, key: str, exact_form: str, req_upper: bool) -> bool:
        raw_toks = _raw_surface_tokens(raw_in)
        if req_upper and not (len(raw_toks) == 1 and raw_toks[0].isupper()):
            return False
        if " " not in key:
            ex_in = _exact_entity_form(raw_in)
            if exact_form != key or ex_in != key:
                if ex_in != exact_form:
                    return False
        return True

    def _lookup_key(raw: str) -> tuple[set, set]:
        """Return (primary_matches, alias_only_matches)."""
        k = _entity_key(raw)
        if not k:
            return set(), set()
        ke = unique_keys.get(k)
        if ke is not None:
            if not _surface_ok_for_acronym(raw, ke.key, ke.exact_form, ke.require_upper):
                return set(), set()
            if ke.cls in ("strong", "title_only"):
                return {ke.path}, set()
            if ke.cls == "alias_multi":
                return set(), {ke.path}
            return set(), set()
        prim: set = set()
        acro_prim: set = set()
        weak: set = set()
        for cpath in key_to_paths.get(k, ()):
            meta = by_path.get(cpath)
            if meta is None:
                continue
            if k in _canonical_primary_keys(meta):
                is_acro_only = (
                    k in (meta.get("acronyms") or ())
                    and k != _entity_key(meta.get("stem") or "")
                    and k != _entity_key(meta.get("title") or "")
                )
                is_short_acro = is_acro_only and len(k) <= 4 and k.isalpha()
                stem_ex = _exact_entity_form(meta.get("stem") or "")
                title_ex = _exact_entity_form(meta.get("title") or "")
                ref_ex = stem_ex if _entity_key(meta.get("stem") or "") == k else (title_ex if _entity_key(meta.get("title") or "") == k else k)
                if not _surface_ok_for_acronym(raw, k, ref_ex, is_short_acro):
                    continue
                prim.add(cpath)
                if is_acro_only:
                    acro_prim.add(cpath)
            else:
                weak.add(cpath)
        # When lookup matched ONLY via an acronym (not a canonical note's own stem/title), any non-excluded
        # file whose literal stem equals that acronym (e.g. Inbox/MAP.md) makes the lookup strictly ambiguous!
        if acro_prim:
            stem_colliders = {
                p for p in idx.get("all_note_stems", {}).get(_link_key(k), set())
                if p not in prim and (not exclude_cf or _link_key(p) != exclude_cf)
            }
            if stem_colliders:
                prim = prim | stem_colliders
        return prim, weak

    title_cands, title_weak = _lookup_key(title)
    alias_cands: set = set(title_weak)
    for al in (aliases or ()):
        p_al, w_al = _lookup_key(al)
        alias_cands.update(p_al | w_al)

    if len(title_cands) == 1:
        tpath = next(iter(title_cands))
        if alias_cands and alias_cands - {tpath}:
            return {"status": "ambiguous", "path": None, "candidates": sorted(title_cands | alias_cands)}
        return {"status": "unique", "path": tpath, "candidates": [tpath]}
    if len(title_cands) > 1:
        return {"status": "ambiguous", "path": None, "candidates": sorted(title_cands)}
    if alias_cands:
        # Alias-only match without primary title match is never safe for silent merge.
        return {"status": "weak_candidate", "path": None, "candidates": sorted(alias_cands)}
    return {"status": "none", "path": None, "candidates": []}


def discover_related_notes(
    vault: Path,
    title: str,
    content: str,
    *,
    exclude: str = "",
    aliases: Optional[List[str]] = None,
    limit: int = 5,
    title_from_body: bool = False,
    eidx: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Discover verified related canonical notes using strict per-key precision classes.

    Every result carries `matched_key`, `key_origin`, `key_class`, and `persistable: bool`.
    Single-word plain aliases and person nicknames (`never`) can NEVER produce a match.
    """
    idx = eidx if eidx is not None else build_entity_index(vault)
    by_path = idx["by_path"]
    if not by_path:
        return []
    stem_counts = idx["stem_counts"]
    unique_keys: Dict[str, _EntityKeyEntry] = idx["unique_keys"]
    exclude_cf = _link_key(exclude) if exclude else ""

    def _is_excluded(cpath: str) -> bool:
        return bool(exclude_cf and _link_key(cpath) == exclude_cf)

    # {cpath: (score, reason, key_entry, persistable)}
    scored: Dict[str, tuple[float, str, _EntityKeyEntry, bool]] = {}

    # 1. Exact canonical match on full title (not bypassed when title_from_body=True)
    if not title_from_body and not idx.get("partial"):
        tk = _entity_key(title)
        ke = unique_keys.get(tk) if tk else None
        raw_t = _raw_surface_tokens(title) if (ke is not None and ke.require_upper) else ()
        upper_ok = (not ke.require_upper) or (len(raw_t) == 1 and raw_t[0].isupper()) if ke is not None else True
        ex_t = _exact_entity_form(title) if tk else ""
        diacritic_ok = (
            (not ke)
            or (ke.exact_form == ke.key and ex_t == tk)
            or (ex_t == ke.exact_form)
        )
        if (ke is not None and upper_ok and diacritic_ok and ke.cls in ("strong", "title_only")
                and ke.origin in ("stem", "title", "acronym", "optin")
                and not _is_excluded(ke.path)):
            is_stale = by_path[ke.path]["status"] != "active"
            scored[ke.path] = (1.0, "canonical_exact", ke, not is_stale)
        elif ke is None and tk and exclude_cf:
            # Only recover a stem-collision suppressed primary key when the ONLY collider is `exclude` itself,
            # never when another non-excluded note stem (e.g. Inbox/MAP.md) collides or diacritics differ!
            raw_t_all = _raw_surface_tokens(title)
            other_stem_colliders = {
                p for p in idx.get("all_note_stems", {}).get(_link_key(tk), set())
                if not _is_excluded(p)
            }
            canon_cands = [
                p for p in idx["key_to_paths"].get(tk, ())
                if not _is_excluded(p) and tk in _canonical_primary_keys(by_path[p])
                and (not other_stem_colliders or other_stem_colliders == {p})
                and (ex_t == tk or ex_t == _exact_entity_form(by_path[p].get("title") or "") or ex_t == _exact_entity_form(by_path[p].get("stem") or ""))
                and not (
                    tk in (by_path[p].get("acronyms") or ()) and len(tk) <= 4 and tk.isalpha()
                    and tk != _entity_key(by_path[p].get("stem") or "") and tk != _entity_key(by_path[p].get("title") or "")
                    and not (len(raw_t_all) == 1 and raw_t_all[0].isupper())
                )
            ]
            if len(canon_cands) == 1:
                cpath = canon_cands[0]
                is_stale = by_path[cpath]["status"] != "active"
                synth_ke = _EntityKeyEntry(cpath, tk, "title", "strong", bool(by_path[cpath].get("is_person")), _exact_entity_form(title))
                scored[cpath] = (1.0, "canonical_exact", synth_ke, not is_stale)

    # 2. Canonical parent entity named inside the title (strong stem/title/acronym/optin keys,
    # explicit uppercase acronym aliases on projects/areas, plus non-demoted single-word project/tool/company stems >= 5 chars)
    if not title_from_body and title:
        demoted = idx.get("demoted_keys", frozenset())
        title_spans = _match_spans(
            title, idx,
            allowed_classes=frozenset({"strong", "title_only"}),
            allowed_origins=frozenset({"stem", "title", "acronym", "optin", "alias"}),
        )
        for cpath, hit_entries in title_spans.items():
            if _is_excluded(cpath) or cpath in scored:
                continue
            crole = by_path[cpath].get("role") or by_path[cpath].get("type") or ""
            eligible = [
                he for he in hit_entries
                if (he.cls == "strong" and (
                    he.origin != "alias" or (not he.is_person and crole in ("project", "area"))
                ))
                or (
                    he.cls == "title_only"
                    and not he.is_person
                    and he.key not in demoted
                    and (
                        (he.origin == "acronym" and crole in ("project", "area") and (he.require_upper or _ALNUM_IDENT_RE.fullmatch(he.key)))
                        or (
                            he.origin in ("stem", "title")
                            and len(he.key) >= 5
                            and by_path[cpath].get("type") in ("project", "tool", "company")
                        )
                    )
                )
            ]
            if not eligible:
                continue
            best_ke = eligible[0]
            is_stale = by_path[cpath]["status"] != "active"
            scored[cpath] = (0.90 + min(0.05, 0.01 * len(eligible)), "canonical_parent", best_ke, not is_stale)

    # 3. Body matches — evaluated STRICTLY on the ACTUAL matched key's class, never another key of the target!
    body_spans = _match_spans(
        content[:12_000], idx,
        allowed_classes=frozenset({"strong", "alias_multi"}),
    )
    for cpath, hit_entries in body_spans.items():
        if _is_excluded(cpath) or cpath in scored:
            continue
        is_stale = by_path[cpath]["status"] != "active"
        strong_hits = [he for he in hit_entries if he.cls == "strong"]
        alias_hits = [he for he in hit_entries if he.cls == "alias_multi"]
        if strong_hits:
            rep = strong_hits[0]
            cnt = len(strong_hits)
            # Single-word non-acronym/non-ident/non-CamelCase stem requires >=2 mentions in body;
            # multi-word names, acronyms (CM1B), alnum IDs, and CamelCase brands (QuotaDeck) pass at >=1.
            meta_stem = by_path[cpath]["stem"]
            is_high_signal = (
                " " in rep.key
                or rep.origin in ("acronym", "optin")
                or bool(_ALNUM_IDENT_RE.fullmatch(rep.key))
                or (any(c.isupper() for c in meta_stem[1:]) and any(c.islower() for c in meta_stem))
            )
            if is_high_signal or cnt >= 2:
                scored[cpath] = (min(0.85, 0.65 + 0.06 * cnt), "body_related", rep, not is_stale)
        elif len(alias_hits) >= 2:
            # Multi-word alias mentioned >=2 times: hint-only (persistable=False) to protect precision!
            rep = alias_hits[0]
            scored[cpath] = (min(0.75, 0.60 + 0.05 * len(alias_hits)), "body_related", rep, False)

    ranked = sorted(
        scored.items(),
        key=lambda item: (-int(item[1][3]), -item[1][0], -by_path[item[0]]["inbound"], item[0]),
    )[:limit]
    out: List[Dict[str, Any]] = []
    for cpath, (score, reason, ke, persistable) in ranked:
        meta = by_path[cpath]
        out.append({
            "path": cpath,
            "title": meta["title"],
            "type": meta["type"],
            "link": format_canonical_link(cpath, stem_counts=stem_counts),
            "reason": reason,
            "score": round(score, 2),
            "matched_key": ke.key,
            "key_origin": ke.origin,
            "key_class": ke.cls,
            "persistable": persistable,
        })
    return out


_WIKILINK_SPAN_RE = re.compile(r"(!?)\[\[([^\[\]\r\n]+)\]\]")


def _vault_attachment_exists(vault: Path, target: str) -> bool:
    """Check whether a non-markdown attachment target (e.g. diagram.png, doc.pdf) exists in the vault."""
    clean = target.strip().replace("\\", "/")
    if not clean or ".." in clean.split("/"):
        return False
    direct = _resolve_in_vault(vault, clean, markdown_only=False)
    if direct is not None and direct.is_file():
        return True
    name_cf = _nfc(clean.rsplit("/", 1)[-1]).casefold()
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if not _skip_note_component(d)]
        for fn in files:
            if _nfc(fn).casefold() == name_cf:
                return True
    return False


def verify_and_clean_wikilinks(
    vault: Path,
    text: str,
    *,
    source: Optional[str] = None,
    eidx: Optional[Dict[str, Any]] = None,
) -> tuple[str, List[str]]:
    """Verify every [[wikilink]] outside code/comment regions against the live vault.

    - Same-note anchors ([[#Heading]], [[^block]]), existing attachments (![[img.png]]),
      and ambiguous real note links (len(candidates) > 1) are preserved intact.
    - Strong non-person canonical aliases (e.g. [[CM1B]]) resolve to verified canonical links
      while preserving Markdown table-escaped pipes (\\|).
    - Hallucinated/unresolved links and `never` aliases (e.g. [[bood]], [[hook]]) unwrap to plain text.
    """
    if "[[" not in text:
        return text, []
    idx = eidx if eidx is not None else build_entity_index(vault)
    stem_counts = idx["stem_counts"]
    unique_keys: Dict[str, _EntityKeyEntry] = idx["unique_keys"]
    # Build real file paths & stems (WITHOUT frontmatter aliases!) because Obsidian resolves
    # [[wikilinks]] strictly by filename/path, not by YAML `aliases:`.
    real_paths: Dict[str, set] = {}
    real_names: Dict[str, set] = {}
    for skey, rel_set in idx["all_note_stems"].items():
        real_names[skey] = set(rel_set)
        for r in rel_set:
            real_paths.setdefault(_link_key(r), set()).add(r)
    unwrapped: List[str] = []

    def _replace_segment(seg: str) -> str:
        def _sub(m: re.Match) -> str:
            bang = m.group(1)
            inner = m.group(2)
            target_part, sep, display = inner.partition("|")
            escaped = target_part.endswith("\\")
            if escaped:
                target_part = target_part[:-1]
            anchor = ""
            if "#" in target_part:
                target_part, _, rest = target_part.partition("#")
                anchor = "#" + rest
            elif "^" in target_part:
                target_part, _, rest = target_part.partition("^")
                anchor = "^" + rest
            clean_target = target_part.strip()
            # Keep same-note heading/block anchors intact.
            if not clean_target and anchor:
                return m.group(0)
            # Keep existing non-markdown attachments (![[diagram.png]], [[file.pdf]]) intact;
            # if not found as an attachment, fall through so notes like [[package.json]] (.md) still resolve!
            if _is_attachment_target(clean_target) and _vault_attachment_exists(vault, clean_target):
                return m.group(0)
            candidates = _link_targets(clean_target, real_paths, real_names, source)
            # Preserve valid unique links AND valid ambiguous real-note links (never delete real links!).
            if len(candidates) >= 1:
                return m.group(0)
            # Try canonical alias resolution ONLY for strong / alias_multi non-person keys (not stale),
            # enforcing exact diacritic form when target contains Turkish letters.
            ekey = _entity_key(clean_target)
            exact_target = _exact_entity_form(clean_target)
            ke = unique_keys.get(ekey)
            if (ke is not None and not ke.is_person and ke.cls in ("strong", "alias_multi")
                    and idx["by_path"][ke.path]["status"] == "active"
                    and (exact_target == ekey or exact_target == ke.exact_form)):
                label = display.strip() if sep else clean_target
                link = format_canonical_link(ke.path, display=label, stem_counts=stem_counts)
                pipe = "\\|" if escaped else "|"
                if "|" in link:
                    left, right = link[2:-2].split("|", 1)
                    return f"{bang}[[{left}{anchor}{pipe}{right}]]"
                return f"{bang}[[{link[2:-2]}{anchor}]]"
            # Unresolved / hallucinated / weak-alias link -> unwrap to clean plain text
            unwrapped.append(clean_target)
            return (display.strip() if sep and display.strip() else clean_target)
        return _WIKILINK_SPAN_RE.sub(_sub, seg)

    # Preserve fenced code blocks, inline code spans, %%comments%%, and HTML comments verbatim.
    out_lines = text.splitlines(keepends=True)
    in_obs_comment = False
    in_html_comment = False
    for line_index, line in _knowledge_schema.markdown_lines(
        out_lines, in_comment=lambda: in_obs_comment or in_html_comment
    ):
        rebuilt: List[str] = []
        i, n = 0, len(line)
        plain_start = 0
        while i < n:
            if in_obs_comment:
                close_at = line.find("%%", i)
                if close_at == -1:
                    rebuilt.append(line[i:])
                    plain_start = i = n
                else:
                    rebuilt.append(line[i:close_at + 2])
                    in_obs_comment = False
                    plain_start = i = close_at + 2
                continue
            if in_html_comment:
                close_at = line.find("-->", i)
                if close_at == -1:
                    rebuilt.append(line[i:])
                    plain_start = i = n
                else:
                    rebuilt.append(line[i:close_at + 3])
                    in_html_comment = False
                    plain_start = i = close_at + 3
                continue
            if line.startswith("%%", i):
                if i > plain_start:
                    rebuilt.append(_replace_segment(line[plain_start:i]))
                rebuilt.append("%%")
                in_obs_comment = True
                plain_start = i = i + 2
                continue
            if line.startswith("<!--", i):
                if i > plain_start:
                    rebuilt.append(_replace_segment(line[plain_start:i]))
                rebuilt.append("<!--")
                in_html_comment = True
                plain_start = i = i + 4
                continue
            if line[i] == "`":
                j = i
                while j < n and line[j] == "`":
                    j += 1
                ticks = line[i:j]
                end = line.find(ticks, j)
                while end != -1 and (
                    (end > j and line[end - 1] == "`")
                    or (end + len(ticks) < n and line[end + len(ticks)] == "`")
                ):
                    end = line.find(ticks, end + 1)
                if end != -1:
                    if i > plain_start:
                        rebuilt.append(_replace_segment(line[plain_start:i]))
                    rebuilt.append(line[i:end + len(ticks)])
                    plain_start = i = end + len(ticks)
                    continue
                i = j
                continue
            i += 1
        if plain_start < n:
            rebuilt.append(_replace_segment(line[plain_start:]))
        out_lines[line_index] = "".join(rebuilt)
    return "".join(out_lines), unwrapped


def _save_graph_hints(vault: Path, rel: str, title: str, body: str, *,
                      aliases: Optional[List[str]] = None) -> Dict[str, Any]:
    """Compute non-mutating graph-cohesion hints for direct save_note calls."""
    existing_links = _wikilinks(body)
    paths, names, _ = _link_inventory(vault, with_links=False)
    linked_targets: set = set()
    for link in existing_links:
        cands = _link_targets(link, paths, names, rel)
        if len(cands) == 1:
            dst = next(iter(cands))
            if dst != rel and not _is_graph_hub(dst):
                linked_targets.add(dst)

    discovered = discover_related_notes(vault, title, body, exclude=rel, aliases=aliases, limit=5)
    unlinked = [item for item in discovered if item["path"] not in linked_targets]
    if not unlinked:
        return {}
    strong_related = [item for item in unlinked if item.get("persistable")]
    possible_only = [item for item in unlinked if not item.get("persistable")]
    hints: Dict[str, Any] = {}
    if strong_related:
        hints["related_notes"] = strong_related
    if possible_only:
        hints["possible_related"] = possible_only
    exact_canon = [item for item in strong_related if item["reason"] == "canonical_exact"]
    parent_canon = [item for item in strong_related if item["reason"] == "canonical_parent"]
    if exact_canon or parent_canon:
        hints["canonical_candidates"] = (exact_canon + parent_canon)[:3]
    if not linked_targets and strong_related:
        if exact_canon:
            top = exact_canon[0]
            hints["graph_hint"] = (
                f"Note has 0 peer wikilinks and matches canonical note {top['link']} ({top['path']}). "
                "Consider updating the canonical note with obsidian_update_note instead of keeping a separate note."
            )
        else:
            top = (parent_canon or strong_related)[0]
            hints["graph_hint"] = (
                f"Note has 0 peer wikilinks; appears related to {top['link']} ({top['path']}). "
                "Consider adding a ## Related section linking to it."
            )
    if rel.lower().startswith("inbox/") and exact_canon:
        top = exact_canon[0]
        hints["fragmentation_warning"] = (
            f"Saved under Inbox/ while canonical note {top['link']} ({top['path']}) has the same identity. "
            "Consolidate into the canonical note to avoid vault fragmentation."
        )
    return hints
