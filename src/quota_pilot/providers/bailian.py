"""阿里云百炼（DashScope OpenAI 兼容模式）适配器。"""

from __future__ import annotations

from typing import Any

from .base import ProviderAdapter, Usage

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

# 开启"用完即停"后，免费额度耗尽会返回 AllocationQuota.FreeTierOnly；
# 这里同时覆盖若干等价文案，避免只认一种字符串。
EXHAUSTED_MARKERS = (
    "AllocationQuota.FreeTierOnly",
    "FreeTierOnly",
    "AllocationQuota.FreeTierExhausted",
    "free tier quota",
    "free_tier_only",
    "free quota has been exhausted",
)


class BailianAdapter(ProviderAdapter):
    name = "bailian"
    base_url = DEFAULT_BASE_URL
    api_key_env = "DASHSCOPE_API_KEY"
    balance_url = None
    exhausted_markers = EXHAUSTED_MARKERS

    def __init__(self, base_url: str | None = None, api_key: str | None = None):
        super().__init__(base_url=base_url, api_key=api_key)

    def parse_usage(self, payload: Any) -> Usage | None:
        usage = super().parse_usage(payload)
        if usage:
            return usage
        # 部分多模态/语音接口把用量写在 output 或顶层的 usage_list 里
        if isinstance(payload, dict):
            if isinstance(payload.get("usage"), dict):
                return Usage.from_dict(payload["usage"])
            output = payload.get("output")
            if isinstance(output, dict) and isinstance(output.get("usage"), dict):
                return Usage.from_dict(output["usage"])
        return None

    def meter(self, path: str, request_payload: dict[str, Any], response_payload: Any, body: bytes = b"") -> Any:
        from ..metering import meter_request

        return meter_request(path, request_payload, response_payload, body)

    def fetch_balance(self, client: Any = None) -> dict[str, Any]:
        # 百炼没有可用的免费额度查询 API（只有控制台），这里如实返回。
        return {
            "provider": self.name,
            "supported": False,
            "reason": "百炼免费额度无查询 API，只能通过控制台或本工具台账查看",
        }
