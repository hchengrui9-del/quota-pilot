"""耗尽探测：对配置内模型发最小请求。默认不跑，用户显式调用才发。"""

from __future__ import annotations

from typing import Any, Iterable

import httpx

from .ledger import Ledger
from .net import new_client
from .providers import get_adapter, route_provider

CHAT_TASKS = ("chat", "code", "vision")


def probe_models(
    ledger: Ledger,
    models: Iterable[str] | None = None,
    timeout: float = 15.0,
    dry_run: bool = False,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    want = {m for m in (models or [])}
    results: list[dict[str, Any]] = []
    owns = client is None
    http = client or new_client(timeout=timeout)
    try:
        for status in ledger.status():
            if want and status.model not in want:
                continue
            if status.tasks and not set(status.tasks) & set(CHAT_TASKS):
                continue
            adapter = get_adapter(status.provider)
            item: dict[str, Any] = {
                "provider": status.provider,
                "model": status.model,
                "state_before": status.state,
            }
            if dry_run:
                item["action"] = "skipped(dry-run)"
                results.append(item)
                continue
            if not adapter.api_key:
                item["action"] = "skipped(no key)"
                results.append(item)
                continue
            body = {
                "model": status.model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
                "stream": False,
            }
            url = adapter.base_url.rstrip("/") + "/chat/completions"
            try:
                resp = http.post(url, json=body, headers=adapter.auth_headers())
            except httpx.HTTPError as exc:
                item["action"] = f"error({type(exc).__name__})"
                results.append(item)
                continue
            text = resp.text
            exhausted = adapter.is_exhausted_error(resp.status_code, text)
            item["status_code"] = resp.status_code
            if exhausted:
                ledger.mark_exhausted(status.provider, status.model, True, reason=text[:200])
                item["action"] = "marked exhausted"
                item["state_after"] = "exhausted"
            elif resp.status_code < 400:
                usage = adapter.parse_usage(resp.json() if resp.content else None)
                if usage:
                    ledger.add_usage(
                        status.provider,
                        status.model,
                        usage.amount,
                        source="probe",
                        meta={"probe": True},
                    )
                ledger.mark_probed(status.provider, status.model)
                item["action"] = "alive"
                item["state_after"] = "ok"
                if status.state == "exhausted":
                    item["action"] = "alive(+drift)"
                    item["drift_hint"] = "台账显示耗尽但探测存活，建议 reconcile"
            else:
                item["action"] = f"http {resp.status_code}"
            results.append(item)
    finally:
        if owns:
            http.close()
    return results
