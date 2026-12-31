"""Tests for privacy-first browser bookmarks, password CSV, and session metadata organizers."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

from knowme.audit import audit_repo_dir, audit_skill_dir
from knowme.browser_vault import (
    organize_bookmarks,
    organize_password_csv,
    organize_session_inventory,
)
from knowme.cli import main as cli_main
from knowme.config import KnowMeConfig, save_config
from knowme.render import render_skill


def test_organize_bookmarks_html_and_url_secret_stripping(tmp_path: Path) -> None:
    cfg = KnowMeConfig(vault_dir=tmp_path / "vault", skill_dir=tmp_path / "skill")
    save_config(cfg)

    bm_html = tmp_path / "bookmarks.html"
    bm_html.write_text(
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"
        "<DL><p><DT><H3>Dev</H3><DL><p>\n"
        '<DT><A HREF="https://github.com/example/repo?token=SECRET_BM_TOK&tab=readme">Example Repo</A>\n'
        '<DT><A HREF="https://github.com/example/repo?token=SECRET_BM_TOK&tab=readme">Duplicate Repo</A>\n'
        '<DT><A HREF="https://aistudio.google.com/">AI Studio</A>\n'
        "</DL><p></DL><p>\n",
        encoding="utf-8",
    )

    res = organize_bookmarks(cfg, bm_html)
    assert res["total_input"] == 3
    assert res["unique_bookmarks"] == 2
    assert res["url_secrets_redacted"] == 2

    saved_text = cfg.bookmarks_clean_path.read_text(encoding="utf-8")
    assert "SECRET_BM_TOK" not in saved_text
    assert "github.com" in saved_text
    assert "AI & Models" in res["by_category"]


def test_organize_password_csv_zero_plaintext_in_directory_and_hygiene(tmp_path: Path) -> None:
    cfg = KnowMeConfig(vault_dir=tmp_path / "vault", skill_dir=tmp_path / "know-me")
    save_config(cfg)

    pw_csv = tmp_path / "chrome_passwords.csv"
    pw_csv.write_text(
        "name,url,username,password,note\n"
        "GitHub,https://github.com/login,alice@example.org,SuperSecretReusedPass99!,dev main\n"
        "OracleCloud,https://cloud.oracle.com,alice@example.org,SuperSecretReusedPass99!,vps\n"
        "LegacySite,http://old.example.edu.cn/login,student01,short123,\n",
        encoding="utf-8",
    )
    kp_out = tmp_path / "vault" / "browser" / "keepass_import.csv"

    res = organize_password_csv(cfg, pw_csv, keepass_csv_out=kp_out)
    assert res["unique_accounts"] == 3
    assert res["reused_password_groups_count"] == 1
    assert res["weak_password_count_lt_10"] == 1
    assert res["insecure_http_count"] == 1

    # ZERO plaintext passwords in account_directory.json OR hygiene_report.json!
    dir_text = cfg.account_directory_path.read_text(encoding="utf-8")
    hyg_text = cfg.hygiene_report_path.read_text(encoding="utf-8")
    for secret in ("SuperSecretReusedPass99!", "short123"):
        assert secret not in dir_text
        assert secret not in hyg_text
    assert "al***@example.org" in dir_text
    assert "alice@example.org" not in dir_text

    # KeePassXC bridge CSV exists with mode 0600
    assert kp_out.exists()
    if os.name == "posix":
        assert stat.S_IMODE(kp_out.stat().st_mode) == 0o600

    # Render to know-me Skill and verify ZERO password leaks
    render_res = render_skill(cfg)
    assert render_res.audit_findings == []
    acc_md = (cfg.skill_dir / "references" / "account-directory.md").read_text(encoding="utf-8")
    assert "github.com" in acc_md
    assert "SuperSecretReusedPass99!" not in acc_md
    assert "short123" not in acc_md
    assert audit_skill_dir(cfg.skill_dir) == []


def test_organize_sessions_discards_all_raw_cookie_values(tmp_path: Path) -> None:
    cfg = KnowMeConfig(vault_dir=tmp_path / "vault", skill_dir=tmp_path / "know-me")
    save_config(cfg)

    cookies_json = tmp_path / "exported_cookies.json"
    cookies_json.write_text(
        json.dumps(
            [
                {
                    "domain": ".github.com",
                    "name": "user_session",
                    "value": "TOP_SECRET_COOKIE_VALUE_MUST_BE_DISCARDED_99999",
                    "secure": True,
                    "httpOnly": True,
                    "expirationDate": 1893456000,
                },
                {
                    "domain": ".chaoxing.com",
                    "name": "JSESSIONID",
                    "value": "ANOTHER_SECRET_SESSION_TOKEN_88888",
                    "secure": False,
                    "httpOnly": True,
                    "expirationDate": 1893456000,
                },
            ]
        ),
        encoding="utf-8",
    )

    res = organize_session_inventory(cfg, cookies_json)
    assert res["total_domains"] == 2
    assert res["raw_cookie_values_discarded"] == 2
    assert res["contains_cookie_values"] is False

    inv_text = cfg.session_inventory_path.read_text(encoding="utf-8")
    assert "TOP_SECRET_COOKIE_VALUE_MUST_BE_DISCARDED_99999" not in inv_text
    assert "ANOTHER_SECRET_SESSION_TOKEN_88888" not in inv_text
    assert "github.com" in inv_text

    # Render and audit
    render_skill(cfg)
    acc_md = (cfg.skill_dir / "references" / "account-directory.md").read_text(encoding="utf-8")
    assert "github.com" in acc_md
    assert "TOP_SECRET_COOKIE_VALUE" not in acc_md
    assert audit_skill_dir(cfg.skill_dir) == []


def test_audit_catches_raw_cookie_and_browser_files(tmp_path: Path) -> None:
    repo = tmp_path / "dirty_browser_repo"
    repo.mkdir()
    (repo / "leak.md").write_text("Cookie: JSESSIONID=abcdef1234567890abcdef\n", encoding="utf-8")
    (repo / "passwords.csv").write_text("a,b,c\n", encoding="utf-8")
    (repo / "cookies.json").write_text("[]\n", encoding="utf-8")

    findings = audit_repo_dir(repo)
    joined = "\n".join(findings)
    assert "raw browser session cookie" in joined
    assert "passwords.csv" in joined
    assert "cookies.json" in joined


def test_cli_browser_subcommands(tmp_path: Path) -> None:
    vault = tmp_path / "v"
    skill = tmp_path / "s"
    assert cli_main(["init", "--vault", str(vault), "--skill-dir", str(skill), "--json"]) == 0
    bm = tmp_path / "bm.json"
    bm.write_text(json.dumps([{"title": "GitHub", "url": "https://github.com"}]), encoding="utf-8")
    assert cli_main(["browser", "import-bookmarks", "--vault", str(vault), "--input", str(bm), "--json"]) == 0
