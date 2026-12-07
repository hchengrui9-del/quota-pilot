"""本地计量：语音/图像接口不返回 usage 时，按请求特征算出计费单位。

口径（与百炼控制台一致）：
- TTS：按输入文本字符计费，SSML 标签不计数（先剥离 <...> 再取长度）。
- ASR：按音频秒计费，从请求体里的音频字节（wav/mp3）本地测算。
- 图像生成：按张计费，优先用响应的 data 数组长度，缺失时用请求的 n。
- 其余：走响应 usage 字段；没有就交给上层判为未知。

估算与精确的分界：能从请求/响应结构确定的算精确（estimated=False），
靠帧头/文件头推断的算估算（estimated=True），status 里分开显示。
"""

from __future__ import annotations

import base64
import json
import re
import wave
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

SSML_TAG = re.compile(r"<[^>]*>")
_ENTITY = re.compile(r"&(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);")


@dataclass
class MeteredUsage:
    """一次请求算出的计费量。unit 与台账 UNITS 对齐。"""

    amount: float
    unit: str
    estimated: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"amount": self.amount, "unit": self.unit, "estimated": self.estimated, **self.detail}


def strip_ssml(text: str) -> str:
    """去掉 SSML 标签，剩下的就是计费文本。"""
    return SSML_TAG.sub("", text or "")


def billable_chars(text: str) -> int:
    """按百炼口径：中文、英文、标点都算 1 个字符，SSML 标签不算。"""
    return len(strip_ssml(text))


def _id3_skip(data: bytes) -> int:
    if data[:3] == b"ID3" and len(data) >= 10:
        size = (data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F)
        return 10 + size
    return 0


_MP3_BR_V1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MP3_BR_V2_L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
_MP3_SR = {
    3: (44100, 48000, 32000),  # MPEG1
    2: (22050, 24000, 16000),  # MPEG2
    0: (11025, 12000, 8000),   # MPEG2.5
}


def mp3_duration(data: bytes) -> float | None:
    """按帧累加时长；遇到解析不了的数据就停下，已累加的部分仍可用。"""
    pos = _id3_skip(data)
    total = 0.0
    frames = 0
    n = len(data)
    while pos + 4 <= n:
        b0, b1, b2, b3 = data[pos], data[pos + 1], data[pos + 2], data[pos + 3]
        if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
            pos += 1
            continue
        version = (b1 >> 3) & 0x03       # 3=MPEG1, 2=MPEG2, 0=MPEG2.5, 1=reserved
        layer = (b1 >> 1) & 0x03         # 1=LayerIII
        if version == 1 or layer != 1:
            pos += 1
            continue
        br_index = (b2 >> 4) & 0x0F
        sr_index = (b2 >> 2) & 0x03
        padding = (b2 >> 1) & 0x01
        if br_index == 0 or br_index == 15 or sr_index == 3:
            pos += 1
            continue
        v1 = version == 3
        bitrate = (_MP3_BR_V1_L3 if v1 else _MP3_BR_V2_L3)[br_index] * 1000
        samplerate = _MP3_SR[version][sr_index]
        if not bitrate or not samplerate:
            pos += 1
            continue
        frame_len = (144 if v1 else 72) * bitrate // samplerate + padding
        if frame_len <= 4:
            pos += 1
            continue
        total += 1152.0 / samplerate if v1 else 576.0 / samplerate
        frames += 1
        pos += frame_len
    if frames == 0:
        return None
    return round(total, 3)


def wav_duration(data: bytes) -> float | None:
    try:
        with wave.open(BytesIO(data), "rb") as w:
            rate = w.getframerate()
            if not rate:
                return None
            return round(w.getnframes() / float(rate), 3)
    except (wave.Error, EOFError, ValueError):
        return None


def sniff_audio(body: bytes) -> tuple[str, bytes] | None:
    """从请求体（可能是 multipart 或裸字节）里抠出音频段。"""
    if not body:
        return None
    idx = body.find(b"RIFF")
    if idx >= 0 and body[idx + 8:idx + 12] == b"WAVE":
        return ("wav", body[idx:])
    id3 = body.find(b"ID3")
    if id3 >= 0:
        return ("mp3", body[id3:])
    ffb = body.find(b"\xff\xfb")
    if ffb < 0:
        ffb = body.find(b"\xff\xf3")
    if ffb >= 0:
        return ("mp3", body[ffb:])
    return None


def audio_duration(body: bytes) -> tuple[float | None, str]:
    found = sniff_audio(body)
    if not found:
        return (None, "unknown")
    kind, data = found
    if kind == "wav":
        return (wav_duration(data), "wav")
    return (mp3_duration(data), "mp3")


def _json_body(body: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(body) if body else {}
    except (ValueError, UnicodeDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _image_count(request_payload: dict[str, Any], response_payload: Any) -> tuple[int, bool]:
    data = response_payload.get("data") if isinstance(response_payload, dict) else None
    if isinstance(data, list) and data:
        return (len(data), False)
    try:
        n = int(request_payload.get("n") or 1)
    except (TypeError, ValueError):
        n = 1
    return (max(1, n), True)


def meter_request(
    path: str,
    request_payload: dict[str, Any],
    response_payload: Any,
    body: bytes = b"",
) -> MeteredUsage | None:
    """按 endpoint 分发计量规则；返回 None 表示交给响应 usage 字段。"""
    route = (path or "").split("?")[0].rstrip("/").lower()
    if route.endswith("/audio/speech"):
        text = request_payload.get("input") or ""
        if isinstance(text, list):
            text = "".join(str(part) for part in text)
        chars = billable_chars(str(text))
        return MeteredUsage(chars, "chars", estimated=False, detail={"rule": "tts-chars"})
    if route.endswith("/audio/transcriptions") or route.endswith("/audio/asr"):
        seconds, kind = audio_duration(body)
        if seconds is None and isinstance(request_payload.get("audio"), str):
            seconds, kind = audio_duration(base64.b64decode(request_payload["audio"] + "=="))
        if seconds is None:
            return None
        return MeteredUsage(seconds, "seconds", estimated=True, detail={"rule": "asr-seconds", "format": kind})
    if "multimodal-generation" in route or "vision" in route:
        images = 0
        for msg in request_payload.get("messages") or []:
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, list):
                images += sum(
                    1 for part in content if isinstance(part, dict) and str(part.get("type", "")).startswith("image")
                )
        if images:
            return MeteredUsage(images, "images", estimated=True, detail={"rule": "vision-images"})
        return None
    if "/images/generations" in route or route.endswith("/images/generations"):
        count, estimated = _image_count(request_payload, response_payload)
        return MeteredUsage(count, "images", estimated=estimated, detail={"rule": "image-count"})
    return None
