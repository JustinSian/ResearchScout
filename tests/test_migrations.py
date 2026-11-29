"""P0-7：版本不匹配必须显式失败；迁移可 up/down。"""
from __future__ import annotations

import sqlite3

import pytest


def _seed(path, version):
    import app.db as db
    conn = sqlite3.connect(str(path))
    conn.executescript(db.SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.execute(f"PRAGMA user_version={version}")
    conn.commit()
    conn.close()


def test_connect_rejects_newer_schema(monkeypatch, tmp_path):
    import app.db as db
    from app.migrations import SchemaVersionError

    p = tmp_path / "future.db"
    _seed(p, 99)
    monkeypatch.setattr(db, "DB_PATH", p)
    with pytest.raises(SchemaVersionError, match="newer than this build"):
        db.connect()


def test_connect_rejects_older_schema(monkeypatch, tmp_path):
    import app.db as db
    import app.migrations as mig
    from app.migrations import SchemaVersionError

    p = tmp_path / "old.db"
    _seed(p, 1)
    monkeypatch.setattr(db, "DB_PATH", p)
    monkeypatch.setattr(mig, "CURRENT_VERSION", 2)
    with pytest.raises(SchemaVersionError, match="scripts.migrate up"):
        db.connect()


def test_up_and_down_roundtrip(monkeypatch, tmp_path):
    import app.migrations as mig

    monkeypatch.setattr(mig, "CURRENT_VERSION", 2)
    monkeypatch.setattr(mig, "MIGRATIONS", [
        mig.Migration(2, "add note column",
                      "ALTER TABLE people ADD COLUMN note TEXT",
                      "ALTER TABLE people DROP COLUMN note"),
    ])
    p = tmp_path / "mig.db"
    conn = mig.open_for_migration(p)
    conn.executescript(mig.SCHEMA_PATH.read_text(encoding="utf-8"))
    mig.set_user_version(conn, 1)
    conn.commit()
    mig.ensure_schema(conn)
    assert mig.user_version(conn) == 1

    applied = mig.up(conn)
    assert applied == ["2:add note column"]
    assert mig.user_version(conn) == 2
    cols = {r[1] for r in conn.execute("PRAGMA table_info(people)")}
    assert "note" in cols

    rolled = mig.down(conn, target=1)
    assert rolled == ["2:add note column"]
    assert mig.user_version(conn) == 1
    cols = {r[1] for r in conn.execute("PRAGMA table_info(people)")}
    assert "note" not in cols
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
