"""密钥存放：默认不落盘，需要落盘时放独立文件并收紧权限。

优先级（见 app/llm.py）：环境变量 > 本文件 > 空。
文件路径 `data/secrets.json`（被 `data/*` gitignore 覆盖），结构：
    {"llm_api_key": "sk-..."}

热轮换：`get()` 按 mtime 检测文件变化，外部替换文件后**无需重启**即可生效。
注意：这是「与 .env 同信任级」的本机明文存储，只保证不进仓库、不进镜像、
不被 status/日志回显；多租户或公网部署应改用密钥管理服务。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRETS_PATH = Path(os.getenv("ST_MODEL_DIR") or ROOT / "data") / "secrets.json"
KEY = "llm_api_key"

_lock = threading.Lock()
_cache: dict | None = None
_cache_mtime: tuple[int, int, int] | None = None


def _load_uncached() -> dict:
    try:
        data = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _load() -> dict:
    global _cache, _cache_mtime
    try:
        stat = SECRETS_PATH.stat()
        mtime = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except OSError:
        _cache, _cache_mtime = {}, None
        return {}
    with _lock:
        # In-place writes on Windows may retain both length and timestamp.
        if os.name == "nt" or _cache is None or _cache_mtime != mtime:
            _cache = _load_uncached()
            _cache_mtime = mtime
        return _cache


def get(name: str = KEY) -> str:
    return str(_load().get(name) or "").strip()


def set(name: str, value: str) -> None:  # noqa: A001 - 模块级 API 名称保持直白
    global _cache, _cache_mtime
    data = dict(_load())
    data[name] = str(value)
    _write(data)


def delete(name: str = KEY) -> None:
    data = dict(_load())
    if name in data:
        data.pop(name)
        _write(data)


def _write(data: dict) -> None:
    global _cache, _cache_mtime
    SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SECRETS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, SECRETS_PATH)
    with _lock:
        _cache, _cache_mtime = None, None
