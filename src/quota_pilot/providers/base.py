"""ProviderAdapter：把各家免费额度/余额/用量的差异收敛到四个方法。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    unit: str = "tokens"
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "Usage | None":
        if not isinstance(payload, dict):
            return None
        prompt = payload.get("prompt_tokens") or payload.get("input_tokens") or 0
        completion = payload.get("completion_tokens") or payload.get("output_tokens") or 0
        total = payload.get("total_tokens")
        if total is None:
            total = int(prompt or 0) + int(completion or 0)
        if not prompt and not completion and not total:
            return None
        return cls(
            prompt_tokens=int(prompt or 0),
            completion_tokens=int(completion or 0),
            total_tokens=int(total or 0),
            raw=payload,
        )

    @property
    def amount(self) -> int:
        return int(self.total_tokens or 0)


class ProviderAdapter:
    name: str = "base"
    base_url: str = ""
    api_key_env: str = ""
    balance_url: str | None = None
    exhausted_markers: tuple[str, ...] = ()

    def __init__(self, base_url: str | None = None, api_key: str | None = None):
        if base_url:
            self.base_url = base_url.rstrip("/")
        self._api_key = api_key

    # 凭据只从环境变量读，永不落盘。
    @property
    def api_key(self) -> str | None:
        if self._api_key:
            return self._api_key
        return os.environ.get(self.api_key_env) or None

    def auth_headers(self) -> dict[str, str]:
        key = self.api_key
        return {"Authorization": f"Bearer {key}"} if key else {}

    def parse_usage(self, payload: Any) -> Usage | None:
        """从响应 JSON（或已解出的 dict）里取 usage。"""
        if isinstance(payload, dict):
            return Usage.from_dict(payload.get("usage"))
        return None

    def meter(self, path: str, request_payload: dict[str, Any], response_payload: Any, body: bytes = b"") -> Any:
        """响应没有 usage 时按请求特征本地计量；返回 MeteredUsage 或 None（默认交给 usage 字段）。"""
        return None

    def is_exhausted_error(self, status_code: int, body_text: str = "", payload: Any = None) -> bool:
        if status_code < 400:
            return False
        haystack = body_text or ""
        if isinstance(payload, dict):
            haystack += " " + str(payload)
        return any(marker in haystack for marker in self.exhausted_markers)

    def fetch_balance(self, client: Any = None) -> dict[str, Any]:
        raise NotImplementedError
