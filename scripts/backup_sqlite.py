"""Stopped-writer SQLite snapshots. No app import, dotenv loading or DB file copying."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_NAMES = ("scholar.db", "chat_ctx.db", "user_mem.db")
CONFIG_NAME = "model_config.json"
CORE_TABLES = ("people", "works", "work_authors", "edges", "people_fts", "works_fts")


class BackupError(Exception):
    """An expected, safely reportable validation failure."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def readonly(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    suffix = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    return sqlite3.connect(path.resolve().as_uri() + suffix, uri=True, timeout=10)


def integrity_check(conn: sqlite3.Connection, name: str) -> None:
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.Error as exc:
        raise BackupError(f"integrity_check failed: {name}") from exc
    if rows != [("ok",)]:
        # Do not print corrupt cell contents, which can contain private data.
        raise BackupError(f"integrity_check failed: {name}")


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    return {name: conn.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
            for (name,) in names}


def require_core(rows: dict[str, int]) -> None:
    if not set(CORE_TABLES) <= rows.keys():
        raise BackupError("required six-table inventory missing: scholar.db")


def backup_database(source: Path, target: Path) -> dict:
    if not source.is_file():
        raise BackupError(f"source file missing: {target.name}")
    try:
        with closing(readonly(source)) as src:
            integrity_check(src, target.name)
            deadline = time.monotonic() + 60

            def progress(status, remaining, total):
                if time.monotonic() > deadline:
                    raise BackupError(f"SQLite backup timed out: {target.name}")

            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst, pages=256, progress=progress)
                integrity_check(dst, target.name)
                rows = table_counts(dst)
        if target.name == "scholar.db":
            require_core(rows)
        target.chmod(0o600)
        return {"present": True, "kind": "sqlite", "sha256": sha256(target),
                "rows": rows, "backed_up_at": utc_now()}
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite backup failed: {target.name}") from exc


def create_backup(sources: dict[str, Path], config: Path, out: Path, *,
                  stopped: bool, allow_missing_config: bool = False) -> Path:
    if not stopped:
        raise BackupError("writers must be stopped: pass --stopped after stopping all writers")
    if set(sources) != set(DB_NAMES):
        raise BackupError("all three database sources are required")
    sources = {name: path.resolve() for name, path in sources.items()}
    config, out = config.resolve(), out.resolve()
    if len(set(sources.values())) != 3:
        raise BackupError("database sources must be distinct")
    for source in (*sources.values(), config):
        if out.is_relative_to(source.parent):
            raise BackupError("backup output must be outside source directories")
    for name, path in sources.items():
        if not path.is_file():
            raise BackupError(f"source file missing: {name}")
    if not config.is_file() and not allow_missing_config:
        raise BackupError("source file missing: model_config.json (or explicitly --allow-missing-config)")
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    target = out / (stamp + "-" + uuid.uuid4().hex[:8])
    with tempfile.TemporaryDirectory(prefix=".incomplete-", dir=out) as temporary:
        stage = Path(temporary)
        stage.chmod(0o700)
        manifest = {"version": 1, "started_at": utc_now(), "writers_stopped": True, "files": {}}
        for name in DB_NAMES:
            manifest["files"][name] = backup_database(sources[name], stage / name)
        if config.is_file():
            payload = config.read_bytes()
            try:
                if not isinstance(json.loads(payload), dict):
                    raise ValueError
            except (ValueError, UnicodeError) as exc:
                raise BackupError("invalid model_config.json (contents suppressed)") from exc
            saved = stage / CONFIG_NAME
            saved.write_bytes(payload)
            saved.chmod(0o600)
            manifest["files"][CONFIG_NAME] = {"present": True, "kind": "json", "sha256": sha256(saved),
                                              "rows": None, "backed_up_at": utc_now()}
        else:
            manifest["files"][CONFIG_NAME] = {"present": False, "kind": "json", "sha256": None,
                                              "rows": None, "backed_up_at": utc_now()}
        manifest["completed_at"] = utc_now()
        saved_manifest = stage / "manifest.json"
        saved_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        saved_manifest.chmod(0o600)
        # Publish only a complete, verified bundle. Incomplete directories are never backups.
        stage.rename(target)
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--main-db", type=Path, help="overrides ST_DB and --db-dir/scholar.db")
    parser.add_argument("--context-db", type=Path)
    parser.add_argument("--memory-db", type=Path)
    parser.add_argument("--model-config", type=Path, default=ROOT / "data/model_config.json")
    parser.add_argument("--out", type=Path, required=True, help="parent of timestamped backup directories")
    parser.add_argument("--stopped", action="store_true")
    parser.add_argument("--allow-missing-config", action="store_true")
    args = parser.parse_args(argv)
    main_db = args.main_db or Path(os.environ.get("ST_DB", args.db_dir / "scholar.db"))
    sources = {"scholar.db": main_db, "chat_ctx.db": args.context_db or main_db.parent / "chat_ctx.db",
               "user_mem.db": args.memory_db or Path(os.environ.get("ST_MEM_DB", main_db.parent / "user_mem.db"))}
    try:
        result = create_backup(sources, args.model_config, args.out, stopped=args.stopped,
                               allow_missing_config=args.allow_missing_config)
    except (BackupError, OSError) as exc:
        # OSError paths may reveal source layout; never print file contents or configuration values.
        print(str(exc) if isinstance(exc, BackupError) else "backup filesystem operation failed", file=sys.stderr)
        return 1
    print(f"BACKUP_OK {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
