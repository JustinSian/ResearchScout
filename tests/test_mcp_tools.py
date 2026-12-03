"""MCP 工具实现测试（依赖 demo 库，不测协议层）。

协议契约在 test_mcp.py；这里只验证工具返回的字段确实有值，
防止再次出现“字段名对不上、inst/works/cites 全是 null”的回归。
"""
from __future__ import annotations


def test_search_experts_returns_populated_fields():
    from app.mcp_server import _search_experts

    out = _search_experts("asthma", 3)
    assert out["count"] >= 1
    assert out["items"], "search_experts 没有返回任何专家"
    first = out["items"][0]
    assert first["name"], "name 为空"
    assert first["inst"], "inst 为空（字段映射错误）"
    assert first["works"] and first["works"] > 0, "works 为空（字段映射错误）"
    assert first["cites"] and first["cites"] > 0, "cites 为空（字段映射错误）"


def test_search_experts_caps_limit():
    from app.mcp_server import _search_experts

    out = _search_experts("asthma", 999)
    assert len(out["items"]) <= 20
