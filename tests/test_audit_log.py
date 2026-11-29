"""P1-7：审计哈希链的追加、校验、篡改定位与租户隔离。"""
from __future__ import annotations

import json

import pytest


@pytest.fixture()
def audit(tmp_path, monkeypatch):
    from app import audit as mod

    monkeypatch.setattr(mod, "AUDIT_PATH", tmp_path / "audit.ndjson")
    monkeypatch.delenv("ST_AUDIT_HMAC_KEY", raising=False)
    return mod


def test_append_and_verify(audit):
    a = audit.record("/model/config", actor="admin", status=200, request_id="r1")
    b = audit.record("/review/decide", actor="admin", status=200, request_id="r2")
    assert a["seq"] == 1 and b["seq"] == 2
    assert b["prev_hash"] == a["hash"]

    chain = audit.verify()
    assert chain["ok"] is True
    assert chain["entries"] == 2
    assert len(audit.read()) == 2


def test_tamper_is_located(audit):
    audit.record("/model/config", actor="admin", status=200)
    audit.record("/review/decide", actor="admin", status=200)
    audit.record("/library/publish", actor="admin", status=200)

    lines = audit.path().read_text(encoding="utf-8").splitlines()
    obj = json.loads(lines[1])
    obj["status"] = 500
    lines[1] = json.dumps(obj, ensure_ascii=False)
    audit.path().write_text("\n".join(lines) + "\n", encoding="utf-8")

    chain = audit.verify()
    assert chain["ok"] is False
    assert chain["broken_at"] == 2
    assert chain["reason"] == "hash mismatch"


def test_deleted_entry_is_detected(audit):
    for _ in range(3):
        audit.record("/model/config", actor="admin", status=200)
    lines = audit.path().read_text(encoding="utf-8").splitlines()
    audit.path().write_text(lines[0] + "\n" + lines[2] + "\n", encoding="utf-8")
    chain = audit.verify()
    assert chain["ok"] is False
    assert chain["broken_at"] == 2


def test_hmac_mode(audit, monkeypatch):
    monkeypatch.setenv("ST_AUDIT_HMAC_KEY", "k")
    audit.record("/model/config", actor="admin", status=200)
    assert audit.verify()["ok"] is True

    lines = audit.path().read_text(encoding="utf-8").splitlines()
    obj = json.loads(lines[0])
    obj["actor"] = "someone-else"
    audit.path().write_text(json.dumps(obj, ensure_ascii=False) + "\n", encoding="utf-8")
    assert audit.verify()["ok"] is False


def test_tenant_gets_own_audit_file(audit, monkeypatch, tmp_path):
    from app import tenant

    monkeypatch.setattr(tenant, "TENANT_ROOT", tmp_path / "tenants")
    tok = tenant.set_current("alpha")
    try:
        audit.record("/model/config", actor="admin", status=200)
        target = tenant.db_path("alpha").parent / "audit.ndjson"
        assert target.exists()
        assert audit.path() == target
    finally:
        tenant.reset(tok)


def test_record_creates_missing_directories(audit, monkeypatch, tmp_path):
    monkeypatch.setattr(audit, "AUDIT_PATH", tmp_path / "no" / "such" / "dir" / "a.ndjson")
    assert audit.record("/x", actor="admin", status=200) is not None
    assert (tmp_path / "no" / "such" / "dir" / "a.ndjson").exists()
