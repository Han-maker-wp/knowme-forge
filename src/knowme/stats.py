"""Deterministic local analytics over scrubbed WeChat records.

Computes verifiable behavioral & linguistic statistics locally (zero LLM hallucination):
- Hourly & weekday activity rhythm
- Monthly volume trend
- Source & message-type breakdown
- Top shared domains (hostnames only, zero query tokens)
- Speaking-style metrics on self messages (avg length, short/long split, punctuation & emoji habits)
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import re
from typing import Any
from urllib.parse import urlsplit

from knowme.config import KnowMeConfig, write_private_text
from knowme.schema import NormalizedMessage

_URL_RE = re.compile(r"https?://[^\s<>\"'\]）)]+")
_WX_EMOJI_RE = re.compile(r"\[[\u4e00-\u9fff]{1,6}\]")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{1,24}|[\u4e00-\u9fff]{2,6}")

_STOP_WORDS = frozenset(
    {
        "https",
        "http",
        "www",
        "com",
        "cn",
        "org",
        "net",
        "html",
        "index",
        "file",
        "card",
        "redacted",
        "一个",
        "这个",
        "那个",
        "什么",
        "可以",
        "没有",
        "就是",
        "不是",
        "还是",
        "已经",
        "一下",
        "感觉",
        "觉得",
        "因为",
        "所以",
        "但是",
        "如果",
        "然后",
        "现在",
        "今天",
        "明天",
        "昨天",
        "我们",
        "你们",
        "他们",
        "自己",
        "需要",
        "使用",
        "直接",
        "问题",
        "卡片",
        "链接",
        "摘要",
        "附件",
        "副本",
    }
)


def _load_scrubbed_messages(cfg: KnowMeConfig) -> list[NormalizedMessage]:
    path = cfg.scrubbed_dir / "messages.scrubbed.jsonl"
    if not path.exists():
        return []
    out: list[NormalizedMessage] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(NormalizedMessage.from_dict(json.loads(line)))
    return out


def compute_stats(cfg: KnowMeConfig) -> dict[str, Any]:
    """Compute deterministic statistics from `vault/scrubbed/messages.scrubbed.jsonl`."""
    messages = _load_scrubbed_messages(cfg)

    by_source: Counter[str] = Counter()
    by_type: Counter[str] = Counter()
    by_hour: Counter[int] = Counter()
    by_weekday: Counter[str] = Counter()
    by_month: Counter[str] = Counter()
    domains: Counter[str] = Counter()
    wx_emojis: Counter[str] = Counter()
    keywords: Counter[str] = Counter()

    weekday_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    self_text_lengths: list[int] = []
    self_count = 0
    other_count = 0
    group_count = 0
    question_count = 0
    exclamation_count = 0
    code_or_tech_count = 0
    dates: list[str] = []

    for msg in messages:
        by_source[msg.source] += 1
        by_type[msg.msg_type] += 1
        if msg.is_group:
            group_count += 1
        if msg.is_self:
            self_count += 1
        else:
            other_count += 1

        if msg.timestamp > 0:
            dt = datetime.fromtimestamp(msg.timestamp).astimezone()
            by_hour[dt.hour] += 1
            by_weekday[weekday_names[dt.weekday()]] += 1
            by_month[dt.strftime("%Y-%m")] += 1
            dates.append(dt.strftime("%Y-%m-%d"))
        elif len(msg.date_iso) >= 7:
            by_month[msg.date_iso[:7]] += 1

        # Extract clean hostnames only (never query params)
        for url in _URL_RE.findall(msg.content):
            try:
                host = (urlsplit(url).hostname or "").lower()
                if host:
                    domains[host] += 1
            except ValueError:
                pass

        # Speaking style metrics on self-authored messages
        if msg.is_self:
            stripped = _URL_RE.sub("", msg.content).strip()
            if stripped:
                self_text_lengths.append(len(stripped))
                if "?" in stripped or "？" in stripped:
                    question_count += 1
                if "!" in stripped or "！" in stripped:
                    exclamation_count += 1
                if any(tok in stripped for tok in ("```", "git ", "python", "sudo ", "docker", "ssh ", "http")):
                    code_or_tech_count += 1
                for emo in _WX_EMOJI_RE.findall(stripped):
                    if emo not in ("[卡片]", "[图片]", "[文件]", "[语音]", "[视频]"):
                        wx_emojis[emo] += 1
                for w in _WORD_RE.findall(stripped):
                    wl = w.lower()
                    if wl not in _STOP_WORDS and not wl.isdigit() and len(wl) >= 2:
                        keywords[wl] += 1

    avg_len = round(sum(self_text_lengths) / len(self_text_lengths), 1) if self_text_lengths else 0.0
    short_ratio = (
        round(sum(1 for x in self_text_lengths if x <= 20) / len(self_text_lengths), 3)
        if self_text_lengths
        else 0.0
    )
    long_ratio = (
        round(sum(1 for x in self_text_lengths if x >= 100) / len(self_text_lengths), 3)
        if self_text_lengths
        else 0.0
    )

    peak_hours = [
        {"hour": f"{h:02d}:00", "count": c}
        for h, c in by_hour.most_common(5)
    ]
    late_night = sum(by_hour[h] for h in range(0, 6))
    total_timed = sum(by_hour.values())
    late_night_ratio = round(late_night / total_timed, 3) if total_timed else 0.0

    stats = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "total_records": len(messages),
        "self_records": self_count,
        "other_records": other_count,
        "group_records": group_count,
        "date_range": {
            "earliest": min(dates) if dates else "",
            "latest": max(dates) if dates else "",
        },
        "by_source": dict(by_source.most_common()),
        "by_type": dict(by_type.most_common()),
        "by_month": dict(sorted(by_month.items())),
        "by_weekday": {d: by_weekday[d] for d in weekday_names},
        "by_hour": {f"{h:02d}": by_hour[h] for h in range(24)},
        "peak_hours": peak_hours,
        "late_night_ratio_00_05": late_night_ratio,
        "top_domains": [{"host": h, "count": c} for h, c in domains.most_common(20)],
        "speaking_style": {
            "analyzed_self_texts": len(self_text_lengths),
            "avg_chars": avg_len,
            "short_msg_ratio_le_20": short_ratio,
            "long_msg_ratio_ge_100": long_ratio,
            "question_rate": round(question_count / len(self_text_lengths), 3)
            if self_text_lengths
            else 0.0,
            "exclamation_rate": round(exclamation_count / len(self_text_lengths), 3)
            if self_text_lengths
            else 0.0,
            "tech_snippet_count": code_or_tech_count,
            "top_wx_emojis": [{"emoji": e, "count": c} for e, c in wx_emojis.most_common(12)],
        },
        "top_tokens": [{"token": t, "count": c} for t, c in keywords.most_common(30)],
    }

    write_private_text(cfg.stats_path, json.dumps(stats, ensure_ascii=False, indent=2))
    return stats
