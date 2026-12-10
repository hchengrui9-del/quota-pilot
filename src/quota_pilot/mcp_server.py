"""MCP stdio server：quota_status / expiring_soon / recommend_model / record_usage。"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import __version__
from .ledger import Ledger
from .radar import days_left, radar_priority
from .recommend import recommend

INSTRUCTIONS = (
    "quota-pilot 管理你自己账号的百炼/DeepSeek 免费额度：查剩余、查到期、按任务推荐模型、记录用量。"
    "它不刷额度、不轮换账号，只做本地台账。"
)


def build_server(db_path: str | None = None, read_only: bool = False) -> MCPServer:
    ledger = Ledger(db_path)
    ledger.init_schema()
    server = MCPServer(name="quota-pilot", instructions=INSTRUCTIONS, version=__version__)

    @server.tool(description="查看所有模型的剩余免费额度、已用比例、到期日与状态（active/exhausted/expired）")
    def quota_status(provider: str | None = None) -> str:
        rows = [s.to_dict() for s in ledger.status()]
        if provider:
            rows = [r for r in rows if r["provider"] == provider]
        return json.dumps({"models": rows, "count": len(rows)}, ensure_ascii=False)

    @server.tool(description="列出 N 天内到期的额度及剩余量，默认 14 天")
    def expiring_soon(days: int = 14) -> str:
        rows = ledger.expiring(days=days)
        return json.dumps({"days": days, "items": rows, "count": len(rows)}, ensure_ascii=False)

    @server.tool(description="按任务类型推荐模型：chat/code/vision/embedding/tts/image，先烧最早到期的免费额度")
    def recommend_model(task: str = "chat") -> str:
        try:
            rec = recommend(ledger, task)
        except ValueError as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)
        return json.dumps(rec.to_dict(), ensure_ascii=False)

    @server.tool(description="列出免费额度雷达卡（即将到期优先；只读，数据来自人工录入）")
    def radar_list(limit: int = 20) -> str:
        rows = radar_priority(ledger.list_cards())
        cap = int(limit or 0)
        picked = rows[:cap] if cap > 0 else rows
        items = []
        for card in picked:
            item = dict(card)
            item["days_left"] = days_left(card)
            items.append(item)
        return json.dumps({"items": items, "count": len(items)}, ensure_ascii=False)

    if not read_only:

        @server.tool(description="记录一次用量到本地台账（单位 tokens/images/chars/seconds/requests）")
        def record_usage(provider: str, model: str, amount: float, unit: str = "tokens") -> str:
            try:
                event_id = ledger.add_usage(provider, model, amount, unit=unit, source="manual")
            except ValueError as exc:
                return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
            remaining = [s.to_dict() for s in ledger.status() if s.provider == provider and s.model == model]
            return json.dumps(
                {"ok": True, "event_id": event_id, "model": f"{provider}/{model}", "remaining": remaining},
                ensure_ascii=False,
            )

    return server


def run_mcp(db_path: str | None = None, read_only: bool = False) -> None:
    server = build_server(db_path=db_path, read_only=read_only)
    server.run(transport="stdio")
