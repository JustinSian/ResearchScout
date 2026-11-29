"""connect() 的 schema 生命周期：空库建基线、旧库一次性采纳版本号。"""
from __future__ import annotations


def test_connect_auto_creates_schema(monkeypatch, tmp_path):
    import app.db as db
    from app.migrations import CURRENT_VERSION, user_version

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "fresh.db")
    conn = db.connect()
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    version = user_version(conn)
    conn.close()
    assert "people" in tables
    assert "works" in tables
    assert version == CURRENT_VERSION


def test_connect_adopts_legacy_snapshot(monkeypatch, tmp_path):
    """旧表缺列、无版本号 → connect 一次性补列并打基线，但这不是升级。"""
    import sqlite3
    import app.db as db
    from app.migrations import CURRENT_VERSION, user_version

    p = tmp_path / "old.db"
    c = sqlite3.connect(str(p))
    c.execute("CREATE TABLE people (pid INTEGER PRIMARY KEY, name TEXT)")
    c.commit(); c.close()
    monkeypatch.setattr(db, "DB_PATH", p)
    conn = db.connect()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(people)")}
    version = user_version(conn)
    conn.close()
    assert "first_author_works" in cols
    assert "source" in cols
    assert version == CURRENT_VERSION
