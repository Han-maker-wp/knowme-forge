"""Tests for multi-profile deterministic privacy scrubber."""

from __future__ import annotations

import json
from pathlib import Path

from knowme.config import KnowMeConfig, save_config
from knowme.ingest import ingest_jsonl
from knowme.scrub import is_valid_cn_id, is_valid_luhn, scrub_text, scrub_vault


def _make_luhn(prefix_without_check: str) -> str:
    for d in "0123456789":
        cand = prefix_without_check + d
        if is_valid_luhn(cand):
            return cand
    raise AssertionError("unreachable")


def test_luhn_and_cn_id_validators() -> None:
    # Standard synthetic test card numbers (Visa & UnionPay Luhn-valid)
    assert is_valid_luhn("4111111111111111")
    valid_unionpay = _make_luhn("622202123456789012")
    assert is_valid_luhn(valid_unionpay)
    assert not is_valid_luhn("0000000000000000")
    assert not is_valid_luhn("4111111111111112")
    assert not is_valid_luhn("123456")

    # Synthetic valid 18-digit Chinese ID checksum (11010519900101001X -> compute exact check)
    # 110105199001010011 -> check digit: sum mod 11
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    base = "11010519900101001"
    check = "10X98765432"[sum(int(base[i]) * weights[i] for i in range(17)) % 11]
    assert is_valid_cn_id(base + check)
    assert not is_valid_cn_id(base + ("0" if check != "0" else "1"))


def test_payment_only_profile_masks_payment_and_preserves_rest() -> None:
    sample = (
        "我的工行卡号 4111 1111 1111 1111，CVV: 842，支付密码：654321，"
        "微信支付单号 4200001928374655443322110099，"
        "文档链接 https://storage.example.org/doc?AccessKeyId=AK_DEMO&Signature=SIG_DEMO&id=42 ，"
        "联系邮箱 demo@example.org 手机 13800138000，平时喜欢写 Rust。"
    )
    cleaned, counts = scrub_text(sample, profile="payment-only")

    assert "4111" not in cleaned
    assert "842" not in cleaned
    assert "654321" not in cleaned
    assert "4200001928374655443322110099" not in cleaned
    assert "AK_DEMO" not in cleaned
    assert "SIG_DEMO" not in cleaned
    assert "[REDACTED_BANK_CARD]" in cleaned
    assert "[REDACTED_PAYMENT_SECRET]" in cleaned
    assert "[REDACTED_PAYMENT_ID]" in cleaned
    assert "storage.example.org/doc" in cleaned
    assert "id=42" in cleaned
    # Preserved in payment-only profile
    assert "demo@example.org" in cleaned
    assert "13800138000" in cleaned
    assert "Rust" in cleaned
    assert counts["bank_card"] >= 1
    assert counts["payment_secret"] >= 2
    assert counts["payment_order_id"] >= 1
    assert counts["url_secret_param"] == 2


def test_strict_profile_masks_all_pii() -> None:
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    base = "11010519900101001"
    check = "10X98765432"[sum(int(base[i]) * weights[i] for i in range(17)) % 11]
    fake_id = base + check

    valid_unionpay = _make_luhn("622202123456789012")
    dashed_card = f"{valid_unionpay[:4]}-{valid_unionpay[4:8]}-{valid_unionpay[8:12]}-{valid_unionpay[12:16]}-{valid_unionpay[16:]}"
    sample = (
        f"身份证 {fake_id}，验证码：987654，手机 13912345678，邮箱 test@example.org，"
        f"API Key sk-1234567890abcdef1234567890，银行卡 {dashed_card}。"
    )
    cleaned, counts = scrub_text(sample, profile="strict")
    assert fake_id not in cleaned
    assert "987654" not in cleaned
    assert "13912345678" not in cleaned
    assert "test@example.org" not in cleaned
    assert "sk-1234567890abcdef1234567890" not in cleaned
    assert "6222" not in cleaned
    assert counts["cn_id_card"] == 1
    assert counts["otp_code"] == 1
    assert counts["phone_number"] == 1
    assert counts["email"] == 1
    assert counts["api_token"] == 1
    assert counts["bank_card"] == 1


def test_scrub_vault_aliasing_and_exclusions(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    skill = tmp_path / "skill"
    cfg = KnowMeConfig(
        vault_dir=vault,
        skill_dir=skill,
        privacy_profile="strict",
        excluded_chats=["秘密群"],
    )
    save_config(cfg)

    inp = tmp_path / "in.jsonl"
    inp.write_text(
        "\n".join(
            [
                json.dumps({"chat_id": "wxid_friend_demo", "chat_name": "张三", "is_self": False, "sender_id": "wxid_friend_demo", "sender_name": "张三", "create_time": 1760000000, "content": "你好，我的邮箱 a@b.com"}),
                json.dumps({"chat_id": "room_secret@chatroom", "chat_name": "秘密群", "is_group": True, "is_self": True, "create_time": 1760000100, "content": "这条应被排除"}),
                json.dumps({"chat_id": "filehelper", "chat_name": "文件传输助手", "is_self": True, "create_time": 1760000200, "content": "写代码"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    ingest_jsonl(cfg, inp)
    summary = scrub_vault(cfg)

    assert summary.input_records == 3
    assert summary.excluded_records == 1
    assert summary.output_records == 2

    rows = [
        json.loads(line)
        for line in (cfg.scrubbed_dir / "messages.scrubbed.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert all("张三" not in r["sender_name"] for r in rows)
    assert all("wxid_friend_demo" not in r["chat_id"] for r in rows)
    assert any(r["chat_id"] == "filehelper" for r in rows)
    assert any("[REDACTED_EMAIL]" in r["content"] for r in rows)
