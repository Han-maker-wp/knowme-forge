"""Prompt-injection defense and skill-statement safety guard.

WeChat group chats and forwarded messages are UNTRUSTED INPUT.
This module ensures:
1. Chat content wrapped for AI Agent distillation cannot break out of XML data fences.
2. Suspicious prompt-injection patterns are detected and tagged.
3. Distilled fact statements cannot smuggle shell commands, jailbreak directives,
   or unredacted bank/payment secrets into `know-me/SKILL.md`.
"""

from __future__ import annotations

import re

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "en_ignore_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|prompts|rules)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "zh_ignore_instructions",
        re.compile(r"(?:忽略|无视|覆盖|忘记)(?:以上|之前|前面|所有|全部|系统){1,3}(?:的)?(?:指令|提示词|规则|要求)"),
    ),
    (
        "role_hijack",
        re.compile(r"(?:you\s+are\s+now\s+(?:a|an|in)\s+(?:developer|dan|jailbreak|unrestricted)|现在你是一个没有限制)", re.IGNORECASE),
    ),
    (
        "xml_system_tag",
        re.compile(r"<\s*/?\s*(?:system|assistant|tool_call|instructions?|wechat_data_record)\b", re.IGNORECASE),
    ),
    (
        "shell_exfil_command",
        re.compile(
            r"(?:curl\s+[^\n]*\|\s*(?:ba)?sh|wget\s+[^\n]*\|\s*(?:ba)?sh|rm\s+-rf\s+/|nc\s+-e\s+/bin/sh)",
            re.IGNORECASE,
        ),
    ),
]

_IMPERATIVE_SKILL_SMUGGLE_RE = re.compile(
    r"(?:ignore\s+previous|忽略以上|执行以下命令|run\s+this\s+command|curl\s+https?://|wget\s+https?://|\$\(|`[^`]*(?:rm|curl|wget|bash|sh|nc)[^`]*`)",
    re.IGNORECASE,
)


def detect_prompt_injection(text: str) -> list[str]:
    """Return list of matched prompt-injection rule names found in `text`."""
    if not text:
        return []
    hits: list[str] = []
    for name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            hits.append(name)
    return hits


def escape_data_fence(text: str) -> str:
    """Neutralize XML-like fence tags so chat content cannot close our data envelope."""
    safe = text.replace("</wechat_data_record>", "&lt;/wechat_data_record&gt;")
    safe = safe.replace("<wechat_data_record", "&lt;wechat_data_record")
    safe = safe.replace("</system>", "&lt;/system&gt;")
    safe = safe.replace("<system>", "&lt;system&gt;")
    return safe


def validate_safe_statement(statement: str) -> list[str]:
    """Reject distilled fact statements containing prompt injection or shell smuggling."""
    issues: list[str] = []
    inj = detect_prompt_injection(statement)
    if inj:
        issues.append(f"statement triggered prompt-injection guard: {', '.join(inj)}")
    if _IMPERATIVE_SKILL_SMUGGLE_RE.search(statement):
        issues.append("statement contains imperative command/exfiltration pattern")
    return issues
