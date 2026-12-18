"""Counts, evidence and graph nodes all come from the same author signatures."""

from __future__ import annotations

from contextlib import closing

from app.db import connect


def candidates(name: str) -> list[dict]:
    name = str(name or "").strip()
    if not name:
        return []
    with closing(connect()) as conn:
        return [
            dict(row)
            for row in conn.execute(
                """SELECT pid,name,name_zh,last_inst,works_count FROM people
               WHERE name=? COLLATE NOCASE OR name_zh=? ORDER BY pid LIMIT 10""",
                (name, name),
            )
        ]


def collaborators(conn, pid: int, limit: int = 10) -> tuple[list[dict], int]:
    """Use the same signatures as shared(), including large author lists.

    Graph weights can be truncated or counted twice during ingestion.
    """
    rows = conn.execute(
        """WITH pairs AS (
               SELECT y.pid, COUNT(DISTINCT w.wid) AS weight
               FROM work_authors x JOIN works w USING(wid)
               JOIN work_authors y ON y.wid=w.wid AND y.pid<>x.pid
               WHERE x.pid=? GROUP BY y.pid
           )
           SELECT p.pid,p.name,p.name_zh,p.last_inst,p.works_count,p.country,
                  pairs.weight,COUNT(*) OVER() AS total
           FROM pairs JOIN people p USING(pid)
           ORDER BY pairs.weight DESC,p.works_count DESC,p.pid LIMIT ?""",
        (pid, limit),
    ).fetchall()
    items = [dict(r) for r in rows]
    for row in items:
        row.pop("total")
    return items, rows[0]["total"] if rows else 0


def shared(a: int, b: int, limit: int = 5, offset: int = 0) -> dict:
    if a == b:
        raise ValueError("请选择两位不同的学者")
    with closing(connect()) as conn:
        people = {
            r["pid"]: dict(r)
            for r in conn.execute(
                "SELECT pid,name,name_zh,last_inst,openalex_id FROM people WHERE pid IN (?,?)", (a, b)
            )
        }
        if len(people) != 2:
            raise LookupError("当前库中找不到对应学者")
        base = """ FROM works w JOIN work_authors x ON x.wid=w.wid
                    JOIN work_authors y ON y.wid=w.wid WHERE x.pid=? AND y.pid=?"""
        total = conn.execute("SELECT COUNT(DISTINCT w.wid)" + base, (a, b)).fetchone()[0]
        works = [
            dict(r)
            for r in conn.execute(
                """
            SELECT DISTINCT w.wid,w.title,w.year,w.venue,w.doi,w.openalex_id,
                (SELECT COUNT(*) FROM work_refs WHERE ref_wid=w.wid) AS cited
            """
                + base
                + " ORDER BY w.year DESC,w.wid LIMIT ? OFFSET ?",
                (a, b, limit, offset),
            )
        ]
        by_id = {w["wid"]: w for w in works}
        if works:
            marks = ",".join("?" for _ in works)
            for row in conn.execute(
                f"""
                SELECT a.wid,p.pid,p.name,p.name_zh,p.last_inst,p.openalex_id
                FROM work_authors a JOIN people p USING(pid)
                WHERE a.wid IN ({marks}) ORDER BY a.position,p.pid""",
                tuple(by_id),
            ):
                author = dict(row)
                by_id[author.pop("wid")].setdefault("authors", []).append(row["pid"])
                people[row["pid"]] = author
        return {"a": a, "b": b, "people": people, "works": works, "total": total}
