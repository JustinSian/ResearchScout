"""P1-7 外送：审计条目后台 POST 到 webhook，失败降级不影响业务。"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Sink(BaseHTTPRequestHandler):
    received: list[dict] = []
    headers_seen: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        type(self).received.append(json.loads(body))
        type(self).headers_seen.append(dict(self.headers))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture()
def sink():
    _Sink.received = []
    _Sink.headers_seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1], _Sink
    server.shutdown()


@pytest.fixture()
def audit(tmp_path, monkeypatch):
    from app import audit as mod

    monkeypatch.setattr(mod, "AUDIT_PATH", tmp_path / "audit.ndjson")
    monkeypatch.setattr(mod, "_WORKER", None)
    monkeypatch.delenv("ST_AUDIT_HMAC_KEY", raising=False)
    # 清掉可能从其他测试残留的队列项
    while not mod._QUEUE.empty():
        mod._QUEUE.get_nowait()
        mod._QUEUE.task_done()
    return mod


def test_webhook_receives_entry(audit, sink, monkeypatch):
    port, captured = sink
    monkeypatch.setenv("ST_AUDIT_WEBHOOK", f"http://127.0.0.1:{port}/ingest")
    entry = audit.record("/model/config", actor="admin", status=200, request_id="r1")
    assert audit.flush(5)
    assert len(captured.received) == 1
    body = captured.received[0]
    assert body["seq"] == entry["seq"]
    assert body["hash"] == entry["hash"]
    assert captured.headers_seen[0].get("X-Audit-Seq") == str(entry["seq"])


def test_webhook_failure_is_counted_not_raised(audit, monkeypatch):
    from app import obs

    # 拿一个刚释放的端口，连接会被拒绝
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setenv("ST_AUDIT_WEBHOOK", f"http://127.0.0.1:{port}/ingest")
    before = sum(v for (n, _), v in obs._counters.items()
                 if n == "researchscout_audit_webhook_failures_total")
    entry = audit.record("/model/config", actor="admin", status=200)
    assert entry is not None
    assert audit.flush(5)
    after = sum(v for (n, _), v in obs._counters.items()
                if n == "researchscout_audit_webhook_failures_total")
    assert after == before + 1


def test_non_http_webhook_disabled(audit, monkeypatch):
    monkeypatch.setenv("ST_AUDIT_WEBHOOK", "file:///tmp/x")
    entry = audit.record("/model/config", actor="admin", status=200)
    assert entry is not None
    assert audit.flush(1)
    assert audit._webhook_url() == ""
