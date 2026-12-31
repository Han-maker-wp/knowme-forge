# KnowMe Forge

> **Privacy-first, zero-dependency local pipeline** that transforms personal **WeChat & QQ** chat archives into a verified, incrementally maintained **`know-me` AI Agent Skill** (`SKILL.md` + `references/*.md` + cross-platform Relationship Graph `references/relationships.md`), without leaking raw chats, bank cards, payment secrets, or sensitive personal facts.

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/runtime%20deps-0-brightgreen.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[简体中文](README.md) · **English** · [Security & Privacy Model](SECURITY.md)

## Key Privacy & Zero-Leak Guarantees

1. **Zero Network Core**: Pure Python 3.11+ standard library with **zero third-party runtime dependencies** and an automated AST test proving no networking libraries (`socket`, `requests`, `httpx`, `urllib.request`, etc.) are imported.
2. **Physical Separation of Code & Vault**: Private data (`raw/`, `scrubbed/`, `batches/`, `facts.jsonl`, `review.md`) is stored outside any Git repo (`0700` / `0600` POSIX permissions). The CLI refuses to initialize or run with a vault inside a Git repo.
3. **Configurable Local Scrubbing**: Choose `strict` (default), `balanced`, or `payment-only` (Luhn-validated bank cards, CVV/PIN, WeChat Pay / Alipay order IDs, signed URL query tokens).
4. **3-Tier Fact Privacy Gate**:
   - `public`: Safe general preferences/topics (auto-approved if enabled).
   - `personal`: Nuanced traits/habits staged in `review.md` for human checkbox approval.
   - `sensitive`: **Hard-blocked** from ever rendering into `know-me`; stored in local vault only.
5. **Prompt-Injection Defense**: Chat records are wrapped in escaped `<wechat_data_record>` fences, suspicious payloads are flagged, and imperative/shell-smuggling statements are rejected before merge or render.
6. **Pre-Commit Anti-Leak Guard**: `knowme audit-repo` and `scripts/pre-commit-privacy-guard.sh` block commits containing `wxid_*`, DB keys, bank/payment tokens, private paths, or forbidden vault files.

## Quickstart

```bash
pip install -e .
knowme init --profile strict --skill-dir ~/.agents/skills/know-me
knowme doctor --json

# Ingest from wxkit (read-only), generic JSONL, WeClone CSV, or Markdown/JSON archives
knowme ingest --source jsonl --input ./examples/sample_chats.jsonl --json
knowme scrub --json
knowme stats --json
knowme batch --json

# Let your AI Agent follow skills/knowme-maintainer/SKILL.md to distill facts_candidates.jsonl
knowme merge ./examples/sample_candidates.jsonl --json
knowme review --sync-markdown --json
knowme render --json
knowme audit-skill --json
```

See [README.md](README.md) and [SECURITY.md](SECURITY.md) for the complete reference.
