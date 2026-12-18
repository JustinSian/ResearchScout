"""Build optional search/graph indexes on a private snapshot; publish one generation at a time."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from contextvars import copy_context
from pathlib import Path
from tempfile import TemporaryDirectory

from app import db, obs, tenant

_lock = threading.Lock()
_running = set()
_dirty = set()
_LIMIT = threading.BoundedSemaphore(1)


def _version(conn):
    return tuple(
        conn.execute("""SELECT
        (SELECT count(*) FROM works), (SELECT count(*) FROM people WHERE status='published'),
        (SELECT count(*) FROM work_authors), (SELECT count(*) FROM work_refs)""").fetchone()
    ) + (db.get_meta(conn, "library_revision", 0),)


def refresh(*, vectors=True, log=print):
    from app import build_vectors, cluster, graph_analytics, rank

    tables = ["work_rank", "work_cluster", "person_community"]
    with _LIMIT, TemporaryDirectory(prefix="researchscout-index-") as tmp:
        path = Path(tmp) / "index.db"
        with closing(db.connect()) as src, closing(sqlite3.connect(path)) as snapshot:
            snapshot.row_factory = sqlite3.Row
            src.backup(snapshot, pages=512)
            version = _version(snapshot)
        token = db._build_path.set(path)
        try:
            rank.build(log=log)
            cluster.build(log=log)
            graph_analytics.build_communities(log=log)
            if vectors:
                build_vectors.build("all", log=log)
                tables += ["vectors", "vector_input"]
        finally:
            db._build_path.reset(token)
        with closing(db.connect()) as target, target:
            target.execute("ATTACH DATABASE ? AS staged", (str(path),))
            target.execute("BEGIN IMMEDIATE")
            if _version(target) != version:
                return {"ok": False, "reason": "corpus_changed"}
            for ddl in [rank.DDL, cluster.DDL, *graph_analytics.DDL, build_vectors.SCHEMA]:
                for statement in ddl.split(";"):
                    if statement.strip():
                        target.execute(statement)
            target.execute("""CREATE TABLE IF NOT EXISTS vector_input (
                         kind TEXT, ref_id INTEGER, digest TEXT, PRIMARY KEY(kind,ref_id))""")
            if "score_recent" not in {r[1] for r in target.execute("PRAGMA main.table_info(work_rank)")}:
                target.execute(rank.MIGRATE[0])
            report = {}
            for table in tables:
                cols = ",".join(r[1] for r in target.execute(f"PRAGMA staged.table_info({table})"))
                target.execute(f"DELETE FROM main.{table}")
                target.execute(f"INSERT INTO main.{table}({cols}) SELECT {cols} FROM staged.{table}")
                report[table] = target.execute("SELECT changes()").fetchone()[0]
            target.execute("""INSERT OR REPLACE INTO main.meta(k,v) SELECT k,v FROM staged.meta
                            WHERE k IN ('work_rank','work_cluster','vector_revision')""")
            if vectors:
                db.set_meta(target, "vector_revision", time.time_ns())
            db.set_meta(target, "index_state", {"revision": version[-1], "updated_at": time.time(), **report})
            return {"ok": True, **report}


def schedule():
    """Bound work across tenants and coalesce multiple imports for the same database."""
    from app.eval_scope import directory

    if directory.get() or os.getenv("ST_INDEX_REFRESH") != "1":
        return
    key = str(tenant.current_db_path(db.DB_PATH))
    with _lock:
        if key in _running:
            _dirty.add(key)
            return
        _running.add(key)

    def worker():
        from app import embed

        try:
            while True:
                with _lock:
                    _dirty.discard(key)
                try:
                    result = refresh(
                        vectors=(embed.MODEL_DIR / "model.onnx").is_file()
                        or (embed.MODEL_DIR / "config.json").is_file(),
                        log=lambda *_: None,
                    )
                    obs.log("index_refresh", **result)
                except Exception as exc:
                    obs.log("index_failed", error=type(exc).__name__)
                    result = {"ok": False, "reason": "failed"}
                with _lock:
                    if key not in _dirty and result.get("reason") != "corpus_changed":
                        _running.remove(key)
                        return
        except Exception as exc:
            with _lock:
                _running.discard(key)
            obs.log("index_worker_failed", error=type(exc).__name__)

    threading.Thread(target=copy_context().run, args=(worker,), daemon=True, name="index-refresh").start()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--graph-only", action="store_true")
    result = refresh(vectors=not parser.parse_args().graph_only)
    print(json.dumps(result))
    raise SystemExit(0 if result["ok"] else 1)
