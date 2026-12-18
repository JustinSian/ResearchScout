"""极简 OpenAI 兼容客户端：只做一件事——把 prompt 换成 JSON / 跑工具调用。

为什么不用官方 SDK：
- 只要一个 `/chat/completions`，用 httpx 就够，少一个依赖；
- 需要把 token 用量和耗时一起返回（成本分析要用），SDK 反而绕。

配置（全部走环境变量，也支持项目根目录的 .env）。
**支持任何 OpenAI 兼容端点**（OpenAI / DeepSeek / Moonshot / 智谱 GLM / 通义 Qwen /
OpenRouter / vLLM / LM Studio / Ollama 等），用中性别名即可：

  LLM_API_KEY       必填；没有就 configured() 返回 False，调用方退回规则路径
  LLM_BASE_URL      默认 https://api.deepseek.com
  LLM_MODEL         默认 deepseek-flash
  LLM_PRICE_INPUT   美元/1M input tokens（默认 DeepSeek 峰值价 0.30）
  LLM_PRICE_OUTPUT  美元/1M output tokens（默认 1.20）
  LLM_JSON_MODE     json_object（默认）| text（供不支持 response_format 的提供商）

兼容旧名：DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL /
          DEEPSEEK_PRICE_INPUT / DEEPSEEK_PRICE_OUTPUT 仍然有效，作为回退。

**不要把 key 写进代码或提交**：.env 已在 .gitignore 里。
"""
from __future__ import annotations

import json
from functools import wraps
from contextvars import ContextVar
from contextlib import contextmanager
import os
import ssl
import time
from pathlib import Path

import httpx

from app import secrets_store
from app import pricing, usage

DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"

_ENV_LOADED = False


def load_env(path: str | Path | None = None) -> None:
    """加载 .env（KEY=VALUE，# 注释）。不覆盖已存在的环境变量。"""
    global _ENV_LOADED
    p = Path(path or os.environ.get("ST_ENV_FILE") or
             Path(__file__).resolve().parents[1] / ".env")
    if not p.exists():
        _ENV_LOADED = True
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v
    _ENV_LOADED = True


def _ensure_env() -> None:
    if not _ENV_LOADED and os.environ.get("ST_IGNORE_ENV") != "1":
        load_env()


# Replace the mapping in one assignment. Each request pins its own immutable view.
_runtime = {}
_view = ContextVar("llm_settings", default=None)


def settings():
    view = _view.get()
    return _runtime if view is None else view


@contextmanager
def use_settings(cfg=None):
    view = dict(settings() if cfg is None else cfg)
    token = _view.set(view)
    try:
        if "api_key" not in view:
            view["api_key"] = api_key()
        yield
    finally:
        _view.reset(token)


def env_base():
    _ensure_env()
    return (os.getenv("LLM_BASE_URL") or os.getenv("DEEPSEEK_BASE_URL") or DEFAULT_BASE).strip().rstrip("/")


def _pick(name: str, legacy: str | None, default: str) -> str:
    _ensure_env()
    return (os.environ.get(name) or (os.environ.get(legacy) if legacy else "") or default).strip()


def api_key() -> str:
    if os.getenv("ST_OFFLINE_DEMO") == "1":
        return ""
    _ensure_env()
    cfg = settings()
    if "api_key" in cfg:
        return cfg["api_key"]
    if cfg.get("key_slot"):
        return secrets_store.get(cfg["key_slot"])
    if base_url() != env_base():
        return ""
    return (os.getenv("LLM_API_KEY") or os.getenv("DEEPSEEK_API_KEY") or secrets_store.get() or "").strip()


def configured() -> bool:
    return bool(api_key())


def model() -> str:
    return settings().get("model") or _pick("LLM_MODEL", "DEEPSEEK_MODEL", DEFAULT_MODEL)


def base_url() -> str:
    return (settings().get("base_url") or env_base()).rstrip("/")



def _safe_base() -> str:
    """每次请求前复核出站地址（防 DNS rebinding / 配置被改）。"""
    from app import netguard

    return netguard.check_url(base_url())


def json_mode() -> str:
    _ensure_env()
    return (settings().get("json_mode") or os.environ.get("LLM_JSON_MODE") or "json_object").strip()


def price_input() -> float:
    _ensure_env()
    if settings().get("price_in") is not None:
        return float(settings()["price_in"])
    return pricing.price_in(model())


def price_output() -> float:
    _ensure_env()
    if settings().get("price_out") is not None:
        return float(settings()["price_out"])
    return pricing.price_out(model())


def cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    return round((prompt_tokens or 0) / 1e6 * price_input()
                 + (completion_tokens or 0) / 1e6 * price_output(), 8)

_meter = ContextVar("evaluation_budget", default=None)


def _metered(fn):
    @wraps(fn)
    def checked(*args, **kwargs):
        meter = _meter.get()
        if meter is not None:
            size = len(json.dumps([args, kwargs], ensure_ascii=False,default=str).encode()) + 384
            if meter["spent"] + cost_usd(size, 1200) > meter["limit"]:
                meter["exhausted"] = True
                return {"ok": False, "error": "评测预算不足", "cost_usd": 0}
        with use_settings():
            return fn(*args, **kwargs)
    return checked


def _record_usage(pt: int, ct: int) -> None:
    meter = _meter.get()
    if meter is not None:
        meter["spent"] += cost_usd(pt, ct)
    try:
        usage.record(model(), pt, ct, cost_usd(pt, ct))
    except Exception:
        pass



def _client(timeout):
    # On Windows load system roots alongside OpenSSL's configured CA paths.
    # Keep certificate and host checks enabled on every platform.
    return httpx.Client(timeout=timeout, follow_redirects=False,
                        verify=ssl.create_default_context() if os.name == "nt" else True)


@_metered
def chat_json(system: str, user: str, *, timeout: float = 40.0,
              retries: int = 2, temperature: float = 0.0) -> dict:
    """调用模型，要求返回 JSON 对象。

    成功：{"ok": True, "data": {...}, "usage": {...}, "cost_usd": .., "ms": ..}
    失败：{"ok": False, "error": "...", "ms": ..}（调用方负责退回规则路径）
    """
    if not configured():
        return {"ok": False, "error": "LLM_API_KEY 未配置", "ms": 0, "usage": {}}
    try:
        _safe_base()
    except Exception as exc:
        return {"ok": False, "error": f"base_url 不安全: {exc}", "ms": 0, "usage": {}}
    payload = {
        "model": model(),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": 800,
    }
    if json_mode() == "json_object":
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}
    last_err = ""
    t0 = time.perf_counter()
    for attempt in range(retries + 1):
        try:
            with _client(timeout) as client:
                r = client.post(f"{_safe_base()}/chat/completions", json=payload, headers=headers)
            if r.status_code in (401, 403):
                return {"ok": False, "error": f"鉴权失败 {r.status_code}",
                        "ms": round((time.perf_counter() - t0) * 1000, 1), "usage": {},
                        "fatal": True}
            if r.status_code == 429 or r.status_code >= 500:
                last_err = f"HTTP {r.status_code}"
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
            body = r.json()
            text = (body.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            usage = body.get("usage") or {}
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            _record_usage(pt, ct)
            try:
                data = json.loads(_strip_fence(text))
            except Exception as exc:
                return {"ok": False, "error": f"返回不是合法 JSON: {exc}",
                        "ms": round((time.perf_counter() - t0) * 1000, 1),
                        "usage": usage, "raw": text[:300]}
            return {"ok": True, "data": data,
                    "usage": {"prompt_tokens": pt, "completion_tokens": ct},
                    "cost_usd": cost_usd(pt, ct),
                    "ms": round((time.perf_counter() - t0) * 1000, 1)}
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    return {"ok": False, "error": last_err or "未知错误",
            "ms": round((time.perf_counter() - t0) * 1000, 1), "usage": {}}


def _strip_fence(text: str) -> str:
    """模型偶尔裹 ```json ... ```，剥掉再解析。"""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


@_metered
def chat_with_tools(messages: list[dict], tools: list[dict], *, timeout: float = 60.0,
                    retries: int = 1, temperature: float = 0.0) -> dict:
    """带工具的一轮对话（function calling）。

    返回：{"ok":True,"message":{...},"usage":{...},"cost_usd":..,"ms":..}
    message 里可能有 tool_calls，交由调用方执行后把结果塞回 messages。
    """
    if not configured():
        return {"ok": False, "error": "LLM_API_KEY 未配置", "ms": 0, "usage": {}}
    payload = {"model": model(), "messages": messages, "temperature": temperature,
               "tools": tools, "tool_choice": "auto", "max_tokens": 1200}
    # 允许模型一轮返回多个工具调用（profile+research_area+works 同时发），
    # 把 3 次串行 LLM 往返压成 1 次。个别提供商不认这个参数，400 时自动回退。
    if os.environ.get("ST_PARALLEL_TOOLS", "1") != "0":
        payload["parallel_tool_calls"] = True  # 允许模型在一次响应里提出多个工具调用
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}
    last_err = ""
    t0 = time.perf_counter()
    for attempt in range(retries + 1):
        try:
            with _client(timeout) as client:
                url = f"{_safe_base()}/chat/completions"
                r = client.post(url, json=payload, headers=headers)
                if r.status_code == 400 and "parallel_tool_calls" in payload:
                    payload.pop("parallel_tool_calls")
                    left = timeout - (time.perf_counter() - t0)
                    if left <= 0:
                        return {"ok":False, "error":"模型请求超时"}
                    r = client.post(url, json=payload, headers=headers, timeout=left)
            if r.status_code in (401, 403):
                return {"ok": False, "error": f"鉴权失败 {r.status_code}", "fatal": True,
                        "ms": round((time.perf_counter() - t0) * 1000, 1), "usage": {}}
            if r.status_code == 429 or r.status_code >= 500:
                last_err = f"HTTP {r.status_code}"
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
            body = r.json()
            msg = (body.get("choices") or [{}])[0].get("message") or {}
            usage = body.get("usage") or {}
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            _record_usage(pt, ct)
            return {"ok": True, "message": msg,
                    "usage": {"prompt_tokens": pt, "completion_tokens": ct},
                    "cost_usd": cost_usd(pt, ct),
                    "ms": round((time.perf_counter() - t0) * 1000, 1)}
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    return {"ok": False, "error": last_err or "未知错误",
            "ms": round((time.perf_counter() - t0) * 1000, 1), "usage": {}}

# 普通文本生成
@_metered
def chat_text(messages: list[dict], *, timeout: float = 60.0) -> dict:
    """不带工具的一轮对话：用于"强制收尾作答"。"""
    if not configured():
        return {"ok": False, "error": "LLM_API_KEY 未配置", "ms": 0, "usage": {}}
    payload = {"model": model(), "messages": messages, "temperature": 0.0,
               "max_tokens": 1000}
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}
    t0 = time.perf_counter()
    try:
        with _client(timeout) as client:
            r = client.post(f"{_safe_base()}/chat/completions", json=payload, headers=headers)
        r.raise_for_status()
        body = r.json()
        msg = (body.get("choices") or [{}])[0].get("message") or {}
        usage = body.get("usage") or {}
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        _record_usage(pt, ct)
        return {"ok": True, "text": (msg.get("content") or "").strip(),
                "usage": {"prompt_tokens": pt, "completion_tokens": ct},
                "cost_usd": cost_usd(pt, ct),
                "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "ms": round((time.perf_counter() - t0) * 1000, 1), "usage": {}}

# 让文本逐段显示
def chat_stream(messages: list[dict], *, timeout: float = 120.0,
                on_delta=None, max_tokens: int = 1200) -> dict:
    """流式的一轮对话：逐 token 回调 on_delta，返回结构与 chat_text 一致。

    为什么需要：非流式时用户要等整段算完（p50 7–8 秒）才看到第一个字；
    流式后首 token 通常 1 秒内到达，感知延迟大幅下降。

    - on_delta(piece) 抛异常不影响主流程（前端断开时不该拖垮后端）；
    - 任何异常都退回 chat_text，保证"至少能出答案"。
    """
    if not configured():
        return {"ok": False, "error": "LLM_API_KEY 未配置", "ms": 0, "usage": {}}
    payload = {"model": model(), "messages": messages, "temperature": 0.0,
               "max_tokens": max_tokens, "stream": True}
    # 有的提供商不支持 stream_options，失败会自动退回非流式
    payload["stream_options"] = {"include_usage": True}
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}
    t0 = time.perf_counter()
    parts: list[str] = []
    pt = ct = 0
    try:
        with _client(timeout) as client:
            with client.stream("POST", f"{_safe_base()}/chat/completions",
                               json=payload, headers=headers) as r:
                if r.status_code >= 400:
                    r.read()
                    raise RuntimeError(f"HTTP {r.status_code}")
                for line in r.iter_lines():
                    if not line:
                        continue
                    if line.startswith("data:"):
                        data = line[5:].strip()
                    elif line.startswith("{"):
                        data = line.strip()
                    else:
                        continue
                    if data == "[DONE]":
                        break
                    try:
                        ev = json.loads(data)
                    except Exception:
                        continue
                    u = ev.get("usage") or {}
                    if u:
                        pt = int(u.get("prompt_tokens") or 0) or pt
                        ct = int(u.get("completion_tokens") or 0) or ct
                    choice = (ev.get("choices") or [{}])[0] or {}
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        parts.append(piece)
                        if on_delta:
                            try:
                                on_delta(piece)
                            except Exception:
                                pass
        text = "".join(parts).strip()
        _record_usage(pt, ct)
        return {"ok": True, "text": text,
                "usage": {"prompt_tokens": pt, "completion_tokens": ct},
                "cost_usd": cost_usd(pt, ct),
                "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as exc:
        fb = chat_text(messages, timeout=timeout) # 流式失败后改用普通请求
        if fb.get("ok"):
            fb["stream_fallback"] = True
            fb["stream_error"] = f"{type(exc).__name__}: {exc}"
            return fb
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "ms": round((time.perf_counter() - t0) * 1000, 1), "usage": {}}
