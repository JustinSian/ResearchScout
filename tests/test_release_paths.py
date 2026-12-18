"""Exercise user-visible contracts through the same entrypoints as the workbench."""

import asyncio
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import numpy as np
import pytest

from app import (
    agent,
    api,
    build_vectors,
    config,
    context,
    db,
    discovery,
    embed,
    episodes,
    eval_memory,
    eval_scope,
    evidence,
    llm,
    model_config,
    netguard,
    obs,
    rsi,
    rsi_agent,
    search,
    secrets_store,
    session_memory,
    tenant,
    user_memory,
)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    path = tmp_path / "library.db"
    shutil.copyfile(config.DEMO_PATH, path)
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(session_memory, "CTX_DB", tmp_path / "ctx.db")
    monkeypatch.setattr(context, "CTX_DB", tmp_path / "ctx.db")
    monkeypatch.setattr(user_memory, "MEM_DB", tmp_path / "mem.db")
    monkeypatch.setattr(tenant, "TENANT_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(secrets_store, "SECRETS_PATH", tmp_path / "secrets.json")
    monkeypatch.setattr(model_config, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(llm, "_runtime", {})
    monkeypatch.setattr(obs, "_counters", {})
    monkeypatch.setattr(search, "_CACHE", {})
    for key in (
        "LLM_API_KEY",
        "DEEPSEEK_API_KEY",
        "ST_MODEL_ACCESS_KEY",
        "ST_ADMIN_KEY",
        "ST_API_KEY",
        "ST_READ_AUTH",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ST_CHAT_ENGINE", "classic")
    monkeypatch.setenv("ST_AUTO_EXPAND", "0")
    monkeypatch.setenv("ST_SHARE_EPISODES", "0")
    monkeypatch.setenv("ST_OFFLINE_DEMO", "0")
    monkeypatch.setenv("ST_INDEX_REFRESH", "0")


def ask(q, sid="s", uid="u"):
    return api._timed_supervise(q, sid, uid)


def test_topic_correction_past_and_retrieval_are_distinct():
    ask("我的研究方向是哮喘")
    ask("我转做帕金森了")
    assert [f["value"] for f in user_memory.facts("u")] == ["帕金森"]
    assert "哮喘" in ask("我以前做什么？")["answer"]
    assert "帕金森" in ask("我现在研究什么方向", sid="new")["answer"]
    assert ask("我想找研究慢阻肺的专家")["finish_reason"] != "memory_answer"
    assert "哮喘" not in ask("我以前做什么", uid="someone")["answer"]
    assert user_memory.facts("u")[0]["value"] == "帕金森"
    ask("停用我的研究方向和领域")
    assert not user_memory.facts("u")
    assert ask("推荐几个专家")["finish_reason"] == "clarify"


def test_atomic_memory_update():
    user_memory.add_fact("u", "topic", "哮喘")
    with pytest.raises(ValueError):
        user_memory.apply_preferences(
            "u", [{"op": "expire", "key": "topic"}, {"op": "set", "key": "topic", "value": ""}]
        )
    assert user_memory.facts("u")[0]["value"] == "哮喘"


def test_rolling_summary_survives_raw_eviction():
    session_memory.append_pair("s", "只要医院的专家，被引优先", "好的")
    for i in range(1, 32):
        session_memory.append_pair("s", f"问题#{i}。", f"回答#{i}。")
    assert session_memory.count("s") == 40
    assert "医院" in session_memory.summary("s")
    block = session_memory.prompt_block("s")
    assert "问题#24。" in block and "回答#31。" in block
    assert block.count("问题#31。") == 1 and "问题#31。" not in session_memory.summary("s")
    assert not session_memory.prompt_block("other")


def test_rank_keeps_previous_ids_and_updates_order():
    first = ask("找研究慢阻肺的专家")
    actual = ask("那这些人里谁被引最高")
    ids = [x["id"] for x in actual["citations"]]
    assert len(ids) >= 2 and set(ids) == {x["id"] for x in first["citations"] if x["kind"] == "person"}
    assert ask("介绍第一位")["citations"][0]["id"] == ids[0]
    assert ask("他们中谁被引最多", sid="new")["finish_reason"] == "clarify"


def test_compare_requires_two_distinct_profiles():
    hit = ask("对比周玉民和冉丕鑫")
    assert len(hit["citations"]) == 2 and hit["plan"][0]["tool"] == "compare"
    assert not agent.tool_compare(["周玉民", "不存在的姓名"])["items"]
    assert ask("比较周玉民和周玉民")["finish_reason"] == "clarify"
    result = ask("钟南山的研究方向")
    assert "高频期刊" in result["answer"]
    assert all(len(v) == 2 and len(v[0]) > 1 for v in result["evidence"][0]["items"][0]["top_venues"])


def test_reject_unrelated_multiword_evidence():
    assert not evidence.relevant("找研究 pulmonary gravity phenology 的专家", "profile", [{"pid": 527}])
    assert not evidence.relevant("找 BERT 相关的论文", "works", [{"title": "Robert and Albert", "wid": 1}])


def test_episode_is_anonymous_and_opt_in(monkeypatch):
    ask("找研究慢阻肺的专家")
    assert episodes.stats()["episodes"] == 0
    monkeypatch.setenv("ST_SHARE_EPISODES", "1")
    ask("我在某医院工作")
    ask("找研究慢阻肺的专家", uid="sensitive-uid")
    rows = episodes.recall("推荐慢阻肺专家")
    assert rows and all(not row["uid"] and "专家" not in row["query_norm"] for row in rows)
    assert episodes.hint("推荐慢阻肺专家", track=True)
    assert episodes.stats()["prompted"] >= 1
    assert episodes.stats()["verified_reuses"] == 0
    assert not episodes.recall("quantum computing")


def test_same_timestamp_missing_temporal_facts_do_not_use_current():
    case = {"ability": "temporal", "expect": {"fact_any": ["new"]}}
    assert not eval_memory.score_case(case, {}, ["new"], [])["passed"]


def test_evaluation_private_context_and_tenant_policies():
    user_memory.add_fact("eval-x", "topic", "原值")
    rsi._set_active({"synonyms": {"old": ["baseline"]}}, 1, 0.81, 0.77)
    with eval_scope.isolated({"synonyms": {"old": ["staged"]}}):
        user_memory.clear("eval-x")
        assert rsi.synonyms_for("old") == ["staged"] and not discovery.enabled()
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(rsi.synonyms_for, "old").result() == ["baseline"]
    assert user_memory.facts("eval-x")[0]["value"] == "原值"
    tok = tenant.set_current("second")
    try:
        assert rsi.active_policy() == {}
        rsi._set_active({"synonyms": {"old": ["elsewhere"]}}, 1)
    finally:
        tenant.reset(tok)
    rsi._set_active({"synonyms": {}}, 2)
    assert rsi.rollback()["gen"] == 1
    assert rsi.synonyms_for("old") == ["baseline"] and rsi.last_generation() == 2
    assert rsi.history()[0]["result"] == "rollback"
    assert next(g for g in rsi.generations() if g["gen"] == 1)["heldout_pass"] == 0.77


def test_policy_efficiency_cannot_bypass_budget():
    dev = {"pass_rate": 0.9, "steps_mean": 1}
    assert not rsi_agent.gate_agent(0.9, 0.9, dev, dev, 0.01, -0.2, 3)[0]
    assert not rsi_agent.gate_agent(0.9, 0.9, dev, dev, 0.03, 1, 3)[0]
    with pytest.raises(ValueError):
        rsi.run(budget_usd=float("nan"))
    with pytest.raises(Exception) as exc:
        api.rsi_run({"dry_run": "false"})
    assert exc.value.status_code == 422


def test_probe_never_changes_another_thread_or_reuses_env_credentials(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "origin-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://origin.test")
    monkeypatch.setattr(netguard, "_resolved_ips", lambda _: ["8.8.8.8"])

    def probe(*args, **kwargs):
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(llm.api_key).result() == "origin-key"
            assert pool.submit(llm.base_url).result() == "https://origin.test"
        assert llm.api_key() == "other-key" and llm.base_url() == "https://new.test"
        return {"ok": True, "text": "pong"}

    monkeypatch.setattr(llm, "chat_text", probe)
    monkeypatch.setattr(
        llm,
        "chat_with_tools",
        lambda *a, **kw: {"ok": True, "message": {"tool_calls": [{"function": {"name": "ping"}}]}},
    )
    patch = {"base_url": "https://new.test", "api_key": "other-key", "model": "other"}
    with pytest.raises(ValueError):
        model_config.test_connection({"base_url": patch["base_url"]})
    assert model_config.test_connection(patch)["tool_calling"] == "callable"
    assert not model_config.CONFIG_PATH.exists()
    with llm.use_settings():
        model_config.activate(patch)
        assert llm.base_url() == "https://origin.test"
    assert llm.api_key() == "other-key" and llm.model() == "other"
    assert os.getenv("LLM_API_KEY") == "origin-key"
    assert "other-key" not in model_config.CONFIG_PATH.read_text()


def test_model_key_has_no_admin_permissions(monkeypatch):
    monkeypatch.setenv("ST_MODEL_ACCESS_KEY", "x" * 40)
    monkeypatch.setattr(model_config, "test_connection", lambda cfg: {"ok": True})

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://localhost"
        ) as c:
            headers = {"X-Model-Key": "x" * 40}
            assert (await c.post("/model/test", json={}, headers=headers)).status_code == 200
            assert (await c.post("/rsi/rollback", json={}, headers=headers)).status_code in {403, 503}
            headers["Sec-Fetch-Site"] = "cross-site"
            assert (await c.post("/model/test", json={}, headers=headers)).status_code in {403, 503}

    asyncio.run(exercise())


def test_vector_generation_filtered_and_atomic(monkeypatch):
    def fake(texts):
        return np.ones((len(texts), 384), dtype=np.float32)

    monkeypatch.setattr(build_vectors, "encode", fake)
    monkeypatch.setattr(embed, "encode_one", lambda _: fake(["a"])[0])
    build_vectors.build("people")
    before = search.search_dense("asthma", limit=100)
    assert before
    with closing(db.connect()) as conn, conn:
        conn.execute("UPDATE people SET status='pending' WHERE pid=?", (before[0][0],))
        conn.execute("UPDATE people SET name='updated' WHERE pid=?", (before[-1][0],))
    assert before[0][0] not in dict(search.search_dense("asthma", limit=100))
    monkeypatch.setattr(build_vectors, "encode", lambda *_: (_ for _ in ()).throw(ValueError("encoded")))
    with pytest.raises(ValueError):
        build_vectors.build("people")
    with closing(db.connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM vectors WHERE kind='people'").fetchone()[0] == len(before)
    monkeypatch.setattr(embed, "encode_one", lambda _: (_ for _ in ()).throw(FileNotFoundError()))
    assert search.search_hybrid("asthma") == search.search_people("asthma")


def test_refresh_reads_existing_revision_after_import(monkeypatch):
    from app import indexing

    with closing(db.connect()) as conn, conn:
        db.set_meta(conn, "library_revision", 42)
    monkeypatch.setattr(build_vectors, "encode", lambda texts: np.ones((len(texts), 384), dtype=np.float32))
    result = indexing.refresh(log=lambda *_: None)
    assert result["ok"]
    with closing(db.connect()) as conn:
        assert db.get_meta(conn, "index_state")["revision"] == 42
        assert result["work_rank"] == conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]


def test_concurrent_turns_preserve_session_order(monkeypatch):
    from threading import Event

    entered, release = Event(), Event()

    def hold(query, *args, **kwargs):
        if query == "slow":
            entered.set()
            assert release.wait(5)
        if query == "failure":
            raise ValueError("broken")
        return {"answer": query}

    monkeypatch.setattr(api, "_execute_turn", hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(ask, "slow")
        try:
            assert entered.wait(5)
            assert ask("fast")["finish_reason"] == "busy"
            assert ask("parallel", "other")["answer"] == "parallel"
        finally:
            release.set()
        assert task.result()["answer"] == "slow"
    with pytest.raises(ValueError):
        ask("failure")
    assert ask("retry")["answer"] == "retry"


def test_policy_job_honors_own_defaults_and_refusals():
    @rsi.bounded_job
    def custom(generations=2, budget_usd=0.0):
        return {"args": (generations, budget_usd), "limit": llm._meter.get()["limit"]}

    result = custom()
    assert result["limit"] == 0 and result["args"] == (2, 0)
    assert not rsi._check({}, {"route": "kb", "citations": [1], "refused": True})


def test_empty_fts_fallback_preserves_filters_and_publication():
    from app import facets

    with closing(db.connect()) as conn, conn:
        conn.execute("UPDATE people SET topics=?, country='CN' WHERE pid IN (527,36171)", ('["Rareproof"]',))
        conn.execute("UPDATE people SET status='pending' WHERE pid=36171")
    query = {"topic_en": ["rareproof"], "country": "CN"}
    result = facets.search(query)
    assert result["total"] == 1 and result["items"][0]["pid"] == 527
    assert not facets.search({**query, "pids": [36171]})["items"]
    assert not facets.search({**query, "country": "GB"})["items"]
    assert not facets.search({**query, "cites_min": 10**9})["items"]
    assert not agent.tool_find_expert("找中国被引超过99999999次的呼吸专家")["items"]


def test_rsi_requires_topic_evidence_and_skips_unsupported_holdout(monkeypatch):
    assert 527 in rsi._eligible_people(["asthma"])
    result = {"route": "kb", "citations": [{"kind": "person", "id": 527}]}
    assert not rsi._check({}, result, {36171})
    assert rsi._check({}, result, {527})
    monkeypatch.setattr(
        rsi,
        "load_cases",
        lambda _: [
            {"q": "找研究哮喘的专家", "topic": "哮喘", "id": "x", "evidence_terms": ["unknown-manual-label"]}
        ],
    )
    monkeypatch.setattr(rsi, "propose", lambda *a, **kw: pytest.fail("no proposal on empty coverage"))
    summary = rsi.run(generations=1, budget_usd=0, dry_run=True)
    assert summary["skip_reason"] and summary["unsupported"]["heldout"] == ["x"]
    assert summary["perturbed"]["unsupported"] == ["x"] and summary["spent_usd"] == 0


def test_author_locations_are_conservative_and_bound_to_original_filters(monkeypatch):
    from app import agent_llm, enrich_country, facets

    pair = {
        "last_known_institutions": [
            {"country_code": "CN", "display_name": "Peking University"},
            {"country_code": "US", "display_name": "Cornell University"},
        ]
    }
    assert enrich_country._current_country(pair, "Cornell University") == "US"
    assert enrich_country._current_country(pair, "") is None
    assert enrich_country._current_country({}, "Peking University") is None
    q = "找中国被引超过99999999次的呼吸专家"
    assert facets.parse(q)["cites_min"] == 99999999
    assert not evidence.relevant(q, "profile", [{"pid": 527}])
    assert not agent_llm._run_tool("find_expert", {"query": "asthma"}, "", "", orig=q)["items"]
    with closing(db.connect()) as c, c:
        c.execute("UPDATE people SET country='GB', country_src=NULL WHERE pid=527")
    monkeypatch.setattr(enrich_country, "_fetch", lambda _: [])
    assert enrich_country.run(log=lambda *_: None)["filled"] == 0
    with closing(db.connect()) as c:
        assert c.execute("SELECT country FROM people WHERE pid=527").fetchone()[0] == "GB"


def test_faceted_answer_honors_explicit_sort_and_list_size():
    from app import facets

    query = "中国的呼吸科专家中被引最多的前6位"
    f = facets.parse(query)
    assert f["limit"] == 6
    ev = agent.tool_find_expert(query)
    counts = [p["cited_by_count"] for p in ev["items"]]
    assert counts and counts == sorted(counts, reverse=True)
    result = agent.compose_node({"evidence": [ev]})
    assert "排序=cites" not in result["answer"] and "机构位于中国" in result["answer"]
    assert len(result["citations"]) == min(6, len(counts))
