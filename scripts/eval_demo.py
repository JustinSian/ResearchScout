"""Reproducible offline retrieval evaluation on the checked-in snapshot."""

import hashlib
import json
import os
import random
import statistics
import sys
import tempfile
from pathlib import Path


def interval(values, rng, iterations=5000):
    means = sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(iterations))
    return [round(means[int(iterations * q)], 4) for q in (0.025, 0.975)]


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    gold = root / "eval" / "expert_gold_demo_v3.jsonl"
    db = root / "data" / "snapshot" / "demo.db"
    for key in list(os.environ):
        if key.startswith(("ST_", "LLM_", "DEEPSEEK_")) or key == "ANYSEARCH_API_KEY":
            os.environ.pop(key)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(
            ST_DB=str(db),
            ST_IGNORE_ENV="1",
            ST_OFFLINE_DEMO="1",
            ST_STATE_DIR=tmp,
            ST_CHAT_ENGINE="classic",
            ST_RERANK_DIR=str(Path(tmp) / "missing"),
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
        )
        from app import eval_experts

        cases = eval_experts.load_gold(gold)
        result = eval_experts.run(cases, log=lambda line: None)
        summary = result["summary"]
        rng = random.Random(42)
        summary["bootstrap95"] = {
            k: interval([r[k] for r in result["rows"]], rng) for k in ("r5", "r10", "mrr")
        }
        summary["sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (db, gold)}
        print(json.dumps(summary, indent=2))
        if "--rows" in sys.argv:
            for row in result["rows"]:
                print(json.dumps(row, ensure_ascii=False))
        if summary["zero_ids"] or len(cases) != 15:
            raise SystemExit("Check missing hits or a changed demo benchmark.")


if __name__ == "__main__":
    main()
