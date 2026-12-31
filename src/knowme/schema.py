"""Data schemas and validation for KnowMe Forge (WeChat + QQ + Relationship Graph).

Zero network imports. All structures are plain stdlib dataclasses serialized as JSONL/JSON.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import re
from typing import Any

VALID_PRIVACY_LEVELS = ("public", "personal", "sensitive")
VALID_FACT_STATUSES = ("pending", "approved", "rejected", "stale", "archived", "superseded")
VALID_PLATFORMS = ("wechat", "qq", "generic")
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
VALID_RELATIONSHIP_ROLES = (
    "family",
    "partner",
    "close_friend",
    "friend",
    "teammate",
    "classmate",
    "colleague",
    "mentor",
    "teacher",
    "community",
    "group",
    "other",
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
    """Unified, platform-agnostic representation of a single WeChat / QQ / chat record."""

    record_id: str
    source: str  # wxkit_msg | wxkit_sns | wxkit_fav | wxkit_article | qq_chatlab | qq_json | qq_txt | qq_sqlite | jsonl | weclone_csv | archive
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
    platform: str = "wechat"  # wechat | qq | generic
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NormalizedMessage":
        src = str(data.get("source", "unknown"))
        default_platform = "qq" if src.startswith("qq") else "wechat"
        platform = str(data.get("platform") or default_platform).strip().lower()
        if platform not in VALID_PLATFORMS:
            platform = "generic"
        return cls(
            record_id=str(data.get("record_id", "")),
            source=src,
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
            platform=platform,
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


@dataclass
class RelationshipNode:
    """A unified cross-platform person or group node in the user's relationship graph."""

    id: str
    canonical_name: str
    role: str  # family | teammate | classmate | mentor | close_friend | friend | group | ...
    circle: str  # e.g., "数模竞赛组", "开源技术圈"
    platforms: list[str] = field(default_factory=lambda: ["wechat"])
    aliases: list[str] = field(default_factory=list)
    is_group: bool = False
    closeness: float = 0.5  # 0.0 - 1.0
    interaction_count: int = 0
    self_ratio: float = 0.5
    shared_topics: list[str] = field(default_factory=list)
    communication_tone: str = ""
    advice_notes: str = ""
    evidence: list[str] = field(default_factory=list)
    first_seen: str = ""
    last_seen: str = ""
    privacy: str = "personal"  # Defaults to personal -> staged in review.md
    status: str = "pending"
    fingerprint: str = ""

    def __post_init__(self) -> None:
        self.canonical_name = " ".join(self.canonical_name.strip().split())
        self.circle = " ".join(self.circle.strip().split()) or "未分组"
        self.communication_tone = " ".join(self.communication_tone.strip().split())
        self.advice_notes = " ".join(self.advice_notes.strip().split())
        if not self.fingerprint:
            self.fingerprint = compute_relationship_fingerprint(
                self.canonical_name, self.is_group
            )
        if not self.id:
            self.id = f"rel_{self.fingerprint[:10]}"

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not self.canonical_name or len(self.canonical_name) < 1:
            errors.append("canonical_name must be non-empty")
        if len(self.canonical_name) > 80:
            errors.append("canonical_name exceeds 80 characters")
        if self.role not in VALID_RELATIONSHIP_ROLES:
            errors.append(
                f"invalid role '{self.role}'; expected one of {VALID_RELATIONSHIP_ROLES}"
            )
        if self.privacy not in VALID_PRIVACY_LEVELS:
            errors.append(
                f"invalid privacy '{self.privacy}'; expected one of {VALID_PRIVACY_LEVELS}"
            )
        if self.status not in VALID_FACT_STATUSES:
            errors.append(
                f"invalid status '{self.status}'; expected one of {VALID_FACT_STATUSES}"
            )
        if not (0.0 <= self.closeness <= 1.0):
            errors.append(f"closeness {self.closeness} out of range [0.0, 1.0]")
        if not (0.0 <= self.self_ratio <= 1.0):
            errors.append(f"self_ratio {self.self_ratio} out of range [0.0, 1.0]")
        if not isinstance(self.evidence, list) or len(self.evidence) == 0:
            errors.append("evidence must be a non-empty list")
        if not MONTH_RE.match(self.first_seen):
            errors.append(f"first_seen '{self.first_seen}' must match YYYY-MM")
        if not MONTH_RE.match(self.last_seen):
            errors.append(f"last_seen '{self.last_seen}' must match YYYY-MM")
        if len(self.advice_notes) > 400:
            errors.append("advice_notes exceeds 400 characters")
        return errors

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RelationshipNode":
        def _as_list(val: Any) -> list[str]:
            if isinstance(val, str):
                return [val.strip()] if val.strip() else []
            return [str(x).strip() for x in (val or []) if str(x).strip()]

        platforms = [p.lower() for p in _as_list(data.get("platforms") or ["wechat"])]
        platforms = [p if p in VALID_PLATFORMS else "generic" for p in platforms] or ["wechat"]

        return cls(
            id=str(data.get("id", "")).strip(),
            canonical_name=str(data.get("canonical_name") or data.get("name") or "").strip(),
            role=str(data.get("role", "other")).strip().lower(),
            circle=str(data.get("circle", "未分组")).strip() or "未分组",
            platforms=list(dict.fromkeys(platforms)),
            aliases=list(dict.fromkeys(_as_list(data.get("aliases")))),
            is_group=bool(data.get("is_group", False)),
            closeness=float(data.get("closeness", 0.5)),
            interaction_count=int(data.get("interaction_count", 0)),
            self_ratio=float(data.get("self_ratio", 0.5)),
            shared_topics=list(dict.fromkeys(_as_list(data.get("shared_topics")))),
            communication_tone=str(data.get("communication_tone", "")).strip(),
            advice_notes=str(data.get("advice_notes", "")).strip(),
            evidence=_as_list(data.get("evidence")),
            first_seen=str(data.get("first_seen", "")).strip(),
            last_seen=str(data.get("last_seen", "")).strip(),
            privacy=str(data.get("privacy", "personal")).strip().lower(),
            status=str(data.get("status", "pending")).strip().lower(),
            fingerprint=str(data.get("fingerprint", "")).strip(),
        )


def compute_fact_fingerprint(category: str, statement: str) -> str:
    """Deterministic fingerprint for deduplicating nearly identical statements."""
    normalized = re.sub(r"[\s，。、；：！？,.;:!?\-\"'`()（）\[\]【】]+", "", statement.lower())
    payload = f"{category.strip().lower()}::{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_relationship_fingerprint(canonical_name: str, is_group: bool) -> str:
    """Deterministic fingerprint for a person or group relationship node."""
    normalized = re.sub(r"[\s()（）\[\]【】]+", "", canonical_name.lower())
    kind = "group" if is_group else "person"
    payload = f"{kind}::{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
