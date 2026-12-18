"""补国家字段：从 OpenAlex 作者记录取 `last_known_institutions[].country_code`。

为什么需要：AMiner 式助手的核心是"自然语言 → 结构化筛选"，而"国家"是最常用的维度之一。
我们的 `people.country` 列一直空着（采集时没存），这里按批补齐。

成本：50 人/次请求。8,490 位已发布专家 ≈ 170 次请求（有 key 时 1 万次/天，够用）。

用法：
  python -m app.enrich_country                 # 只补已发布的（默认）
  python -m app.enrich_country --all           # 补全库
  python -m app.enrich_country --limit 500     # 只补前 N 个（试跑）
"""

from __future__ import annotations

import argparse
import re
import time
from contextlib import closing

from app.db import connect, init_db, set_meta
from app.openalex_sync import Client

BATCH = 50
SELECT = "id,display_name,last_known_institutions,affiliations"


def _fetch(ids):
    return Client(20, None).get(
        "authors", filter="ids.openalex:" + "|".join(ids), per_page=BATCH, select=SELECT
    )


def _country_of(author: dict) -> tuple[str | None, str | None]:
    """国家 + 来源。返回 (ISO2, src)，src ∈ {author, affiliation, None}。

    两条来源的可信度不同，必须分开记：

    - `author`：`last_known_institutions[].country_code`，与库里存的 last_inst 同源；
    - `affiliation`：历史任职记录。**只有带 years 才敢用**——踩过的坑：
      某些记录的 years 缺失，取第一条就相当于随机挑一段几十年前的经历，
      结果把"曼彻斯特大学"的人标成了 CN。宁可留空，也不要这种数据。
    """
    for inst in author.get("last_known_institutions") or []:
        cc = (inst or {}).get("country_code")
        if cc:
            return str(cc).upper(), "author"

    best_cc, best_year = None, -1
    for aff in author.get("affiliations") or []:
        inst = (aff or {}).get("institution") or {}
        cc = inst.get("country_code")
        years = [y for y in ((aff or {}).get("years") or []) if isinstance(y, int)]
        if not cc or not years:
            continue  # 没有年份 = 不知道是不是"最近"的，直接跳过
        y = max(years)
        if y > best_year:
            best_cc, best_year = str(cc).upper(), y
    if best_cc:
        return best_cc, "affiliation"
    return None, None


def ensure_schema() -> None:
    """加 country_src：不记来源就分不清"作者自报"和"历史任职推断"。"""
    conn = connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(people)")}
        if "country_src" not in cols:
            conn.execute("ALTER TABLE people ADD COLUMN country_src TEXT")
            conn.commit()
    finally:
        conn.close()


def infer_from_institution(min_share: float = 0.8, log=print) -> dict:
    """兜底：用"机构的多数国家"推断仍未补上的人。

    只统计 **src='author'** 的人来确定机构国家：拿历史任职推出来的国家再去推别人，
    会把一次错误放大成一片。混合国籍机构（CERN/WHO）在阈值下自然不会命中。
    """
    init_db()
    ensure_schema()
    conn = connect()
    try:
        rows = conn.execute("""
            SELECT p.pid, i.country,
                   (SELECT COUNT(*) FROM people q WHERE q.inst_id = p.inst_id
                      AND q.country_src = 'author') AS auth_n,
                   (SELECT COUNT(*) FROM people q WHERE q.inst_id = p.inst_id
                      AND q.country_src = 'author' AND q.country = i.country) AS auth_same
            FROM people p JOIN institutions i ON i.iid = p.inst_id
            WHERE (p.country IS NULL OR p.country = '')
              AND i.country IS NOT NULL AND i.country != ''
        """).fetchall()
        updates = []
        for r in rows:
            auth_n, same = int(r["auth_n"] or 0), int(r["auth_same"] or 0)
            if auth_n >= 3 and same / auth_n >= min_share:
                updates.append((r["country"], r["pid"]))
        if updates:
            conn.executemany("UPDATE people SET country=?, country_src='institution' WHERE pid=?", updates)
            conn.commit()
        left = conn.execute("SELECT COUNT(*) FROM people WHERE country IS NULL OR country = ''").fetchone()[0]
        log(f"  机构推断：候选 {len(rows)}，补上 {len(updates)}，仍缺 {left}")
        return {"candidates": len(rows), "filled": len(updates), "left": left}
    finally:
        conn.close()


def _current_country(author, institution):
    """Use the recorded affiliation when available. Conflicting locations require review."""
    from app.institutions import norm_key

    current = author.get("last_known_institutions") or []
    expected = norm_key(institution or "")
    matches = [r for r in current if expected and norm_key(r.get("display_name") or "") == expected]
    codes = {
        r["country_code"].upper()
        for r in (matches or current)
        if re.fullmatch("[A-Za-z]{2}", r.get("country_code") or "")
    }
    return codes.pop() if len(codes) == 1 else None


def run(scope: str = "published", limit: int = 0, log=print) -> dict:
    init_db()
    ensure_schema()
    t0 = time.monotonic()
    with closing(connect()) as conn:
        where = "COALESCE(country,'')='' AND openalex_id IS NOT NULL"
        if scope == "published":
            where += " AND status='published'"
        rows = conn.execute(
            f"SELECT pid,openalex_id,last_inst FROM people WHERE {where} ORDER BY pid"
        ).fetchall()
        todo = [
            (pid, oid, oid.rsplit("/", 1)[-1], inst)
            for pid, oid, inst in rows
            if re.fullmatch(r"(?:https://openalex.org/)?A[0-9]+", oid)
        ]
        if limit > 0:
            todo = todo[:limit]
        updates = []
        for start in range(0, len(todo), BATCH):
            chunk = todo[start : start + BATCH]
            result = _fetch([r[2] for r in chunk])
            by_id = {a["id"].rsplit("/", 1)[-1]: a for a in result if a.get("id")}
            for pid, oid, aid, inst in chunk:
                code = _current_country(by_id.get(aid, {}), inst)
                if code:
                    updates.append((code, pid, oid, inst))
        # Network failure, ambiguous location and missing rows never erase a known value.
        with conn:
            before = conn.total_changes
            conn.executemany(
                f"""UPDATE people SET country=?,country_src='author'
                WHERE pid=? AND openalex_id=? AND last_inst IS ? AND {where}""",
                updates,
            )
            filled = conn.total_changes - before
            if filled:
                set_meta(conn, "library_revision", time.time_ns())
        stats = {
            "filled": filled,
            "missing": len(todo) - filled,
            "seconds": round(time.monotonic() - t0, 1),
            "people_total": conn.execute("SELECT count(*) FROM people WHERE country IS NOT NULL").fetchone()[
                0
            ],
            "by_src": dict(
                conn.execute(
                    "SELECT country_src,count(*) FROM people WHERE country IS NOT NULL GROUP BY country_src"
                )
            ),
            "institutions_with_country": conn.execute(
                "SELECT count(*) FROM institutions WHERE country IS NOT NULL AND country!=''"
            ).fetchone()[0],
        }
    log(f"已补 {filled} 条机构所在地区，待核对 {len(todo) - filled} 条。")
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="补全库（默认只补已发布）")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--infer", action="store_true", help="用机构多数国家兜底推断")
    a = ap.parse_args()
    if a.infer:
        infer_from_institution()
    else:
        run(scope="all" if a.all else "published", limit=a.limit)


if __name__ == "__main__":
    main()
