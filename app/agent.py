"""ScholarTrust Agent：LangGraph 编排 + 5 个结构化工具 + 引用 + 拒答。

设计取舍（与某学术图谱的 DeerFlow 式 runtime 对比）：
- 不做子代理/sandbox/MCP：那些是平台能力，不是这个项目的核心；
- 规划器用**确定性规则**而不是 LLM：演示环境无模型依赖，且每一步可解释、可单测；
- 任何工具返回空 → 明确说"资料不足"，而不是编一个答案（这是医药项目里验证过的教训）。

图结构：
    planner ──(collaborator)──> tool_collaborators ─┐
            ──(profile)──────> tool_profile ────────┤
            ──(works)────────> tool_works ──────────┼─> compose ─> END
            ──(compare)──────> tool_compare ────────┤
            ──(search)───────> tool_search ─────────┘
"""
from __future__ import annotations

import json
import re
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.db import connect
from app.labels import label_inst, label_topic
from app.search import (graph_neighbors, person_profile, search_people,
                        search_works)


class AgentState(TypedDict, total=False):
    query: str
    query_en: str
    plan: list[dict]          # [{tool, args, ok, n, latency_ms}]
    evidence: list[dict]      # 每条工具结果的结构化证据
    answer: str
    citations: list[dict]
    refused: bool
    reason: str
    sid: str                  # 会话 id：多轮上下文（"那这些人呢"）靠它找回上一轮结果
    hint: dict                # 长期记忆提示（memory_recall.build_hint）


# ---------------- 工具 ----------------
def _person_brief(row) -> dict:
    # source 必须一路带出来：证据强度要靠它区分"人工核验"与"自动补库"
    return {"pid": row["pid"], "name": row["name"], "inst": row["last_inst"],
            "works": row["works_count"], "cites": row["cited_by_count"],
            "score": round(float(row["confidence"] or 0), 3),
            "source": row["source"] if "source" in row.keys() else None}



# 只放真正的功能词。实词（data/model/method/system/study/research/analysis/
# application/theory/management/detection）绝不能当停用词——
# "Data collection"→"collection"、"Multilevel model"→"Multilevel" 会毁掉概念查询。
_FTS_STOP = {"and", "the", "of", "for", "with", "using", "based", "into", "onto",
             "their", "these", "those", "from", "via", "between", "among", "within",
             "across", "through", "during", "a", "an", "to", "in", "on", "at", "by",
             "or", "as", "is", "are", "was", "were", "be", "been", "have", "has",
             "vs", "versus", "et", "al", "techniques"}




def _core_experts(query: str, limit: int = 20) -> list[dict]:
    """按"概念关键词 + 一作"直接取候选（主检索按被引取候选，一作根本进不来）。"""
    import json as _json
    import os as _os5
    import re as _re
    toks = [t.lower() for t in _re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]+", _fts_safe(query))]
    toks = [t for t in toks if len(t) > 3][:4]
    if not toks:
        return []
    like = " OR ".join(["lower(w.title) LIKE ?"] * len(toks))
    args = [f"%{t}%" for t in toks]
    conn = connect()
    try:
        rows = conn.execute(
            f"""SELECT wa.pid, COUNT(*) AS hits, p.name, p.name_zh, p.country,
                       p.works_count, p.cited_by_count, p.source, p.first_author_works,
                       i.name AS inst
                FROM work_authors wa
                JOIN works w ON w.wid = wa.wid
                JOIN people p ON p.pid = wa.pid
                LEFT JOIN institutions i ON i.iid = p.inst_id
                WHERE wa.position = 0 AND p.status='published'
                  AND COALESCE(p.source,'') != 'auto_expand' AND ({like})
                GROUP BY wa.pid
                HAVING hits >= ?
                ORDER BY hits DESC, p.cited_by_count DESC
                LIMIT ?""", (*args, int(_os5.environ.get("ST_CORE_MIN_HITS", "2")), int(limit))).fetchall()
    except Exception:
        rows = []
    finally:
        conn.close()
    return [{"pid": int(r["pid"]), "name": r["name"], "name_zh": r["name_zh"],
             "country": r["country"], "inst": r["inst"], "works": r["works_count"],
             "cites": r["cited_by_count"], "source": r["source"],
             "first_author_works": r["first_author_works"],
             "topic_score": round(1.0 / (1 + int(r["hits"])), 6)} for r in rows]


def _exp_experts(query: str, limit: int = 20) -> list[dict]:
    """查自动扩充的独立索引（people_fts_exp），返回与主检索一致的结构。"""
    from app.search import _fts_query
    q = _fts_query(_fts_safe(query), "and")
    if not q:
        return []
    conn = connect()
    try:
        rows = conn.execute(
            """SELECT f.rowid AS pid, p.name,p.name_zh,p.country,p.works_count,
                      p.cited_by_count,p.source,p.last_inst AS inst
               FROM people_fts_exp f JOIN people p ON p.pid=f.rowid
               WHERE people_fts_exp MATCH ? AND p.status='published'
               ORDER BY bm25(people_fts_exp) LIMIT ?""", (q, int(limit))).fetchall()
    finally:
        conn.close()
    out = []
    for idx, row in enumerate(rows):
        out.append({"pid": int(row["pid"]), "name": row["name"],
                    "name_zh": row["name_zh"], "country": row["country"],
                    "inst": row["inst"], "works": row["works_count"],
                    "cites": row["cited_by_count"], "source": row["source"],
                    "topic_score": round(1.0 / (60 + idx), 6)})
    return out


def _rrf_merge(lists: list[list[dict]], limit: int = 10, k: int = 60) -> list[dict]:
    """按排名做 RRF 合并：天然免疫两套索引分数不可比的问题。"""
    merged: dict[int, dict] = {}
    score: dict[int, float] = {}
    for lst in lists:
        for rank, it in enumerate(lst):
            pid = int(it["pid"])
            merged.setdefault(pid, it)
            score[pid] = score.get(pid, 0.0) + 1.0 / (k + rank + 1)
    out = sorted(merged.values(), key=lambda it: -score[int(it["pid"])])
    for it in out:
        it["rrf"] = round(score[int(it["pid"])], 4)
    return out[:limit]


def _fts_safe(q: str) -> str:
    """长主题串直接进 FTS 会被 "and/of/analysis" 这类词污染（会把心理学、ML 大牛
    都召回来）。这里剥掉通用词，只留实词。"""
    import re as _re
    toks = [t for t in _re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]+", q or "")
            if t.lower() not in _FTS_STOP]
    return " ".join(toks) or (q or "")


def _topic_experts(query: str, limit: int = 5) -> list[dict]:
    """按人物主题索引找专家（people_fts 的 topics 列）。

    用于概念型查询：论文标题里没有 "Gastroenterology"，但专家的 OpenAlex
    概念标签里有。带国别/机构等硬条件时不走这条（交给 facet 路径）。
    """
    # 中文主题先翻译成英文（库里的标签是英文）：
    # "我想认识建筑领域的专家" → "architecture"，否则 FTS 永远 0 命中。
    try:
        from app.expand import clean_topic as _ct, to_english as _te
        _norm = _te(_ct(query))
        if _norm:
            query = _norm
    except Exception:
        pass
    try:
        from app.search import search_people
        # 多取一批（100~200）再按被引重排：FTS 的 bm25 只反映词面匹配，
        # 取太少会把高被引专家挤出候选池（实测 50 → 100 后 recall@10 从 61% 到 85%）。
        import os as _os
        _pool = int(_os.environ.get("ST_TOPIC_POOL", "100"))
        hits = search_people(_fts_safe(query), limit=max(min(_pool, 400), limit), include_expanded=False)
    except Exception:
        return []
    out = []
    conn = connect()
    try:
        for pid, score in hits:      # 先全部取回，排序后再截断（否则等于按 bm25 截断）
            row = conn.execute(
                """SELECT p.pid, p.name, p.name_zh, p.country, p.works_count,
                          p.cited_by_count, p.source, p.first_author_works,p.topics,
                          p.last_inst AS inst
                   FROM people p
                   WHERE p.pid=?""", (int(pid),)).fetchone()
            if not row:
                continue
            out.append({"pid": int(row["pid"]), "name": row["name"],
                        "name_zh": row["name_zh"], "country": row["country"],
                        "inst": row["inst"], "works": row["works_count"],
                        "cites": row["cited_by_count"], "source": row["source"],
                        "first_author_works": row["first_author_works"], "_tags": row["topics"] or "",
                        "topic_score": round(float(score), 4)})
    finally:
        conn.close()
    # 关键词过滤：FTS 会"放宽匹配"（"networks" 能把 Hinton 召回），
    # 这里要求人物标签里至少命中 2 个实词（单词主题则 1 个）。
    import re as _re
    kws = [t.lower() for t in _re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]+", _fts_safe(query))
           if len(t) > 3]
    # An OR fallback matching "optics" alone cannot establish "quantum optics".
    if len(kws) >= 2:
        out = [it for it in out if sum(k in (it["_tags"] + " " + it["name"]).lower() for k in kws) >= 2]
    for it in out:
        it.pop("_tags", None)
    # 单词概念查询：自动扩充进来的人不参与（它们是为"多词缺口主题"准备的，
    # 混进概念查询会挤掉原有金标作者：实测 R@10 88.7% → 80.2%）
    import os as _os2
    if len(kws) < 2 or _os2.environ.get("ST_EXCLUDE_AUTO_EXPAND") == "1":
        out = [it for it in out if (it.get("source") or "") != "auto_expand"]
    # 保底名额：top-k 里固定留 N 个给"有一作论文"的人，其余仍按被引。
    # 比全局加权更划算：不牺牲主排序，只替换尾部名额。
    import os as _os4
    _slots = int(_os4.environ.get("ST_CORE_SLOTS", "0"))
    if _slots > 0 and len(out) > _slots:
        by_cite = sorted(out, key=lambda it: -(it.get("cites") or 0))
        core_pool = sorted([it for it in out if (it.get("first_author_works") or 0) >= 1],
                           key=lambda it: -(it.get("first_author_works") or 0))
        keep = by_cite[: max(limit - _slots, 1)]
        chosen = {id(x) for x in keep}
        for cand in core_pool:
            if len(keep) >= limit:
                break
            if id(cand) not in chosen:
                keep.append(cand)
                chosen.add(id(cand))
        out = keep

    # 位次加权：log(cites) + w·log(1+一作数)。纯被引排序会把一作（年轻研究者）埋掉，
    # 实测 R_core@10 仅 11.7%；w 用环境变量可调，便于对照实验。
    import math as _math
    import os as _os3
    w = float(_os3.environ.get("ST_POS_WEIGHT", "0"))
    for it in out:
        it["rank_score"] = round(
            _math.log1p(max(it.get("cites") or 0, 0)) +
            w * _math.log1p(max(it.get("first_author_works") or 0, 0)), 4)
    out.sort(key=lambda it: (-(it.get("rank_score") or 0), -it.get("topic_score", 0)))

    # 一作通道：只在**尾部**替换名额，主排序不动。
    # 全量 RRF 合并会把低被引的一作推上前列（实测 R@10 82.4%→52.1%），不可取。
    _mix = _os4.environ.get("ST_CORE_MIX", "tail1")
    if _mix != "off":
        core = _core_experts(query, limit=max(limit, 10))
        if core:
            if _mix.startswith("tail"):
                try:
                    n = int(_mix[4:] or "2")
                except ValueError:
                    n = 2
                head = out[: max(limit - n, 1)]
                taken = {int(it["pid"]) for it in head}
                tail = [c for c in core if int(c["pid"]) not in taken][:n]
                out = head + tail
            elif _mix == "rrf":
                out = _rrf_merge([out, core], limit=limit * 2)[:limit]

    # 自动扩充的影子索引：这个主题之前被扩充过，影子里的专家是"专为该主题采进来的"，
    # 应排在最前。否则主索引会被 FTS 宽松匹配塞满无关的人（实测 CRISPR base editing
    # 被 Podsakoff/Barney 这些管理学大牛占满，而真正的 Komor/Packer 只在影子里）。
    # 影子索引（自动扩充进库的人）：任何主题都合并——_exp_experts 只会对"扩过的主题"
    # 返回非空，且这些人是"专为该主题采进来的"，应排最前（主索引可能被 FTS 塞满无关者）
    exp = [] if _os2.getenv("ST_EXCLUDE_AUTO_EXPAND") == "1" else _exp_experts(query, limit=limit)
    if exp:
        seen = {int(it["pid"]) for it in out}
        head = [it for it in exp if int(it["pid"]) not in seen]
        out = head + out

    return out[:limit]


_CONCEPT_STOP = ("介绍", "是谁", "合作", "论文", "引用", "评审", "审稿", "对比", "比较",
                 "compare", "who", "paper", "cite", "review")

# 显式条件词：出现任意一个，就不是"纯领域名"查询
_CONSTRAINT_MARK = re.compile(
    r"中国|美国|英国|日本|德国|法国|加拿大|澳大利亚|荷兰|瑞士|新加坡|韩国|印度|"
    r"医院|大学|高校|企业|公司|研究所|学院|实验室|"
    r"被引|引用|高被引|最多|最高|最活跃|前\s*\d+|top\s*\d+|近\s*\d+\s*年|最近|"
    r"(cn|us|uk|hospital|university|company|institute)", re.I)


def _is_concept_query(q: str) -> bool:
    """判断是不是"纯领域名"查询（Gastroenterology / 帕金森 / 单细胞测序）。

    这类查询没有动词、没有硬条件，用户要的就是"这个领域的专家"，
    应该以**人物标签 + 被引**为主排序；混入论文结果会挤掉高被引专家。

    注意：不能用 facets.parse 的结果判断——它总给 sort/limit 填默认值。
    """
    q = (q or "").strip()
    if not q or any(w in q.lower() for w in _CONCEPT_STOP):
        return False
    if any(ch in q for ch in "，。？?！!；;：:、"):
        return False
    if len(q.split()) > 4 or len(q) > 30:
        return False
    return not _CONSTRAINT_MARK.search(q)


def tool_find_expert(query: str, limit: int = 5, sid: str = "",
                     hint: dict | None = None) -> dict:
    """按研究方向找专家：**论文优先**，再用 CE 判相关性，最后聚合到作者。

    为什么不是"直接检索人物"：人物的 topics 是 OpenAlex 的粗粒度概念
    （"Computer science" 这种），CE 对 "graph neural network" 只有 0.025 分；
    而论文标题/摘要里通常写着具体方法。实测这条路径把 GOOD 查询的 CE 分从 0.03 拉到 0.9+。

    但如果查询里带了**结构化条件**（国家/机构类型/机构名/被引门槛），
    先走 facet 过滤——这类问题用论文相关性排序回答不了（"中国的呼吸科专家"
    里"中国"是硬条件，不是语义相似度能表达的）。

    上下文：带 sid 时会读上一轮的结果集，"那这些人里被引最高的是谁"只在上一批里排。
    """
    from app import context as ctx_mod
    from app import facets as facet_mod

    ctx = ctx_mod.resolve(query, sid)
    parsed = facet_mod.parse(query)
    # 长期记忆只补空字段：用户这句话里显式给的条件永远优先（见 memory_recall.apply_to_parsed）
    _mem = {}
    if hint:
        from app import memory_recall
        parsed = memory_recall.apply_to_parsed(parsed, hint)
        _mem = {"fills": parsed.get("memory_fills") or [],
                "keeps": parsed.get("explicit_keeps") or []}
    if ctx["inherit"]:
        parsed["pids"] = ctx["pids"]
        if ctx["sort"]:
            parsed["sort"] = ctx["sort"]
        if ctx["note"]:
            parsed["notes"] = (parsed.get("notes") or []) + [ctx["note"]]
        # 这句话里的"主题"往往只剩指代词和排序词（"那这些 被引最高"），
        # 拿去 FTS 只会污染结果；继承模式下只按 pid 集合 + 排序走
        if not any(parsed.get(k) for k in ("country", "inst_kind", "inst_name", "cites_min")):
            parsed["topic"] = ""
            parsed["topic_en"] = []
    # 纯领域名：优先用人物标签排序（CE 结果留作补充），否则高被引专家会被论文结果挤掉
    if (not ctx["inherit"] and not any(parsed.get(k) for k in ("country","inst_kind","inst_name","cites_min"))
            and _is_concept_query(query)):
        concept_items = _topic_experts(query, limit)
        if len(concept_items) >= max(1, limit // 2):
            try:
                ctx_mod.save(sid, query, [it["pid"] for it in concept_items], {})
            except Exception:
                pass
            return {"tool": "find_expert", "mode": "topic", "memory": _mem,
                    "items": concept_items, "count": len(concept_items),
                    "context": ctx}

    structured = ctx["inherit"] or any([parsed.get("country"), parsed.get("inst_kind"),
                                       parsed.get("inst_name"), parsed.get("cites_min")])
    # 纯中文的"主题类"提问（"引用最多的呼吸专家"）没有硬条件，但 CE 路径用中文查不到
    # 英文论文标题，会一路走到 0 结果 → 拒答 → 联网。这类问题改用 facet 检索
    # （主题已由词表翻成英文）。含拉丁词的问题仍走 CE 路径，避免影响英文查询质量。
    # RSI 策略：该主题有学习到的英文扩展词时，直接走 facet 检索
    # （否则纯中文主题会落到 CE 路径，中文查英文语料必然 0 命中）
    if not parsed.get("topic_en") and parsed.get("topic"):
        try:
            from app import rsi as _rsi
            _extra = _rsi.synonyms_for(parsed["topic"])
            if _extra:
                parsed["topic_en"] = _extra
        except Exception:
            pass

    _latin = bool(re.search(r"[A-Za-z]{2,}", query or ""))
    if not structured and not _latin and parsed.get("topic_en"):
        structured = True
    if structured:
        # 用户说"前 20 条"时，facet 里的 limit 应优先于工具默认的 5
        res = facet_mod.search(parsed, limit=int(parsed.get("limit") or limit))
        if res["count"]:
            ctx_mod.save(sid, query, [it["pid"] for it in res["items"]],
                         {k: v for k, v in parsed.items() if k not in ("notes", "topic_en")})
            return {"tool": "find_expert", "mode": "facet", "memory": _mem,
                    "items": res["items"], "count": res["count"], "total": res["total"],
                    "facets": {k: v for k, v in parsed.items()
                               if k not in ("notes", "topic_en", "pids", "memory_fills", "explicit_keeps", "limit") and v},
                    "inherited": len(parsed.get("pids") or []),
                    "notes": parsed.get("notes") or [],
                    "relaxed": res.get("relaxed", ""),
                    "context": ctx,
                    # 多轮收窄：只提结果里真实存在的选项
                    "refinements": facet_mod.suggest(parsed, res["items"], res["total"])}
        if ctx["inherit"] or any(parsed.get(k) for k in ("country", "inst_kind", "inst_name", "cites_min")):
            return {"tool": "find_expert", "mode": "facet", "memory": _mem, "context": ctx,
                    "items": [], "count": 0, "total": 0, "facets": parsed}

    import math

    from app.config import CE_REFUSE
    from app.rerank_ce import scores as ce_scores

    w_hits = search_works(query, limit=10)
    conn = connect()
    try:
        docs, wid_scores = [], []
        for wid, _s in w_hits:
            row = conn.execute("SELECT wid,title,abstract FROM works WHERE wid=?",
                               (wid,)).fetchone()
            if row:
                docs.append(f"{row['title']}. {(row['abstract'] or '')[:400]}")
                wid_scores.append(wid)
        ce = ce_scores(query, docs) if docs else []
        keep = [(wid, s) for wid, s in zip(wid_scores, ce) if s >= CE_REFUSE]
        keep.sort(key=lambda kv: -kv[1])
        if not keep:
            # 论文路径没命中：退回"人物主题索引"（people_fts 里有 OpenAlex concepts）。
            # "Gastroenterology / Nursing / Law" 这类**概念型查询**在论文标题里很少出现，
            # 但正是人物标签里最可靠的信息（实测 recall@10 从 12.7% 提升的关键）。
            topic_items = _topic_experts(query, limit)
            if topic_items:
                return {"tool": "find_expert", "mode": "topic", "memory": _mem,
                        "items": topic_items, "count": len(topic_items),
                        "ce_max": round(max(ce), 3) if ce else 0.0, "context": ctx}
            return {"tool": "find_expert", "items": [], "count": 0, "memory": _mem,
                    "ce_max": round(max(ce), 3) if ce else 0.0}

        # 匹配到的论文 → 作者 → 按"命中论文的 CE 分之和"聚合
        agg: dict[int, float] = {}
        hits_per_pid: dict[int, int] = {}
        for wid, s in keep[:8]:
            for r in conn.execute("SELECT pid FROM work_authors WHERE wid=?", (wid,)):
                pid = int(r["pid"])
                agg[pid] = agg.get(pid, 0.0) + s
                hits_per_pid[pid] = hits_per_pid.get(pid, 0) + 1
        ranked = sorted(agg.items(), key=lambda kv: -kv[1])[:limit]
        items = []
        for pid, s in ranked:
            row = conn.execute(
                "SELECT pid,name,last_inst,works_count,cited_by_count,confidence,source "
                "FROM people WHERE pid=?", (pid,)).fetchone()
            if row:
                items.append({**_person_brief(row), "match": round(s, 3),
                              "n_matched_works": hits_per_pid.get(pid, 0)})
        # 合并"人物主题索引"结果：论文路径命中的放前面（有原文证据），
        # 主题命中的补足剩余名额（覆盖概念型查询）。实测覆盖 80% → 92%。
        seen = {it["pid"] for it in items}
        keep_ce = items[: max(1, limit // 2)] if items else []
        filled = list(keep_ce)
        for extra in _topic_experts(query, limit):
            if extra["pid"] in seen:
                continue
            extra["match"] = extra.get("topic_score", 0.0)
            extra["n_matched_works"] = 0
            # 用 via 标记"这条来自主题索引"；绝不能写进 source——
            # 那会把 auto_expand 的真实来源覆盖掉，证据强度就永远看不到补库证据
            extra["via"] = "topic"
            filled.append(extra)
            seen.add(extra["pid"])
            if len(filled) >= limit:
                break
        items = filled

        # 句子级证据：chunk 检索"排专家"被证伪（M6），但它是唯一能说明
        # "原文哪句话支撑结论"的通道，所以只用于引用，不参与排序。
        from app.search_chunks import passages_for
        for it in items[:3]:
            it["passages"] = passages_for(it["pid"], query, k=2)
        # 非 facet 路径也要记上下文，"那这些人的论文呢"才接得上
        ctx_mod.save(sid, query, [it["pid"] for it in items], {})
        return {"tool": "find_expert", "items": items, "count": len(items),
                "memory": _mem, "ce_max": round(max(ce), 3) if ce else 0.0, "context": ctx}
    finally:
        conn.close()


def _resolve_person(pid: int | None, name: str | None) -> dict | None:
    conn = connect()
    try:
        if pid:
            row = conn.execute("SELECT pid,name,name_zh,last_inst FROM people WHERE pid=?",
                               (pid,)).fetchone()
        elif name:
            nm = (name or "").strip()
            # 先精确匹配：FTS 是分词 OR，查 "Alexis C. Komor" 会命中 "Alexis J. Battle"
            # （只共享 Alexis），导致"同名异人"误判（实测把碱基编辑专家核验成了别人）
            row = conn.execute(
                """SELECT pid,name,name_zh,last_inst FROM people
                   WHERE lower(name)=lower(?) OR name_zh=? LIMIT 1""",
                (nm, nm)).fetchone()
            if not row:
                # 部分姓名只能用于候选检索，避免把仅有一个同姓词的记录当成已确认身份。
                tokens = set(re.findall(r"\w+", nm.casefold()))
                for hit, _ in search_people(nm, limit=5, conn=conn):
                    person = conn.execute("SELECT pid,name,name_zh,last_inst FROM people WHERE pid=?",
                                          (hit,)).fetchone()
                    if person and tokens and tokens == set(re.findall(r"\w+", person["name"].casefold())):
                        row = person
                        break
        else:
            row = None
        return dict(row) if row else None
    finally:
        conn.close()


def tool_profile(pid: int | None = None, name: str | None = None) -> dict:
    p = _resolve_person(pid, name)
    if not p:
        return {"tool": "profile", "items": [], "count": 0}
    prof = person_profile(int(p["pid"]))
    return {"tool": "profile", "items": [prof] if prof else [], "count": 1 if prof else 0}


def tool_collaborators(pid: int | None = None, name: str | None = None,
                       depth: int = 1, limit: int = 8) -> dict:
    """Direct coauthors come from signatures. Extended networks use the graph."""
    p = _resolve_person(pid, name)
    if not p:
        return {"tool": "collaborators", "items": [], "count": 0}
    if depth == 1:
        from contextlib import closing
        from app.coauthorship import collaborators
        with closing(connect()) as conn:
            items, count = collaborators(conn, p["pid"], limit)
        return {"tool": "collaborators", "anchor": p, "items": items, "count": count}
    g = graph_neighbors(int(p["pid"]), depth=depth)
    nodes = [n for n in g["nodes"] if n.get("depth", 0) > 0]
    weights = {}
    for e in g["edges"]:
        if e["a"] == int(p["pid"]):
            weights[e["b"]] = e["weight"]
        elif e["b"] == int(p["pid"]):
            weights[e["a"]] = e["weight"]
    for n in nodes:
        n["weight"] = weights.get(n["pid"], 0)
    nodes.sort(key=lambda n: (-n.get("weight", 0), -(n.get("works_count") or 0)))
    return {"tool": "collaborators",
            "anchor": {"pid": p["pid"], "name": p["name"], "name_zh": p.get("name_zh")},
            "items": nodes[:limit], "count": len(nodes)}


def _cite_query(q: str) -> str:
    """把"这篇论文引用了谁"里的功能词剥掉，只留标题线索。"""
    s = re.sub(r"这篇|那篇|论文|文章|引用了谁|引用了哪些|谁引用了|被谁引用|被引|引用|"
               r"两跳|二跳|多跳|间接|传播|影响|"
               r"citations?|cite[sd]?|references?|who|whom|which|what|of", " ",
               q or "", flags=re.I)
    s = re.sub(r"[，,。;；:：!?！？、]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def tool_citations(query: str = "", limit: int = 5, hops: int = 1, wid: int | None = None) -> dict:
    """引用链：这篇论文引用了谁 / 谁引用了它（对标 AMiner 的 paper/relation）。

    只有被引论文也在本库时才能展开标题；库外的引用只保留 openalex id，
    不编造标题和作者。

    hops=2 时额外给"两跳链"：谁引用了引用它的论文（仍只走库内边）。
    """
    from app import citations as cit

    w = cit.resolve_work(str(wid) if wid is not None else query)
    if not w:
        return {"tool": "citations", "items": [], "count": 0,
                "note": f"库里没找到标题匹配「{query}」的论文"}
    refs = cit.refs_of(w["wid"], limit=limit)
    citing = cit.citing_of(w["wid"], limit=limit)
    item = {
        "wid": w["wid"], "title": w["title"], "year": w["year"], "cites": w["cites"],
        "venue": w.get("venue"),
        "refs_total": refs["total"], "refs_in_corpus": refs.get("in_corpus", 0),
        "refs": refs["items"][:limit],
        "cited_by_total": citing["total"], "cited_by": citing["items"][:limit],
    }
    if hops and int(hops) >= 2:
        item["chain"] = cit.chain(w["wid"], hops=2)
    return {"tool": "citations", "count": 1, "items": [item]}


def tool_works(query: str, limit: int = 5, name: str = "", pid: int | None = None) -> dict:
    if name or pid:
        person = _resolve_person(pid, name)
        if not person:
            return {"tool": "works", "items": [], "count": 0}
        name = person.get("name_zh") or person["name"]
        query = query.replace(person["name"], "")
        topic = re.sub(r"关于|代表作|代表性|发表过|发表|哪些|论文|文章|作品|最近|最新|请|帮我|查找|推荐|几篇|查|找|有|的|了|相关|研究",
                       "", query.replace(name, "")).strip(" ？，。?！")
        conn = connect()
        try:
            order = "w.year DESC,w.cites DESC" if re.search("最新|最近", query) else "w.cites DESC,w.year DESC"
            args = [person["pid"]]
            where = ""
            if topic:
                from app.facets import topic_en
                terms = topic_en(topic) or [topic]
                where = " AND (" + " OR ".join("instr(lower(w.title), lower(?))>0" for _ in terms) + ")"
                args.extend(terms)
            rows = conn.execute(
                "SELECT w.wid,w.title,w.year,w.cites,w.venue FROM works w JOIN work_authors a USING(wid)"
                " WHERE a.pid=?" + where + " ORDER BY " + order + ", w.wid LIMIT ?", (*args, limit))
            items = [dict(r) for r in rows]
            return {"tool": "works", "author": name, "items": items, "count": len(items)}
        finally:
            conn.close()
    hits = search_works(query, limit=limit)
    if not hits and re.search(r"[一-龥]", query):
        from app.expand import clean_topic, to_english
        alt = to_english(clean_topic(query))
        if alt and alt != query:
            hits = search_works(alt, limit=limit)
    conn = connect()
    try:
        items = []
        for wid, score in hits:
            row = conn.execute("SELECT wid,title,year,cites,venue FROM works WHERE wid=?",
                               (wid,)).fetchone()
            if row:
                items.append({**dict(row), "match": round(float(score), 3)})
        return {"tool": "works", "items": items, "count": len(items)}
    finally:
        conn.close()

"""多步研究流程 返回任务报告、涉及人物、缓存状态"""
def tool_task(query: str) -> dict:
    """把问题交给多步尽调任务（harness），返回它生成的报告。

    为什么聊天里要调它：审稿人匹配需要 researcher/analyst/verifier 三步协作，
    单轮工具做不到。这里只取最终报告，涉及的人作为引用。
    """
    from app.harness import run as run_task, vfs_read
    try:
        out = run_task(query)
    except Exception as exc:
        return {"tool": "task", "items": [], "count": 0,
                "note": f"任务执行失败：{type(exc).__name__}: {exc}"}
    report = vfs_read(out.get("report_path") or "") or ""
    return {"tool": "task", "count": 1,
            "items": [{"tid": out["tid"], "report": report,
                       "people": out.get("people") or [],
                       "cached": bool(out.get("cached"))}],
            "report_path": out.get("report_path")}


def tool_relation(name_a: str = "", name_b: str = "", pid_a: int | None = None,
                  pid_b: int | None = None) -> dict:
    """共著数以可展开的库内论文为准，无直接记录时才查间接路径。"""
    from app.coauthorship import shared
    a = _resolve_person(pid_a, name_a)
    b = _resolve_person(pid_b, name_b)
    if not a or not b or a["pid"] == b["pid"]:
        return {"tool": "relation", "items": [], "count": 0}
    pa, pb = a["pid"], b["pid"]
    match = shared(pa, pb)
    if match["total"]:
        return {"tool": "relation", "count": 1, "items": [{
            "a": a, "b": b, "direct": True, "shared": match["total"],
            "papers": [{k: w[k] for k in ("wid","title","year")} for w in match["works"]]}]}
    from app.graph_analytics import shortest_path
    sp = shortest_path(pa, pb, max_depth=4)
    return {"tool": "relation", "count": 1, "items": [{
        "a": a, "b": b, "direct": False, "shared": 0,
        "path": sp.get("path") or [], "hops": sp.get("hops")}]}

"""停用词和无效来源"""
_TITLE_STOP_LOCAL = set("""
a an the of in on for and or with without by to from at as is are was were be been
study studies analysis analyses trial trials randomized controlled review systematic
meta effect effects association associations impact impacts role roles results
patients patient clinical outcomes outcome risk factors factor among during after before
using based new novel approach approaches method methods model models data
""".split())
_VENUE_NOISE = {"", "pubmed", "crossref", "europe pmc", "n/a", "na", "unpaywall"}


def _local_term_profile(pid: int, since: int, until: int, top: int = 8) -> list:
    """本地标题词频：没深档案时，用 work_authors→works 现算（覆盖全部 47k 人）。"""
    from collections import Counter
    import re as _re
    conn = connect()
    # 先查找专家的论文标题
    try:
        rows = conn.execute(
            """SELECT w.title FROM work_authors wa JOIN works w ON w.wid = wa.wid
               WHERE wa.pid = ? AND w.year BETWEEN ? AND ?""",
            (pid, since, until)).fetchall()
    finally:
        conn.close()
    c: Counter = Counter()
    # 对标题分词并过滤
    for r in rows:
        for w in _re.findall(r"[A-Za-z][A-Za-z\-]{2,}", (r["title"] or "").lower()):
            if w in _TITLE_STOP_LOCAL or len(w) < 4:
                continue
            c[w] += 1
    #返回出现最多次数的词
    return c.most_common(top)


def _local_area(pid: int, name: str) -> dict:
    """本地兜底研究方向：用库内 works 算指标，不依赖深档案（不联网）。"""
    conn = connect()
    # 查询论文统计信息
    try:
        stat = conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(w.cites),0) AS cs,
                      MIN(w.year) AS fy, MAX(w.year) AS ly
               FROM work_authors wa JOIN works w ON w.wid = wa.wid
               WHERE wa.pid = ?""", (pid,)).fetchone()
        # 读取每篇论文的引用数
        cites = [r["cites"] for r in conn.execute(
            """SELECT w.cites FROM work_authors wa JOIN works w ON w.wid = wa.wid
               WHERE wa.pid = ?""", (pid,))]
        # 按引用量统计发表场所
        venues = conn.execute(
            """SELECT w.venue AS v, COUNT(*) AS c
               FROM work_authors wa JOIN works w ON w.wid = wa.wid
               WHERE wa.pid = ? AND w.venue IS NOT NULL
               GROUP BY w.venue ORDER BY c DESC""", (pid,)).fetchall()
    finally:
        conn.close()
    n = int(stat["n"] or 0)
    if not n:
        return {"pid": pid, "name": name, "works": 0, "h_index": 0, "cites": 0,
                "first_year": None, "last_year": None, "recent": [], "early": [],
                "top_venues": [], "source": "local", "note": "库内无该专家论文"}
    # 计算h-index和年份
    cs = sorted((x or 0 for x in cites), reverse=True)
    h = sum(1 for i, v in enumerate(cs, 1) if v >= i)
    last = int(stat["ly"] or 2026)
    first = int(stat["fy"] or last)
    top_venues = [(v,n) for v, n in venues if (v or "").strip().lower() not in _VENUE_NOISE][:3]
    # 估算近期和早期方向
    return {"pid": pid, "name": name, "works": n, "h_index": h,
            "cites": int(stat["cs"] or 0), "first_year": first, "last_year": last,
            "recent": _local_term_profile(pid, last - 4, last + 1),
            "early": _local_term_profile(pid, first, last - 5),
            "top_venues": top_venues, "source": "local",
            "note": "本地近似（未建深档案，用库内论文标题词频）"}


def tool_research_area(pid: int | None = None, name: str | None = None) -> dict:
    """研究方向：读深档案（全量成果），给出近五年/早期高频主题与指标。

    这是 M17 建档之后才可能回答的问题——单靠 FTS 检索不到"某人的研究方向"。
    """
    from app.dossiers import dossier
    from app.harness import _term_profile
    # 先定位专家
    p = _resolve_person(pid, name)
    if not p:
        return {"tool": "research_area", "items": [], "count": 0}
    # 优先读取深度档案
    from app import config
    d = None if config.IS_SAMPLE else dossier(int(p["pid"]))
    # 没有档案本地兜底
    if not d:
        # 本地兜底：深档案只覆盖 102 人，其余 47k 人用库内论文现算，
        # 至少给出"研究方向/代表作/期刊/h-index"，而不是"无详情"。
        item = _local_area(int(p["pid"]), (p.get("name_zh") or p.get("name") or ""))
        profile = person_profile(int(p["pid"]))
        item["topics"] = (profile or {}).get("topics_zh", [])[:5]
        return {"tool": "research_area", "count": 1 if item.get("works") else 0,
                "items": [item] if item.get("works") else [],
                "note": item.get("note") if not item.get("works") else item.get("note")}
    # 读取深档案指标
    m = d["metrics"]
    last = m.get("last_year") or 2026
    pid_ = int(p["pid"])
    # 生成近期和早期研究方向
    return {"tool": "research_area", "count": 1, "items": [{
        "pid": pid_, "name": d["name_zh"] or d["name"],
        "works": m.get("works"), "h_index": m.get("h_index"), "cites": m.get("cites_sum"),
        "first_year": m.get("first_year"), "last_year": last,
        "recent": _term_profile(pid_, last - 4, last + 1, top=8),
        "early": _term_profile(pid_, (m.get("first_year") or last), last - 5, top=8),
        "top_venues": (m.get("top_venues") or [])[:3]}]}


def tool_compare(names: list[str]) -> dict:
    """对比 2~3 位专家：作品数、被引、合作者数、主题交集。"""
    conn = connect()
    try:
        rows = []
        for nm in names[:3]:
            # 通过姓名查
            match = _resolve_person(None, nm)
            if not match:
                continue

            # 查询专家指标和合作者数量
            r = conn.execute(
                """SELECT p.pid,p.name,p.name_zh,p.last_inst,p.topics,
                          (SELECT COUNT(*) FROM work_authors WHERE pid=p.pid) works_count,
                          COALESCE((SELECT SUM(w.cites) FROM works w JOIN work_authors a USING(wid)
                                    WHERE a.pid=p.pid),0) cited_by_count,
                          (SELECT COUNT(DISTINCT b.pid) FROM work_authors a JOIN work_authors b USING(wid)
                            WHERE a.pid=p.pid AND b.pid<>a.pid) AS collab
                   FROM people p WHERE p.pid=?""", (match["pid"],)).fetchone()
            if r:
                # 解析主题并生成中文标签
                d = dict(r)
                d["topics"] = json.loads(d["topics"] or "[]")
                d["topics_zh"] = [label_topic(x) for x in d["topics"]]
                rows.append(d)
        if len(rows) < 2 or len({r["pid"] for r in rows}) != len(names[:3]):
            return {"tool":"compare", "items":[],"count":0,"error":"请核对姓名并指定不同的学者"}
        return {"tool": "compare", "items": rows, "count": len(rows)}
    finally:
        conn.close()


# ---------------- 规划（确定性规则） ----------------
_CN_COLLAB = re.compile(r"合作|搭档|同僚|一起写|co-?author|collaborat|works? with|和谁", re.I)
_CN_PROFILE = re.compile(r"介绍|画像|简历|是谁|背景|profile|who is|about", re.I)
_CN_WORKS = re.compile(r"论文|文章|著作|代表作|paper|publication", re.I)
# 引用链（对标 AMiner 的 paper/relation）：注意要排在 _CN_WORKS 之前判断，
# 否则"这篇论文引用了谁"会被"论文"抢走
_CN_CITE = re.compile(r"引用|被引|谁引|citation|cite[sd]?\b|references?\b", re.I)
# 真正要走"引用链"的问法（"引用最多的专家"是排序问题，不能被它抢走）
_CITE_CHAIN = re.compile(
    r"引用了谁|引用了哪些|谁引用了|被谁引用|引用链|两跳|二跳|多跳|间接引用|"
    r"citation|cite[sd]?|references?", re.I)
_CN_COMPARE = re.compile(r"对比|比较|谁更|差异|区别|compare|versus|vs\b", re.I)
# "研究方向/专长"类问题：交给档案（dossier），不是找专家
_CN_AREA = re.compile(r"研究方向|研究领域|方向|领域|专长|擅长|做什么研究|研究什么|学术画像", re.I)
# "关系/合作"类问题
_CN_REL = re.compile(r"关系|合作|共著|共同署名|共同发表|共同论文|一起发表|一起写|同事", re.I)
# 审稿类问题：必须优先于"比较"判断——"谁更适合审…"里含"谁更"，会被误判成比较
_CN_REVIEW = re.compile(r"审稿|审一篇|审这篇|评审|reviewer|referee", re.I)


_KNOWN_CACHE: dict[tuple, bool] = {}

def _known_person(name: str) -> bool:
    """库里是否真有这个中文名（people.name_zh 或 name），进程内缓存。"""
    # 先查缓存里有没有查过的名字
    from app import tenant
    key = (tenant.get_current(), name)
    if key in _KNOWN_CACHE:
        return _KNOWN_CACHE[key]
    ok = False
    try:
        from app.db import connect
        conn = connect()
        try:
            # 缓存没有命中就执行精确查询
            ok = conn.execute(
                "SELECT 1 FROM people WHERE name_zh=? OR name=? LIMIT 1", (name, name)
            ).fetchone() is not None
        finally:
            conn.close()
    except Exception:
        ok = False
    if len(_KNOWN_CACHE) >= 4096:
        _KNOWN_CACHE.clear()
    _KNOWN_CACHE[key] = ok
    return ok


def extract_names(query: str) -> list[str]:
    """从查询里抽"看起来像人名"的片段。

    - 英文：2~4 个首字母大写的词
    - 中文：成批查找库内姓名，重叠时优先保留较长的名字
      （否则"介绍一下钟南山"会被当成找专家，然后因为库里的论文是英文而拒答）
    """
    q = (query or "")
    # 中文紧贴英文时（"钟南山和Yoshua Bengio"）\b 不会在汉字与字母之间成立，
    # 所以按汉字把查询切成若干英文片段，再在**每段内部**找英文人名；
    # 否则 "对比 A 和 B" 会被当成一个 4 词的人名。
    cands: list[str] = []
    for seg in re.split(r"[\u4e00-\u9fa5]+", q):
        cands += re.findall(r"\b([A-Z][a-zA-Z.'\-]+(?:\s+[A-Z][a-zA-Z.'\-]+){1,3})\b", seg)
    # 中文常常不分词，问句里的“是否有”等语气词不应截断姓名。
    # 仅检查有限长度的开头，避免长问题产生过多 SQL 参数。
    parts = re.findall(r"[一-龥]{2,}", q[:240])
    spans = {part[i:i+n] for part in parts for n in (2, 3, 4)
             for i in range(len(part) - n + 1)}
    if spans:
        conn = connect()
        try:
            marks = ",".join("?" for _ in spans)
            found = {r[0] for r in conn.execute(
                f"SELECT DISTINCT name_zh FROM people WHERE name_zh IN ({marks}) AND status='published'",
                tuple(spans))}
        finally:
            conn.close()
        if found:
            names = sorted(found, key=lambda s: (-len(s), s))
            cands.extend(re.findall("|".join(map(re.escape, names)), q))
    cands.sort(key=lambda name: q.find(name))
    # 合并去重并做长度检查
    seen, out = set(), []
    for c in cands:
        c = c.strip()
        if not c or c.lower() in seen:
            continue
        cjk = all("\u4e00" <= ch <= "\u9fa5" for ch in c)
        # 英文名至少 5 个字符；中文名 2~4 个汉字都算（钟南山 只有 3 字）
        if (cjk and 2 <= len(c) <= 4) or (not cjk and len(c) > 4):
            seen.add(c.lower())
            out.append(c)
    return out


def latin_query(query: str) -> str:
    """抽取查询里的英文内容词。

    语料是英文，而用户会用中文提问（"找研究 graph neural network 的专家"）。
    cross-encoder 对混着中文的查询打分会被稀释：同一句话
    "graph neural network" 单独喂 → 0.999，混在中文里 → 0.175，直接导致误拒。
    """
    toks = re.findall(r"[A-Za-z][A-Za-z0-9\-']+", query or "")
    return " ".join(toks) if toks else (query or "")


_LLM_PLAN_CACHE: dict = {}


def _llm_call(q: str, sid: str, hint: dict | None = None) -> dict | None:
    """LLM 规划（可选）。任何失败都返回 None，调用方用规则兜底。"""
    try:
        from app import plan_llm
        if not plan_llm.enabled():
            return None
    except Exception:
        return None
    # hint 必须进缓存键：decide() 先规划一次（无 hint），answer() 再规划一次（有 hint），
    # 只用 (q,sid) 做键会把"没带记忆"的那份计划复用过来，记忆就永远进不了检索。
    try:
        _hk = str(sorted((hint or {}).get("facts", []))) if hint else ""
    except Exception:
        _hk = str(bool(hint))
    from app import tenant
    key = (tenant.get_current(), q, sid or "", _hk)
    if key in _LLM_PLAN_CACHE:
        return _LLM_PLAN_CACHE[key]
    hint = ""
    # 提取指代上下文
    try:
        from app.context import has_anaphora, resolve
        if has_anaphora(q):
            ctx = resolve(q, sid or "")
            if ctx:
                hint = str(ctx)[:300]
    except Exception:
        pass
    # 让模型生成计划，再转成内部调用格式
    parsed = plan_llm.plan(q, hint)
    call = plan_llm.to_call(parsed, q) if parsed else None
    # 给专家搜索工具补上会话ID
    if call:
        # 必须把 sid 透传给需要它的工具：否则上下文会存到空 sid 下，
        # 下一轮"那这些人呢"就接不上（A/B 里表现为 tools=[] + 要求澄清）。
        if call["tool"] == "find_expert":
            call["args"]["sid"] = sid or ""
        call.update({"planner": "llm",
                     "usage": parsed.get("usage") or {},
                     "cost_usd": parsed.get("cost_usd", 0.0)})
    if len(_LLM_PLAN_CACHE) > 256:
        _LLM_PLAN_CACHE.clear()
    _LLM_PLAN_CACHE[key] = call
    return call



def plan_node(state: AgentState) -> dict:
    # 可选：LLM 规划（ST_PLANNER=llm|auto 且已配置 key）；失败自动退回规则。
    # 指代句**不进 LLM**：规则里有确定性的"沿用上一批结果集"逻辑，
    # 交给模型会偶发跑到别的工具（A/B 里表现为 multi-turn-1 三次里错一次）。
    _anaphora = False
    try:
        from app.context import has_anaphora as _ha
        _anaphora = _ha(state["query"])
    except Exception:
        _anaphora = False
    # 指代问题不进LLM 非指代尝试LLM规划
    if not _anaphora:
        _llm_plan = _llm_call(state["query"], state.get("sid") or "",
                              state.get("hint") or None)
        if _llm_plan:
            # LLM 分支是提前 return 的，hint 必须在这里补上，
            # 否则"记忆补全"只在规则路径生效（评测里表现为 fills=0）。
            _h = state.get("hint") or None
            if _h and _llm_plan.get("tool") == "find_expert":
                _llm_plan.setdefault("args", {})["hint"] = _h
            return {"plan": [_llm_plan]}
    # 准备规则路由所需信息
    q = state["query"]
    q_en = latin_query(q)
    names = extract_names(q)
    # 指代优先：这句话在指上一轮结果时，别被"论文/作品"这类关键词分支截走
    # （"他们谁论文最多"曾因含"论文"走进 works 工具，直接拒答后转网络）
    from app.context import has_anaphora as _has_anaphora, resolve as _resolve
    _sid = state.get("sid") or ""
    _ctx = _resolve(q, _sid) if _has_anaphora(q) else {"inherit": False}
    if _ctx.get("inherit"):
        plan = [{"tool": "find_expert", "args": {"query": q, "sid": _sid}}]
    elif _CN_REVIEW.search(q):
        # 交给多步尽调任务（researcher/analyst/verifier 协作），而不是单轮比较
        plan = [{"tool": "task", "args": {"query": q}}]
    elif _CN_COMPARE.search(q) and len(names) >= 2:
        plan = [{"tool": "compare", "args": {"names": names[:3]}}]
    # "研究方向/专长"：走档案（dossier），这是 M17 之后才有的能力
    elif names and _CN_AREA.search(q) and not _CN_WORKS.search(q):
        plan = [{"tool": "research_area", "args": {"name": names[0]}}]
    elif len(names) >= 2 and (_CN_REL.search(q) or _CN_WORKS.search(q)):
        plan = [{"tool": "relation", "args": {"name_a": names[0], "name_b": names[1]}}]
    elif (len(names) == 1 and _CN_REL.search(q)
          and re.search(r"(?:[一-龥A-Za-z]{2,}[和与及、][一-龥A-Za-z]{2,})", q)
          and not re.search(r"和谁|与谁|谁与|谁和|和哪些|与哪些|和其他|与其他|和什么|与什么|合作者和", q)):
        # Avoid answering a question about two people with one person's top neighbors.
        plan = [{"tool": "relation", "args": {"name_a": names[0]}}]
    elif names and _CN_REL.search(q):
        plan = [{"tool": "collaborators", "args": {"name": names[0]}}]
    elif _CN_COLLAB.search(q) and names:
        plan = [{"tool": "collaborators", "args": {"name": names[0]}}]
    elif names and (_CN_PROFILE.search(q) or q.strip() == names[0]):
        # 只有抽到了"像人名"的片段才走画像；否则"介绍某个领域"应走找专家
        plan = [{"tool": "profile", "args": {"name": names[0]}}]
    elif _CITE_CHAIN.search(q):
        # 引用链要排在 works 之前：否则"这篇论文引用了谁"会被"论文"抢走
        # "两跳/间接/谁影响了" → 多走一层（仍只走库内边）
        _hops = 2 if re.search(r"两跳|二跳|间接|影响|传播|谁引用过|多跳", q) else 1
        wid = re.search(r"(?:论文|wid|#)\s*#?\s*(\d+)(?![0-9])", q, re.I)
        plan = [{"tool": "citations", "args": {"query": wid.group(1) if wid else _cite_query(q), "hops": _hops}}]
    elif _CN_WORKS.search(q):
        author = next((n for n in names if _known_person(n)), "")
        args = {"query": q, "name": author} if author else {"query": q_en}
        plan = [{"tool": "works", "args": args}]
    else:
        # q_en 是"只留拉丁字母"的版本，会把"中国/呼吸/机构是"这些中文条件全删掉。
        # 带结构化条件的查询必须传原文，否则 facet 只看到英文残片（踩过：
        # "中国呼吸专家，机构是 Capital Medical University" 被解析成主题=Capital Medical）。
        from app import facets as facet_mod
        _f = facet_mod.parse(q)
        _structured = any([_f.get("country"), _f.get("inst_kind"),
                           _f.get("inst_name"), _f.get("cites_min")])
        # 指代问题（"他们谁论文最多"）本身没有结构化条件，但必须传原文：
        # q_en 会把"他们"删掉，上下文就断了（踩过：直接跑到网络兜底）
        from app.context import has_anaphora as _has_anaphora
        # 纯中文问题会被 latin_query 清成空串（"引用最多的呼吸专家" → ""），
        # 空检索必然 0 结果 → 拒答 → 联网。这里兜住：没有拉丁片段就用原文。
        _keep = _structured or _has_anaphora(q) or not (q_en or "").strip()
        plan = [{"tool": "find_expert", "args": {"query": q if _keep else q_en,
                                                   "sid": state.get("sid") or ""}}]
    _hint = state.get("hint") or None
    if _hint:
        for p in plan:
            if p.get("tool") == "find_expert":
                p.setdefault("args", {})["hint"] = _hint
    return {"plan": plan, "query_en": q_en}


def _run_tool(step: dict) -> dict:
    name, args = step["tool"], dict(step.get("args") or {})
    from app.coauthorship import candidates
    for field, pid_field in (("name","pid"), ("name_a","pid_a"), ("name_b","pid_b")):
        if args.get(field) and not args.get(pid_field):
            choices = candidates(args[field])
            if len(choices) > 1:
                return {"tool": name, "items": [], "choices": choices, "count": 0,
                        "error": "同名记录，请先按机构或英文名确认作者编号"}
    if name == "compare":
        for nm in args.get("names") or []:
            choices = candidates(nm)
            if len(choices) > 1:
                return {"tool": name, "items": [], "choices": choices, "count": 0}
    if name == "find_expert":
        return tool_find_expert(**args)
    if name == "profile":
        return tool_profile(**args)
    if name == "collaborators":
        return tool_collaborators(**args)
    if name == "citations":
        return tool_citations(**args)
    if name == "task":
        return tool_task(**args)
    if name == "relation":
        return tool_relation(**args)
    if name == "research_area":
        return tool_research_area(**args)
    if name == "works":
        return tool_works(**args)
    if name == "compare":
        return tool_compare(**args)
    return {"tool": name, "items": [], "count": 0}

"""实际调用工具并收集证据"""
def execute_node(state: AgentState) -> dict:
    plan = state.get("plan") or []
    results = []
    for step in plan:
        results.append(_run_tool(step))
    return {"evidence": results}


# ---------------- 作答 ----------------
def _cite(kind: str, ref_id: int, label: str, extra: dict | None = None) -> dict:
    return {"kind": kind, "id": ref_id, "label": label, **(extra or {})}

# 根据证据组织最终输出
def compose_node(state: AgentState) -> dict:
    ev = state.get("evidence") or []
    first = ev[0] if ev else {"tool": "none", "items": [], "count": 0}
    tool, items = first.get("tool"), first.get("items") or []

    if first.get("choices"):
        return {"refused": False, "answer": "有多条同名记录，请用序号选择，例如“第二位”。\n" +
                "\n".join(f"{i}. {p['name']} · {label_inst(p.get('last_inst')) or '机构未标注'}"
                          f" · 收录 {p.get('works_count') or 0} 篇 · #{p['pid']}"
                          for i, p in enumerate(first["choices"], 1)),
                "citations": [_cite("person", p["pid"], p["name"], {"inst": label_inst(p.get("last_inst"))})
                              for p in first["choices"]]}
    if not items:
        return {
            "refused": True,
            "reason": f"{tool} 没有返回结果",
            "answer": "当前库没有找到匹配记录，请尝试具体的学者姓名、论文标题或英文主题。",
            "citations": [],
        }

    if tool == "find_expert":
        # facet 模式：先回显"我理解成了什么条件"，再给结果（用户可纠正）
        if first.get("mode") == "facet":
            r0 = first
            f = r0.get("facets") or {}
            from app.facets import COUNTRY_ZH, KIND_ZH
            scope = []
            if f.get("topic"):
                scope.append(f"研究方向为{f['topic']}")
            if f.get("country"):
                scope.append("机构位于" + COUNTRY_ZH.get(f["country"], f["country"]))
            if f.get("inst_kind"):
                scope.append("机构类型为" + KIND_ZH.get(f["inst_kind"], f["inst_kind"]))
            if f.get("inst_name"):
                scope.append("机构名称含" + f["inst_name"])
            if f.get("cites_min"):
                scope.append(f"来源总被引至少 {f['cites_min']:,} 次")
            if r0.get("inherited"):
                scope.insert(0, f"限定在上一组 {r0['inherited']} 位学者中")
            requested_count = any(n.startswith("取前") for n in r0.get("notes") or [])
            visible = r0.get("items", [])[:50 if requested_count else 5]
            total = r0.get("total") or len(visible)
            summary = f"库内初筛得到 **{total} 位学者**"
            if total > len(visible):
                summary += f"，以下列出其中 {len(visible)} 位"
            lines = (["，".join(scope) + "。"] if scope else []) + [summary + "。", ""]
            cites = []
            for i, it in enumerate(visible, 1):
                cc = it.get("country")
                place = COUNTRY_ZH.get(cc, cc) if cc else ""
                org = label_inst(it.get("inst") or "") or "机构未标注"
                details = [org]
                if place and not f.get("country"):
                    details.append(place)
                if it.get("cited_by_count") is not None:
                    details.append(f"来源总被引 {it['cited_by_count']:,} 次")
                if it.get("work_hits"):
                    details.append(f"库内 {it['work_hits']} 篇论文标题匹配")
                name = it.get("name_zh") or it["name"]
                lines.append(f"{i}. **{name}** · " + " · ".join(details))
                cites.append(_cite("person", it["pid"], name, {"country": cc, "inst": org}))
            answer = "\n".join(lines)
        else:
            lines = ["找到以下相关专家（按相关度）："]
            cites = []
            for i, it in enumerate(items[:5], 1):
                label = f"{it['name_zh']}（{it['name']}）" if it.get("name_zh") else it["name"]
                lines.append(f"{i}. **{label}** — {it.get('inst') or '机构未知'}；"
                             f"样本内 {it['works']} 篇 / 来源总被引 {it['cites']:,}")
                for p in (it.get("passages") or [])[:1]:
                    snippet = (p.get("text") or "")[:110].replace("\n", " ")
                    lines.append(f"   > 证据（{p.get('year')}《{(p.get('title') or '')[:40]}》）：{snippet}…")
                cites.append(_cite("person", it["pid"], it["name"],
                                   {"inst": it.get("inst"), "works": it["works"],
                                    "passages": len(it.get("passages") or [])}))
            answer = "\n".join(lines)

    elif tool == "task":
        it = items[0] if items else {}
        answer = it.get("report") or it.get("note") or "这次任务没有产出报告。"
        if it.get("cached"):
            answer = "（这是上次的结论，语料未变，直接复用）\n\n" + answer
        cites = [_cite("person", p["pid"], p.get("name_zh") or p.get("name"))
                 for p in (it.get("people") or [])[:5]]
    elif tool == "relation":
        it = items[0]
        an = it["a"].get("name_zh") or it["a"]["name"]
        bn = it["b"].get("name_zh") or it["b"]["name"]
        if it.get("direct"):
            answer = (f"**{an}** 与 **{bn}** 是直接合作者："
                      f"在当前库中共同署名 **{it['shared']}** 篇论文。")
            cites = [_cite("person", it["a"]["pid"], an),
                     _cite("person", it["b"]["pid"], bn)]
            cites.extend(_cite("work", w["wid"], w["title"]) for w in it.get("papers", []))
        elif it.get("path"):
            names_zh = []
            conn = connect()
            try:
                for pid in it["path"]:
                    r = conn.execute("SELECT name,name_zh FROM people WHERE pid=?",
                                     (pid,)).fetchone()
                    names_zh.append((r["name_zh"] or r["name"]) if r else str(pid))
            finally:
                conn.close()
            answer = (f"**{an}** 与 **{bn}** 在当前样本中未找到直接共著，"
                      f"但存在 **{it['hops']} 跳**合作链：\n" + " → ".join(names_zh))
            cites = [_cite("person", it["a"]["pid"], an), _cite("person", it["b"]["pid"], bn)]
        else:
            answer = (f"**{an}** 与 **{bn}** 在库内 4 跳内没有连通路径——"
                      "当前样本覆盖有限，无法推断库外关系。")
            cites = [_cite("person", it["a"]["pid"], an), _cite("person", it["b"]["pid"], bn)]
    elif tool == "profile":
        p = items[0]
        works = p.get("works") or []
        name = p.get("name_zh") or p["name"]
        label = f"**{name}**"
        if p.get("name") and p["name"] != name:
            label += f"（{p['name']}）"
        inst = p.get("inst_zh") or p.get("last_inst")
        topics = (p.get("topics_zh") or p.get("topics") or [])[:5]
        intro = f"{label}的署名机构为{inst}。" if inst else f"{label}的机构信息暂缺。"
        if topics:
            intro += f"研究主题包括{'、'.join(topics)}。"
        count = p.get("local_works_count", p.get("works_count")) or 0
        lines = [intro]
        if p.get("source") == "auto_expand":
            lines.append(f"从 OpenAlex 自动补充。库内关联 {count:,} 篇作品，这些作品合计被引 "
                         f"{p.get('local_works_cites') or 0:,} 次。")
        else:
            lines.append(f"库内关联 {count:,} 篇作品，来源记录总被引 {p.get('cited_by_count') or 0:,} 次。")
        if p.get("status") in ("pending", "rejected"):
            lines.append("这条作者记录尚未通过身份核验，署名可能涉及同名作者。")
        if works:
            lines.append("\n**库内高被引论文**")
            for i, w in enumerate(works[:3], 1):
                lines.append(f"{i}. {w.get('title')}（{w.get('year') or '年份未知'}，被引 {w.get('cites') or 0:,} 次）")
        answer = "\n".join(lines)
        cites = [_cite("person", p["pid"], name, {"inst": inst})] + [
            _cite("work", w["wid"], w.get("title") or "", {"year": w.get("year"), "venue": w.get("venue")})
            for w in works[:3]]

    elif tool == "collaborators":
        anchor = first.get("anchor") or {}
        anchor_name = anchor.get("name_zh") or anchor.get("name", "")
        lines = [f"**{anchor_name}**的合作者，按库内共著论文数排序"]
        cites = [_cite("person", anchor.get("pid", 0), anchor_name, {"inst": label_inst(anchor.get("last_inst"))})]
        for i, n in enumerate(items[:8], 1):
            lines.append(f"{i}. **{n.get('name_zh') or n.get('name')}** · 共同论文 {n.get('weight')} 篇"
                         f" · {label_inst(n.get('last_inst')) or '机构未标注'}")
            cites.append(_cite("person", n["pid"], n.get("name_zh") or n.get("name", ""),
                               {"inst": label_inst(n.get("last_inst"))}))
        answer = "\n".join(lines)

    elif tool == "research_area":
        it = items[0]
        lines = [f"**{it['name']}** 的研究方向（基于收录的 {it['works']} 篇论文）",
                 f"- h-index {it['h_index']} / 被引合计 {it['cites']:,} / "
                 f"{it['first_year']}–{it['last_year']}"]
        if it.get("topics"):
            lines.append("- 收录主题包括" + "、".join(it["topics"]))
        if it.get("recent"):
            lines.append("- 近五年高频主题：" +
                         "、".join(f"{w}({n})" for w, n in it["recent"]))
        if it.get("early"):
            lines.append("- 早期高频主题：" +
                         "、".join(f"{w}({n})" for w, n in it["early"]))
        if it.get("top_venues"):
            lines.append("- 高频期刊：" +
                         "、".join(f"{v[0]}({v[1]})" for v in it["top_venues"]))
        lines.append("- 说明：主题由论文标题词频统计得出，用于描述研究重心，不代表水平高低。")
        answer = "\n".join(lines)
        cites = [_cite("person", it["pid"], it["name"])]
    elif tool == "citations":
        it = items[0]
        lines = [f"《{it['title']}》（{it.get('year') or '年份未知'}，"
                 f"被引 {it.get('cites') or 0}）"]
        lines.append(f"- 它引用了 **{it['refs_total']}** 篇，其中 **{it['refs_in_corpus']}** 篇在本库；"
                     f"被库内 **{it['cited_by_total']}** 篇引用")
        if it.get("refs"):
            lines.append("- 它引用的（前几条）：")
            for i, r in enumerate(it["refs"][:5], 1):
                if r.get("ref_wid"):
                    lines.append(f"  {i}. 《{r.get('title') or '(无标题)'}》"
                                 f"（{r.get('year') or '—'}，被引 {r.get('cites') or 0}）")
                else:
                    lines.append(f"  {i}. 库外论文 `{r.get('ref_openalex')}`（只有 id，本库未收录）")
        if it.get("cited_by"):
            lines.append("- 引用它的（库内）：")
            for i, r in enumerate(it["cited_by"][:5], 1):
                lines.append(f"  {i}. 《{r.get('title') or '(无标题)'}》"
                             f"（{r.get('year') or '—'}，被引 {r.get('cites') or 0}）")
        if not it["refs_total"] and not it["cited_by_total"]:
            lines.append("- 本库还没有这篇论文的引用记录（可能刚入库，引用抓取未覆盖）。")
        ch = it.get("chain")
        if ch:
            if ch.get("found") and ch.get("paths"):
                by_wid = {n["wid"]: n for n in ch["nodes"]}
                lines.append("- 两跳链（仅库内，A ← B 表示 B 引用了 A）：")
                for i, path in enumerate(ch["paths"][:5], 1):
                    titles = " ← ".join(
                        f"《{(by_wid.get(w) or {}).get('title') or w}》" for w in path)
                    lines.append(f"  {i}. {titles}")
                if ch.get("truncated"):
                    lines.append(f"  （节点超过上限，只展示前 {len(ch['nodes'])} 篇）")
            elif ch.get("found"):
                lines.append("- 两跳链：本库内没有两跳引用路径（被引论文多指向库外）。")
        answer = "\n".join(lines)
        cites = [_cite("work", it["wid"], it["title"], {"year": it.get("year")})]
        for row in it.get("refs", []) + it.get("cited_by", []):
            wid = row.get("ref_wid") or row.get("wid")
            if wid and row.get("title"):
                cites.append(_cite("work", wid, row["title"]))

    elif tool == "works":
        lines = [(f"**{first['author']}** 的库内论文：" if first.get("author") else "相关论文：")]
        cites = []
        for i, w in enumerate(items[:5], 1):
            lines.append(f"{i}. {w.get('year')}《{w.get('title')}》"
                         f"（{w.get('venue') or '未知来源'}，被引 {w.get('cites')}）")
            cites.append(_cite("work", w["wid"], w.get("title") or "",
                               {"year":w.get("year"), "venue":w.get("venue")}))
        answer = "\n".join(lines)

    elif tool == "compare":
        lines = ["按库内关联作品比较，合作者按共同署名去重。"]
        for it in items:
            topics = (it.get("topics_zh") or it.get("topics") or [])[:3]
            lines.append(f"- **{it.get('name_zh') or it['name']}**：{it['works_count']} 篇 / "
                         f"被引 {it['cited_by_count']:,} / 合作者 {it['collab']} 人 / "
                         f"主题 {'、'.join(topics) or '未标注'}")
        answer = "\n".join(lines)
        cites = [_cite("person", it["pid"], it["name"]) for it in items]
    else:
        answer, cites = "（未支持的工具）", []

    return {"answer": answer, "citations": cites, "refused": False, "reason": ""}


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("planner", plan_node)
    g.add_node("execute", execute_node)
    g.add_node("compose", compose_node)
    g.add_edge(START, "planner")
    g.add_edge("planner", "execute")
    g.add_edge("execute", "compose")
    g.add_edge("compose", END)
    return g.compile()


_GRAPH = None


def get_agent():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


def answer(query: str, allow_fallback: bool = True, sid: str = "",
           hint: dict | None = None) -> dict:
    out = get_agent().invoke({"query": query, "evidence": [], "sid": sid,
                              "hint": hint or None})
    r = {"query": query, "plan": out.get("plan", []),
         "answer": out.get("answer", ""), "citations": out.get("citations", []),
         "refused": bool(out.get("refused")), "reason": out.get("reason", ""),
         # 工具的结构化结果（叙述层要用它讲"这一步拿到了什么"）
         "evidence": out.get("evidence") or []}
    # 记忆说明：让用户知道"系统记得你"，但要能看出是记忆而非事实
    if hint and not r["refused"] and ((r["evidence"] or [{}])[0].get("memory") or {}).get("fills"):
        try:
            from app import memory_recall
            _n = memory_recall.note(hint)
            if _n and _n not in r["answer"]:
                r["answer"] = _n + chr(10) + r["answer"]
                r["memory" ] = {"note": _n, "facts": hint.get("facts") or [],
                                "fills": (r.get("evidence") or [{}])[0].get("memory") or {}}
        except Exception:
            pass
    # 多轮收窄：把"下一步还能怎么筛"带给调用方（/chat 与 SSE 都透传）
    ev0 = (r["evidence"] or [{}])[0]
    r["refinements"] = ev0.get("refinements") or []
    # 兜底路由：库内没有证据时改走公开网络检索，结果明确标注来源
    # allow_fallback=False 时不做兜底——Supervisor 需要看到"纯库内结果"才能仲裁
    if r["refused"] and allow_fallback:
        try:
            from app import websearch
            if websearch.available():
                fb = websearch.answer(query)
                if fb.get("ok"):
                    r.update(answer=fb["text"], citations=fb["citations"],
                             refused=False, fallback="anysearch",
                             reason="知识库无直接证据，已转 AnySearch 公开网络检索")
        except Exception as exc:      # 兜底失败就保持原拒答
            r["fallback_error"] = f"{type(exc).__name__}: {exc}"
    return r

# 澄清时给用户的可点方向：库里专家最多的**具体**研究方向。
# 太泛的学科词（Medicine/Biology）点进去仍然是汪洋大海，优先多词的具体主题。
_TOPIC_GENERIC = {
    "medicine", "internal medicine", "biology", "chemistry", "physics",
    "mathematics", "statistics", "computer science", "engineering", "science",
    "materials science", "psychology", "sociology", "economics", "political science",
    "geography", "geology", "history", "philosophy", "art", "business", "law",
    "education", "environmental science", "biochemistry", "genetics", "pathology",
    "neuroscience", "immunology", "oncology", "cancer", "public health",
}
_TOP_CACHE: dict = {"ts": 0.0, "items": []}


def top_topics(limit: int = 6) -> list[str]:
    """库里专家最多的具体研究方向（用于"推荐几个专家"时的可点建议）。"""
    import time as _t
    from app import tenant
    path = str(tenant.current_db_path())
    cached = _TOP_CACHE.copy()
    if cached.get("path") == path and cached["items"] and (_t.time() - cached["ts"]) < 3600:
        return list(cached["items"])[:limit]
    conn = connect()
    try:
        rows = conn.execute(
            """SELECT j.value AS topic, COUNT(*) AS n
               FROM people p, json_each(p.topics) j
               WHERE p.status='published'
                 AND length(j.value) BETWEEN 4 AND 48
               GROUP BY j.value
               HAVING n >= 8
               ORDER BY n DESC
               LIMIT 400""").fetchall()
    except Exception:
        rows = []
    finally:
        conn.close()
    scored = []
    for r in rows:
        t = (r["topic"] or "").strip()
        low = t.lower()
        if not t or low in _TOPIC_GENERIC:
            continue
        if any(ch.isdigit() for ch in t):
            continue
        # 单词短词（Gene/Cell/Disease）对用户没有指向性，只留多词或较长的主题
        if " " not in t and len(t) < 8:
            continue
        n = int(r["n"] or 0)
        # 多词主题更具体，给一点加权；单词的泛学科词排后面
        scored.append((n + (200 if " " in t else 0), t))
    scored.sort(reverse=True)
    items = [t for _, t in scored[:40]]
    _TOP_CACHE.update(ts=_t.time(), items=items, path=path)
    return items[:limit]
