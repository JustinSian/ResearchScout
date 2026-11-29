"""Schema 版本与显式迁移。

设计要点（P0-7）：
- 版本号存 `PRAGMA user_version`，不额外建表，也不依赖 meta 表（meta 表本身可能不存在）。
- `connect()` 只做「兼容性检查」：空库建表并盖章；旧库（无版本号）做一次性基线采用；
  版本不匹配直接抛 `SchemaVersionError`，**绝不自动升级**。
- 升级/回滚只在 `scripts/migrate.py` 里显式执行。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.config import SCHEMA_PATH

CURRENT_VERSION = 1


class SchemaVersionError(RuntimeError):
    """数据库版本与代码不兼容；必须显式运行迁移。"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: str | Callable[[sqlite3.Connection], None]
    down: str | Callable[[sqlite3.Connection], None]


# 版本 1 就是当前 schema.sql 的基线；后续变更追加 Migration(2, ...)。
MIGRATIONS: list[Migration] = []


def user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def set_user_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(f"PRAGMA user_version={int(version)}")


def has_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone()
    return row is not None


def _apply(conn: sqlite3.Connection, action: str | Callable[[sqlite3.Connection], None]) -> None:
    if callable(action):
        action(conn)
    else:
        conn.executescript(action)


def ensure_schema(conn: sqlite3.Connection) -> None:
    """空库建基线；旧库一次性采纳版本号；只读旧库放行但不写。"""
    if not has_tables(conn):
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
        set_user_version(conn, CURRENT_VERSION)
        conn.commit()
        return

    if user_version(conn) == 0:
        # 版本化之前创建的库：补列、补缺失表、打基线。只读库（容器 demo）不写，保持兼容。
        try:
            from app.db import migrate

            migrate(conn)
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            conn.commit()
            set_user_version(conn, CURRENT_VERSION)
            conn.commit()
        except sqlite3.OperationalError:
            # read-only legacy snapshot：视为基线，不做写入。
            pass


def check_version(conn: sqlite3.Connection) -> int:
    v = user_version(conn)
    if v == 0:
        # 只读旧库在 ensure_schema 里没能盖章；按基线放行。
        return CURRENT_VERSION
    if v > CURRENT_VERSION:
        raise SchemaVersionError(
            f"database schema v{v} is newer than this build (v{CURRENT_VERSION}); "
            "upgrade the application or restore a compatible backup"
        )
    if v < CURRENT_VERSION:
        raise SchemaVersionError(
            f"database schema v{v} is older than this build (v{CURRENT_VERSION}); "
            "run: python -m scripts.migrate up"
        )
    return v


def pending(conn: sqlite3.Connection) -> list[Migration]:
    v = user_version(conn)
    return [m for m in sorted(MIGRATIONS, key=lambda x: x.version) if m.version > v]


def up(conn: sqlite3.Connection) -> list[str]:
    applied: list[str] = []
    current = user_version(conn)
    if current == 0:
        ensure_schema(conn)
        current = user_version(conn)
    if current > CURRENT_VERSION:
        raise SchemaVersionError(f"database v{current} is newer than code v{CURRENT_VERSION}")
    for m in pending(conn):
        _apply(conn, m.up)
        set_user_version(conn, m.version)
        conn.commit()
        applied.append(f"{m.version}:{m.name}")
    if user_version(conn) != CURRENT_VERSION:
        set_user_version(conn, CURRENT_VERSION)
        conn.commit()
    return applied


def down(conn: sqlite3.Connection, target: int = 0) -> list[str]:
    applied: list[str] = []
    current = user_version(conn)
    for m in sorted(MIGRATIONS, key=lambda x: x.version, reverse=True):
        if m.version <= current and m.version > target:
            _apply(conn, m.down)
            set_user_version(conn, m.version - 1)
            conn.commit()
            applied.append(f"{m.version}:{m.name}")
    return applied


def status(conn: sqlite3.Connection) -> dict:
    return {
        "current": user_version(conn),
        "target": CURRENT_VERSION,
        "pending": [f"{m.version}:{m.name}" for m in pending(conn)],
        "legacy_unversioned": user_version(conn) == 0 and has_tables(conn),
    }


def open_for_migration(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn
