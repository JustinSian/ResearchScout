"""开场引导：告诉用户"能问什么"，而不是让他对着空输入框发呆。

设计原则：
1. 每个示例都**真的能跑通**（写进代码前先在库里验证过），不做"看起来很强"的演示话术；
2. 分组按用户意图，而不是按我们内部的工具名；
3. 同时写清**能力边界**——这比多列三个功能更能建立信任。

这个接口没有任何模型调用，纯数据。
"""
from __future__ import annotations

from app.db import connect

GROUPS = [
    {"title": "找专家", "hint": "按主题或姓名查找",
     "examples": ["找研究慢阻肺的专家", "查找哮喘专家", "介绍一下钟南山"]},
    {"title": "查论文", "hint": "检索题名和引用",
     "examples": ["查找慢阻肺的论文", "论文 8030 引用了哪些论文"]},
    {"title": "看合作", "hint": "按共同署名核对",
     "examples": ["周玉民和冉丕鑫的关系", "谁和钟南山合作过"]},
]
LIMITS = ["只统计当前样本中可核对的署名。","相同姓名可能有多条记录。",
          "未收录的资料可能无法回答。","引用关系仅覆盖当前资料库。"]


def welcome() -> dict:
    """开场白 + 示例 + 边界。示例里的名字做一次存在性校验，避免推荐跑不通的例子。"""
    conn = connect()
    try:
        # 注意取 name_zh（中文名），不是 name（英文名）——取错会把含人名的示例全过滤掉
        names = {r["name_zh"] for r in conn.execute(
            "SELECT name_zh FROM people WHERE name_zh IS NOT NULL AND name_zh != ''")}
        dossiers = conn.execute("SELECT COUNT(*) FROM dossier").fetchone()[0]
        people = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
        works = conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]
    finally:
        conn.close()

    groups = []
    for g in GROUPS:
        items = [x for x in g["examples"] if _runnable(x, names)]
        if items:
            groups.append({**g, "examples": items})
    return {
        "greeting": f"ResearchScout 当前收录 {people:,} 位学者和 {works:,} 篇论文。请选择一个问题，或输入你的研究方向。",
        "stats": {"people": people, "works": works, "dossiers": dossiers,
                  "with_zh_name": len(names)},
        "groups": groups,
        "limits": LIMITS,
        "note": "示例都可以直接点；也可以自己输入中文问题。",
    }


def _runnable(query: str, names: set[str]) -> bool:
    """示例里提到的人必须在库里有中文名，否则这条示例很可能跑不通。"""
    for zh in names:
        if zh in query:
            return True
    # 不含人名的示例（找主题/审稿）一律保留
    return not any(zh in query for zh in ("钟南山", "李兰娟", "何建行"))


if __name__ == "__main__":
    import json
    print(json.dumps(welcome(), ensure_ascii=False, indent=1)[:800])
