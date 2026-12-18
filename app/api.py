"""ResearchScout FastAPI 入口：搜索 / 画像 / 图谱 / 复核 / Agent。

安全边界（M5 审计后确定）：
- 读接口公开（这是演示站的卖点）；
- **写接口必须带 X-API-Key**：`/review/decide` 能把候选直接发布进知识库，
  无鉴权等于任何人都能投毒；
- /docs /openapi.json 默认关闭（公网部署时它们等于攻击面清单）。
"""
from __future__ import annotations

import json
import hmac
import hashlib
from pydantic import BaseModel, Field
import os
import time
from collections import OrderedDict
from pathlib import Path
from threading import Lock

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.agent import answer as agent_answer
from app.experts import hero as experts_hero, top_experts
from app.labels import label_inst, label_topic
from app.graph_analytics import (community_of, institution_graph, shortest_path)
from app.dossiers import dossier as get_dossier, dossiers_summary
from app import hooks, memory
from app import user_auth
from app import tenant
from app import obs
from app import audit as audit_chain
from app import quota, usage
from app import tenant_admin
from app import facets as facet_mod
from app import institutions as inst_mod
from app import venues as venue_mod
from app.onboard import welcome as chat_welcome
from app.zh_names import missing as zh_missing, set_name_zh
from app.skills import list_skills, load_skill
from app.harness import get_task, list_tasks, run as run_task, vfs_read
from app.health import trust_health
from app.supervisor import run as supervise
from app.import_orgs import person_orgs
from app.db import connect, stats
from app.review import decide, list_queue, queue_stats
from app.search import (build_high_expr, count_work_hits, graph_neighbors, parse_topic_groups,
                        pids_by_work_groups,
                        person_profile, search_dense, search_hybrid,
                        search_people, search_works)

PUBLIC = os.getenv("ST_PUBLIC") == "1"
OFFLINE_DEMO = os.getenv("ST_OFFLINE_DEMO") == "1"
if PUBLIC:
    required = ("ST_ADMIN_KEY", "ST_READ_KEY", "ST_USER_TOKEN_SECRET")
    secrets = {os.getenv(k, "").strip() for k in required}
    if (len(secrets) != len(required) or any(len(x) < 32 for x in secrets)
            or os.getenv("ST_READ_AUTH") != "1" or not os.getenv("ST_STATE_DIR")):
        raise RuntimeError("公网模式需要独立强密钥、读鉴权和持久化目录")
_DOCS = os.environ.get("ST_DOCS_ENABLED", "0") == "1"

app = FastAPI(
    title="ResearchScout", version="0.5.0",
    description="学术专家知识库 + 可信采集 + Agent（M1–M5）",
    docs_url="/docs" if _DOCS else None,
    redoc_url="/redoc" if _DOCS else None,
    openapi_url="/openapi.json" if _DOCS else None,
)


# 运行时模型配置：文件 > 环境变量 > 默认。启动时应用一次，之后 /model/config 可热改。
try:
    from app import model_config as _model_cfg
    if not OFFLINE_DEMO:
        _model_cfg.activate()
except Exception:
    pass


WEB_DIR = Path(__file__).resolve().parents[1] / "web"
if WEB_DIR.exists():
    # 静态前端，无构建步骤：直接由 FastAPI 托管
    app.mount("/ui", StaticFiles(directory=str(WEB_DIR), html=True), name="ui")


@app.get("/", include_in_schema=False)
def index():
    f = WEB_DIR / "workbench.html"
    if not f.exists():
        raise HTTPException(status_code=404, detail="前端未部署")
    # no-store：前端改版后用户硬刷新前不会用到旧缓存（曾经因此看到白屏）
    return FileResponse(str(f), headers={"Cache-Control": "no-store"})


# 读 key 可交给浏览器；admin/旧 ST_API_KEY 仅用于受保护的管理操作。
def _admin_key() -> str:
    return os.environ.get("ST_ADMIN_KEY") or os.environ.get("ST_API_KEY", "")


def _key_matches(supplied: str | None, expected: str) -> bool:
    return bool(supplied and expected) and hmac.compare_digest(
        supplied.encode("utf-8"), expected.encode("utf-8"))


# 默认读接口公开；显式打开读鉴权却漏配读 key 时拒绝，避免静默开放。
_READ_OPEN = {"/", "/health", "/status", "/model/status", "/metrics", "/docs", "/openapi.json", "/redoc"}

# P1-7：这些前缀下的写操作会进审计哈希链。
AUDIT_PATHS = ("/model/config", "/model/test", "/rsi/", "/review/", "/library/", "/memory/fact", "/auth/token", "/tenants")


@app.middleware("http")
async def read_auth_middleware(request: Request, call_next):
    key = os.environ.get("ST_READ_KEY", "")
    require = os.environ.get("ST_READ_AUTH") == "1"
    path = request.url.path
    is_open = (path in _READ_OPEN or path.startswith("/ui")
               or path.startswith("/static"))
    # 管理写操作由 require_key 单独鉴权，不能叠加一把读 key。
    if PUBLIC:
        if path in {"/ui", "/ui/", "/ui/index.html"}:
            from fastapi.responses import RedirectResponse
            return RedirectResponse("/")
        is_open = path in {"/", "/health", "/ready"} or path.startswith("/ui/")
        if not is_open and not user_auth.verify(request.headers.get("x-user-token")) and not _valid_admin_key(request.headers.get("x-api-key")):
            return JSONResponse(status_code=401, content={"detail": "需要有效的用户令牌"})
        if path.startswith(("/tasks", "/task/", "/trace/", "/vfs", "/feedback/", "/episodes/", "/audit", "/model/", "/metrics", "/review/", "/rsi/", "/skills", "/library/", "/memory/eval", "/tenants", "/health/history")) and not _valid_admin_key(request.headers.get("x-api-key")):
            return JSONResponse(status_code=403, content={"detail": "仅限管理端"})
    is_read = getattr(request, "method", "GET") in {"GET", "HEAD"} or path in {"/chat", "/chat/stream"}
    if require and not is_open and is_read:
        if not key:
            return JSONResponse(status_code=503, content={"detail": "读鉴权已开启但未配置 ST_READ_KEY"})
        supplied = request.headers.get("x-api-key")
        if not (_key_matches(supplied, key) or _key_matches(supplied, _admin_key())):
            return JSONResponse(status_code=401,
                                content={"detail": "需要 X-API-Key（服务端已开启读鉴权）"})
    return await call_next(request)


@app.middleware("http")
async def browser_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if not path.startswith("/ui/") or path.endswith((".js",".css",".html")):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if path in {"/", "/ui/workbench.html"}:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; base-uri 'none'; "
            "object-src 'none'; form-action 'self'; frame-ancestors 'none'")
    return response

# 每-IP 令牌桶：保护 /chat 的 LLM 账单不被刷爆（单进程，适合单机/小规模部署）。
_RATE: OrderedDict[str, tuple[float, float]] = OrderedDict()
_RATE_MAX = 10_000
_RATE_LOCK = Lock()


def _chat_allow(ip: str) -> bool:
    cap = float(os.environ.get("ST_CHAT_BURST", "10"))
    rpm = float(os.environ.get("ST_CHAT_RPM", "30"))
    now = time.monotonic()
    with _RATE_LOCK:
        tok, last = _RATE.get(ip, (cap, now))
        tok = min(cap, tok + (now - last) * (rpm / 60.0))
        allowed = tok >= 1.0
        _RATE[ip] = (tok - 1.0 if allowed else tok, now)
        _RATE.move_to_end(ip)
        if len(_RATE) > _RATE_MAX:
            _RATE.popitem(last=False)
        return allowed


def _client_ip(request: Request | None) -> str:
    headers = getattr(request, "headers", None) or {}
    if request is not None and os.environ.get("ST_TRUST_PROXY") == "1":
        forwarded = (headers.get("x-forwarded-for") or "").strip()
        if forwarded:
            return forwarded.split(",")[0].strip() or "unknown"
    return (request.client.host if request and request.client else "unknown") or "unknown"


def _rate_key(request: Request | None) -> str:
    """P0-4：优先按令牌绑定的 uid 计数，退回可信 IP。"""
    headers = getattr(request, "headers", None) or {}
    token = headers.get("x-user-token")
    uid = user_auth.verify(token)
    if uid:
        return f"u:{tenant.get_current()}:{uid}" if tenant.get_current() else f"u:{uid}"
    return f"ip:{_client_ip(request)}"


def _quota_gate(uid: str) -> None:
    """P1-2：月度预算硬闸门；soft 只记日志，不拦。"""
    info = quota.check(uid)
    if info.get("blocked"):
        code = 503 if info.get("usage_available") is False else 402
        raise HTTPException(status_code=code, detail=info.get("reason") or "本月预算已用尽")
    if info.get("soft"):
        obs.log("quota_soft", user_spent=info.get("user_spent_usd"),
                tenant_spent=info.get("tenant_spent_usd"))


def _chat_gate(request: Request | None) -> None:
    state = getattr(request, "state", None)
    if state is not None and getattr(state, "chat_rate_checked", False):
        return
    key = _rate_key(request)
    if not _chat_allow(key):
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")
    if state is not None:
        state.chat_rate_checked = True


def _resolve_uid(request: Request | None, uid: str) -> str:
    """P0-3：配置了令牌密钥后，uid 只能来自 X-User-Token，query 不再可信。"""
    headers = getattr(request, "headers", None) or {}
    token = headers.get("x-user-token")
    if token:
        bound = user_auth.verify(token)
        if not bound:
            raise HTTPException(status_code=401, detail="用户令牌无效或已过期")
        usage.set_uid(bound)
        return bound
    if user_auth.enabled() and (uid or "").strip():
        # 允许匿名（uid 为空）只读问答；一旦声称 uid，就必须有令牌。
        raise HTTPException(status_code=401, detail="需要 X-User-Token")
    usage.set_uid(uid)
    return uid


@app.middleware("http")
async def chat_rate_middleware(request: Request, call_next):
    if request.url.path.startswith("/chat"):
        try:
            _chat_gate(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    return await call_next(request)


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    return await obs.middleware(request, call_next)


def _valid_admin_key(raw: str | None) -> bool:
    expected = _admin_key()
    return _key_matches(raw, expected)


@app.middleware("http")
async def audit_middleware(request: Request, call_next):
    response = await call_next(request)
    if (request.method in ("POST", "PUT", "PATCH", "DELETE")
            and request.url.path.startswith(AUDIT_PATHS)):
        actor = "admin" if _valid_admin_key(request.headers.get("x-api-key")) else "denied"
        if request.url.path.startswith("/model/") and _local_model_access(request):
            actor = "model_operator"
        rid = response.headers.get("X-Request-ID") or obs.current_request_id()
        audit_chain.record(request.url.path, actor=actor, status=response.status_code,
                           request_id=rid)
    return response


@app.middleware("http")
async def tenant_middleware(request: Request, call_next):
    """P1-1：从令牌或 X-Tenant-ID 解析租户；令牌里的租户优先且不可被头覆盖。"""
    usage.set_uid("")
    tid = (request.headers.get("x-tenant-id") or "").strip().lower()
    token_tid = ""
    token = request.headers.get("x-user-token")
    if token:
        full = user_auth.verify_full(token)
        if full:
            token_tid = full[1]
    if token_tid:
        if tid and tid != token_tid:
            return JSONResponse(status_code=403, content={"detail": "租户与令牌不匹配"})
        tid = token_tid
    if tid:
        if user_auth.enabled() and not token_tid:
            return JSONResponse(status_code=401, content={"detail": "切换租户需要 X-User-Token"})
        if not tenant.valid(tid) or not tenant.exists(tid):
            return JSONResponse(status_code=404, content={"detail": "租户不存在"})
        tok = tenant.set_current(tid)
    else:
        tok = None
    try:
        return await call_next(request)
    finally:
        if tok is not None:
            tenant.reset(tok)


@app.get("/metrics")
def metrics() -> PlainTextResponse:
    """Prometheus 文本格式；进程内计数，重启归零。"""
    return PlainTextResponse(obs.render())


def require_key(x_api_key: str | None = Header(default=None), request: Request = None) -> None:
    """管理写接口只认 admin；旧 ST_API_KEY 是兼容别名，每次调用重读以支持轮换。"""
    if request and request.url.path in {"/model/config","/model/test"} and _local_model_access(request):
        return
    expected = _admin_key()
    if not expected:
        raise HTTPException(status_code=503, detail="服务未配置 ST_ADMIN_KEY，管理写操作已禁用")
    if not _key_matches(x_api_key, expected):
        raise HTTPException(status_code=403, detail="管理密钥缺失或错误")


def _local_model_access(request):
    secret = os.getenv("ST_MODEL_ACCESS_KEY","")
    return (not PUBLIC and not OFFLINE_DEMO and len(secret) >= 32 and request.client
            and request.client.host in {"127.0.0.1","::1"}
            and request.headers.get("sec-fetch-site") not in {"same-site","cross-site"}
            and _key_matches(request.headers.get("x-model-key"), secret))


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/ready")
def readiness():
    from app import agent_llm
    from contextlib import closing
    try:
        with closing(connect()) as conn:
            # Read a single snapshot. Expansions live in a separate author index.
            counts = conn.execute("""SELECT
                (SELECT count(*) FROM people), (SELECT count(*) FROM works),
                (SELECT count(*) FROM people_fts) + (SELECT count(*) FROM people_fts_exp),
                (SELECT count(*) FROM works_fts),
                NOT EXISTS (SELECT pid FROM people EXCEPT SELECT rowid FROM people_fts
                            EXCEPT SELECT rowid FROM people_fts_exp),
                NOT EXISTS (SELECT wid FROM works EXCEPT SELECT rowid FROM works_fts)""").fetchone()
        ready = all(counts) and counts[:2] == counts[2:4]
        if agent_llm.enabled() or os.getenv("ST_CHAT_ENGINE") == "llm":
            ready = ready and agent_llm.enabled() and usage.writable()
        if PUBLIC:
            from tempfile import TemporaryFile
            with TemporaryFile(dir=os.environ["ST_STATE_DIR"]) as probe:
                probe.write(b"ready")
                probe.flush()
    except Exception:
        ready = False
    return JSONResponse(status_code=200 if ready else 503,
                        content={"status": "ready" if ready else "unavailable"})


@app.get("/collaboration")
def collaboration(a: int = Query(gt=0, le=2**63-1), b: int = Query(gt=0, le=2**63-1),
                  limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
    from app.coauthorship import shared
    try:
        return shared(a, b, limit, offset)
    except (ValueError, LookupError) as exc:
        raise HTTPException(404 if isinstance(exc, LookupError) else 422, str(exc)) from exc


@app.get("/status")
def status() -> dict:
    """聚合健康状态：LLM / 重排模型 / 数据库，供前端与运维一眼定位问题。"""
    from app import llm, model_config, agent_llm, config, discovery
    from app.rerank_ce import available as rerank_available
    out = {
        "engine": "llm" if agent_llm.enabled() else "classic",
        "auto_expand": discovery.enabled(),
        "model_panel": not PUBLIC and not OFFLINE_DEMO and len(os.getenv("ST_MODEL_ACCESS_KEY",""))>=32,
        "user_tokens": user_auth.enabled(), "public": PUBLIC,
        "llm": {"configured": llm.configured(), "model": llm.model(),
                "base_url": llm.base_url()},
        "rerank": {"available": rerank_available()},
        "read_auth": os.environ.get("ST_READ_AUTH") == "1",
        "data": {"demo_db": config.IS_SAMPLE and not tenant.get_current()},
    }
    try:
        from contextlib import closing
        from app.db import connect, get_meta
        with closing(connect()) as c:
            data = out["data"]
            data["people"] = c.execute("SELECT COUNT(*) FROM people").fetchone()[0]
            data["works"] = c.execute("SELECT COUNT(*) FROM works").fetchone()[0]
            data["published"] = c.execute("SELECT COUNT(*) FROM people WHERE status='published'").fetchone()[0]
            state = get_meta(c,"index_state",{})
            data["indexed_works"] = state.get("work_rank",0)
            data["min_signed_papers"] = get_meta(c,"min_signed_papers",0)
            data["published_with_works"] = c.execute(
                "SELECT count(*) FROM people p WHERE p.status='published' AND EXISTS "
                "(SELECT 1 FROM work_authors a WHERE a.pid=p.pid)").fetchone()[0]
            has_vectors = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vectors'").fetchone()
            data["vectors"] = c.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] if has_vectors else 0
            data["indexes_current"] = bool(state and state.get("revision") == get_meta(c,"library_revision",0)
                and data["indexed_works"] == data["works"] and state.get("work_cluster")==data["works"]
                and ("vectors" not in state or state["vectors"]==data["vectors"]==data["works"]+data["published"]))
    except Exception as exc:
        obs.log("index_status_failed", error=type(exc).__name__)
    try:
        if not PUBLIC and not OFFLINE_DEMO:
            out["model_config_source"] = model_config.status().get("source")
        else:
            out["llm"].pop("base_url", None)
    except Exception:
        pass
    return out


@app.get("/model/status")
def model_status() -> dict:
    """当前生效的模型配置（永不返回明文 key）。"""
    from app import model_config
    try:
        return model_config.status()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")


@app.post("/model/config")
def model_set(payload: dict, _: None = Depends(require_key)) -> dict:
    """保存模型配置（写接口）。保存后当前进程立即生效，无需重启。"""
    from app import model_config
    try:
        model_config.activate(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "status": model_config.status()}


@app.post("/model/test")
def model_test(payload: dict | None = None, _: None = Depends(require_key)) -> dict:
    """用当前/给定配置做一次最小真实调用，并探测工具调用能力。"""
    from app import model_config
    try:
        return model_config.test_connection(payload or {})
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/stats")
def get_stats() -> dict:
    conn = connect()
    try:
        return stats(conn)
    finally:
        conn.close()


@app.get("/people")
def people(q: str = Query("", description="关键词，匹配姓名/主题/机构"),
           limit: int = 20,
           status: str | None = "published",
           min_works: int = 2) -> dict:
    if len(q) > 500:
        raise HTTPException(422, "关键词过长")
    if PUBLIC and status != "published":
        raise HTTPException(403, "此接口仅展示已发布的学者")
    limit = min(100, max(1, limit))
    conn = connect()
    try:
        # 多取一些再按 min_works 过滤：单篇作者占样本 80%，默认不当作"专家"
        hits = search_people(q, limit=max(limit * 4, 40), status=status, conn=conn)
        out = []
        for pid, score in hits:
            row = conn.execute(
                "SELECT pid,name,name_zh,last_inst,topics,works_count,cited_by_count,confidence,"
                "headline,source FROM people WHERE pid=?", (pid,)).fetchone()
            if not row or (row["works_count"] or 0) < min_works:
                continue
            out.append({**dict(row), "score": round(score, 4)})
            if len(out) >= limit:
                break
        return {"query": q, "count": len(out), "items": out}
    finally:
        conn.close()


@app.get("/people/{pid:int}")
def person(pid: int):
    data = person_profile(pid)
    if not data:
        raise HTTPException(status_code=404, detail="person not found")
    return data


@app.get("/graph/{pid:int}")
def graph(pid: int, depth: int = 1, max_collaborators: int = 60):
    if depth < 1 or depth > 2:
        raise HTTPException(status_code=400, detail="depth 只支持 1~2")
    data = graph_neighbors(pid, depth=depth)
    # 组织层（某学术图谱来源的"平台/机构"合作）：与前端的虚线节点对应
    data["orgs"] = person_orgs(pid)
    # 高产作者的合作者可以上百人（钟南山有 111 位），全画出来看不清。
    # 按共著权重取前 N 位，同时把总数告诉前端，避免"看起来只有这么点人"的误解。
    nodes, edges = data["nodes"], data["edges"]
    if len(nodes) > max_collaborators + 1:
        weight: dict[int, int] = {}
        for e in edges:
            weight[e["a"]] = weight.get(e["a"], 0) + (e.get("weight") or 1)
            weight[e["b"]] = weight.get(e["b"], 0) + (e.get("weight") or 1)
        center = [n for n in nodes if n.get("depth") == 0]
        rest = sorted([n for n in nodes if n.get("depth") != 0],
                      key=lambda n: -(weight.get(n["pid"], 0)))
        keep = {n["pid"] for n in center + rest[:max_collaborators]}
        data["nodes"] = [n for n in nodes if n["pid"] in keep]
        data["edges"] = [e for e in edges if e["a"] in keep and e["b"] in keep]
        data["truncated"] = {"shown": len(data["nodes"]), "total": len(nodes)}
    return data


@app.get("/work/{wid}")
def work_detail(wid: int) -> dict:
    """论文详情：基本信息 + 库内引用/被引计数 + 所属引用社区（前端论文页用）。"""
    from app import citations as cit

    st = cit.stats(wid)
    if not st.get("found"):
        raise HTTPException(status_code=404, detail=f"本库没有 wid={wid} 的论文")
    from contextlib import closing
    with closing(connect()) as conn:
        row = conn.execute("SELECT doi,openalex_id FROM works WHERE wid=?", (wid,)).fetchone()
        st["work"].update(dict(row))
        st["authors"] = [dict(r) for r in conn.execute(
            "SELECT p.pid,p.name,p.name_zh FROM people p JOIN work_authors a USING(pid) "
            "WHERE a.wid=? ORDER BY a.position,p.pid", (wid,))]
    st["cluster"] = cit.cluster_of(wid, limit=8)
    # 桥接检测：这篇论文是否是"去掉后社区断成几块"的胶水
    try:
        from app import cluster as cl
        st["bridge"] = cl.bridge_status(wid)
    except Exception:
        st["bridge"] = {"is_bridge": False}
    return st


@app.get("/clusters/{cid}/bridges")
def cluster_bridges(cid: int, limit: int = 5) -> dict:
    """某个社区里的桥接论文（割点）：去掉它社区会分裂成几块。"""
    from app import cluster as cl
    return {"cluster_id": cid, "items": cl.bridges(cid, limit=min(max(limit, 1), 50))}


@app.get("/clusters/{cid}/edge-bridges")
def cluster_edge_bridges(cid: int, limit: int = 5) -> dict:
    """社区里边介数最高的边：承载"跨圈流量"的连接（两条路径相连的情形在这里能抓到）。"""
    from app import cluster as cl
    return {"cluster_id": cid,
            "items": cl.edge_bridges(cid, limit=min(max(limit, 1), 50))}


@app.get("/clusters/top")
def clusters_top(limit: int = 10, per_cluster: int = 3) -> dict:
    """最大的引用社区（研究流派）及各社区代表论文。"""
    from app import cluster as cl

    return {"items": cl.top_clusters(limit=min(max(limit, 1), 50),
                                     per_cluster=min(max(per_cluster, 1), 10))}


@app.get("/work/{wid}/citations")
def work_citations(wid: int, limit: int = 20, offset: int = 0) -> dict:
    """这篇论文引用了谁（库内展开标题，库外只给 openalex id）。支持分页。"""
    from app import citations as cit
    return cit.refs_of(wid, limit=min(max(limit, 1), 100), offset=max(0, offset))


@app.get("/work/{wid}/cited-by")
def work_cited_by(wid: int, limit: int = 20, offset: int = 0) -> dict:
    """库里有哪些论文引用了它。支持分页。"""
    from app import citations as cit
    return cit.citing_of(wid, limit=min(max(limit, 1), 100), offset=max(0, offset))


@app.get("/work/{wid}/chain")
def work_chain(wid: int, hops: int = 2,
               direction: str = Query("cited_by", pattern="^(cited_by|refs)$")) -> dict:
    """引用链：cited_by=谁引用它（X ← A ← B）；refs=它引用谁（X → A → B）。"""
    from app import citations as cit
    return cit.chain(wid, hops=max(1, min(hops, 2)), direction=direction)


@app.get("/citations/top")
def citations_top(limit: int = 10,
                  sort: str = Query("count", pattern="^(count|pagerank|pagerank_recent)$")) -> dict:
    """库内被引最多的论文。

    sort=count 按库内引用次数；sort=pagerank 按引用图 PageRank。
    两者差异很大：稀疏图上 PageRank 会偏向"被高分小圈子引用"的论文（见 docs/m39）。
    """
    from app import citations as cit
    return {"sort": sort,
            "items": cit.top_cited(limit=min(max(limit, 1), 50), sort=sort)}


@app.get("/works")
def works(q: str = Query("", description="关键词，匹配标题/摘要"),
          limit: int = 20) -> dict:
    conn = connect()
    try:
        hits = search_works(q, limit=min(max(limit, 1), 100), conn=conn)
        out = []
        for wid, score in hits:
            row = conn.execute(
                "SELECT wid,title,year,cites,venue,doi FROM works WHERE wid=?",
                (wid,)).fetchone()
            if row:
                out.append({**dict(row), "score": round(score, 4)})
        return {"query": q, "count": len(out), "items": out}
    finally:
        conn.close()


@app.get("/search")
def search(q: str = Query(..., description="查询词"),
           kind: str = Query("people", pattern="^(people|works)$"),
           mode: str = Query("hybrid", pattern="^(bm25|dense|hybrid)$"),
           fusion: str = Query("rrf", pattern="^(rrf|dbsf)$"),
           rrf_k: int = 60,
           country: str = Query("", description="国家（ISO2），仅 kind=people"),
           inst_kind: str = Query("", description="机构类型：university/hospital/institute/company"),
           cites_min: int = Query(0, description="被引下限"),
           sort: str = Query("relevance", pattern="^(relevance|cites|works)$",
                             description="relevance=按检索分；cites/works=筛选后再按该字段重排"),
           topic_high: str = Query("", description="必含关键词分组：JSON [[\"a\",\"b\"],[\"c\"]] 或逗号分隔"),
           topic_low: str = Query("", description="加分关键词（逗号分隔），只影响排序不拦人"),
           limit: int = 10) -> dict:
    """统一检索入口：单路（bm25/dense）或融合（hybrid + rrf/dbsf）。

    M2 的 A/B 就靠这几个参数在同一批 gold 查询上扫。

    facet 过滤只作用于 kind=people：先按相关度取回一批候选，再按
    国家/机构类型/被引**保序过滤**——不重排，避免把"相关度"换成"被引"。

    topic_high / topic_low 对应 AMiner 的三层权重：high 必含（分组间 AND、组内 OR），
    low 只加分。只有 kind=people 支持；works 会返回 note 说明未生效。
    """
    if not q.strip() or len(q) > 500:
        raise HTTPException(422, "请输入有效的关键词")
    limit = min(100, max(limit, 1))
    if not (1 <= rrf_k <= 10000):
        raise HTTPException(422, "rrf_k 超出范围")
    note = ""
    high_groups: list[list[str]] = []
    low_terms: list[str] = []
    if kind == "people":
        if topic_high:
            high_groups = parse_topic_groups(topic_high)
            if not high_groups:
                raise HTTPException(
                    status_code=400,
                    detail='topic_high 解析为空：需要 JSON 形如 [["a","b"],["c"]] 或逗号分隔')
        low_terms = [x.strip() for x in (topic_low or "").split(",") if x.strip()]
    elif topic_high or topic_low:
        note = "topic_high/topic_low 只对 kind=people 生效，本次已忽略"

    faceted = kind == "people" and bool(country or inst_kind or cites_min)
    # 有筛选/加权时要多取一些候选，否则筛完可能不够 limit 条
    pool = faceted or bool(high_groups) or bool(low_terms)
    fetch_n = min(300, max(limit * 6, 60)) if pool else limit

    from app.discovery import _term
    import re
    original = q
    q = _term(q.strip())
    details = {}
    if mode == "hybrid" and (re.search("[一-龥]", q) or q.isdigit()):
        mode = "bm25"
    if mode == "bm25":
        hits = (search_people(q, limit=fetch_n) if kind == "people"
                else search_works(q, limit=fetch_n))
    elif mode == "dense":
        hits = search_dense(q, kind=kind, limit=fetch_n)
        if not hits:
            note = "当前资料库缺少可用的向量结果，请尝试 BM25 关键词检索。"
    else:
        hits = search_hybrid(q, kind=kind, limit=fetch_n, fusion=fusion, rrf_k=rrf_k,
                             candidates=max(100,fetch_n), details=details)
        if not details.get("dense"):
            mode = "bm25"
            note = "当前没有可用的向量结果，已使用关键词检索。"
        elif not details.get("lexical"):
            mode = "dense"
    q = original

    # high：必须命中（分组 AND / 组内 OR）。FTS（名字/概念/机构）∪ 论文标题
    if high_groups and hits:
        expr = build_high_expr(high_groups)
        allowed_h: set[int] = set()
        if expr:
            conn_h = connect()
            try:
                allowed_h = {r[0] for r in conn_h.execute(
                    """SELECT rowid FROM people_fts WHERE people_fts MATCH ?
                       UNION SELECT rowid FROM people_fts_exp WHERE people_fts_exp MATCH ?""", (expr, expr))}
            except Exception:
                allowed_h = set()
            finally:
                conn_h.close()
        # 概念粗，标题细：两个来源取并集，否则"呼吸科"会被过滤成 0
        allowed_h |= pids_by_work_groups(high_groups, [h[0] for h in hits])
        hits = [(pid, s) for pid, s in hits if pid in allowed_h]

    if faceted and hits:
        conds, args = [], []
        if country:
            conds.append("p.country = ?")
            args.append(country)
        if inst_kind:
            conds.append("p.inst_id IN (SELECT iid FROM institutions WHERE kind = ?)")
            args.append(inst_kind)
        if cites_min:
            conds.append("p.cited_by_count >= ?")
            args.append(int(cites_min))
        conn_f = connect()
        try:
            allowed = {r[0] for r in conn_f.execute(
                f"SELECT p.pid FROM people p WHERE {' AND '.join(conds)}", args)}
        finally:
            conn_f.close()
        hits = [(pid, s) for pid, s in hits if pid in allowed]

    # low：只加分不拦人。仅在 sort=relevance 时参与排序——
    # 用户显式选了"按被引"，就不该被加分项打乱。
    low_hits: dict[int, int] = {}
    if low_terms and hits:
        ids_l = [h[0] for h in hits]
        ph_l = ",".join("?" * len(ids_l))
        conn_l = connect()
        try:
            for r in conn_l.execute(
                    f"SELECT pid, topics FROM people WHERE pid IN ({ph_l})", ids_l):
                t = (r[1] or "").lower()
                n = sum(1 for x in low_terms if x.lower() in t)
                if n:
                    low_hits[int(r[0])] = n
        finally:
            conn_l.close()
        # 概念之外再看论文标题命中，两者相加作为加分
        for pid, n in count_work_hits(ids_l, low_terms).items():
            low_hits[pid] = low_hits.get(pid, 0) + n
        if sort == "relevance":
            hits.sort(key=lambda kv: -low_hits.get(kv[0], 0))

    # 排序开关：默认保持检索相关度；显式要 cites/works 时才重排。
    # 为什么默认不重排——筛选一开就按被引排，等于把"相关度"偷换成"影响力"。
    if kind == "people" and sort != "relevance" and hits:
        col = "cited_by_count" if sort == "cites" else "works_count"
        ids = [h[0] for h in hits]
        ph = ",".join("?" * len(ids))
        conn_s = connect()
        try:
            vals = {r[0]: (r[1] or 0) for r in conn_s.execute(
                f"SELECT pid,{col} FROM people WHERE pid IN ({ph})", ids)}
        finally:
            conn_s.close()
        hits.sort(key=lambda kv: -vals.get(kv[0], 0))

    hits = hits[:limit]

    conn = connect()
    try:
        items = []
        for ref_id, score in hits:
            if kind == "people":
                row = conn.execute(
                    "SELECT pid AS id,name,name_zh,last_inst,works_count,cited_by_count,"
                    "confidence,headline,source,country,country_src,topics "
                    "FROM people WHERE pid=? AND status='published'", (ref_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT wid AS id,title,year,cites,venue FROM works WHERE wid=?",
                    (ref_id,)).fetchone()
            if row:
                d = dict(row)
                if kind == "people":
                    d["inst_zh"] = label_inst(d.get("last_inst"))
                    try:
                        d["topics_zh"] = [label_topic(t) for t in json.loads(d.get("topics") or "[]")][:5]
                    except Exception:
                        d["topics_zh"] = []
                items.append({**d, "score": round(float(score), 6),
                              "low_hits": low_hits.get(int(ref_id), 0)})
        return {"query": q, "kind": kind, "mode": mode, "recall": details,
                "fusion": fusion if mode == "hybrid" else None,
                "sort": sort,
                "topic_high": high_groups or None,
                "topic_low": low_terms or None,
                "note": note,
                "facets": {"country": country, "inst_kind": inst_kind,
                           "cites_min": cites_min} if kind == "people" else None,
                "count": len(items), "items": items}
    finally:
        conn.close()


# ---------------- 图分析（社区 / 路径 / 机构网） ----------------
@app.get("/graph/path")
def graph_path(a: int, b: int, max_depth: int = 4) -> dict:
    """两位专家的最短合作链（双向 BFS，最多 4 跳）。"""
    r = shortest_path(a, b, max_depth=max_depth)
    conn = connect()
    try:
        names = {}
        for pid in r.get("path") or []:
            row = conn.execute("SELECT name,last_inst,country FROM people WHERE pid=?", (pid,)).fetchone()
            names[pid] = dict(row) if row else {"name": str(pid)}
        return {**r, "people": [{"pid": p, **names[p]} for p in r.get("path") or []]}
    finally:
        conn.close()


@app.get("/graph/institutions")
def graph_institutions(top: int = 36) -> dict:
    """机构级合作网：节点=机构，边=共同署名论文数。"""
    return institution_graph(top=min(max(top, 8), 60))


@app.get("/graph/community/{pid}")
def graph_community(pid: int) -> dict:
    """某人所属的合作社区（标签传播划分）。"""
    return community_of(pid)

# ---------------- 专家墙（浏览/排序/筛选） ----------------
@app.get("/experts")
def experts(sort: str = Query("cites", pattern="^(cites|works|collab|recent|impact|network)$"),
            topic: str = "", inst: str = "", source: str = "", endorse: str = "",
            country: str = "", inst_kind: str = "", cites_min: int = 0,
            near: int = 0,
            limit: int = 24, offset: int = 0,
            order: str = Query("desc", pattern="^(asc|desc)$")) -> dict:
    """发布专家的浏览接口：专家墙用。

    facet 筛选（与 /chat 的自然语言条件一致）：
      country    ISO2，如 CN / US
      inst_kind  university / hospital / institute / company
      cites_min  被引下限
    """
    return top_experts(sort=sort, topic=topic, inst=inst, source=source,
                       endorse=endorse, country=country, inst_kind=inst_kind,
                       cites_min=cites_min, near=near,
                       limit=min(max(limit, 1), 100), offset=max(0, offset), order=order)


@app.post("/task")
def task_run(q: str = Query(..., description="自然语言目标，如：比较钟南山和李兰娟近五年的研究方向差异"),
             refresh: bool = Query(False, description="忽略记忆缓存，强制重算"),
             _: None = Depends(require_key)) -> dict:
    """多步任务：规划 → 逐步执行 → 产物落虚拟文件系统 → 返回报告与 trace。"""
    try:
        out = run_task(q, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    data = get_task(out["tid"]) or {}
    return {**out, "plan": data.get("plan"), "steps": data.get("steps"),
            "report": vfs_read(out["report_path"]) or ""}


@app.post("/auth/token")
def issue_user_token(uid: str, ttl: int = 604800, tenant_id: str = "",
                     _: None = Depends(require_key)) -> dict:
    """管理端签发用户令牌；令牌把 uid 绑定到 HMAC，客户端不再自填 uid。"""
    if not user_auth.enabled():
        raise HTTPException(status_code=503,
                            detail="未配置 ST_USER_TOKEN_SECRET，用户令牌不可用")
    if not uid.strip() or len(uid.strip()) > 128:
        raise HTTPException(status_code=400, detail="uid 需要 1 至 128 个字符")
    if tenant_id and (not tenant.valid(tenant_id) or not tenant.exists(tenant_id)):
        raise HTTPException(status_code=400, detail="tenant_id 不存在或非法")
    return {"uid": uid, "tenant_id": tenant_id or None,
            "token": user_auth.issue(uid, ttl, tenant_id), "expires_in": ttl}


@app.get("/tenants")
def tenants_list(_: None = Depends(require_key)) -> dict:
    """管理端：租户列表 + 每库规模/当月用量。"""
    return {"tenants": tenant_admin.list_all()}


@app.post("/tenants")
def tenants_create(payload: dict, _: None = Depends(require_key)) -> dict:
    """管理端：创建租户（默认空 schema；from_demo=true 复制演示库）。"""
    tid = str(payload.get("id") or "").strip().lower()
    try:
        return tenant_admin.create(tid, bool(payload.get("from_demo")))
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/tenants/{tid}")
def tenant_detail(tid: str, _: None = Depends(require_key)) -> dict:
    try:
        return tenant_admin.info(tid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/audit")
def audit_log(limit: int = 50, verify: bool = False,
              _: None = Depends(require_key)) -> dict:
    """管理端读取审计链；verify=true 时校验整条链。"""
    out = {"entries": audit_chain.read(limit), "path": str(audit_chain.path())}
    if verify:
        out["chain"] = audit_chain.verify()
    return out


@app.get("/usage")
def usage_status(uid: str = "", request: Request = None) -> dict:
    """当月用量与预算状态（uid 按令牌解析）。"""
    uid = _resolve_uid(request, uid)
    return quota.status(uid)


@app.get("/memory/facts")
def memory_facts(uid: str, as_of: str = "", limit: int = 50,
                 request: Request = None) -> dict:
    """用户的当前（或某个时刻的）有效记忆。"""
    from app import user_memory
    uid = _resolve_uid(request, uid)
    rows = user_memory.facts(uid, as_of=as_of or None, limit=min(max(limit, 1), 200))
    return {"uid": uid, "as_of": as_of or None, "items": rows, "count": len(rows)}


@app.get("/memory/timeline")
def memory_timeline(uid: str, limit: int = 100, request: Request = None) -> dict:
    """记忆时间线：事实变更 + 交互记录（前端记忆视图用）。"""
    from app import user_memory
    uid = _resolve_uid(request, uid)
    return {"uid": uid, "items": user_memory.timeline(uid, limit=min(max(limit, 1), 300))}


@app.post("/memory/fact")
def memory_add_fact(payload: dict, _: None = Depends(require_key)) -> dict:
    """手工写入一条记忆（写接口，需 X-API-Key）。"""
    from app import user_memory
    uid = str(payload.get("uid") or "").strip()
    key = str(payload.get("key") or "").strip()
    value = str(payload.get("value") or "").strip()
    if not (uid and key and value):
        raise HTTPException(status_code=400, detail="uid/key/value 必填")
    try:
        return {"ok": True, **user_memory.add_fact(uid, key, value, source="api")}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {exc}")


@app.post("/memory/feedback")
def memory_feedback(payload: dict, _: None = Depends(require_key)) -> dict:
    """采纳/否决反馈 → 情景记忆（用于后续个性化排序）。"""
    from app import user_memory
    uid = str(payload.get("uid") or "").strip()
    if not uid:
        raise HTTPException(status_code=400, detail="uid 必填")
    fb = str(payload.get("feedback") or "").strip()
    if fb not in ("accept", "reject"):
        raise HTTPException(status_code=400, detail="feedback 只能是 accept / reject")
    rid = user_memory.add_event(uid, str(payload.get("sid") or ""),
                                str(payload.get("q") or ""), "feedback", "feedback",
                                feedback=fb, meta={"ref": payload.get("ref")})
    return {"ok": True, "id": rid}


@app.get("/memory/eval")
def memory_eval_summary() -> dict:
    """最近一次记忆评测的汇总（不跑全量，只读已有结果文件/即时小样本）。"""
    from app import memory_recall  # noqa: F401  （确保模块可用）
    from app import user_memory
    return {"stats": user_memory.stats(),
            "note": "全量 50 条请跑 python -m app.eval_memory"}


@app.get("/rsi/status")
def rsi_status() -> dict:
    from app import rsi
    return {"gen": rsi.active_gen(), "policy": rsi.active_policy(),
            "generations": rsi.generations(), "history": rsi.history(limit=10)}


@app.post("/rsi/run")
def rsi_run(payload: dict | None = None, _: None = Depends(require_key)) -> dict:
    """Validate limits before entering the single-writer policy job."""
    from app import rsi
    p = payload or {}
    if set(p) - {"generations","budget_usd","dry_run"} or type(p.get("dry_run",True)) is not bool:
        raise HTTPException(422,"无效的评测参数")
    if type(p.get("generations",1)) is not int or type(p.get("budget_usd",0)) not in (int,float):
        raise HTTPException(422,"请使用数值形式的评测代数和预算")
    try:
        res = rsi.run(generations=p.get("generations",1), budget_usd=p.get("budget_usd",0),
                      dry_run=p.get("dry_run",True), log=lambda *_: None)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    if res.get("error"):
        raise HTTPException(409,res["error"])
    return {"ok": True, **res}


@app.post("/rsi/rollback")
def rsi_rollback(payload: dict | None = None, _: None = Depends(require_key)) -> dict:
    from app import rsi
    gen = (payload or {}).get("gen")
    if gen is not None and (type(gen) is not int or gen < 0):
        raise HTTPException(422, "无效的策略版本")
    return rsi.rollback(gen)

@app.get("/episodes/stats")
def episodes_stats() -> dict:
    """跨用户检索经验的规模。"""
    from app import episodes
    return episodes.stats()


@app.get("/episodes/recall")
def episodes_recall(q: str, limit: int = 3) -> dict:
    """给一个问题，看看能召回哪些历史成功路线。"""
    from app import episodes
    eps = episodes.recall(q, k=min(max(limit, 1), 10))
    return {"query": q, "items": [
        {"id": e["id"],
         "tools": json.loads(e["tools_json"] or "[]"),
         "pids": json.loads(e["pids_json"] or "[]"),
         "used": e["used_count"]} for e in eps],
        "hint": episodes.hint(q)}


@app.get("/library/expansions")
def library_expansions(limit: int = 20) -> dict:
    """自动扩充的历史（谁在什么时候扩了什么、结果如何）。"""
    from app import expand
    return {"items": expand.history(limit=min(max(limit, 1), 100))}


@app.post("/library/expand")
def library_expand(payload: dict, _: None = Depends(require_key)) -> dict:
    """按主题从 OpenAlex 扩充（写接口）。"""
    from app import expand
    topic = str(payload.get("topic") or "").strip()
    if not topic:
        raise HTTPException(status_code=400, detail="topic 必填")
    return expand.expand_topic(topic,
                               max_authors=int(payload.get("max_authors") or 5),
                               publish=bool(payload.get("publish") or False))


@app.post("/library/publish")
def library_publish(payload: dict | None = None, _: None = Depends(require_key)) -> dict:
    """把待复核的自动扩充作者发布。"""
    from app import expand
    topic = str((payload or {}).get("topic") or "").strip() or None
    return {"published": expand.publish_expanded(topic)}

@app.get("/memory")
def memory_stats() -> dict:
    """记忆层的规模与语料版本（缓存是否有效看 version）。"""
    return {**memory.cache_stats(), "version": memory.corpus_version()}


@app.get("/dossier/{pid:int}/changes")
def dossier_changes(pid: int, limit: int = 5) -> dict:
    """这位专家的档案变更记录（来自记忆层的快照 diff）。"""
    return {"pid": pid, "changes": memory.changes(pid, limit=min(max(limit, 1), 50))}

@app.get("/zh-names/missing")
def zh_names_missing(limit: int = 20) -> dict:
    """还没有中文名的专家（按被引排序），供人工补录。"""
    items = zh_missing(min(max(limit, 1), 100))
    return {"count": len(items), "items": items}


@app.post("/people/{pid:int}/name-zh")
def set_zh_name(pid: int, name_zh: str = Query(..., min_length=1, max_length=20),
                _: None = Depends(require_key)) -> dict:
    """补录中文名（写操作，需要 X-API-Key）。会同步更新搜索索引。"""
    try:
        return set_name_zh(pid, name_zh, src="user")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@app.get("/skills")
def skills_index() -> dict:
    """技能索引（渐进式披露第一层：只有名称/触发条件/参数键）。"""
    items = list_skills()
    return {"count": len(items), "items": items}


@app.get("/skills/{name}")
def skill_detail(name: str) -> dict:
    s = load_skill(name)
    if not s:
        raise HTTPException(status_code=404, detail="skill not found")
    return s

@app.get("/audit/tools")
def audit(tid: int = 0, limit: int = 50, _: None = Depends(require_key)) -> dict:
    """审计日志：每次工具调用的脱敏参数、状态、耗时、成本。"""
    rows = hooks.audit_rows(tid or None, limit=min(max(limit, 1), 500))
    return {"count": len(rows), "items": rows,
            "summary": hooks.summary(tid) if tid else None}

@app.get("/tasks")
def tasks(limit: int = 20) -> dict:
    items = list_tasks(limit=min(max(limit, 1), 100))
    return {"count": len(items), "items": items}


@app.get("/task/{tid:int}")
def task_detail(tid: int) -> dict:
    t = get_task(tid)
    if not t:
        raise HTTPException(status_code=404, detail="task not found")
    if t.get("report_path"):
        t["report"] = vfs_read(t["report_path"]) or ""
    return t


@app.get("/trace/{tid:int}")
def trace(tid: int) -> dict:
    """链路追踪：每步的工具、耗时、产物。"""
    t = get_task(tid)
    if not t:
        raise HTTPException(status_code=404, detail="task not found")
    return {"tid": tid, "query": t["query"], "status": t["status"],
            "steps": t["steps"], "spans": t["spans"]}


@app.get("/vfs")
def vfs(path: str) -> dict:
    """读取虚拟文件系统里的产物（如 /reports/2.md）。"""
    content = vfs_read(path)
    if content is None:
        raise HTTPException(status_code=404, detail="file not found")
    return {"path": path, "bytes": len(content), "content": content}

@app.get("/venues")
def venues_list(top: int = 20, kind: str = "journal") -> dict:
    """期刊实体（从 works.venue 归一而来；仓储/预印本单列）。"""
    items = venue_mod.top_venues(limit=min(max(top, 1), 100), kind=kind)
    return {"count": len(items), "items": items}


@app.get("/venue/{vid:int}")
def venue_ep(vid: int, papers: int = 10) -> dict:
    d = venue_mod.venue_detail(vid, limit=min(max(papers, 1), 50))
    if not d:
        raise HTTPException(status_code=404, detail="venue not found")
    return d


@app.get("/institutions")
def institutions_list(top: int = 20, kind: str = "") -> dict:
    """机构实体（从 people.last_inst 归一而来）。"""
    items = inst_mod.top(limit=min(max(top, 1), 100), kind=kind)
    return {"count": len(items), "items": items}


@app.get("/institutions/duplicates")
def institutions_duplicates(limit: int = 20) -> dict:
    """近似重复机构候选（**只报告**，供人工确认；同名词序陷阱会标 same_tokens_confirm）。"""
    items = inst_mod.near_duplicates(limit=min(max(limit, 1), 100))
    return {"count": len(items), "items": items,
            "note": "自动合并只发生在归一化后完全一致的机构名；这里是待人工确认的候选对。"}


@app.get("/people/{pid:int}/affiliation")
def person_affiliation(pid: int) -> dict:
    """某位专家归一化后的机构 + 常发期刊（审稿人匹配的两个关键信号）。"""
    return {"pid": pid, "institution": inst_mod.for_person(pid),
            "venues": venue_mod.person_venues(pid, limit=5)}

@app.get("/experts/facets")
def experts_facets() -> dict:
    """可选的筛选维度（国家 / 机构类型）及各自人数，供前端做筛选条。"""
    return {"countries": facet_mod.facet_counts("country", 12),
            "inst_kinds": facet_mod.facet_counts("inst_kind", 8)}


@app.get("/dossiers")
def dossiers(limit: int = 100) -> dict:
    """已建档的专家（全量成果 + h-index 等指标）。"""
    return dossiers_summary(limit=min(max(limit, 1), 200))


@app.get("/dossier/{pid:int}")
def dossier_ep(pid: int, papers: int = 20) -> dict:
    d = get_dossier(pid, limit_papers=min(max(papers, 1), 200))
    if not d:
        raise HTTPException(status_code=404, detail="该专家还没有深档案")
    return d

@app.get("/health/trust")
def health_trust() -> dict:
    """数据健康度：网络背书占比、无作者论文、悬空边、FTS 一致性等。"""
    return trust_health()

@app.get("/health/history")
def health_history(limit: int = 20) -> dict:
    """最近几次健康检查（由 app.health_watch 定时写入 logs/health.jsonl）。"""
    from pathlib import Path

    p = Path(__file__).resolve().parents[1] / "logs" / "health.jsonl"
    if not p.exists():
        return {"count": 0, "items": [], "alert": None}
    lines = p.read_text(encoding="utf-8").strip().splitlines()[-max(1, min(limit, 200)):]
    items = []
    for ln in lines:
        try:
            items.append(json.loads(ln))
        except Exception:
            continue
    alert = p.parent / "health_ALERT.txt"
    return {"count": len(items), "items": items,
            "alert": alert.read_text(encoding="utf-8") if alert.exists() else None}

@app.get("/experts/hero")
def experts_hero_ep() -> dict:
    return experts_hero()

# ---------------- 复核队列（可信采集的人工闭环） ----------------
@app.get("/review/queue")
def review_queue(limit: int = 20, min_score: float = 0.0) -> dict:
    """待审候选：按置信度降序。人工复核是可复现的前提。"""
    items = list_queue(limit=limit, min_priority=min_score)
    return {"count": len(items), "items": items, **queue_stats()}


@app.post("/review/decide")
def review_decide(pid: int, decision: str,
                  by: str = "demo-reviewer", note: str = "",
                  _: None = Depends(require_key)) -> dict:
    """接受 / 拒绝某条候选，写留痕。**写接口，需要 X-API-Key。**"""
    try:
        return decide(pid, decision, by=by, note=note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------- Agent（LangGraph + 工具 + 引用 + 拒答） ----------------
_turn_lock = Lock()
_active_sessions: set[str] = set()


def _timed_supervise(q: str, sid: str, uid: str = "", *, on_step=None, on_should_stop=None):
    from app import llm
    # A second tab must not resolve a pronoun against an unfinished answer.
    if sid:
        with _turn_lock:
            if sid in _active_sessions:
                return {"ok": True, "refused": True, "citations": [], "finish_reason": "busy",
                        "answer": "当前会话正在处理上一条问题，请稍后再发。"}
            _active_sessions.add(sid)
    try:
        with llm.use_settings():
            return _execute_turn(q, sid, uid, on_step=on_step, on_should_stop=on_should_stop)
    finally:
        if sid:
            with _turn_lock:
                _active_sessions.discard(sid)


def _execute_turn(q: str, sid: str, uid: str = "", *, on_step=None,
                     on_should_stop=None, rules_only=False) -> dict:
    from app import agent_llm, qa_cache, dialogue, discovery
    usage.set_uid(uid)  # Rebind inside the SSE worker as well as the request thread.
    started = time.perf_counter()
    enabled = not rules_only and agent_llm.enabled()
    # A conversation turn may mutate history. Only cache stateless lookups.
    cacheable = not sid and not uid and not PUBLIC and not enabled and not discovery.enabled()
    if cacheable:
        hit = qa_cache.get(q, uid)
        if hit:
            return {**hit, "elapsed_ms": 0, "sources": ["cache"]}
    r = None
    degraded = ""
    failed_cost = 0.0
    if not (on_should_stop and on_should_stop()):
        query = q
        remembered = ""
        if uid and agent_llm._GENERIC_REQ.fullmatch(q):
            hint = agent_llm.memory_recall.build_hint(uid, q)
            if hint.get("topic") and not any(hint.get(f) for f in ("country", "preference", "constraint")):
                remembered = hint["topic"]
                query = f"找研究{remembered}的专家"
        if uid and agent_llm._is_disclosure(q):
            r = agent_llm._ack_disclosure(q, uid, "", agent_llm.memory_extract.extract(q))
        r = r or agent_llm._memory_answer(q, uid, sid) or agent_llm._clarify(q, uid)
        r = (r or discovery.answer(query, sid, on_step, on_should_stop) or dialogue.resolve(sid, q)
             or dialogue.compare_pair(q) or dialogue.lookup(q))
        if r:
            r.update(ok=True, engine="classic")
            if not enabled and os.getenv("ST_CHAT_ENGINE") != "classic":
                r["degraded"] = "LLM 未配置"
            if remembered and r.get("finish_reason") not in ("cancelled","timeout"):
                r["memory"] = {"topic": remembered}
                r["answer"] = agent_llm.memory_recall.note(hint) + "\n" + r["answer"]
                r["memory_fills"] = ["topic"]
    if enabled and r is None:
        try:
            r = agent_llm.chat(q, uid=uid, sid=sid, on_step=on_step, allow_discovery=False, persist=False,
                               on_should_stop=on_should_stop,
                               deadline_s=float(os.getenv("ST_AGENT_DEADLINE_S", "90")))
        except Exception as exc:
            obs.log("model_error", error=type(exc).__name__)
        if not r or not r.get("ok"):
            failed_cost = (r or {}).get("cost_usd") or 0
            degraded = "模型暂不可用，已改用本地检索"
            r = None
    elif r is None and os.environ.get("ST_CHAT_ENGINE") != "classic":
        degraded = "LLM 未配置"
    if r is None:
        if on_should_stop and on_should_stop():
            return {"ok": True, "answer": "已停止查询。", "finish_reason": "cancelled",
                    "refused": True, "citations": []}
        r = supervise(q, sid=sid, uid=uid, log=lambda *_: None) if rules_only else supervise(q, sid=sid, uid=uid)
        r.update(engine="classic", degraded=degraded, ok=True, cost_usd=failed_cost)
    r["elapsed_ms"] = round((time.perf_counter()-started)*1000, 1)
    r.setdefault("finish_reason", "no_evidence" if r.get("refused") else "answer")
    r["sources"] = (["kb"] if not r.get("kb_refused") and r.get("citations") else [])
    if r.get("fallback"):
        r["sources"].append("web")
    if r.get("expansion_report", {}).get("attempted"):
        r["sources"].append("openalex")
    for ev in r.get("evidence") or []:
        if ev.get("tool") == "relation" and ev.get("items"):
            it = ev["items"][0]
            r["relation"] = {"a": it["a"]["pid"], "b": it["b"]["pid"], "shared": it["shared"]}
            break
    if not (on_should_stop and on_should_stop()):
        if sid:
            dialogue.record(sid, q, r)
        agent_llm.record_turn(q, r, uid, sid)
    r.pop("_route", None)
    r.pop("_focus", None)
    if cacheable and r.get("finish_reason") == "answer" and not r.get("fallback"):
        try:
            qa_cache.put(q, uid, r)
        except Exception:
            obs.log("cache_write_failed")
    obs.record_chat(r)
    return r


@app.post("/feedback")
def post_feedback(q: str = Query(..., description="原始问题"),
                  rating: str = Query(..., description="up / down"),
                  note: str = Query("", description="可选：为什么"),
                  uid: str = Query(""), sid: str = Query(""),
                  engine: str = Query(""), _: None = Depends(require_key)) -> dict:
    """用户对答案的 👍/👎；管理写鉴权防止匿名写库。"""
    if rating not in ("up", "down"):
        raise HTTPException(status_code=400, detail="rating 只能是 up / down")
    import time as _t

    from app import qa_cache
    conn = connect()
    try:
        cur = conn.execute(
            """INSERT INTO answer_feedback(ts,q,qkey,rating,note,uid,sid,engine,answer_hash)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (_t.time(), q[:500], qa_cache._norm(q)[:200], rating, note[:300],
             uid[:64], sid[:64], engine[:16], ""))
        conn.commit()
        return {"ok": True, "fid": int(cur.lastrowid)}
    finally:
        conn.close()


@app.get("/feedback/stats")
def feedback_stats() -> dict:
    """反馈汇总：给自进化（RSI）当闸门信号，也方便运营看满意度。"""
    conn = connect()
    try:
        up = conn.execute(
            "SELECT COUNT(*) FROM answer_feedback WHERE rating='up'").fetchone()[0]
        down = conn.execute(
            "SELECT COUNT(*) FROM answer_feedback WHERE rating='down'").fetchone()[0]
        recent = [dict(r) for r in conn.execute(
            "SELECT ts,q,rating,note FROM answer_feedback ORDER BY ts DESC LIMIT 20")]
    finally:
        conn.close()
    total = int(up) + int(down)
    return {"up": int(up), "down": int(down), "total": total,
            "satisfaction": round(int(up) / total, 3) if total else None,
            "recent": recent}


class Question(BaseModel):
    q: str = Field(min_length=1, max_length=2000)
    sid: str = Field(default="", max_length=128)
    uid: str = Field(default="", max_length=128)


def _turn(request, q, sid, uid):
    if request and request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(403, "请从当前工作台提交问题")
    _chat_gate(request)
    uid = _resolve_uid(request, uid).strip()
    q, sid = q.strip(), sid.strip()
    if not q or len(q) > 2000 or max(len(sid), len(uid)) > 128:
        raise HTTPException(422, "请检查问题和会话长度")
    if PUBLIC and not uid:
        raise HTTPException(401, "请先提供用户令牌")
    _quota_gate(uid)
    if sid:
        # Never use a client-supplied key as a global session ID.
        sid = hashlib.sha256(json.dumps([tenant.get_current(), uid, sid]).encode()).hexdigest()
    return q, sid, uid


@app.post("/chat")
def chat(request: Request, body: Question | None = None, q: str = "", sid: str = "",
         uid: str = "") -> dict:
    if body:
        q, sid, uid = body.q, body.sid, body.uid
    elif PUBLIC:
        raise HTTPException(400, "请用 JSON 正文提交问题")
    args = _turn(request, q, sid, uid)
    if "text/event-stream" in request.headers.get("accept", ""):
        return _stream(*args)
    result = _timed_supervise(*args)
    if PUBLIC:
        return {key: result[key] for key in (
            "answer", "refused", "citations", "engine", "cost_usd", "elapsed_ms",
            "finish_reason", "evidence_strength", "refinements", "relation", "context_label", "degraded",
            "expansion_report", "policy_term", "episode_reused"
        ) if key in result} | {"memory": bool(result.get("memory"))}
    return result


@app.get("/chat")
def chat_get(q: str, sid: str = "", uid: str = "", request: Request = None) -> dict:
    if PUBLIC:
        raise HTTPException(405, "请使用 POST /chat")
    return _timed_supervise(*_turn(request, q, sid, uid))


@app.get("/agent/tools")
def agent_tools() -> dict:
    from app.agent_llm import TOOL_SCHEMAS
    from app.config import CE_REFUSE
    return {"tools": [{"name": row["function"]["name"], "desc": row["function"]["description"]}
                      for row in TOOL_SCHEMAS], "refuse_threshold": CE_REFUSE}


@app.get("/chat/welcome")
def chat_welcome_ep() -> dict:
    return chat_welcome()


@app.get("/chat/stream")
async def chat_stream(q: str, sid: str = "", uid: str = "", request: Request = None):
    if PUBLIC:
        raise HTTPException(405, "请使用 POST /chat")
    return _stream(*_turn(request, q, sid, uid))


def _stream(q, sid, uid):
    """Emit progress immediately, then one validated answer shared by all clients."""
    import asyncio
    import threading
    from fastapi.responses import StreamingResponse

    def event(kind, payload):
        return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    async def generate():
        stop = threading.Event()
        loop = asyncio.get_running_loop()
        progress = asyncio.Queue()

        def on_step(step):
            if not stop.is_set():
                if step.get("tool") == "openalex" and step.get("stage"):
                    kind = "local_miss" if step["stage"] == "local_miss" else "expanding"
                    data = {"stage": step["stage"], "message": step["message"]}
                else:
                    kind, data = "step", {k: step.get(k) for k in ("tool", "count", "ms")}
                loop.call_soon_threadsafe(progress.put_nowait, (kind, data))

        task = asyncio.create_task(asyncio.to_thread(
            _timed_supervise, q, sid, uid, on_step=on_step, on_should_stop=stop.is_set))
        try:
            yield event("think", {"t": "正在检索并核对库内记录…"})
            while not task.done() or not progress.empty():
                try:
                    kind, step = await asyncio.wait_for(progress.get(), timeout=0.08)
                except asyncio.TimeoutError:
                    continue
                yield event(kind, step)
            r = await task
            text = r.get("answer") or ""
            if r.get("expansion_report"):
                yield event("expansion", r["expansion_report"])
            if r.get("refused"):
                yield event("refused", {"answer": text, "reason": r.get("finish_reason") or "no_evidence"})
            else:
                for i in range(0, len(text), 160):
                    yield event("token", {"t": text[i:i+160]})
            cites = r.get("citations") or []
            yield event("citations", {"items": cites, "refinements": r.get("refinements") or []})
            yield event("done", {"answer": text, "citations": len(cites),
                        "engine": r.get("engine"), "cached": bool(r.get("cached")),
                        "ms": r.get("elapsed_ms"), "tools": len(r.get("steps") or r.get("plan") or []),
                        "memory": bool(r.get("memory")), "memory_text": "",
                        "refused": bool(r.get("refused")), "degraded": r.get("degraded") or "",
                        "evidence_strength": r.get("evidence_strength") or "",
                        "cost_usd": r.get("cost_usd") or 0, "finish_reason": r.get("finish_reason"),
                        "policy_term": r.get("policy_term"), "episode_reused": bool(r.get("episode_reused")),
                        "relation": r.get("relation"), "context_label": r.get("context_label")})
        except Exception as exc:
            obs.log("stream_error", error=type(exc).__name__)
            yield event("done", {"finish_reason": "error", "refused": True,
                                 "answer": "查询中断，请稍后重试。", "citations": 0})
        finally:
            stop.set()
            if not task.done():
                task.cancel()

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-store, no-transform",
                                      "X-Accel-Buffering": "no", "Content-Encoding": "identity"})
