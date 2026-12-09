"""MCP server：工具注册、read-only 开关、记账落库。"""

from __future__ import annotations

import json
from pathlib import Path

from quota_pilot.mcp_server import build_server


def _tools(server):
    return {t.name: t for t in server._tool_manager.list_tools()}


def test_mcp_registers_five_tools(tmp_path: Path):
    server = build_server(str(tmp_path / "mcp.db"))
    assert set(_tools(server)) == {
        "quota_status",
        "expiring_soon",
        "recommend_model",
        "record_usage",
        "radar_list",
    }


def test_mcp_read_only_drops_record_usage(tmp_path: Path):
    server = build_server(str(tmp_path / "mcp.db"), read_only=True)
    assert "record_usage" not in _tools(server)
    assert "quota_status" in _tools(server)
    assert "radar_list" in _tools(server)


def test_mcp_record_usage_writes_ledger(tmp_path: Path):
    db = tmp_path / "mcp.db"
    server = build_server(str(db))
    fn = _tools(server)["record_usage"].fn
    out = json.loads(fn("bailian", "qwen-plus", 42.0, "tokens"))
    assert out["ok"] is True
    from quota_pilot.ledger import Ledger

    assert Ledger(db).usage_total("bailian", "qwen-plus") == 42


def test_mcp_quota_status_payload(tmp_path: Path):
    from quota_pilot.ledger import Ledger

    db = tmp_path / "mcp.db"
    Ledger(db).init_schema()
    Ledger(db).add_grant("bailian", "qwen-plus", 1000, expires_at="2099-01-01")
    server = build_server(str(db))
    fn = _tools(server)["quota_status"].fn
    payload = json.loads(fn(None))
    assert payload["count"] == 1
    assert payload["models"][0]["model"] == "qwen-plus"


def test_mcp_expiring_and_recommend(tmp_path: Path):
    from quota_pilot.ledger import Ledger

    db = tmp_path / "mcp.db"
    led = Ledger(db)
    led.init_schema()
    led.set_tasks("bailian", "qwen-plus", ["chat"])
    led.add_grant("bailian", "qwen-plus", 1000, expires_at="2099-01-01")
    server = build_server(str(db))
    tools = _tools(server)
    expiring = json.loads(tools["expiring_soon"].fn(14))
    assert expiring["days"] == 14
    rec = json.loads(tools["recommend_model"].fn("chat"))
    assert rec["model"] == "qwen-plus"
