"""P0-9：密钥不落 model_config.json；支持文件热轮换；status 不回显。"""
from __future__ import annotations

import json
import os


def _isolate(monkeypatch, tmp_path):
    import app.llm as llm
    import app.model_config as mc
    import app.secrets_store as ss

    monkeypatch.setattr(mc, "CONFIG_PATH", tmp_path / "model_config.json")
    monkeypatch.setattr(ss, "SECRETS_PATH", tmp_path / "secrets.json")
    monkeypatch.setattr(ss, "_cache", None)
    monkeypatch.setattr(ss, "_cache_mtime", None)
    monkeypatch.setattr(llm, "_ENV_LOADED", True)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    return llm, mc, ss


def test_save_keeps_key_out_of_config(monkeypatch, tmp_path):
    llm, mc, ss = _isolate(monkeypatch, tmp_path)
    mc.save({"model": "deepseek-flash", "api_key": "sk-SECRET-1234567890"})

    raw = (tmp_path / "model_config.json").read_text(encoding="utf-8")
    assert "sk-SECRET" not in raw
    assert "api_key" not in json.loads(raw)
    assert ss.get() == "sk-SECRET-1234567890"
    assert llm.api_key() == "sk-SECRET-1234567890"

    view = mc.status()
    assert view["has_key"] is True
    assert "sk-SECRET" not in json.dumps(view)


def test_legacy_plaintext_key_is_migrated(monkeypatch, tmp_path):
    llm, mc, ss = _isolate(monkeypatch, tmp_path)
    (tmp_path / "model_config.json").write_text(
        json.dumps({"model": "m", "api_key": "sk-LEGACY-0000000000"}), encoding="utf-8")

    assert mc.load()["model"] == "m"
    raw = (tmp_path / "model_config.json").read_text(encoding="utf-8")
    assert "sk-LEGACY" not in raw
    assert "api_key" not in json.loads(raw)
    assert ss.get() == "sk-LEGACY-0000000000"


def test_hot_rotation_without_restart(monkeypatch, tmp_path):
    llm, mc, ss = _isolate(monkeypatch, tmp_path)
    mc.save({"api_key": "sk-OLD-1111111111"})
    assert llm.api_key() == "sk-OLD-1111111111"

    # 模拟运维直接替换 secrets 文件（进程不重启）
    (tmp_path / "secrets.json").write_text(
        json.dumps({"llm_api_key": "sk-NEW-2222222222"}), encoding="utf-8")
    os.utime(tmp_path / "secrets.json", None)
    assert llm.api_key() == "sk-NEW-2222222222"


def test_env_wins_over_file(monkeypatch, tmp_path):
    llm, mc, ss = _isolate(monkeypatch, tmp_path)
    mc.save({"api_key": "sk-FILE-3333333333"})
    monkeypatch.setenv("LLM_API_KEY", "sk-ENV-4444444444")
    assert llm.api_key() == "sk-ENV-4444444444"
