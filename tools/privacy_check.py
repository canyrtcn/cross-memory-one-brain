"""Scan an exported release. Report categories and locations without matched values."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import zlib

from .release_manifest import check_manifest, metadata_paths

RULES = {
    "email": r"(?i)(?<![\w+.-])[\w.+%-]+@[a-z\d.-]+\.[a-z]{2,}\b",
    "windows_absolute_path": r"(?<![\w])[A-Za-z]:[\\/]+[^\s'\"<>]+",
    "network_share": r"(?<!\\)\\{2,4}[\w.$-]+\\{1,2}[\w.$-]+[\\/]",
    "user_directory": r"/(?:home|Users)/[^/\s'\"<>]+[/\\]",
    "private_key": r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
    "provider_token": (r"(?<![\w])(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{35,}"
                       r"|sk-(?:proj-|ant-)?[A-Za-z0-9_-]{22,}|xox[baprs]-[A-Za-z0-9-]{12,}"
                       r"|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35}"
                       r"|(?:sk|rk)_live_[A-Za-z0-9]{16,}|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"),
    "credential_assignment": (r"""(?i)\b[\w-]*(?:api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|"""
                              r"""client[-_ ]?secret|password)["']?\s*[:=]\s*["'][A-Za-z0-9_+./=-]{10,}["']"""),
    "authorization_value": r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9_+./=-]{16,}\b",
    "machine_name": r"(?i)\b(?:desktop|laptop|win)-[a-z\d]{6,}\b|\b[\w-]{2,}\.(?:local|lan|internal)\b(?!\.[\w-])",
    "transcript_record": r'(?i)^\s*"(?:session|conversation|user|account|machine)[_-]id"\s*:\s*"[a-z0-9_-]{12,}"',
}
BLOCKED_DIRS = {".git", ".venv", ".obsidian", ".hermes", ".claude", ".gemini", "__pycache__",
                ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache", "cache", "scratch", "vault",
                "backups", "logs", "sessions", "dist", "build", "release", "releases",
                "test-output", "test-results", "coverage", "htmlcov", "_system"}
BLOCKED_FILE = re.compile(
    r"(?i)^(?:\.env(?:[._-].*)?|\.envrc|\.git-credentials|\.netrc|\.mcp\.json|"
    r"config\.yaml|soul\.md|jobs\.json.*|sessions\.json.*|"
    r"obsidian_backup_config\.json|obsidian_processed_sessions\.json.*|obsidian_source_overrides\.json|"
    r"\.obsidian-semantic-index\.json|"
    r"id_(?:rsa|ed25519).*|.*\.(?:log(?:\..*)?|bak|backup|tmp|py[cod]|jsonl|db(?:-.*)?|sqlite.*|"
    r"pem|key|p12|pfx|p8|jks|zip|tar(?:\..*)?|whl|building|quarantine)|"
    r".*(?:token|credential|secret|oauth|service-account).*\.json)$"
)
FIXTURE_PATHS = {"payload/mcp/tests_p1_fixes.py", "tests/test_vault_maintenance.py"}
FIXTURE_DIGESTS = {
    "windows_absolute_path": "dd83f4938ee894bd8e7ec6d44a1b96357d6b3fa2e96a3eb91e93b305dff1b5fc",
    "machine_name": "7afc0fae1ba6e4f412891052bddfbdaf86dc9eaf4966c8bf8e5abdcc7e105d02",
}
# The complete upstream notices are pinned so arbitrary text from these paths still gets scanned.
PUBLIC_NOTICE_DIGESTS = {
    "licenses/windows/bzip2.txt": "1f38bbc7caacafd65169276d759c0d88c991b753b643ce35d0e45ea1971dd441",
    "licenses/windows/zlib.txt": "818922b2620f12801a12bf78e399644a30990e66824abd8ca8ec24d451d6f92c",
}
# Regenerating the manifest cannot authorize a different recording or font.
REVIEWED_GIFS = {
    "docs/assets/desktop/from-draft-to-note.gif": "88c39cb66eb37351d2d76a436668c6a977e465d5770dbd541bfc3185b02db800",
}
REVIEWED_FONTS = {
    "cm1b_install/desktop/assets/fonts/CM1BMono-Regular.ttf": "93caeda70a4ef57cad7e0339ce923cfd37c00f5e7593b78d0d869e99fbb724bd",
    "cm1b_install/desktop/assets/fonts/CM1BSans-Bold.ttf": "8a1fafb20149c77d63da563adcdb538658b636273dfd4f9d1938638cb263064b",
    "cm1b_install/desktop/assets/fonts/CM1BSans-Regular.ttf": "1351c9415f451806b41ac2f2ae05956303f59e6b6357cced8109524a703d9c32",
    "cm1b_install/desktop/assets/fonts/CM1BSerif-Regular.ttf": "ca650c742114c57d4bac78129e102fde6a43426ff927a241162bd95d5ee8f119",
}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_FORMATS = {0: (1, {1, 2, 4, 8, 16}), 2: (3, {8, 16}), 3: (1, {1, 2, 4, 8}),
               4: (2, {8, 16}), 6: (4, {8, 16})}
PNG_DECODE_LIMIT = 128 * 1024 ** 2


def _png_pixels(chunks: list[memoryview], width: int, height: int, bits: int, interlace: int) -> bool:
    """Require one complete zlib stream containing exactly the declared scanlines."""
    passes = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
              (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)) if interlace else ((0, 0, 1, 1),)
    rows = []
    for x, y, stride_x, stride_y in passes:
        if width > x and height > y:
            columns = (width - x + stride_x - 1) // stride_x
            count = (height - y + stride_y - 1) // stride_y
            rows.append(((columns * bits + 7) // 8 + 1, count))
    size = sum(pitch * count for pitch, count in rows)
    if size > PNG_DECODE_LIMIT:
        return False
    decoder = zlib.decompressobj()
    try:
        decoded = decoder.decompress(b"".join(chunks), size + 1)
    except zlib.error:
        return False
    if len(decoded) != size or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        return False
    offset = 0
    for pitch, count in rows:
        end = offset + pitch * count
        if any(decoded[index] > 4 for index in range(offset, end, pitch)):
            return False
        offset = end
    return True


def png_without_metadata(raw: bytes) -> bool:
    """Accept a complete PNG image without ancillary metadata or extra bytes."""
    if not raw.startswith(PNG_SIGNATURE):
        return False
    offset = len(PNG_SIGNATURE)
    chunks = []
    palette = 0
    transparency = False
    while offset + 12 <= len(raw):
        length, kind = struct.unpack_from(">I4s", raw, offset)
        end = offset + 8 + length
        if end + 4 > len(raw):
            return False
        checksum, = struct.unpack_from(">I", raw, end)
        data = memoryview(raw)[offset + 8:end]
        if zlib.crc32(memoryview(raw)[offset + 4:end]) != checksum:
            return False
        if offset == len(PNG_SIGNATURE):
            if kind != b"IHDR" or length != 13:
                return False
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", data)
            if (not 0 < width < 2**31 or not 0 < height < 2**31 or color not in PNG_FORMATS
                    or compression != 0 or filtering != 0 or interlace not in (0, 1)):
                return False
            channels, depths = PNG_FORMATS[color]
            if depth not in depths:
                return False
        elif kind == b"IDAT":
            chunks.append(data)
        elif kind == b"IEND":
            return (length == 0 and end + 4 == len(raw) and (color != 3 or palette > 0)
                    and _png_pixels(chunks, width, height, depth * channels, interlace))
        elif kind == b"PLTE":
            allowed_entries = 2 ** depth if color == 3 else 256
            if chunks or palette or transparency or color in (0, 4) or length % 3 or not 0 < length <= allowed_entries * 3:
                return False
            palette = length // 3
        elif kind == b"tRNS":
            if chunks or transparency or color not in (0, 2, 3):
                return False
            if not ((color == 0 and length == 2) or (color == 2 and length == 6) or (color == 3 and 0 < length <= palette)):
                return False
            transparency = True
        else:
            return False
        offset = end + 4
    return False


def term_patterns(terms: dict[str, list[str]]) -> dict[str, str]:
    patterns = {}
    for category, values in terms.items():
        if not re.fullmatch(r"[a-z0-9_-]+", category) or not isinstance(values, list):
            raise ValueError("Invalid private pattern category")
        if any(not isinstance(value, str) for value in values):
            raise ValueError("Private patterns must be strings")
        values = [value.strip() for value in values if len(value.strip()) >= 4]
        if values:
            patterns[f"private_{category}"] = r"(?i)(?<!\w)(?:" + "|".join(map(re.escape, values)) + r")(?!\w)"
    return patterns


def scan(root: Path, terms: dict[str, list[str]]) -> dict:
    _, manifest_name = metadata_paths(root)
    expected = {*check_manifest(root)["files"], manifest_name}
    patterns = {name: re.compile(value) for name, value in {**RULES, **term_patterns(terms)}.items()}
    found = []
    synthetic = []
    public = []
    forbidden = Counter()
    actual = set()
    size = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in list(dirs):
            part = Path(folder) / name
            if (name.lower() in BLOCKED_DIRS or part.is_symlink()
                    or getattr(part.lstat(), "st_file_attributes", 0) & 0x400):
                forbidden["directory_or_link"] += 1
                dirs.remove(name)
        for name in files:
            part = Path(folder) / name
            rel = part.relative_to(root).as_posix()
            if part.is_symlink() or getattr(part.lstat(), "st_file_attributes", 0) & 0x400:
                forbidden["file_link"] += 1
                continue
            if BLOCKED_FILE.fullmatch(name) or rel.lower() in {".codex/config.toml", ".agents/mcp_config.json"}:
                forbidden["artifact_file"] += 1
                continue
            if rel not in expected:
                forbidden["unlisted_file"] += 1
                continue
            actual.add(rel)
            raw = part.read_bytes()
            size += len(raw)
            if part.suffix.lower() in (".gif", ".ttf"):
                is_font = part.suffix.lower() == ".ttf"
                reviewed = REVIEWED_FONTS if is_font else REVIEWED_GIFS
                if hashlib.sha256(raw).hexdigest() != reviewed.get(rel):
                    forbidden["unreviewed_font" if is_font else "unreviewed_gif"] += 1
                    continue
                content = ""
            elif part.suffix.lower() == ".png":
                if not png_without_metadata(raw):
                    forbidden["png_metadata_or_invalid"] += 1
                    continue
                content = ""
            else:
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:
                    forbidden["non_utf8"] += 1
                    continue
            if "\0" in content or raw.startswith(b"SQLite format 3"):
                forbidden["binary_or_database"] += 1
                continue
            notice = PUBLIC_NOTICE_DIGESTS.get(rel)
            public_notice = notice is not None and hashlib.sha256(raw).hexdigest() == notice
            for index, line in enumerate([rel, *content.splitlines()]):
                for rule, pattern in patterns.items():
                    if pattern.search(line):
                        finding = {"rule": rule, "file": rel if index else "<path redacted>", "line": index}
                        if rule == "email" and public_notice:
                            public.append(finding)
                            continue
                        fingerprint = FIXTURE_DIGESTS.get(rule) if rel in FIXTURE_PATHS else None
                        target = (synthetic if fingerprint == hashlib.sha256(line.strip().encode()).hexdigest()
                                  else found)
                        target.append(finding)
    return {"files": len(actual), "bytes": size, "rules": sorted(patterns), "missing": len(expected - actual),
            "forbidden": dict(forbidden), "findings": found, "reviewed_fixture": synthetic,
            "reviewed_public_notice": public}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--terms-file", type=Path, help="External JSON file with private terms grouped by category")
    args = parser.parse_args()
    try:
        terms = json.loads(args.terms_file.read_text(encoding="utf-8-sig")) if args.terms_file else {}
        if not isinstance(terms, dict):
            raise ValueError("The private terms file must contain a JSON object")
        result = scan(args.directory.resolve(), terms)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return int(bool(result["forbidden"] or result["findings"] or result["missing"]))
    except (OSError, ValueError, TypeError, IndexError) as exc:
        parser.exit(2, f"Privacy scan failed ({type(exc).__name__}).\n")


if __name__ == "__main__":
    raise SystemExit(main())
