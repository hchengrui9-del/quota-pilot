"""供应商适配器注册表 + 按 model 名路由。"""

from __future__ import annotations

import os

from .base import ProviderAdapter, Usage
from .bailian import BailianAdapter
from .deepseek import DeepSeekAdapter

__all__ = ["ProviderAdapter", "Usage", "BailianAdapter", "DeepSeekAdapter", "get_adapter", "route_provider", "ADAPTERS"]

ADAPTERS: dict[str, type[ProviderAdapter]] = {
    "bailian": BailianAdapter,
    "deepseek": DeepSeekAdapter,
}

# 默认按前缀路由；可用 QUOTA_PILOT_ROUTE="ds=deepseek,deepseek=deepseek" 覆盖
DEFAULT_PREFIX_ROUTES = (
    ("deepseek", "deepseek"),
    ("ds-", "deepseek"),
    ("qwen", "bailian"),
    ("qwq", "bailian"),
    ("sambert", "bailian"),
    ("paraformer", "bailian"),
    ("wanx", "bailian"),
)


def _custom_routes() -> list[tuple[str, str]]:
    raw = os.environ.get("QUOTA_PILOT_ROUTE", "").strip()
    routes: list[tuple[str, str]] = []
    for chunk in raw.split(","):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        prefix, _, provider = chunk.partition("=")
        if provider.strip() in ADAPTERS:
            routes.append((prefix.strip().lower(), provider.strip()))
    return routes


def route_provider(model: str, default: str = "bailian") -> str:
    model = (model or "").strip().lower()
    for prefix, provider in _custom_routes():
        if model.startswith(prefix):
            return provider
    for prefix, provider in DEFAULT_PREFIX_ROUTES:
        if model.startswith(prefix):
            return provider
    return default


def get_adapter(name: str, base_url: str | None = None, api_key: str | None = None) -> ProviderAdapter:
    cls = ADAPTERS.get(name)
    if cls is None:
        raise KeyError(f"unknown provider: {name}")
    return cls(base_url=base_url, api_key=api_key)
