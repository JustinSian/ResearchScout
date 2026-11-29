"""Security boundaries are exercised through ASGI, including the real SSE worker."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from app import api


@pytest.fixture(autouse=True)
def security_env(monkeypatch):
    for name in ("ST_API_KEY", "ST_ADMIN_KEY", "ST_READ_KEY", "ST_READ_AUTH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ST_CHAT_BURST", "3")
    monkeypatch.setenv("ST_CHAT_RPM", "0")
    api._RATE.clear()
    yield
    api._RATE.clear()


def request(method, path, **kwargs):
    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app),
                                     base_url="http://test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(call())


def test_stream_burst_limits_actual_agent_calls(monkeypatch):
    from app import agent_llm, qa_cache
    monkeypatch.setattr(qa_cache, "get", lambda *args: None)
    monkeypatch.setattr(qa_cache, "put", lambda *args: False)
    monkeypatch.setattr(agent_llm, "enabled", lambda: True)
    chat = Mock(return_value={"ok": True, "answer": "done", "citations": []})
    monkeypatch.setattr(agent_llm, "chat", chat)
    responses = [request("GET", "/chat/stream?q=test") for _ in range(4)]
    assert [r.status_code for r in responses] == [200, 200, 200, 429]
    assert chat.call_count == 3


def test_chat_prefix_middleware_and_single_charge(monkeypatch):
    monkeypatch.setattr(api, "_timed_supervise", lambda *args: {"answer": "done"})
    monkeypatch.setattr(api.app.router, "routes", list(api.app.router.routes))
    api.app.add_api_route("/chat/future", lambda: {"ok": True})
    responses = [request("GET", "/chat?q=test") for _ in range(3)]
    assert [r.status_code for r in responses] == [200, 200, 200]
    assert request("GET", "/chat/future").status_code == 429
    assert request("GET", "/health").status_code == 200
    assert request("GET", "/").status_code == 200


def test_rate_eviction_preserves_other_exhausted_buckets(monkeypatch):
    monkeypatch.setattr(api, "_RATE_MAX", 3)
    monkeypatch.setenv("ST_CHAT_BURST", "1")
    for ip in ("old", "busy", "third"):
        assert api._chat_allow(ip)
    assert not api._chat_allow("busy")   # Touching it keeps it recent.
    assert api._chat_allow("new")
    assert "old" not in api._RATE
    assert not api._chat_allow("busy"), "inserting another IP must not refill existing buckets"
    assert len(api._RATE) == 3
    # Eviction deliberately trades precision for bounded memory (>10k distinct IPs).
    assert api._chat_allow("old"), "an evicted IP intentionally starts with a fresh bucket"
    assert len(api._RATE) == 3


@pytest.mark.parametrize("path", ["/task?q=test", "/feedback?q=test&rating=up"])
def test_task_feedback_admin_boundary(monkeypatch, path):
    work = Mock(return_value={"tid": "test", "report_path": "test"})
    monkeypatch.setattr(api, "run_task", work)
    monkeypatch.setattr(api, "get_task", lambda *args: {})
    monkeypatch.setattr(api, "vfs_read", lambda *args: "report")
    assert request("POST", path).status_code == 503
    assert not work.called
    monkeypatch.setenv("ST_ADMIN_KEY", "admin-test-only")
    assert request("POST", path).status_code == 403
    assert request("POST", path, headers={"X-API-Key": "admin-test-only"}).status_code == 200


def test_all_non_get_routes_have_admin_dependency():
    def dependencies(node):
        return {node.call} | {call for child in node.dependencies for call in dependencies(child)}
    for route in api.app.routes:
        if not getattr(route, "methods", None):
            continue
        if route.methods - {"GET", "HEAD", "OPTIONS"} and route.path != "/chat":
            assert api.require_key in dependencies(route.dependant), route.path


@pytest.mark.parametrize("path,payload", [("/review/decide?pid=1&decision=accept", None),
                                         ("/model/config", {})])
def test_read_key_cannot_manage_but_admin_can(monkeypatch, path, payload):
    from app import model_config
    monkeypatch.setattr(api, "decide", lambda *args, **kwargs: {"ok": True})
    monkeypatch.setattr(model_config, "save", lambda *args: {})
    monkeypatch.setattr(model_config, "apply", lambda *args: None)
    monkeypatch.setattr(model_config, "status", lambda: {})
    monkeypatch.setenv("ST_READ_AUTH", "1")
    monkeypatch.setenv("ST_READ_KEY", "read-test-only")
    monkeypatch.setenv("ST_ADMIN_KEY", "admin-test-only")
    assert request("POST", path, json=payload, headers={"X-API-Key": "read-test-only"}).status_code == 403
    assert request("POST", path, json=payload, headers={"X-API-Key": "admin-test-only"}).status_code == 200


def test_legacy_admin_rotation_and_new_admin_precedence(monkeypatch):
    monkeypatch.setenv("ST_API_KEY", "legacy-test-only")
    api.require_key("legacy-test-only")
    monkeypatch.setenv("ST_ADMIN_KEY", "admin-test-only")
    api.require_key("admin-test-only")
    with pytest.raises(api.HTTPException) as error:
        api.require_key("legacy-test-only")
    assert error.value.status_code == 403
    monkeypatch.setenv("ST_ADMIN_KEY", "rotated-test-only")
    with pytest.raises(api.HTTPException):
        api.require_key("admin-test-only")
    api.require_key("rotated-test-only")


def test_read_auth_status_and_missing_read_configuration(monkeypatch):
    monkeypatch.setenv("ST_READ_AUTH", "1")
    assert request("GET", "/people").status_code == 503
    monkeypatch.setenv("ST_READ_KEY", "read-test-only")
    assert request("GET", "/people").status_code == 401
    assert request("GET", "/people", headers={"X-API-Key": "read-test-only"}).status_code == 200
    assert request("GET", "/status").json()["read_auth"] is True


def test_browser_only_keeps_and_sends_read_credentials():
    node = shutil.which("node")
    if not node:
        if os.environ.get("CI"):
            pytest.fail("CI must install Node.js; browser credential checks cannot be skipped")
        pytest.skip("Node.js is needed to execute the browser credential boundary")
    html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text(encoding="utf-8")
    class ElementIds(HTMLParser):
        ids = []

        def handle_starttag(self, tag, attrs):
            self.ids.extend(value for name, value in attrs if name == "id")

    parser = ElementIds()
    parser.feed(html)
    assert parser.ids.count("msave") == parser.ids.count("msave_model") == 1
    assert "mkeyauth" not in html
    start = html.index("(function(){\n  const orig = window.fetch;")
    wrapper = html[start:html.index("})();", start) + len("})();")]
    start = html.index("function readEventStream(url){")
    stream_helper = html[start:html.index("window.addEventListener('unhandledrejection'", start)]
    admin_helper = html[html.index("function adminOnly(){"):start]
    bindings = "\n".join(re.findall(r"^\$\('#(?:msave|msave_model|mtest)'\)\.onclick = adminOnly;$", html, re.M))
    script = r'''
      const assert = require('node:assert/strict');
      const store = new Map([['st_key','old-admin-test-only'], ['st_read_key','read-test-only']]);
      global.localStorage = {getItem:k=>store.get(k), setItem:(k,v)=>store.set(k,v), removeItem:k=>store.delete(k)};
      const calls = [];
      global.window = {fetch:async (url,init)=>{
        calls.push(init);
        return url === '/chat/stream' ? new Response('event: token\ndata: {"t":"ok"}\n\nevent: done\ndata: {}\n\n') : {status:200};
      }};
      global.prompt = ()=>{throw new Error('must not prompt for admin');};
      const toasts = [];
      global.toast = message=>toasts.push(message);
    ''' + "const elements = new Map(" + json.dumps(parser.ids) + r'''.map(id=>[id,{}]));
      const $ = selector=>elements.get(selector.slice(1));
    ''' + admin_helper + bindings + wrapper + stream_helper + r'''
      global.fetch = window.fetch;
      (async ()=>{
        await window.fetch('/people');
        assert.equal(calls.at(-1).headers.get('X-API-Key'), 'read-test-only');
        await window.fetch('/model/config', {method:'POST'});
        assert.equal(calls.at(-1).headers.get('X-API-Key'), null);
        await window.fetch('/model/config', {method:'POST',headers:{'X-API-Key':'read-test-only'}});
        assert.equal(calls.at(-1).headers.get('X-API-Key'), null);
        assert.equal(store.has('st_key'), false);
        for (const id of ['msave', 'msave_model', 'mtest']) {
          assert.equal(typeof elements.get(id).onclick, 'function');
          elements.get(id).onclick();
          assert.ok(toasts.at(-1).includes('curl -X POST'));
          assert.ok(toasts.at(-1).includes('$ST_ADMIN_KEY'));
        }
        let token;
        await new Promise((resolve,reject)=>{
          const stream = readEventStream('/chat/stream');
          stream.addEventListener('token', event=>{token=JSON.parse(event.data).t;});
          stream.addEventListener('done', ()=>{stream.close();resolve();});
          stream.onerror = reject;
        });
        assert.equal(token, 'ok');
        assert.equal(calls.at(-1).headers.get('X-API-Key'), 'read-test-only');
      })().catch(error=>{console.error(error.message);process.exitCode=1;});
    '''
    result = subprocess.run([node, "-e", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "localStorage.getItem('st_key')" not in html
    assert "localStorage.setItem('st_key'" not in html
