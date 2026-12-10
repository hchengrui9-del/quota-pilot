"""DeepSeek 适配器：有官方余额接口。"""

from __future__ import annotations

from typing import Any

from ..net import new_client
from .base import ProviderAdapter, Usage

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
BALANCE_URL = "https://api.deepseek.com/user/balance"

EXHAUSTED_MARKERS = (
    "Insufficient Balance",
    "insufficient_balance",
    "insufficient balance",
    "quota exceeded",
)


class DeepSeekAdapter(ProviderAdapter):
    name = "deepseek"
    base_url = DEFAULT_BASE_URL
    api_key_env = "DEEPSEEK_API_KEY"
    balance_url = BALANCE_URL
    exhausted_markers = EXHAUSTED_MARKERS

    def __init__(self, base_url: str | None = None, api_key: str | None = None, balance_url: str | None = None):
        super().__init__(base_url=base_url, api_key=api_key)
        if balance_url:
            self.balance_url = balance_url

    def parse_usage(self, payload: Any) -> Usage | None:
        usage = super().parse_usage(payload)
        if usage:
            return usage
        if isinstance(payload, dict):
            # DeepSeek 的 prompt_cache_hit_tokens 等字段不影响总额，总数以 total_tokens 为准
            raw = payload.get("usage")
            if isinstance(raw, dict) and raw.get("total_tokens") is not None:
                return Usage.from_dict(raw)
        return None

    def fetch_balance(self, client: Any = None) -> dict[str, Any]:
        key = self.api_key
        if not key:
            return {"provider": self.name, "supported": False, "reason": f"未设置 {self.api_key_env}"}
        owns_client = client is None
        client = client or new_client(timeout=10.0)
        try:
            resp = client.get(self.balance_url, headers={"Authorization": f"Bearer {key}"})
            if resp.status_code >= 400:
                return {
                    "provider": self.name,
                    "supported": True,
                    "ok": False,
                    "status_code": resp.status_code,
                    "error": "余额接口返回错误",
                }
            data = resp.json()
            return {
                "provider": self.name,
                "supported": True,
                "ok": True,
                "is_available": data.get("is_available"),
                "balance_infos": data.get("balance_infos", []),
            }
        finally:
            if owns_client:
                client.close()
