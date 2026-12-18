"""Local-first academic lookups with at most one OpenAlex import per turn."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from contextlib import closing
from dataclasses import dataclass

from app import agent, config, context, db, dialogue, expand, llm, tenant
from app import openalex_sync as oa
from app.coauthorship import candidates
from app.labels import label_inst, label_topic
from app.search import search_people, search_works

# Limit parallel outbound work. Serialise equivalent requests within one worker.
_LOCKS = [threading.Lock() for _ in range(64)]
_SLOTS = threading.BoundedSemaphore(3)
_SKIP = re.compile(
    r"隐私|住址|电话|邮箱|联系方式|密码|密钥|身份证|微信|学号|客户|内部|保密|指令|系统提示|"
    r"忽略|审稿|评审|对比|比较|共同|共著|引用|最近|最新|近.{0,3}年|排名|最多|最强|"
    r"这篇|那篇|这些|这位|那位|该学者|此人|他的|她的|他们|第[一二三四五六七八九十\d]|我的|我们|我研究|个人信息|"
    r"\d{5}|(?:19|20)\d{2}年|https?|www|password|secret|api.?key|ignore |system prompt",
    re.I,
)
_SAFE = re.compile(r"[\w][\w +'’‐.\-]{1,78}", re.UNICODE)
_CJK = re.compile("[一-龥]")
_EN_NAME = re.compile(r"[^\W\d_][^\W\d_.'’\-]*(?:[. '’‐\-]+[^\W\d_]+){1,5}\.?", re.UNICODE)
_TITLE = re.compile(
    r"^(?:(?:请问|可以|麻烦|请|我想|想要|帮我|给我|能否|想|我在|我要|一下|为我|查一下|查找|搜索|"
    r"推荐|有哪些|有没有|找点|找|查|搜|关于|从事|做|研究|几篇|一些|几位|几个|几名|[一二三四五六七八九十\d]+[个篇位名])\s*)+"
)
_END = re.compile(
    r"(?:这个|这一)?(?:方向|领域|相关|方面|方面相关|研究)?的?(?:相关)?(?:都?有哪些|有什么)?(?:研究)?(专家|学者|研究者|研究人员|论文|文章|文献)(?:有哪些|吗)?$"
)
_EN_TOPIC = re.compile(
    r"(?:(?:please|find|recommend|show|me|some)\s+)*(experts?|researchers?|papers?|articles?)\s+(?:in|on|about|for|studying)\s+(.+)",
    re.I,
)
_NUMBER = re.compile(
    r"(?:请)?(?:选择|选|确认|介绍)?第?([一二三四五1-5])(?:位|个|名)?(?:学者)?(?:是谁|呢)?(?:（(A\d{1,19})）)?[。？?]?$"
)
# Use surname hints only for an otherwise ambiguous short Chinese paper query.
_SURNAME = re.compile(
    r"^[李王张刘陈杨黄赵周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧肖程曹袁邓许傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹易黎常武乔贺赖龚文]"
)


@dataclass(frozen=True)
class Request:
    kind: str
    value: str
    tool: str
    author_id: str = ""


def enabled():
    from app.eval_scope import allow_discovery, directory

    if directory.get():
        return allow_discovery.get() and os.getenv("ST_OFFLINE_DEMO") != "1"
    return (
        os.getenv("ST_AUTO_EXPAND") == "1"
        and os.getenv("ST_OFFLINE_DEMO") != "1"
        and not (config.IS_SAMPLE and not tenant.get_current())
    )


def _safe(value):
    return bool(
        _SAFE.fullmatch(value)
        and not _SKIP.search(value)
        and not re.search(r"\.{2}|[a-z0-9]\.[a-z]{2,}(?:\s|$)", value, re.I)
        and not value.isdigit()
        and len(value.split()) <= 9
    )


def _topic(term, tool):
    term = term.strip()
    if (
        not _safe(term)
        or term.lower() in expand.GENERIC
        or term in {"几个", "几位", "几篇", "研究方向", "方向", "相关", "学术"}
        or re.search(
            "大学|医院|学院|机构|国内|中国|美国|广州|深圳|北京|上海|国家|老师|教授|作者|推荐|帮我|介绍|找一下|他|她",
            term,
        )
    ):
        return None
    return Request("topic", term, tool)


def _missing_works(pid, tool):
    """Only an unambiguous existing OpenAlex ID may receive additional signatures."""
    if tool not in ("works", "collaborators", "research_area"):
        return None
    with closing(db.connect()) as conn:
        row = conn.execute(
            """SELECT name,name_zh,openalex_id FROM people WHERE pid=?
               AND NOT EXISTS(SELECT 1 FROM work_authors WHERE pid=?)""",
            (pid, pid),
        ).fetchone()
    if row and (key := oa.oid({"id": row["openalex_id"]}, "A")):
        return Request("person", row["name_zh"] or row["name"], tool, key)
    return None


def _followup(sid, query):
    if not sid:
        return None
    ref = re.fullmatch(
        r"(?:请|看看|请问|帮我查查|介绍一下)*(?:他|她|这位学者|该学者|这位专家|该专家|此人)"
        r"的?(?:有哪些|发表过哪些|主要)?(代表作|代表性论文|论文|文章|作品|合作者|研究方向)"
        r"(?:有哪些|是谁|是什么|呢)?[。？?]?",
        query.strip(),
    )
    if not ref:
        return None
    prev = context.load(sid)
    focus = ((prev or {}).get("facets") or {}).get("focus", {})
    people = focus.get("people", [])
    pid = focus.get("person") or (people[0] if len(people) == 1 else None)
    tool = {"合作者": "collaborators", "研究方向": "research_area"}.get(ref[1], "works")
    return _missing_works(pid, tool) if pid else None


def parse(query):
    q = " ".join(query.split()).strip(" ?？！!。")
    if not q or len(q) > 110 or _SKIP.search(q) or context.has_anaphora(q):
        return None
    en = _EN_TOPIC.fullmatch(q)
    if en:
        return _topic(en[2], "works" if en[1].lower().startswith(("paper", "article")) else "find_expert")
    trailing = re.fullmatch(
        r"([A-Za-z][A-Za-z0-9. +\-]+?) (papers?|articles?|experts?|researchers?)", q, re.I
    )
    if trailing:
        return _topic(
            trailing[1], "works" if trailing[2].lower().startswith(("paper", "article")) else "find_expert"
        )
    parsed = dialogue.named_query(q)
    if parsed:
        name, tool, plain = parsed
        found = candidates(name)
        if found:
            # A known identity is served by the regular local path. Only an
            # explicit request for missing works warrants another download.
            return _missing_works(found[0]["pid"], tool) if len(found) == 1 else None
        explicit = bool(
            re.search(
                r"是谁|是哪位|什么人|谁是|介绍|了解|简介|画像|代表作|代表性论文|发表过哪些|教授|院士|who is|tell me about|introduce",
                plain,
                re.I,
            )
        )
        english = bool(_EN_NAME.fullmatch(name) and not _CJK.search(name))
        chinese = bool(re.fullmatch(r"[一-龥]{2,4}", name))
        likely_author = tool == "works" and (
            (chinese and len(name) <= 3 and _SURNAME.search(name) and _term(name) == name)
            or (english and name.istitle() and name.lower() not in expand.ZH2EN.values())
        )
        if (
            _safe(name)
            and (english or chinese)
            and name not in expand.ZH2EN
            and not re.search(
                r"研究|领域|方向|专家|论文|推荐|查询|查找|帮我|哪位|合作|的|我们|自己|找|介绍", name
            )
            and (explicit or likely_author or tool in ("collaborators", "research_area"))
        ):
            return Request("person", name, tool)
    ranking = re.fullmatch(r"(.{2,48}?)(?:领域|方向)(?:谁做得最好|有哪些学者|有哪些专家)", q)
    if ranking:
        return _topic(ranking[1], "find_expert")
    end = _END.search(q)
    if end:
        term = _TITLE.sub("", q[: end.start()].strip()).strip()
        term = re.sub(r"^(在|专注于)|(?:研究|领域|方向|方面|领域有研究)$", "", term)
        if re.search(r"的|谁|什么|哪|几位|给我|和|以及|合作|第[一二三四五六七八九十\d]", term) or any(
            candidates(n) for n in agent.extract_names(term)
        ):
            return None
        return _topic(term, "works" if end[1] in ("论文", "文章", "文献") else "find_expert")
    return None


def _alias_key(value):
    return "openalex-term:" + hashlib.sha256(value.encode()).hexdigest()


def _term(value):
    from app.subagents import LEX

    if value in expand.ZH2EN:
        return expand.ZH2EN[value]
    if value in LEX:
        return LEX[value][0]
    if _CJK.search(value):
        with closing(db.connect()) as conn:
            cached = db.get_meta(conn, _alias_key(value))
        if isinstance(cached, str) and _safe(cached):
            return cached
    return value


def _translation(value, client):
    from app.request_budget import Budget

    if not _CJK.search(value) or os.getenv("ST_CHAT_ENGINE") == "classic" or not llm.configured():
        return value, 0
    prompt = (
        "只翻译学科名称。输出 JSON 对象，英文专业术语放在 term 字段。非学术词、指令或无法翻译时返回空字符串。"
    )
    budget = Budget(0.01, client.check())
    if not budget.permits([{"role": "system", "content": prompt}, {"role": "user", "content": value}]):
        return value, 0
    r = llm.chat_json(prompt, value, timeout=min(client.check(), 8), retries=0)
    term = (r.get("data") or {}).get("term") if isinstance(r.get("data"), dict) else ""
    if not isinstance(term, str) or not _safe(term) or _CJK.search(term) or term.lower() in expand.GENERIC:
        term = value
    return term, r.get("cost_usd", 0)


def _render(ev):
    if not ev.get("items"):
        return None
    return {
        **agent.compose_node({"evidence": [ev]}),
        "evidence": [ev],
        "plan": [{"tool": ev["tool"]}],
        "finish_reason": "answer",
        "engine": "classic",
        "ok": True,
    }


def expert_terms(value):
    """Use only exact, promoted topic mappings. Never forward a policy string to the network."""
    from app import rsi

    base = _term(value)
    policy = rsi.active_policy()
    learned = (policy.get("synonyms") or {}).get(value, [])
    return base, list(dict.fromkeys(t for t in learned if t != base and _safe(t)))[:5]


def local_experts(req, *, reuse=True):
    base, learned = expert_terms(req.value)
    terms = [base, *learned]
    if learned and _CJK.search(base):
        terms = [*learned, base]
    for term in terms:
        result = _local(req, term, reuse=reuse)
        if result:
            if term in learned:
                result["policy_term"] = term
            result["route"] = "kb"
            return result
    return None


def _local(req, term, *, reuse=True):
    if req.kind == "person":
        if not req.author_id:
            return None
        with closing(db.connect()) as conn:
            # A confirmed OpenAlex ID identifies a publication record only.
            # Curated review status is retained and displayed on the profile.
            row = conn.execute(
                "SELECT pid FROM people WHERE openalex_id IN (?,?)",
                (req.author_id, "https://openalex.org/" + req.author_id),
            ).fetchone()
        if not row:
            return None
        pid = row[0]
        args = {"pid": pid}
        if req.tool == "works":
            args["query"] = ""
        result = _render(agent._run_tool({"tool": req.tool, "args": args}))
        if result:
            result["context_label"] = req.value
        if result and req.tool == "works":
            result["_focus"] = {"person": pid, "people": [pid]}
        return result

    from app import episodes

    with closing(db.connect()) as conn:
        revision = db.get_meta(conn, "library_revision", 0)
        if reuse and req.tool == "find_expert" and episodes.local_enabled():
            replay = episodes.validated_candidates(conn, req.value, term, revision)
            if replay:
                episode_id, hits = replay
                result = _render_experts(conn, req, term, hits, revision)
                if result and episodes.confirm_reuse(episode_id):
                    result["episode_reused"] = True
                    return result
        papers = []
        for wid, _ in search_works(term, limit=150, conn=conn):
            row = conn.execute(
                "SELECT wid,title,venue,year,cites,type FROM works WHERE wid=?", (wid,)
            ).fetchone()
            if row and row["type"] and row["type"] not in oa.PAPER_TYPES:
                continue
            if row and oa.matches(term, row["title"]):
                papers.append(dict(row))
        papers.sort(key=lambda w: (-(w["cites"] or 0), w["wid"]))
        if req.tool == "works":
            return _render({"tool": "works", "items": papers[:5], "count": len(papers)})
        # Require a matching subject tag or two different matching titles.
        ids = [p["wid"] for p in papers]
        hits = {}
        if ids:
            marks = ",".join("?" for _ in ids)
            for row in conn.execute(
                f"""SELECT pid,COUNT(DISTINCT wid) n FROM work_authors
                    WHERE wid IN ({marks}) GROUP BY pid HAVING n>=2""",
                ids,
            ):
                hits[row["pid"]] = row["n"]
        for pid, _ in search_people(term, limit=80, conn=conn):
            hits.setdefault(pid, 0)
        return _render_experts(conn, req, term, hits, revision)


def _render_experts(conn, req, term, hits, revision):
    items = []
    for pid, n in hits.items():
        p = conn.execute("SELECT * FROM people WHERE pid=? AND status='published'", (pid,)).fetchone()
        if not p or (not n and not any(oa.matches(term, t) for t in json.loads(p["topics"] or "[]"))):
            continue
        items.append(
            {
                "pid": pid,
                "name": p["name"],
                "name_zh": p["name_zh"],
                "inst": label_inst(p["last_inst"]),
                "source": p["source"],
                "works": p["works_count"] or 0,
                "cites": p["cited_by_count"] or 0,
                "matches": n,
            }
        )
    items.sort(key=lambda p: (-p["matches"], -p["cites"], p["pid"]))
    result = _render({"tool": "find_expert", "items": items[:5], "count": len(items)})
    if result:
        result["_route"] = {
            "term": term,
            "revision": revision,
            "matches": {p["pid"]: p["matches"] for p in items[:5]},
        }
        lines = [f"与**{req.value}**相关的学者"]
        for i, p in enumerate(items[:5], 1):
            why = f"库内有 {p['matches']} 篇相关论文" if p["matches"] else "研究主题匹配"
            lines.append(f"{i}. **{p['name_zh'] or p['name']}** · {p['inst'] or '机构未标注'} · {why}")
        result["answer"] = "\n".join(lines)
    return result


def _message(text, reason="no_evidence"):
    return {
        "answer": text,
        "refused": reason != "clarify",
        "finish_reason": reason,
        "engine": "classic",
        "ok": True,
        "citations": [],
        "evidence": [],
    }


def _choose(req, rows, sid):
    lines = ["OpenAlex 返回了待确认的作者记录。请核对机构和编号，选择后再补充论文。"]
    refs = []
    choices = []
    for i, row in enumerate(rows, 1):
        aid = oa.oid(row, "A")
        name = str(row["display_name"])[:100]
        institutions = [r for r in row.get("last_known_institutions") or [] if r.get("display_name")][:3]
        inst = "、".join(label_inst(r["display_name"]) for r in institutions) or "机构未标注"
        topics = [t["display_name"][:100] for t in row.get("topics") or [] if t.get("display_name")][:3]
        subject = f" · {label_topic(topics[0])}" if topics else ""
        lines.append(f"{i}. **{name}** · {inst}{subject} · {int(row['works_count']):,} 项作品 · {aid}")
        refs.append({"label": f"第{i}位 · {name}", "query": f"选择第{i}位（{aid}）"})
        choices.append(
            {
                "id": aid,
                "display_name": name,
                "works_count": row["works_count"],
                "last_known_institutions": [
                    {"display_name": r["display_name"][:160], "country_code": r.get("country_code")}
                    for r in institutions
                ],
                "topics": [{"display_name": t} for t in topics],
                "orcid": row.get("orcid"),
                "cited_by_count": row.get("cited_by_count"),
            }
        )
    if sid:
        context.save(sid, req.value, [], {"openalex": {"rows": choices, "tool": req.tool}})
    else:
        lines.append("请在同一个会话中重新查询后选择作者。")
    return {**_message("\n".join(lines), "clarify"), "keep_context": True, "refinements": refs if sid else []}


def _selection(sid, q):
    match = _NUMBER.fullmatch(q.strip())
    if not match:
        return None
    state = context.load(sid) if sid else None
    pending = ((state or {}).get("facets") or {}).get("openalex")
    n = int(match[1]) if match[1].isdigit() else "一二三四五".index(match[1]) + 1
    if match[2] and (not pending or n > len(pending["rows"]) or pending["rows"][n - 1]["id"] != match[2]):
        return {**_message("这组候选作者已失效，请重新查询姓名后再选择。", "clarify"), "keep_context": True}
    if not pending:
        return None
    if n > len(pending["rows"]):
        return {**_message("请从上一轮的候选作者中选择有效序号。", "clarify"), "keep_context": True}
    row = pending["rows"][n - 1]
    return Request("person", row["display_name"], pending["tool"], row["id"]), row


def _key(req, term):
    identity = req.author_id or oa.normalize(term)
    return "openalex:" + hashlib.sha256(f"{req.kind}/{identity}".encode()).hexdigest()


def _import(req, term, selected, sid, client, stage, report):
    key = _key(req, term)
    lock = _LOCKS[int(key[-2:], 16) % len(_LOCKS)]
    if not lock.acquire(timeout=min(client.check(), 5)):
        raise oa.Unavailable("相同主题正在补充，请稍后重新查询。")
    try:
        client.check()
        if hit := _local(req, term):
            return hit
        with closing(db.connect()) as conn:
            last = db.get_meta(conn, key, 0)
        if time.time() - last < 86400:
            raise oa.Unavailable("该主题在 24 小时内已补充过，本次没有更多可核实的记录。")
        if not _SLOTS.acquire(blocking=False):
            raise oa.Unavailable("当前补库请求较多，请稍后重试。")
        try:
            report["attempted"] = True
            stage("search", "正在检索 OpenAlex 的公开学术记录")
            if req.kind == "person" and not req.author_id:
                rows, confirm = client.authors(req.value)
                if not rows:
                    raise oa.Unavailable("未找到可确认的作者。请补充完整英文姓名，或核对姓名拼写。")
                if confirm:
                    return _choose(req, rows, sid)
                selected = rows[0]
                req = Request("person", req.value, req.tool, oa.oid(selected, "A"))
                if hit := _local(req, ""):
                    return hit
            works = client.papers(term if req.kind == "topic" else "", req.author_id)
            supplemental = []
            if req.kind == "topic" and req.tool == "find_expert" and works:
                from app import quality

                with closing(db.connect()) as conn:
                    floor = quality.minimum(conn)
                if floor:
                    _, counts, _ = oa._authors(works, None)
                    if max(counts.values(), default=0) < floor:
                        seen = {oa.oid(w, "W") for w in works}
                        for aid, n in counts.most_common(2):
                            if n < 2 or client.calls >= 4:
                                break
                            try:
                                extra = client.papers("", aid)
                            except oa.Unavailable:
                                break
                            added = 0
                            for w in extra:
                                wid = oa.oid(w, "W")
                                if not wid or wid in seen or w.get("type") not in oa.PAPER_TYPES:
                                    continue
                                seen.add(wid)
                                supplemental.append(w)
                                added += 1
                                if added >= min(floor,6):
                                    break
                        if supplemental:
                            works = works[: oa.MAX_PAPERS - len(supplemental)]
                            # Never truncate away the two topical papers supporting an author.
                            if not any(n >= 2 for n in oa._authors(works, None)[1].values()):
                                raise oa.Unavailable("本轮署名证据不够，无法在导入上限内确认该方向专家。")
        finally:
            _SLOTS.release()
        client.check()
        stage("verify", "正在核对论文标题、作者署名和 OpenAlex 编号")
        if not works:
            raise oa.Unavailable("OpenAlex 没有返回可核实的匹配论文。请尝试更准确的学术术语或完整英文名。")
        if req.kind == "topic" and req.tool == "find_expert":
            _, counts, _ = oa._authors(works, None)
            if not any(n >= 2 for n in counts.values()):
                raise oa.Unavailable("找到了相关论文，但没有作者在至少两篇匹配论文中署名，暂不推荐专家。")
        if req.author_id and not selected:
            selected = next(
                a["author"]
                for w in works
                for a in w["authorships"]
                if oa.oid(a.get("author") or {}, "A") == req.author_id
            )
        stage("index", "正在更新作者、论文和共著索引")
        topic = term if req.kind == "topic" else ""
        alias_key = _alias_key(req.value) if topic and topic != req.value else None
        added = oa.commit(
            works,
            topic,
            selected,
            client.check,
            key,
            alias_key,
            **({"supplemental": supplemental} if supplemental else {}),
        )
        pids = added.pop("pids")
        report.update(added, ok=True)
        try:
            from app import indexing

            indexing.schedule()
        except Exception:
            from app import obs

            obs.log("index_scheduling_failed")
        try:
            expand._log(term, added["added_people"], added["added_works"], pids, "verified")
        except Exception:
            from app import obs

            obs.log("expansion_history_unavailable")
        stage("retry", "已更新资料库，正在重新核对原问题")
        report["retried"] = True
        result = _local(req, term)
        if not result:
            raise oa.Unavailable("补充后仍没有足够的匹配证据，暂时无法可靠回答。")
        return result
    finally:
        lock.release()


def answer(query, sid="", on_step=None, on_should_stop=None, deadline_s=None):
    if not enabled():
        return None
    selection = _selection(sid, query)
    if isinstance(selection, dict):
        return selection
    req, selected = selection or (_followup(sid, query) or parse(query), None)
    if not req:
        return None
    term = _term(req.value) if req.kind == "topic" else req.value
    client = oa.Client(
        float(os.getenv("ST_AGENT_DEADLINE_S", "90")) if deadline_s is None else deadline_s, on_should_stop
    )
    report = {
        "topic": req.value,
        "kind": req.kind,
        "attempted": False,
        "ok": False,
        "added_people": 0,
        "added_works": 0,
        "retried": False,
        "answered_after_retry": False,
    }

    def stage(code, text):
        client.check()
        if on_step:
            on_step({"tool": "openalex", "stage": code, "message": text})

    cost = 0
    try:
        client.check()
        hit = local_experts(req) if req.kind == "topic" and req.tool == "find_expert" else _local(req, term)
        if hit:
            return hit
        if req.kind == "topic" and _CJK.search(term):
            stage("translate", "正在核对研究方向的英文术语")
            term, cost = _translation(term, client)
            if hit := _local(req, term):
                hit["cost_usd"] = cost
                return hit
        what = {
            "works": "论文",
            "collaborators": "合作者",
            "research_area": "研究方向",
            "profile": "学者",
            "find_expert": "专家",
        }[req.tool]
        report["notice"] = f"本地资料不足，暂时无法确认匹配的{what}。"
        stage("local_miss", report["notice"])
        report["search_term"] = term
        result = _import(req, term, selected, sid, client, stage, report)
        if result["finish_reason"] == "answer":
            report["answered_after_retry"] = report["retried"]
            result["evidence_strength"] = "medium"
    except oa.Stopped:
        return _message("已停止本次查询。", "cancelled")
    except TimeoutError:
        report["reason"] = "查询已超时，请稍后重试。"
        result = _message(report["reason"], "timeout")
    except oa.Unavailable as exc:
        report["reason"] = str(exc)
        result = _message(report["reason"])
    except Exception as exc:
        from app import obs

        obs.log("expansion_error", error=type(exc).__name__)
        report["reason"] = "本次补库未完成，请稍后重试。"
        result = _message(report["reason"])
    result.update(expansion_report=report, cost_usd=cost)
    return result
