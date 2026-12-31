"""Read-only QQ / QQNT ingestion adapters & local QQNT environment inspector.

Zero network imports. Zero database cracking or memory injection code.
Supports:
1. `inspect_qq_status`: Read-only detection of local Linux/macOS/Windows QQNT data dir.
2. `ingest_qq_chatlab`: ChatLab / QQNT_Export JSON & JSONL exports.
3. `ingest_qq_json`: qq-chat-exporter / QQ_history_export / qq-dump JSON & JSONL exports.
4. `ingest_qq_txt`: Classic QQ official TXT chat exports.
5. `ingest_qq_sqlite`: Already-decrypted QQNT SQLite (`nt_msg.db`, opened strictly `mode=ro`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Any

from knowme.config import KnowMeConfig
from knowme.ingest import IngestResult, _append_normalized_records, _parse_timestamp, _stable_id
from knowme.schema import NormalizedMessage

# ---------------------------------------------------------------------------
# Read-only QQNT local environment detector (NEVER reads encrypted DB bytes)
# ---------------------------------------------------------------------------


def inspect_qq_status() -> dict[str, Any]:
    """Check whether QQ / QQNT is installed locally (read-only metadata only)."""
    qq_bin = shutil.which("qq") or shutil.which("linuxqq")
    home = Path.home()
    candidates = [
        home / ".config" / "QQ",
        home / "Library" / "Containers" / "com.tencent.qq" / "Data" / "Library" / "Application Support" / "QQ",
        home / "Documents" / "Tencent Files",
    ]
    data_dir = next((p for p in candidates if p.is_dir()), None)

    account_dirs: list[Path] = []
    db_count = 0
    if data_dir:
        for child in sorted(data_dir.iterdir()):
            if child.is_dir() and (child.name.startswith("nt_qq_") or child.name.isdigit()):
                nt_db = child / "nt_db"
                if nt_db.is_dir():
                    account_dirs.append(child)
                    db_count += sum(1 for _ in nt_db.glob("*.db"))

    return {
        "installed": bool(qq_bin or data_dir),
        "qq_bin": qq_bin or "",
        "data_dir_detected": data_dir is not None,
        "accounts_count": len(account_dirs),
        "db_files_count": db_count,
        "supported_import_sources": ["qq-chatlab", "qq-json", "qq-txt", "qq-sqlite"],
        "recommended_exporters": [
            "QQNT_Export (chatlab_jsonl)",
            "qq-dump (decrypted sqlite / json)",
            "QQ_history_export (jsonl / csv)",
            "qq-chat-exporter (json)",
        ],
    }


# ---------------------------------------------------------------------------
# Adapter 1: ChatLab / QQNT_Export JSON & JSONL
# ---------------------------------------------------------------------------


def _normalize_qq_msg_dict(
    obj: dict[str, Any],
    *,
    source: str,
    fallback_chat_id: str,
    fallback_chat_name: str,
    fallback_is_group: bool,
    self_ids: set[str],
    member_names: dict[str, str],
    file_name: str,
) -> NormalizedMessage | None:
    content = str(
        obj.get("content")
        or obj.get("message")
        or obj.get("text")
        or obj.get("msg")
        or ""
    ).strip()
    if not content:
        # Handle structured element arrays (e.g., [{"type":"text","text":"..."}])
        elems = obj.get("elements") or obj.get("segments")
        if isinstance(elems, list):
            parts = []
            for el in elems:
                if isinstance(el, dict):
                    t = el.get("text") or el.get("content") or (el.get("data") or {}).get("text")
                    if t:
                        parts.append(str(t))
            content = "".join(parts).strip()
    if not content:
        return None

    ts, date_iso = _parse_timestamp(
        obj.get("timestamp")
        or obj.get("time")
        or obj.get("msgTime")
        or obj.get("create_time")
        or obj.get("date")
    )

    chat_id = str(
        obj.get("chat_id")
        or obj.get("chatId")
        or obj.get("peerUid")
        or obj.get("groupId")
        or obj.get("group_id")
        or fallback_chat_id
    )
    chat_name = str(
        obj.get("chat_name")
        or obj.get("chatName")
        or obj.get("groupName")
        or obj.get("peerName")
        or fallback_chat_name
        or chat_id
    )

    chat_type = str(obj.get("chatType") or obj.get("chat_type") or "").lower()
    is_group = bool(
        obj.get("is_group")
        or obj.get("isGroup")
        or chat_type in ("group", "2", "chatroom")
        or fallback_is_group
    )

    sender_raw = obj.get("sender")
    if isinstance(sender_raw, dict):
        sender_id = str(
            sender_raw.get("accountId")
            or sender_raw.get("uin")
            or sender_raw.get("uid")
            or sender_raw.get("id")
            or ""
        )
        sender_name = str(
            sender_raw.get("groupNickname")
            or sender_raw.get("remark")
            or sender_raw.get("nickname")
            or sender_raw.get("name")
            or sender_id
        )
    else:
        sender_id = str(
            obj.get("sender_id")
            or obj.get("senderUin")
            or obj.get("sender_uin")
            or obj.get("uin")
            or sender_raw
            or ""
        )
        sender_name = str(
            obj.get("sender_name")
            or obj.get("senderName")
            or obj.get("senderNick")
            or obj.get("nick")
            or member_names.get(sender_id)
            or sender_id
        )

    is_self = bool(
        obj.get("is_self")
        or obj.get("isSelf")
        or obj.get("is_sender") in (1, True, "1", "true")
        or str(obj.get("role", "")).lower() == "self"
        or (sender_id and sender_id in self_ids)
    )
    if is_self:
        sender_id = "@me"
        sender_name = "@me"

    msg_type = str(obj.get("msg_type") or obj.get("type") or "text").lower()
    if msg_type in ("0", "1", "plaintext"):
        msg_type = "text"

    mid = obj.get("id") or obj.get("msgId") or obj.get("msgSeq")
    rec_id = (
        f"{source}:{chat_id}:{mid}"
        if mid is not None and str(mid).strip()
        else _stable_id(source, chat_id, str(ts), sender_id, content[:120])
    )
    return NormalizedMessage(
        record_id=rec_id,
        source=source,
        chat_id=f"qq:{chat_id}" if not chat_id.startswith("qq:") else chat_id,
        chat_name=chat_name,
        is_group=is_group,
        is_self=is_self,
        sender_id=sender_id if is_self else (f"qq:{sender_id}" if sender_id and not sender_id.startswith("qq:") else sender_id),
        sender_name=sender_name,
        timestamp=ts,
        date_iso=date_iso,
        msg_type=msg_type,
        content=content,
        platform="qq",
        meta={"file": file_name},
    )


def ingest_qq_chatlab(cfg: KnowMeConfig, input_path: Path, *, self_uin: str = "") -> IngestResult:
    """Ingest ChatLab / QQNT_Export `.json` or `.jsonl` files."""
    files = (
        sorted(p for p in input_path.rglob("*") if p.is_file() and p.suffix.lower() in (".json", ".jsonl"))
        if input_path.is_dir()
        else [input_path]
    )
    records: list[NormalizedMessage] = []
    warnings: list[str] = []
    self_ids = {self_uin} if self_uin else set()

    for fpath in files:
        if not fpath.exists():
            warnings.append(f"missing file: {fpath}")
            continue
        raw_text = fpath.read_text(encoding="utf-8", errors="replace").strip()
        if not raw_text:
            continue

        member_names: dict[str, str] = {}
        fallback_chat_id = fpath.stem
        fallback_chat_name = fpath.stem
        fallback_is_group = False

        if fpath.suffix.lower() == ".jsonl":
            for idx, line in enumerate(raw_text.splitlines(), start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    warnings.append(f"{fpath.name}:{idx}: invalid json ({exc})")
                    continue
                # ChatLab JSONL header / member lines
                rec_type = str(obj.get("_type") or obj.get("recordType") or "").lower()
                if rec_type == "meta" or "chatlab" in obj:
                    meta_obj = obj.get("meta") if isinstance(obj.get("meta"), dict) else obj
                    fallback_chat_name = str(meta_obj.get("name") or meta_obj.get("chatName") or fallback_chat_name)
                    fallback_chat_id = str(meta_obj.get("platformId") or meta_obj.get("id") or fallback_chat_id)
                    fallback_is_group = str(meta_obj.get("type", "")).lower() == "group"
                    continue
                if rec_type == "member":
                    aid = str(obj.get("platformId") or obj.get("accountId") or obj.get("id") or "")
                    nm = str(obj.get("groupNickname") or obj.get("remark") or obj.get("accountName") or aid)
                    if aid:
                        member_names[aid] = nm
                    if obj.get("isSelf") or obj.get("is_self"):
                        self_ids.add(aid)
                    continue
                msg = _normalize_qq_msg_dict(
                    obj,
                    source="qq_chatlab",
                    fallback_chat_id=fallback_chat_id,
                    fallback_chat_name=fallback_chat_name,
                    fallback_is_group=fallback_is_group,
                    self_ids=self_ids,
                    member_names=member_names,
                    file_name=fpath.name,
                )
                if msg:
                    records.append(msg)
        else:
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                warnings.append(f"{fpath.name}: invalid json ({exc})")
                continue

            if isinstance(data, dict):
                meta_obj = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                fallback_chat_name = str(
                    meta_obj.get("name") or data.get("chatName") or data.get("name") or fallback_chat_name
                )
                fallback_chat_id = str(
                    meta_obj.get("platformId") or data.get("chatId") or data.get("id") or fallback_chat_id
                )
                fallback_is_group = (
                    str(meta_obj.get("type") or data.get("type") or "").lower() == "group"
                    or bool(data.get("isGroup"))
                )
                for m in data.get("members") or []:
                    if isinstance(m, dict):
                        aid = str(m.get("platformId") or m.get("accountId") or m.get("uin") or m.get("id") or "")
                        nm = str(m.get("groupNickname") or m.get("remark") or m.get("accountName") or m.get("nick") or aid)
                        if aid:
                            member_names[aid] = nm
                        if m.get("isSelf") or m.get("is_self"):
                            self_ids.add(aid)
                items = data.get("messages") or data.get("data") or []
            elif isinstance(data, list):
                items = data
            else:
                items = []

            for obj in items:
                if not isinstance(obj, dict):
                    continue
                msg = _normalize_qq_msg_dict(
                    obj,
                    source="qq_chatlab",
                    fallback_chat_id=fallback_chat_id,
                    fallback_chat_name=fallback_chat_name,
                    fallback_is_group=fallback_is_group,
                    self_ids=self_ids,
                    member_names=member_names,
                    file_name=fpath.name,
                )
                if msg:
                    records.append(msg)

    return _append_normalized_records(cfg, "qq_chatlab", records, warnings)


# ---------------------------------------------------------------------------
# Adapter 2: Generic QQ JSON / JSONL (qq-chat-exporter / QQ_history_export / qq-dump)
# ---------------------------------------------------------------------------


def ingest_qq_json(cfg: KnowMeConfig, input_path: Path, *, self_uin: str = "") -> IngestResult:
    """Ingest generic QQ exporter JSON/JSONL files."""
    res = ingest_qq_chatlab(cfg, input_path, self_uin=self_uin)
    return res


# ---------------------------------------------------------------------------
# Adapter 3: Classic QQ Official TXT Export
# ---------------------------------------------------------------------------

_QQ_TXT_HEADER_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}:\d{2})\s+(.+?)(?:\(([^()]+)\)|<([^<>]+)>)?\s*$"
)
_QQ_TXT_OBJECT_RE = re.compile(r"^消息对象[:：]\s*(.+)$")
_QQ_TXT_GROUP_RE = re.compile(r"^消息分组[:：]\s*(.+)$")


def ingest_qq_txt(
    cfg: KnowMeConfig,
    input_path: Path,
    *,
    self_names: list[str] | None = None,
) -> IngestResult:
    """Ingest classic QQ official `.txt` chat exports."""
    files = sorted(input_path.rglob("*.txt")) if input_path.is_dir() else [input_path]
    records: list[NormalizedMessage] = []
    warnings: list[str] = []
    self_set = {x.strip().lower() for x in (self_names or []) if x.strip()}

    for fpath in files:
        if not fpath.exists():
            warnings.append(f"missing txt file: {fpath}")
            continue

        chat_name = fpath.stem
        chat_group = ""
        cur_date = ""
        cur_sender = ""
        cur_sender_id = ""
        cur_lines: list[str] = []

        def _flush() -> None:
            nonlocal cur_date, cur_sender, cur_sender_id, cur_lines
            if not cur_date:
                return
            body = "\n".join(cur_lines).strip()
            if body:
                ts, date_iso = _parse_timestamp(cur_date)
                is_self = (
                    cur_sender.strip().lower() in self_set
                    or cur_sender_id.strip().lower() in self_set
                )
                is_group = "群" in chat_group or "讨论组" in chat_group
                cid = f"qq:{chat_name}"
                sid = "@me" if is_self else f"qq:{cur_sender_id or cur_sender}"
                records.append(
                    NormalizedMessage(
                        record_id=_stable_id("qq_txt", cid, str(ts), sid, body[:120]),
                        source="qq_txt",
                        chat_id=cid,
                        chat_name=chat_name,
                        is_group=is_group,
                        is_self=is_self,
                        sender_id=sid,
                        sender_name="@me" if is_self else cur_sender,
                        timestamp=ts,
                        date_iso=date_iso,
                        msg_type="text",
                        content=body,
                        platform="qq",
                        meta={"file": fpath.name, "qq_group_category": chat_group},
                    )
                )
            cur_date = ""
            cur_sender = ""
            cur_sender_id = ""
            cur_lines = []

        for line in fpath.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("========"):
                _flush()
                continue
            m_obj = _QQ_TXT_OBJECT_RE.match(stripped)
            if m_obj:
                _flush()
                chat_name = m_obj.group(1).strip()
                continue
            m_grp = _QQ_TXT_GROUP_RE.match(stripped)
            if m_grp:
                chat_group = m_grp.group(1).strip()
                continue
            m_hdr = _QQ_TXT_HEADER_RE.match(stripped)
            if m_hdr:
                _flush()
                cur_date = m_hdr.group(1)
                cur_sender = m_hdr.group(2).strip()
                cur_sender_id = (m_hdr.group(3) or m_hdr.group(4) or cur_sender).strip()
                continue
            if cur_date:
                cur_lines.append(line)
        _flush()

    return _append_normalized_records(cfg, "qq_txt", records, warnings)


# ---------------------------------------------------------------------------
# Adapter 4: Already-Decrypted QQNT SQLite (`nt_msg.db`, STRICT READ-ONLY)
# ---------------------------------------------------------------------------


def _assert_plaintext_sqlite(db_path: Path) -> None:
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite file not found: {db_path}")
    header = db_path.read_bytes()[:16]
    if header != b"SQLite format 3\x00":
        raise ValueError(
            f"'{db_path.name}' is NOT a plaintext SQLite 3 database (it appears encrypted or has QQNT's "
            "1024-byte header). KnowMe Forge does not crack QQ databases; please decrypt locally first "
            "using an audited open-source tool (e.g. qq-dump / QQNT_Export) and pass the plaintext DB or JSONL."
        )


def ingest_qq_sqlite(cfg: KnowMeConfig, db_path: Path, *, self_uin: str = "") -> IngestResult:
    """Ingest messages from an already-decrypted QQNT SQLite database (opened strictly read-only)."""
    _assert_plaintext_sqlite(db_path)
    records: list[NormalizedMessage] = []
    warnings: list[str] = []

    uri = f"file:{db_path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        # Standard decrypted schema variants (qq-dump / QQNT_Export / custom plaintext dumps)
        if "messages" in tables:
            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            for row in conn.execute("SELECT * FROM messages"):
                d = dict(row)
                content = str(d.get("content") or d.get("text") or d.get("msg") or "").strip()
                if not content:
                    continue
                chat_id = str(d.get("chat_id") or d.get("peer_uin") or d.get("group_code") or "qq_chat")
                chat_name = str(d.get("chat_name") or d.get("peer_name") or chat_id)
                sender_id = str(d.get("sender_uin") or d.get("sender_id") or chat_id)
                sender_name = str(d.get("sender_name") or sender_id)
                is_group = bool(d.get("is_group", False))
                is_self = bool(d.get("is_self") or (self_uin and sender_id == self_uin))
                ts, date_iso = _parse_timestamp(d.get("timestamp") or d.get("msg_time") or d.get("create_time"))
                mid = d.get("msg_id") or d.get("id")
                rec_id = f"qq_sqlite:{chat_id}:{mid}" if mid is not None else _stable_id("qq_sqlite", chat_id, str(ts), content[:120])
                records.append(
                    NormalizedMessage(
                        record_id=rec_id,
                        source="qq_sqlite",
                        chat_id=f"qq:{chat_id}",
                        chat_name=chat_name,
                        is_group=is_group,
                        is_self=is_self,
                        sender_id="@me" if is_self else f"qq:{sender_id}",
                        sender_name="@me" if is_self else sender_name,
                        timestamp=ts,
                        date_iso=date_iso,
                        msg_type=str(d.get("msg_type") or "text"),
                        content=content,
                        platform="qq",
                        meta={"file": db_path.name, "columns": len(cols)},
                    )
                )
        else:
            warnings.append(
                f"No standard 'messages' table found in {db_path.name} (found tables: {sorted(tables)[:8]}). "
                "Export to ChatLab JSONL via QQNT_Export or qq-dump for full protobuf decoding."
            )
    finally:
        conn.close()

    return _append_normalized_records(cfg, "qq_sqlite", records, warnings)
