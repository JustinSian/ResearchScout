"""P0-10：base_url 只能指向公网；内网/回环/元数据地址必须拒绝。"""
from __future__ import annotations

import pytest


def test_rejects_loopback_and_private():
    from app import netguard

    for url in ("http://127.0.0.1:8020/v1", "http://localhost:8020/v1",
                "http://10.0.0.1/v1", "http://192.168.1.1/v1",
                "http://169.254.169.254/latest/meta-data", "http://[::1]:8020/v1"):
        with pytest.raises(netguard.UnsafeURLError):
            netguard.check_url(url)


def test_rejects_non_http():
    from app import netguard

    with pytest.raises(netguard.UnsafeURLError):
        netguard.check_url("file:///etc/passwd")


def test_public_literal_allowed():
    from app import netguard

    assert netguard.check_url("https://93.184.216.34/v1") == "https://93.184.216.34/v1"


def test_allowlist_permits_trusted_internal(monkeypatch):
    from app import netguard

    monkeypatch.setenv("ST_MODEL_HOST_ALLOWLIST", "127.0.0.1")
    assert netguard.check_url("http://127.0.0.1:8020/v1") == "http://127.0.0.1:8020/v1"


def test_model_config_validate_blocks_ssrf(monkeypatch):
    from app import model_config

    monkeypatch.delenv("ST_MODEL_HOST_ALLOWLIST", raising=False)
    ok, why = model_config.validate({"base_url": "http://169.254.169.254/v1"})
    assert ok is False
    assert "不安全" in why


def test_llm_refuses_unsafe_base_without_network(monkeypatch):
    from app import llm

    monkeypatch.setattr(llm, "_ENV_LOADED", True)
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_BASE_URL", "http://10.0.0.1/v1")
    monkeypatch.delenv("ST_MODEL_HOST_ALLOWLIST", raising=False)
    out = llm.chat_json("sys", "user")
    assert out["ok"] is False
    assert "不安全" in out["error"]
    assert out["ms"] == 0
