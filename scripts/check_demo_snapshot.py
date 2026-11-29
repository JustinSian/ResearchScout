"""Read-only release guard: demo snapshots must not contain runtime QA cache."""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check_snapshot(path: Path) -> int:
    path = path.resolve()
    if not path.is_file():
        print("demo snapshot missing")
        return 1
    wal = Path(str(path) + "-wal")
    if wal.exists() and wal.stat().st_size:
        print("demo snapshot has nonempty WAL; checkpoint before release")
        return 1
    try:
        # No sidecar creation and no application imports/.env loading.
        conn = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            count = conn.execute("SELECT COUNT(*) FROM kv").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f"cannot inspect demo cache ({type(exc).__name__})")
        return 1
    if count != 0:
        print(f"demo snapshot is not clean: kv rows={count}; release requires 0 (no automatic cleanup)")
        return 1
    print("demo snapshot clean: kv rows=0")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data/snapshot/demo.db")
    raise SystemExit(check_snapshot(parser.parse_args().db))
