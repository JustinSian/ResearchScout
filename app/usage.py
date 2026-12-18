"""LLM 用量记账（P1-2）：每次模型调用落一行，供月度预算闸门查询。

显式设置 ST_STATE_DIR 后，默认租户的账本独立于主库。租户使用各自的数据库。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from contextlib import closing
import time
from contextvars import ContextVar
from datetime import datetime

_uid: ContextVar[str] = ContextVar("usage_uid", default="")

DDL = [
    """CREATE TABLE IF NOT EXISTS llm_usage (
        id INTEGER PRIMARY KEY,
        uid TEXT,
        model TEXT,
        prompt_tokens INTEGER,
        completion_tokens INTEGER,
        cost_usd REAL,
        created_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_usage_uid_time ON llm_usage(uid, created_at)",
]

_unavailable = False


def set_uid(uid: str | None) -> None:
    _uid.set(uid or "")


def get_uid() -> str:
    return _uid.get()


def _ensure(conn: sqlite3.Connection) -> None:
    for ddl in DDL:
        conn.execute(ddl)


def _connect():
    from app import db, tenant
    state = os.getenv("ST_STATE_DIR")
    if state and not tenant.get_current():
        path = Path(state) / "usage.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn
    return db.connect()


def writable() -> bool:
    """A read-only database may have the table already. Check an actual write transaction."""
    try:
        with closing(_connect()) as conn:
            _ensure(conn)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE llm_usage SET cost_usd=cost_usd WHERE 0")
            conn.rollback()
        return True
    except (OSError, sqlite3.Error, RuntimeError):
        return False


def record(model: str, prompt_tokens: int, completion_tokens: int, cost_usd: float) -> None:
    global _unavailable
    if not any((prompt_tokens, completion_tokens, cost_usd)):
        return
    try:
        conn = _connect()
        try:
            _ensure(conn)
            conn.execute(
                "INSERT INTO llm_usage(uid, model, prompt_tokens, completion_tokens, cost_usd, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (get_uid(), model, int(prompt_tokens), int(completion_tokens), float(cost_usd), time.time()),
            )
            conn.commit()
            _unavailable = False
        finally:
            conn.close()
    except Exception:
        _unavailable = True


def available() -> bool:
    return not _unavailable


def month_start(now: float | None = None) -> float:
    dt = datetime.fromtimestamp(now if now is not None else time.time())
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()


def spent(uid: str | None = None, since: float | None = None) -> float:
    """当月累计；uid=None 时返回租户（整库）总计。"""
    try:
        conn = _connect()
        try:
            _ensure(conn)
            sql = "SELECT COALESCE(SUM(cost_usd),0) FROM llm_usage WHERE created_at>=?"
            args: list = [month_start() if since is None else since]
            if uid:
                sql += " AND uid=?"
                args.append(uid)
            return float(conn.execute(sql, args).fetchone()[0] or 0.0)
        finally:
            conn.close()
    except Exception:
        return 0.0


def recent(uid: str = "", limit: int = 50) -> list[dict]:
    try:
        conn = _connect()
        try:
            _ensure(conn)
            sql = ("SELECT uid, model, prompt_tokens, completion_tokens, cost_usd, created_at "
                   "FROM llm_usage")
            args: list = []
            if uid:
                sql += " WHERE uid=?"
                args.append(uid)
            sql += " ORDER BY id DESC LIMIT ?"
            args.append(int(limit))
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()
    except Exception:
        return []
