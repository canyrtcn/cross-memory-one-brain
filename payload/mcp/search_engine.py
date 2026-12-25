"""Pure-stdlib, cross-platform hybrid retrieval engine for CM1B Obsidian vaults.

Implements:
- Incremental, thread-safe in-memory BM25F inverted index (title/aliases/H1,
  inbound wikilink anchors, body) with pre-saturation exact+stem combination.
- Multilingual morphology: Turkish F5 prefix truncation + agglutinative suffix
  stemming & softening, English Porter stemming + irregular lemmas (never
  applied to Turkish tokens), CJK overlapping bigrams, hyphenated compounds,
  and bilingual EN/TR canonical calendar date tokens (ym:YYYY-MM, ymd:YYYY-MM-DD).
- Pre-stemming O(L) SymSpell delete-1 typo recovery for zero-DF query tokens.
- Multi-granularity passage scoring: section-window BM25+ with Sequential
  Dependence Model (SDM) proximity + LogSumExp smooth-max aggregation +
  coverage-gated atomic paragraph/bullet micro-blocks.
- Rank-1-safe selective passage-level RM3 expansion and Diaz (2005)
  cluster-hypothesis passage score regularization on ranks 2..K.
- Duration-aware supersession-cluster recency for competing dated versions.
- Bruch et al. (TOIS 2023) TM2C2 score-normalized hybrid fusion with
  SNR+coverage query-adaptive alpha, dense spread confidence, LogSumExp chunk
  aggregation, and aligned chunk-level lexical+dense fusion with corroboration.
"""
from __future__ import annotations

from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field, replace
from functools import lru_cache
import math
from pathlib import PurePosixPath
import re
from threading import Lock
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

# ── Multilingual stopwords ("may" intentionally kept for calendar month May) ──
STOPWORDS = frozenset(
    "the a an and or but of to for in on at by with from as is are was were be been "
    "being do does did doing have has had this that these those it its their there here "
    "what when where who whom which why how whose will would can could should might "
    "i you he she we they me him her us them my your his our about into over under than "
    "then so if not no yes all any some more most other out up down off again "
    # Folded Turkish function words
    "ve ile icin olan nasil gibi kadar sonra once veya ama cok daha bir bu su ne ki ya en "
    "her sey kendi olarak var yok ise ancak fakat burada".split()
)

# Short 2-char function words that add noise; keeps meaningful 2-char tokens (AI, UK, US, Go, 3D, 25, 8).
SHORT_NOISE = frozenset(
    "a an am as at be by do go he hi if in is it me my no of oh ok on or so to up us we "
    "bu da de ki mi mu ne ve ya".split()
)

# Standard English irregular verb & noun lemmas (general-purpose linguistics, O(1) lookup).
IRREGULAR_EN: Dict[str, str] = {
    "ate": "eat", "eaten": "eat",
    "became": "become", "began": "begin", "begun": "begin",
    "broke": "break", "broken": "break",
    "brought": "bring", "built": "build", "bought": "buy",
    "caught": "catch", "chose": "choose", "chosen": "choose",
    "came": "come", "dealt": "deal", "dug": "dig",
    "drew": "draw", "drawn": "draw", "drank": "drink", "drunk": "drink",
    "drove": "drive", "driven": "drive",
    "fell": "fall", "fallen": "fall", "fed": "feed", "felt": "feel",
    "fought": "fight", "found": "find", "flew": "fly", "flown": "fly",
    "forgot": "forget", "forgotten": "forget", "forgave": "forgive", "forgiven": "forgive",
    "froze": "freeze", "frozen": "freeze",
    "gave": "give", "given": "give", "went": "go", "gone": "go",
    "grew": "grow", "grown": "grow", "hung": "hang", "heard": "hear",
    "hid": "hide", "hidden": "hide", "held": "hold",
    "kept": "keep", "knew": "know", "known": "know",
    "laid": "lay", "led": "lead", "left": "leave", "lent": "lend",
    "lost": "lose", "made": "make", "meant": "mean", "met": "meet",
    "paid": "pay", "ran": "run", "rang": "ring", "rung": "ring",
    "rode": "ride", "ridden": "ride", "rose": "rise", "risen": "rise",
    "said": "say", "saw": "see", "seen": "see", "sold": "sell",
    "sent": "send", "shook": "shake", "shaken": "shake", "shone": "shine",
    "shot": "shoot", "showed": "show", "shown": "show",
    "sang": "sing", "sung": "sing", "sank": "sink", "sunk": "sink",
    "sat": "sit", "slept": "sleep", "spoke": "speak", "spoken": "speak",
    "spent": "spend", "stood": "stand", "stole": "steal", "stolen": "steal",
    "stuck": "stick", "swam": "swim", "swum": "swim",
    "took": "take", "taken": "take", "taught": "teach",
    "tore": "tear", "torn": "tear", "told": "tell", "thought": "think",
    "threw": "throw", "thrown": "throw",
    "understood": "understand", "woke": "wake", "woken": "wake",
    "wore": "wear", "worn": "wear", "won": "win",
    "wrote": "write", "written": "write",
    "children": "child", "people": "person", "men": "man", "women": "woman",
    "feet": "foot", "teeth": "tooth", "geese": "goose", "mice": "mouse",
    "lives": "life", "wives": "wife", "knives": "knife", "leaves": "leaf",
    "wolves": "wolf", "shelves": "shelf", "halves": "half", "loaves": "loaf",
}

_MONTHS: Dict[str, str] = {
    "january": "01", "jan": "01", "ocak": "01",
    "february": "02", "feb": "02", "subat": "02",
    "march": "03", "mar": "03", "mart": "03",
    "april": "04", "apr": "04", "nisan": "04",
    "may": "05", "mayis": "05",
    "june": "06", "jun": "06", "haziran": "06",
    "july": "07", "jul": "07", "temmuz": "07",
    "august": "08", "aug": "08", "agustos": "08",
    "september": "09", "sep": "09", "sept": "09", "eylul": "09",
    "october": "10", "oct": "10", "ekim": "10",
    "november": "11", "nov": "11", "kasim": "11",
    "december": "12", "dec": "12", "aralik": "12",
}
_MONTH_ALT = "|".join(sorted(_MONTHS.keys(), key=len, reverse=True))
_ISO_DATE_RE = re.compile(r"\b((?:19|20)\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])\b")
_DMY_DATE_RE = re.compile(rf"\b([12]?\d|3[01])(?:st|nd|rd|th)?\s+({_MONTH_ALT}),?\s+((?:19|20)\d{{2}})\b")
_MDY_DATE_RE = re.compile(rf"\b({_MONTH_ALT})\s+([12]?\d|3[01])(?:st|nd|rd|th)?,?\s+((?:19|20)\d{{2}})\b")
_MY_DATE_RE = re.compile(rf"\b({_MONTH_ALT}),?\s+((?:19|20)\d{{2}})\b")

_CJK_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\uff66-\uff9d]+"
)
_TR_CHARS_RE = re.compile(r"[çğıİöşüÇĞÖŞÜ]")
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_HYPHEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")
_DATE_FM_RE = re.compile(r"(?m)^(?:updated|date):\s*['\"]?(\d{4}-\d{2}-\d{2})")
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")
_BULLET_LINE_RE = re.compile(r"^(?:[-*+]\s|\d+[.)]\s)")

# Multilingual temporal & answer-type cues (duration takes priority over recency).
_DURATION_CUES = re.compile(
    r"(?i)\b(?:how\s+long|since\s+when|for\s+how\s+long|ne\s+zamandir|kac\s+(?:yildir|aydir|gundur))\b"
)
_RECENCY_CUES = re.compile(
    r"(?i)\b(?:currently|current|now|today|latest|still|anymore|actual|simdi|guncel|hala|halen|artik|bugun)\b"
)
_HISTORICAL_CUES = re.compile(
    r"(?i)\b(?:originally|first|used\s+to|initially|before|previously|ilk|eskiden|onceden)\b"
)
_WHEN_CUES = re.compile(
    r"(?i)\b(?:when|what\s+(?:date|year|month|day|time)|ne\s+zaman|hangi\s+(?:tarih|yil|ay))\b"
)
_HOW_MANY_CUES = re.compile(
    r"(?i)\b(?:how\s+(?:many|much|often|old)|kac\s+(?:tane|kez|defa|yas))\b"
)
_DATE_IN_TEXT_RE = re.compile(
    r"(?i)\b(?:\d{4}-\d{2}-\d{2}|(?:19|20)\d{2}|january|february|march|april|may|june|july|august|"
    r"september|october|november|december|ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik|"
    r"yesterday|last\s+(?:week|month|year|weekend)|next\s+(?:week|month|year))\b"
)
_NUM_IN_TEXT_RE = re.compile(
    r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|twice|once|couple|several|dozen|bir|iki|uc|dort|bes)\b",
    re.I,
)

_VOWELS = "aeiou"


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    if hasattr(math, "sumprod"):
        return math.sumprod(a, b)
    return sum(x * y for x, y in zip(a, b))


@lru_cache(maxsize=65536)
def porter_stem(word: str) -> str:
    """Standard Porter English stemmer (pure stdlib, ASCII alpha len >= 4)."""
    if len(word) < 4 or not word.isascii() or not word.isalpha():
        return word

    def cons(w: str, i: int) -> bool:
        ch = w[i]
        if ch in _VOWELS:
            return False
        if ch == "y":
            return i == 0 or not cons(w, i - 1)
        return True

    def measure(w: str) -> int:
        n = 0
        i = 0
        length = len(w)
        while i < length and cons(w, i):
            i += 1
        while i < length:
            while i < length and not cons(w, i):
                i += 1
            if i >= length:
                break
            while i < length and cons(w, i):
                i += 1
            n += 1
        return n

    def has_vowel(w: str) -> bool:
        return any(not cons(w, i) for i in range(len(w)))

    def double_c(w: str) -> bool:
        return len(w) >= 2 and w[-1] == w[-2] and cons(w, len(w) - 1)

    def cvc(w: str) -> bool:
        length = len(w)
        return (
            length >= 3
            and cons(w, length - 1)
            and not cons(w, length - 2)
            and cons(w, length - 3)
            and w[-1] not in "wxy"
        )

    w = word
    if w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("ies") and len(w) > 4:
        w = w[:-2]
    elif w.endswith("ies") and len(w) == 4:
        w = w[:-1]
    elif not w.endswith("ss") and w.endswith("s") and len(w) > 3:
        w = w[:-1]

    step1b = False
    if w.endswith("eed"):
        if measure(w[:-3]) > 0:
            w = w[:-1]
    elif w.endswith("ed") and has_vowel(w[:-2]):
        w = w[:-2]
        step1b = True
    elif w.endswith("ing") and has_vowel(w[:-3]):
        w = w[:-3]
        step1b = True

    if step1b:
        if w.endswith(("at", "bl", "iz")):
            w += "e"
        elif double_c(w) and w[-1] not in "lsz":
            w = w[:-1]
        elif measure(w) == 1 and cvc(w):
            w += "e"

    if w.endswith("y") and len(w) > 3 and has_vowel(w[:-1]):
        w = w[:-1] + "i"

    for suf, rep in (
        ("ational", "ate"), ("tional", "tion"), ("enci", "ence"), ("anci", "ance"),
        ("izer", "ize"), ("abli", "able"), ("alli", "al"), ("entli", "ent"),
        ("eli", "e"), ("ousli", "ous"), ("ization", "ize"), ("ation", "ate"),
        ("ator", "ate"), ("alism", "al"), ("iveness", "ive"), ("fulness", "ful"),
        ("ousness", "ous"), ("aliti", "al"), ("iviti", "ive"), ("biliti", "ble"),
        ("logi", "log"),
    ):
        if w.endswith(suf):
            stem = w[:-len(suf)]
            if measure(stem) > 0:
                w = stem + rep
            break

    for suf, rep in (
        ("icate", "ic"), ("ative", ""), ("alize", "al"), ("iciti", "ic"),
        ("ical", "ic"), ("ful", ""), ("ness", ""), ("ship", ""), ("ment", ""),
    ):
        if w.endswith(suf):
            stem = w[:-len(suf)]
            if measure(stem) > 0 and len(stem) >= 3:
                w = stem + rep
            break

    for suf in (
        "al", "ance", "ence", "er", "ic", "able", "ible", "ant", "ement",
        "ment", "ent", "ou", "ism", "ate", "iti", "ous", "ive", "ize",
    ):
        if w.endswith(suf):
            stem = w[:-len(suf)]
            if measure(stem) > 1 and len(stem) >= 3:
                w = stem
            break
    else:
        if w.endswith("ion") and len(w) > 4 and w[-4] in "st" and measure(w[:-3]) > 1:
            w = w[:-3]

    if w.endswith("e"):
        stem = w[:-1]
        ms = measure(stem)
        if ms > 1 or (ms == 1 and not cvc(stem)):
            w = stem
    if measure(w) > 1 and double_c(w) and w.endswith("l"):
        w = w[:-1]

    return w


@lru_cache(maxsize=65536)
def tr_f5_stem(word: str) -> str:
    """F5 prefix truncation for Turkish IR (Can et al., JASIST 2008) + consonant softening."""
    w = word[:5] if len(word) >= 6 else word
    if len(w) >= 4 and w[-1] in "bg":
        w = w[:-1] + ("p" if w[-1] == "b" else "k")
    return w


def detect_turkish(text: str, *, threshold: int = 3) -> bool:
    if not text:
        return False
    return len(_TR_CHARS_RE.findall(text[:4000])) >= threshold


def temporal_intent(query: str, fold_fn: Callable[[str], str]) -> float:
    """Return +1.0 (recency), -1.0 (historical), 0.0 (duration), or +0.35 (mild default)."""
    folded = fold_fn(query)
    if _DURATION_CUES.search(folded):
        return 0.0
    if _RECENCY_CUES.search(folded):
        return 1.0
    if _HISTORICAL_CUES.search(folded):
        return -1.0
    return 0.35


def is_current_intent(query: str, fold_fn: Callable[[str], str]) -> bool:
    """True when the query asks about the current state (excluding duration questions like 'how long')."""
    folded = fold_fn(query)
    if _DURATION_CUES.search(folded):
        return False
    return bool(_RECENCY_CUES.search(folded))


def extract_canonical_dates(folded_text: str) -> List[str]:
    """Emit canonical ym:YYYY-MM and ymd:YYYY-MM-DD tokens from ISO or EN/TR natural dates."""
    out: List[str] = []
    for y, m, d in _ISO_DATE_RE.findall(folded_text):
        out.append(f"ym:{y}-{m}")
        out.append(f"ymd:{y}-{m}-{d}")
    for d, mon, y in _DMY_DATE_RE.findall(folded_text):
        m = _MONTHS[mon]
        out.append(f"ym:{y}-{m}")
        out.append(f"ymd:{y}-{m}-{int(d):02d}")
    for mon, d, y in _MDY_DATE_RE.findall(folded_text):
        m = _MONTHS[mon]
        out.append(f"ym:{y}-{m}")
        out.append(f"ymd:{y}-{m}-{int(d):02d}")
    for mon, y in _MY_DATE_RE.findall(folded_text):
        m = _MONTHS[mon]
        out.append(f"ym:{y}-{m}")
    return out


def _dl_le1(a: str, b: str) -> bool:
    """Exact Damerau-Levenshtein <= 1 check (insert, delete, substitute, adjacent swap)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) <= 1:
            return True
        return (
            len(diffs) == 2
            and diffs[1] == diffs[0] + 1
            and a[diffs[0]] == b[diffs[1]]
            and a[diffs[1]] == b[diffs[0]]
        )
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = diff = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diff += 1
            if diff > 1:
                return False
            j += 1
    return True


def _dual_stems(
    folded_word: str,
    *,
    is_turkish: bool,
    tr_stem_fn: Callable[[str], str],
    include_both: bool = False,
) -> Tuple[str, ...]:
    """Return namespaced morphological stems so English Porter never mangles Turkish."""
    if len(folded_word) < 3 or folded_word.isdigit():
        return (folded_word,)
    out: List[str] = []
    if is_turkish or include_both:
        f5 = "tr:" + tr_f5_stem(folded_word)
        out.append(f5)
        trs = "trs:" + tr_stem_fn(folded_word)
        if trs != f5:
            out.append(trs)
    if not is_turkish or include_both:
        lemma = IRREGULAR_EN.get(folded_word)
        if lemma:
            out.append("en:" + porter_stem(lemma))
        elif len(folded_word) >= 4:
            out.append("en:" + porter_stem(folded_word))
        elif not out:
            out.append(folded_word)
    return tuple(dict.fromkeys(out))


def tokenize_dual(
    text: str,
    *,
    fold_fn: Callable[[str], str],
    tr_stem_fn: Callable[[str], str],
    is_turkish: bool,
    include_both_stems: bool = False,
) -> Tuple[List[str], List[str]]:
    """Return (exact_folded_tokens, stem_tokens) preserving CJK bigrams, dates, compounds, 2-char entities."""
    low = fold_fn(text)
    exact: List[str] = []
    stems: List[str] = []
    for run in _CJK_RE.findall(low):
        if len(run) == 1:
            exact.append(run)
            stems.append(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                exact.append(bg)
                stems.append(bg)
    non_cjk = _CJK_RE.sub(" ", low)
    for w in _ASCII_WORD_RE.findall(non_cjk):
        if len(w) == 1 and not w.isdigit():
            continue
        if len(w) == 2 and w in SHORT_NOISE:
            continue
        exact.append(w)
        st = _dual_stems(w, is_turkish=is_turkish, tr_stem_fn=tr_stem_fn, include_both=include_both_stems)
        stems.extend(st)
    for m in _HYPHEN_RE.finditer(non_cjk):
        joined = m.group(0).replace("-", "")
        if not joined.isdigit() and 4 <= len(joined) <= 48:
            exact.append(joined)
            stems.extend(_dual_stems(joined, is_turkish=is_turkish, tr_stem_fn=tr_stem_fn, include_both=include_both_stems))
    for dt in extract_canonical_dates(non_cjk):
        exact.append(dt)
        stems.append(dt)
    return exact, stems


def split_passages(body: str, window_words: int = 120, stride_words: int = 60) -> List[str]:
    """Heading- and paragraph-aligned overlapping passage splitter."""
    passages: List[str] = []
    for sec in re.split(r"(?m)(?=^#{1,6}\s)", body):
        sec = sec.strip()
        if not sec:
            continue
        paras = [p.strip() for p in re.split(r"\n[ \t]*\n", sec) if p.strip()]
        if not paras:
            continue
        heading = paras[0] if paras[0].startswith("#") else ""
        if len(sec.split()) <= window_words:
            passages.append(sec)
        else:
            cur: List[str] = []
            cur_w = 0
            for p in paras:
                pw = len(p.split())
                if cur and cur_w + pw > window_words:
                    passages.append("\n\n".join(cur))
                    keep: List[str] = []
                    kw = 0
                    for prev in reversed(cur):
                        wlen = len(prev.split())
                        if kw + wlen > (window_words - stride_words) and keep:
                            break
                        keep.append(prev)
                        kw += wlen
                    keep.reverse()
                    cur = ([heading] if heading and (not keep or keep[0] != heading) else []) + keep
                    cur_w = sum(len(x.split()) for x in cur)
                cur.append(p)
                cur_w += pw
            if cur:
                passages.append("\n\n".join(cur))
    return passages or [body]


def split_micro_blocks(body: str) -> List[str]:
    """Split Markdown body into atomic paragraphs and bullet items."""
    blocks: List[str] = []
    for para in re.split(r"\n[ \t]*\n", body):
        para = para.strip()
        if not para:
            continue
        lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        bullet_lines = [ln for ln in lines if _BULLET_LINE_RE.match(ln)]
        if len(bullet_lines) >= 3 and len(bullet_lines) >= 0.6 * len(lines):
            blocks.extend(lines)
        else:
            blocks.append(para)
    return blocks or [body]


def contextual_chunks(
    rel: str,
    text: str,
    *,
    frontmatter: str = "",
    body_start: int = 0,
    aliases: Sequence[str] = (),
    window_words: int = 128,
    stride_words: int = 72,
) -> List[Tuple[str, int, int]]:
    """Return [(contextual_chunk_text, body_char_start, body_char_end), ...] for embedding.

    Prepends compact Title | Date | Aliases framing (capped so headers do not swamp
    very short notes) and preserves paragraph/heading boundaries plus exact body spans
    for aligned chunk-level lexical+dense fusion at query time.
    """
    body = text[body_start:]
    stem = PurePosixPath(rel).stem
    parts = [stem]
    dm = _DATE_FM_RE.findall(frontmatter) if frontmatter else []
    if dm:
        parts.append(f"Date: {max(dm)}")
    for fl in body[:280].splitlines()[:5]:
        if "date:" in fl.lower() and fl.strip() not in parts:
            parts.append(fl.strip())
            break
    if aliases:
        parts.append("Aliases: " + ", ".join(str(a).strip() for a in aliases[:5] if str(a).strip()))
    full_header = " | ".join(parts)

    # Track paragraph spans inside body cleanly
    raw_chunks: List[Tuple[str, int, int]] = []
    sec_starts = [m.start() for m in re.finditer(r"(?m)^#{1,6}\s", body)]
    if not sec_starts or sec_starts[0] != 0:
        sec_starts = [0] + sec_starts
    sec_bounds = [(sec_starts[i], sec_starts[i + 1] if i + 1 < len(sec_starts) else len(body))
                  for i in range(len(sec_starts))]

    for s_a, s_b in sec_bounds:
        sec = body[s_a:s_b]
        if not sec.strip():
            continue
        paras: List[Tuple[str, int, int]] = []
        for pm in re.finditer(r"\S.*?(?=\n[ \t]*\n|\Z)", sec, re.S):
            ptxt = pm.group(0).strip()
            if ptxt:
                paras.append((ptxt, s_a + pm.start(), s_a + pm.end()))
        if not paras:
            continue
        heading = paras[0][0] if paras[0][0].startswith("#") else ""
        if len(sec.split()) <= window_words:
            chunk_body = sec.strip()
            raw_chunks.append((chunk_body, paras[0][1], paras[-1][2]))
        else:
            cur: List[Tuple[str, int, int]] = []
            cur_w = 0
            for p_item in paras:
                pw = len(p_item[0].split())
                if cur and cur_w + pw > window_words:
                    chunk_body = "\n\n".join(x[0] for x in cur)
                    raw_chunks.append((chunk_body, cur[0][1], cur[-1][2]))
                    keep: List[Tuple[str, int, int]] = []
                    kw = 0
                    for prev in reversed(cur):
                        wlen = len(prev[0].split())
                        if kw + wlen > (window_words - stride_words) and keep:
                            break
                        keep.append(prev)
                        kw += wlen
                    keep.reverse()
                    if heading and (not keep or keep[0][0] != heading):
                        cur = [(heading, paras[0][1], paras[0][2])] + keep
                    else:
                        cur = keep
                    cur_w = sum(len(x[0].split()) for x in cur)
                cur.append(p_item)
                cur_w += pw
            if cur:
                chunk_body = "\n\n".join(x[0] for x in cur)
                raw_chunks.append((chunk_body, cur[0][1], cur[-1][2]))

    if not raw_chunks:
        fallback = body.strip()
        if not fallback:
            return []
        raw_chunks = [(fallback[:1200], 0, min(len(body), 1200))]

    # Prepend contextual header; keep header compact on short notes (Opus 5.5 B1 guard)
    out: List[Tuple[str, int, int]] = []
    for chunk_body, cs, ce in raw_chunks:
        # Keep full header on multi-chunk or normal-length chunks; use short title-only on tiny chunks
        hdr = full_header if (len(raw_chunks) > 1 or len(chunk_body) >= 120) else stem
        out.append((f"{hdr}\n{chunk_body}", body_start + cs, body_start + ce))
    return out


@dataclass
class _DocRecord:
    rel: str
    fp_key: str
    date_str: str
    is_tr: bool
    title_exact: Counter
    title_stem: Counter
    anchor_exact: Counter
    anchor_stem: Counter
    body_exact: Counter
    body_stem: Counter
    doc_len: int
    # Passages: list of (exact_counter, stem_counter, plen, exact_toks, stem_toks, has_date, has_num)
    sec_passages: List[Tuple[Counter, Counter, int, List[str], List[str], bool, bool]]
    # Micro-blocks: list of (exact_counter, stem_counter, mlen)
    micro_blocks: List[Tuple[Counter, Counter, int]]
    # Outgoing wikilinks for anchor maintenance
    outgoing_links: List[Tuple[str, str]]
    char_count: int


@dataclass
class _VaultIndex:
    docs: List[str] = field(default_factory=list)
    doc_idx: Dict[str, int] = field(default_factory=dict)
    records: Dict[str, _DocRecord] = field(default_factory=dict)
    exact_postings: Dict[str, List[int]] = field(default_factory=dict)
    stem_postings: Dict[str, List[int]] = field(default_factory=dict)
    exact_df: Dict[str, int] = field(default_factory=dict)
    stem_df: Dict[str, int] = field(default_factory=dict)
    sym_deletes: Dict[str, List[str]] = field(default_factory=dict)
    avgdl: float = 1.0
    # Flattened passage postings for O(query_terms) retrieval
    sec_doc: List[int] = field(default_factory=list)
    sec_exact: List[Counter] = field(default_factory=list)
    sec_stem: List[Counter] = field(default_factory=list)
    sec_lens: List[int] = field(default_factory=list)
    sec_tok_ex: List[List[str]] = field(default_factory=list)
    sec_tok_st: List[List[str]] = field(default_factory=list)
    sec_has_date: List[bool] = field(default_factory=list)
    sec_has_num: List[bool] = field(default_factory=list)
    sec_exact_postings: Dict[str, List[int]] = field(default_factory=dict)
    sec_stem_postings: Dict[str, List[int]] = field(default_factory=dict)
    sec_avgdl: float = 1.0
    # Flattened micro-block postings
    mic_doc: List[int] = field(default_factory=list)
    mic_exact: List[Counter] = field(default_factory=list)
    mic_stem: List[Counter] = field(default_factory=list)
    mic_lens: List[int] = field(default_factory=list)
    mic_exact_postings: Dict[str, List[int]] = field(default_factory=dict)
    mic_stem_postings: Dict[str, List[int]] = field(default_factory=dict)
    mic_avgdl: float = 1.0
    total_chars: int = 0
    has_tr_docs: bool = False


_INDEX_LOCK = Lock()
_VAULT_INDEXES: "OrderedDict[Tuple[str, str], _VaultIndex]" = OrderedDict()
_MAX_INDEX_SCOPES = 4
_MAX_INDEX_CHARS = 50_000_000


def clear_indexes() -> None:
    with _INDEX_LOCK:
        _VAULT_INDEXES.clear()


def _entry_fp_key(entry: Any) -> str:
    if entry.fingerprint is not None:
        return entry.fingerprint
    return f"t:{entry.modified_ns}:{len(entry.text)}"


def _build_doc_record(
    rel: str,
    entry: Any,
    *,
    fold_fn: Callable[[str], str],
    tr_stem_fn: Callable[[str], str],
    body_start_fn: Callable[[Any], int],
) -> _DocRecord:
    text = str(entry.text)
    is_tr = detect_turkish(text)
    fm = entry.frontmatter or ""
    dm = _DATE_FM_RE.findall(fm)
    date_str = max(dm) if dm else ""
    body_start = body_start_fn(entry)
    body = text[body_start:]

    title_text = (entry.title or "") + ((" " + date_str) if date_str else "")
    te, ts = tokenize_dual(title_text, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, is_turkish=is_tr, include_both_stems=True)
    be, bs = tokenize_dual(body, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, is_turkish=is_tr, include_both_stems=False)
    outgoing = [(t.strip().replace("\\", "/"), (a or "").strip()) for t, a in _WIKILINK_RE.findall(text)]

    date_header = (date_str + " ") if date_str else ""
    for fl in body[:280].splitlines()[:5]:
        if "date:" in fl.lower():
            date_header += fl + " "
            break

    sec_passages = []
    for ptxt in split_passages(body, 120, 60):
        full_p = (date_header + ptxt) if date_header else ptxt
        pe, ps = tokenize_dual(full_p, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, is_turkish=is_tr)
        if not pe:
            continue
        sec_passages.append((
            Counter(pe), Counter(ps), len(pe), pe, ps,
            bool(_DATE_IN_TEXT_RE.search(ptxt)),
            bool(_NUM_IN_TEXT_RE.search(ptxt)),
        ))

    micro_blocks = []
    for mtxt in split_micro_blocks(body):
        full_m = (date_header + mtxt) if date_header else mtxt
        me, ms = tokenize_dual(full_m, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, is_turkish=is_tr)
        if len(me) < 2:
            continue
        micro_blocks.append((Counter(me), Counter(ms), len(me)))

    return _DocRecord(
        rel=rel,
        fp_key=_entry_fp_key(entry),
        date_str=date_str,
        is_tr=is_tr,
        title_exact=Counter(te),
        title_stem=Counter(ts),
        anchor_exact=Counter(),
        anchor_stem=Counter(),
        body_exact=Counter(be),
        body_stem=Counter(bs),
        doc_len=len(be) or 1,
        sec_passages=sec_passages,
        micro_blocks=micro_blocks,
        outgoing_links=outgoing,
        char_count=len(text),
    )


def _rebuild_postings(
    vidx: _VaultIndex,
    *,
    fold_fn: Callable[[str], str],
    tr_stem_fn: Callable[[str], str],
) -> None:
    docs = sorted(vidx.records.keys())
    N = len(docs)
    doc_idx = {rel: i for i, rel in enumerate(docs)}
    stem_to_di = {PurePosixPath(rel).stem.casefold(): i for i, rel in enumerate(docs)}
    path_to_di = {rel.casefold(): i for i, rel in enumerate(docs)}

    # Refresh inbound wikilink anchor texts
    inbound: List[List[str]] = [[] for _ in range(N)]
    for di, rel in enumerate(docs):
        for tgt, alias in vidx.records[rel].outgoing_links:
            tk = tgt.casefold()
            tgt_di = path_to_di.get(tk if tk.endswith(".md") else tk + ".md")
            if tgt_di is None:
                tgt_di = stem_to_di.get(PurePosixPath(tgt).stem.casefold())
            if tgt_di is not None and tgt_di != di:
                inbound[tgt_di].append(alias or PurePosixPath(tgt).stem)

    exact_postings: Dict[str, List[int]] = defaultdict(list)
    stem_postings: Dict[str, List[int]] = defaultdict(list)
    sec_doc: List[int] = []
    sec_exact: List[Counter] = []
    sec_stem: List[Counter] = []
    sec_lens: List[int] = []
    sec_tok_ex: List[List[str]] = []
    sec_tok_st: List[List[str]] = []
    sec_has_date: List[bool] = []
    sec_has_num: List[bool] = []
    sec_ex_post: Dict[str, List[int]] = defaultdict(list)
    sec_st_post: Dict[str, List[int]] = defaultdict(list)

    mic_doc: List[int] = []
    mic_exact: List[Counter] = []
    mic_stem: List[Counter] = []
    mic_lens: List[int] = []
    mic_ex_post: Dict[str, List[int]] = defaultdict(list)
    mic_st_post: Dict[str, List[int]] = defaultdict(list)

    total_dl = 0
    total_chars = 0
    has_tr = False

    for di, rel in enumerate(docs):
        rec = vidx.records[rel]
        has_tr = has_tr or rec.is_tr
        total_dl += rec.doc_len
        total_chars += rec.char_count
        if inbound[di]:
            ae, as_ = tokenize_dual(
                " ".join(inbound[di]), fold_fn=fold_fn, tr_stem_fn=tr_stem_fn,
                is_turkish=rec.is_tr, include_both_stems=True,
            )
            rec = replace(rec, anchor_exact=Counter(ae), anchor_stem=Counter(as_))
        elif rec.anchor_exact or rec.anchor_stem:
            rec = replace(rec, anchor_exact=Counter(), anchor_stem=Counter())
        vidx.records[rel] = rec

        for tok in set(rec.title_exact) | set(rec.anchor_exact) | set(rec.body_exact):
            exact_postings[tok].append(di)
        for tok in set(rec.title_stem) | set(rec.anchor_stem) | set(rec.body_stem):
            stem_postings[tok].append(di)

        for cpe, cps, plen, pe, ps, hdate, hnum in rec.sec_passages:
            pi = len(sec_doc)
            sec_doc.append(di)
            # Inbound wikilink aliases act as note-level context for passages too
            if rec.anchor_exact:
                cpe_use = cpe + rec.anchor_exact
                cps_use = cps + rec.anchor_stem
            else:
                cpe_use, cps_use = cpe, cps
            sec_exact.append(cpe_use)
            sec_stem.append(cps_use)
            sec_lens.append(plen)
            sec_tok_ex.append(pe)
            sec_tok_st.append(ps)
            sec_has_date.append(hdate)
            sec_has_num.append(hnum)
            for tok in cpe_use:
                sec_ex_post[tok].append(pi)
            for tok in cps_use:
                sec_st_post[tok].append(pi)

        for cme, cms, mlen in rec.micro_blocks:
            mi = len(mic_doc)
            mic_doc.append(di)
            if rec.anchor_exact:
                cme_use = cme + rec.anchor_exact
                cms_use = cms + rec.anchor_stem
            else:
                cme_use, cms_use = cme, cms
            mic_exact.append(cme_use)
            mic_stem.append(cms_use)
            mic_lens.append(mlen)
            for tok in cme_use:
                mic_ex_post[tok].append(mi)
            for tok in cms_use:
                mic_st_post[tok].append(mi)

    exact_df = {t: len(v) for t, v in exact_postings.items()}
    stem_df = {t: len(v) for t, v in stem_postings.items()}

    # Build SymSpell delete-1 index for fast O(L) zero-DF typo recovery.
    # Never include tokens containing digits (IDs, versions, dates, ports must match exactly).
    sym_deletes: Dict[str, List[str]] = defaultdict(list)
    max_typo_df = max(2, N // 15) if N >= 30 else N
    for w, df_w in exact_df.items():
        if len(w) < 4 or len(w) > 24 or any(c.isdigit() for c in w) or w in STOPWORDS or ":" in w:
            continue
        if N >= 30 and df_w > max_typo_df:
            continue
        for i in range(len(w)):
            d1 = w[:i] + w[i + 1:]
            lst = sym_deletes[d1]
            if len(lst) < 6:
                lst.append(w)

    vidx.docs = docs
    vidx.doc_idx = doc_idx
    vidx.exact_postings = dict(exact_postings)
    vidx.stem_postings = dict(stem_postings)
    vidx.exact_df = exact_df
    vidx.stem_df = stem_df
    vidx.sym_deletes = dict(sym_deletes)
    vidx.avgdl = (total_dl / N) if N else 1.0
    vidx.sec_doc = sec_doc
    vidx.sec_exact = sec_exact
    vidx.sec_stem = sec_stem
    vidx.sec_lens = sec_lens
    vidx.sec_tok_ex = sec_tok_ex
    vidx.sec_tok_st = sec_tok_st
    vidx.sec_has_date = sec_has_date
    vidx.sec_has_num = sec_has_num
    vidx.sec_exact_postings = dict(sec_ex_post)
    vidx.sec_stem_postings = dict(sec_st_post)
    vidx.sec_avgdl = (sum(sec_lens) / len(sec_lens)) if sec_lens else 1.0
    vidx.mic_doc = mic_doc
    vidx.mic_exact = mic_exact
    vidx.mic_stem = mic_stem
    vidx.mic_lens = mic_lens
    vidx.mic_exact_postings = dict(mic_ex_post)
    vidx.mic_stem_postings = dict(mic_st_post)
    vidx.mic_avgdl = (sum(mic_lens) / len(mic_lens)) if mic_lens else 1.0
    vidx.total_chars = total_chars
    vidx.has_tr_docs = has_tr


def sync_index(
    scope_key: Tuple[str, str],
    sources: Dict[str, Any],
    *,
    fold_fn: Callable[[str], str],
    tr_stem_fn: Callable[[str], str],
    body_start_fn: Callable[[Any], int],
) -> _VaultIndex:
    """Incrementally sync the cached per-scope BM25F index against live scanned sources."""
    with _INDEX_LOCK:
        vidx = _VAULT_INDEXES.get(scope_key)
        if vidx is None:
            vidx = _VaultIndex()
        else:
            _VAULT_INDEXES.move_to_end(scope_key)

        removed = [rel for rel in vidx.records if rel not in sources]
        changed = [
            rel for rel, entry in sources.items()
            if rel not in vidx.records or vidx.records[rel].fp_key != _entry_fp_key(entry)
        ]

        if removed or changed:
            next_records = {rel: rec for rel, rec in vidx.records.items() if rel in sources}
            for rel in changed:
                next_records[rel] = _build_doc_record(
                    rel, sources[rel],
                    fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, body_start_fn=body_start_fn,
                )
            next_vidx = _VaultIndex(records=next_records)
            _rebuild_postings(next_vidx, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn)
            vidx = next_vidx

        _VAULT_INDEXES[scope_key] = vidx
        _VAULT_INDEXES.move_to_end(scope_key)
        while len(_VAULT_INDEXES) > _MAX_INDEX_SCOPES or (
            len(_VAULT_INDEXES) > 1
            and sum(x.total_chars for x in _VAULT_INDEXES.values()) > _MAX_INDEX_CHARS
        ):
            _VAULT_INDEXES.popitem(last=False)
        return vidx


def _symspell_lookup(word: str, vidx: _VaultIndex) -> List[Tuple[str, int]]:
    if len(word) < 4 or len(word) > 24 or any(c.isdigit() for c in word):
        return []
    cands: Set[str] = set()
    if word in vidx.sym_deletes:
        cands.update(vidx.sym_deletes[word])
    for i in range(len(word)):
        d1 = word[:i] + word[i + 1:]
        if d1 in vidx.exact_df:
            cands.add(d1)
        if d1 in vidx.sym_deletes:
            cands.update(vidx.sym_deletes[d1])
    hits = [
        (w, 1) for w in cands
        if w not in STOPWORDS and _dl_le1(word, w)
    ]
    hits.sort(key=lambda x: (-vidx.exact_df.get(x[0], 0), x[0]))
    return hits[:2]


def _extract_query_specs(
    query: str,
    vidx: _VaultIndex,
    *,
    fold_fn: Callable[[str], str],
    tr_stem_fn: Callable[[str], str],
    syn_lookup_fn: Optional[Callable[[str], Sequence[str]]] = None,
    idf_pow: float = 1.15,
    gamma: float = 0.92,
) -> Tuple[List[Tuple[str, Tuple[str, ...], float]], List[str]]:
    """Build weighted (exact_tok, stem_toks, idf_weight) specs + raw query terms."""
    is_tr_q = detect_turkish(query, threshold=1)
    include_both = vidx.has_tr_docs or is_tr_q
    low = fold_fn(query)
    raw_terms: List[str] = []
    for run in _CJK_RE.findall(low):
        if len(run) == 1:
            raw_terms.append(run)
        else:
            raw_terms.extend(run[i : i + 2] for i in range(len(run) - 1))
    non_cjk = _CJK_RE.sub(" ", low)
    for w in _ASCII_WORD_RE.findall(non_cjk):
        if w in STOPWORDS:
            continue
        if len(w) == 1 and not w.isdigit():
            continue
        if len(w) == 2 and w in SHORT_NOISE:
            continue
        raw_terms.append(w)
    if not raw_terms:
        # All-stopword fallback (e.g. "the who")
        for w in _ASCII_WORD_RE.findall(non_cjk):
            if len(w) >= 2:
                raw_terms.append(w)
    for m in _HYPHEN_RE.finditer(non_cjk):
        joined = m.group(0).replace("-", "")
        if not joined.isdigit() and 4 <= len(joined) <= 48:
            raw_terms.append(joined)
    for dt in extract_canonical_dates(non_cjk):
        raw_terms.append(dt)
    raw_terms = list(dict.fromkeys(raw_terms))

    N = len(vidx.docs) or 1

    def idf_of(df: int) -> float:
        base = math.log(1.0 + (N - df + 0.5) / (df + 0.5))
        return base ** idf_pow if idf_pow != 1.0 else base

    q_specs: List[Tuple[str, Tuple[str, ...], float]] = []
    seen_specs: Set[str] = set()
    base_terms: List[str] = []

    for w in raw_terms:
        if w.startswith(("ym:", "ymd:")):
            df_ex = vidx.exact_df.get(w, 0)
            if df_ex > 0:
                q_specs.append((w, (w,), idf_of(df_ex) * (1.25 if w.startswith("ymd:") else 1.0)))
                seen_specs.add(w)
            continue
        base_terms.append(w)
        sts = _dual_stems(w, is_turkish=is_tr_q, tr_stem_fn=tr_stem_fn, include_both=include_both)
        df_ex = vidx.exact_df.get(w, 0)
        df_st = max((vidx.stem_df.get(st, 0) for st in sts), default=0)
        if df_ex > 0 or df_st > 0:
            w_idf = idf_of(df_ex) if df_ex > 0 else (gamma * idf_of(df_st))
            q_specs.append((w, sts, w_idf))
            seen_specs.add(w)
        else:
            # Zero-DF -> pre-stemming SymSpell edit-1 recovery
            for cand, dist in _symspell_lookup(w, vidx):
                if cand in seen_specs:
                    continue
                seen_specs.add(cand)
                csts = _dual_stems(cand, is_turkish=is_tr_q, tr_stem_fn=tr_stem_fn, include_both=include_both)
                w_idf = 0.65 * idf_of(vidx.exact_df.get(cand, 1)) / (1.0 + 0.5 * (dist - 1))
                q_specs.append((cand, csts, w_idf))

    # Add bilingual vault synonyms at conservative weight (0.50)
    if syn_lookup_fn is not None:
        for w in list(base_terms):
            syns = syn_lookup_fn(w) or syn_lookup_fn(tr_stem_fn(w))
            for syn in syns:
                if syn in seen_specs:
                    continue
                sts = _dual_stems(syn, is_turkish=is_tr_q, tr_stem_fn=tr_stem_fn, include_both=include_both)
                df_ex = vidx.exact_df.get(syn, 0)
                df_st = max((vidx.stem_df.get(st, 0) for st in sts), default=0)
                if df_ex > 0 or df_st > 0:
                    seen_specs.add(syn)
                    w_idf = 0.50 * (idf_of(df_ex) if df_ex > 0 else gamma * idf_of(df_st))
                    q_specs.append((syn, sts, w_idf))

    return q_specs, base_terms


@dataclass
class LexicalOutcome:
    scores: Dict[str, float]
    hybrid_scores: Dict[str, float]
    matched_terms: Dict[str, List[str]]
    body_matches: Dict[str, List[str]]
    exact_title: Set[str]
    q_specs: List[Tuple[str, Tuple[str, ...], float]]
    base_terms: List[str]
    cov_top1: float
    has_rare_hit: bool
    snr_l: float
    best_mic_cov: Dict[str, float] = field(default_factory=dict)
    best_mic_tokset: Dict[str, Set[str]] = field(default_factory=dict)
    n_blocks: Dict[str, int] = field(default_factory=dict)


_YEAR_OR_DATE_QUERY_RE = re.compile(r"\b(?:19|20)\d{2}\b|\b\d{4}-\d{2}-\d{2}\b")


def _split_chunk_atomic_blocks(
    raw_chunk: str, *, fold_fn: Callable[[str], str], tr_stem_fn: Callable[[str], str], is_tr: bool
) -> List[Tuple[Counter, Counter]]:
    """Split a chunk into atomic blocks (paragraphs or top-level bullets + indented children)."""
    blocks_txt: List[str] = []
    cur: List[str] = []
    for line in raw_chunk.splitlines():
        s = line.strip()
        if not s:
            if cur:
                blocks_txt.append("\n".join(cur))
                cur = []
            continue
        is_top_bullet = (line.startswith(("- ", "* ", "• ")) or bool(re.match(r"^\d+[.)]\s", line)))
        is_indented = line.startswith(("  ", "\t"))
        if is_top_bullet and not is_indented:
            if cur:
                blocks_txt.append("\n".join(cur))
                cur = []
            cur.append(s)
        else:
            cur.append(s)
    if cur:
        blocks_txt.append("\n".join(cur))
    out: List[Tuple[Counter, Counter]] = []
    for bt in blocks_txt:
        ex, st = tokenize_dual(bt, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, is_turkish=is_tr)
        if ex:
            out.append((Counter(ex), Counter(st)))
    return out


def _permute_supersession_slots(
    ordered_paths: List[str],
    query: str,
    *,
    fold_fn: Callable[[str], str],
    date_fn: Callable[[str], str],
    lex_norm: Dict[str, float],
    best_mic_cov: Dict[str, float],
    best_mic_tokset: Dict[str, Set[str]],
    tau_c: float = 0.75,
    rho_l: float = 0.85,
    jac_lo: float = 0.45,
    jac_hi: float = 0.96,
    max_cluster: int = 3,
) -> List[str]:
    """Permute ONLY the existing rank slots of competing dated versions of the same fact slot.

    - Fires strictly for positive present/current intent, never for origin/historical intent
      or queries with an explicit year/calendar date anchor.
    - Membership is gated by atomic micro-block coverage + lexical near-tie + best-block
      token Jaccard in [jac_lo, jac_hi), proving the notes address the same fact slot with
      different values (immune to dense parametric bias and multi-bullet daily-note noise).
    - Reassigns ONLY the slots already occupied by the cluster (newest first), so outside
      documents are never displaced and multi-source All@5 is mathematically preserved.
    """
    if len(ordered_paths) < 2:
        return ordered_paths
    intent = temporal_intent(query, fold_fn)
    if intent <= 0.0 or _YEAR_OR_DATE_QUERY_RE.search(query):
        return ordered_paths
    top_cand = ordered_paths[:10]
    dated_high = [
        p for p in top_cand
        if date_fn(p) and best_mic_cov.get(p, 0.0) >= tau_c and lex_norm.get(p, 0.0) > 0.0
    ]
    if len(dated_high) < 2:
        return ordered_paths
    lead = max(dated_high, key=lambda p: (lex_norm.get(p, 0.0), best_mic_cov.get(p, 0.0)))
    l_lead = lex_norm.get(lead, 0.0)
    t_lead = best_mic_tokset.get(lead, set())
    if not t_lead:
        return ordered_paths
    cluster = [lead]
    for p in dated_high:
        if p == lead or lex_norm.get(p, 0.0) < rho_l * l_lead:
            continue
        tp = best_mic_tokset.get(p, set())
        union = len(t_lead | tp)
        jac = (len(t_lead & tp) / union) if union else 0.0
        if jac_lo <= jac < jac_hi:
            cluster.append(p)
    if len(cluster) < 2:
        return ordered_paths
    cluster.sort(key=lambda p: ordered_paths.index(p))
    cluster = cluster[:max_cluster]
    if len({date_fn(p) for p in cluster}) < 2:
        return ordered_paths
    slots = sorted(ordered_paths.index(p) for p in cluster)
    reordered = sorted(cluster, key=lambda p: (date_fn(p), lex_norm.get(p, 0.0), p), reverse=True)
    out = list(ordered_paths)
    for slot_i, p in zip(slots, reordered):
        out[slot_i] = p
    return out


def score_lexical(
    vidx: _VaultIndex,
    query: str,
    sources: Dict[str, Any],
    *,
    fold_fn: Callable[[str], str],
    tr_stem_fn: Callable[[str], str],
    syn_lookup_fn: Optional[Callable[[str], Sequence[str]]] = None,
    freshness_fn: Optional[Callable[[float, bool], float]] = None,
    current_intent: bool = False,
    apply_post_stages: bool = True,
    apply_supersession: bool = True,
    beta: float = 0.78,
    gamma: float = 0.92,
    idf_pow: float = 1.15,
    lam_sec: float = 1.15,
    lse_tau: float = 0.14,
    lam_mic: float = 0.42,
    sdm_weight: float = 0.28,
    rm3_lam: float = 0.18,
    cluster_mu: float = 0.24,
    sup_rho: float = 0.10,
    k1: float = 1.2,
    b: float = 0.65,
    pk1: float = 1.2,
    pb: float = 0.45,
    mb: float = 0.30,
) -> LexicalOutcome:
    """Score all matching documents using Track A V3 BM25F + MaxP/LSE + SDM + Micro + Safe RM3 + ClusterReg."""
    q_specs, base_terms = _extract_query_specs(
        query, vidx, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn,
        syn_lookup_fn=syn_lookup_fn, idf_pow=idf_pow, gamma=gamma,
    )
    if not q_specs or not vidx.docs:
        return LexicalOutcome({}, {}, {}, {}, set(), q_specs, base_terms, 0.0, False, 0.0)

    N = len(vidx.docs)
    total_q_idf = sum(w_idf for _, _, w_idf in q_specs) or 1.0
    q_fold = fold_fn(query).strip()

    # 1. Candidate union & pre-saturation BM25F
    cand_docs: Set[int] = set()
    for ex, sts, _ in q_specs:
        cand_docs.update(vidx.exact_postings.get(ex, ()))
        for st in sts:
            cand_docs.update(vidx.stem_postings.get(st, ()))
    if not cand_docs:
        return LexicalOutcome({}, {}, {}, {}, set(), q_specs, base_terms, 0.0, False, 0.0)

    doc_scores: Dict[int, float] = {}
    matched_terms: Dict[str, List[str]] = {}
    body_matches: Dict[str, List[str]] = {}
    exact_title_set: Set[str] = set()

    for di in cand_docs:
        rel = vidx.docs[di]
        rec = vidx.records[rel]
        norm = k1 * (1.0 - b + b * (rec.doc_len / vidx.avgdl))
        sc = 0.0
        m_all: List[str] = []
        m_body: List[str] = []
        for ex, sts, w_idf in q_specs:
            tf_ex_b = rec.body_exact.get(ex, 0)
            tf_ex_t = rec.title_exact.get(ex, 0)
            tf_ex_a = rec.anchor_exact.get(ex, 0)
            tf_ex = tf_ex_b + 3.5 * tf_ex_t + 2.5 * tf_ex_a

            tf_st_b = max((rec.body_stem.get(st, 0) for st in sts), default=0)
            tf_st_t = max((rec.title_stem.get(st, 0) for st in sts), default=0)
            tf_st_a = max((rec.anchor_stem.get(st, 0) for st in sts), default=0)
            tf_st = tf_st_b + 3.5 * tf_st_t + 2.5 * tf_st_a

            eff_tf = tf_ex + beta * max(0.0, tf_st - tf_ex)
            if eff_tf > 0.0:
                sc += w_idf * (eff_tf * (k1 + 1.0)) / (eff_tf + norm)
                if not ex.startswith(("ym:", "ymd:")):
                    m_all.append(ex)
                    if tf_ex_b or tf_st_b:
                        m_body.append(ex)
        if sc > 0.0:
            # Anchor salience: if query matches an inbound wikilink alias targeting this note, boost mildly
            if rec.anchor_exact:
                anchor_hits = sum(w_idf for ex, _, w_idf in q_specs if rec.anchor_exact.get(ex))
                if anchor_hits > 0:
                    sc *= (1.0 + 0.45 * (anchor_hits / total_q_idf))
            doc_scores[di] = sc
            matched_terms[rel] = m_all
            body_matches[rel] = m_body

    if not doc_scores:
        return LexicalOutcome({}, {}, {}, {}, set(), q_specs, base_terms, 0.0, False, 0.0)

    # 2. Section passages BM25+ & SDM proximity & LogSumExp aggregation
    cand_secs: Set[int] = set()
    for ex, sts, _ in q_specs:
        cand_secs.update(vidx.sec_exact_postings.get(ex, ()))
        for st in sts:
            cand_secs.update(vidx.sec_stem_postings.get(st, ()))

    sec_scores: Dict[int, float] = {}
    sec_hits: Dict[int, int] = {}
    for pi in cand_secs:
        pnorm = pk1 * (1.0 - pb + pb * (vidx.sec_lens[pi] / vidx.sec_avgdl))
        pe, ps = vidx.sec_exact[pi], vidx.sec_stem[pi]
        sc = 0.0
        hits = 0
        for ex, sts, w_idf in q_specs:
            tf_ex = pe.get(ex, 0)
            tf_st = max((ps.get(st, 0) for st in sts), default=0)
            eff_tf = tf_ex + beta * max(0.0, tf_st - tf_ex)
            if eff_tf > 0.0:
                sc += w_idf * ((eff_tf * (pk1 + 1.0)) / (eff_tf + pnorm) + 0.12)
                hits += 1
        if sc > 0.0:
            sec_scores[pi] = sc
            sec_hits[pi] = hits

    if sdm_weight > 0 and len(q_specs) >= 2 and sec_scores:
        tok_to_qi: Dict[str, Tuple[int, float]] = {}
        for qi, (ex, sts, w_idf) in enumerate(q_specs):
            tok_to_qi[ex] = (qi, w_idf)
            for st in sts:
                if st not in tok_to_qi:
                    tok_to_qi[st] = (qi, w_idf * 0.85)
        adj_pairs = {(i, i + 1): 0.5 * (q_specs[i][2] + q_specs[i + 1][2]) for i in range(len(q_specs) - 1)}
        for pi, base_sc in sorted(sec_scores.items(), key=lambda x: x[1], reverse=True)[:60]:
            if sec_hits.get(pi, 0) < 2:
                continue
            pex, pst = vidx.sec_tok_ex[pi], vidx.sec_tok_st[pi]
            positions: List[Tuple[int, int, float]] = []
            for pos in range(len(pex)):
                m = tok_to_qi.get(pex[pos])
                if m is None and pos < len(pst):
                    m = tok_to_qi.get(pst[pos])
                if m is not None:
                    positions.append((pos, m[0], m[1]))
            if len(positions) >= 2:
                bi_sc = 0.0
                seen_bi: Set[Tuple[int, int]] = set()
                for k in range(len(positions) - 1):
                    p1, q1, _ = positions[k]
                    p2, q2, _ = positions[k + 1]
                    if (q1, q2) in adj_pairs and (p2 - p1) <= 3 and (q1, q2) not in seen_bi:
                        seen_bi.add((q1, q2))
                        bi_sc += adj_pairs[(q1, q2)]
                best_win = 0.0
                left = 0
                w_cnt: Dict[int, int] = {}
                cur_w = 0.0
                for right in range(len(positions)):
                    pr, qr, wr = positions[right]
                    if w_cnt.get(qr, 0) == 0:
                        cur_w += wr
                    w_cnt[qr] = w_cnt.get(qr, 0) + 1
                    while pr - positions[left][0] > 18:
                        _, ql, wl = positions[left]
                        w_cnt[ql] -= 1
                        if w_cnt[ql] == 0:
                            cur_w -= wl
                        left += 1
                    if cur_w > best_win:
                        best_win = cur_w
                sec_scores[pi] = base_sc + sdm_weight * (0.6 * bi_sc + 0.4 * best_win)

    doc_sec_list: Dict[int, List[Tuple[float, int]]] = defaultdict(list)
    for pi, sc in sec_scores.items():
        doc_sec_list[vidx.sec_doc[pi]].append((sc, pi))

    max_s_raw = max(sec_scores.values(), default=1.0) or 1.0
    best_sec_idx: Dict[int, int] = {}
    doc_sec_agg: Dict[int, float] = {}
    for di, plist in doc_sec_list.items():
        plist.sort(reverse=True)
        best_sec_idx[di] = plist[0][1]
        top_norm = [sc / max_s_raw for sc, _ in plist[:4]]
        m0 = top_norm[0]
        doc_sec_agg[di] = m0 + lse_tau * math.log(sum(math.exp((x - m0) / lse_tau) for x in top_norm))

    # 3. Coverage-gated micro-block MaxP (also records shared best atomic block b*_d for Fixes A/B/C!)
    best_mic: Dict[int, float] = {}
    best_mic_cov_di: Dict[int, float] = {}
    best_mic_idx_di: Dict[int, int] = {}
    if lam_mic > 0 and vidx.mic_doc:
        cand_mics: Set[int] = set()
        for ex, sts, _ in q_specs:
            cand_mics.update(vidx.mic_exact_postings.get(ex, ()))
            for st in sts:
                cand_mics.update(vidx.mic_stem_postings.get(st, ()))
        for mi in cand_mics:
            mnorm = pk1 * (1.0 - mb + mb * (vidx.mic_lens[mi] / vidx.mic_avgdl))
            me, ms = vidx.mic_exact[mi], vidx.mic_stem[mi]
            sc = 0.0
            cov_idf = 0.0
            for ex, sts, w_idf in q_specs:
                tf_ex = me.get(ex, 0)
                tf_st = max((ms.get(st, 0) for st in sts), default=0)
                eff_tf = tf_ex + beta * max(0.0, tf_st - tf_ex)
                if eff_tf > 0.0:
                    sc += w_idf * ((eff_tf * (pk1 + 1.0)) / (eff_tf + mnorm) + 0.15)
                    cov_idf += w_idf
            if sc > 0.0:
                cr = cov_idf / total_q_idf
                gated = (cr * cr) * sc
                di = vidx.mic_doc[mi]
                if gated > best_mic.get(di, 0.0):
                    best_mic[di] = gated
                    best_mic_cov_di[di] = cr
                    best_mic_idx_di[di] = mi

    max_d = max(doc_scores.values()) or 1.0
    max_sa = max(doc_sec_agg.values(), default=1.0) or 1.0
    max_m = max(best_mic.values(), default=1.0) or 1.0

    combined: Dict[int, float] = {}
    for di in doc_scores:
        rel = vidx.docs[di]
        entry = sources[rel]
        sc = (doc_scores[di] / max_d) + lam_sec * (doc_sec_agg.get(di, 0.0) / max_sa)
        if lam_mic > 0 and di in best_mic:
            sc += lam_mic * (best_mic[di] / max_m)
        # Boost note when query matches its inbound wikilink anchor alias
        rec_anchor = vidx.records[rel].anchor_exact
        if rec_anchor:
            a_hit = sum(w_idf for ex, _, w_idf in q_specs if rec_anchor.get(ex))
            if a_hit > 0:
                sc *= (1.0 + 0.55 * (a_hit / total_q_idf))
        # Preserve CM1B exact title boost, static_weight (raw/log/entity/stale), and freshness
        stem_fold = fold_fn(PurePosixPath(rel).stem)
        if q_fold:
            if q_fold == stem_fold:
                sc *= 3.0
                exact_title_set.add(rel)
            elif len(q_fold) >= 5 and q_fold in entry.title:
                sc *= 1.5
        sc *= entry.weight
        if freshness_fn is not None and current_intent:
            sc *= freshness_fn(entry.age_days, True)
        combined[di] = sc

    # Gated TREC answer-type tie-breaker (<= 3.2% of S1)
    if best_sec_idx and combined:
        s1_pre = max(combined.values())
        folded_q = fold_fn(query)
        want_date = bool(_WHEN_CUES.search(folded_q))
        want_num = bool(_HOW_MANY_CUES.search(folded_q))
        if want_date or want_num:
            for di, pi in best_sec_idx.items():
                if di in combined:
                    if want_date and vidx.sec_has_date[pi]:
                        combined[di] += 0.032 * s1_pre
                    elif want_num and vidx.sec_has_num[pi]:
                        combined[di] += 0.025 * s1_pre

    # 4. Pre-RM3 Supersession-Cluster Recency (track delta separately so hybrid fusion
    # can reuse the exact same single-pass lexical scores without double-counting recency!)
    sup_deltas: Dict[int, float] = {}
    if apply_supersession and sup_rho > 0 and len(combined) >= 2:
        intent = temporal_intent(query, fold_fn)
        if intent != 0.0:
            pre_ord = sorted(combined.items(), key=lambda x: x[1], reverse=True)
            c_s1 = pre_ord[0][1] or 1.0
            cluster = [
                di for di, sc in pre_ord[:12]
                if sc >= 0.85 * c_s1 and vidx.records[vidx.docs[di]].date_str
            ]
            if len(cluster) >= 2:
                uniq_dates = sorted({vidx.records[vidx.docs[di]].date_str for di in cluster})
                if len(uniq_dates) >= 2:
                    drank = {d: i / (len(uniq_dates) - 1) for i, d in enumerate(uniq_dates)}
                    for di in cluster:
                        t_val = drank[vidx.records[vidx.docs[di]].date_str]
                        if intent < 0:
                            t_val = 1.0 - t_val
                        delta = sup_rho * abs(intent) * c_s1 * t_val
                        sup_deltas[di] = delta
                        combined[di] += delta

    def idf_raw(df: int) -> float:
        base = math.log(1.0 + (N - df + 0.5) / (df + 0.5))
        return base ** idf_pow if idf_pow != 1.0 else base

    # 5. Rank-1-frozen selective passage RM3 + Diaz (2005) cluster regularization
    if apply_post_stages and best_sec_idx and len(combined) >= 3:
        initial = sorted(combined.items(), key=lambda x: x[1], reverse=True)
        top1_di, s1 = initial[0]
        s2 = initial[1][1] if len(initial) > 1 else 0.0
        conf = (s1 - s2) / s1 if s1 > 0 else 0.0

        orig_exact = {ex for ex, _, _ in q_specs}
        orig_stems = {st for _, sts, _ in q_specs for st in sts}

        # 5a. Passage-level RM3
        lam_q = rm3_lam * (1.0 / (1.0 + math.exp(6.0 * (conf - 0.25))))
        exp_scores: Dict[str, float] = defaultdict(float)
        for di, sc in initial[:3]:
            if di not in best_sec_idx:
                continue
            pi = best_sec_idx[di]
            pe = vidx.sec_exact[pi]
            plen = vidx.sec_lens[pi] or 1
            rec = vidx.records[vidx.docs[di]]
            prob = math.exp(3.0 * (sc / s1 - 1.0)) if s1 > 0 else 1.0
            for tok, cnt in pe.items():
                if (tok in orig_exact or tok in STOPWORDS or tok in SHORT_NOISE
                        or len(tok) < 3 or tok.isdigit() or ":" in tok):
                    continue
                st_set = _dual_stems(tok, is_turkish=rec.is_tr, tr_stem_fn=tr_stem_fn)
                if any(s in orig_stems for s in st_set):
                    continue
                df = vidx.exact_df.get(tok, 0)
                if df < 2 or df > 0.55 * N:
                    continue
                exp_scores[tok] += prob * (cnt / plen) * idf_raw(df)
        top_exp = sorted(exp_scores.items(), key=lambda x: x[1], reverse=True)[:12]
        if top_exp:
            tot_e = sum(v for _, v in top_exp) or 1.0
            exp_doc: Dict[int, float] = defaultdict(float)
            for etok, ev in top_exp:
                ew = (ev / tot_e) * idf_raw(vidx.exact_df.get(etok, 2))
                for di in vidx.exact_postings.get(etok, ()):
                    rec = vidx.records[vidx.docs[di]]
                    tf = rec.body_exact.get(etok, 0)
                    if tf:
                        norm = k1 * (1.0 - b + b * (rec.doc_len / vidx.avgdl))
                        exp_doc[di] += ew * (tf * (k1 + 1.0)) / (tf + norm)
            max_e = max(exp_doc.values(), default=1.0) or 1.0
            cap = 0.28 * s1
            for di, raw_e in exp_doc.items():
                if di == top1_di:
                    continue
                bonus = min(cap, lam_q * s1 * (raw_e / max_e)) * sources[vidx.docs[di]].weight
                combined[di] = combined.get(di, 0.0) + bonus
                if combined[di] >= combined[top1_di]:
                    combined[di] = combined[top1_di] - 1e-6

        # 5b. Diaz (2005) cluster-hypothesis passage score regularization (ranks 2..K, query terms excluded)
        if len(combined) >= 4:
            cur_order = sorted(combined.items(), key=lambda x: x[1], reverse=True)
            pool = cur_order[:30]
            cur_s1 = cur_order[0][1] or 1.0
            anchor_top = cur_order[:5]
            pvecs: Dict[int, Dict[str, float]] = {}
            pnorms: Dict[int, float] = {}
            for di, _ in pool:
                if di not in best_sec_idx:
                    continue
                pi = best_sec_idx[di]
                rec = vidx.records[vidx.docs[di]]
                vec: Dict[str, float] = {}
                for tok, cnt in vidx.sec_exact[pi].items():
                    if (tok in orig_exact or tok in STOPWORDS or tok in SHORT_NOISE
                            or len(tok) < 3 or tok.isdigit() or ":" in tok):
                        continue
                    st_set = _dual_stems(tok, is_turkish=rec.is_tr, tr_stem_fn=tr_stem_fn)
                    if any(s in orig_stems for s in st_set):
                        continue
                    df = vidx.exact_df.get(tok, 0)
                    if df < 2 or df > 0.65 * N:
                        continue
                    vec[tok] = (1.0 + math.log(cnt)) * idf_raw(df)
                nrm = math.sqrt(sum(v * v for v in vec.values()))
                if nrm > 0:
                    pvecs[di] = vec
                    pnorms[di] = nrm

            def pcos(a: int, b_: int) -> float:
                va, vb = pvecs.get(a), pvecs.get(b_)
                if not va or not vb:
                    return 0.0
                if len(va) > len(vb):
                    va, vb = vb, va
                return sum(val * vb[k] for k, val in va.items() if k in vb) / (pnorms[a] * pnorms[b_])

            top1_keep = cur_order[0][0]
            reg_adds: Dict[int, float] = {}
            for di, _ in pool[1:]:
                if di not in pvecs:
                    continue
                acc = sum(pcos(di, dj) * (scj / cur_s1) for dj, scj in anchor_top if dj != di and dj in pvecs)
                if acc > 0:
                    reg_adds[di] = cluster_mu * cur_s1 * (acc / len(anchor_top))
            for di, add in reg_adds.items():
                combined[di] += add
                if combined[di] >= combined[top1_keep]:
                    combined[di] = combined[top1_keep] - 1e-6

    # Compute query specificity & lexical SNR signals for Track B query-adaptive hybrid fusion!
    sorted_vals = sorted(combined.values(), reverse=True)
    lex_max = sorted_vals[0] if sorted_vals else 0.0
    if lex_max > 0 and N >= 10:
        # Pad missing docs with 0 for true background rank 8..15 median
        bg_slice = [sorted_vals[i] if i < len(sorted_vals) else 0.0 for i in range(min(7, N - 1), min(15, N))]
        bg_slice.sort()
        bg = bg_slice[len(bg_slice) // 2]
        snr_l = (lex_max - bg) / lex_max
    else:
        snr_l = 0.0

    cov_top1 = 0.0
    has_rare_hit = False
    if lex_max > 0 and base_terms:
        top1_di = max(combined.items(), key=lambda x: x[1])[0]
        rec1 = vidx.records[vidx.docs[top1_di]]
        tot_idf = 0.0
        hit_idf = 0.0
        rare_thresh = max(3, int(0.08 * N))
        is_tr_q = detect_turkish(query, threshold=1)
        include_both = vidx.has_tr_docs or is_tr_q
        for w in base_terms:
            sts = _dual_stems(w, is_turkish=is_tr_q, tr_stem_fn=tr_stem_fn, include_both=include_both)
            df = max(vidx.exact_df.get(w, 0), *(vidx.stem_df.get(s, 0) for s in sts))
            if df == 0:
                tot_idf += math.log(1.0 + N)
                continue
            iw = math.log(1.0 + (N - df + 0.5) / (df + 0.5))
            tot_idf += iw
            if (rec1.body_exact.get(w) or rec1.title_exact.get(w) or rec1.anchor_exact.get(w)
                    or any(rec1.body_stem.get(s) or rec1.title_stem.get(s) or rec1.anchor_stem.get(s) for s in sts)):
                hit_idf += iw
                if df <= rare_thresh:
                    has_rare_hit = True
        cov_top1 = (hit_idf / tot_idf) if tot_idf > 0 else 0.0

    scores_by_path = {vidx.docs[di]: sc for di, sc in combined.items()}
    hybrid_by_path = (
        {vidx.docs[di]: max(0.0, sc - sup_deltas.get(di, 0.0)) for di, sc in combined.items()}
        if sup_deltas else dict(scores_by_path)
    )
    best_mic_cov: Dict[str, float] = {}
    best_mic_tokset: Dict[str, Set[str]] = {}
    n_blocks: Dict[str, int] = {}
    for di in combined:
        rel = vidx.docs[di]
        n_blocks[rel] = len(vidx.records[rel].micro_blocks)
        if di in best_mic_cov_di:
            best_mic_cov[rel] = best_mic_cov_di[di]
            mi = best_mic_idx_di[di]
            best_mic_tokset[rel] = {
                w for w in vidx.mic_exact[mi]
                if w not in STOPWORDS and w not in SHORT_NOISE and not w.startswith(("ym:", "ymd:"))
            }

    # Slot-preserving supersession permutation on pure lexical ranking (keeps hybrid_by_path unperturbed!)
    if apply_supersession and len(scores_by_path) >= 2:
        lex_ord = sorted(
            scores_by_path.keys(),
            key=lambda p: (scores_by_path[p], vidx.records[p].date_str, p),
            reverse=True,
        )
        lmax_h = max(hybrid_by_path.values(), default=0.0) or 1.0
        lnorm = {p: hybrid_by_path.get(p, 0.0) / lmax_h for p in lex_ord[:12]}
        perm = _permute_supersession_slots(
            lex_ord, query,
            fold_fn=fold_fn,
            date_fn=lambda p: vidx.records[p].date_str if p in vidx.records else "",
            lex_norm=lnorm,
            best_mic_cov=best_mic_cov,
            best_mic_tokset=best_mic_tokset,
        )
        if perm != lex_ord:
            slot_scores = [scores_by_path[p] for p in lex_ord]
            for idx_s, p in enumerate(perm):
                scores_by_path[p] = slot_scores[idx_s]

    return LexicalOutcome(
        scores=scores_by_path,
        hybrid_scores=hybrid_by_path,
        matched_terms=matched_terms,
        body_matches=body_matches,
        exact_title=exact_title_set,
        q_specs=q_specs,
        base_terms=base_terms,
        cov_top1=cov_top1,
        has_rare_hit=has_rare_hit,
        snr_l=snr_l,
        best_mic_cov=best_mic_cov,
        best_mic_tokset=best_mic_tokset,
        n_blocks=n_blocks,
    )


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * pct / 100.0
    lo = int(math.floor(k))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = k - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def fuse_semantic_tm2c2(
    query: str,
    lex: LexicalOutcome,
    dense_notes: Dict[str, Dict[str, Any]],
    qunit: Sequence[float],
    sources: Dict[str, Any],
    vidx: Optional[_VaultIndex],
    *,
    fold_fn: Callable[[str], str],
    tr_stem_fn: Callable[[str], str],
    limit: int = 10,
    evidence: bool = False,
    out_precise: Optional[List[Dict[str, Any]]] = None,
    alpha_base: float = 0.54,
    passage_fuse_w: float = 0.42,
    corrob_bonus: float = 0.045,
    lse_tau: float = 0.06,
    sup_rho: float = 0.11,
) -> List[Dict[str, Any]]:
    """Fuse Track A lexical scores with dense chunk embeddings via TM2C2 + Aligned Chunk Fusion.

    Works seamlessly for BOTH:
    - Upgraded contextual indexes storing `spans: [[start, end], ...]` (unlocks aligned chunk fusion)
    - Legacy indexes storing only `vecs` / `vec` (gracefully uses doc-level TM2C2 + LogSumExp).
    """
    # 1. Exact dense scoring across ALL eligible indexed notes (NO zero imputation!)
    d_lse: Dict[str, float] = {}
    d_chunk_sims: Dict[str, List[float]] = {}
    d_best_vec: Dict[str, Sequence[float]] = {}
    d_best_idx: Dict[str, int] = {}
    all_chunk_sims_flat: List[float] = []

    for rel, note_rec in dense_notes.items():
        units = note_rec.get("_unit") or []
        if not units:
            continue
        sims = [_dot(qunit, v) for v in units]
        d_chunk_sims[rel] = sims
        all_chunk_sims_flat.extend(sims)
        best_i = max(range(len(sims)), key=sims.__getitem__)
        mv = sims[best_i]
        d_best_idx[rel] = best_i
        d_best_vec[rel] = units[best_i]
        if len(sims) == 1:
            d_lse[rel] = mv
        else:
            top_k = sorted(sims, reverse=True)[:4]
            d_lse[rel] = mv + lse_tau * math.log(sum(math.exp((x - mv) / lse_tau) for x in top_k))

    if not d_lse:
        return []

    lex_map = lex.hybrid_scores if lex.hybrid_scores else lex.scores
    all_paths = sorted(set(lex_map.keys()) | set(d_lse.keys()))
    N_all = len(all_paths)

    # 2. TM2C2 normalization for lexical and dense
    lex_max = max(lex_map.values(), default=0.0)
    L_doc = {p: (lex_map.get(p, 0.0) / lex_max) if lex_max > 0 else 0.0 for p in all_paths}

    d_vals_sorted = sorted(d_lse.values())
    d_hi = d_vals_sorted[-1]
    d_floor = _percentile(d_vals_sorted, 10.0) if len(d_vals_sorted) >= 10 else d_vals_sorted[0]
    d_spread = max(1e-6, d_hi - d_floor)
    D_doc = {
        p: (min(1.0, max(0.0, (d_lse[p] - d_floor) / d_spread)) if p in d_lse else 0.0)
        for p in all_paths
    }

    # Dense SNR & spread confidence (prevents flat noisy cosines from being stretched to 1.0)
    if len(d_lse) >= 10:
        d_desc = sorted(D_doc.values(), reverse=True)
        bg_d = d_desc[min(7, len(d_desc) - 1) : min(15, len(d_desc))]
        snr_d = 1.0 - bg_d[len(bg_d) // 2]
    else:
        snr_d = 0.5
    spread_conf = min(1.0, max(0.35, d_spread / 0.18)) if len(d_lse) >= 6 else 1.0

    # Query-adaptive alpha(q): zero lexical hits -> pure dense; high rare-term coverage & SNR -> lexical-led
    if lex_max <= 0:
        alpha = 0.0
    elif len(d_lse) < 6:
        # Very tiny test vaults (<6 notes): balanced blend so semantic & lexical both contribute cleanly
        alpha = 0.48
    else:
        snr_delta = lex.snr_l - (snr_d * spread_conf)
        alpha = alpha_base + 0.28 * (lex.cov_top1 - 0.55) + 0.25 * math.tanh(2.5 * snr_delta)
        if lex.has_rare_hit and lex.cov_top1 >= 0.75:
            alpha += 0.10
        alpha = max(0.18, min(0.84, alpha))

    doc_fused: Dict[str, float] = {}
    for p in all_paths:
        doc_fused[p] = alpha * L_doc[p] + (1.0 - alpha) * (D_doc[p] * spread_conf)

    # Cross-lane top-10 agreement corroboration
    if lex_max > 0:
        top_l = {p for p, _ in sorted(L_doc.items(), key=lambda x: x[1], reverse=True)[:10] if L_doc[p] > 0}
        top_d = {p for p, _ in sorted(D_doc.items(), key=lambda x: x[1], reverse=True)[:10] if D_doc[p] > 0}
        for p in (top_l & top_d):
            doc_fused[p] += 0.04

    fused = dict(doc_fused)

    # 3. Aligned Chunk-Level Lexical + Dense Fusion (when index stores `spans` & lexical matched!)
    has_spans = any(
        isinstance(dense_notes[p].get("spans"), list) and len(dense_notes[p]["spans"]) == len(d_chunk_sims.get(p, ()))
        for p in d_chunk_sims
    )
    if passage_fuse_w > 0 and has_spans and lex_max > 0 and lex.q_specs:
        cand_pool: Set[str] = {p for p, _ in sorted(doc_fused.items(), key=lambda x: x[1], reverse=True)[:30]}
        cand_pool.update(p for p, _ in sorted(L_doc.items(), key=lambda x: x[1], reverse=True)[:15] if L_doc[p] > 0)
        cand_pool.update(p for p, _ in sorted(D_doc.items(), key=lambda x: x[1], reverse=True)[:15] if D_doc[p] > 0)

        # Tokenize chunks AND their intra-chunk atomic blocks ONCE per unchanged note (cached on note_rec["_tok_chunks"]).
        pool_chunks: Dict[str, List[Tuple[Counter, Counter, int, List[Tuple[Counter, Counter]]]]] = {}
        lens_all: List[int] = []
        for p in cand_pool:
            note_rec = dense_notes.get(p)
            entry = sources.get(p)
            if not note_rec or entry is None:
                continue
            spans = note_rec.get("spans")
            sims = d_chunk_sims.get(p)
            if not isinstance(spans, list) or not sims or len(spans) != len(sims):
                continue
            cache_key = ("v2", entry.fingerprint or entry.modified_ns, len(spans))
            cached = note_rec.get("_tok_chunks")
            if cached is not None and cached[0] == cache_key:
                c_list = cached[1]
                for _, _, cl, _ in c_list:
                    lens_all.append(cl)
                pool_chunks[p] = c_list
                continue
            text = str(entry.text)
            is_tr = vidx.records[p].is_tr if (vidx is not None and p in vidx.records) else detect_turkish(text)
            # Prepend frontmatter date line so date matches work inside chunk scoring too
            fm = entry.frontmatter or ""
            dm = _DATE_FM_RE.findall(fm)
            hdr = (max(dm) + " ") if dm else ""
            c_list = []
            for sp in spans:
                if not isinstance(sp, (list, tuple)) or len(sp) != 2:
                    c_list.append((Counter(), Counter(), 1, []))
                    lens_all.append(1)
                    continue
                s0, e0 = int(sp[0]), int(sp[1])
                raw_c = text[max(0, s0) : max(0, e0)]
                ctext = hdr + raw_c
                ex, st = tokenize_dual(ctext, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, is_turkish=is_tr)
                cl = len(ex) or 1
                sub_b = _split_chunk_atomic_blocks(raw_c, fold_fn=fold_fn, tr_stem_fn=tr_stem_fn, is_tr=is_tr)
                c_list.append((Counter(ex), Counter(st), cl, sub_b))
                lens_all.append(cl)
            note_rec["_tok_chunks"] = (cache_key, c_list)
            pool_chunks[p] = c_list

        if pool_chunks and lens_all:
            avgcl = sum(lens_all) / len(lens_all)
            total_q_idf = sum(w for _, _, w in lex.q_specs) or 1.0
            upper_bound = sum(w * 2.32 for _, _, w in lex.q_specs) or 1.0
            multi_q = sum(1 for ex, _, _ in lex.q_specs if not ex.startswith(("ym:", "ymd:"))) >= 2
            c_lex_scores: Dict[str, List[float]] = {}
            doc_best_lex_ci: Dict[str, int] = {}
            max_c_lex = 0.0
            for p, c_list in pool_chunks.items():
                scores_p: List[float] = []
                best_l = -1.0
                best_l_i = -1
                for ci, (ce_c, cs_c, cl, sub_b) in enumerate(c_list):
                    pnorm = 1.2 * (0.55 + 0.45 * (cl / avgcl))
                    sc_flat = 0.0
                    for ex, sts, w_idf in lex.q_specs:
                        tf_ex = ce_c.get(ex, 0)
                        tf_st = max((cs_c.get(s, 0) for s in sts), default=0)
                        eff = tf_ex + 0.78 * max(0.0, tf_st - tf_ex)
                        if eff > 0.0:
                            sc_flat += w_idf * ((eff * 2.2) / (eff + pnorm) + 0.12)
                    # Intra-chunk atomic micro-block lift using chunk-length norm (protects multi-hop & daily logs)
                    if multi_q and sc_flat > 0.0 and len(sub_b) >= 2:
                        b_flat_hat = sc_flat / upper_bound
                        best_blk_val = 0.0
                        for be, bs in sub_b:
                            sc_b = 0.0
                            cov_b = 0.0
                            for ex, sts, w_idf in lex.q_specs:
                                tf_ex = be.get(ex, 0)
                                tf_st = max((bs.get(s, 0) for s in sts), default=0)
                                eff = tf_ex + 0.78 * max(0.0, tf_st - tf_ex)
                                if eff > 0.0:
                                    sc_b += w_idf * ((eff * 2.2) / (eff + pnorm) + 0.12)
                                    cov_b += w_idf
                            if sc_b > 0.0:
                                cr = cov_b / total_q_idf
                                val = (cr * cr) * (sc_b / upper_bound)
                                if val > best_blk_val:
                                    best_blk_val = val
                        sc = (b_flat_hat + 0.40 * best_blk_val) * upper_bound
                    else:
                        sc = sc_flat
                    scores_p.append(sc)
                    if sc > best_l:
                        best_l = sc
                        best_l_i = ci
                    if sc > max_c_lex:
                        max_c_lex = sc
                c_lex_scores[p] = scores_p
                if best_l > 0:
                    doc_best_lex_ci[p] = best_l_i

            if max_c_lex > 0 and all_chunk_sims_flat:
                flat_sorted = sorted(all_chunk_sims_flat)
                c_hi = flat_sorted[-1]
                c_fl = _percentile(flat_sorted, 10.0) if len(flat_sorted) >= 10 else flat_sorted[0]
                c_sp = max(1e-6, c_hi - c_fl)
                chunk_doc_sc: Dict[str, float] = {}
                max_cd = 0.0
                for p, scores_p in c_lex_scores.items():
                    sims_p = d_chunk_sims[p]
                    cf = []
                    for lp_raw, dp_raw in zip(scores_p, sims_p):
                        lp = lp_raw / max_c_lex
                        dp = min(1.0, max(0.0, (dp_raw - c_fl) / c_sp)) * spread_conf
                        cf.append(alpha * lp + (1.0 - alpha) * dp)
                    cf.sort(reverse=True)
                    top4 = cf[:4]
                    m0 = top4[0]
                    lse = m0 + lse_tau * math.log(sum(math.exp((x - m0) / lse_tau) for x in top4))
                    if corrob_bonus > 0 and doc_best_lex_ci.get(p) == d_best_idx.get(p):
                        lse += corrob_bonus
                    chunk_doc_sc[p] = lse
                    if lse > max_cd:
                        max_cd = lse
                if max_cd > 0:
                    df_max = max(doc_fused.values(), default=1.0) or 1.0
                    fused = {p: doc_fused[p] / df_max for p in all_paths}
                    for p, csc in chunk_doc_sc.items():
                        fused[p] = (1.0 - passage_fuse_w) * fused[p] + passage_fuse_w * (csc / max_cd)

    # 3b. Noisy-OR dilution protection for multi-block notes with exact high-coverage atomic block matches
    if lex_max > 0 and lex.best_mic_cov:
        for p in all_paths:
            cov_p = lex.best_mic_cov.get(p, 0.0)
            if cov_p >= 0.85 and lex.n_blocks.get(p, 0) >= 6 and L_doc[p] >= 0.65:
                f_clamped = min(0.999, max(0.0, fused[p]))
                p_a = (cov_p * cov_p) * L_doc[p]
                fused[p] = 1.0 - (1.0 - f_clamped) * (1.0 - 0.35 * p_a)

    def _sort_date(rel: str) -> str:
        if vidx is not None and rel in vidx.records:
            return vidx.records[rel].date_str
        ent = sources.get(rel)
        if ent is not None and ent.frontmatter:
            dm = _DATE_FM_RE.findall(ent.frontmatter)
            return max(dm) if dm else ""
        return ""

    ordered_paths = sorted(
        all_paths,
        key=lambda p: (fused[p], _sort_date(p), p),
        reverse=True,
    )

    # 4. Slot-preserving supersession permutation (runs LAST after fusion & dilution protection!)
    if sup_rho > 0 and lex_max > 0 and len(ordered_paths) >= 2:
        ordered_paths = _permute_supersession_slots(
            ordered_paths, query,
            fold_fn=fold_fn,
            date_fn=_sort_date,
            lex_norm=L_doc,
            best_mic_cov=lex.best_mic_cov,
            best_mic_tokset=lex.best_mic_tokset,
        )

    if out_precise is not None:
        out_precise.extend(
            {"path": p, "title": PurePosixPath(p).stem}
            for p in ordered_paths[:limit]
        )

    # Evidence mode: keep leading fused results while ensuring both pure-lexical & pure-dense #1 are represented
    if evidence and lex_max > 0 and limit > 1 and len(ordered_paths) >= 2:
        lex_leader = max(L_doc.items(), key=lambda x: x[1])[0]
        den_leader = max(D_doc.items(), key=lambda x: x[1])[0]
        if lex_leader in lex.exact_title and ordered_paths[0] != lex_leader:
            ordered_paths = [lex_leader] + [p for p in ordered_paths if p != lex_leader]
        if len(ordered_paths) >= 4:
            extras = [c for c in (lex_leader, den_leader) if c not in ordered_paths[:4]]
            if extras:
                head = ordered_paths[:4]
                seen = set(head)
                rebuilt = list(head)
                for ex in extras:
                    if ex not in seen:
                        rebuilt.append(ex)
                        seen.add(ex)
                for p in ordered_paths[4:]:
                    if p not in seen:
                        rebuilt.append(p)
                        seen.add(p)
                ordered_paths = rebuilt

    out = []
    for p in ordered_paths[:limit]:
        out.append({"path": p, "title": PurePosixPath(p).stem})
    return out
