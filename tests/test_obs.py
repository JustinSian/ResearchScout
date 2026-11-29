"""P0-5：请求 ID、结构化日志、/metrics（不依赖 TestClient，兼容 CI 的旧 starlette）。"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace


class FakeRequest:
    def __init__(self, path="/health", rid=None, headers=None):
        hdrs = {"X-Request-ID": rid} if rid else {}
        hdrs.update(headers or {})
        self.headers = hdrs
        self.url = SimpleNamespace(path=path)
        self.method = "GET"


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code
        self.headers: dict[str, str] = {}


def _call(req, status=200):
    from app import obs

    async def call_next(_request):
        return FakeResponse(status)

    return asyncio.run(obs.middleware(req, call_next))


def test_request_id_echoed():
    resp = _call(FakeRequest(rid="req-abc-123"))
    assert resp.headers.get("X-Request-ID") == "req-abc-123"


def test_request_id_generated_when_absent():
    resp = _call(FakeRequest())
    assert resp.headers.get("X-Request-ID")


def test_metrics_endpoint_is_read_open_and_renders():
    from app import api

    assert "/metrics" in api._READ_OPEN
    body = api.metrics().body
    text = body.decode() if isinstance(body, bytes) else body
    assert "researchscout_http_requests_total" in text
    assert "researchscout_chat_requests_total" in text


def test_log_is_json_with_request_id_and_no_auth_header():
    from app import obs

    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    obs.logger.addHandler(handler)
    try:
        _call(FakeRequest(rid="req-log-1",
                          headers={"Authorization": "Bearer sk-SHOULD-NOT-APPEAR"}))
    finally:
        obs.logger.removeHandler(handler)

    lines = [json.loads(r.getMessage()) for r in records if r.name == "researchscout"]
    entry = [x for x in lines if x.get("path") == "/health"][-1]
    assert entry["request_id"] == "req-log-1"
    blob = json.dumps(lines, ensure_ascii=False)
    assert "sk-SHOULD-NOT-APPEAR" not in blob
    assert "Authorization" not in blob


def test_chat_metrics_labels_and_cost():
    from app import obs

    obs.record_chat({"engine": "classic", "kb_refused": False,
                     "elapsed_ms": 12.5, "cost_usd": 0.002})
    text = obs.render()
    assert 'researchscout_chat_requests_total{degraded="false",engine="classic",refused="false"}' in text
    assert "researchscout_chat_latency_ms_count" in text
    assert "researchscout_llm_cost_usd_total 0.002" in text
