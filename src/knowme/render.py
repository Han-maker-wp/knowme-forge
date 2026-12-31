"""Safe, non-destructive renderer for the `know-me` Agent Skill.

Invariants:
1. HARD-BLOCKS any `sensitive` fact from ever entering `SKILL.md` or `references/*.md`.
2. Preserves all hand-written content outside `<!-- KNOWME_FORGE:BEGIN -->` / `<!-- KNOWME_FORGE:END -->`.
3. Creates an automatic timestamped backup under `vault/backups/` before modifying `skill_dir`.
4. Runs a mandatory post-render privacy audit; aborts on any detected payment/secret leak.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import shutil

from knowme.audit import audit_skill_dir
from knowme.browser_vault import render_account_directory_markdown
from knowme.config import KnowMeConfig, ensure_private_dir
from knowme.merge import load_facts
from knowme.relations import load_relationships
from knowme.schema import CATEGORY_TO_REFERENCE, DistilledFact, RelationshipNode

MARKER_BEGIN = "<!-- KNOWME_FORGE:BEGIN -->"
MARKER_END = "<!-- KNOWME_FORGE:END -->"

_REF_TITLES: dict[str, tuple[str, str]] = {
    "persona.md": ("人格特质与思维方式", "由微信长期记录蒸馏的价值观、决策方式与长期性格画像。"),
    "communication-style.md": ("沟通风格与语言习惯（AI 分身参考）", "由本人发言提炼的表达节奏、语气习惯与用词偏好。"),
    "interests-timeline.md": ("长期兴趣与关注点时间线", "按时间演进记录技术、学习、阅读与个人项目关注方向。"),
    "preferences.md": ("工具、作息与协作偏好", "工作流、效率工具、日程作息与日常偏好汇总。"),
    "social-context.md": ("社交语境摘要（脱敏聚合）", "仅保留高层级协作圈层与互动模式，不含他人私密信息。"),
}


@dataclass
class RenderResult:
    skill_dir: str
    backup_dir: str
    rendered_facts: int
    rendered_relationships: int
    blocked_sensitive_count: int
    files_written: list[str]
    audit_findings: list[str]
    dry_run: bool


def _render_stats_snapshot(stats: dict[str, object]) -> str:
    date_range = stats.get("date_range") or {}
    speaking = stats.get("speaking_style") or {}
    peaks = stats.get("peak_hours") or []
    domains = stats.get("top_domains") or []
    by_type = stats.get("by_type") or {}

    peak_str = "、".join(f"{p['hour']}({p['count']})" for p in peaks[:5]) if peaks else "暂无"
    domain_str = "、".join(f"`{d['host']}`({d['count']})" for d in domains[:10]) if domains else "暂无"
    type_str = "、".join(f"{k}:{v}" for k, v in by_type.items()) if by_type else "暂无"

    lines = [
        "# 微信数据确定性统计快照（本地计算）",
        "",
        f"> 生成时间：`{stats.get('generated_at', '')}` ｜ 覆盖区间：`{date_range.get('earliest', '?')} ~ {date_range.get('latest', '?')}`",
        "",
        "- **样本总量**："
        f"`{stats.get('total_records', 0)}` 条（本人 `{stats.get('self_records', 0)}` ｜ 他人 `{stats.get('other_records', 0)}` ｜ 群聊 `{stats.get('group_records', 0)}`）",
        f"- **消息类型分布**：{type_str}",
        f"- **活跃高峰时段**：{peak_str}（深夜 00:00–05:59 占比 `{stats.get('late_night_ratio_00_05', 0):.1%}`）",
        "- **本人表达特征**："
        f"平均字数 `{speaking.get('avg_chars', 0)}` 字 ｜ 短句(≤20字)占比 `{speaking.get('short_msg_ratio_le_20', 0):.1%}` ｜ "
        f"长文(≥100字)占比 `{speaking.get('long_msg_ratio_ge_100', 0):.1%}` ｜ "
        f"提问率 `{speaking.get('question_rate', 0):.1%}`",
        f"- **高频分享域名（已去查询参数）**：{domain_str}",
        "",
    ]
    return "\n".join(lines)


def _render_reference_file(filename: str, facts: list[DistilledFact]) -> str:
    title, subtitle = _REF_TITLES.get(filename, (filename, ""))
    now_str = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# {title}",
        "",
        f"> {subtitle}",
        f"> 由 `knowme-forge` 自动维护（最近渲染：`{now_str}`）。仅包含已审核的 `public` / `personal` 事实。",
        "",
    ]
    if not facts:
        lines.append("_暂无已审核条目。_")
        return "\n".join(lines) + "\n"

    for f in sorted(facts, key=lambda x: (-x.confidence, x.first_seen, x.id)):
        tags = (" " + " ".join(f"`#{t}`" for t in f.tags)) if f.tags else ""
        lines.append(
            f"- {f.statement}（`{f.first_seen}~{f.last_seen}` · 置信度 `{f.confidence:.2f}` · `{f.privacy}`）{tags}"
        )
    return "\n".join(lines) + "\n"


def _render_relationships_file(rels: list[RelationshipNode]) -> str:
    now_str = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [
        "# 跨平台关系网与针对性沟通建议（微信 + QQ）",
        "",
        f"> 由 `knowme-forge` 自动维护（最近渲染：`{now_str}`）。仅包含经本人审核的 `public` / `personal` 关系节点；敏感关系已隔离在本地 vault，永不写入本文件。",
        "> **AI 使用指引**：当用户询问如何回复某人、筹备团队协作、处理人际关系或起草消息时，结合下方角色、共同话题、沟通风格与建议要点给出个性化方案。",
        "",
    ]

    by_circle: dict[str, list[RelationshipNode]] = defaultdict(list)
    for r in rels:
        by_circle[r.circle or "未分组"].append(r)

    for circle in sorted(by_circle):
        lines.extend(
            [
                f"## {circle}",
                "",
                "| 称呼 / 群名 | 角色 | 平台 | 亲密度 | 共同话题 | 沟通风格与 AI 建议 |",
                "|---|---|---|:---:|---|---|",
            ]
        )
        for r in sorted(by_circle[circle], key=lambda x: (-x.closeness, x.canonical_name)):
            kind_badge = "（群）" if r.is_group else ""
            plats = " + ".join(r.platforms)
            topics = "、".join(r.shared_topics[:5]) if r.shared_topics else "—"
            guidance_parts = []
            if r.communication_tone:
                guidance_parts.append(f"风格：{r.communication_tone}")
            if r.advice_notes:
                guidance_parts.append(f"建议：{r.advice_notes}")
            guidance = "；".join(guidance_parts) or "—"
            name_cell = f"{r.canonical_name}{kind_badge}".replace("|", "\\|")
            lines.append(
                f"| {name_cell} | `{r.role}` | {plats} | `{r.closeness:.2f}` | {topics.replace('|', '/')} | {guidance.replace('|', '/')} |"
            )
        lines.append("")

    return "\n".join(lines)


def _build_managed_section(
    approved: list[DistilledFact],
    approved_rels: list[RelationshipNode],
    stats: dict[str, object] | None,
    written_refs: list[str],
    pending_count: int,
    pending_rel_count: int,
) -> str:
    now_str = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [
        MARKER_BEGIN,
        "## KnowMe Forge 微信 / QQ 蒸馏画像与关系网（自动维护区）",
        "",
        f"> 最近同步：`{now_str}` ｜ 已生效事实：**{len(approved)}** 条（待审 `{pending_count}`）｜ "
        f"已生效关系节点：**{len(approved_rels)}** 个（待审 `{pending_rel_count}`）；敏感条目已物理隔离在本地 vault 中，永不写入本技能。",
        "",
    ]

    if stats:
        dr = stats.get("date_range") or {}
        peaks = stats.get("peak_hours") or []
        peak_str = "、".join(p["hour"] for p in peaks[:3]) if peaks else "暂无"
        lines.append(
            f"- **数据覆盖**：`{stats.get('total_records', 0)}` 条脱敏记录（`{dr.get('earliest', '?')} ~ {dr.get('latest', '?')}`），活跃高峰 `{peak_str}`。"
        )

    # Top concise highlights in SKILL.md (progressive disclosure: details live in references/)
    top_highlights = sorted(approved, key=lambda x: (-x.confidence, x.id))[:8]
    if top_highlights:
        lines.append("- **核心画像摘要**：")
        for f in top_highlights:
            lines.append(f"  - [{f.category}] {f.statement}")

    if approved_rels:
        circles = sorted({r.circle for r in approved_rels if r.circle})
        lines.append(
            f"- **关系网速览**：覆盖 **{len(approved_rels)}** 个跨平台关系节点（圈层：{'、'.join(circles[:6])}）。"
            "涉及人际沟通、消息草稿或协作建议时，按需读取 `references/relationships.md`。"
        )

    if written_refs:
        lines.append("- **按需参考文档（Progressive Disclosure）**：")
        extra_titles = {
            "stats-snapshot.md": "聊天数据确定性统计快照",
            "relationships.md": "跨平台关系网与针对性沟通建议（微信 + QQ）",
            "account-directory.md": "浏览器站点、书签与账号目录地图（零明文凭据）",
        }
        for ref_name in sorted(written_refs):
            title = extra_titles.get(ref_name) or _REF_TITLES.get(ref_name, (ref_name, ""))[0]
            lines.append(f"  - `references/{ref_name}` — {title}")

    lines.append(MARKER_END)
    return "\n".join(lines)


def _default_fresh_skill_md() -> str:
    return """---
name: know-me
description: "Personal long-term profile, workflow preferences, communication style, and interests maintained locally by KnowMe Forge. Load on demand when personalization or user context is helpful."
---

# KNOW_ME — Personal Profile & Preferences

> Maintained locally with privacy-first guardrails (no bank cards, payment credentials, API keys, or sensitive vault-only facts).

"""


def _backup_skill_dir(cfg: KnowMeConfig, skill_dir: Path) -> str:
    if not skill_dir.exists():
        return ""
    ensure_private_dir(cfg.backups_dir)
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    dest = cfg.backups_dir / f"skill_backup_{stamp}"
    shutil.copytree(skill_dir, dest, dirs_exist_ok=True)
    return str(dest)


def render_skill(
    cfg: KnowMeConfig,
    *,
    skill_dir_override: Path | None = None,
    dry_run: bool = False,
) -> RenderResult:
    """Render approved `public`/`personal` facts AND relationships into `<skill_dir>`."""
    target_dir = (skill_dir_override or cfg.skill_dir).expanduser().resolve()
    all_facts = load_facts(cfg)
    all_rels = load_relationships(cfg)

    # HARD PRIVACY INVARIANT: Never allow `sensitive` facts OR relationships to render
    blocked_sensitive = [f for f in all_facts if f.privacy == "sensitive"]
    blocked_sensitive_rels = [r for r in all_rels if r.privacy == "sensitive"]
    renderable = [
        f
        for f in all_facts
        if f.status == "approved" and f.privacy in ("public", "personal")
    ]
    renderable_rels = [
        r
        for r in all_rels
        if r.status == "approved" and r.privacy in ("public", "personal")
    ]
    assert all(f.privacy != "sensitive" for f in renderable), "Invariant violated: sensitive fact in renderable"
    assert all(r.privacy != "sensitive" for r in renderable_rels), "Invariant violated: sensitive relationship in renderable"

    pending_count = sum(
        1 for f in all_facts if f.status == "pending" and f.privacy in ("public", "personal")
    )
    pending_rel_count = sum(
        1 for r in all_rels if r.status == "pending" and r.privacy in ("public", "personal")
    )

    stats: dict[str, object] | None = None
    if cfg.stats_path.exists():
        stats = json.loads(cfg.stats_path.read_text(encoding="utf-8"))

    grouped: dict[str, list[DistilledFact]] = defaultdict(list)
    for f in renderable:
        ref_file = CATEGORY_TO_REFERENCE.get(f.category, "preferences.md")
        grouped[ref_file].append(f)

    ref_payloads: dict[str, str] = {}
    for ref_name in _REF_TITLES:
        if grouped[ref_name]:
            ref_payloads[ref_name] = _render_reference_file(ref_name, grouped[ref_name])
    if renderable_rels:
        ref_payloads["relationships.md"] = _render_relationships_file(renderable_rels)
    account_dir_md = render_account_directory_markdown(cfg)
    if account_dir_md:
        ref_payloads["account-directory.md"] = account_dir_md
    if stats:
        ref_payloads["stats-snapshot.md"] = _render_stats_snapshot(stats)

    managed_block = _build_managed_section(
        renderable,
        renderable_rels,
        stats,
        list(ref_payloads.keys()),
        pending_count,
        pending_rel_count,
    )

    skill_md_path = target_dir / "SKILL.md"
    if skill_md_path.exists():
        existing_md = skill_md_path.read_text(encoding="utf-8")
        if MARKER_BEGIN in existing_md and MARKER_END in existing_md:
            pre = existing_md.split(MARKER_BEGIN, 1)[0].rstrip()
            post = existing_md.split(MARKER_END, 1)[1].lstrip()
            new_md = pre + "\n\n" + managed_block + ("\n\n" + post if post else "\n")
        else:
            new_md = existing_md.rstrip() + "\n\n---\n\n" + managed_block + "\n"
    else:
        new_md = _default_fresh_skill_md() + managed_block + "\n"

    files_to_write = [str(skill_md_path)] + [
        str(target_dir / "references" / name) for name in sorted(ref_payloads)
    ]

    if dry_run:
        return RenderResult(
            skill_dir=str(target_dir),
            backup_dir="",
            rendered_facts=len(renderable),
            rendered_relationships=len(renderable_rels),
            blocked_sensitive_count=len(blocked_sensitive) + len(blocked_sensitive_rels),
            files_written=files_to_write,
            audit_findings=[],
            dry_run=True,
        )

    backup_dir = _backup_skill_dir(cfg, target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    refs_dir = target_dir / "references"
    refs_dir.mkdir(parents=True, exist_ok=True)

    skill_md_path.write_text(new_md, encoding="utf-8")
    for ref_name, content in ref_payloads.items():
        (refs_dir / ref_name).write_text(content, encoding="utf-8")

    # Mandatory post-render privacy audit
    audit = audit_skill_dir(target_dir)
    if audit:
        # Roll back immediately if a privacy violation slipped into rendered output!
        if backup_dir and Path(backup_dir).exists():
            shutil.rmtree(target_dir)
            shutil.copytree(backup_dir, target_dir)
        raise RuntimeError(
            "Post-render privacy audit FAILED; rolled back skill_dir. Findings: "
            + "; ".join(audit)
        )

    return RenderResult(
        skill_dir=str(target_dir),
        backup_dir=backup_dir,
        rendered_facts=len(renderable),
        rendered_relationships=len(renderable_rels),
        blocked_sensitive_count=len(blocked_sensitive) + len(blocked_sensitive_rels),
        files_written=files_to_write,
        audit_findings=[],
        dry_run=False,
    )
