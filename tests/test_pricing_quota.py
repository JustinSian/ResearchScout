"""P1-2：模型→价格映射、用量记账、月度预算闸门。"""
from __future__ import annotations

import sqlite3

import pytest


def test_model_price_mapping():
    from app import pricing

    assert pricing.lookup("gpt-4o") == (2.50, 10.00)
    assert pricing.lookup("gpt-4o-mini-2024") == (0.15, 0.60)
    assert pricing.lookup("claude-sonnet-4-20250514") == (3.00, 15.00)
    assert pricing.lookup("unknown-model") == pricing.DEFAULT


def test_llm_price_follows_model_and_env(monkeypatch):
    from app import llm

    monkeypatch.setattr(llm, "_ENV_LOADED", True)
    monkeypatch.delenv("LLM_PRICE_INPUT", raising=False)
    monkeypatch.delenv("LLM_PRICE_OUTPUT", raising=False)
    monkeypatch.setenv("LLM_MODEL", "gpt-4o")
    assert llm.price_input() == 2.50
    assert llm.price_output() == 10.00

    monkeypatch.setenv("LLM_PRICE_INPUT", "0.01")
    assert llm.price_input() == 0.01


@pytest.fixture()
def usage_db(monkeypatch, tmp_path):
    import app.db as db
    from app import usage

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "usage.db")
    monkeypatch.setattr(usage, "_unavailable", False)
    yield usage
    usage.set_uid("")


def test_usage_record_and_spend(usage_db):
    usage = usage_db
    usage.set_uid("alice")
    usage.record("gpt-4o", 1000, 100, 0.0035)
    usage.record("gpt-4o", 2000, 200, 0.0070)
    usage.set_uid("bob")
    usage.record("gpt-4o", 1000, 100, 0.0035)

    assert usage.spent("alice") == pytest.approx(0.0105)
    assert usage.spent(None) == pytest.approx(0.014)
    assert len(usage.recent("alice")) == 2


def test_usage_ignores_previous_months(usage_db):
    usage = usage_db
    from app import db

    usage.set_uid("alice")
    usage.record("gpt-4o", 1000, 100, 1.0)
    conn = db.connect()
    conn.execute(
        "INSERT INTO llm_usage(uid,model,prompt_tokens,completion_tokens,cost_usd,created_at) "
        "VALUES('alice','gpt-4o',0,0,99.0,?)",
        (usage.month_start() - 86400 * 40,),
    )
    conn.commit()
    conn.close()
    assert usage.spent("alice") == pytest.approx(1.0)


def test_quota_blocks_when_budget_exhausted(monkeypatch):
    from app import quota

    monkeypatch.setenv("ST_MONTHLY_BUDGET_USD", "0.01")
    monkeypatch.setattr(quota.usage, "spent", lambda uid=None, since=None: 0.02)
    info = quota.check("alice")
    assert info["blocked"] is True
    assert "个人预算" in info["reason"]


def test_quota_soft_threshold(monkeypatch):
    from app import quota

    monkeypatch.setenv("ST_MONTHLY_BUDGET_USD", "1.00")
    monkeypatch.delenv("ST_TENANT_MONTHLY_BUDGET_USD", raising=False)
    monkeypatch.setattr(quota.usage, "spent", lambda uid=None, since=None: 0.85)
    info = quota.check("alice")
    assert info["blocked"] is False
    assert info["soft"] is True


def test_quota_gate_raises_402(monkeypatch):
    from app import api

    monkeypatch.setattr(api.quota, "check", lambda uid: {"blocked": True, "reason": "预算用尽", "soft": False})
    with pytest.raises(api.HTTPException) as exc:
        api._quota_gate("alice")
    assert exc.value.status_code == 402
