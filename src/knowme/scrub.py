"""Multi-profile deterministic privacy scrubber for WeChat & chat records.

Zero network imports. Runs 100% locally before any text reaches an AI Agent.

Privacy profiles:
- `payment-only`: Masks bank cards (Luhn + UnionPay), CVV/expiry, payment passwords,
  WeChat Pay / Alipay transaction IDs, payment QR codes, and signed URL secrets.
  Preserves all other chat content, contacts, groups, moments, and articles.
- `balanced`: Everything in `payment-only` + Chinese ID cards (checksum-verified),
  API tokens/private keys, SMS OTP codes, and speaker aliasing.
- `strict` (default for open-source users): Everything in `balanced` + phone numbers,
  email addresses, and optional self-only filtering.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import hmac
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from knowme.config import KnowMeConfig, VALID_PRIVACY_PROFILES, write_private_text
from knowme.sanitize import detect_prompt_injection
from knowme.schema import NormalizedMessage

# ---------------------------------------------------------------------------
# Luhn & Chinese Resident ID checksums (minimize false positives!)
# ---------------------------------------------------------------------------


def is_valid_luhn(digits: str) -> bool:
    """Validate a 13-19 digit string with the Luhn checksum algorithm."""
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    # Reject trivial repeated digits like 0000000000000000
    if len(set(digits)) == 1:
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"


def is_valid_cn_id(code: str) -> bool:
    """Validate an 18-character Chinese Resident Identity Card number."""
    c = code.upper()
    if len(c) != 18 or not c[:17].isdigit() or c[17] not in "0123456789X":
        return False
    year = int(c[6:10])
    month = int(c[10:12])
    day = int(c[12:14])
    if not (1900 <= year <= 2099 and 1 <= month <= 12 and 1 <= day <= 31):
        return False
    total = sum(int(c[i]) * _ID_WEIGHTS[i] for i in range(17))
    return _ID_CHECK[total % 11] == c[17]


# ---------------------------------------------------------------------------
# Compiled regexes
# ---------------------------------------------------------------------------

# Bank card candidates: 13-19 digits, optionally grouped by spaces or hyphens
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")

# Known card IIN prefixes (UnionPay 62, Visa 4, Mastercard 51-55/2221-2720, Amex 34/37, JCB 35)
_CARD_PREFIX_RE = re.compile(r"^(?:62|4|5[1-5]|2[2-7]|3[47]|35|6011|65)")

# Context keywords near bank accounts / payment secrets
_BANK_CONTEXT_RE = re.compile(
    r"(银行卡|储蓄卡|信用卡|借记卡|卡号|开户行|支行|工行|建行|农行|中行|招行|交行|邮储|民生|兴业|平安|中信|光大|浦发|汇款|打款|银行账号|对公账户|bank\s*card|iban|swift)",
    re.IGNORECASE,
)

# Payment password / PIN / CVV / Expiry (requires separator + digits to avoid prose like "CVV/PIN")
_PAYMENT_SECRET_RE = re.compile(
    r"(?:"
    r"((?:支付密码|交易密码|取款密码|银行卡密码|付款码)\s*(?:[:：=是为]|\s)\s*)([0-9*]{4,18})"
    r"|((?:CVV2?|CVC2?|安全码)\s*(?:[:：=是为]|\s)\s*)(\d{3,4})(?!\d)"
    r"|((?:有效期)\s*(?:[:：=是为]|\s)\s*)(\d{2}[/\-年]\d{2,4})"
    r")",
    re.IGNORECASE,
)

# WeChat Pay transaction ID (420000... 26-32 digits) & Alipay trade no (20... 28-32 digits)
_PAY_ORDER_RE = re.compile(r"(?<!\d)(?:42000\d{21,27}|20\d{26,30})(?!\d)")

# Explicit payment/transfer order label + alphanumeric ID
_PAY_LABEL_ID_RE = re.compile(
    r"((?:交易单号|商户单号|支付单号|转账单号|微信支付单号|支付宝交易号|订单号)\s*[:：=]?\s*)([A-Za-z0-9_-]{12,40})",
    re.IGNORECASE,
)

# URLs to inspect for secret query params
_URL_RE = re.compile(r"https?://[^\s<>\"'\]）)]+")
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "accesskeyid",
        "awsaccesskeyid",
        "signature",
        "sig",
        "token",
        "access_token",
        "refresh_token",
        "auth",
        "authkey",
        "key",
        "apikey",
        "api_key",
        "secret",
        "pass_ticket",
        "ticket",
        "session",
        "session_id",
        "credential",
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "direct_download_id",
        "verify_email",
        "rapt",
        "code_challenge",
        "id_token",
    }
)

# Balanced / Strict PII patterns
_CN_ID_RE = re.compile(r"(?<![0-9A-Za-z])([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx])(?![0-9A-Za-z])")
_API_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[baprs]-[0-9A-Za-z-]{10,})\b"
)
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]+PRIVATE KEY-----"
)
_OTP_RE = re.compile(
    r"((?:验证码|校验码|动态码|动态密码|OTP|verification\s*code)\s*[:：=是为]?\s*)(\d{4,8})",
    re.IGNORECASE,
)
_CN_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?(1[3-9]\d{9})(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def scrub_url_secrets(text: str, stats: Counter[str]) -> str:
    """Redact authentication/signature query parameters inside URLs while keeping host & path."""

    def _replace(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        try:
            parts = urlsplit(raw_url)
        except ValueError:
            return raw_url
        if not parts.query:
            return raw_url
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        changed = False
        cleaned: list[tuple[str, str]] = []
        for k, v in pairs:
            if k.lower() in _SENSITIVE_QUERY_KEYS and v:
                cleaned.append((k, "REDACTED"))
                changed = True
                stats["url_secret_param"] += 1
            else:
                cleaned.append((k, v))
        if not changed:
            return raw_url
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(cleaned, safe=""), parts.fragment)
        )

    return _URL_RE.sub(_replace, text)


def scrub_bank_and_payment(text: str, stats: Counter[str]) -> str:
    """Mask bank cards, CVV/expiry, payment passwords, and payment order IDs."""
    # 1. Payment passwords, CVV, expiry, payment codes
    def _mask_secret(m: re.Match[str]) -> str:
        stats["payment_secret"] += 1
        prefix = m.group(1) or m.group(3) or m.group(5) or ""
        return f"{prefix}[REDACTED_PAYMENT_SECRET]"

    out = _PAYMENT_SECRET_RE.sub(_mask_secret, text)

    # 2. Explicit labeled payment order IDs
    def _mask_label_id(m: re.Match[str]) -> str:
        stats["payment_order_id"] += 1
        return f"{m.group(1)}[REDACTED_PAYMENT_ID]"

    out = _PAY_LABEL_ID_RE.sub(_mask_label_id, out)

    # 3. Unlabeled WeChat Pay / Alipay / payment QR numeric IDs
    def _mask_pay_order(m: re.Match[str]) -> str:
        stats["payment_order_id"] += 1
        return "[REDACTED_PAYMENT_ID]"

    out = _PAY_ORDER_RE.sub(_mask_pay_order, out)

    # 4. Bank card numbers (Luhn-validated or UnionPay 62xx near bank context)
    has_bank_ctx = bool(_BANK_CONTEXT_RE.search(out))

    def _mask_card(m: re.Match[str]) -> str:
        raw = m.group(0)
        digits = re.sub(r"[ -]", "", raw)
        if not (13 <= len(digits) <= 19):
            return raw
        if is_valid_luhn(digits) and _CARD_PREFIX_RE.match(digits):
            stats["bank_card"] += 1
            return "[REDACTED_BANK_CARD]"
        if has_bank_ctx and 16 <= len(digits) <= 19 and digits.startswith("62"):
            stats["bank_card"] += 1
            return "[REDACTED_BANK_CARD]"
        return raw

    out = _CARD_CANDIDATE_RE.sub(_mask_card, out)

    # 5. Redact signed URL tokens (AccessKeyId, Signature, etc.)
    out = scrub_url_secrets(out, stats)
    return out


def scrub_text(text: str, profile: str = "strict") -> tuple[str, Counter[str]]:
    """Scrub a single text string according to the chosen privacy profile."""
    if profile not in VALID_PRIVACY_PROFILES:
        raise ValueError(f"Unknown privacy profile: {profile}")

    stats: Counter[str] = Counter()
    if not text:
        return text, stats

    # Layer 1 (ALL profiles including payment-only): Bank cards, payment info, URL secrets
    out = scrub_bank_and_payment(text, stats)

    if profile == "payment-only":
        return out, stats

    # Layer 2 (balanced + strict): Private keys, API tokens, CN ID card, OTP codes
    def _mask_pem(_: re.Match[str]) -> str:
        stats["private_key"] += 1
        return "[REDACTED_PRIVATE_KEY]"

    out = _PEM_BLOCK_RE.sub(_mask_pem, out)

    def _mask_api(_: re.Match[str]) -> str:
        stats["api_token"] += 1
        return "[REDACTED_API_TOKEN]"

    out = _API_SECRET_RE.sub(_mask_api, out)

    def _mask_id(m: re.Match[str]) -> str:
        code = m.group(1)
        if is_valid_cn_id(code):
            stats["cn_id_card"] += 1
            return "[REDACTED_ID_CARD]"
        return code

    out = _CN_ID_RE.sub(_mask_id, out)

    def _mask_otp(m: re.Match[str]) -> str:
        stats["otp_code"] += 1
        return f"{m.group(1)}[REDACTED_OTP]"

    out = _OTP_RE.sub(_mask_otp, out)

    if profile == "balanced":
        return out, stats

    # Layer 3 (strict): Phone numbers and email addresses
    def _mask_phone(_: re.Match[str]) -> str:
        stats["phone_number"] += 1
        return "[REDACTED_PHONE]"

    out = _CN_PHONE_RE.sub(_mask_phone, out)

    def _mask_email(_: re.Match[str]) -> str:
        stats["email"] += 1
        return "[REDACTED_EMAIL]"

    out = _EMAIL_RE.sub(_mask_email, out)
    return out, stats


class AliasRegistry:
    """Deterministic salted HMAC-SHA256 aliaser for contacts and groups."""

    def __init__(self, salt: str, existing: dict[str, str] | None = None) -> None:
        self.salt = salt or "knowme-default-salt"
        self.mapping: dict[str, str] = dict(existing or {})

    def alias_for(self, raw_id: str, prefix: str) -> str:
        if not raw_id:
            return f"{prefix}_unknown"
        if raw_id in ("@me", "self", "filehelper"):
            return raw_id
        key = f"{prefix}:{raw_id}"
        if key not in self.mapping:
            digest = hmac.new(
                self.salt.encode("utf-8"),
                key.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:8]
            self.mapping[key] = f"{prefix}_{digest}"
        return self.mapping[key]


@dataclass
class ScrubSummary:
    profile: str
    input_records: int
    output_records: int
    excluded_records: int
    injection_flagged: int
    redactions: dict[str, int] = field(default_factory=dict)


def scrub_vault(cfg: KnowMeConfig, profile_override: str | None = None) -> ScrubSummary:
    """Read all JSONL files in `cfg.raw_dir`, scrub locally, and write to `cfg.scrubbed_dir`."""
    profile = profile_override or cfg.privacy_profile
    if profile not in VALID_PRIVACY_PROFILES:
        raise ValueError(f"Unsupported profile: {profile}")

    existing_aliases: dict[str, str] = {}
    if cfg.alias_map_path.exists():
        try:
            existing_aliases = json.loads(cfg.alias_map_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing_aliases = {}

    registry = AliasRegistry(cfg.alias_salt, existing_aliases)
    excluded_set = {x.strip().lower() for x in cfg.excluded_chats if x.strip()}
    use_aliasing = profile in ("strict", "balanced")

    total_in = 0
    total_out = 0
    total_excluded = 0
    injection_flagged = 0
    total_redactions: Counter[str] = Counter()

    raw_files = sorted(cfg.raw_dir.glob("*.jsonl")) if cfg.raw_dir.exists() else []
    out_lines: list[str] = []

    for raw_file in raw_files:
        for line in raw_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            total_in += 1
            msg = NormalizedMessage.from_dict(json.loads(line))

            if (
                msg.chat_name.strip().lower() in excluded_set
                or msg.chat_id.strip().lower() in excluded_set
            ):
                total_excluded += 1
                continue

            if not cfg.include_groups and msg.is_group:
                total_excluded += 1
                continue

            cleaned_content, counts = scrub_text(msg.content, profile=profile)
            total_redactions.update(counts)

            # Check & flag prompt-injection attempts (never silently trusted)
            inj_hits = detect_prompt_injection(cleaned_content)
            if inj_hits:
                injection_flagged += 1
                msg.meta["injection_warning"] = inj_hits

            msg.content = cleaned_content

            if use_aliasing:
                chat_prefix = "group" if msg.is_group else "chat"
                msg.chat_id = registry.alias_for(msg.chat_id or msg.chat_name, chat_prefix)
                if msg.chat_name.lower() not in ("filehelper", "文件传输助手", "favorites", "收藏", "moments", "朋友圈"):
                    msg.chat_name = msg.chat_id
                if msg.is_self:
                    msg.sender_id = "@me"
                    msg.sender_name = "@me"
                else:
                    msg.sender_id = registry.alias_for(msg.sender_id or msg.sender_name, "speaker")
                    msg.sender_name = msg.sender_id

            out_lines.append(json.dumps(msg.to_dict(), ensure_ascii=False))
            total_out += 1

    scrubbed_file = cfg.scrubbed_dir / "messages.scrubbed.jsonl"
    write_private_text(scrubbed_file, "\n".join(out_lines) + ("\n" if out_lines else ""))

    if use_aliasing:
        write_private_text(
            cfg.alias_map_path,
            json.dumps(registry.mapping, ensure_ascii=False, indent=2),
        )

    summary = ScrubSummary(
        profile=profile,
        input_records=total_in,
        output_records=total_out,
        excluded_records=total_excluded,
        injection_flagged=injection_flagged,
        redactions=dict(sorted(total_redactions.items())),
    )
    write_private_text(
        cfg.scrub_report_path,
        json.dumps(
            {
                "profile": summary.profile,
                "input_records": summary.input_records,
                "output_records": summary.output_records,
                "excluded_records": summary.excluded_records,
                "injection_flagged": summary.injection_flagged,
                "redactions": summary.redactions,
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return summary
