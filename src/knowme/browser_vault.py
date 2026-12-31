"""Privacy-first organizer for user-exported browser bookmarks, passwords CSV, and session metadata.

SECURITY BOUNDARY (NON-NEGOTIABLE):
- This module NEVER reads, decrypts, or scrapes live browser SQLite databases
  (Chrome/Edge `Login Data` / `Cookies`, Firefox `logins.json` / `cookies.sqlite`,
  OS Keyring, or DPAPI).
- Users export their OWN data via their browser's authenticated Export UI or
  standard bookmark/session export files.
- Plaintext passwords and raw cookie values are NEVER stored in `know-me` Skill
  files, NEVER included in AI batches, and NEVER persisted in `account_directory.json`
  or `session_inventory.json`.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

from knowme.config import KnowMeConfig, ensure_private_dir, write_private_text
from knowme.scrub import scrub_url_secrets

# ---------------------------------------------------------------------------
# Domain categorization & username masking
# ---------------------------------------------------------------------------

_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("AI & Models", ("openai", "chatgpt", "claude", "anthropic", "gemini", "aistudio", "huggingface", "modelscope", "deepseek", "kaggle", "colab", "coze", "poe")),
    ("Dev & Code", ("github", "gitlab", "gitee", "stackoverflow", "npmjs", "pypi", "crates.io", "jetbrains", "vscode", "vercel", "netlify")),
    ("Cloud & VPS", ("aws.amazon", "oraclecloud", "aliyun", "cloudflare", "digitalocean", "vultr", "tailscale", "docker", "racknerd")),
    ("Academic & Study", ("edu.cn", "chaoxing", "pintia", "vjudge", "lanqiao", "leetcode", "luogu", "cnki", "arxiv", "scholar.google", "coursera", "unipus")),
    ("Email & Identity", ("mail.google", "gmail", "proton", "outlook", "qq.com", "163.com", "accounts.google", "bitwarden")),
    ("Community & Media", ("bilibili", "youtube", "youtu.be", "x.com", "twitter", "v2ex", "linux.do", "nodeseek", "zhihu", "reddit", "pixiv")),
    ("Finance & Shopping", ("alipay", "paypal", "stripe", "taobao", "jd.com", "bybit", "bank", "ibkr")),
]


def categorize_domain(host: str) -> str:
    h = host.lower()
    for category, needles in _CATEGORY_RULES:
        if any(n in h for n in needles):
            return category
    return "Other"


def mask_username(username: str) -> str:
    """Return a privacy-preserving masked identifier (e.g. `al***@example.com` or `ha***`)."""
    u = username.strip()
    if not u:
        return ""
    if "@" in u:
        local, domain = u.split("@", 1)
        prefix = local[:2] if len(local) >= 2 else local[:1]
        return f"{prefix}***@{domain}"
    if len(u) <= 3:
        return u[0] + "***"
    return f"{u[:2]}***{u[-1]}"


def _extract_host(url: str) -> str:
    s = url.strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        return (urlsplit(s).hostname or "").lower()
    except ValueError:
        return ""


# ---------------------------------------------------------------------------
# 1. Bookmarks Organizer (Chrome/Edge JSON, Netscape HTML, generic JSON)
# ---------------------------------------------------------------------------


class _NetscapeBookmarkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.folder_stack: list[str] = []
        self._in_h3 = False
        self._in_a = False
        self._cur_href = ""
        self._cur_add_date = ""
        self._buf: list[str] = []
        self.items: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = dict(attrs)
        if t == "h3":
            self._in_h3 = True
            self._buf = []
        elif t == "a":
            self._in_a = True
            self._cur_href = (attr_map.get("href") or "").strip()
            self._cur_add_date = (attr_map.get("add_date") or "").strip()
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "h3" and self._in_h3:
            self._in_h3 = False
            name = "".join(self._buf).strip()
            if name:
                self.folder_stack.append(name)
        elif t == "dl" and self.folder_stack:
            self.folder_stack.pop()
        elif t == "a" and self._in_a:
            self._in_a = False
            title = "".join(self._buf).strip()
            if self._cur_href.startswith(("http://", "https://")):
                self.items.append(
                    {
                        "title": title or _extract_host(self._cur_href),
                        "url": self._cur_href,
                        "folder": "/".join(self.folder_stack),
                        "added": self._cur_add_date,
                    }
                )

    def handle_data(self, data: str) -> None:
        if self._in_h3 or self._in_a:
            self._buf.append(data)


def _walk_chromium_bookmarks(node: dict[str, Any], folder: str, out: list[dict[str, str]]) -> None:
    ntype = node.get("type")
    if ntype == "url":
        url = str(node.get("url", "")).strip()
        if url.startswith(("http://", "https://")):
            out.append(
                {
                    "title": str(node.get("name", "")).strip() or _extract_host(url),
                    "url": url,
                    "folder": folder,
                    "added": str(node.get("date_added", "")),
                }
            )
    elif "children" in node and isinstance(node["children"], list):
        name = str(node.get("name", "")).strip()
        next_folder = f"{folder}/{name}".strip("/") if name else folder
        for child in node["children"]:
            if isinstance(child, dict):
                _walk_chromium_bookmarks(child, next_folder, out)


def organize_bookmarks(cfg: KnowMeConfig, input_path: Path) -> dict[str, Any]:
    """Parse, deduplicate, scrub URL secrets, and categorize exported browser bookmarks."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Bookmarks file not found: {input_path}")

    raw_items: list[dict[str, str]] = []
    suffix = input_path.suffix.lower()
    raw_text = input_path.read_text(encoding="utf-8", errors="replace")

    if suffix in (".html", ".htm"):
        parser = _NetscapeBookmarkParser()
        parser.feed(raw_text)
        raw_items = parser.items
    else:
        data = json.loads(raw_text)
        if isinstance(data, dict) and "roots" in data:
            for root_node in data["roots"].values():
                if isinstance(root_node, dict):
                    _walk_chromium_bookmarks(root_node, "", raw_items)
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("url"):
                    raw_items.append(
                        {
                            "title": str(item.get("title") or item.get("name") or "").strip(),
                            "url": str(item.get("url")).strip(),
                            "folder": str(item.get("folder") or item.get("category") or "").strip(),
                            "added": str(item.get("date") or item.get("added") or "").strip(),
                        }
                    )
        elif isinstance(data, dict) and isinstance(data.get("bookmarks"), list):
            for item in data["bookmarks"]:
                if isinstance(item, dict) and item.get("url"):
                    raw_items.append(
                        {
                            "title": str(item.get("title") or item.get("name") or "").strip(),
                            "url": str(item.get("url")).strip(),
                            "folder": str(item.get("folder") or item.get("category") or "").strip(),
                            "added": str(item.get("date") or "").strip(),
                        }
                    )

    scrub_stats: Counter[str] = Counter()
    seen_urls: set[str] = set()
    cleaned: list[dict[str, str]] = []
    by_category: Counter[str] = Counter()
    by_host: Counter[str] = Counter()

    for item in raw_items:
        clean_url = scrub_url_secrets(item["url"], scrub_stats)
        if clean_url in seen_urls:
            continue
        seen_urls.add(clean_url)
        host = _extract_host(clean_url)
        cat = categorize_domain(host)
        by_category[cat] += 1
        if host:
            by_host[host] += 1
        cleaned.append(
            {
                "title": item["title"] or host,
                "url": clean_url,
                "host": host,
                "category": cat,
                "folder": item["folder"],
            }
        )

    out_dir = cfg.browser_dir
    ensure_private_dir(out_dir)
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "total_input": len(raw_items),
        "unique_bookmarks": len(cleaned),
        "url_secrets_redacted": scrub_stats.get("url_secret_param", 0),
        "by_category": dict(by_category.most_common()),
        "top_hosts": [{"host": h, "count": c} for h, c in by_host.most_common(15)],
        "bookmarks": cleaned,
    }
    write_private_text(cfg.bookmarks_clean_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return {
        "total_input": payload["total_input"],
        "unique_bookmarks": payload["unique_bookmarks"],
        "url_secrets_redacted": payload["url_secrets_redacted"],
        "by_category": payload["by_category"],
        "output_file": str(cfg.bookmarks_clean_path),
    }


# ---------------------------------------------------------------------------
# 2. Password Export CSV Organizer (Zero-Secret Directory + Hygiene + KeePassXC Bridge)
# ---------------------------------------------------------------------------


@dataclass
class AccountDirectoryEntry:
    name: str
    domain: str
    category: str
    masked_username: str
    auth_method: str
    scheme: str
    has_note: bool


def organize_password_csv(
    cfg: KnowMeConfig,
    csv_path: Path,
    *,
    keepass_csv_out: Path | None = None,
) -> dict[str, Any]:
    """Organize a user-exported browser password CSV into:
    1) Zero-secret `account_directory.json` (safe metadata only — ZERO passwords stored)
    2) Local password hygiene audit (reused/weak/HTTP counts — ZERO passwords printed)
    3) Optional deduplicated KeePassXC-importable CSV (mode 0600, user should import to .kdbx and shred)
    """
    if not csv_path.is_file():
        raise FileNotFoundError(f"Password export CSV not found: {csv_path}")

    # Ephemeral per-run salt for detecting reused passwords in memory without persisting hashes
    run_salt = secrets.token_bytes(16)
    pw_groups: dict[str, list[str]] = defaultdict(list)
    weak_domains: list[str] = []
    http_domains: list[str] = []
    entries: list[AccountDirectoryEntry] = []
    keepass_rows: list[list[str]] = []
    seen_keys: set[tuple[str, str]] = set()
    total_rows = 0

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            total_rows += 1
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            url = norm.get("url") or norm.get("login_uri") or norm.get("origin_url") or ""
            username = norm.get("username") or norm.get("login_username") or ""
            password = norm.get("password") or norm.get("login_password") or ""
            name = norm.get("name") or norm.get("title") or _extract_host(url) or "Unnamed"
            note = norm.get("note") or norm.get("notes") or ""

            domain = _extract_host(url) or name.lower()
            dedup_key = (domain, username.lower())
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            scheme = "http" if url.lower().startswith("http://") else "https"
            if scheme == "http" and domain:
                http_domains.append(domain)

            if password:
                digest = hashlib.sha256(run_salt + password.encode("utf-8")).hexdigest()
                pw_groups[digest].append(domain)
                if len(password) < 10:
                    weak_domains.append(domain)

            category = categorize_domain(domain)
            entries.append(
                AccountDirectoryEntry(
                    name=name,
                    domain=domain,
                    category=category,
                    masked_username=mask_username(username),
                    auth_method="KeePassXC Vault / Browser Password",
                    scheme=scheme,
                    has_note=bool(note),
                )
            )

            if keepass_csv_out is not None:
                keepass_rows.append([category, name, username, password, url, note])

    reused_groups = [sorted(set(doms)) for doms in pw_groups.values() if len(set(doms)) >= 2]
    reused_domains = sorted({d for grp in reused_groups for d in grp})

    ensure_private_dir(cfg.browser_dir)
    directory_payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "contains_passwords": False,
        "total_accounts": len(entries),
        "accounts": [asdict(e) for e in sorted(entries, key=lambda x: (x.category, x.domain, x.name))],
    }
    write_private_text(
        cfg.account_directory_path,
        json.dumps(directory_payload, ensure_ascii=False, indent=2),
    )

    hygiene_payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "contains_passwords": False,
        "total_input_rows": total_rows,
        "unique_accounts": len(entries),
        "reused_password_groups_count": len(reused_groups),
        "reused_password_domains": reused_domains,
        "weak_password_count_lt_10": len(weak_domains),
        "weak_password_domains": sorted(set(weak_domains)),
        "insecure_http_login_domains": sorted(set(http_domains)),
    }
    write_private_text(
        cfg.hygiene_report_path,
        json.dumps(hygiene_payload, ensure_ascii=False, indent=2),
    )

    keepass_notice = ""
    if keepass_csv_out is not None:
        kp_path = keepass_csv_out.expanduser().resolve()
        lines_buf = []
        # Write via csv writer into string, then atomic 0o600 private write
        import io

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["Group", "Title", "Username", "Password", "URL", "Notes"])
        writer.writerows(keepass_rows)
        write_private_text(kp_path, buf.getvalue())
        keepass_notice = (
            f"Wrote mode-0600 KeePassXC import CSV to {kp_path}. "
            "Import it into your encrypted .kdbx vault and immediately shred/delete both CSV files!"
        )

    return {
        "unique_accounts": len(entries),
        "reused_password_groups_count": len(reused_groups),
        "weak_password_count_lt_10": len(weak_domains),
        "insecure_http_count": len(set(http_domains)),
        "account_directory_file": str(cfg.account_directory_path),
        "hygiene_report_file": str(cfg.hygiene_report_path),
        "keepass_notice": keepass_notice,
    }


# ---------------------------------------------------------------------------
# 3. Browser Cookie / Session Metadata Inventory (RAW COOKIE VALUES DISCARDED!)
# ---------------------------------------------------------------------------


def organize_session_inventory(cfg: KnowMeConfig, input_path: Path) -> dict[str, Any]:
    """Extract ONLY domain & hygiene metadata from exported browser cookies JSON.

    SECURITY INVARIANT: Raw `value` fields are NEVER stored, logged, or returned.
    """
    if not input_path.is_file():
        raise FileNotFoundError(f"Session/cookie export JSON not found: {input_path}")

    data = json.loads(input_path.read_text(encoding="utf-8", errors="replace"))
    cookies = data if isinstance(data, list) else (data.get("cookies") or [])
    if not isinstance(cookies, list):
        raise ValueError("Expected a JSON list of cookie objects or {'cookies': [...]}")

    by_domain: dict[str, dict[str, Any]] = {}
    now_ts = int(datetime.now(tz=timezone.utc).timestamp())
    discarded_values = 0

    for item in cookies:
        if not isinstance(item, dict):
            continue
        if "value" in item:
            discarded_values += 1
        raw_domain = str(item.get("domain") or item.get("host") or "").strip().lstrip(".").lower()
        if not raw_domain:
            continue

        entry = by_domain.setdefault(
            raw_domain,
            {
                "domain": raw_domain,
                "category": categorize_domain(raw_domain),
                "cookie_count": 0,
                "secure_count": 0,
                "http_only_count": 0,
                "active_persistent_count": 0,
                "max_expiry_date": "",
                "max_expiry_ts": 0,
                "reuse_hint": "Reuse browser login session (e.g. OpenCLI / Chrome profile)",
            },
        )
        entry["cookie_count"] += 1
        if item.get("secure"):
            entry["secure_count"] += 1
        if item.get("httpOnly") or item.get("http_only"):
            entry["http_only_count"] += 1

        exp = item.get("expirationDate") or item.get("expires") or item.get("expiry")
        try:
            exp_ts = int(float(exp)) if exp is not None else 0
        except (ValueError, TypeError):
            exp_ts = 0
        if exp_ts > now_ts:
            entry["active_persistent_count"] += 1
            if exp_ts > entry["max_expiry_ts"]:
                entry["max_expiry_ts"] = exp_ts
                entry["max_expiry_date"] = datetime.fromtimestamp(exp_ts, tz=timezone.utc).strftime("%Y-%m-%d")

    sites = []
    for entry in sorted(by_domain.values(), key=lambda x: (-x["cookie_count"], x["domain"])):
        entry.pop("max_expiry_ts", None)
        sites.append(entry)

    ensure_private_dir(cfg.browser_dir)
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "contains_cookie_values": False,
        "raw_cookie_values_discarded": discarded_values,
        "total_domains": len(sites),
        "sites": sites,
    }
    write_private_text(
        cfg.session_inventory_path,
        json.dumps(payload, ensure_ascii=False, indent=2),
    )
    return {
        "total_domains": len(sites),
        "raw_cookie_values_discarded": discarded_values,
        "contains_cookie_values": False,
        "output_file": str(cfg.session_inventory_path),
    }


def render_account_directory_markdown(cfg: KnowMeConfig) -> str | None:
    """Render ZERO-SECRET `references/account-directory.md` from local browser metadata."""
    acc_data = (
        json.loads(cfg.account_directory_path.read_text(encoding="utf-8"))
        if cfg.account_directory_path.exists()
        else None
    )
    sess_data = (
        json.loads(cfg.session_inventory_path.read_text(encoding="utf-8"))
        if cfg.session_inventory_path.exists()
        else None
    )
    bm_data = (
        json.loads(cfg.bookmarks_clean_path.read_text(encoding="utf-8"))
        if cfg.bookmarks_clean_path.exists()
        else None
    )
    if not (acc_data or sess_data or bm_data):
        return None

    now_str = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [
        "# 浏览器站点、书签与账号目录地图（零明文凭据）",
        "",
        f"> 由 `knowme-forge` 本地整理生成（最近渲染：`{now_str}`）。",
        "> **严格安全保证**：本文件仅记录站点域名、分类、登录方式指引与脱敏标识，**绝对不含任何明文密码、Cookie 值、Session Token 或恢复码**。",
        "",
    ]

    if acc_data and acc_data.get("accounts"):
        lines.extend(
            [
                f"## 已收录站点账号目录（共 {acc_data['total_accounts']} 项）",
                "",
                "| 分类 | 站点名称 | 域名 | 脱敏账号 | 推荐调用方式 |",
                "|---|---|---|---|---|",
            ]
        )
        for a in acc_data["accounts"]:
            lines.append(
                f"| {a['category']} | {a['name'].replace('|', '/')} | `{a['domain']}` | `{a['masked_username'] or '—'}` | {a['auth_method']} |"
            )
        lines.append("")

    if sess_data and sess_data.get("sites"):
        lines.extend(
            [
                f"## 浏览器活跃登录态站点清单（共 {sess_data['total_domains']} 个域名，仅元数据）",
                "",
                "| 分类 | 域名 | 活跃会话数 | 最晚有效期 | AI 自动化建议 |",
                "|---|---|:---:|:---:|---|",
            ]
        )
        for s in sess_data["sites"][:40]:
            lines.append(
                f"| {s['category']} | `{s['domain']}` | {s['active_persistent_count']} | `{s['max_expiry_date'] or 'Session'}` | {s['reuse_hint']} |"
            )
        lines.append("")

    if bm_data and bm_data.get("by_category"):
        cat_str = "、".join(f"{k}({v})" for k, v in bm_data["by_category"].items())
        top_hosts = "、".join(f"`{h['host']}`({h['count']})" for h in bm_data.get("top_hosts", [])[:12])
        lines.extend(
            [
                f"## 浏览器书签结构摘要（去重后共 {bm_data['unique_bookmarks']} 条）",
                "",
                f"- **分类分布**：{cat_str}",
                f"- **高频站点域名**：{top_hosts or '暂无'}",
                "",
            ]
        )

    return "\n".join(lines)
