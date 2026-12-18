"""可观测性（P0-5）：请求 ID、结构化日志、/metrics。

不引入第三方依赖；日志走 stdlib logging（stderr），指标是进程内计数器，
重启归零。多进程部署需换成 Prometheus client + pushgateway/多进程模式。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from contextvars import ContextVar

_request_id: ContextVar[str] = ContextVar("request_id", default="-")
_lock = threading.Lock()
_counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
_latency_sum = 0.0
_latency_count = 0

logger = logging.getLogger("researchscout")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def new_request_id(value: str | None = None) -> str:
    rid = (value or "").strip()[:128] or uuid.uuid4().hex
    _request_id.set(rid)
    return rid


def current_request_id() -> str:
    return _request_id.get()


def log(event: str, **fields) -> None:
    payload = {"ts": round(time.time(), 3), "event": event,
               "request_id": current_request_id()}
    payload.update(fields)
    logger.info(json.dumps(payload, ensure_ascii=False, default=str))


def inc(name: str, labels: dict[str, str] | None = None, value: float = 1.0) -> None:
    key = (name, tuple(sorted((labels or {}).items())))
    with _lock:
        _counters[key] = _counters.get(key, 0.0) + value


def observe_latency(ms: float) -> None:
    global _latency_sum, _latency_count
    with _lock:
        _latency_sum += float(ms)
        _latency_count += 1


def record_chat(result: dict) -> None:
    """在 /chat 统一入口调用，避免每个端点各记一份。"""
    labels = {
        "engine": str(result.get("engine") or "unknown"),
        "refused": "true" if result.get("kb_refused") or result.get("refused") else "false",
        "degraded": "true" if result.get("degraded") else "false",
    }
    inc("researchscout_chat_requests_total", labels)
    if result.get("elapsed_ms") is not None:
        observe_latency(float(result["elapsed_ms"]))
    if result.get("cost_usd"):
        inc("researchscout_llm_cost_usd_total", None, float(result["cost_usd"]))


def render() -> str:
    with _lock:
        counters = dict(_counters)
        lsum, lcount = _latency_sum, _latency_count
    lines = [
        "# HELP researchscout_http_requests_total HTTP requests by path and status.",
        "# TYPE researchscout_http_requests_total counter",
    ]
    for (name, labels), value in counters.items():
        if name != "researchscout_http_requests_total":
            continue
        label_text = ",".join(f'{k}="{v}"' for k, v in labels)
        lines.append(f"{name}{{{label_text}}} {value:g}")
    lines += [
        "# HELP researchscout_chat_requests_total Chat requests by engine/refused/degraded.",
        "# TYPE researchscout_chat_requests_total counter",
    ]
    for (name, labels), value in counters.items():
        if name != "researchscout_chat_requests_total":
            continue
        label_text = ",".join(f'{k}="{v}"' for k, v in labels)
        lines.append(f"{name}{{{label_text}}} {value:g}")
    cost = sum(v for (n, _), v in counters.items() if n == "researchscout_llm_cost_usd_total")
    lines += [
        "# HELP researchscout_llm_cost_usd_total Cumulative LLM cost in USD.",
        "# TYPE researchscout_llm_cost_usd_total counter",
        f"researchscout_llm_cost_usd_total {cost:g}",
        "# HELP researchscout_chat_latency_ms Chat latency summary.",
        "# TYPE researchscout_chat_latency_ms summary",
        f"researchscout_chat_latency_ms_sum {lsum:g}",
        f"researchscout_chat_latency_ms_count {lcount:g}",
    ]
    for name in ("researchscout_audit_webhook_sent_total",
                 "researchscout_audit_webhook_failures_total",
                 "researchscout_audit_webhook_dropped_total"):
        total = sum(v for (n, _), v in counters.items() if n == name)
        lines += [f"# TYPE {name} counter", f"{name} {total:g}"]
    return "\n".join(lines) + "\n"


async def middleware(request, call_next):
    rid = new_request_id(request.headers.get("X-Request-ID"))
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = rid
        return response
    finally:
        ms = round((time.perf_counter() - started) * 1000, 1)
        from app import tenant

        # Use route templates for dynamic paths, keeping public probe labels even before routing.
        fallback = request.url.path if request.url.path in {"/health", "/ready", "/status", "/"} else "other"
        route = getattr(getattr(request, "scope", {}).get("route"), "path", fallback)
        inc("researchscout_http_requests_total", {"path": route, "status": str(status)})
        log("http_request", method=request.method, path=route,
            status=status, ms=ms, tenant=tenant.get_current())
