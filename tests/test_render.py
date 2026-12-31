"""Tests for non-destructive skill rendering, sensitive hard-blocking, and rollback."""

from __future__ import annotations

import json
from pathlib import Path

from knowme.config import KnowMeConfig, save_config
from knowme.merge import merge_candidates, save_facts
from knowme.render import MARKER_BEGIN, MARKER_END, render_skill
from knowme.schema import DistilledFact


def test_render_preserves_handwritten_skill_and_blocks_sensitive(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    skill = tmp_path / "know-me"
    skill.mkdir()
    handwritten = (
        "---\nname: know-me\ndescription: demo\n---\n\n"
        "# Hand-Written Top Section\n\nKEEP_THIS_LINE_INTACT\n"
    )
    (skill / "SKILL.md").write_text(handwritten, encoding="utf-8")

    cfg = KnowMeConfig(vault_dir=vault, skill_dir=skill, auto_approve_public=True)
    save_config(cfg)

    # Deliberately tamper with facts.jsonl to mark a sensitive fact as "approved" —
    # render MUST STILL hard-block it!
    save_facts(
        cfg,
        [
            DistilledFact(
                id="f_pub_1",
                category="preference",
                statement="偏好纯本地离线工具与结构化 Markdown 输出",
                evidence=["e:1"],
                confidence=0.9,
                privacy="public",
                first_seen="2026-10",
                last_seen="2026-12",
                status="approved",
            ),
            DistilledFact(
                id="f_sens_1",
                category="persona",
                statement="SECRET_SENSITIVE_HEALTH_NOTE_MUST_NEVER_RENDER",
                evidence=["e:2"],
                confidence=0.95,
                privacy="sensitive",
                first_seen="2026-12",
                last_seen="2026-12",
                status="approved",  # Even if forcibly approved, MUST NOT render!
            ),
        ],
    )

    res = render_skill(cfg)
    assert res.rendered_facts == 1
    assert res.blocked_sensitive_count == 1
    assert res.audit_findings == []
    assert Path(res.backup_dir).exists()

    skill_text = (skill / "SKILL.md").read_text(encoding="utf-8")
    assert "KEEP_THIS_LINE_INTACT" in skill_text
    assert MARKER_BEGIN in skill_text
    assert MARKER_END in skill_text
    assert "偏好纯本地离线工具与结构化 Markdown 输出" in skill_text
    assert "SECRET_SENSITIVE_HEALTH_NOTE_MUST_NEVER_RENDER" not in skill_text

    # Re-rendering should be idempotent (only one managed block)
    render_skill(cfg)
    skill_text_2 = (skill / "SKILL.md").read_text(encoding="utf-8")
    assert skill_text_2.count(MARKER_BEGIN) == 1
    assert skill_text_2.count(MARKER_END) == 1


def test_render_rolls_back_if_audit_fails(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    skill = tmp_path / "know-me"
    skill.mkdir()
    original = "---\nname: know-me\n---\n\nOriginal Safe Content\n"
    (skill / "SKILL.md").write_text(original, encoding="utf-8")

    cfg = KnowMeConfig(vault_dir=vault, skill_dir=skill)
    save_config(cfg)

    # Inject a tampered approved fact with an API token directly into facts.jsonl
    save_facts(
        cfg,
        [
            DistilledFact(
                id="f_bad",
                category="preference",
                statement="Leaked token sk-1234567890abcdef1234567890",
                evidence=["e:1"],
                confidence=0.9,
                privacy="public",
                first_seen="2026-12",
                last_seen="2026-12",
                status="approved",
            )
        ],
    )

    try:
        render_skill(cfg)
        raised = False
    except RuntimeError as exc:
        raised = "rolled back" in str(exc)

    assert raised, "render_skill must raise and roll back on post-render audit failure"
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == original
