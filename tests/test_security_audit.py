"""Security, zero-network, vault-isolation, permission, and end-to-end CLI tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import pytest

from knowme.audit import audit_repo_dir, audit_skill_dir, audit_zero_network_imports
from knowme.cli import main as cli_main
from knowme.config import VaultSecurityError, assert_vault_safe, check_dir_mode_private

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_zero_network_imports_in_core_package() -> None:
    issues = audit_zero_network_imports(REPO_ROOT / "src" / "knowme")
    assert issues == [], f"Core package MUST NOT import network libraries: {issues}"


def test_repo_itself_passes_privacy_audit() -> None:
    findings = audit_repo_dir(REPO_ROOT)
    assert findings == [], f"Repository privacy audit failed: {findings}"


def test_vault_refuses_to_live_inside_git_repo(tmp_path: Path) -> None:
    fake_repo = tmp_path / "myrepo"
    (fake_repo / ".git").mkdir(parents=True)
    with pytest.raises(VaultSecurityError):
        assert_vault_safe(fake_repo / "vault")


def test_audit_repo_catches_wxid_and_secrets_and_forbidden_files(tmp_path: Path) -> None:
    repo = tmp_path / "dirty_repo"
    repo.mkdir()
    (repo / "leak.md").write_text("my wxid_abcdef123456 and card 4111111111111111\n", encoding="utf-8")
    (repo / "facts.jsonl").write_text("{}\n", encoding="utf-8")

    findings = audit_repo_dir(repo)
    joined = "\n".join(findings)
    assert "wxid_*" in joined
    assert "payment/bank" in joined
    assert "forbidden private data" in joined


def test_full_cli_e2e_pipeline_on_synthetic_examples(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vault = tmp_path / "private_vault"
    skill = tmp_path / "know-me-skill"
    weclone_out = tmp_path / "weclone.csv"

    assert cli_main(["--vault", str(vault), "--json", "init", "--skill-dir", str(skill), "--profile", "strict"]) == 0
    capsys.readouterr()
    assert check_dir_mode_private(vault)
    if os.name == "posix":
        assert stat.S_IMODE((vault / "config.toml").stat().st_mode) == 0o600

    assert cli_main(["--vault", str(vault), "--json", "doctor"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["zero_network_core_verified"] is True
    assert doc["vault_outside_git"] is True

    # Ingest synthetic example chats
    assert cli_main([
        "--vault", str(vault), "--json", "ingest",
        "--source", "jsonl", "--input", str(REPO_ROOT / "examples" / "sample_chats.jsonl"),
    ]) == 0
    capsys.readouterr()

    # Scrub
    assert cli_main(["--vault", str(vault), "--json", "scrub"]) == 0
    scrub_out = json.loads(capsys.readouterr().out)
    assert scrub_out["output_records"] == 5
    assert scrub_out["injection_flagged"] == 1
    assert scrub_out["redactions"].get("url_secret_param", 0) == 2

    # Stats
    assert cli_main(["--vault", str(vault), "--json", "stats"]) == 0
    stats_out = json.loads(capsys.readouterr().out)
    assert stats_out["total_records"] == 5

    # Batch
    assert cli_main(["--vault", str(vault), "--json", "batch", "--max-chars", "4000"]) == 0
    batch_out = json.loads(capsys.readouterr().out)
    assert batch_out["batch_count"] >= 1
    batch_text = (vault / "batches" / "batch_001.md").read_text(encoding="utf-8")
    assert "FAKEKEY123" not in batch_text
    assert "FAKESIG456" not in batch_text
    assert "[INJECTION_WARNING]" in batch_text

    # Merge synthetic candidates
    assert cli_main([
        "--vault", str(vault), "--json", "merge",
        str(REPO_ROOT / "examples" / "sample_candidates.jsonl"),
        "--now-ym", "2025-12",
    ]) == 0
    merge_out = json.loads(capsys.readouterr().out)
    assert merge_out["auto_approved_public"] == 2
    assert merge_out["staged_for_review"] == 1

    # Render & Audit Skill
    assert cli_main(["--vault", str(vault), "--json", "render"]) == 0
    render_out = json.loads(capsys.readouterr().out)
    assert render_out["rendered_facts"] == 2
    assert render_out["audit_findings"] == []

    assert cli_main(["audit-skill", str(skill), "--json"]) == 0
    audit_out = json.loads(capsys.readouterr().out)
    assert audit_out["clean"] is True
    assert audit_skill_dir(skill) == []

    # Export WeClone CSV
    assert cli_main(["--vault", str(vault), "--json", "export-weclone-csv", "--out", str(weclone_out)]) == 0
    assert weclone_out.exists()
    csv_content = weclone_out.read_text(encoding="utf-8")
    assert "FAKEKEY123" not in csv_content
    assert "Rust" in csv_content
