"""免费额度雷达卡：字段校验、分组排序、过期标记、验证时间戳、export 往返。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from quota_pilot import radar
from quota_pilot.cli import app
from quota_pilot.ledger import Ledger, parse_iso, utcnow
from quota_pilot.mcp_server import build_server

runner = CliRunner()


def _card(**over):
    data = {
        "name": "示例卡",
        "category": "api_quota",
        "free_content": "1000 次/月",
        "claim_method": "注册",
        "region": "全球",
        "kyc": "无",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "claim_status": "未领",
        "verify_result": "待验证",
        "verified_at": "未知",
        "url": "https://example.com",
        "notes": "示例，领取前自行核实",
    }
    data.update(over)
    return data


def _tools(server):
    return {t.name: t for t in server._tool_manager.list_tools()}


def _count(db: Path) -> int:
    ledger = Ledger(db)
    ledger.init_schema()
    return len(ledger.list_cards())


def test_normalize_fills_unknown_defaults():
    card = radar.normalize({"name": "只有名字"})
    assert set(card) == set(radar.FIELD_KEYS)
    assert len(radar.FIELD_KEYS) == 12
    assert card["claim_status"] == "未领"
    assert card["verify_result"] == "待验证"
    assert card["expires_at"] == "未知"
    assert card["notes"] == "未知"


def test_normalize_rejects_missing_name():
    try:
        radar.normalize({"category": "api_quota"})
    except radar.RadarCardError as exc:
        assert "name" in str(exc)
    else:
        raise AssertionError("缺 name 必须报错")


def test_normalize_rejects_bad_enum():
    for field, bad in (("category", "白嫖"), ("claim_status", "领了"), ("verify_result", "也许")):
        try:
            radar.normalize(_card(**{field: bad}))
        except radar.RadarCardError as exc:
            assert field in str(exc)
        else:
            raise AssertionError("非法枚举必须报错：" + field)


def test_add_card_and_get_card(ledger: Ledger):
    card_id = ledger.add_card(_card(name="OpenRouter"))
    row = ledger.get_card(card_id)
    assert row is not None
    assert row["name"] == "OpenRouter"
    assert row["created_at"]
    assert row["id"] == card_id


def test_add_card_rejects_missing_name(ledger: Ledger):
    try:
        ledger.add_card({"category": "其他"})
    except ValueError as exc:
        assert "name" in str(exc)
    else:
        raise AssertionError("缺 name 必须报错")
    assert ledger.list_cards() == []


def test_add_card_rejects_bad_category(ledger: Ledger):
    try:
        ledger.add_card(_card(category="乱写"))
    except ValueError as exc:
        assert "category" in str(exc)
    else:
        raise AssertionError("非法 category 必须报错")


def test_cli_radar_add_gate(tmp_path: Path):
    db = tmp_path / "cli.db"
    path = tmp_path / "card.yaml"
    path.write_text(yaml.safe_dump(_card(name="门禁卡"), allow_unicode=True), encoding="utf-8")
    result = runner.invoke(app, ["radar", "add", "--from-file", str(path), "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "名称：门禁卡" in result.output
    assert "确认后加 --yes" in result.output
    assert _count(db) == 0


def test_cli_radar_add_yes(tmp_path: Path):
    db = tmp_path / "cli.db"
    path = tmp_path / "card.yaml"
    path.write_text(yaml.safe_dump(_card(name="入库卡"), allow_unicode=True), encoding="utf-8")
    result = runner.invoke(app, ["radar", "add", "--from-file", str(path), "--yes", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "已入库 1 张雷达卡" in result.output
    ledger = Ledger(db)
    cards = ledger.list_cards()
    assert len(cards) == 1
    assert cards[0]["name"] == "入库卡"


def test_cli_radar_add_rejects_missing_field(tmp_path: Path):
    db = tmp_path / "cli.db"
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"category": "api_quota"}, allow_unicode=True), encoding="utf-8")
    result = runner.invoke(app, ["radar", "add", "--from-file", str(path), "--yes", "--db", str(db)])
    assert result.exit_code != 0
    assert _count(db) == 0


def test_list_groups_and_order(ledger: Ledger):
    now = utcnow()
    soon = (now + dt.timedelta(days=3)).isoformat(timespec="seconds")
    later = (now + dt.timedelta(days=30)).isoformat(timespec="seconds")
    gone = (now - dt.timedelta(days=2)).isoformat(timespec="seconds")
    ledger.add_card(_card(name="还有30天", expires_at=later))
    ledger.add_card(_card(name="三天到期", expires_at=soon))
    ledger.add_card(_card(name="已经过期", expires_at=gone))

    cards = ledger.list_cards()
    groups = radar.group_cards(cards, as_of=now)
    assert list(groups) == ["即将到期（≤7 天）", "今日新上", "已过期"]
    assert [c["name"] for c in groups["即将到期（≤7 天）"]] == ["三天到期"]
    assert [c["name"] for c in groups["已过期"]] == ["已经过期"]
    assert [c["name"] for c in groups["今日新上"]] == ["还有30天"]
    ordered = [c["name"] for c in radar.sort_cards(cards, as_of=now)]
    assert ordered[0] == "已经过期"


def test_refresh_marks_expired(ledger: Ledger):
    now = utcnow()
    gone = (now - dt.timedelta(days=1)).isoformat(timespec="seconds")
    card_id = ledger.add_card(_card(name="过期卡", expires_at=gone))
    assert ledger.get_card(card_id)["claim_status"] == "未领"
    changed = radar.refresh_expired(ledger)
    assert changed == 1
    assert ledger.get_card(card_id)["claim_status"] == "已过期"
    assert len(ledger.list_cards()) == 1


def test_cli_radar_list_shows_three_groups(tmp_path: Path):
    db = tmp_path / "cli.db"
    ledger = Ledger(db)
    ledger.init_schema()
    now = utcnow()
    ledger.add_card(_card(name="快到期", expires_at=(now + dt.timedelta(days=2)).isoformat(timespec="seconds")))
    ledger.add_card(_card(name="过期了", expires_at=(now - dt.timedelta(days=3)).isoformat(timespec="seconds")))
    result = runner.invoke(app, ["radar", "list", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "即将到期（≤7 天）" in result.output
    assert "今日新上" in result.output
    assert "已过期" in result.output
    assert "快到期" in result.output


def test_verify_updates_timestamp(ledger: Ledger):
    card_id = ledger.add_card(_card(name="待验证卡"))
    before = ledger.get_card(card_id)
    assert before["verify_result"] == "待验证"
    stamp = utcnow() + dt.timedelta(hours=1)
    card = ledger.update_verify(card_id, "真能领", ts=stamp)
    assert card["verify_result"] == "真能领"
    assert parse_iso(card["verified_at"]) == parse_iso(stamp.isoformat(timespec="seconds"))
    assert card["verified_at"] != before["verified_at"]


def test_verify_rejects_bad_result(ledger: Ledger):
    card_id = ledger.add_card(_card(name="卡"))
    try:
        ledger.update_verify(card_id, "大概能领")
    except ValueError as exc:
        assert "verify_result" in str(exc)
    else:
        raise AssertionError("非法 verify_result 必须报错")


def test_export_roundtrip(ledger: Ledger, tmp_path: Path):
    now = utcnow()
    ledger.add_card(_card(name="B 卡", expires_at=(now + dt.timedelta(days=9)).isoformat(timespec="seconds")))
    ledger.add_card(_card(name="A 卡", expires_at=(now + dt.timedelta(days=1)).isoformat(timespec="seconds")))
    text = radar.export_yaml(ledger.list_cards())
    assert "token" not in text.lower()
    assert "api_key" not in text.lower()
    path = tmp_path / "export.yaml"
    path.write_text(text, encoding="utf-8")
    loaded = radar.load_cards_file(path)
    assert [card["name"] for card in loaded] == ["A 卡", "B 卡"]
    assert loaded[0] == radar.card_fields(ledger.list_cards()[0])

    fresh = Ledger(tmp_path / "fresh.db")
    fresh.init_schema()
    for card in loaded:
        fresh.add_card(card)
    assert [c["name"] for c in fresh.list_cards()] == ["A 卡", "B 卡"]


def test_claim_link_model_in_status(tmp_path: Path):
    db = tmp_path / "cli.db"
    ledger = Ledger(db)
    ledger.init_schema()
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at="2099-01-01")
    card_id = ledger.add_card(_card(name="百炼体验卡"))
    result = runner.invoke(
        app,
        ["radar", "claim", str(card_id), "--link-model", "bailian/qwen-plus", "--db", str(db)],
    )
    assert result.exit_code == 0, result.output
    assert ledger.get_card(card_id)["claim_status"] == "已领"
    assert ledger.get_card(card_id)["link_model"] == "bailian/qwen-plus"

    status = runner.invoke(app, ["status", "--db", str(db)])
    assert status.exit_code == 0, status.output
    assert "(雷达:百炼体验卡)" in status.output


def test_mcp_radar_list_orders_soon_first(tmp_path: Path):
    db = tmp_path / "mcp.db"
    ledger = Ledger(db)
    ledger.init_schema()
    now = utcnow()
    ledger.add_card(_card(name="很久以后", expires_at=(now + dt.timedelta(days=60)).isoformat(timespec="seconds")))
    ledger.add_card(_card(name="马上到期", expires_at=(now + dt.timedelta(days=1)).isoformat(timespec="seconds")))
    ledger.add_card(_card(name="已过期", expires_at=(now - dt.timedelta(days=5)).isoformat(timespec="seconds")))

    server = build_server(str(db), read_only=True)
    tools = _tools(server)
    assert "radar_list" in tools
    payload = json.loads(tools["radar_list"].fn(10))
    names = [item["name"] for item in payload["items"]]
    assert names == ["马上到期", "很久以后", "已过期"]
    assert payload["count"] == 3


def test_radar_priority_keeps_expired_last():
    cards = [
        {"name": "过期", "expires_at": "2020-01-01"},
        {"name": "未知", "expires_at": "未知"},
        {"name": "近", "expires_at": "2099-01-01"},
    ]
    assert [c["name"] for c in radar.radar_priority(cards)] == ["近", "过期", "未知"]


# ---- v0.3.1：狗粮修复（英文别名 / 一次性报错 / 未知键名） ----

def test_normalize_accepts_english_enum_aliases():
    card = radar.normalize({
        "name": "x", "category": "Cloud", "claim_status": "unclaimed",
        "verify_result": "partial",
    })
    assert card["category"] == "云算力"
    assert card["claim_status"] == "未领"
    assert card["verify_result"] == "待验证"


def test_normalize_accepts_field_key_aliases():
    card = radar.normalize({
        "title": "x", "region_limit": "全球", "card_required": "不需要",
        "link": "https://example.com",
    })
    assert card["name"] == "x"
    assert card["region"] == "全球"
    assert card["kyc"] == "不需要"
    assert card["url"] == "https://example.com"


def test_normalize_reports_all_errors_at_once():
    with pytest.raises(radar.RadarCardError) as excinfo:
        radar.normalize({
            "name": "x", "category": "学生权益", "claim_status": "maybe",
            "bogus_key": "1",
        })
    msg = str(excinfo.value)
    assert "category" in msg and "claim_status" in msg and "bogus_key" in msg


def test_ledger_add_card_canonicalizes_aliases(tmp_path):
    ledger = Ledger(tmp_path / "l.db")
    ledger.init_schema()
    cid = ledger.add_card({"name": "x", "category": "gpu", "claim_status": "claimed",
                           "verify_result": "ok"})
    card = ledger.get_card(cid)
    assert card["category"] == "云算力"
    assert card["claim_status"] == "已领"
    assert card["verify_result"] == "真能领"


def test_update_verify_accepts_alias(tmp_path):
    ledger = Ledger(tmp_path / "l.db")
    ledger.init_schema()
    cid = ledger.add_card({"name": "x"})
    card = ledger.update_verify(cid, "works")
    assert card["verify_result"] == "真能领"
