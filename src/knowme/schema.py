"""Data schemas and validation for KnowMe Forge.

Zero network imports. All structures are plain stdlib dataclasses serialized as JSONL/JSON.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import re
from typing import Any

VALID_PRIVACY_LEVELS = ("public", "personal", "sensitive")
VALID_FACT_STATUSES = ("pending", "approved", "rejected", "stale", "archived", "superseded")
VALID_CATEGORIES = (
    "persona",
    "communication_style",
    "interest",
    "preference",
    "social_context",
    "workflow",
    "schedule",
    "milestone",
)

# Maps category -> target reference markdown file inside <skill_dir>/references/
CATEGORY_TO_REFERENCE: dict[str, str] = {
    "persona": "persona.md",
    "communication_style": "communication-style.md",
    "interest": "interests-timeline.md",
    "milestone": "interests-timeline.md",
    "preference": "preferences.md",
    "workflow": "preferences.md",
    "schedule": "preferences.md",
    "social_context": "social-context.md",
}

MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


@dataclass
class NormalizedMessage:
    """Unified, source-agnostic representation of a single WeChat / chat record."""

    record_id: str
    source: str  # wxkit_msg | wxkit_sns | wxkit_fav | wxkit_article | jsonl | weclone_csv | archive
    chat_id: str
    chat_name: str
    is_group: bool
    is_self: bool
    sender_id: str
    sender_name: str
    timestamp: int  # Unix epoch seconds
    date_iso: str  # YYYY-MM-DDTHH:MM:SS±HH:MM or YYYY-MM-DD HH:MM
    msg_type: str  # text | link | file | favorite | moment | article | card | other
    content: str
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NormalizedMessage":
        return cls(
            record_id=str(data.get("record_id", "")),
            source=str(data.get("source", "unknown")),
            chat_id=str(data.get("chat_id", "")),
            chat_name=str(data.get("chat_name", "")),
            is_group=bool(data.get("is_group", False)),
            is_self=bool(data.get("is_self", False)),
            sender_id=str(data.get("sender_id", "")),
            sender_name=str(data.get("sender_name", "")),
            timestamp=int(data.get("timestamp", 0)),
            date_iso=str(data.get("date_iso", "")),
            msg_type=str(data.get("msg_type", "text")),
            content=str(data.get("content", "")),
            meta=dict(data.get("meta") or {}),
        )


@dataclass
class DistilledFact:
    """A single distilled personal trait/fact with evidence, confidence, and privacy tier."""

    id: str
    category: str
    statement: str
    evidence: list[str]
    confidence: float
    privacy: str  # public | personal | sensitive
    first_seen: str  # YYYY-MM
    last_seen: str  # YYYY-MM
    status: str = "pending"  # pending | approved | rejected | stale | archived | superseded
    source: str = "wechat"
    supersedes: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    fingerprint: str = ""

    def __post_init__(self) -> None:
        self.statement = " ".join(self.statement.strip().split())
        if not self.fingerprint:
            self.fingerprint = compute_fact_fingerprint(self.category, self.statement)
        if not self.id:
            self.id = f"f_{self.fingerprint[:10]}"

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.category not in VALID_CATEGORIES:
            errors.append(
                f"invalid category '{self.category}'; expected one of {VALID_CATEGORIES}"
            )
        if not self.statement or len(self.statement) < 3:
            errors.append("statement must be at least 3 characters")
        if len(self.statement) > 500:
            errors.append("statement exceeds 500 characters")
        if self.privacy not in VALID_PRIVACY_LEVELS:
            errors.append(
                f"invalid privacy '{self.privacy}'; expected one of {VALID_PRIVACY_LEVELS}"
            )
        if self.status not in VALID_FACT_STATUSES:
            errors.append(
                f"invalid status '{self.status}'; expected one of {VALID_FACT_STATUSES}"
            )
        if not (0.0 <= self.confidence <= 1.0):
            errors.append(f"confidence {self.confidence} out of range [0.0, 1.0]")
        if not isinstance(self.evidence, list) or len(self.evidence) == 0:
            errors.append("evidence must be a non-empty list of record references")
        if not MONTH_RE.match(self.first_seen):
            errors.append(f"first_seen '{self.first_seen}' must match YYYY-MM")
        if not MONTH_RE.match(self.last_seen):
            errors.append(f"last_seen '{self.last_seen}' must match YYYY-MM")
        return errors

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DistilledFact":
        evidence_raw = data.get("evidence", [])
        if isinstance(evidence_raw, str):
            evidence = [evidence_raw] if evidence_raw.strip() else []
        else:
            evidence = [str(x).strip() for x in evidence_raw if str(x).strip()]

        supersedes_raw = data.get("supersedes", [])
        supersedes = [str(x).strip() for x in supersedes_raw if str(x).strip()]

        tags_raw = data.get("tags", [])
        tags = [str(x).strip() for x in tags_raw if str(x).strip()]

        return cls(
            id=str(data.get("id", "")).strip(),
            category=str(data.get("category", "")).strip(),
            statement=str(data.get("statement", "")).strip(),
            evidence=evidence,
            confidence=float(data.get("confidence", 0.5)),
            privacy=str(data.get("privacy", "personal")).strip().lower(),
            first_seen=str(data.get("first_seen", "")).strip(),
            last_seen=str(data.get("last_seen", "")).strip(),
            status=str(data.get("status", "pending")).strip().lower(),
            source=str(data.get("source", "wechat")).strip() or "wechat",
            supersedes=supersedes,
            tags=tags,
            fingerprint=str(data.get("fingerprint", "")).strip(),
        )


def compute_fact_fingerprint(category: str, statement: str) -> str:
    """Deterministic fingerprint for deduplicating nearly identical statements."""
    normalized = re.sub(r"[\s，。、；：！？,.;:!?\-\"'`()（）\[\]【】]+", "", statement.lower())
    payload = f"{category.strip().lower()}::{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
