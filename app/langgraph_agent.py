"""LangGraph 版 LLM Agent（可选，不替换默认自研循环）。

为什么保留两份实现：
- 默认的 `agent_llm.run()` 是自研循环，控制预算、强制收尾、拒答守卫，行为可预测；
- 这里用 LangGraph 的 `create_react_agent` 做一份**对照实现**，证明同一组工具
  可以挂到标准 Agent 框架上，方便面试时讲“框架 vs 自研”的取舍。

说明：classic 路径（`app/agent.py`）本来就用 LangGraph 的
`planner → execute → compose` 图；本文件补的是 **LLM 工具循环** 的图版本。

运行：
  pip install -r requirements-langgraph.txt
  python -m app.langgraph_agent "帮我找几位研究哮喘的专家"

依赖是可选的：不装 `langchain-openai` 时，默认应用完全不受影响。
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

SYSTEM = (
    "你是 ResearchScout，一个学术专家发现助手。"
    "需要专家信息时必须调用工具，不要凭常识编造；"
    "工具没有返回结果时，明确说“库里没有找到”。"
)

# 只暴露只读工具；写操作（remember 等）不交给 LangGraph 版本，避免两套记忆语义打架。


def _tool_find_expert(query: str, limit: int = 5) -> str:
    """按研究主题或自然语言找专家，返回姓名/单位/被引/论文数。"""
    from app.agent import tool_find_expert
    return json.dumps(tool_find_expert(query=query, limit=limit), ensure_ascii=False)


def _tool_profile(pid: int) -> str:
    """按 pid 查专家画像：单位、被引、论文数、研究方向。"""
    from app.agent import tool_profile
    return json.dumps(tool_profile(pid=pid), ensure_ascii=False)


def _tool_works(query: str, limit: int = 5) -> str:
    """按主题找论文，返回标题、年份、被引与作者。"""
    from app.agent import tool_works
    return json.dumps(tool_works(query=query, limit=limit), ensure_ascii=False)


def _tool_collaborators(pid: int, limit: int = 10) -> str:
    """查一位专家的合作者，按共同论文数排序。"""
    from app.agent import tool_collaborators
    return json.dumps(tool_collaborators(pid=pid, limit=limit), ensure_ascii=False)


def _build_tools():
    from langchain_core.tools import tool
    return [
        tool("find_expert", _tool_find_expert),
        tool("profile", _tool_profile),
        tool("works", _tool_works),
        tool("collaborators", _tool_collaborators),
    ]


def build_agent():
    """构造 LangGraph ReAct agent；未配置模型时抛 RuntimeError。"""
    from app import llm

    if not llm.configured():
        raise RuntimeError("LLM 未配置：先设置 LLM_API_KEY")

    from langchain_openai import ChatOpenAI
    from langgraph.prebuilt import create_react_agent

    model = ChatOpenAI(
        model=llm.model(),
        api_key=llm.api_key(),
        base_url=llm.base_url(),
        temperature=0,
        timeout=60,
        max_retries=1,
    )
    return create_react_agent(model, _build_tools(), prompt=SYSTEM)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict):
                parts.append(str(p.get("text") or p.get("content") or ""))
            else:
                parts.append(str(p))
        return "".join(parts)
    return str(content or "")


def run(query: str) -> dict:
    """跑一次 LangGraph Agent，返回与项目其它接口相近的结构。"""
    agent = build_agent()
    out = agent.invoke(
        {"messages": [{"role": "user", "content": query}]},
        config={"recursion_limit": 12},
    )
    messages = out.get("messages") or []
    steps = []
    for m in messages:
        for call in (getattr(m, "tool_calls", None) or []):
            steps.append({"tool": call.get("name"), "args": call.get("args")})
    answer = _content_text(messages[-1].content) if messages else ""
    return {"ok": True, "engine": "langgraph", "answer": answer,
            "steps": steps, "messages": len(messages)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LangGraph 版 ResearchScout Agent")
    ap.add_argument("query", help="自然语言问题")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = ap.parse_args(argv)
    try:
        out = run(args.query)
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(out["answer"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
