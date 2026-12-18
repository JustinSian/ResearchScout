"""Run the local workbench on a real, persistent library. Never creates a new empty corpus."""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=ROOT / "state/local-live/scholar.db")
    parser.add_argument("--port", type=int, default=8020)
    parser.add_argument("--no-expand", action="store_true")
    parser.add_argument("--reuse-experts", action="store_true", help="仅在本机复核同一主题的公开候选")
    parser.add_argument("--no-model-panel", action="store_true")
    args = parser.parse_args()
    path = args.db.resolve()
    if not path.is_file() or path.stat().st_size == 0 or path == (ROOT / "data/snapshot/demo.db").resolve():
        parser.error("请选择已建好的独立语料库。演示快照请运行 scripts/demo.py。")
    sys.path.insert(0, str(ROOT))
    os.environ.update(
        ST_DB=str(path),
        ST_STATE_DIR=str(path.parent),
        ST_CHAT_ENGINE="llm",
        ST_AUTO_EXPAND="0" if args.no_expand else "1",
        ST_INDEX_REFRESH="1",
    )
    from app import config

    if config.IS_SAMPLE or os.getenv("ST_OFFLINE_DEMO") == "1":
        parser.error("当前为演示模式，请核对运行环境。")
    if args.reuse_experts:
        os.environ["ST_LOCAL_ROUTES"]="1"
    if args.no_model_panel:
        os.environ.pop("ST_MODEL_ACCESS_KEY", None)
    if os.getenv("ST_PUBLIC") != "1" and not args.no_model_panel:
        # This credential unlocks model operations only, never admin/tenant APIs.
        token_file = path.parent / "model-access.key"
        if not token_file.exists():
            fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fh.write(secrets.token_urlsafe(32))
        token = token_file.read_text(encoding="ascii").strip()
        if len(token) < 32:
            parser.error("本地模型管理口令格式不正确")
        os.environ["ST_MODEL_ACCESS_KEY"] = token
        print(f"本机模型设置口令文件 {token_file}", flush=True)
    import uvicorn

    uvicorn.run("app.api:app", host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
