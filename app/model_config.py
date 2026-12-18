"""运行时模型配置：让用户不重启、不改 .env 就能换模型。

存放位置：`data/model_config.json`（不包含 api_key；密钥在 `data/secrets.json`，
见 `app/secrets_store.py`）。
优先级：**配置文件 > 环境变量 > 内置默认**；密钥例外，环境变量 > secrets 文件。
安全：`status()` 永远不返回明文 key；配置文件里也不再出现 key。

⚠️ 本机明文密钥（secrets.json / .env）与生产密钥管理不是同一安全级；
   多租户或公网部署请改用密钥管理服务。
"""
from __future__ import annotations

import json
import math
import threading
import secrets
import os
from pathlib import Path

from app import secrets_store

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(os.getenv("ST_MODEL_DIR") or ROOT / "data") / "model_config.json"
_WRITE = threading.RLock()

FIELDS = ("base_url", "model", "api_key", "json_mode", "price_in", "price_out")
ENV_MAP = {
    "api_key": "LLM_API_KEY",
    "base_url": "LLM_BASE_URL",
    "model": "LLM_MODEL",
    "json_mode": "LLM_JSON_MODE",
    "price_in": "LLM_PRICE_INPUT",
    "price_out": "LLM_PRICE_OUTPUT",
}


def load() -> dict:
    """读配置；若旧文件里还有明文 api_key，迁移到 secrets 文件并从配置中移除。"""
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    if raw.get("api_key"):
        # 一次性迁移：绝不把 key 留在 model_config.json 里。
        try:
            secrets_store.set(secrets_store.KEY, str(raw.pop("api_key")))
            CONFIG_PATH.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                os.chmod(CONFIG_PATH, 0o600)
            except Exception:
                pass
        except Exception:
            raw.pop("api_key", None)
    cfg = {k: raw[k] for k in FIELDS if k != "api_key" and raw.get(k) not in (None, "")}
    if str(raw.get("key_slot", "")).startswith("endpoint_"):
        cfg["key_slot"] = raw["key_slot"]
    return cfg


def validate(patch: dict) -> tuple[bool, str]:
    """校验非空字段；空字符串表示"清除该字段"，不参与校验。"""
    if set(patch) - set(FIELDS):
        return False, "模型配置包含未知字段"
    for k,v in patch.items():
        if not isinstance(v,(str,float,int,type(None))) or len(str(v)) > (4096 if k=="api_key" else 500):
            return False, "模型配置格式不正确"
        if any(ord(c)<32 for c in str(v)):
            return False, "模型配置包含控制字符"
    base = str(patch.get("base_url") or "").strip()
    if base:
        if not base.startswith(("http://", "https://")):
            return False, "base_url 必须以 http:// 或 https:// 开头"
        try:
            from app import netguard

            netguard.check_url(base)
        except Exception as exc:
            return False, f"base_url 不安全：{exc}"
    mode = str(patch.get("json_mode") or "").strip()
    if mode and mode not in ("json_object", "text"):
        return False, "json_mode 只能是 json_object 或 text"
    for k in ("price_in", "price_out"):
        if patch.get(k) not in (None, ""):
            try:
                if not math.isfinite(float(patch[k])) or float(patch[k]) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                return False, f"{k} 必须是非负数字"
    return True, ""


def _merge(patch):
    from app import llm
    ok,why = validate(patch)
    if not ok:
        raise ValueError(why)
    cfg = load()
    before = (cfg.get("base_url") or llm.env_base()).rstrip("/")
    for key,value in patch.items():
        if key == "api_key":
            continue
        value = str(value).strip() if value is not None else ""
        if value:
            cfg[key] = value
        else:
            cfg.pop(key,None)
    endpoint = (cfg.get("base_url") or llm.env_base()).rstrip("/")
    if before != endpoint:
        cfg.pop("key_slot", None)
        if endpoint != llm.env_base() and llm.configured() and not str(patch.get("api_key") or "").strip():
            raise ValueError("切换模型服务地址时请提供对应的密钥")
    return cfg


def save(patch: dict) -> dict:
    """Publish a config only after writing the new, independently addressed credential."""
    with _WRITE:
        cfg = _merge(patch)
        if "api_key" in patch:
            key = str(patch.get("api_key") or "").strip()
            cfg.pop("key_slot", None)
            if key and cfg.get("base_url"):
                cfg["key_slot"] = "endpoint_" + secrets.token_hex(12)
                secrets_store.set(cfg["key_slot"], key)
            elif key:
                secrets_store.set(secrets_store.KEY, key)
            else:
                secrets_store.delete(secrets_store.KEY)
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2), encoding="utf-8")
        os.chmod(tmp,0o600)
        os.replace(tmp,CONFIG_PATH)
        return cfg


def activate(patch=None):
    from app import llm
    with _WRITE:
        cfg = save(patch) if patch is not None else load()
        llm._runtime = dict(cfg)


def apply(cfg: dict | None = None) -> None:
    """把非密钥配置写进当前进程环境变量（llm 每次调用都重新读）。"""
    cfg = load() if cfg is None else cfg
    for k, env in ENV_MAP.items():
        if k == "api_key":
            continue
        if cfg.get(k) not in (None, ""):
            os.environ[env] = str(cfg[k])


def _mask(key: str) -> str:
    if not key:
        return ""
    return "****" + key[-4:] if len(key) > 4 else "****"


def status() -> dict:
    """对外状态：不含明文 key。"""
    from app import llm

    file_cfg = load()
    with llm.use_settings(file_cfg):
        return _status(file_cfg)


def _status(file_cfg):
    from app import llm
    key = llm.api_key()
    return {
        "model": llm.model(),
        "base_url": llm.base_url(),
        "has_key": bool(key),
        "key_hint": _mask(key),
        "json_mode": llm.json_mode(),
        "price_in": llm.price_input(),
        "price_out": llm.price_output(),
        "source": "file" if file_cfg else "env",
        "configured": llm.configured(),
    }


def test_connection(patch: dict | None = None) -> dict:
    """The probe uses its own context and never changes another request's settings."""
    from app import llm
    patch = patch or {}
    with _WRITE:
        cfg = _merge(patch)
    if patch.get("api_key"):
        cfg["api_key"] = str(patch["api_key"]).strip()
    with llm.use_settings(cfg):
        probe = llm.chat_text([{"role": "user", "content": "请只回复：pong"}], timeout=25.0)
        if not probe.get("ok"):
            return {"ok": False, "error": "模型试连失败，请检查地址、鉴权和额度",
                    "base_url": llm.base_url(), "model": llm.model()}
        tool = {"type": "function", "function": {
            "name": "ping", "description": "健康检查", "parameters": {
                "type": "object", "properties": {"nonce": {"type": "string"}}}}}
        probe2 = llm.chat_with_tools(
            [{"role": "user", "content": "调用 ping 工具，nonce 传 ok"}], [tool], timeout=25.0)
        if probe2.get("ok"):
            called = any((call.get("function") or {}).get("name")=="ping"
                         for call in (probe2.get("message") or {}).get("tool_calls") or [])
            support = "callable" if called else "unknown"
        else:
            err = str(probe2.get("error") or "")
            support = "unsupported" if any(w in err.lower() for w in
                                           ("tool", "function", "unsupported", "not support")) else "unknown"
        return {"ok": True, "reply": "pong" if "pong" in (probe.get("text") or "").lower() else "已连接",
                "tool_calling": support, "base_url": llm.base_url(), "model": llm.model(),
                "ms": probe.get("ms")}
