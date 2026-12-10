"""供应商适配器：usage 解析、耗尽判定、余额接口、路由。"""

from __future__ import annotations

import httpx
import pytest

from quota_pilot.providers import BailianAdapter, DeepSeekAdapter, get_adapter, route_provider


def test_bailian_parse_usage():
    adapter = BailianAdapter()
    usage = adapter.parse_usage({"usage": {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46}})
    assert usage is not None
    assert usage.total_tokens == 46
    assert usage.amount == 46


def test_bailian_parse_usage_from_output():
    adapter = BailianAdapter()
    usage = adapter.parse_usage({"output": {"usage": {"input_tokens": 5, "output_tokens": 7}}})
    assert usage is not None
    assert usage.total_tokens == 12


def test_parse_usage_missing():
    assert BailianAdapter().parse_usage({"choices": []}) is None
    assert DeepSeekAdapter().parse_usage(None) is None


def test_deepseek_parse_usage():
    adapter = DeepSeekAdapter()
    usage = adapter.parse_usage(
        {
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
                "prompt_cache_hit_tokens": 20,
            }
        }
    )
    assert usage.total_tokens == 150


def test_bailian_exhausted_detection():
    adapter = BailianAdapter()
    body = '{"error": {"code": "AllocationQuota.FreeTierOnly", "message": "free tier quota exhausted"}}'
    assert adapter.is_exhausted_error(400, body) is True
    assert adapter.is_exhausted_error(400, '{"error": {"code": "InvalidParameter"}}') is False
    # 2xx 即使文本里出现关键字也不算耗尽
    assert adapter.is_exhausted_error(200, body) is False


def test_deepseek_insufficient_balance_detection():
    adapter = DeepSeekAdapter()
    assert adapter.is_exhausted_error(402, '{"error": {"message": "Insufficient Balance"}}') is True
    assert adapter.is_exhausted_error(429, '{"error": {"message": "Rate limit"}}') is False


def test_bailian_fetch_balance_unsupported():
    out = BailianAdapter(api_key="sk-test").fetch_balance()
    assert out["supported"] is False


def test_deepseek_fetch_balance_mock():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "is_available": True,
                "balance_infos": [
                    {"currency": "CNY", "total_balance": "10.00", "granted_balance": "0.00", "topped_up_balance": "10.00"}
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        out = DeepSeekAdapter(api_key="sk-test-abcdef").fetch_balance(client=client)
    assert out["ok"] is True
    assert out["is_available"] is True
    assert seen["url"] == "https://api.deepseek.com/user/balance"
    assert seen["auth"] == "Bearer sk-test-abcdef"


def test_deepseek_fetch_balance_without_injected_client(monkeypatch):
    # 回归：fetch_balance() 不注入 client 时曾 NameError（new_client 未导入），
    # 而注入 client 的测试绕过了这条路径。monkeypatch 模块级 new_client 走默认路径。
    import quota_pilot.providers.deepseek as ds_mod

    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"is_available": True, "balance_infos": []})
    )
    monkeypatch.setattr(ds_mod, "new_client", lambda **kw: httpx.Client(transport=transport))
    out = DeepSeekAdapter(api_key="sk-test-abcdef").fetch_balance()
    assert out["ok"] is True
    assert out["is_available"] is True


def test_deepseek_fetch_balance_without_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    out = DeepSeekAdapter().fetch_balance()
    assert out["supported"] is False


def test_deepseek_fetch_balance_error_status():
    transport = httpx.MockTransport(lambda request: httpx.Response(401, json={"error": {"message": "bad key"}}))
    with httpx.Client(transport=transport) as client:
        out = DeepSeekAdapter(api_key="sk-test-abcdef").fetch_balance(client=client)
    assert out["ok"] is False
    assert out["status_code"] == 401


def test_route_provider_prefixes():
    assert route_provider("deepseek-chat") == "deepseek"
    assert route_provider("qwen-plus") == "bailian"
    assert route_provider("qwq-32b") == "bailian"
    assert route_provider("mystery-model") == "bailian"
    assert route_provider("mystery-model", default="deepseek") == "deepseek"


def test_route_provider_env_override(monkeypatch):
    monkeypatch.setenv("QUOTA_PILOT_ROUTE", "mycorp=deepseek")
    assert route_provider("mycorp-large") == "deepseek"


def test_get_adapter_unknown():
    with pytest.raises(KeyError):
        get_adapter("openai")
