"""Stage public bibliographic metadata locally. All downloads are resumable."""

from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import json
import re
import sqlite3
import ssl
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

import httpx

from app import config, openalex
from app.openalex_sync import PAPER_TYPES, oid, signatures

CACHE = config.STATE_DIR / "growth"
FIELDS = "id,doi,title,type,publication_year,is_retracted,cited_by_count,authorships,primary_topic,primary_location,referenced_works"
VALID = "type:article|review|preprint|conference-paper,is_retracted:false"


def short(value):
    return (value or "").rsplit("/", 1)[-1]


def batches(values, size):
    for i in range(0, len(values), size):
        yield values[i : i + size]


def paper_key(w):
    return re.sub(r"[\W_]+", "", (w.get("title") or "").casefold())


def accepted(w):
    return (
        oid(w, "W")
        and not w.get("is_retracted")
        and w.get("type") in PAPER_TYPES
        and len(paper_key(w)) >= 12
        and not re.match(r"^(erratum|correction|retraction|corrigendum)\b", w["title"], re.I)
    )


def doi(w):
    return re.sub("^https?://(dx[.])?doi[.]org/", "", unquote(w.get("doi") or "").strip().casefold())


def distinct(rows):
    titles, dois, ids = set(), set(), set()
    for w in rows:
        if not accepted(w) or paper_key(w) in titles or oid(w, "W") in ids or (doi(w) and doi(w) in dois):
            continue
        titles.add(paper_key(w))
        dois.add(doi(w))
        ids.add(oid(w, "W"))
        yield w


def load_file(path):
    with gzip.open(path, "rt", encoding="utf8") as file:
        return json.load(file)


class Fetch:
    def __init__(self, max_requests=160, reserve=12):
        self.remaining = max_requests
        self.reserve = reserve
        self.client = httpx.Client(
            verify=ssl.create_default_context(),
            timeout=35,
            trust_env=False,
            headers={"User-Agent": "ResearchScout/1.0"},
        )
        CACHE.mkdir(exist_ok=True, parents=True)
        self.left = None
        if (CACHE / "allowance.json").is_file():
            saved = json.loads((CACHE / "allowance.json").read_text(encoding="utf8"))
            if saved["reset"] > time.time():
                self.left = saved["remaining"]

    def get(self, name, expr, limit=70, entity="works", fields=FIELDS):
        params = dict(filter=expr, per_page=limit, select=fields, sort="cited_by_count:desc")
        digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
        target = CACHE / f"{name}-{digest}.json.gz"
        if target.exists():
            return load_file(target)
        if openalex.API_KEY:
            params["api_key"] = openalex.API_KEY
        for attempt in range(3):
            if (
                self.remaining <= 0
                or self.left is not None
                and self.left < self.reserve + (10 if "title.search:" in expr else 1)
            ):
                raise RuntimeError("OpenAlex reserve reached. Resume with the same cache later.")
            self.remaining -= 1
            time.sleep(0.21 + attempt**2)
            try:
                response = self.client.get(openalex.BASE + "/" + entity, params=params)
                self.left = int(response.headers.get("X-RateLimit-Remaining", 999999))
                (CACHE / "allowance.json").write_text(
                    json.dumps(
                        {
                            "reset": time.time() + float(response.headers.get("X-RateLimit-Reset", 3600)),
                            "remaining": self.left,
                        }
                    ),
                    encoding="utf8",
                )
                if response.status_code >= 500:
                    continue
                if response.status_code != 200:
                    raise RuntimeError(f"OpenAlex {response.status_code} on {name}")
                rows = response.json()["results"]
                if not isinstance(rows, list):
                    raise ValueError("invalid response")
                print(name, len(rows), "quota", self.left, flush=True)
                tmp = target.with_suffix(".part")
                with gzip.open(tmp, "wt", encoding="utf8", compresslevel=2) as f:
                    json.dump(rows, f, ensure_ascii=False)
                tmp.replace(target)
                return rows
            except (httpx.HTTPError, json.JSONDecodeError):
                continue
        raise RuntimeError(f"OpenAlex unavailable for {name}")


def initial():
    if not config.DB_PATH.exists() or config.IS_SAMPLE:
        raise ValueError("Use a writable library, not the demo")
    CACHE.mkdir(exist_ok=True, parents=True)
    path = CACHE / "baseline.db"
    if not path.exists():
        with (
            closing(sqlite3.connect(config.DB_PATH.as_uri() + "?mode=ro", uri=True)) as c,
            closing(sqlite3.connect(path.with_suffix(".tmp"))) as b,
        ):
            c.backup(b)
            assert b.execute("pragma quick_check").fetchone()[0] == "ok"
        path.with_suffix(".tmp").replace(path)
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)


def original(c):
    return [
        short(r[0])
        for r in c.execute(
            "select openalex_id from people where status='published' order by cited_by_count desc,pid"
        )
    ]


def get_base(c, client):
    ids = [
        short(r[0])
        for r in c.execute("select openalex_id from works where openalex_id is not null order by wid")
    ]
    for i, b in enumerate(batches(ids, 45)):
        client.get(f"base{i}", "openalex:" + "|".join(b), len(b))


def cached(prefixes):
    for path in sorted(CACHE.glob("*.json.gz")):
        if path.name.startswith(prefixes):
            yield from load_file(path)


def works_by_author(rows, include=None):
    out = collections.defaultdict(dict)
    for w in rows:
        if accepted(w):
            for k in signatures(w):
                if include is None or k in include:
                    out[k][oid(w, "W")] = w
    return {
        a: list(distinct(sorted(by_id.values(), key=lambda w: -(w.get("cited_by_count") or 0))))
        for a, by_id in out.items()
    }


def fill(client, ids, rows, prefix, minimum=6):
    by_author = works_by_author(rows, set(ids))
    for n in (5, 2, 1):
        todo = [i for i in ids if len(by_author.get(i, [])) < minimum]
        print("missing", len(todo), "batch", n)
        for batch in batches(todo, n):
            more = client.get(prefix, VALID + ",author.id:" + "|".join(batch), min(85, n * 17))
            for a, works in works_by_author(more, set(ids)).items():
                by_author[a] = list(distinct(by_author.get(a, []) + works))
    print("unresolved", [(a, len(by_author.get(a, []))) for a in ids if len(by_author.get(a, [])) < minimum])


def themes():
    return Path(__file__).with_name("growth_topics.txt").read_text(encoding="utf8").splitlines()


def theme_key(term):
    return "theme_" + term.replace(" ", "_") + "_"


def run_step(c, client, step):
    if step == "themes":
        for term in themes():
            client.get(theme_key(term), VALID + ",authors_count:<26,title.search:" + term, 75)
    elif step == "fields":
        for row in cached("fields-"):
            key = short(row["id"])
            client.get(
                "discipline" + key + "_", VALID + ",authors_count:<16,primary_topic.field.id:" + key, 85
            )
    else:
        prepare(c, client, step)


def taxonomy(work, key):
    primary = work.get("primary_topic") or {}
    return short((primary if key == "topic" else primary.get(key) or {}).get("id"))


def proof(w, author):
    slot = signatures(w)[author][1]
    return (
        int(slot.get("author_position") in ("first", "last") or slot.get("is_corresponding")),
        int(bool(slot["author"].get("orcid"))),
    )


def catalog(c):
    from app.openalex_sync import matches

    exclude = {short(r[0]) for r in c.execute("select openalex_id from people")}
    rows = list(cached(("existing", "base", "theme", "discipline", "further")))
    pool = works_by_author(rows)
    groups = {}
    for term in themes():
        papers = list(cached(theme_key(term)))
        if not papers:
            continue
        groups[term] = {oid(w, "W") for w in papers if matches(term, w.get("title") or "")}
    for f in cached("fields-"):
        field = short(f["id"])
        groups["field:" + field] = {oid(w, "W") for w in rows if taxonomy(w, "field") == field}
    options = {}
    for aid, ws in pool.items():
        if aid in exclude or len(ws) < 2:
            continue
        if not any(sum(proof(w, aid)) for w in ws):
            continue
        options[aid] = {oid(w, "W") for w in ws}
    ranks = {}
    for name, g in groups.items():

        def quality(a):
            strong = [proof(w, a) for w in pool[a] if oid(w, "W") in g]
            return (
                min(6, len(strong)),
                sum(n for n, _ in strong),
                max(m for _, m in strong),
                min(len(pool[a]), 12),
                a,
            )

        ranks[name] = sorted([a for a, ws in options.items() if len(ws & g) >= 2], key=quality, reverse=True)
    return pool, ranks, groups


def picks(pool, ranks):
    take = []

    def add(n, keys):
        for name in keys:
            opts = ranks[name]
            count = sum(k in take or len(pool[k]) >= 6 for k in opts)
            for k in opts:
                if count >= n:
                    break
                if k not in take and len(pool[k]) < 6:
                    take.append(k)
                    count += 1

    area = sorted([key for key in ranks if key.startswith("field:")], key=lambda k: len(ranks[k]))
    topics = [k for k in ranks if k not in area]
    for n in range(1, 6):
        add(n, area)
        add(n, topics)
    return take[:77]


def prepare(c, client, step):
    pool, ranks, groups = catalog(c)
    if step == "more":
        keys = picks(pool, ranks)
        print("selected", len(keys))
        keys.sort(key=lambda a: -(pool[a][0].get("cited_by_count") or 0))
        for ids in batches(keys, 7):
            client.get("further", VALID + ",authors_count:<31,author.id:" + "|".join(ids), 100)
    elif step == "inspect":
        print("candidates", sum(len(ws) >= 6 for ws in pool.values()))
        for key, v in ranks.items():
            print(key, len(v), sum(len(pool[k]) >= 6 for k in v))
    else:
        finish(c, client, step, pool, ranks, groups)


def chosen(pool, ranks):
    selected = []
    for i in range(30):
        for k, r in sorted(ranks.items(), key=lambda t: (t[0].startswith("field:"), len(t[1]), t[0])):
            valid = [a for a in r if len(pool[a]) >= 6]
            if len([a for a in valid if a in selected]) > i:
                continue
            a = next((x for x in valid if x not in selected), None)
            if a:
                selected.append(a)
    return selected[:200]


def finish(c, client, step, pool, ranks, groups):
    ids = chosen(pool, ranks)
    print("qualified", len(ids), flush=True)
    for name, subset in ranks.items():
        take = set(subset) & set(ids)
        print(name, len(take))
    if step == "profiles":
        for b in batches(ids, 50):
            client.get(
                "profiles",
                "ids.openalex:" + "|".join(b),
                len(b),
                "authors",
                "id,display_name,orcid,last_known_institutions,topics,works_count,cited_by_count,summary_stats",
            )
    elif step == "build":
        publish_copy(c, pool, ids, ranks, groups)


def taxonomy_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS work_subject(
        wid INTEGER PRIMARY KEY, domain TEXT, field TEXT, subfield TEXT, topic TEXT,
        domain_name TEXT, field_name TEXT, subfield_name TEXT, topic_name TEXT)""")


def classify(conn, wid, w):
    primary = w.get("primary_topic") or {}
    if primary.get("id"):
        keys = ["domain", "field", "subfield", "topic"]
        conn.execute(
            "INSERT OR REPLACE INTO work_subject VALUES(?,?,?,?,?,?,?,?,?)",
            (
                wid,
                *(taxonomy(w, k) for k in keys),
                *((primary if k == "topic" else primary.get(k) or {}).get("display_name") for k in keys),
            ),
        )


def measure(conn):
    stats = {}
    for key in ("domain", "field", "subfield", "topic"):
        rows = conn.execute(f"""SELECT s.{key},count(DISTINCT p.pid),count(DISTINCT w.wid)
               FROM work_subject s JOIN works w USING(wid)
               JOIN work_authors a USING(wid) JOIN people p USING(pid)
               WHERE p.status='published' AND s.{key}!='' GROUP BY s.{key}""").fetchall()
        stats[key] = len(rows)
        stats[key + "_multi"] = sum(authors >= 2 and works >= 2 for _, authors, works in rows)
    for k in ("domain", "field", "subfield", "topic"):
        stats["all_" + k] = conn.execute(
            f"SELECT COUNT(DISTINCT {k}) FROM work_subject WHERE {k}!=''"
        ).fetchone()[0]
    stats["tags"] = conn.execute(
        "SELECT COUNT(DISTINCT lower(trim(t.value))) FROM people p,json_each(p.topics) t WHERE p.status='published' AND trim(t.value)!=''"
    ).fetchone()[0]
    stats["published"] = conn.execute("select count(*) from people where status='published'").fetchone()[0]
    stats["works"] = conn.execute("select count(*) from works").fetchone()[0]
    stats["classified"] = conn.execute("select count(*) from work_subject").fetchone()[0]
    return stats


def publish_copy(c, pool, ids, ranks, groups):
    from app import db, expand, indexing, institutions
    from app import openalex_sync as oa
    from app.quality import install

    profiles = {oid(r, "A"): r for r in cached("profiles-")}
    output = CACHE / "expanded.db"
    if output.exists():
        raise RuntimeError("Use a fresh staging path")
    tmp = CACHE / f"stage-{time.time_ns()}.db"
    with closing(sqlite3.connect(tmp)) as dest:
        c.backup(dest)
    token = db._build_path.set(tmp)
    try:
        with closing(db.connect()) as conn, conn:
            taxonomy_table(conn)
            existing = {short(w): wid for wid, w in conn.execute("SELECT wid,openalex_id FROM works")}
            for w in cached("base"):
                if oid(w, "W") in existing:
                    classify(conn, existing[oid(w, "W")], w)
            before = measure(conn)
            print("before", before, flush=True)
            people = {short(a): pid for pid, a in conn.execute("SELECT pid,openalex_id FROM people")}
            active = original(c)
            orcids = {short(r[0]) for r in conn.execute("SELECT orcid FROM people WHERE orcid IS NOT NULL")}
            for a in ids:
                author = profiles.get(a)
                if not author or not author.get("display_name") or int(author.get("works_count") or 0) < 6:
                    continue
                if author.get("orcid"):
                    identity = short(author["orcid"])
                    if identity in orcids:
                        continue
                    orcids.add(identity)
                pid = expand._upsert_person(conn, author, True)
                conn.execute(
                    """UPDATE people SET source='openalex',source_ref=?,evidence=?,
                    h_index=?,country_src=CASE WHEN country IS NOT NULL THEN 'author' END WHERE pid=?""",
                    (
                        "https://openalex.org/" + a,
                        json.dumps({"openalex": a, "source": "verified_signatures"}),
                        (author.get("summary_stats") or {}).get("h_index"),
                        pid,
                    ),
                )
                people[a] = pid
                active.append(a)
            print("active", len(active), flush=True)
            chosen_works = {}
            for a in active:
                relevant = [
                    g for group, g in groups.items() if not group.startswith("field:") and a in ranks[group]
                ]

                def priority(w):
                    return (
                        not any(oid(w, "W") in g for g in relevant),
                        len(signatures(w)) > 30,
                        oid(w, "W") not in existing,
                        -(w.get("cited_by_count") or 0),
                    )

                for work in sorted(pool[a], key=priority)[:10]:
                    chosen_works[oid(work, "W")] = work
            accepted_by = collections.defaultdict(set)
            doi_lookup = {
                doi({"doi": d}): (k, t)
                for k, t, d in conn.execute("SELECT openalex_id,title,doi FROM works WHERE doi IS NOT NULL")
            }
            for k, work in chosen_works.items():
                if doi(work) and doi(work) in doi_lookup and short(doi_lookup[doi(work)][0]) != k:
                    continue
                if doi(work):
                    doi_lookup[doi(work)] = (k, work["title"])
                wid = expand._upsert_work(conn, work)
                classify(conn, wid, work)
                oa._references(conn, work, wid)
                for a, (pos, slot) in signatures(work).items():
                    if a not in people:
                        person = {**slot["author"], "last_known_institutions": slot.get("institutions") or []}
                        people[a] = expand._upsert_person(conn, person, False, validated=False)
                    conn.execute("INSERT OR IGNORE INTO work_authors VALUES(?,?,?)", (wid, people[a], pos))
                    accepted_by[a].add(wid)
            counts = {a: len(accepted_by[a]) for a in active}
            shortfall = {k: v for k, v in counts.items() if v < 6}
            if shortfall:
                raise ValueError(f"Not enough independently verified papers: {shortfall}")
            print("min signed", min(counts.values()), "papers", len(chosen_works), flush=True)
            institutions.link_published(conn, [people[k] for k in active])
            conn.execute("""INSERT INTO edges(a,b,kind,weight)
                SELECT a.pid,b.pid,'coauthor',COUNT(DISTINCT a.wid)
                  FROM work_authors a JOIN work_authors b ON a.wid=b.wid AND a.pid<b.pid
                  GROUP BY a.pid,b.pid
                ON CONFLICT(a,b,kind) DO UPDATE SET weight=excluded.weight""")
            conn.execute("""UPDATE people SET works_count=max(coalesce(works_count,0),
                            (SELECT count(*) FROM work_authors a WHERE a.pid=people.pid))""")
            db.rebuild_fts(conn)
            after = measure(conn)
            print("after", after, flush=True)
            for key in ("published", "field", "subfield", "topic", "tags"):
                if after[key] < 2 * before[key]:
                    raise ValueError(f"Insufficient {key}")
            report = {
                "before": before,
                "after": after,
                "minimum_reverified": min(counts.values()),
                "snapshot_time": int(time.time()),
                "min_required": 6,
            }
            db.set_meta(conn, "library_growth", report)
            db.set_meta(conn, "library_revision", time.time_ns())
            install(conn, 6)
        print("indexing", flush=True)
        print(indexing.refresh(log=lambda *_: None), flush=True)
        with closing(db.connect()) as conn:
            assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        tmp.replace(output)
        (CACHE / "manifest.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    finally:
        db._build_path.reset(token)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step")
    parser.add_argument("--max-requests", type=int, default=120)
    args = parser.parse_args()
    client = Fetch(args.max_requests)
    with closing(initial()) as c:
        if args.step == "original":
            get_base(c, client)
            fill(client, original(c), cached(("base", "existing")), "existing")
        else:
            run_step(c, client, args.step)


if __name__ == "__main__":
    main()
