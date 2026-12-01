"""Scan an exported release. Report categories and locations without matched values."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re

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
    "machine_name": r"(?i)\b(?:desktop|laptop|win)-[a-z\d]{6,}\b|\b[\w-]{2,}\.(?:local|lan|internal)\b",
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
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                forbidden["non_utf8"] += 1
                continue
            if "\0" in content or raw.startswith(b"SQLite format 3"):
                forbidden["binary_or_database"] += 1
                continue
            for index, line in enumerate([rel, *content.splitlines()]):
                for rule, pattern in patterns.items():
                    if pattern.search(line):
                        fingerprint = FIXTURE_DIGESTS.get(rule) if rel in FIXTURE_PATHS else None
                        target = (synthetic if fingerprint == hashlib.sha256(line.strip().encode()).hexdigest()
                                  else found)
                        target.append({"rule": rule, "file": rel if index else "<path redacted>", "line": index})
    return {"files": len(actual), "bytes": size, "rules": sorted(patterns), "missing": len(expected - actual),
            "forbidden": dict(forbidden), "findings": found, "reviewed_fixture": synthetic}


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
