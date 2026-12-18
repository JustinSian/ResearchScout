"""Bounded OpenAlex reads and atomic imports for an interactive search.

The author and work identifiers, not display names, are the join keys.
Only validated records enter the published expert index. A signature on
one imported paper is useful evidence but is not an expert endorsement.
"""

from __future__ import annotations

import json
import re
import ssl
import time
import unicodedata
from collections import Counter
from contextlib import closing

import httpx

from app import db, expand, openalex

WORK_FIELDS = (
    "id,doi,title,publication_year,cited_by_count,type,primary_location,authorships,"
    "abstract_inverted_index,referenced_works,is_retracted"
)
AUTHOR_FIELDS = (
    "id,display_name,display_name_alternatives,orcid,last_known_institutions,"
    "topics,works_count,cited_by_count"
)
MAX_PAPERS = 24
MAX_PEOPLE = 300
PAPER_TYPES = {"article", "review", "preprint", "conference-paper", "proceedings-article", "journal-article"}


class Unavailable(Exception):
    """An explanation safe to send to an end user."""


class Stopped(Exception):
    pass


class Client:
    def __init__(self, seconds, stopped):
        self.deadline = time.monotonic() + min(25, seconds)
        self.stopped = stopped
        self.calls = 0

    def check(self):
        if self.stopped and self.stopped():
            raise Stopped
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def get(self, endpoint, **params):
        if endpoint not in ("authors", "works") or self.calls >= 4:
            raise Unavailable("已达到本轮 OpenAlex 请求上限。")
        self.calls += 1
        if openalex.API_KEY:
            params["api_key"] = openalex.API_KEY
        # Fixed public host, no redirects, no response bodies or URLs in errors.
        try:
            with httpx.Client(
                verify=ssl.create_default_context(),
                follow_redirects=False,
                trust_env=False,
                timeout=min(9, self.check()),
            ) as client:
                with client.stream(
                    "GET",
                    openalex.BASE + "/" + endpoint,
                    params=params,
                    headers={"User-Agent": "ResearchScout/1.0"},
                ) as response:
                    if response.status_code in (401, 403, 429):
                        raise Unavailable("OpenAlex 暂时拒绝访问或配额不足，请稍后再试。")
                    response.raise_for_status()
                    body = bytearray()
                    for data in response.iter_bytes(65536):
                        self.check()
                        body.extend(data)
                        if len(body) > 12 * 1024 * 1024:
                            raise Unavailable("返回数据过大，请缩小研究方向。")
            rows = json.loads(body)["results"]
            if not isinstance(rows, list):
                raise ValueError
            return rows[: params["per_page"]]
        except httpx.TimeoutException:
            raise TimeoutError from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError):
            raise Unavailable("OpenAlex 暂时不可用，请稍后重试。") from None

    def papers(self, term="", author_id=""):
        if author_id and not re.fullmatch(r"A[0-9]{1,19}", author_id):
            raise Unavailable("缺少有效的 OpenAlex 作者编号。")
        parts = ["is_retracted:false"]
        if author_id:
            parts.append("author.id:" + author_id)
        if term:
            parts.append("type:article|review|preprint")
            parts.append("title.search:" + term)
        rows = self.get(
            "works",
            filter=",".join(parts),
            sort="cited_by_count:desc",
            per_page=40 if term else 15,
            select=WORK_FIELDS,
        )
        found = {}
        for w in rows:
            wid = oid(w, "W")
            if not wid or w.get("is_retracted") or not (w.get("title") or "").strip():
                continue
            if term and w.get("type") not in PAPER_TYPES:
                continue
            if term and not matches(term, w["title"]):
                continue
            authors = signatures(w)
            if not authors or (author_id and author_id not in authors):
                continue
            key = (w.get("doi") or wid).casefold()
            found.setdefault(key, w)
        return list(found.values())[:MAX_PAPERS]

    def authors(self, name):
        chinese = bool(re.fullmatch(r"[一-龥]{2,5}", name))
        queries = [name]
        if chinese:
            from pypinyin import lazy_pinyin

            syllables = lazy_pinyin(name)
            queries.append("".join(syllables[1:]) + " " + syllables[0])
        for query in queries:
            rows = self.get("authors", search=query, per_page=12, select=AUTHOR_FIELDS)
            candidates = {}
            for row in rows:
                aid = oid(row, "A")
                display = row.get("display_name") or ""
                if not aid or not display or not row.get("works_count"):
                    continue
                forms = [display, *(row.get("display_name_alternatives") or [])]
                if not any(name_match(query, f) for f in forms):
                    continue
                candidates[aid] = row
            if candidates:
                rows = list(candidates.values())[:5]
                # A romanization can rank candidates. It never certifies Chinese identity.
                confirm = (
                    len(rows) > 1 or query != name or normalize(rows[0]["display_name"]) != normalize(name)
                )
                return rows, confirm
        return [], False


def oid(row, kind):
    key = expand._short_oid(str(row.get("id") or ""))
    return key if re.fullmatch(kind + r"[0-9]{1,19}", key) else ""


def signatures(work):
    return {
        oid(a["author"], "A"): (i, a)
        for i, a in enumerate((work.get("authorships") or [])[:100])
        if oid(a.get("author") or {}, "A") and a["author"].get("display_name")
    }


def normalize(text):
    text = unicodedata.normalize("NFKD", str(text or "")).casefold()
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c))))


def name_match(query, display):
    q, d = normalize(query).split(), normalize(display).split()
    return bool(q and d) and (q == d or (len(q) == 2 and 2 < len(d) <= 5 and (q[0], q[-1]) == (d[0], d[-1])))


def matches(term, text):
    """Require every significant title term, allowing plurals and hyphenation."""
    if re.fullmatch("[一-龥]{2,}", term):
        return term in text

    def tokens(value):
        return {
            t[:-1] if len(t) > 4 and t.endswith("s") and not t.endswith("ss") else t
            for t in normalize(value).split()
            if t not in {"in", "of", "and", "the", "for", "on"}
        }

    words = tokens(term)
    return bool(words) and words <= tokens(text)


def _authors(works, selected):
    counts, profiles, citations = Counter(), {}, Counter()
    for work in works:
        for key, (_, slot) in signatures(work).items():
            counts[key] += 1
            citations[key] += int(work.get("cited_by_count") or 0)
            if key not in profiles:
                profiles[key] = {**slot["author"], "last_known_institutions": slot.get("institutions") or []}
    if selected:
        profiles[oid(selected, "A")] = selected
    return profiles, counts, citations


def _author(conn, aid, profile, count, cited, topic, selected):
    row = conn.execute(
        "SELECT pid,status,source,topics FROM people WHERE openalex_id IN (?,?)",
        (aid, "https://openalex.org/" + aid),
    ).fetchone()
    verified = selected or (bool(topic) and count >= 2)
    label = topic if count >= 2 else ""
    if not row:
        author = {
            **profile,
            "works_count": profile.get("works_count") or count,
            "cited_by_count": profile.get("cited_by_count") or cited,
        }
        pid = expand._upsert_person(conn, author, False, label, validated=verified)
        conn.execute(
            "UPDATE people SET source_ref=?,evidence=? WHERE pid=?",
            (
                "https://openalex.org/" + aid,
                json.dumps(
                    {"openalex": aid, "matched_titles": count, "selected_author": selected, "topic": label}
                ),
                pid,
            ),
        )
    else:
        pid = row["pid"]
        # Never overwrite curated records, or promote a rejected identity.
        if row["source"] != "auto_expand" or row["status"] == "rejected":
            return pid
        tags = json.loads(row["topics"] or "[]")
        if label and label not in tags:
            tags.append(label)
        conn.execute(
            """UPDATE people SET topics=?,status=CASE WHEN ? THEN 'published' ELSE status END,
                      works_count=MAX(COALESCE(works_count,0),?),cited_by_count=MAX(COALESCE(cited_by_count,0),?)
                      WHERE pid=?""",
            (
                json.dumps(tags, ensure_ascii=False),
                verified,
                profile.get("works_count") or count,
                profile.get("cited_by_count") or cited,
                pid,
            ),
        )
    db.index_person(conn, pid)
    return pid


def _references(conn, work, wid):
    # Match both URL and short identifiers in older databases.
    for key in {expand._short_oid(ref) for ref in (work.get("referenced_works") or [])[:400]}:
        if re.fullmatch(r"W\d{1,19}", key):
            conn.execute(
                """INSERT OR IGNORE INTO work_refs(wid,ref_openalex,ref_wid)
                VALUES(?,?,(SELECT wid FROM works WHERE openalex_id IN (?,?) LIMIT 1))""",
                (wid, key, key, "https://openalex.org/" + key),
            )
    key = oid(work, "W")
    conn.execute(
        "UPDATE work_refs SET ref_wid=? WHERE ref_wid IS NULL AND ref_openalex IN (?,?)",
        (wid, key, "https://openalex.org/" + key),
    )


def commit(works, topic, selected, check, cache_key, alias_key=None, *, supplemental=()):
    """Publish matches, authorship, references and search indexes in one transaction."""
    from app import quality
    from app.fetch_refs import DDL as refs_schema

    # Additional author works establish depth only. They are never votes for the queried topic.
    matched = _authors(works, selected)[1]
    works = [*works, *supplemental]
    profiles, counts, citations = _authors(works, selected)
    chosen = oid(selected, "A") if selected else ""
    ranked = sorted(profiles, key=lambda k: (k != chosen, -matched[k], -counts[k], -citations[k]))
    pids = {}
    with closing(db.connect()) as conn, conn:
        check()
        conn.execute("PRAGMA busy_timeout=2000")
        conn.execute("BEGIN IMMEDIATE")
        for statement in refs_schema.split(";"):
            if statement.strip():
                conn.execute(statement)

        def sizes():
            return conn.execute(
                "SELECT (SELECT COUNT(*) FROM people),(SELECT COUNT(*) FROM works)"
            ).fetchone()

        before = sizes()
        for key in ranked[:MAX_PEOPLE]:
            check()
            pids[key] = _author(conn, key, profiles[key], matched[key], citations[key], topic, key == chosen)
        from app.institutions import link_published

        imported = []
        for work in works:
            check()
            ids = signatures(work)
            if not any(k in pids for k in ids):
                continue
            wid = expand._upsert_work(conn, work)
            imported.append((wid, work))
            conn.executemany(
                "INSERT OR IGNORE INTO work_authors(wid,pid,position) VALUES(?,?,?)",
                [(wid, pids[k], slot[0]) for k, slot in ids.items() if k in pids],
            )
        minimum = quality.minimum(conn)
        if minimum:
            for key, pid in pids.items():
                if key == chosen or (topic and matched[key] >= 2):
                    if quality.eligible(conn, pid, minimum):
                        conn.execute(
                            "UPDATE people SET status='published' WHERE pid=? AND source='auto_expand' AND status='pending'",
                            (pid,),
                        )
        link_published(conn, list(pids.values()))
        for wid, work in imported:
            check()
            _references(conn, work, wid)
        # An author can be found again through another topic. Keep counts at
        # least as large as the deduplicated local corpus, without replacing
        # a higher OpenAlex total or touching a curated profile.
        conn.executemany(
            """UPDATE people SET
               works_count=MAX(COALESCE(works_count,0),(SELECT COUNT(*) FROM work_authors WHERE pid=people.pid)),
               cited_by_count=MAX(COALESCE(cited_by_count,0),COALESCE((
                   SELECT SUM(w.cites) FROM work_authors a JOIN works w USING(wid) WHERE a.pid=people.pid
               ),0))
               WHERE pid=? AND source='auto_expand' AND status!='rejected'""",
            [(pid,) for pid in pids.values()],
        )
        # Use exactly the same distinct signatures as the co-authorship view.
        if imported:
            marks = ",".join("?" for _ in imported)
            conn.execute(
                f"""WITH touched AS (
                SELECT DISTINCT x.pid a,y.pid b FROM work_authors x JOIN work_authors y USING(wid)
                WHERE x.wid IN ({marks}) AND x.pid<y.pid)
                INSERT INTO edges(a,b,kind,weight)
                SELECT t.a,t.b,'coauthor',COUNT(DISTINCT x.wid)
                  FROM touched t JOIN work_authors x ON t.a=x.pid
                  JOIN work_authors y ON y.pid=t.b AND y.wid=x.wid GROUP BY t.a,t.b
                ON CONFLICT(a,b,kind) DO UPDATE SET weight=excluded.weight""",
                [wid for wid, _ in imported],
            )
        after = sizes()
        check()
        if imported:
            db.set_meta(conn, "library_revision", time.time_ns())
            db.set_meta(conn, cache_key, time.time())
            if alias_key and topic:
                db.set_meta(conn, alias_key, topic)
        return {
            "added_people": after[0] - before[0],
            "added_works": after[1] - before[1],
            "pids": list(pids.values()),
        }
