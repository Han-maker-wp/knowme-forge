"""Tests for multi-source read-only ingestion adapters and incremental cursors."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from knowme.config import KnowMeConfig, save_config
from knowme.ingest import _run_wxkit, ingest_archive, ingest_jsonl, ingest_weclone_csv


def test_ingest_jsonl_incremental_deduplication(tmp_path: Path) -> None:
    cfg = KnowMeConfig(vault_dir=tmp_path / "vault", skill_dir=tmp_path / "skill")
    save_config(cfg)

    src = tmp_path / "chat.jsonl"
    src.write_text(
        json.dumps({"chat_id": "filehelper", "server_id": 101, "is_self": True, "create_time": 1760000000, "content": "第一条"}) + "\n",
        encoding="utf-8",
    )
    r1 = ingest_jsonl(cfg, src)
    assert r1.new_records == 1
    assert r1.skipped_duplicates == 0

    # Append one new message and re-ingest: first must be skipped as duplicate
    with src.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({"chat_id": "filehelper", "server_id": 102, "is_self": True, "create_time": 1760000500, "content": "第二条"}) + "\n"
        )
    r2 = ingest_jsonl(cfg, src)
    assert r2.new_records == 1
    assert r2.skipped_duplicates == 1
    assert r2.total_records_in_source == 2


def test_ingest_weclone_csv(tmp_path: Path) -> None:
    cfg = KnowMeConfig(vault_dir=tmp_path / "vault", skill_dir=tmp_path / "skill")
    save_config(cfg)

    csv_file = tmp_path / "friend.csv"
    csv_file.write_text(
        "type_name,is_sender,talker,msg,CreateTime\n"
        "文本,1,demo_friend,我周末一般写代码,2026-10-01 20:30:00\n"
        "文本,0,demo_friend,厉害呀,2026-10-01 20:31:00\n",
        encoding="utf-8",
    )
    res = ingest_weclone_csv(cfg, csv_file)
    assert res.new_records == 2
    assert res.total_records_in_source == 2


def test_ingest_markdown_and_json_archive(tmp_path: Path) -> None:
    cfg = KnowMeConfig(vault_dir=tmp_path / "vault", skill_dir=tmp_path / "skill")
    save_config(cfg)

    arch = tmp_path / "archive"
    arch.mkdir()
    (arch / "filehelper_notes_archive.md").write_text(
        "# 笔记\n\n## 2026-11\n\n"
        "- **`2026-11-05 21:15`**：研究本地隐私架构\n"
        "- **`2026-11-06 09:00`**：\n"
        "  > 多行笔记内容\n"
        "  > 第二行\n",
        encoding="utf-8",
    )
    (arch / "wechat_favorites.md").write_text(
        "# 收藏\n\n### `2026-10-12 18:00` 算法笔记合集\n- 摘要：动态规划专题\n",
        encoding="utf-8",
    )
    (arch / "filehelper_links.json").write_text(
        json.dumps([{"date": "2026-11-08 10:00", "title": "GitHub Repo", "url": "https://github.com/example/repo", "host": "github.com"}]),
        encoding="utf-8",
    )

    res = ingest_archive(cfg, arch)
    assert res.new_records == 4
    assert res.warnings == []


def test_wxkit_runner_blocks_non_readonly_commands(tmp_path: Path) -> None:
    cfg = KnowMeConfig(vault_dir=tmp_path / "vault", skill_dir=tmp_path / "skill")
    with pytest.raises(ValueError, match="non-read-only"):
        _run_wxkit(cfg, ["clean", "run", "--execute"])
    with pytest.raises(ValueError, match="non-read-only"):
        _run_wxkit(cfg, ["keys", "sync"])
