"""Offline acceptance tests for the browser, model and tenant boundaries."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import httpx
import pytest

from app import (
    agent,
    agent_llm,
    api,
    coauthorship,
    config,
    evidence,
    llm,
    quota,
    sample,
    session_memory,
    tenant,
    tenant_admin,
    usage,
    user_auth,
    user_memory,
)


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    from app import obs

    monkeypatch.setattr(obs, "_counters", {})
    monkeypatch.setattr(obs, "_latency_sum", 0.0)
    monkeypatch.setattr(obs, "_latency_count", 0)
    for k in (
        "ST_READ_KEY",
        "ST_ADMIN_KEY",
        "ST_USER_TOKEN_SECRET",
        "ST_READ_AUTH",
        "ST_MONTHLY_BUDGET_USD",
        "ST_TENANT_MONTHLY_BUDGET_USD",
        "ANYSEARCH_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ST_CHAT_ENGINE", "classic")
    monkeypatch.setenv("ST_CHAT_BURST", "100")
    monkeypatch.setenv("ST_AUTO_EXPAND", "0")
    monkeypatch.setattr(tenant, "TENANT_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(user_memory, "MEM_DB", tmp_path / "mem.db")
    monkeypatch.setattr(session_memory, "CTX_DB", tmp_path / "session.db")
    api._RATE.clear()
    yield
    api._RATE.clear()


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test")


def request(path, **kwargs):
    async def send():
        async with client() as c:
            return await c.request("POST" if "json" in kwargs else "GET", path, **kwargs)

    return asyncio.run(send())


def events(response):
    assert response.status_code == 200
    return [
        (lines[0][7:], json.loads(lines[1][6:]))
        for frame in response.text.strip().split("\n\n")
        if (lines := frame.splitlines())
    ]


def test_snapshot_counts_from_independent_signatures():
    with closing(sqlite3.connect(f"file:{config.DEMO_PATH.as_posix()}?mode=ro&immutable=1", uri=True)) as src:
        with closing(sqlite3.connect(":memory:")) as db:
            src.backup(db)
            assert sample.rebuild_counts(db) == 403
            assert db.execute("SELECT SUM(works_count) FROM people").fetchone()[0] == 2827
            assert (
                db.execute("SELECT weight FROM edges WHERE a=493 AND b=527 AND kind='coauthor'").fetchone()[0]
                == 53
            )


@pytest.mark.parametrize("a,b,count", [(36171, 36177, 22), (493, 527, 53)])
def test_coauthorship_has_verifiable_pages(a, b, count):
    data = coauthorship.shared(a, b, limit=12)
    works = data["works"] + coauthorship.shared(b, a, offset=12, limit=200)["works"]
    assert count == data["total"] == len({w["wid"] for w in works}) == len(works)
    assert all({a, b}.issubset(w["authors"]) for w in works)
    result = agent.tool_relation(pid_a=a, pid_b=b)["items"][0]
    assert result["shared"] == count and result["direct"]
    if a == 36171:
        assert 8030 in {w["wid"] for w in works}
        assert sum(w["year"] == 2020 for w in works) == 4


def test_work_detail_matches_citation_directions():
    data = request("/work/8030").json()
    assert data["work"]["doi"].lower().endswith("nejmoa1700228")
    assert {36171, 36177}.issubset(a["pid"] for a in data["authors"])
    assert data["refs_in_corpus"] == request("/work/8030/citations").json()["total"] == 4
    assert data["cited_by_in_corpus"] == request("/work/8030/cited-by").json()["total"] == 2


def test_same_name_requires_disambiguation():
    r = request("/chat", json={"q": "介绍陈荣昌", "sid": "same-name"}).json()
    assert {c["id"] for c in r["citations"]} == {505, 36096}
    assert "同名" in r["answer"]
    assert agent._resolve_person(None, "Unlisted Zhong") is None


@pytest.mark.parametrize("topic", ["慢阻肺", "哮喘", "肺癌", "免疫学"])
def test_chinese_queries_use_the_same_vocabulary(topic):
    for kind in ("people", "works"):
        data = request("/search", params={"q": topic, "kind": kind, "mode": "bm25"}).json()
        assert data["items"] and data["query"] == topic


def test_sse_memory_completion_and_explicit_topic_priority():
    def ask(q):
        frames = events(
            request("/chat", headers={"Accept": "text/event-stream"}, json={"q": q, "sid": "s", "uid": "u"})
        )
        assert [k for k, _ in frames].count("done") == 1
        assert frames[-1][0] == "done"
        return frames[-1][1]

    assert ask("我研究哮喘")["memory"]
    assert user_memory.facts("u")[0]["value"] == "哮喘"
    assert ask("找量子光学专家")["refused"]
    assert "停用" in ask("停用我的研究方向和领域")["answer"]
    assert not user_memory.facts("u")


def test_model_cannot_write_without_disclosure():
    for prompt in ("", "介绍钟南山", "我研究哮喘"):
        out = agent_llm._run_tool("remember", {"key": "topic", "value": "肺癌"}, "u", "s", orig=prompt)
        assert out.get("error")
    assert not user_memory.facts("u")


def test_shared_request_preflight_blocks_expensive_round(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: True)
    call = Mock(side_effect=AssertionError("budget bypass"))
    monkeypatch.setattr(llm, "chat_with_tools", call)
    monkeypatch.setattr(llm, "chat_text", call)
    r = agent_llm.run("介绍钟南山", budget_usd=0)
    assert r["refused"] and r["finish_reason"] == "budget"
    call.assert_not_called()


def model_call(name, args, n=1):
    return {
        "ok": True,
        "message": {
            "tool_calls": [
                {"id": str(i), "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                for i in range(n)
            ]
        },
        "cost_usd": 0.001,
        "usage": {"completion_tokens": 10},
    }


def test_tool_batch_is_clipped_and_no_draft_escapes(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "chat_with_tools", lambda *a, **kw: model_call("profile", {"pid": 527}, 7))

    def finish(messages, **kw):
        assert len([m for m in messages if m["role"] == "tool"]) == 4
        assert len(next(m for m in messages if m["role"] == "assistant")["tool_calls"]) == 4
        return {"ok": True, "text": "钟南山", "usage": {"completion_tokens": 3}, "cost_usd": 0.002}

    monkeypatch.setattr(llm, "chat_text", finish)
    drafts = []
    r = agent_llm.run("介绍钟南山", on_delta=drafts.append)
    assert r["cost_usd"] == 0.003 and len(r["steps"]) == 4
    assert r["usage"]["completion_tokens"] == 13 and not drafts
    assert r["evidence_strength"] != "high"


def test_irrelevant_records_do_not_allow_model_answer(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: True)
    model = Mock(
        side_effect=[
            model_call("works", {"query": "asthma"}),
            {"ok": True, "message": {"content": "未经核验的断言"}},
        ]
    )
    monkeypatch.setattr(llm, "chat_with_tools", model)
    r = agent_llm.run("找量子光学论文")
    assert r["refused"] and not r["citations"] and "未经核验" not in r["answer"]
    assert r["evidence"][0]["filtered"] > 0


def test_citation_links_survive_tool_serialization():
    record = agent.tool_citations(wid=8030)
    row = json.loads(evidence.tool_message("citations", record, agent_llm._RESULT_FIELDS))["items"][0]
    assert row["wid"] == 8030 and row["refs"][0]["ref_wid"] and row["cited_by"][0]["wid"]


def test_budgeted_requests_fail_closed_on_ledger_error(monkeypatch):
    monkeypatch.setenv("ST_MONTHLY_BUDGET_USD", "10")
    monkeypatch.setattr(usage, "writable", lambda: False)
    assert quota.check("u")["blocked"]
    assert request("/chat", json={"q": "测试", "uid": "u"}).status_code == 503


def test_public_identity_and_parallel_tools(monkeypatch):
    monkeypatch.setattr(api, "PUBLIC", True)
    monkeypatch.setenv("ST_USER_TOKEN_SECRET", "t" * 44)
    monkeypatch.setenv("ST_READ_AUTH", "1")
    monkeypatch.setenv("ST_READ_KEY", "r" * 44)
    monkeypatch.setenv("ST_PARALLEL_EXEC", "1")
    monkeypatch.setenv("ST_CHAT_ENGINE", "llm")
    monkeypatch.setattr(llm, "configured", lambda: True)
    for tid in ("north", "south"):
        tenant_admin.create(tid, from_demo=True)

    def model(messages, *a, **kw):
        if any(m["role"] == "tool" for m in messages):
            return {"ok": True, "message": {"content": "钟南山"}}
        return model_call("profile", {"pid": 527}, 2)

    monkeypatch.setattr(llm, "chat_with_tools", model)
    seen = []
    original = agent_llm._run_tool

    def traced(name, args, uid, sid, orig):
        tid = tenant.get_current()
        seen.append((tid, usage.get_uid(), sid, str(tenant.current_db_path())))
        usage.record("offline", 5, 1, 0.001)
        return original(name, args, uid, sid, orig)

    monkeypatch.setattr(agent_llm, "_run_tool", traced)

    async def exercise():
        async with client() as c:

            async def turn(tid, uid, stream):
                headers = {"X-API-Key": "r" * 44, "X-User-Token": user_auth.issue(uid, tenant_id=tid)}
                if stream:
                    headers["Accept"] = "text/event-stream"
                r = await c.post(
                    "/chat",
                    headers=headers,
                    json={"uid": "ignored", "sid": "same", "q": "结合研究方向和代表作分析钟南山的学术经历"},
                )
                assert r.status_code == 200
                final = events(r)[-1][1] if stream else r.json()
                assert final["answer"] == "钟南山" and final["engine"] == "llm"

            await asyncio.gather(turn("north", "u", True), turn("south", "u", False))
            await turn("north", "other", False)

    asyncio.run(exercise())
    assert len(seen) == 6
    assert len({sid for _, _, sid, _ in seen}) == 3
    for tid, uid, sid, path in seen:
        assert path == str(tenant.db_path(tid))
        token = tenant.set_current(tid)
        try:
            assert usage.spent(uid) == pytest.approx(0.002)
            assert session_memory.count(sid) == 2
        finally:
            tenant.reset(token)


def test_public_read_admin_and_chat_boundaries(monkeypatch):
    monkeypatch.setattr(api, "PUBLIC", True)
    monkeypatch.setenv("ST_USER_TOKEN_SECRET", "t" * 44)
    monkeypatch.setenv("ST_READ_AUTH", "1")
    monkeypatch.setenv("ST_READ_KEY", "r" * 44)
    headers = {"X-API-Key": "r" * 44, "X-User-Token": user_auth.issue("u")}
    assert request("/").headers["x-frame-options"] == "DENY"
    assert request("/people").status_code == 401
    assert request("/people", headers=headers).status_code == 200
    assert request("/metrics", headers=headers).status_code == 403
    assert request("/chat?q=demo", headers=headers).status_code == 405
    assert request("/chat", headers=headers, json={"q": "我研究哮喘"}).json()["memory"]
    assert user_memory.facts("u")[0]["value"] == "哮喘"
    assert (
        request("/memory/facts?uid=u", headers={**headers, "X-User-Token": user_auth.issue("v")}).json()[
            "items"
        ]
        == []
    )


def test_profile_alone_does_not_prove_joint_publications(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(
        llm,
        "chat_with_tools",
        Mock(
            side_effect=[
                model_call("profile", {"pid": 527}),
                {"ok": True, "message": {"content": "两人共著了 999 篇。"}},
            ]
        ),
    )
    r = agent_llm.run("关伟杰和钟南山有哪些共同论文？")
    assert r["refused"] and "999" not in r["answer"] and not r["citations"]


def test_named_works_require_author_and_title():
    r = request("/chat", json={"q": "钟南山发表过哪些关于哮喘的论文", "sid": "test-papers"}).json()
    assert r["citations"]
    for c in r["citations"]:
        data = request(f"/work/{c['id']}").json()
        assert 527 in {a["pid"] for a in data["authors"]}
        assert "asthma" in data["work"]["title"].lower()
    out = agent_llm._run_tool("works", {"pid": 527, "query": "哮喘"}, "u", "s")
    assert out["author"] == "钟南山" and out["items"]


def test_invalid_article_ids_and_unrelated_titles():
    assert agent.tool_citations("9" * 100)["count"] == 0
    assert agent.tool_citations("Tiotropium completely unrelated title")["count"] == 0
    assert agent.tool_works("论文 8030")["items"][0]["wid"] == 8030


def test_memory_turns_and_sse_skip_global_answer_cache(monkeypatch):
    from app import qa_cache

    lookup = Mock(side_effect=AssertionError("personalized cache"))
    monkeypatch.setattr(qa_cache, "get", lookup)
    for value in ("first", "second"):
        frames = events(
            request(
                "/chat",
                headers={"Accept": "text/event-stream"},
                json={"sid": value, "uid": "user", "q": "论文 8030 引用了哪些论文？"},
            )
        )
        final = frames[-1][1]
        assert not final["cached"] and not final["refused"]
        assert "".join(data["t"] for k, data in frames if k == "token") == final["answer"]
    lookup.assert_not_called()


def test_verified_relation_does_not_need_second_round(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: True)
    model = Mock(return_value=model_call("relation", {"pid_a": 36171, "pid_b": 36177}))
    monkeypatch.setattr(llm, "chat_with_tools", model)
    r = agent_llm.run("周玉民和冉丕鑫的关系")
    assert model.call_count == 1 and "22" in r["answer"] and not r["refused"]
    assert any(c["kind"] == "work" for c in r["citations"])


@pytest.mark.parametrize(
    "q",
    [
        "钟南山和关伟杰是否有合作？",
        "能帮忙查一下关伟杰与钟南山的共同论文吗？",
        "请问关伟杰和钟南山曾经共同发表过哪些论文",
    ],
)
def test_pair_phrasing_keeps_both_people(q):
    r = request("/chat", json={"q": q, "sid": "natural"}).json()
    assert r["relation"]["shared"] == 53
    assert {r["relation"]["a"], r["relation"]["b"]} == {493, 527}


def test_topic_mismatch_is_checked_even_if_model_uses_profile(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(
        llm,
        "chat_with_tools",
        Mock(
            side_effect=[
                model_call("profile", {"pid": 527}),
                {"ok": True, "message": {"content": "无证据的推荐"}},
            ]
        ),
    )
    r = agent_llm.run("找量子光学专家")
    assert r["refused"] and not r["citations"]


def test_missing_second_person_does_not_become_top_neighbors():
    r = request("/chat", json={"q": "钟南山和不存在学者的关系", "sid": "other"}).json()
    assert r["refused"] and not r.get("citations")


@pytest.fixture
def conversation(tmp_path, monkeypatch):
    from app import context

    monkeypatch.setattr(context, "CTX_DB", tmp_path / "thread-context.db")

    def send(q, sid="active", uid="reader", stream=False):
        headers = {"Accept": "text/event-stream"} if stream else {}
        res = request("/chat", headers=headers, json={"sid": sid, "uid": uid, "q": q})
        assert res.status_code == 200
        return events(res)[-1][1] if stream else res.json()

    return send


def test_profile_collaborators_and_ordinal(conversation):
    conversation("介绍钟南山")
    second = conversation("他的合作者有哪些？", stream=True)
    assert second["context_label"] == "钟南山" and "关伟杰" in second["answer"]
    first = conversation("第一位是谁？")
    assert first["citations"][0]["id"] == 493
    assert "关伟杰" in first["answer"]
    assert conversation("他和钟南山有合作吗？")["relation"]["shared"] == 53


@pytest.mark.parametrize(
    "prompt, pid",
    [
        ("钟南山是谁", 527),
        ("请问，钟南山院士是谁？", 527),
        ("钟南山 是哪位？", 527),
        ("钟 南 山 是 谁？", 527),
        ("介绍一下钟南山", 527),
        ("帮我介绍一下钟南山教授吧", 527),
        ("WHO IS Nanshan Zhong?", 527),
        ("nanshan zhong", 527),
        ("冉丕鑫的个人简介", 36177),
        ("周玉民是谁？", 36171),
    ],
)
def test_exact_name_is_independent_of_tool_selection(conversation, monkeypatch, prompt, pid):
    monkeypatch.setenv("ST_CHAT_ENGINE", "llm")
    monkeypatch.setattr(llm, "configured", lambda: True)
    model = Mock(side_effect=AssertionError("unexpected model lookup"))
    monkeypatch.setattr(llm, "chat_with_tools", model)
    profile = conversation(prompt)
    assert not profile["refused"] and profile["citations"][0]["id"] == pid
    assert profile["engine"] == "classic" and profile["evidence"][0]["tool"] == "profile"
    assert all(c["kind"] == "work" for c in profile["citations"][1:])
    for c, work in zip(profile["citations"][1:], profile["evidence"][0]["items"][0]["works"]):
        assert (c["label"], c["year"], c["venue"]) == (work["title"], work["year"], work["venue"])
    stream = conversation(prompt, stream=True)
    assert stream["answer"] == profile["answer"] and stream["cost_usd"] == 0
    assert conversation("他的合作者有哪些？")["evidence"][0]["anchor"]["pid"] == pid
    model.assert_not_called()


def test_exact_name_without_session_and_ambiguous_selection(conversation, monkeypatch):
    monkeypatch.setenv("ST_CHAT_ENGINE", "llm")
    monkeypatch.setattr(llm, "configured", lambda: True)
    model = Mock(side_effect=AssertionError("unexpected model lookup"))
    monkeypatch.setattr(llm, "chat_with_tools", model)
    r = request("/chat", json={"q": "钟南山是谁？"}).json()
    assert not r["refused"] and r["citations"][0]["id"] == 527
    conversation("介绍钟南山")
    choices = conversation("陈荣昌是谁")
    assert choices["finish_reason"] == "clarify"
    assert [p["id"] for p in choices["citations"]] == [505, 36096]
    assert conversation("第二位")["citations"][0]["id"] == 36096
    assert conversation("他是谁")["citations"][0]["id"] == 36096
    for prompt in ("林甲乙是谁", "Who is Unlisted Zhong?"):
        missing = conversation(prompt)
        assert missing["refused"] and not missing["citations"]
        assert conversation("他是谁")["finish_reason"] == "clarify"
    model.assert_not_called()


def test_coauthor_counts_match_profiles_and_signature_lists(conversation):
    for pid in (527, 36171):
        profile = request(f"/people/{pid}").json()
        listing = conversation(profile["name_zh"] + "有哪些合作者？")
        items = listing["evidence"][0]["items"]
        assert items and items == profile["collaborators"][:8]
        for p in items:
            assert p["weight"] == coauthorship.shared(pid, p["pid"], limit=1)["total"]
            assert p["weight"] > 0


def test_shortcuts_do_not_swallow_other_intents(conversation):
    from app import dialogue

    for prompt in (
        "介绍一下大语言模型",
        "钟南山和关伟杰有哪些共同论文？",
        "钟南山发表的哮喘论文有哪些？",
        "介绍一下钟南山的最新研究进展",
        "钟南山的导师是谁？",
        "对比周玉民和冉丕鑫",
        "他是谁？",
    ):
        assert dialogue.lookup(prompt) is None
    assert conversation("钟南山的研究方向是什么？")["evidence"][0]["tool"] == "research_area"
    assert conversation("钟南山有哪些代表作？")["evidence"][0]["tool"] == "works"
    assert conversation("他的合作者有哪些？")["context_label"] == "钟南山"


def test_author_and_topic_checks_are_independent(monkeypatch):
    query = "结合钟南山的库内代表作和研究方向，概括他的主要研究主题，列出一篇相关论文。"
    assert evidence.author_request(query) == (527, "")
    assert evidence.author_request("钟南山发表过哪些关于哮喘的论文") == (527, "哮喘")
    assert evidence.author_request("钟南山与冉丕鑫的共著论文")[0] is None
    signed = agent.tool_works(pid=527, query="covid")["items"][0]
    with closing(agent.connect()) as c:
        other = dict(
            c.execute(
                """SELECT wid,title FROM works WHERE lower(title) LIKE '%covid%'
               AND wid NOT IN (SELECT wid FROM work_authors WHERE pid=527) LIMIT 1"""
            ).fetchone()
        )
    assert evidence.relevant(query, "works", [signed, other]) == [signed]
    assert evidence.relevant("钟南山有哪些关于COVID的论文", "works", [signed, other]) == [signed]
    assert not evidence.relevant("钟南山有哪些关于量子光学的论文", "works", [signed])
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(
        llm,
        "chat_with_tools",
        Mock(
            side_effect=[
                model_call("works", {"query": "代表作", "pid": 36177}),
                {"ok": True, "message": {"content": "收录论文如下。"}},
            ]
        ),
    )
    r = agent_llm.run(query)
    assert not r["refused"] and r["evidence"][0]["author"] == "钟南山"
    assert r["citations"] and r["citations"][0]["kind"] == "work"


def test_model_cites_papers_mentioned_from_profile():
    profile = agent.tool_profile(pid=527)
    paper = profile["items"][0]["works"][0]
    answer = "代表作包括《" + paper["title"].upper() + "》。"
    cites = agent_llm._citations([profile, profile], answer)
    assert [(r["kind"], r["id"]) for r in cites] == [("person", 527), ("work", paper["wid"])]
    assert cites[1]["label"] == paper["title"]
    assert len(agent_llm._citations([profile], "介绍学者")) == 1


def test_no_tool_call_does_not_claim_an_empty_database(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "chat_with_tools", lambda *a, **kw: {"ok": True, "message": {"content": "瞎猜"}})
    r = agent_llm.run("帮我分析一下两个方向的交叉潜力")
    assert r["refused"] and not r["citations"]
    assert "没有完成资料检索" in r["answer"] and "瞎猜" not in r["answer"]


def test_ordered_shortlist_and_new_topic(conversation):
    initial = conversation("找研究慢阻肺的专家")
    assert len(initial["citations"]) > 1
    ambiguous = conversation("他有哪些代表作？")
    assert ambiguous["finish_reason"] == "clarify"
    assert conversation("第一位的研究方向是什么？")["citations"][0]["id"] == initial["citations"][0]["id"]
    assert conversation("他有哪些代表作？")["citations"][0]["kind"] == "work"
    assert conversation("那第二位呢？")["citations"][0]["id"] == initial["citations"][1]["id"]
    assert conversation("找量子光学专家")["refused"]
    assert conversation("他的代表作有哪些？")["finish_reason"] == "clarify"


def test_pair_to_year_to_authors_and_article(conversation):
    conversation("周玉民和冉丕鑫有哪些共著论文？", stream=True)
    r = conversation("他们哪年合作最多？")
    assert "2020" in r["answer"] and len(r["citations"]) == 4
    assert all(c["year"] == 2020 for c in r["citations"])
    assert r["citations"][0]["id"] == 8088
    assert len(conversation("2020年的呢？")["citations"]) == 4
    authors = conversation("第一篇有哪些作者？")
    assert {36171, 36177}.issubset(c["id"] for c in authors["citations"])
    refs = conversation("这篇论文被谁引用？", stream=True)
    assert refs["context_label"] == "论文 #8088"
    assert "COVID-19" in refs["answer"]
    assert conversation("这篇论文的摘要呢？")["citations"][0]["id"] == 8088


def test_separate_conversations_and_timeout(conversation, monkeypatch):
    from app import context

    conversation("介绍钟南山")
    for sid, uid in [("other", "reader"), ("active", "another-reader")]:
        assert conversation("他的研究方向是什么？", sid, uid)["finish_reason"] == "clarify"
    assert conversation("他的研究方向是什么？")["context_label"] == "钟南山"
    with context.connect() as c:
        c.execute("UPDATE chat_ctx SET ts=0")
    assert conversation("他有哪些代表作？")["finish_reason"] == "clarify"


def test_article_pronoun_bypasses_reviewer_task(conversation):
    conversation("论文 8030 引用了哪些论文？")
    r = conversation("这篇论文是谁写的？")
    assert r["context_label"] == "论文 #8030" and "周玉民" in r["answer"]
    assert "尽调报告" not in r["answer"]
    assert conversation("这篇论文引用了哪些论文？")["citations"][0]["id"] == 8030
