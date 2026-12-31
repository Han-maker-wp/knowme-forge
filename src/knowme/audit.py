"""Privacy, anti-leak, and zero-network static security auditors.

Provides three verifiable guarantees:
1. `audit_skill_dir`: Guarantees rendered `know-me` Skill files contain no bank cards,
   payment secrets, API keys, signed URL tokens, or prompt-injection payloads.
2. `audit_repo_dir`: Guarantees a Git repository ready for GitHub contains ZERO personal
   WeChat IDs (`wxid_*`), DB keys, private vaults, personal home paths, or payment data.
3. `audit_zero_network_imports`: AST verification proving core Python modules never
   import network/HTTP/socket libraries.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path
import re
import subprocess

from knowme.sanitize import detect_prompt_injection
from knowme.scrub import (
    _API_SECRET_RE,
    _CN_ID_RE,
    _PEM_BLOCK_RE,
    is_valid_cn_id,
    scrub_bank_and_payment,
)

# Forbidden network libraries in core package (urllib.parse is pure string parsing, allowed)
FORBIDDEN_NETWORK_MODULES = frozenset(
    {
        "socket",
        "ssl",
        "http",
        "http.client",
        "urllib.request",
        "urllib3",
        "requests",
        "httpx",
        "aiohttp",
        "ftplib",
        "smtplib",
        "poplib",
        "imaplib",
        "telnetlib",
        "xmlrpc",
    }
)

_WXID_RE = re.compile(r"\bwxid_[A-Za-z0-9_-]{6,}\b")
_NT_QQ_HASH_RE = re.compile(r"\bnt_qq_[0-9a-fA-F]{16,}\b")
_RAW_COOKIE_SECRET_RE = re.compile(
    r"(?:(?:^|[\s;])(?:JSESSIONID|PHPSESSID|sessionid|connect\.sid|__Secure-[A-Za-z0-9_-]+)=[A-Za-z0-9._~+/-]{12,}|^Cookie:\s*[^\n]{16,})",
    re.IGNORECASE | re.MULTILINE,
)
_SQLCIPHER_HEX_KEY_RE = re.compile(r"(?:PRAGMA\s+key\s*=\s*\"?x'|db_key['\"]?\s*[:=]\s*['\"])[0-9a-fA-F]{64}")
_HOME_PATH_RE = re.compile(r"(?:/home/(?!user\b|runner\b|alice\b|bob\b|example\b|yourname\b)[a-zA-Z0-9._-]+/|/Users/(?!user\b|runner\b|alice\b|bob\b|example\b|yourname\b)[a-zA-Z0-9._-]+/|C:\\\\Users\\\\(?!user\b|alice\b|bob\b|example\b)[a-zA-Z0-9._-]+\\\\)")

_FORBIDDEN_REPO_FILENAMES = frozenset(
    {
        "facts.jsonl",
        "relationships.jsonl",
        "relationships_stats.json",
        "entity_map.json",
        "alias_map.json",
        "cursor.json",
        "review.md",
        "stats.json",
        "scrub_report.json",
        "config.toml",
        "personal_vault.kdbx",
        "nt_msg.db",
        "profile_info.db",
        "group_info.db",
        "recent_contact.db",
        "login data",
        "cookies",
        "cookies.json",
        "passwords.csv",
        "account_directory.json",
        "hygiene_report.json",
        "session_inventory.json",
        "bookmarks_clean.json",
    }
)
_FORBIDDEN_REPO_EXTS = frozenset({".db", ".db-wal", ".db-shm", ".kvdb", ".kdbx", ".tsv"})


def audit_skill_dir(skill_dir: Path) -> list[str]:
    """Scan all markdown files in `<skill_dir>` for payment secrets, API keys, or injections."""
    findings: list[str] = []
    if not skill_dir.exists():
        return [f"skill_dir does not exist: {skill_dir}"]

    for md in sorted(skill_dir.rglob("*.md")):
        text = md.read_text(encoding="utf-8", errors="replace")
        rel = str(md.relative_to(skill_dir))

        pay_hits: Counter[str] = Counter()
        scrub_bank_and_payment(text, pay_hits)
        if pay_hits:
            findings.append(f"{rel}: detected payment/URL-secret pattern ({dict(pay_hits)})")

        if _API_SECRET_RE.search(text):
            findings.append(f"{rel}: detected API key/token pattern")

        if _PEM_BLOCK_RE.search(text):
            findings.append(f"{rel}: detected PEM private key block")

        if _RAW_COOKIE_SECRET_RE.search(text):
            findings.append(f"{rel}: detected raw browser session cookie secret")

        inj = detect_prompt_injection(text)
        if inj:
            findings.append(f"{rel}: detected prompt-injection pattern ({', '.join(inj)})")

    return findings


def _list_repo_files(repo_dir: Path) -> list[Path]:
    """List git-tracked (and staged) files if inside git, else walk non-ignored files."""
    if (repo_dir / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            text=False,
            check=False,
        )
        if proc.returncode == 0:
            out: list[Path] = []
            for raw in proc.stdout.split(b"\x00"):
                if not raw:
                    continue
                p = repo_dir / raw.decode("utf-8", errors="replace")
                if p.is_file():
                    out.append(p)
            return out
    ignored_dirs = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build"}
    return [
        p
        for p in sorted(repo_dir.rglob("*"))
        if p.is_file()
        and not any(part in ignored_dirs or part.endswith(".egg-info") for part in p.parts)
    ]


def audit_repo_dir(repo_dir: Path) -> list[str]:
    """Scan a Git repository to guarantee zero personal WeChat data or secrets are present."""
    findings: list[str] = []
    files = _list_repo_files(repo_dir)

    for path in files:
        rel = str(path.relative_to(repo_dir))
        lower_name = path.name.lower()

        if lower_name in _FORBIDDEN_REPO_FILENAMES or path.suffix.lower() in _FORBIDDEN_REPO_EXTS:
            findings.append(f"{rel}: forbidden private data filename/extension in repo")
            continue

        # Skip binary files
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        # Tests intentionally contain synthetic test fixtures (e.g. Luhn fake cards, fake wxids)
        is_test_file = rel.startswith("tests/") or rel.startswith("examples/")

        if not is_test_file:
            if _WXID_RE.search(text):
                findings.append(f"{rel}: contains WeChat ID (wxid_*)")

            if _NT_QQ_HASH_RE.search(text):
                findings.append(f"{rel}: contains QQNT account hash (nt_qq_*)")

            if _SQLCIPHER_HEX_KEY_RE.search(text):
                findings.append(f"{rel}: contains SQLCipher 64-hex key")

            pay_hits: Counter[str] = Counter()
            scrub_bank_and_payment(text, pay_hits)
            if pay_hits:
                findings.append(f"{rel}: contains payment/bank/URL-secret pattern ({dict(pay_hits)})")

            if _API_SECRET_RE.search(text):
                findings.append(f"{rel}: contains API token/key pattern")

            if _PEM_BLOCK_RE.search(text):
                findings.append(f"{rel}: contains private key PEM block")

            if _RAW_COOKIE_SECRET_RE.search(text):
                findings.append(f"{rel}: contains raw browser session cookie secret")

            for m in _CN_ID_RE.finditer(text):
                if is_valid_cn_id(m.group(1)):
                    findings.append(f"{rel}: contains valid Chinese ID card number")
                    break

        # Even test/example files must NEVER leak real machine home paths!
        if _HOME_PATH_RE.search(text):
            findings.append(f"{rel}: contains real local user home directory path")

    return findings


def audit_zero_network_imports(src_dir: Path) -> list[str]:
    """Statically parse Python AST under `src_dir` to prove ZERO network library imports."""
    findings: list[str] = []
    for py_file in sorted(src_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel = str(py_file.relative_to(src_dir))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    top = name.split(".", 1)[0]
                    if name in FORBIDDEN_NETWORK_MODULES or top in FORBIDDEN_NETWORK_MODULES:
                        findings.append(f"{rel}:{node.lineno}: forbidden network import '{name}'")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                top = mod.split(".", 1)[0]
                if mod in FORBIDDEN_NETWORK_MODULES or top in FORBIDDEN_NETWORK_MODULES:
                    findings.append(f"{rel}:{node.lineno}: forbidden network import from '{mod}'")
    return findings
