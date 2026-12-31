"""Multi-source READ-ONLY ingestion adapters with incremental cursors.

Supported sources:
1. `wxkit`: Read-only CLI wrapper for WeChat 4.x (Linux/macOS/Windows) via `wxkit`.
   NEVER modifies WeChat DBs, NEVER injects into WeChat, NEVER sends messages.
2. `jsonl`: Generic JSONL chat exports (wxkit / Moect / custom).
3. `weclone-csv`: WeClone generic CSV format (`type_name,is_sender,talker,msg,CreateTime`).
4. `archive`: Markdown/JSON personal archives (e.g., filehelper notes, favorites, links).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from knowme.config import KnowMeConfig, ensure_private_dir, write_private_text
from knowme.schema import NormalizedMessage


@dataclass
class IngestResult:
    source: str
    new_records: int
    skipped_duplicates: int
    total_records_in_source: int
    output_file: str
    warnings: list[str]


def _load_cursor(cfg: KnowMeConfig) -> dict[str, Any]:
    if not cfg.cursor_path.exists():
        return {"seen_ids": {}, "sources": {}}
    try:
        return json.loads(cfg.cursor_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"seen_ids": {}, "sources": {}}


def _save_cursor(cfg: KnowMeConfig, cursor: dict[str, Any]) -> None:
    write_private_text(cfg.cursor_path, json.dumps(cursor, ensure_ascii=False, indent=2))


def _stable_id(prefix: str, *parts: str) -> str:
    payload = "||".join(parts).encode("utf-8")
    return f"{prefix}:{hashlib.sha256(payload).hexdigest()[:16]}"


def _parse_timestamp(value: Any) -> tuple[int, str]:
    """Convert Unix seconds or ISO/date string to `(epoch_secs, date_iso)`."""
    if isinstance(value, (int, float)) and value > 0:
        ts = int(value)
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
        return ts, dt.isoformat(timespec="seconds")

    s = str(value or "").strip()
    if s.isdigit():
        ts = int(s)
        if ts > 10_000_000_000:  # milliseconds
            ts //= 1000
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
        return ts, dt.isoformat(timespec="seconds")

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(s, fmt).astimezone()
            return int(dt.timestamp()), dt.isoformat(timespec="seconds")
        except ValueError:
            continue

    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return int(dt.timestamp()), dt.isoformat(timespec="seconds")
    except ValueError:
        return 0, s


def _append_normalized_records(
    cfg: KnowMeConfig,
    source_key: str,
    records: list[NormalizedMessage],
    warnings: list[str],
) -> IngestResult:
    ensure_private_dir(cfg.raw_dir)
    cursor = _load_cursor(cfg)
    seen_list: list[str] = cursor.get("seen_ids", {}).get(source_key, [])
    seen = set(seen_list)

    out_path = cfg.raw_dir / f"{source_key}.jsonl"
    existing_lines: list[str] = []
    if out_path.exists():
        existing_lines = [
            ln for ln in out_path.read_text(encoding="utf-8").splitlines() if ln.strip()
        ]

    new_count = 0
    dup_count = 0
    max_ts = int(cursor.get("sources", {}).get(source_key, {}).get("max_timestamp", 0))

    for rec in records:
        if rec.record_id in seen:
            dup_count += 1
            continue
        seen.add(rec.record_id)
        existing_lines.append(json.dumps(rec.to_dict(), ensure_ascii=False))
        new_count += 1
        if rec.timestamp > max_ts:
            max_ts = rec.timestamp

    write_private_text(
        out_path,
        "\n".join(existing_lines) + ("\n" if existing_lines else ""),
    )

    cursor.setdefault("seen_ids", {})[source_key] = sorted(seen)
    cursor.setdefault("sources", {})[source_key] = {
        "last_ingest_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "max_timestamp": max_ts,
        "total_records": len(existing_lines),
    }
    _save_cursor(cfg, cursor)

    return IngestResult(
        source=source_key,
        new_records=new_count,
        skipped_duplicates=dup_count,
        total_records_in_source=len(existing_lines),
        output_file=str(out_path),
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Adapter 1: Generic JSONL (wxkit / Moect / custom exports)
# ---------------------------------------------------------------------------


def ingest_jsonl(cfg: KnowMeConfig, input_path: Path) -> IngestResult:
    """Ingest one JSONL file or a directory of `.jsonl` files."""
    files = sorted(input_path.glob("*.jsonl")) if input_path.is_dir() else [input_path]
    records: list[NormalizedMessage] = []
    warnings: list[str] = []

    for fpath in files:
        if not fpath.exists():
            warnings.append(f"missing jsonl file: {fpath}")
            continue
        for idx, raw_line in enumerate(fpath.read_text(encoding="utf-8").splitlines(), start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                warnings.append(f"{fpath.name}:{idx}: invalid json ({exc})")
                continue

            ts, date_iso = _parse_timestamp(
                obj.get("create_time") or obj.get("timestamp") or obj.get("time") or obj.get("date")
            )
            chat_id = str(obj.get("chat_username") or obj.get("chat_id") or obj.get("talker") or fpath.stem)
            chat_name = str(obj.get("chat_name") or obj.get("chat") or chat_id)
            is_group = bool(obj.get("is_group", "@chatroom" in chat_id))
            is_self = bool(
                obj.get("is_self")
                or obj.get("is_sender") in (1, True, "1", "true")
                or str(obj.get("sender_role", "")).lower() == "self"
            )
            sender_id = str(obj.get("sender_username") or obj.get("sender_id") or ("@me" if is_self else chat_id))
            sender_name = str(
                obj.get("sender_name")
                or obj.get("group_display_name")
                or ("@me" if is_self else sender_id)
            )
            msg_type = str(obj.get("msg_type") or obj.get("type_name") or "text").lower()
            content = str(obj.get("content") or obj.get("msg") or obj.get("text") or "").strip()
            if not content:
                continue

            server_id = obj.get("server_id") or obj.get("local_id") or obj.get("id")
            rec_id = (
                f"jsonl:{chat_id}:{server_id}"
                if server_id is not None
                else _stable_id("jsonl", chat_id, str(ts), sender_id, content[:120])
            )
            records.append(
                NormalizedMessage(
                    record_id=rec_id,
                    source="jsonl",
                    chat_id=chat_id,
                    chat_name=chat_name,
                    is_group=is_group,
                    is_self=is_self,
                    sender_id=sender_id,
                    sender_name=sender_name,
                    timestamp=ts,
                    date_iso=date_iso,
                    msg_type=msg_type,
                    content=content,
                    meta={"file": fpath.name},
                )
            )

    return _append_normalized_records(cfg, "jsonl", records, warnings)


# ---------------------------------------------------------------------------
# Adapter 2: WeClone Generic CSV
# ---------------------------------------------------------------------------


def ingest_weclone_csv(cfg: KnowMeConfig, input_path: Path) -> IngestResult:
    """Ingest WeClone generic CSV files (`type_name,is_sender,talker,msg,CreateTime`)."""
    files = sorted(input_path.rglob("*.csv")) if input_path.is_dir() else [input_path]
    records: list[NormalizedMessage] = []
    warnings: list[str] = []

    for fpath in files:
        if not fpath.exists():
            warnings.append(f"missing csv file: {fpath}")
            continue
        with fpath.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for idx, row in enumerate(reader, start=1):
                content = (row.get("msg") or row.get("content") or "").strip()
                if not content:
                    continue
                ts, date_iso = _parse_timestamp(row.get("CreateTime") or row.get("timestamp"))
                talker = (row.get("talker") or fpath.stem).strip()
                is_self = str(row.get("is_sender", "0")).strip().lower() in ("1", "true", "yes")
                is_group = "@chatroom" in talker
                msg_type = (row.get("type_name") or "text").strip().lower()
                rec_id = _stable_id("weclone", talker, str(ts), str(is_self), content[:120], str(idx))
                records.append(
                    NormalizedMessage(
                        record_id=rec_id,
                        source="weclone_csv",
                        chat_id=talker,
                        chat_name=talker,
                        is_group=is_group,
                        is_self=is_self,
                        sender_id="@me" if is_self else talker,
                        sender_name="@me" if is_self else talker,
                        timestamp=ts,
                        date_iso=date_iso,
                        msg_type="text" if msg_type in ("文本", "text") else msg_type,
                        content=content,
                        meta={"file": fpath.name},
                    )
                )

    return _append_normalized_records(cfg, "weclone_csv", records, warnings)


# ---------------------------------------------------------------------------
# Adapter 3: Personal Markdown / JSON Archives (FileHelper notes, favorites, links)
# ---------------------------------------------------------------------------

_MD_BULLET_ENTRY_RE = re.compile(r"^- \*\*`(\d{4}-\d{2}-\d{2} \d{2}:\d{2})`\*\*：(.*)$")
_MD_FAV_HEADING_RE = re.compile(r"^### `(\d{4}-\d{2}-\d{2} \d{2}:\d{2})` (.+)$")


def _parse_filehelper_notes_md(path: Path) -> list[NormalizedMessage]:
    records: list[NormalizedMessage] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    current_date = ""
    current_lines: list[str] = []

    def _flush() -> None:
        nonlocal current_date, current_lines
        if not current_date:
            return
        body = "\n".join(x for x in current_lines if x is not None).strip()
        if body:
            ts, date_iso = _parse_timestamp(current_date)
            msg_type = "card" if body.startswith("[卡片]") else ("link" if body.startswith("http") else "text")
            records.append(
                NormalizedMessage(
                    record_id=_stable_id("archive_fh", current_date, body[:160]),
                    source="archive",
                    chat_id="filehelper",
                    chat_name="文件传输助手",
                    is_group=False,
                    is_self=True,
                    sender_id="@me",
                    sender_name="@me",
                    timestamp=ts,
                    date_iso=date_iso,
                    msg_type=msg_type,
                    content=body,
                    meta={"file": path.name},
                )
            )
        current_date = ""
        current_lines = []

    for line in lines:
        m = _MD_BULLET_ENTRY_RE.match(line)
        if m:
            _flush()
            current_date = m.group(1)
            inline = m.group(2).strip()
            if inline:
                current_lines.append(inline)
            continue
        if current_date:
            if line.startswith("## ") or line.startswith("# "):
                _flush()
            elif line.startswith("  > "):
                current_lines.append(line[4:])
            elif line.startswith("  "):
                current_lines.append(line.strip())
    _flush()
    return records


def _parse_favorites_md(path: Path) -> list[NormalizedMessage]:
    records: list[NormalizedMessage] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    current_date = ""
    current_title = ""
    extra: list[str] = []

    def _flush() -> None:
        nonlocal current_date, current_title, extra
        if not current_date:
            return
        body = "\n".join([current_title, *extra]).strip()
        ts, date_iso = _parse_timestamp(current_date)
        records.append(
            NormalizedMessage(
                record_id=_stable_id("archive_fav", current_date, current_title[:120]),
                source="archive",
                chat_id="favorites",
                chat_name="微信收藏",
                is_group=False,
                is_self=True,
                sender_id="@me",
                sender_name="@me",
                timestamp=ts,
                date_iso=date_iso,
                msg_type="favorite",
                content=body,
                meta={"file": path.name},
            )
        )
        current_date = ""
        current_title = ""
        extra = []

    for line in lines:
        m = _MD_FAV_HEADING_RE.match(line)
        if m:
            _flush()
            current_date = m.group(1)
            current_title = m.group(2).strip()
            continue
        if current_date and line.startswith("- "):
            extra.append(line[2:].strip())
    _flush()
    return records


def _parse_links_json(path: Path) -> list[NormalizedMessage]:
    records: list[NormalizedMessage] = []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        return records
    for item in data:
        if not isinstance(item, dict):
            continue
        date_str = str(item.get("date", "")).strip()
        title = str(item.get("title", "")).strip()
        url = str(item.get("url", "")).strip()
        host = str(item.get("host", "")).strip()
        content = f"{title} {url}".strip()
        if not content:
            continue
        ts, date_iso = _parse_timestamp(date_str)
        records.append(
            NormalizedMessage(
                record_id=_stable_id("archive_link", date_str, url[:160] or title[:120]),
                source="archive",
                chat_id="filehelper",
                chat_name="文件传输助手",
                is_group=False,
                is_self=True,
                sender_id="@me",
                sender_name="@me",
                timestamp=ts,
                date_iso=date_iso,
                msg_type="link",
                content=content,
                meta={"host": host, "file": path.name},
            )
        )
    return records


def ingest_archive(cfg: KnowMeConfig, input_path: Path) -> IngestResult:
    """Ingest personal Markdown/JSON WeChat archives from a file or directory."""
    records: list[NormalizedMessage] = []
    warnings: list[str] = []

    targets = sorted(input_path.iterdir()) if input_path.is_dir() else [input_path]
    for fpath in targets:
        if not fpath.is_file():
            continue
        name = fpath.name.lower()
        try:
            if name.endswith(".json") and "link" in name:
                records.extend(_parse_links_json(fpath))
            elif name.endswith(".md") and "favorite" in name:
                records.extend(_parse_favorites_md(fpath))
            elif name.endswith(".md"):
                parsed = _parse_filehelper_notes_md(fpath)
                if parsed:
                    records.extend(parsed)
        except Exception as exc:
            warnings.append(f"failed to parse {fpath.name}: {exc}")

    return _append_normalized_records(cfg, "archive", records, warnings)


# ---------------------------------------------------------------------------
# Adapter 4: wxkit Live Read-Only Adapter (WeChat 4.x Linux/macOS/Windows)
# ---------------------------------------------------------------------------


def _run_wxkit(cfg: KnowMeConfig, args: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    """Execute a read-only wxkit subcommand. Never passes write/clean flags."""
    # Safety allowlist of read-only wxkit subcommands
    allowed_top = {"--version", "accounts", "status", "sessions", "messages", "contacts", "sns", "favorites", "articles", "stats"}
    if not args or args[0] not in allowed_top:
        raise ValueError(f"Refusing to run non-read-only wxkit subcommand: {args}")

    cmd = [cfg.wxkit_bin, *args]
    if cfg.wxid and args[0] not in ("--version", "accounts"):
        cmd.extend(["--wxid", cfg.wxid])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def inspect_wxkit_status(cfg: KnowMeConfig) -> dict[str, Any]:
    """Inspect wxkit availability, local WeChat accounts, and DB key status (read-only)."""
    wxkit_path = shutil.which(cfg.wxkit_bin)
    if not wxkit_path:
        return {"installed": False, "wxkit_bin": cfg.wxkit_bin, "ready": False}

    ver = _run_wxkit(cfg, ["--version"])
    acc = _run_wxkit(cfg, ["accounts", "--json"])
    st = _run_wxkit(cfg, ["status", "--json"])

    accounts_data: Any = []
    status_data: Any = {}
    try:
        accounts_data = json.loads(acc.stdout) if acc.returncode == 0 and acc.stdout.strip() else []
    except json.JSONDecodeError:
        accounts_data = []
    try:
        status_data = json.loads(st.stdout) if st.returncode == 0 and st.stdout.strip() else {}
    except json.JSONDecodeError:
        status_data = {}

    key_state = status_data.get("key_state", "unknown") if isinstance(status_data, dict) else "unknown"
    return {
        "installed": True,
        "wxkit_path": wxkit_path,
        "version": ver.stdout.strip(),
        "accounts_count": len(accounts_data) if isinstance(accounts_data, list) else 0,
        "key_state": key_state,
        "coverage": status_data.get("coverage", {}) if isinstance(status_data, dict) else {},
        "next_step": status_data.get("next_step", "") if isinstance(status_data, dict) else "",
        "ready": key_state in ("ready", "partial_missing_keys"),
    }


def ingest_wxkit(
    cfg: KnowMeConfig,
    *,
    since: str | None = None,
    max_sessions: int = 200,
) -> IngestResult:
    """Pull messages, moments, favorites, and official accounts via read-only `wxkit`."""
    status = inspect_wxkit_status(cfg)
    warnings: list[str] = []
    if not status["installed"]:
        raise RuntimeError(
            f"wxkit binary '{cfg.wxkit_bin}' not found in PATH. "
            "Install wxkit (https://github.com/liusheng22/wxkit) or use --source jsonl/archive."
        )
    if not status["ready"]:
        next_step = status.get("next_step") or "Run `wxkit keys sync` after exiting WeChat."
        raise RuntimeError(
            f"wxkit keys are not ready (key_state={status['key_state']}). {next_step}"
        )

    tmp_export_dir = cfg.vault_dir / "_wxkit_staging"
    ensure_private_dir(tmp_export_dir)
    records: list[NormalizedMessage] = []

    # 1. List sessions
    sess_proc = _run_wxkit(cfg, ["sessions", "list", "--limit", str(max_sessions), "--json"])
    sessions: list[dict[str, Any]] = []
    if sess_proc.returncode == 0 and sess_proc.stdout.strip():
        parsed = json.loads(sess_proc.stdout)
        if isinstance(parsed, list):
            sessions = parsed
        elif isinstance(parsed, dict):
            sessions = parsed.get("sessions") or parsed.get("items") or []
    else:
        warnings.append(f"wxkit sessions list failed: {sess_proc.stderr.strip()}")

    # 2. Incrementally export each session to staging JSONL
    excluded_set = {x.strip().lower() for x in cfg.excluded_chats if x.strip()}
    for sess in sessions:
        chat_id = str(sess.get("username") or sess.get("chat_username") or sess.get("id") or "")
        chat_name = str(sess.get("display_name") or sess.get("name") or chat_id)
        if not chat_id:
            continue
        if chat_id.lower() in excluded_set or chat_name.lower() in excluded_set:
            continue
        if not cfg.include_groups and "@chatroom" in chat_id:
            continue

        safe_stem = hashlib.sha256(chat_id.encode("utf-8")).hexdigest()[:16]
        out_jsonl = tmp_export_dir / f"chat_{safe_stem}.jsonl"
        args = [
            "messages",
            "export",
            "--chat",
            chat_id,
            "--format",
            "jsonl",
            "--out",
            str(out_jsonl),
            "--incremental",
            "--append",
            "--json",
        ]
        if since:
            args.extend(["--since", since])
        exp = _run_wxkit(cfg, args, timeout=180)
        if exp.returncode != 0:
            warnings.append(f"export skipped for {safe_stem}: {exp.stderr.strip()[:120]}")
            continue
        if out_jsonl.exists():
            for line in out_jsonl.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                content = str(obj.get("content", "")).strip()
                if not content:
                    continue
                ts, date_iso = _parse_timestamp(obj.get("create_time"))
                is_self = bool(obj.get("is_self") or obj.get("sender_role") == "self")
                sid = obj.get("server_id") or obj.get("local_id")
                rec_id = f"wxkit_msg:{chat_id}:{sid}" if sid else _stable_id("wxkit_msg", chat_id, str(ts), content[:120])
                records.append(
                    NormalizedMessage(
                        record_id=rec_id,
                        source="wxkit_msg",
                        chat_id=chat_id,
                        chat_name=chat_name,
                        is_group="@chatroom" in chat_id,
                        is_self=is_self,
                        sender_id=str(obj.get("sender_username") or ("@me" if is_self else chat_id)),
                        sender_name=str(obj.get("sender_name") or ("@me" if is_self else chat_name)),
                        timestamp=ts,
                        date_iso=date_iso,
                        msg_type=str(obj.get("msg_type", "text")),
                        content=content,
                    )
                )

    # 3. Optional Moments (SNS)
    if cfg.include_moments:
        sns_out = tmp_export_dir / "moments.jsonl"
        sns_proc = _run_wxkit(cfg, ["sns", "export", "--format", "jsonl", "--out", str(sns_out)])
        if sns_proc.returncode == 0 and sns_out.exists():
            for line in sns_out.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                content = str(obj.get("content") or obj.get("text") or "").strip()
                if not content:
                    continue
                ts, date_iso = _parse_timestamp(obj.get("create_time") or obj.get("timestamp"))
                feed_id = obj.get("feed_id") or obj.get("id")
                records.append(
                    NormalizedMessage(
                        record_id=f"wxkit_sns:{feed_id}" if feed_id else _stable_id("wxkit_sns", str(ts), content[:120]),
                        source="wxkit_sns",
                        chat_id="moments",
                        chat_name="朋友圈",
                        is_group=False,
                        is_self=bool(obj.get("is_self", False)),
                        sender_id=str(obj.get("username") or "sns_author"),
                        sender_name=str(obj.get("author") or "sns_author"),
                        timestamp=ts,
                        date_iso=date_iso,
                        msg_type="moment",
                        content=content,
                    )
                )

    # 4. Optional Favorites
    if cfg.include_favorites:
        fav_out = tmp_export_dir / "favorites.jsonl"
        fav_proc = _run_wxkit(cfg, ["favorites", "export", "--format", "jsonl", "--out", str(fav_out)])
        if fav_proc.returncode == 0 and fav_out.exists():
            for line in fav_out.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                title = str(obj.get("title") or "").strip()
                desc = str(obj.get("desc") or obj.get("content") or "").strip()
                content = f"{title}\n{desc}".strip()
                if not content:
                    continue
                ts, date_iso = _parse_timestamp(obj.get("update_time") or obj.get("create_time"))
                fav_id = obj.get("local_id") or obj.get("id")
                records.append(
                    NormalizedMessage(
                        record_id=f"wxkit_fav:{fav_id}" if fav_id else _stable_id("wxkit_fav", str(ts), content[:120]),
                        source="wxkit_fav",
                        chat_id="favorites",
                        chat_name="微信收藏",
                        is_group=False,
                        is_self=True,
                        sender_id="@me",
                        sender_name="@me",
                        timestamp=ts,
                        date_iso=date_iso,
                        msg_type="favorite",
                        content=content,
                    )
                )

    # 5. Optional Official Account subscriptions
    if cfg.include_articles:
        art_proc = _run_wxkit(cfg, ["articles", "accounts", "--json"])
        if art_proc.returncode == 0 and art_proc.stdout.strip():
            try:
                accounts = json.loads(art_proc.stdout)
                if isinstance(accounts, list):
                    for acct in accounts:
                        name = str(acct.get("name") or acct.get("account") or "").strip()
                        count = acct.get("count") or acct.get("articles") or 0
                        if name:
                            records.append(
                                NormalizedMessage(
                                    record_id=_stable_id("wxkit_mp", name),
                                    source="wxkit_article",
                                    chat_id="official_accounts",
                                    chat_name="公众号订阅",
                                    is_group=False,
                                    is_self=True,
                                    sender_id="@me",
                                    sender_name="@me",
                                    timestamp=int(datetime.now().timestamp()),
                                    date_iso=datetime.now().astimezone().isoformat(timespec="seconds"),
                                    msg_type="article",
                                    content=f"订阅公众号：{name}（本地推送 {count} 篇）",
                                )
                            )
            except json.JSONDecodeError:
                pass

    return _append_normalized_records(cfg, "wxkit", records, warnings)
