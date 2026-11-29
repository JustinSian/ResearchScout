"""Database isolation must fail closed; release snapshots cannot ship QA cache."""
from __future__ import annotations

import importlib.util
import os
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_database_preparation_refuses_repository_and_copy_failure(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("isolation_guard", ROOT / "tests/conftest.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    repository = tmp_path / "repository"
    repository.mkdir()
    demo = repository / "demo.db"
    demo.write_bytes(b"source fixture")
    monkeypatch.setattr(guard, "ROOT", repository)
    monkeypatch.setattr(guard, "DEMO", demo)
    monkeypatch.setenv("ST_DB", str(demo))
    with pytest.raises(pytest.exit.Exception, match="inside the repository"):
        guard._prepare_db()
    copies = []
    for _ in range(2):
        monkeypatch.delenv("ST_DB", raising=False)
        guard._prepare_db()
        copies.append(Path(os.environ["ST_DB"]))
    assert copies[0] != copies[1]
    assert all(path.read_bytes() == b"source fixture" for path in copies)
    monkeypatch.delenv("ST_DB", raising=False)

    def fail_copy(*args):
        raise OSError("injected copy failure")

    monkeypatch.setattr(guard.shutil, "copyfile", fail_copy)
    with pytest.raises(pytest.exit.Exception, match="refusing repository fallback"):
        guard._prepare_db()
    assert "ST_DB" not in os.environ
    assert demo.read_bytes() == b"source fixture"


def test_snapshot_cache_guard_accepts_clean_and_rejects_dirty(tmp_path):
    spec = importlib.util.spec_from_file_location("snapshot_guard", ROOT / "scripts/check_demo_snapshot.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    demo = tmp_path / "demo.db"
    with sqlite3.connect(demo) as conn:
        conn.execute("CREATE TABLE kv(key TEXT PRIMARY KEY, value_json TEXT, updated_at REAL)")
    before = demo.read_bytes()
    assert guard.check_snapshot(demo) == 0
    assert demo.read_bytes() == before
    with sqlite3.connect(demo) as conn:
        conn.execute("INSERT INTO kv VALUES('test', '{}', 0)")
    before = demo.read_bytes()
    assert guard.check_snapshot(demo) == 1
    assert demo.read_bytes() == before
