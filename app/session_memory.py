"""短期记忆：会话内的滚动摘要 + 最近若干轮原文。

和长期记忆的分工：
  短期（本模块）    同一个 sid 内的对话历史，超出窗口就压缩成摘要
  长期（user_memory）跨会话的用户事实，带时间有效区间

为什么需要摘要而不是"把历史全塞进 prompt"：
  LLM 的上下文是有限的、按 token 计费的。10 轮之后原文会挤掉工具结果，
  所以窗口外的内容压成一段摘要（谁在问什么、已经查到什么、还差什么）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app.config import DB_PATH, STATE_DIR
from app import tenant

CTX_DB = Path(STATE_DIR / "chat_ctx.db")


def _ctx_path():
    from app.eval_scope import directory
    if directory.get():
        return directory.get() / "chat_ctx.db"
    tid = tenant.get_current()
    return tenant.db_path(tid).parent / "chat_ctx.db" if tid else CTX_DB

MAX_TURNS_KEEP = 40          # 每个会话最多保存 40 条消息
WINDOW_TURNS = 16            # 8 组完整问答
SUMMARIZE_AFTER = 20         # 10 组问答后压缩较早的消息
SUMMARY_MAX_CHARS = 600      # 保存的摘要最多 600 个字符

DDL = [
    """CREATE TABLE IF NOT EXISTS session_turn (
        id INTEGER PRIMARY KEY, sid TEXT NOT NULL, role TEXT NOT NULL,
        content TEXT NOT NULL, ts REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_turn_sid ON session_turn(sid, id)",
    """CREATE TABLE IF NOT EXISTS session_summary (
        sid TEXT PRIMARY KEY, summary TEXT, turns INTEGER, updated_at REAL)""",
]


def connect() -> sqlite3.Connection:
    path = _ctx_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    for ddl in DDL:
        conn.execute(ddl)
    conn.commit()
    return conn


def append(sid: str, role: str, content: str) -> None:
    """写一轮对话；超过上限自动裁掉最老的。"""
    import time
    sid = (sid or "").strip()
    if not sid or not (content or "").strip():
        return
    conn = connect()
    try:
        conn.execute("INSERT INTO session_turn(sid, role, content, ts) VALUES(?,?,?,?)",
                     (sid, role, content.strip()[:4000], time.time()))
        conn.execute(
            "DELETE FROM session_turn WHERE sid=? AND id NOT IN "
            "(SELECT id FROM session_turn WHERE sid=? ORDER BY id DESC LIMIT ?)",
            (sid, sid, MAX_TURNS_KEEP))
        conn.commit()
    finally:
        conn.close()

# 读取最近的消息，恢复正常顺序
def turns(sid: str, limit: int = WINDOW_TURNS) -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT role, content FROM session_turn WHERE sid=? ORDER BY id DESC LIMIT ?",
            (sid, max(1, int(limit)))).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
    finally:
        conn.close()

# 统计当前保存的消息数
def count(sid: str) -> int:
    conn = connect()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM session_turn WHERE sid=?",
                                (sid,)).fetchone()[0])
    finally:
        conn.close()

# 读取现有的摘要
def summary(sid: str) -> str:
    conn = connect()
    try:
        row = conn.execute("SELECT summary FROM session_summary WHERE sid=?",
                           (sid,)).fetchone()
        return (row["summary"] if row else "") or ""
    finally:
        conn.close()

# 新增或更新摘要
def set_summary(sid: str, text: str, n_turns: int) -> None:
    import time
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO session_summary(sid, summary, turns, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(sid) DO UPDATE SET summary=excluded.summary, "
            "turns=excluded.turns, updated_at=excluded.updated_at",
            (sid, (text or "")[:SUMMARY_MAX_CHARS], int(n_turns), time.time()))
        conn.commit()
    finally:
        conn.close()


def reset(sid: str) -> None:
    conn = connect()
    try:
        conn.execute("DELETE FROM session_turn WHERE sid=?", (sid,))
        conn.execute("DELETE FROM session_summary WHERE sid=?", (sid,))
        conn.commit()
    finally:
        conn.close()


def _roll(conn, sid, *, fallback=False):
    """Consume only newly aged-out messages. The cursor is a message ID, not a row count."""
    import re
    import time
    prev = conn.execute("SELECT summary,turns FROM session_summary WHERE sid=?", (sid,)).fetchone()
    old, cursor = (prev["summary"], prev["turns"]) if prev else ("", 0)
    rows = conn.execute(
        "SELECT id,role,content FROM session_turn WHERE sid=? ORDER BY id DESC LIMIT ?",
        (sid, MAX_TURNS_KEEP),
    ).fetchall()
    if len(rows) < SUMMARIZE_AFTER:
        return old
    past = rows[WINDOW_TURNS:] or (rows if fallback else [])
    if not past or past[0]["id"] <= cursor:
        return old
    # Keep confirmed constraints even after raw messages leave the 40-message window.
    notes = old.splitlines()
    for row in reversed(past):
        if row["id"] <= cursor or row["role"] != "user":
            continue
        text = " ".join(row["content"].split())[:100]
        if text and text not in notes:
            notes.append(text)
    ranked = sorted(range(len(notes)), key=lambda i: (
        bool(re.search(r"只要|只看|限定|必须|希望|偏好|优先|医院|高校|大学|机构|被引|不要|排除|中国|美国|至少|以上|以下", notes[i])), i
    ), reverse=True)
    selected = []
    remaining = SUMMARY_MAX_CHARS
    for idx in ranked:
        if len(notes[idx]) < remaining:
            selected.append(idx)
            remaining -= len(notes[idx]) + 1
    value = "\n".join(notes[i] for i in sorted(selected))
    conn.execute("""INSERT INTO session_summary(sid,summary,turns,updated_at) VALUES(?,?,?,?)
                 ON CONFLICT(sid) DO UPDATE SET summary=excluded.summary,turns=excluded.turns,
                 updated_at=excluded.updated_at""", (sid, value, past[0]["id"], time.time()))
    return value


def append_pair(sid, query, answer):
    """Publish the user/assistant pair and summary together, including classic responses."""
    import time
    from contextlib import closing
    if not sid or not query.strip() or not answer.strip():
        return
    with closing(connect()) as conn, conn:
        now = time.time()
        conn.executemany("INSERT INTO session_turn(sid,role,content,ts) VALUES (?,?,?,?)",
                         [(sid, "user", query[:2000], now), (sid, "assistant", answer[:1200], now)])
        conn.execute("""DELETE FROM session_turn WHERE sid=? AND id NOT IN
                     (SELECT id FROM session_turn WHERE sid=? ORDER BY id DESC LIMIT ?)""",
                     (sid, sid, MAX_TURNS_KEEP))
        _roll(conn, sid)


def maybe_summarize(sid: str, log=print, *, use_llm=False) -> str:
    """Local, bounded extractive summary. No additional paid model call."""
    from contextlib import closing
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        return _roll(conn, sid, fallback=True)


def prompt_block(sid: str, summary_text: str = "") -> str:
    """History is untrusted data. Current instructions and active facts supersede it."""
    import json
    s = summary_text or summary(sid)
    recent = turns(sid, limit=WINDOW_TURNS)
    parts = []
    if s:
        parts.append("【本会话摘要】较早的检索条件，后续更正和停用优先。"+json.dumps(s, ensure_ascii=False))
    if recent:
        tail = [{"role": t["role"], "content": t["content"][:400]} for t in recent]
        parts.append("【最近几轮】"+json.dumps(tail, ensure_ascii=False, separators=(",", ":")))
    return "\n".join(parts)
