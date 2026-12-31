"""Fact merging, deduplication, conflict superseding, temporal decay, and human review.

Privacy Gate (strictly enforced):
- `public`    -> auto-approved if `cfg.auto_approve_public` is True, else `pending`
- `personal`  -> `pending` (staged in `review.md` for human checkbox approval) if
                 `cfg.require_review_personal` is True, else `approved`
- `sensitive` -> stored ONLY in `vault/facts.jsonl`; NEVER staged for skill rendering
                 and NEVER rendered into `know-me`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re

from knowme.config import KnowMeConfig, write_private_text
from knowme.relations import load_relationships, save_relationships
from knowme.sanitize import validate_safe_statement
from knowme.schema import DistilledFact
from knowme.scrub import scrub_bank_and_payment
from collections import Counter


@dataclass
class MergeReport:
    accepted_new: int
    merged_existing: int
    auto_approved_public: int
    staged_for_review: int
    vault_only_sensitive: int
    rejected_invalid: int
    marked_stale: int
    marked_archived: int
    superseded_count: int
    errors: list[str]


def load_facts(cfg: KnowMeConfig) -> list[DistilledFact]:
    if not cfg.facts_path.exists():
        return []
    facts: list[DistilledFact] = []
    for line in cfg.facts_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            facts.append(DistilledFact.from_dict(json.loads(line)))
    return facts


def save_facts(cfg: KnowMeConfig, facts: list[DistilledFact]) -> None:
    lines = [json.dumps(f.to_dict(), ensure_ascii=False) for f in facts]
    write_private_text(cfg.facts_path, "\n".join(lines) + ("\n" if lines else ""))


def _months_between(ym_old: str, ym_now: str) -> int:
    y1, m1 = int(ym_old[:4]), int(ym_old[5:7])
    y2, m2 = int(ym_now[:4]), int(ym_now[5:7])
    return (y2 - y1) * 12 + (m2 - m1)


def _append_changelog(cfg: KnowMeConfig, entry: str) -> None:
    ts = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    existing = cfg.changelog_path.read_text(encoding="utf-8") if cfg.changelog_path.exists() else "# KnowMe Forge Changelog\n\n"
    write_private_text(cfg.changelog_path, existing + f"- `{ts}` {entry}\n")


def generate_review_markdown(cfg: KnowMeConfig, facts: list[DistilledFact] | None = None) -> Path:
    """Write `vault/review.md` with checkboxes for pending facts AND pending relationship nodes."""
    all_facts = load_facts(cfg) if facts is None else facts
    all_rels = load_relationships(cfg)

    pending = [
        f
        for f in all_facts
        if f.status == "pending" and f.privacy in ("public", "personal")
    ]
    approved = [
        f
        for f in all_facts
        if f.status == "approved" and f.privacy in ("public", "personal")
    ]
    sensitive_facts = [f for f in all_facts if f.privacy == "sensitive"]

    pending_rels = [
        r
        for r in all_rels
        if r.status == "pending" and r.privacy in ("public", "personal")
    ]
    approved_rels = [
        r
        for r in all_rels
        if r.status == "approved" and r.privacy in ("public", "personal")
    ]
    sensitive_rels = [r for r in all_rels if r.privacy == "sensitive"]

    lines = [
        "# KnowMe Forge — 待审核画像与关系网提案 (`review.md`)",
        "",
        "> 勾选 `- [x]` 表示批准写入 `know-me` 技能；改写为 `- [-]` 表示永久拒绝。",
        "> 编辑完后运行 `knowme review --sync-markdown && knowme render` 生效。",
        f"> 事实统计：待审核 **{len(pending)}** 条 ｜ 已批准 **{len(approved)}** 条 ｜ 仅存保险库(sensitive) **{len(sensitive_facts)}** 条。",
        f"> 关系网统计：待审核 **{len(pending_rels)}** 条 ｜ 已批准 **{len(approved_rels)}** 条 ｜ 仅存保险库(sensitive) **{len(sensitive_rels)}** 条。",
        "",
        "## 待审核个人画像条目（Facts Pending）",
        "",
    ]

    if not pending:
        lines.append("_暂无待审核个人画像条目。_")
    else:
        for f in sorted(pending, key=lambda x: (x.category, -x.confidence, x.id)):
            ev = ", ".join(f.evidence[:4])
            if len(f.evidence) > 4:
                ev += f" (+{len(f.evidence) - 4})"
            lines.append(
                f"- [ ] `{f.id}` [{f.privacy}][{f.category}] (conf={f.confidence:.2f}, {f.first_seen}~{f.last_seen}) "
                f"{f.statement}  <!-- evidence: {ev} -->"
            )

    lines.extend(["", "## 待审核关系网条目（Relationships Pending）", ""])
    if not pending_rels:
        lines.append("_暂无待审核关系网条目。_")
    else:
        for r in sorted(pending_rels, key=lambda x: (-x.closeness, x.canonical_name)):
            plats = "+".join(r.platforms)
            topics = "、".join(r.shared_topics[:4]) or "—"
            lines.append(
                f"- [ ] `{r.id}` [{r.privacy}][{r.role}/{r.circle}] ({plats}, closeness={r.closeness:.2f}, {r.first_seen}~{r.last_seen}) "
                f"**{r.canonical_name}**｜话题：{topics}｜风格：{r.communication_tone or '—'}｜建议：{r.advice_notes or '—'}"
            )

    lines.extend(["", "## 已批准条目预览（Approved）", ""])
    if not approved and not approved_rels:
        lines.append("_暂无已批准条目。_")
    else:
        for f in sorted(approved, key=lambda x: (x.category, x.id)):
            lines.append(
                f"- [x] `{f.id}` [{f.privacy}][{f.category}] ({f.first_seen}~{f.last_seen}) {f.statement}"
            )
        for r in sorted(approved_rels, key=lambda x: (-x.closeness, x.canonical_name)):
            plats = "+".join(r.platforms)
            lines.append(
                f"- [x] `{r.id}` [{r.privacy}][{r.role}/{r.circle}] ({plats}) **{r.canonical_name}** — {r.advice_notes or r.communication_tone}"
            )

    write_private_text(cfg.review_path, "\n".join(lines) + "\n")
    return cfg.review_path


def merge_candidates(
    cfg: KnowMeConfig,
    candidates_path: Path,
    *,
    now_ym: str | None = None,
) -> MergeReport:
    """Validate, sanitize, deduplicate, apply privacy gates & temporal decay, and save."""
    existing = load_facts(cfg)
    by_fp: dict[str, DistilledFact] = {f.fingerprint: f for f in existing}
    by_id: dict[str, DistilledFact] = {f.id: f for f in existing}

    accepted_new = 0
    merged_existing = 0
    auto_approved_public = 0
    staged_for_review = 0
    vault_only_sensitive = 0
    rejected_invalid = 0
    superseded_count = 0
    errors: list[str] = []

    raw_lines = candidates_path.read_text(encoding="utf-8").splitlines()
    for line_no, raw_line in enumerate(raw_lines, start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            rejected_invalid += 1
            errors.append(f"line {line_no}: invalid JSON ({exc})")
            continue

        fact = DistilledFact.from_dict(obj)
        # Always run bank/payment scrubber on statement as a defense-in-depth safety net
        pay_stats: Counter[str] = Counter()
        scrubbed_stmt = scrub_bank_and_payment(fact.statement, pay_stats)
        if pay_stats:
            fact.statement = scrubbed_stmt
            # Any statement that had raw payment data is downgraded to sensitive vault-only
            fact.privacy = "sensitive"

        val_errors = fact.validate()
        val_errors.extend(validate_safe_statement(fact.statement))
        if val_errors:
            rejected_invalid += 1
            errors.append(f"line {line_no} ({fact.id or 'no-id'}): {'; '.join(val_errors)}")
            continue

        # Handle explicit superseding of older facts
        for old_id in fact.supersedes:
            old = by_id.get(old_id)
            if old and old.status != "superseded":
                old.status = "superseded"
                superseded_count += 1

        if fact.fingerprint in by_fp:
            cur = by_fp[fact.fingerprint]
            merged_ev = list(dict.fromkeys([*cur.evidence, *fact.evidence]))
            cur.evidence = merged_ev
            cur.first_seen = min(cur.first_seen, fact.first_seen)
            cur.last_seen = max(cur.last_seen, fact.last_seen)
            # Corroboration gently boosts confidence up to 0.98
            cur.confidence = round(min(0.98, max(cur.confidence, fact.confidence) + 0.03), 2)
            cur.tags = list(dict.fromkeys([*cur.tags, *fact.tags]))
            # Never silently downgrade privacy (sensitive > personal > public)
            rank = {"public": 0, "personal": 1, "sensitive": 2}
            if rank[fact.privacy] > rank[cur.privacy]:
                cur.privacy = fact.privacy
                if cur.privacy == "sensitive":
                    cur.status = "pending"
            if cur.status == "stale":
                cur.status = "approved" if (cur.privacy == "public" and cfg.auto_approve_public) else "pending"
            merged_existing += 1
        else:
            # Apply 3-tier privacy gate
            if fact.privacy == "sensitive":
                fact.status = "pending"  # Never rendered regardless of status
                vault_only_sensitive += 1
            elif fact.privacy == "public":
                if cfg.auto_approve_public:
                    fact.status = "approved"
                    auto_approved_public += 1
                else:
                    fact.status = "pending"
                    staged_for_review += 1
            else:  # personal
                if cfg.require_review_personal:
                    fact.status = "pending"
                    staged_for_review += 1
                else:
                    fact.status = "approved"
            existing.append(fact)
            by_fp[fact.fingerprint] = fact
            by_id[fact.id] = fact
            accepted_new += 1

    # Temporal decay pass
    ref_ym = now_ym or datetime.now().astimezone().strftime("%Y-%m")
    stale_months = max(1, cfg.stale_after_days // 30)
    archive_months = max(stale_months + 1, cfg.archive_after_days // 30)
    marked_stale = 0
    marked_archived = 0

    for f in existing:
        if f.status in ("rejected", "superseded", "archived"):
            continue
        age_m = _months_between(f.last_seen, ref_ym)
        if age_m >= archive_months:
            f.status = "archived"
            marked_archived += 1
        elif age_m >= stale_months and f.status == "approved":
            f.status = "stale"
            marked_stale += 1

    save_facts(cfg, existing)
    generate_review_markdown(cfg, existing)
    _append_changelog(
        cfg,
        f"merge: +{accepted_new} new ({auto_approved_public} auto-approved public, "
        f"{staged_for_review} pending review, {vault_only_sensitive} vault-only sensitive), "
        f"~{merged_existing} updated, {rejected_invalid} rejected.",
    )

    return MergeReport(
        accepted_new=accepted_new,
        merged_existing=merged_existing,
        auto_approved_public=auto_approved_public,
        staged_for_review=staged_for_review,
        vault_only_sensitive=vault_only_sensitive,
        rejected_invalid=rejected_invalid,
        marked_stale=marked_stale,
        marked_archived=marked_archived,
        superseded_count=superseded_count,
        errors=errors,
    )


_REVIEW_CHECKBOX_RE = re.compile(r"^- \[([ xX\-])\] `([^`]+)`")


def apply_review_decisions(
    cfg: KnowMeConfig,
    *,
    approve_ids: list[str] | None = None,
    reject_ids: list[str] | None = None,
    sync_markdown: bool = False,
) -> dict[str, int]:
    """Update fact AND relationship approval statuses from CLI flags or edited `vault/review.md`."""
    facts = load_facts(cfg)
    rels = load_relationships(cfg)
    fact_by_id = {f.id: f for f in facts}
    rel_by_id = {r.id: r for r in rels}
    approved_n = 0
    rejected_n = 0
    blocked_sensitive = 0

    to_approve = set(approve_ids or [])
    to_reject = set(reject_ids or [])

    if sync_markdown and cfg.review_path.exists():
        for line in cfg.review_path.read_text(encoding="utf-8").splitlines():
            m = _REVIEW_CHECKBOX_RE.match(line.strip())
            if not m:
                continue
            mark, item_id = m.group(1), m.group(2)
            if mark in ("x", "X"):
                to_approve.add(item_id)
            elif mark == "-":
                to_reject.add(item_id)

    for item_id in to_approve:
        item = fact_by_id.get(item_id) or rel_by_id.get(item_id)
        if not item:
            continue
        if item.privacy == "sensitive":
            blocked_sensitive += 1
            continue
        if item.status != "approved":
            item.status = "approved"
            approved_n += 1

    for item_id in to_reject:
        item = fact_by_id.get(item_id) or rel_by_id.get(item_id)
        if not item:
            continue
        if item.status != "rejected":
            item.status = "rejected"
            rejected_n += 1

    save_facts(cfg, facts)
    save_relationships(cfg, rels)
    generate_review_markdown(cfg, facts)
    if approved_n or rejected_n:
        _append_changelog(cfg, f"review: approved {approved_n}, rejected {rejected_n}.")

    return {
        "approved": approved_n,
        "rejected": rejected_n,
        "blocked_sensitive": blocked_sensitive,
    }
