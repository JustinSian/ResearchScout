"""P0-5：请求 ID、结构化日志、/metrics。"""
from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient


def _client():
    from app.api import app

    return TestClient(app)


def test_request_id_echoed_and_metrics_rendered():
    with _client() as client:
        r = client.get("/health", headers={"X-Request-ID": "req-abc-123"})
        assert r.status_code == 200
        assert r.headers.get("X-Request-ID") == "req-abc-123"

        m = client.get("/metrics")
        assert m.status_code == 200
        body = m.text
        assert "researchscout_http_requests_total" in body
        assert 'path="/health"' in body
        assert 'status="200"' in body


def test_log_is_json_with_request_id_and_no_auth_header():
    from app import obs

    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    obs.logger.addHandler(handler)
    try:
        with _client() as client:
            client.get("/health", headers={"Authorization": "Bearer sk-SHOULD-NOT-APPEAR",
                                           "X-Request-ID": "req-log-1"})
    finally:
        obs.logger.removeHandler(handler)

    lines = [json.loads(r.getMessage()) for r in records if r.name == "researchscout"]
    assert lines, "no structured log emitted"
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
