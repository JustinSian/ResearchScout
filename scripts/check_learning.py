"""Offline ablations of the workbench. Run in a separate process, with an isolated policy and memory DB."""

from __future__ import annotations

import argparse
import gc
import json
import logging
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


def experiment():
    from app import api, db, discovery, episodes, rsi
    from app.openalex_sync import Unavailable
    from app.quality import ELIGIBLE

    def disabled(*args, **kwargs):
        raise Unavailable("Evaluation is offline")

    def ask(prompt):
        nonlocal serial
        serial += 1
        return api._timed_supervise(prompt, f"trial-{serial}", f"test-{serial}")

    def pids(result):
        return [c["id"] for c in result.get("citations", []) if c["kind"] == "person"]

    def evaluate():
        return {
            p.stem: rsi.evaluate(rsi.active_policy(), rsi.load_cases(p))
            for p in (rsi.DEV, rsi.HELDOUT, rsi.PERTURBED)
        }

    serial = 0
    with closing(db.connect()) as conn:
        data = db.get_meta(conn, "library_growth", {})
        counts = [
            conn.execute(ELIGIBLE, (r[0],)).fetchone()[0]
            for r in conn.execute("SELECT pid FROM people WHERE status='published'")
        ]
    with patch.object(discovery.oa.Client, "get", disabled):
        from app.memory_recall import _TOPIC_FALLBACK

        # Control for the benefit of the hand-written vocabulary by itself.
        vocabulary = {"synonyms": _TOPIC_FALLBACK}
        dictionary = {
            key.stem: rsi.evaluate(vocabulary, rsi.load_cases(key))["pass_rate"]
            for key in (rsi.DEV, rsi.HELDOUT, rsi.PERTURBED)
        }
        outside = ["量子光学", "图神经网络", "自动驾驶", "强化学习", "慢阻肺", "计算机视觉"]
        untouched = [pids(ask(f"推荐{topic}专家")) for topic in outside]
        before = evaluate()
        cases = rsi.load_cases(rsi.DEV)
        baseline = [pids(ask(c["q"])) for c in cases]
        trial = rsi.run(generations=3, budget_usd=0, dry_run=False, log=lambda *_: None)
        after = evaluate()
        generation = rsi.active_gen()
        independent = [pids(ask(f"推荐{topic}专家")) for topic in outside]
        answers = [ask(c["q"]) for c in cases]
        trusted = [pids(r) for r in answers]
        controls = ["找研究不存在的测试方向甲的专家", "找研究没有资料的测试方向乙的专家"]
        negative = [ask(q) for q in controls]
        with patch.dict(os.environ, ST_LOCAL_ROUTES="1"):
            seeds = [ask(c["q"]) for c in cases]
            with patch.object(discovery, "search_works", wraps=discovery.search_works) as search:
                second = [ask("推荐" + c["topic"] + "专家") for c in cases]
                warm_calls = search.call_count
            report = episodes.stats()
            with closing(db.connect()) as conn, conn:
                db.set_meta(conn, "library_revision", "test-revision-changed")
            stale = ask(cases[0]["q"])
        back = rsi.rollback()
        recovery = [pids(ask(c["q"])) for c in cases]
        restored = rsi.rollback(generation) if generation else {}
        final = [pids(ask(c["q"])) for c in cases]
    stable = sum(bool(a) and a == pids(b) == pids(c) for a, b, c in zip(trusted, seeds, second))
    checks = {
        "outside_topics_unchanged": untouched == independent,
        "promotion": generation > 0,
        "rollback": back.get("ok") and recovery == baseline,
        "restore": restored.get("ok") and final == trusted,
        "cold_vs_warm": stable == len(cases),
        "cache_used": report["verified_reuses"] == len(cases) and warm_calls == 0,
        "revision_invalidated": not stale.get("episode_reused") and bool(pids(stale)),
        "controls_refused": all(r.get("refused") and not pids(r) for r in negative),
    }
    return {
        "data": data,
        "published": len(counts),
        "minimum_papers": min(counts, default=0),
        "before": before,
        "after": after,
        "rsi": trial,
        "dictionary_only": dictionary,
        "outside_topics": [
            {"topic": t, "before": len(a), "after": len(b)}
            for t, a, b in zip(outside, untouched, independent)
        ],
        "workbench": {
            "baseline_hits": sum(bool(x) for x in baseline),
            "with_policy_hits": sum(bool(x) for x in trusted),
            "uses_policy": sum(bool(r.get("policy_term")) for r in answers),
            "episodes": report,
            "identical_rankings": stable,
            "warm_work_searches": warm_calls,
            "seed_count": len(seeds),
            "negative_controls": len(negative),
        },
        "checks": checks,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    srcpath = args.db.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="researchscout-assessment-") as tmp:
        path = Path(tmp) / "scholar.db"
        with (
            closing(sqlite3.connect(srcpath.as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(path)) as dst,
        ):
            src.backup(dst)
        os.environ.update(
            ST_IGNORE_ENV="1",
            ST_STATE_DIR=tmp,
            ST_DB=str(path),
            ST_MEM_DB=str(Path(tmp) / "memory.db"),
            ST_CHAT_ENGINE="classic",
            ST_OFFLINE_DEMO="0",
            ST_AUTO_EXPAND="1",
            ST_INDEX_REFRESH="0",
            ST_PLANNER="rules",
            ST_SHARE_EPISODES="0",
            ST_STORE_EVENTS="0",
            ST_LOCAL_ROUTES="0",
            ST_PUBLIC="0",
            LLM_API_KEY="",
            DEEPSEEK_API_KEY="",
            ST_MODEL_DIR=tmp,
        )
        logging.disable(logging.INFO)
        result = experiment()
        gc.collect()
    if args.out:
        if args.out.suffix != ".json":
            parser.error("Output must be a JSON file")
        args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(json.dumps({"checks": result["checks"], **result["workbench"]}, ensure_ascii=False))
    raise SystemExit(0 if all(result["checks"].values()) else 1)


if __name__ == "__main__":
    main()
