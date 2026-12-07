"""本地计量：SSML 剥离、音频时长、图像张数、endpoint 分发。"""

from __future__ import annotations

from io import BytesIO
import wave

import pytest

from quota_pilot.metering import (
    audio_duration,
    billable_chars,
    meter_request,
    mp3_duration,
    sniff_audio,
    strip_ssml,
    wav_duration,
)


def _wav(seconds: float, rate: int = 8000) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _mp3_frames(count: int) -> bytes:
    """MPEG1 LayerIII 128kbps 44.1kHz：帧头 0xFFFB9064，帧长 417 字节。"""
    header = b"\xff\xfb\x90\x64"
    frame_len = 144 * 128000 // 44100
    return b"".join(header + b"\x00" * (frame_len - 4) for _ in range(count))


def test_strip_ssml_counts_only_spoken_text():
    assert strip_ssml("<speak>你好<break time='1s'/>世界</speak>") == "你好世界"
    assert billable_chars("<speak>你好，世界</speak>") == 5
    assert billable_chars("") == 0


def test_wav_duration_reads_header():
    assert wav_duration(_wav(1.5)) == 1.5
    assert wav_duration(b"not a wav") is None


def test_mp3_duration_accumulates_frames():
    assert mp3_duration(_mp3_frames(10)) == pytest.approx(0.261, abs=0.003)
    assert mp3_duration(b"\x00\x01\x02\x03") is None


def test_sniff_audio_finds_wav_inside_multipart():
    body = b'--X\r\nContent-Disposition: form-data; name="file"\r\n\r\n' + _wav(2.0) + b"\r\n--X--\r\n"
    kind, data = sniff_audio(body)
    assert kind == "wav"
    assert data.startswith(b"RIFF")
    assert sniff_audio(b"") is None


def test_meter_tts_by_chars_not_ssml():
    m = meter_request("/v1/audio/speech", {"input": "<speak>你好世界</speak>"}, None)
    assert (m.amount, m.unit, m.estimated) == (4, "chars", False)


def test_meter_tts_accepts_input_list():
    m = meter_request("/v1/audio/speech", {"input": ["ab", "cd"]}, None)
    assert m.amount == 4


def test_meter_images_prefers_response_data():
    m = meter_request("/v1/images/generations", {"n": 4}, {"data": [{}, {}]})
    assert (m.amount, m.unit, m.estimated) == (2, "images", False)


def test_meter_images_falls_back_to_request_n_and_marks_estimated():
    m = meter_request("/v1/images/generations", {"n": 3}, {})
    assert (m.amount, m.estimated) == (3, True)


def test_meter_asr_seconds_from_request_body():
    body = b'--X\r\nContent-Disposition: form-data; name="file"\r\n\r\n' + _wav(2.0) + b"\r\n--X--\r\n"
    m = meter_request("/v1/audio/transcriptions", {"model": "paraformer"}, {"text": "hi"}, body)
    assert (m.amount, m.unit, m.estimated) == (2.0, "seconds", True)
    assert m.detail["format"] == "wav"


def test_meter_vision_counts_image_parts():
    payload = {
        "messages": [
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "a"}}]},
            {"role": "user", "content": [{"type": "text", "text": "描述"}, {"type": "image_url"}]},
        ]
    }
    m = meter_request("/v1/multimodal-generation/generation", payload, {"output": {}})
    assert (m.amount, m.estimated) == (2, True)


def test_meter_unknown_route_defers_to_usage():
    assert meter_request("/v1/chat/completions", {}, {}) is None


def test_audio_duration_unknown_bytes():
    assert audio_duration(b"hello") == (None, "unknown")