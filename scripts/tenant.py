#!/usr/bin/env python3
"""租户管理（P1-1）。

  python scripts/tenant.py list
  python scripts/tenant.py create acme            # 空库（建 schema + 打版本）
  python scripts/tenant.py create acme --from-demo  # 复制演示库（60 位学者）
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import tenant  # noqa: E402
from app.migrations import ensure_schema, open_for_migration, user_version  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ResearchScout tenants")
    parser.add_argument("command", choices=["list", "create"])
    parser.add_argument("tenant", nargs="?", help="tenant id")
    parser.add_argument("--from-demo", action="store_true", help="copy data/snapshot/demo.db")
    args = parser.parse_args(argv)

    if args.command == "list":
        ids = tenant.list_tenants()
        if not ids:
            print("(no tenants)")
        for tid in ids:
            p = tenant.db_path(tid)
            print(f"{tid}\t{p}\t{p.stat().st_size if p.exists() else 0} bytes")
        return 0

    if not args.tenant:
        print("tenant id is required", file=sys.stderr)
        return 2
    if not tenant.valid(args.tenant):
        print("invalid tenant id: use [a-z0-9][a-z0-9_-]{0,31}", file=sys.stderr)
        return 2
    path = tenant.db_path(args.tenant)
    if path.exists():
        print(f"tenant already exists: {path}", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    if args.from_demo:
        src = ROOT / "data" / "snapshot" / "demo.db"
        if not src.exists():
            print(f"demo db not found: {src}", file=sys.stderr)
            return 1
        shutil.copyfile(src, path)
        print(f"created {args.tenant} from demo: {path}")
    else:
        conn = open_for_migration(path)
        try:
            ensure_schema(conn)
            print(f"created {args.tenant}: {path} (schema v{user_version(conn)})")
        finally:
            conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
