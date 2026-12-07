"""本地 OpenAI 兼容用量代理：只绑 127.0.0.1，key 只从环境变量读。"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

from .ledger import Ledger
from .net import new_client
from .providers import get_adapter, route_provider

LOG = logging.getLogger("quota_pilot.proxy")

_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{6,}")
_SK_RE = re.compile(r"sk-[A-Za-z0-9_\-]{6,}")
_MODEL_FIELD = re.compile(rb'name="model"[^\r\n]*\r\n(?:[^\r\n]*\r\n)*?\r\n([^\r\n]{1,200})')


def _model_from_body(body: bytes, payload: dict[str, Any]) -> str:
    """JSON 请求直接读字段；multipart（ASR 上传）从表单里抠 model。"""
    model = str(payload.get("model") or "")
    if model:
        return model
    if body:
        found = _MODEL_FIELD.search(body)
        if found:
            return found.group(1).decode("utf-8", "replace").strip()
    return ""


def redact(text: str) -> str:
    """脱敏：任何进日志的字符串都要过一遍。"""
    if not text:
        return text
    text = _BEARER_RE.sub(r"\1***", text)
    return _SK_RE.sub("sk-***", text)


@dataclass
class ProxyConfig:
    port: int = 8787
    host: str = "127.0.0.1"
    db: str | Path | None = None
    default_provider: str = "bailian"
    upstream_overrides: dict[str, str] = field(default_factory=dict)
    timeout: float | None = None

    def __post_init__(self) -> None:
        if self.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("proxy 只能绑定 127.0.0.1（安全红线）")
        self.host = "127.0.0.1"


def _env_overrides() -> dict[str, str]:
    out: dict[str, str] = {}
    for provider in ("bailian", "deepseek"):
        value = os.environ.get(f"QUOTA_PILOT_UPSTREAM_{provider.upper()}")
        if value:
            out[provider] = value.rstrip("/")
    return out


def join_url(base: str, path: str) -> str:
    base = base.rstrip("/")
    if path.startswith("/v1/"):
        return base + path[3:]
    if path == "/v1":
        return base
    return base + path


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "quota-pilot/0.1"

    # ---------- 工具函数 ----------
    @property
    def config(self) -> ProxyConfig:
        return self.server.config  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        LOG.info(redact("%s - %s" % (self.address_string(), fmt % args)))

    def _read_body(self) -> bytes:
        transfer = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer:
            chunks = []
            while True:
                line = self.rfile.readline().strip()
                if not line:
                    break
                size = int(line.split(b";")[0], 16)
                if size == 0:
                    self.rfile.readline()
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
            return b"".join(chunks)
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def _upstream_headers(self, adapter: Any) -> dict[str, str]:
        skip = {"host", "content-length", "connection", "authorization", "accept-encoding", "transfer-encoding"}
        headers = {k: v for k, v in self.headers.items() if k.lower() not in skip}
        headers["Accept-Encoding"] = "identity"
        key = adapter.api_key
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _ledger(self) -> Ledger:
        led = Ledger(self.config.db)
        led.init_schema()
        return led

    def _record(
        self,
        provider: str,
        model: str,
        amount: float,
        meta: dict[str, Any],
        unit: str = "tokens",
        estimated: bool = False,
    ) -> None:
        try:
            self._ledger().add_usage(
                provider, model, amount, unit=unit, source="proxy", meta=meta, estimated=estimated
            )
        except Exception as exc:  # 记账失败不能让请求失败
            LOG.warning("record usage failed: %s", redact(str(exc)))

    def _mark_exhausted(self, provider: str, model: str, reason: str) -> None:
        try:
            self._ledger().mark_exhausted(provider, model, True, reason=reason)
            LOG.warning("model exhausted: %s/%s (%s)", provider, model, redact(reason))
        except Exception as exc:
            LOG.warning("mark exhausted failed: %s", redact(str(exc)))

    def _fail(self, status: int, message: str, provider: str = "", model: str = "", exhausted: bool = False) -> None:
        payload = json.dumps({"error": {"message": message, "type": "quota_pilot_error"}}, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        if provider:
            self.send_header("X-QuotaPilot-Provider", provider)
        if exhausted and model:
            self.send_header("X-QuotaPilot-Exhausted", model)
        self.end_headers()
        self.wfile.write(payload)

    # ---------- HTTP ----------
    def do_GET(self) -> None:  # noqa: N802
        self._forward(b"")

    def do_POST(self) -> None:  # noqa: N802
        self._forward(self._read_body())

    def do_DELETE(self) -> None:  # noqa: N802
        self._forward(b"")

    def _forward(self, body: bytes) -> None:
        payload: dict[str, Any] = {}
        if body:
            try:
                decoded = json.loads(body)
                if isinstance(decoded, dict):
                    payload = decoded
            except (ValueError, UnicodeDecodeError):
                payload = {}
        model = _model_from_body(body, payload)
        provider = route_provider(model, default=self.config.default_provider)
        base = self.config.upstream_overrides.get(provider)
        adapter = get_adapter(provider, base_url=base)
        url = join_url(adapter.base_url, self.path)
        headers = self._upstream_headers(adapter)
        stream = bool(payload.get("stream"))
        LOG.info(
            "forward %s %s -> %s/%s (%s)%s",
            self.command, self.path, provider, model or "-", url, " stream" if stream else "",
        )
        try:
            if stream:
                self._forward_stream(url, headers, body, provider, model, adapter)
            else:
                self._forward_once(url, headers, body, provider, model, adapter)
        except httpx.HTTPError as exc:
            LOG.warning("upstream error: %s", redact(str(exc)))
            self._fail(502, f"upstream error: {type(exc).__name__}", provider)

    def _forward_once(self, url: str, headers: dict[str, str], body: bytes, provider: str, model: str, adapter: Any) -> None:
        method = self.command
        with new_client(timeout=self.config.timeout) as client:
            resp = client.request(method, url, content=body or None, headers=headers)
        text = resp.text
        exhausted = adapter.is_exhausted_error(resp.status_code, text)
        if exhausted:
            self._mark_exhausted(provider, model, _error_code(text))
        usage = None
        if resp.status_code < 400:
            try:
                parsed = resp.json()
            except ValueError:
                parsed = None
            try:
                request_payload = json.loads(body) if body else {}
            except (ValueError, UnicodeDecodeError):
                request_payload = {}
            if not isinstance(request_payload, dict):
                request_payload = {}
            usage = adapter.parse_usage(parsed)
            amount = usage.amount if usage else 0
            unit = "tokens"
            estimated = False
            meta: dict[str, Any] = {"path": self.path, "status": resp.status_code}
            if usage:
                unit = usage.unit or "tokens"
                meta.update({"prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens})
            else:
                metered = adapter.meter(self.path, request_payload, parsed, body)
                if metered is not None:
                    amount = metered.amount
                    unit = metered.unit
                    estimated = metered.estimated
                    meta.update({"rule": metered.detail.get("rule"), "metered": True})
                else:
                    meta["usage_missing"] = True
                    LOG.warning(
                        "no usage and no metering rule: %s %s (%s)", provider, model or "-", self.path
                    )
            if model:
                self._record(provider, model, amount, meta, unit=unit, estimated=estimated)
        data = text.encode("utf-8")
        self.send_response(resp.status_code)
        for key, value in resp.headers.items():
            if key.lower() in ("content-length", "transfer-encoding", "connection", "content-encoding"):
                continue
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-QuotaPilot-Provider", provider)
        if exhausted and model:
            self.send_header("X-QuotaPilot-Exhausted", model)
        self.end_headers()
        self.wfile.write(data)

    def _forward_stream(self, url: str, headers: dict[str, str], body: bytes, provider: str, model: str, adapter: Any) -> None:
        with new_client(timeout=self.config.timeout) as client:
            with client.stream("POST", url, content=body, headers=headers) as resp:
                if resp.status_code >= 400:
                    raw = resp.read()
                    text = raw.decode("utf-8", "replace")
                    exhausted = adapter.is_exhausted_error(resp.status_code, text)
                    if exhausted:
                        self._mark_exhausted(provider, model, _error_code(text))
                    self.send_response(resp.status_code)
                    self.send_header("Content-Type", resp.headers.get("content-type", "application/json"))
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-QuotaPilot-Provider", provider)
                    if exhausted and model:
                        self.send_header("X-QuotaPilot-Exhausted", model)
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                self.send_response(resp.status_code)
                self.send_header("Content-Type", resp.headers.get("content-type", "text/event-stream"))
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-QuotaPilot-Provider", provider)
                self.send_header("Connection", "close")
                self.end_headers()

                buffer = ""
                usage = None
                for chunk in resp.iter_bytes():
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    buffer += chunk.decode("utf-8", "replace")
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        found = _usage_from_sse_line(line)
                        if found is not None:
                            usage = found
                found = _usage_from_sse_line(buffer)
                if found is not None:
                    usage = found

        if model:
            amount = 0
            unit = "tokens"
            estimated = False
            meta: dict[str, Any] = {"path": self.path, "stream": True}
            if usage:
                amount = int(usage.get("total_tokens") or 0)
                meta.update(
                    {
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": usage.get("completion_tokens"),
                    }
                )
            else:
                try:
                    request_payload = json.loads(body) if body else {}
                except (ValueError, UnicodeDecodeError):
                    request_payload = {}
                metered = adapter.meter(
                    self.path, request_payload if isinstance(request_payload, dict) else {}, None, body
                )
                if metered is not None:
                    amount = metered.amount
                    unit = metered.unit
                    estimated = metered.estimated
                    meta.update({"rule": metered.detail.get("rule"), "metered": True})
                else:
                    meta["usage_missing"] = True
                    LOG.warning(
                        "stream response without usage block and no metering rule: %s/%s", provider, model
                    )
            self._record(provider, model, amount, meta, unit=unit, estimated=estimated)


def _error_code(text: str) -> str:
    try:
        data = json.loads(text)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            parts = [str(err.get("code") or ""), str(err.get("type") or ""), str(err.get("message") or "")]
            joined = " ".join(p for p in parts if p).strip()
            return joined[:300]
    except (ValueError, AttributeError):
        pass
    return text[:300]


def _usage_from_sse_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("data:"):
        return None
    body = line[len("data:") :].strip()
    if not body or body == "[DONE]":
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    usage = data.get("usage") if isinstance(data, dict) else None
    if isinstance(usage, dict) and usage.get("total_tokens") is not None:
        return usage
    return None


def make_server(config: ProxyConfig) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((config.host, config.port), _Handler)
    httpd.daemon_threads = True
    httpd.config = config  # type: ignore[attr-defined]
    return httpd


def serve(config: ProxyConfig) -> None:
    if not config.upstream_overrides:
        config.upstream_overrides = _env_overrides()
    httpd = make_server(config)
    host, port = httpd.server_address[:2]
    LOG.info("quota-pilot proxy listening on http://%s:%s (db=%s)", host, port, Ledger(config.db).path)
    LOG.info("keys 只从 DASHSCOPE_API_KEY / DEEPSEEK_API_KEY 读取，且永不落盘")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        LOG.info("proxy stopped")
    finally:
        httpd.server_close()


def serve_in_thread(config: ProxyConfig) -> tuple[ThreadingHTTPServer, threading.Thread]:
    httpd = make_server(config)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread
