"""代理记账：mock 上游，绝不打真网络。"""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from quota_pilot.ledger import Ledger
from quota_pilot.proxy import ProxyConfig, join_url, redact


def _post(url: str, model: str = "qwen-plus", stream: bool = False, headers: dict | None = None):
    return httpx.post(
        url + "/v1/chat/completions",
        json={"model": model, "messages": [{"role": "user", "content": "hi"}], "stream": stream},
        headers=headers or {},
        timeout=15.0,
        trust_env=False,
    )


def test_proxy_records_usage(proxy):
    url, cfg = proxy
    resp = _post(url)
    assert resp.status_code == 200
    assert resp.json()["usage"]["total_tokens"] == 30
    assert resp.headers["x-quotapilot-provider"] == "bailian"
    led = Ledger(cfg.db)
    assert led.usage_total("bailian", "qwen-plus") == 30
    event = led.usage_events("bailian", "qwen-plus")[0]
    assert event["source"] == "proxy"
    assert json.loads(event["meta"])["prompt_tokens"] == 10


def test_proxy_stream_records_usage_from_sse(proxy, mock_upstream):
    url, cfg = proxy
    mock_upstream.mode = "stream"
    resp = _post(url, stream=True)
    assert resp.status_code == 200
    assert "[DONE]" in resp.text
    led = Ledger(cfg.db)
    assert led.usage_total("bailian", "qwen-plus") == 12
    meta = json.loads(led.usage_events("bailian", "qwen-plus")[0]["meta"])
    assert meta["stream"] is True


def test_proxy_stream_without_usage_records_zero(proxy, mock_upstream):
    url, cfg = proxy
    mock_upstream.mode = "no_usage"
    resp = _post(url, stream=True)
    assert resp.status_code == 200
    led = Ledger(cfg.db)
    events = led.usage_events("bailian", "qwen-plus")
    assert len(events) == 1
    assert events[0]["amount"] == 0
    assert json.loads(events[0]["meta"])["usage_missing"] is True


def test_proxy_nonstream_without_usage_records_zero(proxy, mock_upstream):
    url, cfg = proxy
    mock_upstream.mode = "no_usage"
    resp = _post(url)
    assert resp.status_code == 200
    led = Ledger(cfg.db)
    events = led.usage_events("bailian", "qwen-plus")
    assert events[0]["amount"] == 0
    assert json.loads(events[0]["meta"])["usage_missing"] is True


def test_proxy_marks_exhausted_and_sets_header(proxy, mock_upstream):
    url, cfg = proxy
    mock_upstream.mode = "exhausted"
    resp = _post(url)
    assert resp.status_code == 400
    assert resp.headers["x-quotapilot-exhausted"] == "qwen-plus"
    led = Ledger(cfg.db)
    assert led.is_exhausted("bailian", "qwen-plus") is True


def test_proxy_routes_deepseek_prefix(proxy):
    url, cfg = proxy
    resp = _post(url, model="deepseek-chat")
    assert resp.status_code == 200
    assert resp.headers["x-quotapilot-provider"] == "deepseek"
    led = Ledger(cfg.db)
    assert led.usage_total("deepseek", "deepseek-chat") == 30


def test_proxy_replaces_client_authorization_with_env_key(proxy, mock_upstream, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-envkey-123456")
    url, _cfg = proxy
    _post(url, headers={"Authorization": "Bearer client-side-secret-999"})
    sent = mock_upstream.requests[-1]["headers"]["authorization"]
    assert sent == "Bearer sk-test-envkey-123456"
    assert "client-side-secret-999" not in sent


def test_proxy_logs_do_not_leak_key(proxy, monkeypatch, caplog):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-verysecret-abcdef")
    url, _cfg = proxy
    with caplog.at_level(logging.INFO):
        _post(url)
    assert "sk-test-verysecret-abcdef" not in caplog.text


def test_proxy_config_refuses_non_loopback():
    with pytest.raises(ValueError):
        ProxyConfig(host="0.0.0.0")


def test_join_url_handles_v1_prefix():
    assert join_url("https://example.com/v1", "/v1/chat/completions") == "https://example.com/v1/chat/completions"
    assert join_url("https://example.com/v1/", "/v1/embeddings") == "https://example.com/v1/embeddings"


def test_redact_masks_secrets():
    text = "Authorization: Bearer sk-abcdef123456 done"
    assert "abcdef123456" not in redact(text)
    assert "***" in redact(text)


def test_proxy_forwards_embeddings_path(proxy, mock_upstream):
    url, _cfg = proxy
    resp = httpx.post(url + "/v1/embeddings", json={"model": "text-embedding-v4", "input": "hi"}, timeout=15.0, trust_env=False)
    assert resp.status_code == 200
    assert mock_upstream.requests[-1]["path"] == "/v1/embeddings"
