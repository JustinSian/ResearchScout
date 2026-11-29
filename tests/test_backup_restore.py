"""Backup/restore checks use temporary databases and precise refusal reasons."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from scripts import backup_sqlite as backup
from scripts import restore_sqlite as restore

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def sources(tmp_path):
    data = tmp_path / "live"
    data.mkdir()
    for name in backup.DB_NAMES:
        with closing(sqlite3.connect(data / name)) as conn:
            tables = backup.CORE_TABLES if name == "scholar.db" else ("history",)
            for table in tables:
                conn.execute(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY, value TEXT)')
                conn.execute(f'INSERT INTO "{table}"(value) VALUES (?)', ("fixture",))
            conn.commit()
    (data / backup.CONFIG_NAME).write_text('{"model":"fixture"}', encoding="utf-8")
    return data


def make_bundle(sources, tmp_path, **kwargs):
    return backup.create_backup({name: sources / name for name in backup.DB_NAMES},
                                sources / backup.CONFIG_NAME, tmp_path / "backups", stopped=True, **kwargs)


def cli(script, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ST_", "LLM_", "OPENAI_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / script), *map(str, args)],
                          env=env, capture_output=True, text=True)


def write_manifest(bundle, manifest):
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_backup_preserves_committed_wal_and_restores_all_files(sources, tmp_path):
    # Hold the connection open: the most recent committed row exists in WAL only.
    with closing(sqlite3.connect(sources / "user_mem.db")) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("PRAGMA wal_autocheckpoint=0")
        live.execute("INSERT INTO history(value) VALUES ('wal-only')")
        live.commit()
        assert Path(str(sources / "user_mem.db") + "-wal").stat().st_size > 0
        bundle = make_bundle(sources, tmp_path)
    target = tmp_path / "restored"
    counts = restore.restore_backup(bundle, target)
    assert counts == dict.fromkeys(backup.CORE_TABLES, 1)
    with closing(sqlite3.connect(target / "user_mem.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 2
    assert (target / backup.CONFIG_NAME).read_bytes() == (sources / backup.CONFIG_NAME).read_bytes()
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["started_at"] <= manifest["completed_at"]
    assert set(manifest["files"]) == {*backup.DB_NAMES, backup.CONFIG_NAME}
    for name, entry in manifest["files"].items():
        assert entry["sha256"] == hashlib.sha256((bundle / name).read_bytes()).hexdigest()
        assert entry["backed_up_at"]


@pytest.mark.parametrize("damage,reason", [
    ("truncate", "sha256 mismatch: scholar.db"),
    ("sha256", "sha256 mismatch: scholar.db"),
    ("missing", "backup file missing or unsafe: user_mem.db"),
    ("rows", "row count mismatch: scholar.db"),
    ("integrity", "integrity_check failed: scholar.db"),
])
def test_restore_rejects_corruption_before_creating_target(sources, tmp_path, damage, reason):
    bundle = make_bundle(sources, tmp_path)
    manifest = json.loads((bundle / "manifest.json").read_text())
    main = bundle / "scholar.db"
    if damage == "truncate":
        main.write_bytes(main.read_bytes()[:-1024])
    elif damage == "sha256":
        manifest["files"]["scholar.db"]["sha256"] = "0" * 64
    elif damage == "missing":
        (bundle / "user_mem.db").unlink()
    elif damage == "rows":
        manifest["files"]["scholar.db"]["rows"]["people"] += 1
    elif damage == "integrity":
        payload = bytearray(main.read_bytes())
        payload[100] = 0  # Invalid root-page btree type; still a SQLite header.
        main.write_bytes(payload)
        # Re-sign the corrupt file so integrity_check, not hashing, must reject it.
        manifest["files"]["scholar.db"]["sha256"] = backup.sha256(main)
    write_manifest(bundle, manifest)
    target = tmp_path / "restored"
    result = cli("restore_sqlite.py", "--from-dir", bundle, "--to", target)
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stderr.strip() == reason
    assert "RESTORE_OK" not in result.stdout
    assert not target.exists(), "a rejected bundle must not leave a partial restore"


def test_backup_rejects_bad_integrity_without_publishing(sources, tmp_path):
    broken = sources / "user_mem.db"
    payload = bytearray(broken.read_bytes())
    payload[100] = 0
    broken.write_bytes(payload)
    result = cli("backup_sqlite.py", "--db-dir", sources, "--model-config", sources / backup.CONFIG_NAME,
                 "--out", tmp_path / "backups", "--stopped")
    assert result.returncode == 1
    assert result.stderr.strip() == "integrity_check failed: user_mem.db"
    assert "BACKUP_OK" not in result.stdout
    assert not list((tmp_path / "backups").iterdir())


def test_backup_checks_written_snapshot_integrity(sources, tmp_path, monkeypatch):
    original = backup.integrity_check

    def reject_destination(conn, name):
        filename = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        if filename.parent != sources:
            raise backup.BackupError("integrity_check failed: written snapshot")
        original(conn, name)

    monkeypatch.setattr(backup, "integrity_check", reject_destination)
    with pytest.raises(backup.BackupError, match="integrity_check failed: written snapshot"):
        make_bundle(sources, tmp_path)
    assert not list((tmp_path / "backups").iterdir())


def test_backup_requires_complete_sources_and_explicit_stop(sources, tmp_path):
    mapping = {name: sources / name for name in backup.DB_NAMES}
    with pytest.raises(backup.BackupError, match="writers must be stopped"):
        backup.create_backup(mapping, sources / backup.CONFIG_NAME, tmp_path / "backups", stopped=False)
    (sources / "chat_ctx.db").unlink()
    with pytest.raises(backup.BackupError, match="source file missing: chat_ctx.db"):
        make_bundle(sources, tmp_path)


def test_missing_config_requires_explicit_acknowledgement(sources, tmp_path):
    (sources / backup.CONFIG_NAME).unlink()
    with pytest.raises(backup.BackupError, match="source file missing: model_config.json"):
        make_bundle(sources, tmp_path)
    bundle = make_bundle(sources, tmp_path, allow_missing_config=True)
    restore.restore_backup(bundle, tmp_path / "restored")
    assert not (tmp_path / "restored" / backup.CONFIG_NAME).exists()


def test_restore_default_refuses_overwrite_force_preserves_previous(sources, tmp_path):
    bundle = make_bundle(sources, tmp_path)
    target = tmp_path / "restored"
    target.mkdir()
    (target / "scholar.db").write_bytes(b"old database")
    (target / "scholar.db-wal").write_bytes(b"old wal")
    (target / "unrelated.txt").write_bytes(b"keep")
    with pytest.raises(backup.BackupError, match="restore target exists"):
        restore.restore_backup(bundle, target)
    assert (target / "scholar.db").read_bytes() == b"old database"
    with pytest.raises(backup.BackupError, match="forced restore requires --stopped"):
        restore.restore_backup(bundle, target, force=True)
    assert restore.restore_backup(bundle, target, force=True, stopped=True)["people"] == 1
    previous, = tmp_path.glob(".restore-previous-*")
    assert (previous / "scholar.db").read_bytes() == b"old database"
    assert (previous / "scholar.db-wal").read_bytes() == b"old wal"
    assert not (target / "scholar.db-wal").exists()
    assert (target / "unrelated.txt").read_bytes() == b"keep"


def test_manifest_cannot_escape_bundle(sources, tmp_path):
    bundle = make_bundle(sources, tmp_path)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["files"]["../escape.db"] = manifest["files"].pop("user_mem.db")
    write_manifest(bundle, manifest)
    with pytest.raises(backup.BackupError, match="invalid manifest schema"):
        restore.restore_backup(bundle, tmp_path / "restored")


def test_forced_restore_rolls_back_replacement_failure(sources, tmp_path, monkeypatch):
    bundle = make_bundle(sources, tmp_path)
    target = tmp_path / "restored"
    target.mkdir()
    old = {"scholar.db": b"old main", "user_mem.db": b"old memory", "scholar.db-wal": b"old WAL"}
    for name, content in old.items():
        (target / name).write_bytes(content)
    replace = restore.os.replace

    def fail_install(src, dst):
        if Path(src).parent.name.startswith(".restore-stage-") and Path(src).name == "chat_ctx.db":
            raise OSError("injected installation failure")
        return replace(src, dst)

    monkeypatch.setattr(restore.os, "replace", fail_install)
    with pytest.raises(OSError, match="injected installation failure"):
        restore.restore_backup(bundle, target, force=True, stopped=True)
    assert {path.name: path.read_bytes() for path in target.iterdir()} == old


def test_cli_backup_restore_roundtrip(sources, tmp_path):
    result = cli("backup_sqlite.py", "--db-dir", sources, "--model-config", sources / backup.CONFIG_NAME,
                 "--out", tmp_path / "backups", "--stopped")
    assert result.returncode == 0, result.stderr
    bundle = Path(result.stdout.strip().removeprefix("BACKUP_OK "))
    result = cli("restore_sqlite.py", "--from-dir", bundle, "--to", tmp_path / "restored")
    assert result.returncode == 0, result.stderr
    assert "RESTORE_OK" in result.stdout
