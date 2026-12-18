"""多租户（P1-1）：库-per-tenant + 请求级上下文。

- 租户 id 只允许 `[a-z0-9][a-z0-9_-]{0,31}`，防止路径穿越；
- 租户库位于 `ST_TENANT_DIR`（默认 `data/tenants/<tid>/scholar.db`）；
- 辅助库（chat_ctx/user_mem）跟随租户目录，不再写全局 data/；
- 未设置租户时退回单租户默认库，保持 demo/旧部署不变。
"""
from __future__ import annotations

import os
import re
from contextvars import ContextVar
from pathlib import Path

from app.config import DB_PATH, STATE_DIR

TID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_root_env = os.environ.get("ST_TENANT_DIR")
TENANT_ROOT = Path(_root_env) if _root_env else STATE_DIR / "tenants"

_current: ContextVar[str | None] = ContextVar("tenant_id", default=None)


def valid(tid: str | None) -> bool:
    return bool(tid and TID_RE.match(tid))


def db_path(tid: str) -> Path:
    if not valid(tid):
        raise ValueError(f"invalid tenant id: {tid!r}")
    return TENANT_ROOT / str(tid) / "scholar.db"


def exists(tid: str) -> bool:
    return valid(tid) and db_path(tid).exists()


def set_current(tid: str | None):
    return _current.set(tid)


def get_current() -> str | None:
    return _current.get()


def reset(token) -> None:
    _current.reset(token)


def current_db_path(default: Path | None = None) -> Path:
    """当前请求的租户库；无租户时用调用方给的单租户默认值。"""
    tid = get_current()
    if tid:
        return db_path(tid)
    return Path(default) if default is not None else DB_PATH


def current_dir(default_dir: Path) -> Path:
    """当前租户目录；无租户时用默认目录（辅助库跟随）。"""
    tid = get_current()
    if tid:
        return db_path(tid).parent
    return Path(default_dir)


def list_tenants() -> list[str]:
    if not TENANT_ROOT.exists():
        return []
    return sorted(p.name for p in TENANT_ROOT.iterdir()
                  if p.is_dir() and valid(p.name))
