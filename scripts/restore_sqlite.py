"""Validate an entire backup before restoring it to a new directory."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import tempfile
import uuid
from contextlib import closing
from pathlib import Path

if __package__:
    from .backup_sqlite import (BackupError, CONFIG_NAME, CORE_TABLES, DB_NAMES,
                                integrity_check, readonly, require_core, sha256, table_counts)
else:
    from backup_sqlite import (BackupError, CONFIG_NAME, CORE_TABLES, DB_NAMES,
                               integrity_check, readonly, require_core, sha256, table_counts)


def validate_bundle(source: Path) -> dict:
    manifest_path = source / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise BackupError("manifest file missing or unsafe")
    try:
        manifest = json.loads(manifest_path.read_bytes())
        if not isinstance(manifest, dict):
            raise ValueError
        files = manifest["files"]
        if manifest["version"] != 1 or not isinstance(files, dict) or set(files) != {*DB_NAMES, CONFIG_NAME}:
            raise ValueError
        for name, item in files.items():
            if not isinstance(item, dict):
                raise ValueError
            if type(item["present"]) is not bool or (name in DB_NAMES and not item["present"]):
                raise ValueError
            if item["kind"] != ("sqlite" if name in DB_NAMES else "json"):
                raise ValueError
            if not item["present"]:
                if item["sha256"] is not None or item["rows"] is not None:
                    raise ValueError
                continue
            if not isinstance(item["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", item["sha256"]):
                raise ValueError
            if name in DB_NAMES:
                rows = item["rows"]
                if not isinstance(rows, dict) or not all(isinstance(k, str) and type(v) is int and v >= 0
                                                       for k, v in rows.items()):
                    raise ValueError
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise BackupError("invalid manifest schema") from exc
    for name, item in files.items():
        path = source / name
        if not item["present"]:
            if path.exists() or path.is_symlink():
                raise BackupError(f"unexpected file declared absent: {name}")
            continue
        if path.is_symlink() or not path.is_file():
            raise BackupError(f"backup file missing or unsafe: {name}")
        if sha256(path) != item["sha256"]:
            raise BackupError(f"sha256 mismatch: {name}")
        # A bundle is a set of closed SQLite snapshots; sidecars are never accepted.
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise BackupError(f"unexpected SQLite sidecar: {name}")
        if name in DB_NAMES:
            with closing(readonly(path, immutable=True)) as conn:
                integrity_check(conn, name)
                rows = table_counts(conn)
            if rows != item["rows"]:
                raise BackupError(f"row count mismatch: {name}")
            if name == "scholar.db":
                require_core(rows)
        else:
            try:
                if not isinstance(json.loads(path.read_bytes()), dict):
                    raise ValueError
            except (ValueError, UnicodeError) as exc:
                raise BackupError("invalid model_config.json (contents suppressed)") from exc
    return manifest


def restore_backup(source: Path, target: Path, *, force: bool = False, stopped: bool = False) -> dict:
    if target.is_symlink():
        raise BackupError("restore target must not be a symlink")
    source, target = source.resolve(), target.resolve()
    if source == target or target.is_relative_to(source) or source.is_relative_to(target):
        raise BackupError("restore source and target must be separate directories")
    if target.exists() and not force:
        raise BackupError("restore target exists; use a new directory or --force --stopped")
    if force and not stopped:
        raise BackupError("forced restore requires --stopped after stopping all writers")
    if target.exists() and not target.is_dir():
        raise BackupError("restore target is not a directory")
    manifest = validate_bundle(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".restore-stage-", dir=target.parent) as temporary:
        stage = Path(temporary)
        stage.chmod(0o700)
        for name in DB_NAMES:
            with closing(readonly(source / name, immutable=True)) as src:
                with closing(sqlite3.connect(stage / name)) as dst:
                    src.backup(dst)
                    integrity_check(dst, name)
                    if table_counts(dst) != manifest["files"][name]["rows"]:
                        raise BackupError(f"restored row count mismatch: {name}")
            (stage / name).chmod(0o600)
        # Validate all six core tables again on the actual restored database.
        with closing(readonly(stage / "scholar.db", immutable=True)) as conn:
            actual = table_counts(conn)
            require_core(actual)
            expected = manifest["files"]["scholar.db"]["rows"]
            if any(actual[name] != expected[name] for name in CORE_TABLES):
                raise BackupError("restored six-table row count mismatch")
        if manifest["files"][CONFIG_NAME]["present"]:
            (stage / CONFIG_NAME).write_bytes((source / CONFIG_NAME).read_bytes())
            (stage / CONFIG_NAME).chmod(0o600)
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (stage / "manifest.json").chmod(0o600)
        if not target.exists():
            stage.rename(target)
        else:
            # Per-file replacement is NOT a cross-file transaction. Keep the complete
            # previous set (including WAL) for manual recovery after process/host failure.
            previous = target.parent / (".restore-previous-" + uuid.uuid4().hex)
            previous.mkdir(mode=0o700)
            names = [*DB_NAMES, CONFIG_NAME, "manifest.json"]
            names += [name + suffix for name in DB_NAMES for suffix in ("-wal", "-shm", "-journal")]
            if any((target / name).is_symlink() or ((target / name).exists() and not (target / name).is_file())
                   for name in names):
                raise BackupError("unsafe existing restore file")
            moved, installed = [], []
            try:
                for name in names:
                    if (target / name).exists():
                        os.replace(target / name, previous / name)
                        moved.append(name)
                for path in stage.iterdir():
                    os.replace(path, target / path.name)
                    installed.append(path.name)
            except OSError:
                for name in installed:
                    (target / name).unlink()
                for name in moved:
                    os.replace(previous / name, target / name)
                raise
    return {name: manifest["files"]["scholar.db"]["rows"][name] for name in CORE_TABLES}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-dir", type=Path, required=True)
    parser.add_argument("--to", type=Path, required=True)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--stopped", action="store_true")
    args = parser.parse_args(argv)
    try:
        counts = restore_backup(args.from_dir, args.to, force=args.force, stopped=args.stopped)
    except (BackupError, sqlite3.Error, OSError) as exc:
        print(str(exc) if isinstance(exc, BackupError) else "restore database/filesystem operation failed", file=sys.stderr)
        return 1
    print("RESTORE_OK " + json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
