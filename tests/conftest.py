"""测试夹具：临时台账 + 本地 mock 上游（绝不打真网络）。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from quota_pilot.ledger import Ledger, utcnow
import datetime as dt

USAGE = {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}


@pytest.fixture()
def ledger(tmp_path: Path) -> Ledger:
    led = Ledger(tmp_path / "ledger.db")
    led.init_schema()
    return led


@pytest.fixture()
def now() -> dt.datetime:
    return utcnow()


@pytest.fixture()
def days_from_now(now):
    def _inner(days: int) -> dt.datetime:
        return now + dt.timedelta(days=days)

    return _inner


class MockUpstream:
    """可切换行为的假上游：ok / no_usage / stream / exhausted。"""

    def __init__(self) -> None:
        self.mode = "ok"
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # 静音
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    body = {}
                outer.requests.append(
                    {"path": self.path, "body": body, "headers": {k.lower(): v for k, v in self.headers.items()}}
                )
                if outer.mode == "exhausted":
                    payload = json.dumps(
                        {
                            "error": {
                                "code": "AllocationQuota.FreeTierOnly",
                                "message": "The free tier quota of this model has been exhausted.",
                                "type": "invalid_request_error",
                            }
                        }
                    ).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if "/audio/speech" in self.path:
                    data = b"ID3" + b"\x00" * 20
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if "/images/generations" in self.path:
                    payload = json.dumps(
                        {"created": 1, "data": [{"url": "https://mock/1.png"}, {"url": "https://mock/2.png"}]}
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if "/audio/transcriptions" in self.path:
                    payload = json.dumps({"text": "你好", "task": "transcription"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if outer.mode == "stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for chunk in (
                        {"id": "c1", "choices": [{"delta": {"content": "he"}}]},
                        {"id": "c1", "choices": [{"delta": {"content": "llo"}}]},
                        {
                            "id": "c1",
                            "choices": [],
                            "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
                        },
                    ):
                        self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return
                payload = {
                    "id": "c1",
                    "object": "chat.completion",
                    "model": body.get("model", "qwen-plus"),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}}],
                }
                if outer.mode == "ok":
                    payload["usage"] = dict(USAGE)
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def mock_upstream():
    server = MockUpstream()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture()
def proxy(mock_upstream, tmp_path):
    from quota_pilot.proxy import ProxyConfig, make_server

    cfg = ProxyConfig(
        port=0,
        db=tmp_path / "proxy-ledger.db",
        upstream_overrides={"bailian": mock_upstream.base, "deepseek": mock_upstream.base},
        token="test-proxy-token",
    )
    httpd = make_server(cfg)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield url, cfg
    finally:
        httpd.shutdown()
        httpd.server_close()
