"""代理计量：上游不返回 usage 时，按请求/响应结构本地记账。"""

from __future__ import annotations

from io import BytesIO
import wave

import httpx

from quota_pilot.ledger import Ledger

AUTH = {"Authorization": "Bearer test-proxy-token"}


def _wav(seconds: float = 2.0, rate: int = 8000) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _events(cfg, model: str):
    return Ledger(cfg.db).usage_events("bailian", model)


def test_proxy_meters_tts_by_chars(proxy):
    url, cfg = proxy
    resp = httpx.post(
        url + "/v1/audio/speech",
        json={"model": "qwen-tts", "input": "<speak>你好世界</speak>"},
        headers=AUTH,
        timeout=15.0,
        trust_env=False,
    )
    assert resp.status_code == 200
    led = Ledger(cfg.db)
    assert led.usage_total("bailian", "qwen-tts") == 4
    event = _events(cfg, "qwen-tts")[0]
    assert event["unit"] == "chars"
    assert event["estimated"] == 0


def test_proxy_meters_images_by_response_count(proxy):
    url, cfg = proxy
    resp = httpx.post(
        url + "/v1/images/generations",
        json={"model": "wanx-v1", "prompt": "cat", "n": 4},
        headers=AUTH,
        timeout=15.0,
        trust_env=False,
    )
    assert resp.status_code == 200
    assert len(resp.json()["data"]) == 2
    led = Ledger(cfg.db)
    assert led.usage_total("bailian", "wanx-v1") == 2
    event = _events(cfg, "wanx-v1")[0]
    assert event["unit"] == "images"
    assert event["estimated"] == 0


def test_proxy_meters_asr_seconds_from_audio_body(proxy):
    url, cfg = proxy
    audio = _wav(2.0)
    resp = httpx.post(
        url + "/v1/audio/transcriptions",
        files={"file": ("a.wav", audio, "audio/wav")},
        data={"model": "paraformer-v2"},
        headers=AUTH,
        timeout=15.0,
        trust_env=False,
    )
    assert resp.status_code == 200
    led = Ledger(cfg.db)
    assert led.usage_total("bailian", "paraformer-v2") == 2
    event = _events(cfg, "paraformer-v2")[0]
    assert event["unit"] == "seconds"
    assert event["estimated"] == 1


def test_proxy_without_usage_and_without_rule_still_records_zero(proxy, mock_upstream):
    url, cfg = proxy
    mock_upstream.mode = "no_usage"
    resp = httpx.post(
        url + "/v1/chat/completions",
        json={"model": "qwen-plus", "messages": [{"role": "user", "content": "hi"}]},
        headers=AUTH,
        timeout=15.0,
        trust_env=False,
    )
    assert resp.status_code == 200
    led = Ledger(cfg.db)
    assert led.usage_total("bailian", "qwen-plus") == 0
    assert _events(cfg, "qwen-plus")[0]["estimated"] == 0