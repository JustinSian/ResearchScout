#!/usr/bin/env python3
"""显式 schema 迁移入口。

用法：
  python -m scripts.migrate status [--db PATH]
  python -m scripts.migrate up     [--db PATH]
  python -m scripts.migrate down --to 0 [--db PATH]

连接层（app/db.py）不会自动升级；版本不匹配会直接报错并提示运行本命令。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.migrations import (  # noqa: E402
    CURRENT_VERSION,
    SchemaVersionError,
    down,
    ensure_schema,
    open_for_migration,
    status,
    up,
    user_version,
)


def default_db() -> Path:
    return Path(os.environ.get("ST_DB") or ROOT / "data" / "scholar.db")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ResearchScout schema migrations")
    parser.add_argument("command", choices=["status", "up", "down"])
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--to", type=int, default=0, help="down 的目标版本（默认 0）")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    path = args.db or default_db()
    conn = open_for_migration(path)
    try:
        ensure_schema(conn)
        if args.command == "status":
            info = status(conn)
            print(json.dumps(info, ensure_ascii=False) if args.json else
                  f"db={path} current=v{info['current']} target=v{info['target']} "
                  f"pending={info['pending'] or 'none'} legacy_unversioned={info['legacy_unversioned']}")
            return 0
        if args.command == "up":
            applied = up(conn)
            print(json.dumps({"applied": applied, "version": user_version(conn)}, ensure_ascii=False))
            return 0
        if args.command == "down":
            applied = down(conn, target=args.to)
            print(json.dumps({"rolled_back": applied, "version": user_version(conn),
                              "target": args.to}, ensure_ascii=False))
            return 0
        return 2
    except SchemaVersionError as exc:
        print(f"schema error: {exc}", file=sys.stderr)
        return 3
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
