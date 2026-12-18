"""Materialize a reproducible local view without modifying the distributed database."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

_scratch = None


def rebuild_counts(conn: sqlite3.Connection) -> int:
    conn.execute("DELETE FROM edges WHERE kind='coauthor'")
    conn.execute("""
        INSERT INTO edges(a,b,kind,weight)
        SELECT x.pid,y.pid,'coauthor',COUNT(DISTINCT x.wid)
        FROM work_authors x JOIN work_authors y ON x.wid=y.wid AND x.pid<y.pid
        GROUP BY x.pid,y.pid
    """)
    conn.execute("""
        UPDATE people SET works_count=(
            SELECT COUNT(DISTINCT wid) FROM work_authors WHERE pid=people.pid
        )
    """)
    return conn.execute("SELECT COUNT(*) FROM edges WHERE kind='coauthor'").fetchone()[0]


def working_copy(source: Path) -> Path:
    # Only for the static checkpointed release file, never an active SQLite database.
    global _scratch
    _scratch = tempfile.TemporaryDirectory(prefix="researchscout-")
    target = Path(_scratch.name) / "sample.db"
    shutil.copyfile(source, target)
    with closing(sqlite3.connect(target)) as conn, conn:
        rebuild_counts(conn)
    return target
