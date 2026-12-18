"""Resolve short academic follow-ups against the IDs in the last verified answer.

The HTTP layer supplies an already scoped sid. No browser-supplied transcript
is accepted as evidence. The ordered lists match the visible result order.
"""

from __future__ import annotations

import re
from contextlib import closing

from app import agent, context
from app.db import connect

_ORDINAL = re.compile(r"第\s*([一二三四五六七八九十]|[0-9]{1,2})\s*(位|名|个|篇|条)")
_PERSON = re.compile(
    r"(?:^|[，。？\s]|那|介绍|一下|看看|请问|请介绍|关于|说说|想了解|帮我查)(?:他|她)(?!们|人|者)|这位|该学者|这名学者|上述学者|此人"
)
_PAPER = re.compile(r"(?:这|那|上面这|该)篇|这篇|该论文|这项研究|这篇文章|这项工作|这篇文献|它(?!们)")
_BOTH = re.compile(r"他们|她们|两人|二人|这两位|两位学者|两者|这俩|他俩|她俩")
_COAUTHOR = re.compile(r"合作|共著|共同署名|共同发表|共同论文|合著")
_YEAR = re.compile(r"(?<!\d)((?:19|20)[0-9]{2})\s*年")
_PEAK = re.compile(r"哪一?年|年份|高峰|最密切|最多的年")
_AUTHORS = re.compile(r"作者|谁写|谁发表|谁参与|谁署名|署名|谁撰写")
_PAPERS = re.compile(r"论文|代表作|作品|文章|文献|发表")
# Only the complete question may match. A name inside a longer request does
# not turn a comparison, a topic filter or a relationship into a biography.
_ADDRESS = re.compile(r"^(?:请问|麻烦你?|请|能否|能不能|可以)?[，,\s]*(?:帮我|给我|向我)?\s*")
_INTRO = re.compile(
    r"^(?:(?:简单|详细|简要)?(?:介绍|说说|讲讲|了解|查查|看看)(?:一下|下)?|"
    r"我想(?:了解|认识)(?:一下)?|谁是|who\s+is\s+|(?:please\s+)?(?:introduce|tell me about)\s+)\s*",
    re.I,
)
_DIRECT = (
    (
        "collaborators",
        re.compile(
            r"的?(?:有哪些|有哪几位)?(?:主要)?合作者(?:有哪些|是谁|都有谁|有谁)?$|(?:和|跟|与)谁合作(?:过)?$"
        ),
    ),
    ("research_area", re.compile(r"(?:的)?(?:主要)?研究(?:方向|领域)(?:是什么|有哪些)?$|(?:主要)?研究什么$")),
    ("works", re.compile(r"(?:的)?(?:有哪些|发表过哪些)?(?:代表作|代表性论文|论文)(?:有哪些|是什么)?$")),
    (
        "profile",
        re.compile(r"是(?:谁|哪位|什么人)$|的?(?:个人简介|简介|个人资料|学术背景|学术画像|资料|背景)$"),
    ),
)
_PROMPTS = {
    "profile": ["这位学者的研究方向是什么？", "这位学者有哪些合作者？", "看看这位学者的代表作"],
    "research_area": ["这位学者有哪些代表作？", "这位学者有哪些合作者？"],
    "find_expert": ["介绍第一位", "他们中谁被引最多？", "前两位有合作吗？"],
    "compare": ["他们有合作吗？", "介绍第一位"],
    "collaborators": ["介绍第一位合作者", "这位学者和第一位合作者有哪些共同论文？"],
    "relation": ["他们哪年合作最多？", "他们最新的共同论文有哪些？"],
    "works": ["第一篇的作者有哪些？", "第一篇被哪些论文引用？"],
    "citations": ["这篇论文的作者有哪些？", "这篇论文的摘要是什么？"],
    "authors": ["这篇论文引用了哪些论文？", "介绍第一位作者"],
}


def _suggestions(tool, focus):
    prompts = _PROMPTS.get(tool, [])
    if tool == "find_expert" and len(focus.get("people", [])) < 2:
        prompts = prompts[:1]
    if tool == "relation" and not focus.get("works"):
        prompts = []
    return [{"query": q, "label": q.rstrip("？")} for q in prompts]


def record(sid, query, result):
    """Keep references, never the generated prose, as the source for local lookups."""
    if not sid or result.get("finish_reason") in ("cancelled", "timeout", "error", "budget"):
        return
    if result.get("finish_reason") in ("memory_answer", "disclosure") or result.get("keep_context"):
        return
    if result.get("finish_reason") == "clarify" and not any(
        ev.get("choices") for ev in result.get("evidence") or []
    ):
        return
    if result.get("refused"):
        context.clear(sid)
        return
    ev = next((row for row in result.get("evidence") or [] if row.get("items") or row.get("choices")), {})
    tool = ev.get("tool")
    if not tool:
        context.clear(sid)
        return
    people = [c["id"] for c in result.get("citations", []) if c.get("kind") == "person" and c.get("id")]
    works = [c["id"] for c in result.get("citations", []) if c.get("kind") == "work" and c.get("id")]
    focus = {"people": people, "works": works}
    if ev.get("choices"):
        tool = "choices"
    elif tool in ("research_area", "profile") and people:
        focus["person"] = people[0]
    elif tool == "collaborators" and ev.get("anchor"):
        focus["person"] = ev["anchor"]["pid"]
        focus["people"] = [p for p in people if p != focus["person"]]
    elif tool == "relation":
        pair = ev["items"][0]
        focus["pair"] = [pair["a"]["pid"], pair["b"]["pid"]]
    elif tool == "citations":
        focus["work"] = ev["items"][0]["wid"]
    elif tool == "works" and len(works) == 1:
        focus["work"] = works[0]
    focus.update(result.pop("_focus", {}))
    focus["tool"] = tool
    current = context.load(sid) if tool == "find_expert" else None
    facets = dict(current["facets"]) if current else {}
    facets.pop("openalex", None)
    facets["focus"] = focus
    context.save(sid, query, focus["people"], facets)
    suggested = _suggestions(tool, focus)
    if not result.get("refinements"):
        result["refinements"] = suggested


def _clarify(message):
    return {
        "answer": message,
        "refused": False,
        "citations": [],
        "finish_reason": "clarify",
        "keep_context": True,
        "evidence": [],
    }


def _render(ev, label, **focus):
    if not ev.get("items"):
        return _clarify("在当前资料库中没有找到对应记录。可以换一个条件，或直接告诉我学者姓名、论文编号。")
    return {
        **agent.compose_node({"evidence": [ev]}),
        "evidence": [ev],
        "plan": [{"tool": ev["tool"]}],
        "context_label": label,
        "_focus": focus,
    }


def _name(pid):
    row = agent._resolve_person(pid, None)
    return (row.get("name_zh") or row["name"]) if row else ""


def named_query(query):
    """Return a candidate name and requested tool, without assuming an identity."""
    q = " ".join(query.split()).rstrip(" ?？。！!、")
    if not q or len(q) > 120:
        return None
    q = re.sub(r"(?<=[一-龥]) +(?=[一-龥])", "", q)
    q = _ADDRESS.sub("", q)
    q = re.sub(r"(?:呢|吗|呀|啊|吧)$", "", q)
    name = _INTRO.sub("", q)
    tool = "profile"
    for kind, pattern in _DIRECT:
        suffix = pattern.search(name)
        if suffix:
            name, tool = name[: suffix.start()], kind
            break
    name = re.sub(r"(?:教授|院士|老师|博士|先生|女士)$", "", name.strip()).strip(' “”「」"')
    if not name or not re.fullmatch(r"[\w.'’·‐\- ]+", name):
        return None
    return name, tool, q


def compare_pair(query):
    from app.coauthorship import candidates

    # Only route an exact two-person comparison here. More complex analyses need the planner.
    match = re.fullmatch(
        r"(?:请|帮我|请帮我)?(?:对比|比较)(?:一下)?\s*(.{2,65}?)\s*(?:和|与|、|以及| vs )\s*(.{2,65}?)\s*[?？。]?",
        query.strip(),
        re.I,
    )
    if match:
        names = [name.strip() for name in match.groups()]
        rows = [candidates(name) for name in names]
        if all(rows):
            if any(len(found) > 1 for found in rows):
                return _clarify("有同名记录，请用完整英文姓名指定两位学者。")
            if rows[0][0]["pid"] == rows[1][0]["pid"]:
                return _clarify("两个姓名指向同一条记录，请再指定另一位学者。")
            return _render(agent.tool_compare(names), "、".join(names))
    return None


def lookup(query):
    """Answer short, exact-name questions against the active tenant's records."""
    from app.coauthorship import candidates

    parsed = named_query(query)
    if not parsed:
        return None
    name, tool, q = parsed
    matches = candidates(name)
    if not matches:
        # Do not pass unknown, explicit identity questions to a topical search.
        # "介绍计算机视觉" and compound requests still need the planner.
        if (
            re.fullmatch(r"(?:[\u4e00-\u9fff]{2,4}(?:是谁|是哪位|是什么人)|谁是[\u4e00-\u9fff]{2,4})", q)
            and "的" not in q
            and not agent.extract_names(q)
        ) or re.fullmatch(r"who is [a-z.'’‐\-]+(?: [a-z.'’‐\-]+){1,3}", q, re.I):
            return {
                "answer": "当前库里没有与这个姓名完全匹配的学者。可以提供完整英文名，或核对姓名后再试。",
                "refused": True,
                "citations": [],
                "evidence": [],
                "finish_reason": "no_evidence",
            }
        return None
    if len(matches) > 1:
        ev = {"tool": tool, "choices": matches, "items": [], "count": 0}
        return {
            **agent.compose_node({"evidence": [ev]}),
            "evidence": [ev],
            "plan": [{"tool": tool}],
            "finish_reason": "clarify",
        }
    pid = matches[0]["pid"]
    args = {"pid": pid}
    if tool == "works":
        args["query"] = ""
    ev = agent._run_tool({"tool": tool, "args": args})
    result = {**agent.compose_node({"evidence": [ev]}), "evidence": [ev], "plan": [{"tool": tool}]}
    if tool == "works" and ev.get("items"):
        result["_focus"] = {"person": pid, "people": [pid]}
    return result


def _person_result(pid, q, ordered):
    name = _name(pid)
    if not name:
        return _clarify("找不到这位学者，请重新输入姓名。")
    if "合作者" in q and _ORDINAL.search(q) and re.search("介绍|是谁|画像", q):
        return _render(agent.tool_profile(pid=pid), name, people=ordered)
    if _COAUTHOR.search(q):
        return _render(agent.tool_collaborators(pid=pid), name)
    if _PAPERS.search(q):
        topic = re.search(r"关于(.+?)的(?:论文|文章)", q)
        keyword = topic[1] if topic else ("最新" if "最近" in q or "最新" in q else "")
        return _render(agent.tool_works(query=keyword, pid=pid), name, person=pid, people=ordered)
    if re.search(r"研究方向|专长|研究什么|领域|擅长|方向", q):
        return _render(agent.tool_research_area(pid=pid), name, people=ordered)
    if re.search(
        r"介绍|资料|画像|是谁|哪位|多少|机构|单位|背景|哪家|哪所|看看|第.+呢|详细|具体|来自|展开", q
    ) or _ORDINAL.search(q):
        return _render(agent.tool_profile(pid=pid), name, people=ordered)
    return None


def _paper_result(wid, q, ordered):
    label = f"论文 #{wid}"
    if re.search(r"摘要|主要内容|讲了什么|研究了什么|内容|结论|总结|主要讲", q):
        with closing(connect()) as db:
            info = db.execute("SELECT title,abstract FROM works WHERE wid=?", (wid,)).fetchone()
        if not info:
            return _clarify("该论文已不在当前资料库，请重新检索。")
        abstract = (info["abstract"] or "").strip()
        preview = abstract[:1000] + ("…" if len(abstract) > 1000 else "")
        content = (
            "以下为库内摘要原文节选。\n" + preview
            if preview
            else "资料库没有收录摘要。请打开论文来源核对研究内容。"
        )
        return {
            "answer": f"《{info['title']}》\n{content}",
            "context_label": label,
            "plan": [{"tool": "works"}],
            "refused": False,
            "_focus": {"work": wid, "works": ordered},
            "evidence": [{"tool": "abstract", "items": [{"wid": wid}]}],
            "citations": [{"kind": "work", "id": wid, "label": info["title"]}],
        }
    if not _AUTHORS.search(q):
        return _render(agent.tool_citations(wid=wid), label, works=ordered)
    with closing(connect()) as db:
        work = db.execute("SELECT title FROM works WHERE wid=?", (wid,)).fetchone()
        authors = [
            dict(row)
            for row in db.execute(
                "SELECT p.pid,p.name,p.name_zh FROM people p JOIN work_authors a USING(pid) "
                "WHERE a.wid=? ORDER BY a.position, p.pid",
                (wid,),
            )
        ]
    if not work or not authors:
        return _clarify("这篇论文缺少可核对的库内署名。")
    names = [p["name_zh"] or p["name"] for p in authors]
    cites = [{"kind": "work", "id": wid, "label": work[0]}]
    cites.extend({"kind": "person", "id": p["pid"], "label": n} for p, n in zip(authors, names))
    return {
        "answer": f"《{work[0]}》可核对到 **{len(names)} 位库内作者**。按署名顺序为"
        + "、".join(names)
        + "。完整名单请以论文原文为准。",
        "refused": False,
        "context_label": label,
        "_focus": {"work": wid, "works": ordered},
        "citations": cites,
        "evidence": [{"tool": "authors", "items": authors}],
        "plan": [{"tool": "authors"}],
    }


def _pair_result(pair, q, year):
    a, b = pair
    label = f"{_name(a)} 与 {_name(b)}"
    if not (year or _PEAK.search(q) or re.search(r"最新|最早|最近", q)):
        return _render(agent.tool_relation(pid_a=a, pid_b=b), label)
    with closing(connect()) as db:
        base = """ FROM works w JOIN work_authors x ON x.wid=w.wid
            JOIN work_authors y ON y.wid=w.wid WHERE x.pid=? AND y.pid=?"""
        counts = db.execute(
            "SELECT w.year,COUNT(DISTINCT w.wid)"
            + base
            + " AND w.year IS NOT NULL GROUP BY w.year ORDER BY 2 DESC,1 DESC",
            (a, b),
        ).fetchall()
        if not counts:
            return _clarify("当前库中没有这两位学者已标明年份的共著论文。")
        years = dict(counts)
        if year:
            selected = int(year[1])
        elif "最早" in q:
            selected = min(years)
        elif re.search("最新|最近", q):
            selected = max(years)
        else:
            selected = counts[0][0]
        if selected not in years:
            return _clarify(f"库内未找到 {label} 在 {selected} 年的共著记录。可以换个年份继续查。")
        rows = [
            dict(r)
            for r in db.execute(
                "SELECT DISTINCT w.wid,w.title,w.venue,w.year,w.cites"
                + base
                + " AND w.year=? ORDER BY w.wid LIMIT 5",
                (a, b, selected),
            )
        ]
    ev = {"tool": "works", "count": len(rows), "items": rows}
    r = _render(ev, label, pair=pair, people=list(pair))
    lead = f"**{label}** 在 **{selected} 年**共同发表了 **{years[selected]} 篇**库内论文。"
    if not year and _PEAK.search(q) and not re.search("最新|最近|最早", q):
        tied = "、".join(str(y) for y, n in counts if n == years[selected])
        lead = (
            f"**{label}** 共著最多的年份是 **{tied} 年**，每年 **{years[selected]} 篇**。"
            if "、" in tied
            else f"**{label}** 共著最多的是 **{selected} 年**，共 **{years[selected]} 篇**。"
        )
    if _PEAK.search(q) and not re.search("哪些|列出|清单", q):
        r["answer"] = lead + (f"这里列出其中的 {len(rows)} 篇。" if years[selected] > len(rows) else "")
    else:
        r["answer"] = lead + "\n" + r["answer"].partition("\n")[2]
    return r


def _rank_previous(people, metric):
    """Compare only previously displayed IDs, with one comparable local denominator."""
    marks = ",".join("?" for _ in people)
    with closing(connect()) as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                f"""SELECT p.pid,p.name,p.name_zh,COUNT(w.wid) works,COALESCE(SUM(w.cites),0) cites
                FROM people p LEFT JOIN work_authors a ON a.pid=p.pid
                LEFT JOIN works w ON w.wid=a.wid WHERE p.pid IN ({marks}) GROUP BY p.pid""",
                people,
            )
        ]
    if not rows or not all(p["works"] for p in rows):
        return _clarify("有候选人缺少库内论文，暂时无法按相同口径比较。")
    rows.sort(key=lambda p: (-p[metric], people.index(p["pid"])))
    label, unit = ("库内作品合计被引", "次") if metric == "cites" else ("库内作品数", "篇")
    header = f"仅比较上一组 {len(rows)} 位候选人的{label}。"
    lines = [f"{i}. **{p['name_zh'] or p['name']}** · {p[metric]:,} {unit}" for i, p in enumerate(rows, 1)]
    return {
        "answer": "\n".join([header, *lines]),
        "refused": False,
        "finish_reason": "answer",
        "evidence": [{"tool": "find_expert", "items": rows, "count": len(rows)}],
        "citations": [{"kind": "person", "id": p["pid"], "label": p["name_zh"] or p["name"]} for p in rows],
        "context_label": "上一组学者",
        "refinements": [{"label": "介绍第一位", "query": "介绍第一位"}],
    }


def resolve(sid, query):
    """Handle unambiguous short references before full-text or task routing."""
    q = query.strip()
    if not sid or len(q) > 160:
        return None
    explicit_title = re.fullmatch(r"(?:这篇)?论文引用了(?:谁|什么|哪些论文)[：:]\s*(.+)", q)
    if explicit_title:
        title = explicit_title[1].strip("《》？? ")
        with closing(connect()) as database:
            candidates_by_title = database.execute(
                "SELECT wid FROM works WHERE instr(lower(title),lower(?))>0 AND length(?)>=8 LIMIT 2",
                (title, title),
            ).fetchall()
        if len(candidates_by_title) == 1:
            wid = candidates_by_title[0][0]
            return _render(agent.tool_citations(wid=wid), f"论文 #{wid}", work=wid)
        return _clarify("无法唯一匹配标题，请补充完整论文标题或编号。")
    ordinal, year = _ORDINAL.search(q), _YEAR.search(q)
    both, person, paper = _BOTH.search(q), _PERSON.search(q), _PAPER.search(q)
    rank = context.sort_hint(q) if re.search("他们|她们|这几位|这些|其中|里面|上面|这群|前面|上述", q) else ""
    first_two = re.search("前两位|前两名|前两个人", q)
    if not (rank or ordinal or both or person or paper or year or first_two or _PEAK.search(q)):
        return None
    if re.search(r"审稿|评审|投稿|稿件|我的研究|我研究|论文\s*#?\s*[0-9]+", q):
        return None
    prev = context.load(sid)
    focus = ((prev or {}).get("facets") or {}).get("focus", {})
    if not focus:
        if (rank or person or ordinal or paper) and not agent.extract_names(q):
            return _clarify("当前会话没有可引用的记录。请先告诉我学者姓名、研究方向或论文编号。")
        return None
    names = agent.extract_names(q)
    if names:
        if len(names) == 1 and person and not both and _COAUTHOR.search(q) and focus.get("person"):
            from app.coauthorship import candidates

            match = candidates(names[0])
            if len(match) != 1:
                return _clarify("请用完整的英文名确认另一位学者。")
            if match[0]["pid"] == focus["person"]:
                return _clarify("请再指定另一位不同的学者。")
            return _pair_result((focus["person"], match[0]["pid"]), q, year)
        return None
    people, works, pair = focus.get("people", []), focus.get("works", []), focus.get("pair")
    if rank in ("cites", "works") and not (ordinal or first_two or year or _COAUTHOR.search(q)):
        if not people:
            return _clarify("上一轮没有可比较的学者，请先列出候选人。")
        return _rank_previous(people, rank)
    if first_two and len(people) >= 2:
        a, b = people[:2]
        if _COAUTHOR.search(q):
            return _pair_result((a, b), q, year)
        if re.search("比较|对比|区别", q):
            return _render(agent.tool_compare([_name(a), _name(b)]), "前两位学者")
    if ordinal:
        index = int(ordinal[1]) if ordinal[1].isdigit() else "一二三四五六七八九十".index(ordinal[1]) + 1
        is_work = ordinal[2] in ("篇", "条")
        ids = works if is_work else people
        if not 1 <= index <= len(ids):
            return _clarify("上一轮没有对应序号的记录。请核对列表序号或直接输入姓名、论文编号。")
        if is_work:
            return _paper_result(ids[index - 1], q, works)
        if person and focus.get("person") and _COAUTHOR.search(q):
            return _pair_result((focus["person"], ids[index - 1]), q, year)
        return _person_result(ids[index - 1], q, people)
    if pair and (
        _PEAK.search(q)
        or _COAUTHOR.search(q)
        or year
        and re.search(r"年[的呢？?。]*$|共著|共同|只看", q)
        or both
        and _PAPERS.search(q)
    ):
        return _pair_result(pair, q, year)
    if both and _COAUTHOR.search(q):
        if len(people) == 2:
            return _pair_result(people, q, year)
        return _clarify("请指定要核对的两位学者，例如“前两位有合作吗？”或输入两人的姓名。")
    if person and not both:
        pid = focus.get("person") or (people[0] if len(people) == 1 else None)
        if pid:
            return _person_result(pid, q, people)
        return _clarify("你指的是哪位学者？可以输入姓名，或用“第一位”“第二位”指定。")
    if paper:
        wid = focus.get("work") or (works[0] if len(works) == 1 else None)
        if wid:
            return _paper_result(wid, q, works)
        return _clarify("你指的是哪篇论文？可以说“第一篇”，也可以输入论文编号。")
    return None
