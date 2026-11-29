"""P1-1 运维 API：租户创建/列表/详情/用量。"""
from __future__ import annotations

import sqlite3

import pytest


@pytest.fixture()
def tenant_env(tmp_path, monkeypatch):
    from app import tenant, tenant_admin
    from app.migrations import ensure_schema, open_for_migration

    monkeypatch.setattr(tenant, "TENANT_ROOT", tmp_path / "tenants")
    demo = tmp_path / "demo.db"
    conn = open_for_migration(demo)
    ensure_schema(conn)
    conn.execute("INSERT INTO people(openalex_id,name) VALUES('A1','甲')")
    conn.execute("INSERT INTO people(openalex_id,name) VALUES('A2','乙')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(tenant_admin, "DEMO_DB", demo)
    return tenant_admin


def test_create_list_and_info(tenant_env):
    out = tenant_env.create("alpha")
    assert out["id"] == "alpha"
    assert out["schema_version"] == 1
    assert out["people"] == 0
    assert tenant_env.info("alpha")["path"].endswith("alpha\\scholar.db") or \
        tenant_env.info("alpha")["path"].endswith("alpha/scholar.db")

    ids = [t["id"] for t in tenant_env.list_all()]
    assert ids == ["alpha"]


def test_create_from_demo(tenant_env):
    out = tenant_env.create("beta", from_demo=True)
    assert out["people"] == 2


def test_duplicate_and_invalid(tenant_env):
    tenant_env.create("gamma")
    with pytest.raises(FileExistsError):
        tenant_env.create("gamma")
    with pytest.raises(ValueError):
        tenant_env.create("../evil")


def test_month_spend(tenant_env):
    tenant_env.create("delta")
    from app import tenant

    path = tenant.db_path("delta")
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS llm_usage(id INTEGER PRIMARY KEY, uid TEXT, model TEXT, "
        "prompt_tokens INTEGER, completion_tokens INTEGER, cost_usd REAL, created_at REAL)")
    conn.execute("INSERT INTO llm_usage(uid,model,prompt_tokens,completion_tokens,cost_usd,created_at) "
                 "VALUES('u','m',1,1,0.25,?)", (__import__("time").time(),))
    conn.commit()
    conn.close()
    assert tenant_env.info("delta")["month_spend_usd"] == pytest.approx(0.25)


def test_api_endpoints(tenant_env):
    from app import api

    created = api.tenants_create({"id": "eps"})
    assert created["id"] == "eps"
    assert any(t["id"] == "eps" for t in api.tenants_list()["tenants"])
    assert api.tenant_detail("eps")["id"] == "eps"
    with pytest.raises(api.HTTPException) as exc:
        api.tenant_detail("nope")
    assert exc.value.status_code == 404
