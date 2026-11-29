"""P0-3/P0-4：uid 绑定令牌、限流键从令牌取 uid。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture()
def token_env(monkeypatch):
    from app import user_auth

    monkeypatch.setenv("ST_USER_TOKEN_SECRET", "test-secret")
    return user_auth


def test_issue_and_verify_roundtrip(token_env):
    token = token_env.issue("alice")
    assert token_env.verify(token) == "alice"


def test_tampered_token_rejected(token_env):
    token = token_env.issue("alice")
    bad = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    assert token_env.verify(bad) is None
    assert token_env.verify(token + "x") is None


def test_expired_token_rejected(token_env, monkeypatch):
    token = token_env.issue("alice", ttl=60)
    monkeypatch.setattr(token_env.time, "time", lambda: 10 ** 12)
    assert token_env.verify(token) is None


def test_disabled_when_no_secret(monkeypatch):
    from app import user_auth

    monkeypatch.delenv("ST_USER_TOKEN_SECRET", raising=False)
    assert user_auth.enabled() is False
    with pytest.raises(RuntimeError):
        user_auth.issue("alice")
    assert user_auth.verify("anything") is None


def _req(headers=None, host="9.9.9.9", proxy=False):
    from types import SimpleNamespace

    return SimpleNamespace(headers=headers or {}, client=SimpleNamespace(host=host),
                           state=SimpleNamespace())


def test_resolve_uid_requires_token_when_enabled(token_env):
    from app import api

    with pytest.raises(api.HTTPException) as exc:
        api._resolve_uid(_req(), "alice")
    assert exc.value.status_code == 401

    token = token_env.issue("bob")
    assert api._resolve_uid(_req({"x-user-token": token}), "alice") == "bob"


def test_anonymous_uid_allowed_when_enabled(token_env):
    from app import api

    assert api._resolve_uid(_req(), "") == ""


def test_resolve_uid_falls_back_when_disabled(monkeypatch):
    from app import api

    monkeypatch.delenv("ST_USER_TOKEN_SECRET", raising=False)
    assert api._resolve_uid(_req(), "alice") == "alice"


def test_rate_key_uses_uid_then_trusted_ip(token_env, monkeypatch):
    from app import api

    token = token_env.issue("alice")
    assert api._rate_key(_req({"x-user-token": token})) == "u:alice"

    monkeypatch.setenv("ST_TRUST_PROXY", "1")
    assert api._rate_key(_req({"x-forwarded-for": "203.0.113.7, 10.0.0.1"})) == "ip:203.0.113.7"
