"""LangGraph 可选适配层测试：不调用真实 LLM，只验证工具契约与构建前置条件。"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("langchain_openai")
pytest.importorskip("langgraph.prebuilt")


def test_tools_are_named_and_callable():
    from app.langgraph_agent import _build_tools

    tools = {t.name: t for t in _build_tools()}
    assert set(tools) == {"find_expert", "profile", "works", "collaborators"}
    out = json.loads(tools["find_expert"].invoke({"query": "asthma", "limit": 2}))
    assert out["items"], "find_expert 没有返回结果"
    assert out["items"][0]["cites"] > 0, "字段映射错误：cites 为空"


def test_build_agent_requires_key(monkeypatch):
    from app import llm
    from app.langgraph_agent import build_agent

    monkeypatch.setattr(llm, "configured", lambda: False)
    with pytest.raises(RuntimeError):
        build_agent()
