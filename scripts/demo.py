"""Start a loopback-only ResearchScout demo without reading model credentials."""

import argparse
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8020)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    state = root / "state" / "local-demo"
    state.mkdir(parents=True, exist_ok=True)
    for key in list(os.environ):
        if key.startswith(("ST_", "LLM_", "DEEPSEEK_")) or key == "ANYSEARCH_API_KEY":
            os.environ.pop(key)
    os.environ.update(
        ST_IGNORE_ENV="1",
        ST_OFFLINE_DEMO="1",
        ST_CHAT_ENGINE="classic",
        ST_PLANNER="rules",
        ST_AUTO_EXPAND="0",
        ST_SHARE_EPISODES="0",
        ST_DB=str(root / "data" / "snapshot" / "demo.db"),
        ST_STATE_DIR=str(state),
        ST_RERANK_DIR=str(state / "no-reranker"),
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
    )
    import uvicorn

    uvicorn.run("app.api:app", host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
