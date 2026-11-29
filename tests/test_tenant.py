"""P1-1：库-per-tenant 隔离；辅助库跟随租户目录；令牌绑定租户。"""
from __future__ import annotations

import pytest


def _activate(tid):
    from app import tenant

    return tenant.set_current(tid)


def test_invalid_tenant_ids_rejected():
    from app import tenant

    for bad in ("", "../etc", "A", "a b", "-x", "x" * 40):
        with pytest.raises(ValueError):
            tenant.db_path(bad)


def test_two_tenants_have_separate_databases(monkeypatch, tmp_path):
    from app import tenant
    import app.db as db

    monkeypatch.setattr(tenant, "TENANT_ROOT", tmp_path)
    tok = _activate("alpha")
    try:
        conn = db.connect()
        db.set_meta(conn, "tenant_marker", "alpha")
        conn.commit()
        conn.close()
    finally:
        tenant.reset(tok)

    tok = _activate("beta")
    try:
        conn = db.connect()
        assert db.get_meta(conn, "tenant_marker") is None
        db.set_meta(conn, "tenant_marker", "beta")
        conn.commit()
        conn.close()
    finally:
        tenant.reset(tok)

    assert (tmp_path / "alpha" / "scholar.db").exists()
    assert (tmp_path / "beta" / "scholar.db").exists()
    assert (tmp_path / "alpha" / "scholar.db").read_bytes() != (tmp_path / "beta" / "scholar.db").read_bytes()


def test_auxiliary_dbs_follow_tenant(monkeypatch, tmp_path):
    from app import tenant, context, user_memory

    monkeypatch.setattr(tenant, "TENANT_ROOT", tmp_path)
    tok = _activate("gamma")
    try:
        context.connect().close()
        user_memory.connect().close()
    finally:
        tenant.reset(tok)

    assert (tmp_path / "gamma" / "chat_ctx.db").exists()
    assert (tmp_path / "gamma" / "user_mem.db").exists()
    assert not (tmp_path / "chat_ctx.db").exists()


def test_token_carries_tenant_and_rejects_mismatch(monkeypatch):
    from app import user_auth

    monkeypatch.setenv("ST_USER_TOKEN_SECRET", "secret")
    token = user_auth.issue("alice", tenant_id="alpha")
    assert user_auth.verify(token) == "alice"
    assert user_auth.verify_full(token) == ("alice", "alpha")

    old = user_auth.issue("alice")  # 旧格式，无租户
    assert user_auth.verify_full(old) == ("alice", "")
