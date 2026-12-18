"""Publication threshold for libraries that require locally signed papers."""

from app import db

# Local work rows are unique by OpenAlex ID. Also reject repeated titles and DOIs.
ELIGIBLE = """SELECT min(count(distinct lower(trim(w.title))),
                         count(distinct coalesce(nullif(lower(trim(w.doi)),''),w.openalex_id)))
              FROM work_authors a JOIN works w USING(wid)
              WHERE a.pid=? AND length(trim(w.title))>=5 AND w.openalex_id IS NOT NULL
                AND w.type IN ('article','review','preprint','conference-paper','proceedings-article','journal-article')"""


def minimum(conn):
    return int(db.get_meta(conn, "min_signed_papers", 0))


def eligible(conn, pid, threshold):
    return not threshold or conn.execute(ELIGIBLE, (pid,)).fetchone()[0] >= threshold


def install(conn, threshold):
    if not 1 <= threshold <= 100:
        raise ValueError("Invalid publication threshold")
    for (pid,) in conn.execute("SELECT pid FROM people WHERE status='published'"):
        if not eligible(conn, pid, threshold):
            raise ValueError(f"Insufficient signed works for {pid}")
    db.set_meta(conn, "min_signed_papers", threshold)
    for event, name in (("INSERT", "insert"), ("UPDATE OF status", "update")):
        conn.execute(f"DROP TRIGGER IF EXISTS expert_floor_{name}")
        conn.execute(f"""CREATE TRIGGER expert_floor_{name} AFTER {event} ON people
          WHEN NEW.status='published' AND ({ELIGIBLE.replace("?", "NEW.pid")}) < {int(threshold)}
          BEGIN UPDATE people SET status='pending' WHERE pid=NEW.pid; END""")
