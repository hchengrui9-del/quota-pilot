"""统一的 httpx 客户端工厂。

默认 trust_env=False：本机若挂着 SOCKS/HTTP 代理环境变量，直连云端 API 会被劫持，
而 socksio 未安装时 httpx 会直接 ImportError。需要走系统代理时设 QUOTA_PILOT_TRUST_ENV=1。
"""

from __future__ import annotations

import os

import httpx


def trust_env_default() -> bool:
    return os.environ.get("QUOTA_PILOT_TRUST_ENV", "").strip() in ("1", "true", "yes")


def new_client(**kwargs) -> httpx.Client:
    kwargs.setdefault("trust_env", trust_env_default())
    return httpx.Client(**kwargs)
