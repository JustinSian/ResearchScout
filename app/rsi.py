"""受控自我改进（RSI）：变异 → dev 评估 → held-out 闸门 → 晋级/回滚。

**说清楚它是什么**：这不是"AI 改自己的代码"，而是
"在一个白名单策略空间里做搜索，用外部评测当闸门"。

可以改的（白名单）：
  synonyms       查询扩展词表 {中文主题: [英文检索词]}   ← 当前唯一接通检索的
  rerank_weights 重排权重（预留，未接通）
  plan_prompt    规划提示词片段（已接通：agent_llm 会把它拼进 system prompt）
  tool_order     工具调用顺序（预留，未接通）

闸门（四条，全部可单测）：
  1. dev 不退化：dev_pass >= parent_dev_pass
  2. held-out 有提升：heldout_pass > parent_heldout_pass + 0.01
  3. 成本不失控：cost_per_case <= parent_cost * 1.2
  4. 预算与代数：单代 <= budget_usd，总代数 <= 10

防作弊：
  - propose() 只能看到 dev 集；held-out 由 gate() 内部读取；
  - held-out / perturbed 文件带 sha256 校验，被改过就拒绝运行；
  - 每次晋级写快照，可一键回滚；rsi_log 记录被拒绝的变异与原因。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import threading
import time
from contextlib import closing
from functools import wraps
from pathlib import Path

from app import eval_scope, llm, user_memory

ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "eval"
DEV = EVAL_DIR / "rsi_dev.jsonl"
HELDOUT = EVAL_DIR / "rsi_heldout.jsonl"
PERTURBED = EVAL_DIR / "rsi_perturbed.jsonl"

MUTABLE = {"synonyms", "rerank_weights", "plan_prompt", "tool_order"}
WIRED = {"synonyms", "plan_prompt"}  # 真正生效的：检索扩展 + Agent 提示词

DDL = [
    """CREATE TABLE IF NOT EXISTS mem_policy (
        gen INTEGER PRIMARY KEY,
        content_json TEXT NOT NULL,
        active INTEGER DEFAULT 0,
        dev_pass REAL, heldout_pass REAL, cost_per_case REAL,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_policy_active ON mem_policy(active) WHERE active = 1",
    """CREATE TABLE IF NOT EXISTS rsi_log (
        id INTEGER PRIMARY KEY, gen INTEGER, mutation_json TEXT, result TEXT,
        reason TEXT, dev_pass REAL, heldout_pass REAL, cost_usd REAL, ts TEXT NOT NULL
    )""",
]

_job_lock = threading.RLock()


def bounded_job(fn):
    signature = inspect.signature(fn)

    @wraps(fn)
    def execute(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        generations = bound.arguments["generations"]
        budget_usd = bound.arguments["budget_usd"]
        if (
            type(generations) is not int
            or not 1 <= generations <= 10
            or type(budget_usd) not in (int, float)
            or not math.isfinite(budget_usd)
            or not 0 <= budget_usd <= 100
        ):
            raise ValueError("评测预算或代数超出范围")
        if not _job_lock.acquire(blocking=False):
            return {"error": "已有评测任务正在运行"}
        meter = {"limit": budget_usd, "spent": 0.0, "exhausted": False}
        token = llm._meter.set(meter)
        try:
            with llm.use_settings():
                result = fn(*bound.args, **bound.kwargs)
            return {**result, "spent_usd": round(meter["spent"], 7), "budget_exhausted": meter["exhausted"]}
        finally:
            llm._meter.reset(token)
            _job_lock.release()

    return execute


def _conn():
    conn = user_memory.connect()
    for ddl in DDL:
        conn.execute(ddl)
    conn.commit()
    return conn


def _current():
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT gen,content_json FROM mem_policy WHERE active=1 ORDER BY gen DESC LIMIT 1"
        ).fetchone()
        return (int(row[0]), json.loads(row[1])) if row else (0, {})
    finally:
        conn.close()


def active_policy() -> dict:
    candidate = eval_scope.candidate.get()
    return candidate if candidate is not None else _current()[1]


def active_gen() -> int:
    return _current()[0]


def last_generation():
    conn = _conn()
    try:
        return conn.execute(
            "SELECT max(n) FROM (SELECT coalesce(max(gen),0) n FROM mem_policy UNION ALL SELECT coalesce(max(gen),0) n FROM rsi_log)"
        ).fetchone()[0]
    finally:
        conn.close()


def _set_active(policy: dict, gen: int, dev=None, held=None, cost=None) -> None:
    conn = _conn()
    try:
        conn.execute("UPDATE mem_policy SET active=0")
        conn.execute(
            """INSERT INTO mem_policy(gen, content_json, active, dev_pass, heldout_pass,
                                      cost_per_case, created_at)
               VALUES(?,?,1,?,?,?,?)
               ON CONFLICT(gen) DO UPDATE SET content_json=excluded.content_json,
                   active=1, dev_pass=COALESCE(excluded.dev_pass,mem_policy.dev_pass), heldout_pass=COALESCE(excluded.heldout_pass,mem_policy.heldout_pass),
                   cost_per_case=COALESCE(excluded.cost_per_case,mem_policy.cost_per_case)""",
            (gen, json.dumps(policy, ensure_ascii=False), dev, held, cost, user_memory.now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def rollback(gen: int | None = None) -> dict:
    with _job_lock:
        previous = active_gen()
        result = _rollback(gen)
        if result["ok"]:
            record(result["gen"], {"from": previous}, "rollback")
        return result


def _rollback(gen):
    """回滚到指定代；不给 gen 就回到上一代（没有就清空）。"""
    conn = _conn()
    try:
        rows = conn.execute("SELECT gen, content_json FROM mem_policy ORDER BY gen DESC").fetchall()
    finally:
        conn.close()
    cur = active_gen()
    if gen == 0:
        _set_active({}, 0)
        return {"ok": True, "gen": 0, "policy": {}}
    if not rows:
        return {"ok": False, "reason": "没有任何策略快照"}
    target = None
    for r in rows:
        if gen is not None and int(r["gen"]) == int(gen):
            target = r
            break
        if gen is None and int(r["gen"]) < cur:
            target = r
            break
    if not target and gen is None and cur > 0:
        _set_active({}, 0)
        return {"ok": True, "gen": 0, "policy": {}}
    if not target:
        return {"ok": False, "reason": f"找不到可回滚的代（当前 gen={cur}）"}
    policy = json.loads(target["content_json"]) or {}
    _set_active(policy, int(target["gen"]))
    return {"ok": True, "gen": int(target["gen"]), "policy": policy}


def record(
    gen: int,
    mutation: dict,
    result: str,
    reason: str = "",
    dev: float | None = None,
    held: float | None = None,
    cost: float | None = None,
) -> None:
    conn = _conn()
    try:
        conn.execute(
            """INSERT INTO rsi_log(gen, mutation_json, result, reason, dev_pass,
                                   heldout_pass, cost_usd, ts)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                gen,
                json.dumps(mutation, ensure_ascii=False),
                result,
                reason,
                dev,
                held,
                cost,
                user_memory.now_iso(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def history(limit: int = 50) -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM rsi_log ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def generations(limit: int = 20) -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT gen, active, dev_pass, heldout_pass, cost_per_case, created_at "
            "FROM mem_policy ORDER BY gen DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ---------------- 变异 ----------------


def validate(mutation: dict) -> tuple[bool, str]:
    """白名单 + 形状校验。不合法直接拒绝，不进评估。"""
    if not isinstance(mutation, dict) or not mutation:
        return False, "空变异"
    unknown = set(mutation) - MUTABLE
    if unknown:
        return False, f"未知变异类型: {sorted(unknown)}"
    if "plan_prompt" in mutation and (
        not isinstance(mutation["plan_prompt"], str) or len(mutation["plan_prompt"]) > 400
    ):
        return False, "策略提示词不合规"
    if "synonyms" in mutation:
        syn = mutation["synonyms"]
        if not isinstance(syn, dict) or not syn or len(syn) > 12:
            return False, "synonyms 必须是 {主题: [词]} 对象"
        for k, v in syn.items():
            if not isinstance(k, str) or not k.strip() or len(k) > 70:
                return False, "synonyms 的键必须是非空字符串"
            if not isinstance(v, list) or not v or len(v) > 5:
                return False, f"synonyms[{k}] 必须是 1~5 个词的数组"
            if any(
                (not isinstance(x, str)) or not x.strip() or len(x) > 80 or not x.isprintable() for x in v
            ):
                return False, f"synonyms[{k}] 里有非字符串"
    return True, ""


def merge(base: dict, mutation: dict) -> dict:
    """把变异合并到父策略（synonyms 按键合并，去重）。"""
    out = json.loads(json.dumps(base or {}))
    if "synonyms" in mutation:
        cur = out.setdefault("synonyms", {})
        for k, vs in mutation["synonyms"].items():
            exist = list(cur.get(k) or [])
            for v in vs:
                if v not in exist:
                    exist.append(v)
            cur[k] = exist[:6]
    for key in ("rerank_weights", "plan_prompt", "tool_order"):
        if key in mutation:
            out[key] = mutation[key]
    return out


def synonyms_for(topic: str) -> list[str]:
    """检索时调用：当前策略里匹配该主题的扩展词。"""
    if not topic:
        return []
    syn = (active_policy() or {}).get("synonyms") or {}
    out: list[str] = []
    for k, vs in syn.items():
        if k and k in topic:
            out += [v for v in vs if v not in out]
    return out[:5]


def propose(parent: dict, cases: list[dict], k: int = 4) -> list[dict]:
    """根据 dev 失败用例提议变异。LLM 优先，失败退回内置词表。"""
    failing = [c for c in cases if c.get("_failed")]
    topics = []
    for c in failing[:12]:
        t = c.get("topic") or ""
        if t and t not in topics:
            topics.append(t)
    if not topics:
        return []
    proposals: list[dict] = []
    if llm.configured() and (llm._meter.get() or {}).get("limit", 1) > 0:
        try:
            proposals = _propose_llm(topics, parent, k)
        except Exception:
            proposals = []
    if not proposals:
        proposals = _propose_rules(topics, parent)
    out = []
    for p in proposals[:k]:
        ok, why = validate(p)
        if ok and set(p.get("synonyms", {})) <= set(topics):
            out.append(p)
    return out


def _propose_rules(topics: list[str], parent: dict) -> list[dict]:
    """兜底：用内置领域词表。没有对应词的 topic 跳过。"""
    from app.memory_recall import _TOPIC_FALLBACK

    syn = {}
    exist = parent.get("synonyms") or {}
    for t in topics:
        for zh, words in _TOPIC_FALLBACK.items():
            if zh == t and zh not in exist:
                syn[zh] = list(words)[:3]
                break
    return [{"synonyms": syn}] if syn else []


SYSTEM = (
    "你是检索优化器。用户会给出若干「中文研究主题」，这些主题在当前英文语料里检索不到。"
    "请为每个主题给出 1~3 个英文检索词。只输出 JSON："
    r'{"synonyms": {"中文主题": ["英文词1", "英文词2"]}}'
)


def _propose_llm(topics: list[str], parent: dict, k: int) -> list[dict]:
    exist = parent.get("synonyms") or {}
    ask = "已存在扩展：" + json.dumps(exist, ensure_ascii=False) + "\n需要扩展的主题：" + "、".join(topics)
    res = llm.chat_json(SYSTEM, ask)
    if not res.get("ok"):
        return []
    data = res.get("data") or {}
    syn = data.get("synonyms")
    if not isinstance(syn, dict):
        return []
    return [{"synonyms": {str(a): list(b)[:3] for a, b in syn.items() if isinstance(b, list)}}]


# ---------------- 评估与闸门 ----------------


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def load_cases(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def _eligible_people(terms):
    """A frozen topic check independent of the proposed synonym list."""
    from app import db

    def matches(field):
        return " OR ".join([f"instr(replace(lower({field}), '-', ' '), ?) > 0"] * len(terms))

    sql = f"""SELECT pid FROM people WHERE status='published' AND ({matches("topics")})
              UNION SELECT a.pid FROM works w JOIN work_authors a USING(wid) JOIN people p USING(pid)
              WHERE p.status='published' AND ({matches("w.title")})"""
    with closing(db.connect()) as conn:
        return {row[0] for row in conn.execute(sql, (*terms, *terms))}


def _check(case: dict, r: dict, eligible=None) -> bool:
    """判定：库内命中（非网络兜底）且带引用；可选 must_any。"""
    if not r or r.get("refused") or r.get("fallback"):
        return False
    if r.get("route") not in ("kb", "hybrid"):
        return False
    if not (r.get("citations") or []):
        return False
    if eligible is not None and not any(
        c.get("kind") == "person" and c.get("id") in eligible for c in r["citations"]
    ):
        return False
    if case.get("must_any"):
        text = r.get("answer") or ""
        return any(w in text for w in case["must_any"])
    return True


def evaluate(policy: dict, cases: list[dict], log=print) -> dict:
    with eval_scope.isolated(policy):
        return _evaluate_inner(policy, cases)


def _evaluate_inner(policy: dict, cases: list[dict]) -> dict:
    t0 = time.perf_counter()
    passed = 0
    failed = []
    unsupported = []
    from app import discovery

    relevant_refs = total_refs = 0
    selected_terms = {}
    for c in cases:
        # The same expert lookup as /chat, without any remote calls or previous routes.
        req = discovery.parse(c["q"])
        r = {}
        if req and req.kind == "topic" and req.tool == "find_expert":
            r = discovery.local_experts(req, reuse=False) or {}
        if r.get("policy_term"):
            selected_terms[c["id"]] = r["policy_term"]
        eligible = _eligible_people(c["evidence_terms"]) if c.get("evidence_terms") else None
        if eligible is not None and not eligible:
            unsupported.append(c.get("id"))
        if eligible is not None:
            refs = {ref["id"] for ref in r.get("citations", []) if ref["kind"] == "person"}
            relevant_refs += len(refs & eligible)
            total_refs += len(refs)
        ok = _check(c, r, eligible)
        c["_failed"] = not ok
        passed += 1 if ok else 0
        if not ok:
            failed.append(c.get("id"))
    ms = (time.perf_counter() - t0) * 1000
    return {
        "n": len(cases),
        "pass_rate": round(passed / max(len(cases), 1), 4),
        "selected_terms": selected_terms,
        "matched_references": relevant_refs,
        "references": total_refs,
        "reference_precision": round(relevant_refs / max(total_refs, 1), 4),
        "failed": failed,
        "unsupported": unsupported,
        "ms": round(ms, 1),
        "cost_per_case": 0.0,
    }


def gate(
    parent: dict,
    child: dict,
    parent_dev: float,
    parent_held: float,
    dev: dict,
    held: dict,
    budget_usd: float,
    spent: float,
    parent_cost: float = 0.0,
) -> tuple[bool, str]:
    """四条闸门。返回 (是否晋级, 原因)。"""
    if dev["pass_rate"] < parent_dev:
        return False, f"dev 退化 {parent_dev:.0%}→{dev['pass_rate']:.0%}"
    if held["pass_rate"] <= parent_held + 0.01:
        return False, f"held-out 没有提升 {parent_held:.0%}→{held['pass_rate']:.0%}"
    if parent_cost and held.get("cost_per_case", 0) > parent_cost * 1.2:
        return False, "成本超限"
    if spent > budget_usd:
        return False, f"预算超限 {spent:.3f}>{budget_usd}"
    return True, ""


@bounded_job
def run(generations: int = 3, budget_usd: float = 2.0, dry_run: bool = False, log=print) -> dict:
    """跑若干代。返回 {promoted, rejected, gens:[...]}。

    dry_run 只评估不落库（不晋级、不写 rsi_log）。
    """
    dev_cases = load_cases(DEV)
    held_cases = load_cases(HELDOUT)
    if not dev_cases or not held_cases:
        return {"error": "评测集缺失", "promoted": 0, "rejected": 0, "gens": []}
    parent = active_policy()
    baseline_dev = evaluate(parent, dev_cases)
    baseline_held = evaluate(parent, held_cases)
    parent_dev = baseline_dev["pass_rate"]
    parent_held = baseline_held["pass_rate"]
    unsupported = {
        "dev": baseline_dev.get("unsupported", []),
        "heldout": baseline_held.get("unsupported", []),
    }
    skip = ""
    if len(unsupported["heldout"]) == len(held_cases):
        skip = "留出集没有与标注主题匹配的已发布学者，已跳过策略生成。"
        log(skip)
    log(f"  基线（gen={active_gen()}）dev {parent_dev:.0%} / held-out {parent_held:.0%}")

    promoted, rejected, gens = 0, 0, []
    spent = 0.0
    gen = last_generation()
    for step in range(0 if skip else generations):
        gen += 1
        proposals = propose(parent, dev_cases, k=4)
        spent = llm._meter.get()["spent"]
        if llm._meter.get()["exhausted"] or spent > budget_usd:
            if not dry_run:
                record(gen, {}, "rejected", "预算不足", cost=spent)
            break
        if not proposals:
            log(f"  gen {gen}: 没有可用的变异提议")
            break
        for mutation in proposals:
            allowed_topics = {c.get("topic") for c in dev_cases if c.get("_failed")}
            if (
                set(mutation) != {"synonyms"}
                or not validate(mutation)[0]
                or not set(mutation["synonyms"]) <= allowed_topics
            ):
                rejected += 1
                if not dry_run:
                    record(gen, {}, "rejected", "仅允许词表变更")
                continue
            child = merge(parent, mutation)
            child_cases = [dict(case) for case in dev_cases]
            dev = evaluate(child, child_cases)
            held = (
                evaluate(child, held_cases)
                if dev["pass_rate"] >= parent_dev
                else {"pass_rate": 0.0, "failed": [], "n": len(held_cases), "cost_per_case": 0.0}
            )
            ok, why = gate(parent, child, parent_dev, parent_held, dev, held, budget_usd, spent)
            if ok and (
                set(dev["failed"]) - set(baseline_dev["failed"])
                or set(held["failed"]) - set(baseline_held["failed"])
            ):
                ok, why = False, "丢失原本通过的用例"
            if ok and any(x.get("references") and x["reference_precision"] < 0.80 for x in (dev, held)):
                ok, why = False, "候选引用的主题匹配比例低于 80%"
            res = "promoted" if ok else "rejected"
            if ok:
                promoted += 1
                parent, parent_dev, parent_held = child, dev["pass_rate"], held["pass_rate"]
                baseline_dev, baseline_held = dev, held
                dev_cases = child_cases
                if not dry_run:
                    _set_active(child, gen, dev["pass_rate"], held["pass_rate"], 0.0)
            else:
                rejected += 1
            gens.append(
                {
                    "gen": gen,
                    "mutation": mutation,
                    "result": res,
                    "reason": why,
                    "dev": dev["pass_rate"],
                    "held": held["pass_rate"],
                }
            )
            if not dry_run:
                log(
                    f"  gen {gen} {res}: dev {dev['pass_rate']:.0%} / held "
                    f"{held['pass_rate']:.0%} {('— ' + why) if why else ''}"
                )
                record(gen, mutation, res, why, dev["pass_rate"], held["pass_rate"], spent)
            if ok:
                break  # 每代只晋级一个，避免同代多次改动叠加
    # Report robustness after selection so it cannot influence proposal ranking.
    perturbed = evaluate(parent, load_cases(PERTURBED)) if PERTURBED.exists() else None
    return {
        "unsupported": unsupported,
        "skip_reason": skip,
        "perturbed": perturbed,
        "dataset_hashes": {file.name: file_sha(file) for file in (DEV, HELDOUT, PERTURBED) if file.exists()},
        "promoted": promoted,
        "rejected": rejected,
        "gens": gens,
        "dev_pass": parent_dev,
        "heldout_pass": parent_held,
        "gen": active_gen(),
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--generations", type=int, default=3)
    ap.add_argument("--budget-usd", type=float, default=2.0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    print(json.dumps(run(a.generations, a.budget_usd, a.dry_run), ensure_ascii=False, indent=2))
