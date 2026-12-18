"""租户管理（P1-1 运维闭环）：创建、列表、详情、当月用量。

不经过请求级 ContextVar，直接按 tenant.db_path 打开目标库，避免把当前请求
切到别的租户。只读查询用 `mode=ro`，不会创建不存在的库。
"""
from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path

from app import tenant
from app.config import DEMO_PATH, DB_PATH
from app.migrations import ensure_schema, open_for_migration, user_version

DEMO_DB = DEMO_PATH


def create(tid: str, from_demo: bool = False) -> dict:
    if not tenant.valid(tid):
        raise ValueError("invalid tenant id: use [a-z0-9][a-z0-9_-]{0,31}")
    path = tenant.db_path(tid)
    if path.exists():
        raise FileExistsError(f"tenant already exists: {tid}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if from_demo:
        if not DEMO_DB.exists():
            raise FileNotFoundError(f"demo db not found: {DEMO_DB}")
        shutil.copyfile(DEMO_DB, path)
        from contextlib import closing
        from app.sample import rebuild_counts
        with closing(sqlite3.connect(path)) as conn, conn:
            rebuild_counts(conn)
    else:
        conn = open_for_migration(path)
        try:
            ensure_schema(conn)
            # schema.sql 不含应用运行时自建表（kv 缓存 / 检索经验），新库必须补齐，
            # 否则第一次 /chat 会在 memory.cache_get 上 500。
            from app import episodes, memory

            for ddl in list(memory.DDL) + list(episodes.DDL):
                conn.execute(ddl)
            conn.commit()
        finally:
            conn.close()
    return info(tid)


def _ro(tid: str) -> sqlite3.Connection:
    path = tenant.db_path(tid)
    if not path.exists():
        raise FileNotFoundError(f"tenant not found: {tid}")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def info(tid: str) -> dict:
    if not tenant.valid(tid):
        raise ValueError("invalid tenant id")
    path = tenant.db_path(tid)
    if not path.exists():
        raise FileNotFoundError(f"tenant not found: {tid}")
    out = {"id": tid, "path": str(path), "size_mb": round(path.stat().st_size / 1e6, 2),
           "people": 0, "works": 0, "schema_version": None, "month_spend_usd": 0.0}
    conn = _ro(tid)
    try:
        out["schema_version"] = int(conn.execute("PRAGMA user_version").fetchone()[0])
        for table in ("people", "works"):
            try:
                out[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except sqlite3.Error:
                pass
        try:
            start = time.localtime()
            month_start = time.mktime((start.tm_year, start.tm_mon, 1, 0, 0, 0, 0, 0, -1))
            out["month_spend_usd"] = round(float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd),0) FROM llm_usage WHERE created_at>=?",
                (month_start,)).fetchone()[0] or 0), 6)
        except sqlite3.Error:
            pass
    finally:
        conn.close()
    return out


def list_all() -> list[dict]:
    out = []
    for tid in tenant.list_tenants():
        try:
            out.append(info(tid))
        except Exception as exc:
            out.append({"id": tid, "error": str(exc)})
    return out
