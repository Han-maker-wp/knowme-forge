# Security & Privacy Architecture (`SECURITY.md`)

KnowMe Forge is built on a single overriding principle: **your personal WeChat data must NEVER leak to GitHub, unauthorized third parties, or unintended AI context.**

---

## 1. Threat Model & Defenses

| Threat | Mitigation in KnowMe Forge | Enforcement Mechanism |
|---|---|---|
| **Accidental Git commit of personal chats, wxids, or DB keys** | Vault is strictly isolated outside Git repos; comprehensive `.gitignore`; pre-commit hook & CI leak scanner | `config.assert_vault_safe()`, `knowme audit-repo`, `scripts/pre-commit-privacy-guard.sh` |
| **Hidden telemetry or data exfiltration by the tool itself** | Pure Python stdlib, **0 third-party runtime dependencies**, zero network/HTTP/socket imports in `src/knowme/` | Automated AST check in `audit_zero_network_imports()` & `tests/test_security_audit.py` |
| **Leakage of bank cards, payment credentials, or signed URLs** | Local deterministic scrubber runs before any batching or LLM exposure; Luhn + UnionPay card detection, CVV/PIN/trade ID redaction, URL secret query param stripping | `src/knowme/scrub.py` + defense-in-depth check in `merge.py` & `audit_skill_dir()` |
| **Sensitive personal facts entering a shared `know-me` Skill** | 3-tier privacy gate (`public` / `personal` / `sensitive`); `sensitive` facts are hard-blocked from rendering; mandatory post-render audit with automatic rollback | `src/knowme/render.py` (`assert all(f.privacy != "sensitive" ...)`) |
| **Prompt injection from untrusted group chats** | XML data fencing (`<wechat_data_record>`), tag-breakout escaping, regex injection tagging, imperative/shell-command rejection before merge & render | `src/knowme/sanitize.py` |
| **WeChat account ban or database corruption** | Strict read-only `wxkit` subcommand allowlist; never modifies WeChat DBs, never injects into WeChat, never sends automated messages | `_run_wxkit()` allowlist in `src/knowme/ingest.py` |
| **Browser credential / cookie hijacking** | NEVER reads or decrypts live browser `Login Data` / `Cookies` DBs or OS Keyring/DPAPI; only processes user-exported files; raw cookie values are discarded in memory and plaintext passwords NEVER enter `know-me` Skill or AI batches | `src/knowme/browser_vault.py` + `_RAW_COOKIE_SECRET_RE` in `audit.py` |
| **Local multi-user file snooping** | Vault directories created with `0700` permissions; vault files atomically written with `0600` permissions | `ensure_private_dir()`, `write_private_text()` |

---

## 2. Privacy Profiles Compared

| Data Category | `strict` (Default) | `balanced` | `payment-only` |
|---|:---:|:---:|:---:|
| Bank card numbers (Luhn + UnionPay `62xx`) | Redacted | Redacted | Redacted |
| Payment passwords / CVV / Expiry / Payment QR | Redacted | Redacted | Redacted |
| WeChat Pay / Alipay transaction & order IDs | Redacted | Redacted | Redacted |
| Signed URL query secrets (`AccessKeyId`, `Signature`, `token`, etc.) | Redacted | Redacted | Redacted |
| PEM Private Keys & API Keys (`sk-`, `gho_`, `AIza`, `AKIA`) | Redacted | Redacted | Preserved* |
| Chinese 18-digit Resident ID (checksum-verified) | Redacted | Redacted | Preserved* |
| SMS OTP / verification codes | Redacted | Redacted | Preserved* |
| Contact / Group HMAC-SHA256 aliasing | Enabled | Enabled | Disabled |
| Phone numbers & email addresses | Redacted | Preserved | Preserved |

> \* Even under `payment-only`, `knowme render` and `knowme audit-skill` STILL block API keys, PEM private keys, bank/payment secrets, and `sensitive`-tier facts from ever entering the rendered `know-me` Skill.

---

## 3. Data Flow Boundary with Cloud AI Agents

KnowMe Forge itself makes **zero network calls**. When you ask a cloud-backed AI Agent (such as Antigravity, Claude Code, or Codex) to run the `knowme-maintainer` skill:

1. Raw exports in `vault/raw/` are **NOT** read by the Agent.
2. Only scrubbed, XML-fenced packets in `vault/batches/` (and local `stats.json`) are read during distillation.
3. You control what enters `vault/batches/` via `privacy.profile`, `excluded_chats`, and `self_only_in_batches`.
4. If you require 100% air-gapped processing where even scrubbed batches never leave your machine, run distillation with a local LLM (e.g., Ollama / llama.cpp) against `vault/batches/distill_prompt.md`.

---

## 4. Legal & Ethical Boundaries

- Only use KnowMe Forge on **your own personal data** from devices you legitimately own.
- Never extract, decrypt, or profile another person's chat database without explicit legal authorization.
- Respect the privacy of friends and group members: keep `social-context.md` strictly high-level and aggregated.

---

## 5. Reporting Security Issues

If you discover a privacy bypass, scrubber false negative, or prompt-injection escape, please open a private security advisory on GitHub or contact the maintainers before public disclosure.
