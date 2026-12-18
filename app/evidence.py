"""Small, deterministic evidence checks. These do not perform claim entailment."""

from __future__ import annotations

import json
import re
from contextlib import closing

from app.db import connect

_SKIP = {
    "for",
    "and",
    "the",
    "with",
    "about",
    "find",
    "research",
    "experts",
    "expert",
    "papers",
    "paper",
    "show",
    "who",
    "top",
    "are",
    "works",
    "please",
}


def _terms(query: str) -> list[str]:
    from app import facets
    from app.context import has_anaphora
    from app.expand import clean_topic, to_english

    if has_anaphora(query):
        return []
    from app.subagents import LEX

    if query.strip() in facets.INST_NAME:
        return [facets.INST_NAME[query.strip()].lower(), query.strip()]
    q = facets.parse(query).get("topic") or ""
    q = re.sub(r"几篇|相关|关于|论文|文章|专家|学者|几位|几名|推荐|找|的|研究|请|给我|哪些", "", q)
    q = q.strip(" ?？。！,，")
    if not q:
        return []
    if clean_topic(q) in LEX:
        return [t.casefold() for t in LEX[clean_topic(q)]]
    words = to_english(clean_topic(q)) or q
    tokens = [t for t in re.findall(r"[a-z0-9-]{3,}", words.lower()) if t not in _SKIP]
    return tokens or ([q] if re.search(r"[\u4e00-\u9fff]{2}", q) else [])


_PAPER_REQUEST = re.compile(
    r"研究方向|研究领域|研究主题|主要方向|研究重点|代表性论文|代表作|高被引|最有影响力|"
    r"发表过|发表|论文|文章|著作|作品|相关|关于|有哪些|哪些|是什么|"
    r"结合|根据|基于|概括|总结|分析|介绍|列举|列出|举例|推荐|查找|一起|库内|"
    r"主要|简要|一下|请|再|并|及|和|与|他|她|的|[一两二三四五六七八九十几\d]+篇|[\s，。、？,?!！]"
)


def author_request(query: str) -> tuple[int | None, str]:
    """Separate author identity from topical constraints on their papers."""
    from app.agent import extract_names
    from app.coauthorship import candidates

    if not re.search(r"论文|文章|著作|代表作|作品", query):
        return None, query
    names = extract_names(query)
    if len(names) != 1:
        return None, query
    matches = candidates(names[0])
    if len(matches) != 1:
        return None, query
    topic = re.search(r"关于([^，。！？,!?]{1,80}?)的(?:代表作|论文|文章|著作|作品)", query)
    if topic:
        return matches[0]["pid"], topic[1].strip()
    residual = _PAPER_REQUEST.sub(" ", query.replace(names[0], ""))
    return matches[0]["pid"], " ".join(residual.split())


def relevant(query: str, tool: str, items: list[dict]) -> list[dict]:
    """Require support from title, tags, an author name or an indexed paper."""
    if not items:
        return items
    # An explicit academic subject cannot be established by a sibling topic
    # or a shared substring (e.g. "BERT" inside an unrelated author name).
    from app import discovery, openalex_sync

    if re.search(r"专家|学者|experts?|scholars?", query, re.I) and tool in (
        "profile",
        "research_area",
        "find_expert",
    ):
        from app.facets import parse

        filters = parse(query)
        if any(filters.get(f) for f in ("country", "inst_kind", "inst_name", "cites_min")):
            with closing(connect()) as db:

                def allowed(item):
                    row = db.execute(
                        """SELECT p.country,p.cited_by_count,i.kind,i.name FROM people p
                         LEFT JOIN institutions i ON p.inst_id=i.iid WHERE p.pid=? AND p.status='published'""",
                        (item.get("pid"),),
                    ).fetchone()
                    return (
                        row
                        and (not filters["country"] or row[0] == filters["country"])
                        and (not filters["cites_min"] or (row[1] or 0) >= filters["cites_min"])
                        and (not filters["inst_kind"] or row[2] == filters["inst_kind"])
                        and (filters["inst_name"] or "").casefold() in (row[3] or "").casefold()
                    )

                items = [item for item in items if allowed(item)]
            if not items:
                return []
    requested = discovery.parse(query)
    if requested and requested.kind == "topic":
        term = discovery._term(requested.value)
        if re.search("[a-zA-Z]", term) and (len(term.split()) > 1 or requested.value.isascii()):
            if requested.tool == "works" and tool != "works":
                return []
            if requested.tool == "find_expert" and tool not in ("find_expert", "profile", "research_area"):
                return []
            with closing(connect()) as database:
                kept = []
                for item in items:
                    if tool == "works":
                        texts = (item.get("title") or "",)
                    else:
                        row = database.execute(
                            "SELECT topics FROM people WHERE pid=? AND status='published'", (item.get("pid"),)
                        ).fetchone()
                        if not row:
                            continue
                        texts = json.loads(row[0] or "[]")
                        texts += [
                            w[0]
                            for w in database.execute(
                                "SELECT w.title FROM works w JOIN work_authors a USING(wid) WHERE a.pid=? LIMIT 500",
                                (item["pid"],),
                            )
                        ]
                    if any(openalex_sync.matches(term, t or "") for t in texts):
                        kept.append(item)
                return kept
    if tool in ("profile", "research_area") and re.search(
        r"找|推荐|专家|学者|论文|papers?|experts?", query, re.I
    ):
        from app.agent import extract_names

        if not extract_names(query):
            tool = "find_expert"
    if tool not in ("works", "find_expert"):
        return items
    pid, topic = author_request(query) if tool == "works" else (None, query)
    words = _terms(topic) if topic else []
    if not words and not pid:
        return items
    found = []
    with closing(connect()) as db:
        for item in items:
            if (
                pid
                and not db.execute(
                    "SELECT 1 FROM work_authors WHERE pid=? AND wid=?", (pid, item.get("wid"))
                ).fetchone()
            ):
                continue
            if not words:
                found.append(item)
                continue
            fields = [
                str(item.get(k) or "")
                for k in ("title", "name", "name_zh", "topics", "inst", "last_inst", "passages")
            ]
            if tool == "find_expert" and item.get("pid"):
                row = db.execute("SELECT topics FROM people WHERE pid=?", (item["pid"],)).fetchone()
                if row:
                    fields.append(row[0] or "")
                fields.extend(
                    r[0] or ""
                    for r in db.execute(
                        "SELECT w.title FROM works w JOIN work_authors a USING(wid) WHERE a.pid=? LIMIT 500",
                        (item["pid"],),
                    )
                )
            if tool == "works" and item.get("wid"):
                fields.append(str(item["wid"]))
                if not pid:
                    for author in db.execute(
                        "SELECT p.name,p.name_zh FROM people p JOIN work_authors a USING(pid) WHERE a.wid=?",
                        (item["wid"],),
                    ):
                        fields.extend(s for s in author if s)
                row = db.execute("SELECT abstract FROM works WHERE wid=?", (item["wid"],)).fetchone()
                if row:
                    fields.append(row[0] or "")
            if any(
                any((word == field if word.isdigit() else word in field.lower()) for word in words)
                for field in fields
            ):
                found.append(item)
    return found


def tool_message(name: str, out: dict, fields: tuple, limit: int = 4200) -> str:
    """Truncate complete records. Keep the direction and IDs of all links shown."""
    payload = {"tool": name, "count": out.get("count"), "error": out.get("error"), "items": []}
    for k in ("anchor", "choices", "ok"):
        if out.get(k) is not None:
            payload[k] = out[k]
    for item in (out.get("items") or [])[:5]:
        record = {}
        for k in fields:
            if k not in item:
                continue
            v = item[k]
            if isinstance(v, str):
                v = v[:240]
            if isinstance(v, list):
                v = v[:5]
            if k in ("refs", "cited_by", "papers"):
                v = [
                    {
                        key: (str(r[key])[:140] if key == "title" else r[key])
                        for key in ("wid", "ref_wid", "title", "year")
                        if key in r
                    }
                    for r in v
                ]
            record[k] = v
        payload["items"].append(record)
        if len(json.dumps(payload, ensure_ascii=False)) > limit:
            if len(payload["items"]) == 1:
                for k in ("topics", "topics_zh", "works", "recent", "early", "top_venues"):
                    record.pop(k, None)
            else:
                payload["items"].pop()
            payload["truncated"] = True
            break
    return json.dumps(payload, ensure_ascii=False)
