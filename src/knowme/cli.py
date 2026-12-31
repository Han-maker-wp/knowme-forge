"""Command-line interface for KnowMe Forge (`knowme`)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from knowme import __version__
from knowme.audit import audit_repo_dir, audit_skill_dir, audit_zero_network_imports
from knowme.batch import build_batches, export_weclone_csv
from knowme.config import (
    KnowMeConfig,
    VALID_PRIVACY_PROFILES,
    check_dir_mode_private,
    default_skill_dir,
    default_vault_dir,
    ensure_private_dir,
    find_enclosing_git_root,
    load_config,
    save_config,
)
from knowme.ingest import (
    ingest_archive,
    ingest_jsonl,
    ingest_weclone_csv,
    ingest_wxkit,
    inspect_wxkit_status,
)
from knowme.merge import apply_review_decisions, load_facts, merge_candidates
from knowme.render import render_skill
from knowme.schedule import render_systemd_units
from knowme.scrub import scrub_vault
from knowme.stats import compute_stats


def _emit(data: object, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif isinstance(data, dict):
        for k, v in data.items():
            print(f"{k}: {v}")
    else:
        print(data)


def _cmd_init(args: argparse.Namespace) -> int:
    vault = Path(args.vault).expanduser().resolve() if args.vault else default_vault_dir()
    skill = Path(args.skill_dir).expanduser().resolve() if args.skill_dir else default_skill_dir()

    cfg = KnowMeConfig(
        vault_dir=vault,
        skill_dir=skill,
        privacy_profile=args.profile,
        auto_approve_public=not args.manual_public,
        require_review_personal=not args.auto_personal,
        self_only_in_batches=args.self_only,
        wxkit_bin=args.wxkit_bin,
        allow_inside_git=args.allow_inside_git,
    )
    path = save_config(cfg)
    for sub in (cfg.raw_dir, cfg.scrubbed_dir, cfg.batches_dir, cfg.backups_dir):
        ensure_private_dir(sub)

    payload = {
        "initialized": True,
        "config_path": str(path),
        "vault_dir": str(cfg.vault_dir),
        "skill_dir": str(cfg.skill_dir),
        "privacy_profile": cfg.privacy_profile,
        "permissions_private": check_dir_mode_private(cfg.vault_dir),
    }
    _emit(payload, args.json)
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    vault = Path(args.vault).expanduser().resolve() if args.vault else default_vault_dir()
    git_root = find_enclosing_git_root(vault)
    cfg = load_config(vault, allow_inside_git=args.allow_inside_git)
    wx = inspect_wxkit_status(cfg)
    src_dir = Path(__file__).resolve().parent
    net_issues = audit_zero_network_imports(src_dir)

    report = {
        "version": __version__,
        "python": sys.version.split()[0],
        "vault_dir": str(cfg.vault_dir),
        "vault_exists": cfg.vault_dir.exists(),
        "vault_outside_git": git_root is None,
        "vault_permissions_private": check_dir_mode_private(cfg.vault_dir),
        "skill_dir": str(cfg.skill_dir),
        "skill_exists": (cfg.skill_dir / "SKILL.md").exists(),
        "privacy_profile": cfg.privacy_profile,
        "zero_network_core_verified": len(net_issues) == 0,
        "wxkit": wx,
    }
    _emit(report, args.json)
    return 0 if (report["zero_network_core_verified"] and (report["vault_outside_git"] or args.allow_inside_git)) else 1


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    facts = load_facts(cfg)
    by_status: dict[str, int] = {}
    by_privacy: dict[str, int] = {}
    for f in facts:
        by_status[f.status] = by_status.get(f.status, 0) + 1
        by_privacy[f.privacy] = by_privacy.get(f.privacy, 0) + 1

    cursor = json.loads(cfg.cursor_path.read_text(encoding="utf-8")) if cfg.cursor_path.exists() else {}
    payload = {
        "vault_dir": str(cfg.vault_dir),
        "skill_dir": str(cfg.skill_dir),
        "privacy_profile": cfg.privacy_profile,
        "sources": cursor.get("sources", {}),
        "facts_total": len(facts),
        "facts_by_status": by_status,
        "facts_by_privacy": by_privacy,
        "review_file": str(cfg.review_path),
    }
    _emit(payload, args.json)
    return 0


def _cmd_ingest(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    if args.source == "wxkit":
        res = ingest_wxkit(cfg, since=args.since, max_sessions=args.max_sessions)
    else:
        if not args.input:
            raise SystemExit(f"--input is required for --source {args.source}")
        inp = Path(args.input).expanduser().resolve()
        if args.source == "jsonl":
            res = ingest_jsonl(cfg, inp)
        elif args.source == "weclone-csv":
            res = ingest_weclone_csv(cfg, inp)
        elif args.source == "archive":
            res = ingest_archive(cfg, inp)
        else:
            raise SystemExit(f"Unsupported source: {args.source}")

    _emit(asdict(res), args.json)
    return 0


def _cmd_scrub(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    summary = scrub_vault(cfg, profile_override=args.profile)
    _emit(asdict(summary), args.json)
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    stats = compute_stats(cfg)
    _emit(stats, args.json)
    return 0


def _cmd_batch(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    self_only = True if args.self_only else (False if args.all_speakers else None)
    manifest = build_batches(cfg, max_chars=args.max_chars, self_only=self_only)
    _emit(asdict(manifest), args.json)
    return 0


def _cmd_merge(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    report = merge_candidates(cfg, Path(args.candidates).expanduser().resolve(), now_ym=args.now_ym)
    _emit(asdict(report), args.json)
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    res = apply_review_decisions(
        cfg,
        approve_ids=args.approve_id,
        reject_ids=args.reject_id,
        sync_markdown=args.sync_markdown,
    )
    _emit(res, args.json)
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    override = Path(args.skill_dir) if args.skill_dir else None
    res = render_skill(cfg, skill_dir_override=override, dry_run=args.dry_run)
    _emit(asdict(res), args.json)
    return 0


def _cmd_audit_repo(args: argparse.Namespace) -> int:
    repo = Path(args.path).expanduser().resolve()
    findings = audit_repo_dir(repo)
    payload = {"repo": str(repo), "clean": len(findings) == 0, "findings": findings}
    _emit(payload, args.json)
    return 0 if not findings else 1


def _cmd_audit_skill(args: argparse.Namespace) -> int:
    skill = Path(args.path).expanduser().resolve() if args.path else default_skill_dir()
    findings = audit_skill_dir(skill)
    payload = {"skill_dir": str(skill), "clean": len(findings) == 0, "findings": findings}
    _emit(payload, args.json)
    return 0 if not findings else 1


def _cmd_export_weclone_csv(args: argparse.Namespace) -> int:
    cfg = load_config(
        Path(args.vault) if args.vault else None,
        allow_inside_git=args.allow_inside_git,
    )
    out = Path(args.out).expanduser().resolve()
    count = export_weclone_csv(cfg, out)
    _emit({"out": str(out), "rows_written": count}, args.json)
    return 0


def _cmd_schedule(args: argparse.Namespace) -> int:
    vault = Path(args.vault).expanduser().resolve() if args.vault else default_vault_dir()
    units = render_systemd_units(vault)
    if args.json:
        _emit(units, True)
    else:
        print("# ~/.config/systemd/user/knowme-forge.service")
        print(units["service"])
        print("# ~/.config/systemd/user/knowme-forge.timer")
        print(units["timer"])
        print("# Or cron (crontab -e):")
        print(units["cron"])
    return 0


def build_parser() -> argparse.ArgumentParser:
    # Shared flags accepted both before and after any subcommand
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--vault", default=argparse.SUPPRESS, help="Private vault directory (MUST be outside Git repos)")
    common.add_argument("--allow-inside-git", action="store_true", default=argparse.SUPPRESS, help="Allow vault inside a Git repo (tests only)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output structured JSON")

    parser = argparse.ArgumentParser(
        prog="knowme",
        description="KnowMe Forge: Privacy-first local pipeline turning WeChat data into a maintained KnowMe AI Agent Skill.",
    )
    parser.add_argument("--version", action="version", version=f"knowme-forge {__version__}")
    parser.add_argument("--vault", default=None, help="Private vault directory (MUST be outside Git repos)")
    parser.add_argument("--allow-inside-git", action="store_true", default=False, help="Allow vault inside a Git repo (tests only)")
    parser.add_argument("--json", action="store_true", default=False, help="Output structured JSON")

    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[common], help="Initialize private vault (0700) and config.toml")
    p_init.add_argument("--skill-dir", help="Target know-me skill directory")
    p_init.add_argument("--profile", choices=VALID_PRIVACY_PROFILES, default="strict")
    p_init.add_argument("--manual-public", action="store_true", help="Also require manual review for public facts")
    p_init.add_argument("--auto-personal", action="store_true", help="Auto-approve personal facts without review")
    p_init.add_argument("--self-only", action="store_true", help="Only include self-authored messages in batches")
    p_init.add_argument("--wxkit-bin", default="wxkit", help="Path or name of wxkit binary")
    p_init.set_defaults(func=_cmd_init)

    p_doc = sub.add_parser("doctor", parents=[common], help="Check environment, vault isolation, zero-network core, and wxkit")
    p_doc.set_defaults(func=_cmd_doctor)

    p_st = sub.add_parser("status", parents=[common], help="Show vault records, fact counts, and review queue")
    p_st.set_defaults(func=_cmd_status)

    p_ing = sub.add_parser("ingest", parents=[common], help="Read-only incremental ingestion from wxkit / jsonl / weclone-csv / archive")
    p_ing.add_argument("--source", choices=("wxkit", "jsonl", "weclone-csv", "archive"), required=True)
    p_ing.add_argument("--input", help="File or directory path (for jsonl / weclone-csv / archive)")
    p_ing.add_argument("--since", help="Optional start date for wxkit export (YYYY-MM-DD)")
    p_ing.add_argument("--max-sessions", type=int, default=200)
    p_ing.set_defaults(func=_cmd_ingest)

    p_sc = sub.add_parser("scrub", parents=[common], help="Run local deterministic privacy scrubber over raw vault")
    p_sc.add_argument("--profile", choices=VALID_PRIVACY_PROFILES, help="Override configured privacy profile")
    p_sc.set_defaults(func=_cmd_scrub)

    p_stats = sub.add_parser("stats", parents=[common], help="Compute deterministic local analytics from scrubbed messages")
    p_stats.set_defaults(func=_cmd_stats)

    p_bat = sub.add_parser("batch", parents=[common], help="Build XML-fenced, anti-injection distillation packets for AI Agents")
    p_bat.add_argument("--max-chars", type=int, default=24000)
    p_bat.add_argument("--self-only", action="store_true")
    p_bat.add_argument("--all-speakers", action="store_true")
    p_bat.set_defaults(func=_cmd_batch)

    p_mrg = sub.add_parser("merge", parents=[common], help="Validate, deduplicate, and merge distilled facts JSONL into vault")
    p_mrg.add_argument("candidates", help="Path to facts_candidates.jsonl")
    p_mrg.add_argument("--now-ym", help="Reference YYYY-MM for temporal decay calculations")
    p_mrg.set_defaults(func=_cmd_merge)

    p_rev = sub.add_parser("review", parents=[common], help="Apply approval/rejection decisions from CLI or edited review.md")
    p_rev.add_argument("--approve-id", action="append", default=[])
    p_rev.add_argument("--reject-id", action="append", default=[])
    p_rev.add_argument("--sync-markdown", action="store_true", help="Read [x] and [-] checkboxes from vault/review.md")
    p_rev.set_defaults(func=_cmd_review)

    p_ren = sub.add_parser("render", parents=[common], help="Render approved facts into know-me SKILL.md and references/ with audit")
    p_ren.add_argument("--skill-dir", help="Override target skill directory")
    p_ren.add_argument("--dry-run", action="store_true")
    p_ren.set_defaults(func=_cmd_render)

    p_ar = sub.add_parser("audit-repo", parents=[common], help="Verify Git repository contains ZERO personal WeChat data or secrets")
    p_ar.add_argument("path", nargs="?", default=".")
    p_ar.set_defaults(func=_cmd_audit_repo)

    p_as = sub.add_parser("audit-skill", parents=[common], help="Verify rendered know-me skill contains ZERO payment secrets or injections")
    p_as.add_argument("path", nargs="?", default=None)
    p_as.set_defaults(func=_cmd_audit_skill)

    p_wc = sub.add_parser("export-weclone-csv", parents=[common], help="Export scrubbed chats to WeClone generic CSV format")
    p_wc.add_argument("--out", required=True)
    p_wc.set_defaults(func=_cmd_export_weclone_csv)

    p_sch = sub.add_parser("schedule-template", parents=[common], help="Print systemd --user timer and cron templates")
    p_sch.set_defaults(func=_cmd_schedule)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
