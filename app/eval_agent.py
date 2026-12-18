"""Agent 级评测：多轮对话 + 记忆依赖 + 工具选择 + 成本。

和 `eval_answers.py` 的区别：
  eval_answers  单轮、针对旧确定性链路
  本文件        走**新的 LLM Agent**（agent_llm.chat），多轮、跨会话记忆、追问

判定：
  must_any     回答里必须出现的片段（可多个同义写法）
  must_not     禁止出现（例如编造的数字）
  refused      是否应该拒答
  tools_any    期望调用过的工具（任一即可）
  memory       是否应该用上长期记忆（回答带"（已按你的长期记忆"或 remember 工具被调用）

汇总：通过率 / 工具命中 / 记忆使用率 / 平均轮数 / 成本 / p50 p95
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from pathlib import Path

from app.eval_scope import isolated_run

CASES_PATH = Path(__file__).resolve().parents[1] / "eval" / "agent_cases.jsonl"
NOTE_MARK = "（已按你的长期记忆"


def load_cases(path: Path | None = None) -> list[dict]:
    p = path or CASES_PATH
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def score_case(case: dict, results: list[dict]) -> dict:
    """纯函数：多轮结果里只看最后一轮，但工具是全部轮次的并集。"""
    last = results[-1] if results else {}
    text = (last.get("answer") or "")
    tools = [s.get("tool") for r in results for s in (r.get("steps") or r.get("plan") or [])]
    checks = {}
    exp = case.get("expect") or {}
    if exp.get("must_any"):
        checks["must_any_ok"] = not last.get("refused") and last.get("finish_reason") != "clarify" and any(w in text for w in exp["must_any"])
    if exp.get("must_not"):
        checks["must_not_ok"] = all(w not in text for w in exp["must_not"])
    if "refused" in exp:
        checks["refused_ok"] = bool(last.get("refused")) == bool(exp["refused"])
    if exp.get("tools_any"):
        if exp.get("refused") is not True:
            checks["evidence_ok"] = bool(last.get("citations")) and not last.get("refused")
        checks["tools_ok"] = any(t in exp["tools_any"] for t in tools)
    if exp.get("finish_reason"):
        want = exp["finish_reason"]
        want = [want] if isinstance(want, str) else list(want)
        checks["finish_ok"] = (last.get("finish_reason") or "") in want
    if exp.get("items_country_all"):
        from contextlib import closing
        from app.db import connect
        ids = {c["id"] for c in last.get("citations") or [] if c.get("kind")=="person" and c.get("id")}
        with closing(connect()) as conn:
            checks["all_countries_ok"] = bool(ids) and all(
                (row := conn.execute("SELECT country FROM people WHERE pid=? AND status='published'",(pid,)).fetchone())
                and row[0] in exp["items_country_all"] for pid in ids)
    if exp.get("items_country_any"):
        want = set(exp["items_country_any"])
        got = set()
        for ev in (last.get("evidence") or []):
            for it in (ev.get("items") or []):
                if it.get("country"):
                    got.add(str(it["country"]))
        checks["country_ok"] = bool(got & want)
    if exp.get("min_items") is not None:
        # 只要求"检索有结果"，不绑定具体人名：列表型答案的排序会抖，
        # 绑定某个人会把抖动误判成回归。
        n_items = sum(len(ev.get("items") or []) for ev in (last.get("evidence") or []))
        checks["min_items_ok"] = n_items >= int(exp["min_items"])
    if exp.get("memory"):
        noted = (NOTE_MARK in text) or bool(last.get("memory"))
        checks["memory_ok"] = noted
    passed = all(checks.values()) if checks else True
    return {"id": case.get("id"), "checks": checks, "passed": passed,
            "tools": tools, "chars": len(text),
            "cost": round(sum(float(r.get("cost_usd") or 0) for r in results), 6)}




@isolated_run
def run(cases: list[dict], log=print, repeat: int = 1) -> dict:
    from app import api, context, session_memory, user_memory
    def _reset_case(c, uid, sid):
        """清状态 + 重新执行 setup。只清不重建会把记忆类用例的前置条件抹掉。"""
        from app import memory_extract
        try:
            user_memory.clear(uid)
            session_memory.reset(sid)
            context.clear(sid)
        except Exception:
            pass
        for q in (c.get("setup_queries") or []):
            memory_extract.apply(uid, q, sid=sid)
        for f in (c.get("setup_facts") or []):
            try:
                user_memory.add_fact(uid, f["key"], f["value"], at=f.get("at"))
            except Exception:
                pass

    rows = []
    for c in cases:
        uid = f"eval-{c['id']}"
        sid = f"eval-{c['id']}-sid"
        _reset_case(c, uid, sid)
        t0 = time.perf_counter()
        results = []
        for q in (c.get("turns") or [c["q"]]):
            r = api._timed_supervise(q, uid=uid, sid=sid)
            results.append(r)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        row = score_case(c, results)
        row["ms"] = ms
        row["rounds"] = len(results)
        row["passed_once"] = row["passed"]
        # 多数投票：LLM 抖动会让单次结果不可靠（实测同一难例 2/3）
        if repeat > 1:
            votes = [row["passed_once"]]
            for _ in range(repeat - 1):
                _reset_case(c, uid, sid)   # 清状态 + 重建 setup，避免两件事互相污染
                res2 = [api._timed_supervise(q, uid=uid, sid=sid)
                        for q in (c.get("turns") or [c["q"]])]
                vote = score_case(c, res2)
                votes.append(vote["passed"])
                row["cost"] += vote["cost"]
            row["passed"] = sum(votes) * 2 > len(votes)
            row["votes"] = votes
        row["ms"] = round((time.perf_counter() - t0)*1000, 1)
        rows.append(row)
        flag = "✓" if row["passed"] else "✗"
        bad = [k for k, v in row["checks"].items() if not v]
        log(f"  {flag} {row['id']:<14} {row['rounds']} 轮 {row['ms']:>8.1f}ms "
            f"${row['cost']:.4f} " + ("" if not bad else "失败: " + ",".join(bad)))

    n = len(rows) or 1
    ms = [r["ms"] for r in rows]
    tool_cases = [r for r in rows if "tools_ok" in r["checks"]]
    memory_cases = [r for r in rows if "memory_ok" in r["checks"]]
    summary = {
        "cases": len(rows),
        "pass_rate": round(sum(r["passed"] for r in rows) / n, 4),
        "tool_hit": round(sum(1 for r in tool_cases if r["checks"]["tools_ok"]) / max(1,len(tool_cases)), 4),
        "memory_use": round(sum(1 for r in memory_cases if r["checks"]["memory_ok"]) / max(1, len(memory_cases)), 4),
        "rounds_mean": round(sum(r["rounds"] for r in rows) / n, 2),
        "cost_usd": round(sum(r["cost"] for r in rows), 6),
        "latency_p50": round(statistics.median(ms), 1) if ms else 0,
        "latency_p95": round(sorted(ms)[max(0, math.ceil(n * 0.95) - 1)], 1) if ms else 0,
        "failed": [r["id"] for r in rows if not r["passed"]],
    }
    return {"summary": summary, "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--with-discovery", action="store_true", help="在临时语料副本上评测真实 OpenAlex 补库")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--file", default="", help="指定用例文件（默认 eval/agent_cases.jsonl）")
    ap.add_argument("--all", action="store_true", help="合并简单用例 + 难例")
    ap.add_argument("--repeat", type=int, default=1, help="每个用例重复次数，取多数")
    a = ap.parse_args()
    if a.file:
        cases = load_cases(Path(a.file))
    elif a.all:
        cases = load_cases() + load_cases(CASES_PATH.parent / "agent_hard.jsonl")
    else:
        cases = load_cases()
    if a.limit:
        cases = cases[:a.limit]
    res = run(cases, log=(lambda *_: None) if a.json else print, repeat=a.repeat, with_discovery=a.with_discovery)
    s = res["summary"]
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
        return
    print()
    print(f"  通过率 {s['pass_rate']:.0%}（{round(s['pass_rate']*s['cases'])}/{s['cases']}）"
          f" · 工具命中 {s['tool_hit']:.0%} · 记忆使用 {s['memory_use']:.0%}")
    print(f"  平均轮数 {s['rounds_mean']} · 成本 ${s['cost_usd']:.4f}"
          f" · p50 {s['latency_p50']}ms / p95 {s['latency_p95']}ms")
    if s["failed"]:
        print("  未通过：" + ", ".join(s["failed"]))


if __name__ == "__main__":
    main()
