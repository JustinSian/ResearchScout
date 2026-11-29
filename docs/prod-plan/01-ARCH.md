# 01 · 架构：单机 → 可托管（首单单租户 / GA 多租户）

> owner：Claude Code（接管，原 implementer 两次未产出）。事实均来自源码复核，证据为 `文件:行`。本文件与 `00-READINESS.md` 的 P0 编号、人日口径一致。
> 设计原则：**首单不被架构改造拖住；GA 才有资格做多租户。** 任何一步都要能回滚。

---

## 0. 结论摘要

| 决策 | 选择 | 理由 | 对应 P0 |
|---|---|---|---|
| 首单数据层 | **继续 SQLite**，改为「每租户一目录 + 三库 + 版本表 + 备份」 | 首单单租户，迁移收益为零、风险极大 | P0-7、P0-8 |
| GA 租户态 | **user_mem.db + chat_ctx.db 合并迁入 PostgreSQL**（含 episodes） | 两库跨库写入无事务；合并后一次事务落账 | P0-3、P1-1 |
| 语料层 | **保留只读 SQLite 快照**（按版本分发），不迁 PG FTS | 语料读多写少、可按版本重建；避免中文分词迁移风险 | — |
| 限流/计数 | Redis | 跨进程、可重置、按租户维度 | P0-4、P1-2 |
| 密钥 | 只从环境/secret manager 注入，移除明文落盘 | 轮换不重建镜像 | P0-9 |
| 交付 | Dockerfile + `.dockerignore` + compose（app/Caddy/Redis） | 可复制、可回滚 | P0-6 |
| 回滚 | 版本闸门 + 快照恢复 + 蓝绿发布，三条独立 | 没有回滚的迁移等于赌博 | P0-7、P0-8 |

**关键取舍**：**不在首单做 PG 迁移**。首单只做「可备份、可回滚、单租户隔离」；PG 迁移动 GA 第 5–7 周，此时已有备份演练和迁移框架兜底。

---

## 1. 现状图与目标图

### 1.1 现状（单机）

```mermaid
flowchart LR
  U[浏览器] -->|HTTP 8020| API[FastAPI 单进程<br/>app/api.py 69 路由]
  API -->|读/写| S[(scholar.db<br/>语料+FTS5)]
  API -->|会话| C[(chat_ctx.db)]
  API -->|记忆+episodes| M[(user_mem.db)]
  API -->|每请求| LLM[外部 OpenAI 兼容端点<br/>全局单 key]
  API -->|配置| MC[data/model_config.json<br/>明文 key]
  API -.无限流.-> S1[/chat/stream/]
```

现状事实：
- 单进程 + 单机 SQLite，三库分离：`app/config.py:30`、`app/context.py:21`、`app/user_memory.py:26`；
- 跨库写入无事务：`app/user_memory.py:12-13` 注释说明拆库是为规避锁竞争；一次 `/chat` 同时写记忆与会话，中途失败会留半截状态；
- 无 Dockerfile、无 `.dockerignore`、无反向代理配置（`ls` 与 `DEPLOY.md:66-69`）；
- 读接口默认公开，写接口单 key（`app/api.py:43/121-126`）；
- `/chat/stream` 无限流（`app/api.py:1015`）。

### 1.2 目标（GA，多租户）

```mermaid
flowchart TB
  LB[Caddy / ALB<br/>TLS + 限流前置] --> A1[api-1]
  LB --> A2[api-2]
  A1 --> R[(Redis<br/>限流/计数/短锁)]
  A2 --> R
  A1 --> PG[(PostgreSQL<br/>tenant/user/session/memory/episodes/usage)]
  A2 --> PG
  A1 --> CORP[(只读语料快照<br/>corpus-vN.db / 对象存储)]
  A2 --> CORP
  A1 --> GW[模型网关<br/>白名单 + 出口代理]
  GW --> P1[Provider A]
  GW --> P2[Provider B]
  A1 --> OBS[日志/指标<br/>/metrics + 结构化日志]
  A2 --> OBS
  PG --> BAK[备份: 快照 + 对象存储版本化]
```

目标原则：
1. **共享语料、租户态分离**：语料是所有租户共用的只读快照；租户数据只进 PG，行级带 `tenant_id`。
2. **API 无状态**：会话/记忆/限流都在外部存储，可水平扩副本。
3. **模型网关统一出口**：所有上游调用走白名单与固定 egress（P0-10）。
4. **可回滚**：每个组件都有独立回退路径（§3）。

---

## 2. 数据层：三库现状与迁移路径

### 2.1 三个 SQLite 文件的实际职责（已复核）

| 文件 | 路径来源 | 内容 | 写频率 | 可重建性 |
|---|---|---|---|---|
| `scholar.db` | `app/config.py:30` | people/works/edges/candidates + FTS5（`app/schema.sql:10-107`） | 低（采集/复核） | **可重建**（OpenAlex 重采，数小时） |
| `chat_ctx.db` | `app/context.py:21` | 会话轮次/摘要 | 高（每轮） | **不可重建** |
| `user_mem.db` | `app/user_memory.py:26` | 长期记忆事实/事件/策略 + `search_episode`（`app/episodes.py:100` 用 `user_memory.connect()`） | 高（每次 `/chat` 可能写） | **不可重建** |

结论：**真正要保护的是后两个**；`scholar.db` 可重建，但也应备份（重建要数小时且依赖 OpenAlex 可用性）。

### 2.2 一致性方案对比（跨库写入）

| 方案 | 做法 | 优点 | 缺点 | 采用 |
|---|---|---|---|---|
| A. 单库合并 | `chat_ctx.db` + `user_mem.db` 合并为一个库（首单 SQLite 合并；GA 合并进 PG） | 一次事务，彻底消除跨库不一致 | 需一次停机迁移；高频写集中在一个库 | **✅ GA 采用**；首单可先合并为一个 SQLite 文件 |
| B. Outbox | 每个库写 outbox，异步补偿 | 无需停机 | 引入消费者与至少一次语义，复杂度高 | ❌ 首单/GA 都不值得 |
| C. 两阶段写入 | 先写主、失败回滚次 | 改动小 | 回滚本身也可能失败；无真正原子性 | ❌ |

**首单**：把 `user_mem.db` 与 `chat_ctx.db` 合并为 `tenant_state.db`（一次停机、脚本迁移、保留原文件），立刻获得事务一致性，且不引入新组件。工作量 **1.5 人日**（库合并 1.0 + 接纳 §2.4 运行态表 0.5，见 A6）。
**GA**：`tenant_state.db` 整体迁入 PG，按 `tenant_id` 加列。

### 2.3 迁移步骤（GA，按租户逐个切）

1. **建 PG schema**：`tenants / users / mem_fact / mem_event / mem_policy / session_turn / session_summary / search_episode / usage`，全部带 `tenant_id`；索引按 `(tenant_id, uid)`。
2. **导出**：对每个租户的 `tenant_state.db` 做一致性快照（`VACUUM INTO`），离线导出 JSONL。
3. **导入**：幂等脚本（`INSERT ... ON CONFLICT`），带行数校验与抽样比对。
4. **切换**：后端选择做成**数据**而非进程配置——`tenants.state_backend`（首单放 `tenant.json`），请求按 tenant 解析并缓存 60s；`ST_STATE_BACKEND` 只作默认值。切换前停写 5 分钟，切换后只读验证 10 分钟，再开写。**修订（R-03）**：原写「`ST_STATE_BACKEND=sqlite|pg` 逐个切」不成立——进程级环境变量一改全租户一起切。
5. **回退**：把该租户的 `state_backend` 写回 `sqlite`，原文件保留 ≥ 7 天（§3.2）；版本闸门只校验**当前后端**的版本，避免两套版本号并存时检查错对象。

> 选择「停机切换」而不是双写：首单/早期 GA 规模下，**≥15 分钟**（停写 5 + 只读验证 10）的窗口可接受；双写带来的补偿逻辑是长期负债。

### 2.4 FTS5 → 托管 PG 的取舍

| 方案 | 说明 | 结论 |
|---|---|---|
| 语料保留 SQLite 快照 | 按版本构建 `corpus-vN.db`（**只读**：people/works/edges/people_fts/works_fts），API 只读挂载；FTS5 行为不变 | **✅ 首单 + GA 初期** |
| 运行态拆出 | `candidates / review_queue / people_status / answer_feedback / meta` 写入可写的 `tenant_state.db`（与 §2.2 合并的库同一个） | **✅ 必须**（见下） |
| 全量迁 PG + `tsvector` | 中文需 `zhparser/pg_jieba` 扩展；检索行为会漂移 | ❌ 暂不 |
| 外置向量库 | 新增组件与运维面 | ❌ 暂不 |

> **修订（审稿 R-01）**：原文写「语料只读」是错的。`scholar.db` 在运行期会被写：`review.decide()` 执行 `UPDATE people SET status=?`（`app/review.py:49`）、`INSERT OR REPLACE INTO review_queue`（`app/review.py:53`）；`expand.publish_expanded()` 写 `INSERT INTO people`（`app/expand.py:149`）、`INSERT INTO works`（`app/expand.py:171`）、`INSERT INTO people_fts`（`app/expand.py:604`）。
> 因此必须拆成「只读语料 + 可写运行态」两个库；否则首单第一次复核/发布就会 `attempt to write a readonly database`，多副本下复核状态还会分裂。
> **受影响**：`people.status` 停止作为可信状态，改由 `people_status(pid, status, decided_by, decided_at)` 承载；`review.py:45/49/67-70`、`expand.py:149` 与所有 `WHERE status=` 查询改成 join。`people_fts` 仍在只读库，跨库 join 用 `ATTACH` 或应用层拼装。**人日 +1.0（A14）**。

依据补充：`data/snapshot/demo.db` 仅 6.6 MB，完整库规模在百 MB 级，单文件分发可行；多副本同步同一版本文件（对象存储 + 启动校验 sha256）。**但「只读」只适用于语料表，不适用于运行态表。**

### 2.5 迁移工具与版本闸门（P0-7）

- 首单：每个库加 `schema_version` 表（`PRAGMA user_version` 也可）；`app/db.py:26-27` 的「打开即迁移」改为**版本不匹配直接抛错**，迁移只在显式命令执行。
- GA：PG 用 Alembic；SQLite 侧保留一个最小 up/down 脚本。
- 验收：`A-P0-7`（版本不匹配报错 + down 可执行 + `PRAGMA integrity_check` = ok）。

**改动点**：
| 文件 | 改动 | 人日 |
|---|---|---|
| `app/db.py:16-30` | 抽出 `ensure_version()`；`connect()` 只校验不迁移 | 1.5 |
| 新增 `scripts/migrate.py` | 显式 up/down + 版本表 | 1 |
| 新增 `tests/test_migrate.py` | A-P0-7 断言 | 0.5 |

---

## 3. 回滚方案（三条独立路径）

### 3.1 版本回滚（代码/镜像）

- 触发：新版本 5xx 率 > 2% 或核心验收回归失败。
- 步骤：镜像 tag 回退 → 重启副本 → 健康检查 `/health` → 冒烟 3 条 `/chat`。
- 前提：数据库版本必须**向后兼容**（只加列不删列）；若新版本做了不兼容迁移，禁止直接回退，走 §3.2。
- **修订（R-04）**：原写「三条独立」不成立——只要新版本推进了 schema 版本，旧镜像会被版本闸门拒绝，版本回滚和蓝绿都起不来。改为：
  1. 闸门**方向化**：`db_version > code_version` 时不直接拒绝，进入 `ST_DB_READONLY_ON_NEWER=1` 只读降级（读接口可用、写接口 503，`/status` 标红）；
  2. 迁移作为 **pre-deploy job** 先跑，应用蓝绿只切镜像，回滚不需要倒退 schema；
  3. 写路由清单（只读降级时返回 503）：**不在此处维护，以 `06-OSS-LAUNCH.md` §1.1 的 `WRITE_ROUTE_INVENTORY`（15 条）为唯一权威**，并落进 `app/readonly_routes.py` 由中间件与 CI 共同引用。**注意**：① 清单含两条「GET 但写库」（`GET /chat` `app/api.py:990`、`GET /chat/stream` `app/api.py:1015`），按 HTTP 方法判断会漏；② `POST /task`（`app/api.py:561`）与 `POST /feedback`（`app/api.py:936`）**当前无 `require_key`**，需一并补。（原此处列举的 `POST /topic/expand` **不存在**，真实路由是 `POST /library/expand`，`app/api.py:681`；该错误曾扩散到 02 §9，见 02 §12.3）
- 验证：`docker compose up -d` 用旧 tag，`/status` 版本号正确；人为把 `db_version` 调高 1，断言写接口 503、读接口 200。

### 3.2 数据回滚（快照恢复）

- 触发：迁移写坏、误删、数据不一致。
- 步骤：停写 → 取最近一次 `integrity_check=ok` 快照 → 恢复到新目录 → 行数与抽样比对 → 切流量。
- 目标：RPO ≤ 15 分钟（用户态）、≤ 1 小时（语料）；RTO ≤ 2 小时。
- 验证：`A-P0-8`（`scripts/drill_restore.py --rto-budget 7200`）。

### 3.3 发布回滚（蓝绿/流量切换）

- 触发：单租户故障、需要灰度回退。
- 步骤：LB 权重从 green 切回 blue → 观察 10 分钟 → 保留 green 供排查。
- 前提：两个版本共享同一 PG schema（兼容迁移）。
- 验证：切换后错误率回到基线。

> 关键约束：**先有备份，再做迁移**。P0-8 未完成前，P0-7 的迁移只能对副本做，不能碰生产。

---

## 4. 缓存与队列（Redis）

| 用途 | 键设计 | 失败降级 | 对应 |
|---|---|---|---|
| 限流 | `rl:{tenant}:{uid_or_ip}` 令牌桶 | Redis 不可用→**拒绝**（fail-closed）或降级到本地桶（仅单副本） | P0-4 |
| 并发闸门 | `chat:inflight:{tenant}` 计数 | 超限 429 | P0-1 |
| 配额计数 | `usage:{tenant}:{yyyymm}` | 不可用→记日志、按本地计数；不阻断（首单） | P1-2 |
| 任务队列 | 暂不上 | — | — |

**不做**：把会话或记忆放 Redis（可丢、需持久化）；qa_cache 保持现有 SQLite/内存实现，key 含 uid 与记忆指纹（`app/qa_cache.py:58-66`），跨用户零复用，**不能当成本杠杆**（03 §7.2）。

---

## 5. 模型网关与密钥（P0-9）

### 5.1 现状与风险

- `app/model_config.py:68-71` 把 `api_key` 明文写入 `data/model_config.json`，`chmod 600` 在 Windows 上基本无效；
- `app/llm.py:67-68` 的 key 只从环境读取，但运行时配置会写回环境（`model_config.apply`），**没有轮换机制**；
- 当前仓库无 Dockerfile，但 P0-6 一落地就有「打进镜像」的路径。

### 5.2 目标

1. 密钥只从 `LLM_API_KEY` 环境变量或 secret manager（Vault/K8s Secret）注入；`model_config.json` **只存非敏感项**（model/base_url/json_mode/价格），不存 key。
2. 轮换：双 key 重叠期（新旧都可用）→ 更新 secret → 热加载（不重启）→ 旧 key 失效。`app/llm.py` 每次调用重读环境，支持热切换（`app/model_config.py:79-100` 的 apply 思路可复用）。
3. 日志与 `/status`：统一脱敏，禁止输出 `Authorization`；`/status` 移除 `base_url`（P1-5）。

**改动点**：
| 文件 | 改动 | 人日 |
|---|---|---|
| `app/model_config.py:19-71` | 去掉 `api_key` 落盘；从 env/secret 读；写审计日志 | 1 |
| `app/llm.py:62-72` | key 读取加「轮换感知」（读最新 env，失败重试一次） | 0.5 |
| `app/api.py:134-156` | `/status` 去 `base_url` | 0.2 |
| 新增 `.dockerignore` | 排除 `.env*`、`data/`、`*.db`、`.git` | 0.3 |

### 5.2b 读写 key 分离（P0-2，审稿 R-06 补漏）

> 原文把 P0-9 写成「密钥治理」就收工，漏了 P0-2 本身。这是首单最容易被 F12 现场验证的一组。

- 现状：`app/api.py:43` 单把 `API_KEY`；写接口 `require_key`（`app/api.py:121-126`）与读鉴权中间件（`app/api.py:83-94`）用同一把；前端把 key 存 localStorage 并对所有请求附带（`web/index.html:421-437`）。
- 目标：`ST_READ_KEY`（可下发浏览器）与 `ST_ADMIN_KEY`（仅服务端/运维）；写接口只认 admin；前端只持读 key；`/status` 的 `read_auth` 判断同步改（`app/api.py:143-144`，否则拆 key 后会恒为 False）。
- 改动点：`app/api.py:43/83-94/121-126/143-144`、`web/index.html:421-437`、新增 `tests/test_auth.py`。
- 人日：**2**（与 00-READINESS 一致；审稿建议 3，但我按「一个中间件 + 一个依赖 + 前端 header + 测试」估，未采纳上调，风险记在 §11）。
- 验收：`A-P0-2`（read key 打写接口 401/403，admin 200）。

### 5.3 身份方案口径（P0-3，必须分行）

| 方案 | 内容 | 人日 | 采用 |
|---|---|---|---|
| **invite-only** | 运营手工建账号/发 token；服务端签发不透明 token；`uid` 从 token 解析 | **4** | **✅ 04 基线** |
| 自助注册 | 注册/邮箱验证/找回密码/账号回收 | **+5~8** | **开源版不做**（见 04 §6）；仅为自托管者改造时的参考估算 |

两种口径**不得混用**。**开源发布采用第一种的简化形态**：不提供账号体系，改以「读写 key 分离 + 写接口默认禁用」收敛越权面（见 04 §6）；自助注册仅作为自托管者自行改造时的参考。

**写入口清单（`uid` 从 token 解析必须覆盖全部，漏一个投毒路径就还在）**：
`POST /chat`（`app/api.py:981-983`）、`GET /chat/stream`（`app/api.py:1015-1017`）、`POST /memory/fact`（`app/api.py:590`）、`POST /memory/feedback`（`app/api.py:605`）。其中 `/chat` 与 `/chat/stream` 的 `uid` 会经 Agent 的 `user_memory.add_fact`（`app/agent_llm.py:262`）落库，属于持久化写。

---

## 6. SSRF 出口限制（P0-10）

- 现状：`app/model_config.py:40-42` 只校验 scheme；`/model/config` 保存后立即 `apply()`（`app/api.py:172-181`），形成持续外带通道；`app/llm.py:127/191/232/270` 对 `base_url()` 发起真实 POST。
- 措施：
  1. `base_url` **域名白名单**（配置项，默认只放已核验的模型厂商域名）；
  2. 域名解析后校验 IP，拒绝 `127/8`、`10/8`、`172.16/12`、`192.168/16`、`169.254/16`、`::1`、`fd00::/8`；
  3. httpx `follow_redirects=False`（**默认已是 False**，显式写死防回退，0 工时）；
  4. 出口走固定 egress 代理/防火墙；
  5. 每次变更写审计日志（谁、前后值）。
- 验收：`A-P0-10` 三例返回 400。
- 人日：1.0（不含运维侧 egress 配置）。

---

## 7. 交付载体与 CI/CD（P0-6）

### 7.1 容器

```dockerfile
# 单阶段即可：仓库没有 [build-system]（pyproject.toml 无 build-system 段），
# `pip install .` 会失败；按现有 scripts/setup.sh 的方式用 requirements.txt 装依赖。
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && pip uninstall -y pytest   # 运行镜像不带测试依赖（或改用 requirements-prod.txt）
COPY app ./app
COPY web ./web
COPY scripts ./scripts
ENV ST_DB=/data/corpus/corpus-v1.db
EXPOSE 8020
CMD ["uvicorn","app.api:app","--host","0.0.0.0","--port","8020"]
```

> 依据：`requirements.txt` 是实际安装入口（`scripts/setup.sh:27` 用的是 `pip install -r requirements.txt`）；`pyproject.toml` 只声明 `[project]` 与工具配置，没有 `[build-system]`，直接 `pip install .` 不可用。

**`.dockerignore`（必须）**：`.env`、`.env.*`、`data/`、`logs/`、`*.db`、`*.db-wal`、`*.db-shm`、`.git/`、`tests/`、`eval/`、`.pytest_cache/`。

**compose**：`api` + `caddy`（TLS/反代）+ `redis`；`corpus` 以只读卷挂载；`pg` 在 GA 加。

### 7.2 CI/CD 增补

现状 `.github/workflows/ci.yml` 只有 pytest + `check_readme.py` + `compileall`。**修订（R-05）**：`ci.yml:19` 硬编码 5 个包（不读 `requirements.txt`），`ci.yml:27` 的 `compileall` 只编译不 import——A7/A8/A13 要引入的 `redis`、`prometheus_client`、`alembic`、`psycopg` 现在都不在依赖里，合入即 ImportError 且 CI 抓不到。

增补（按顺序）：
0. **依赖真源**：CI 改为 `pip install -r requirements.txt -r requirements-dev.txt`；新增依赖必须先落 requirements，禁止在 workflow 里硬编码包名；
1. `ruff check`（`pyproject.toml:28-34` 已有配置但 CI 未跑）；
2. **import 冒烟**：`python -c "import app.api"`（补上 `compileall` 抓不到的导入错误）；
3. `pip check`（依赖冲突）；
4. `docker build` + 镜像内「无 `.env`/无 key」断言（复用 A-P0-6）；
5. 迁移测试（A-P0-7）；
6. 发布：tag → 构建镜像 → 推 GHCR → 自托管者 `docker compose pull && up -d` → 冒烟。
- 人日：**2.0**（CI，含依赖整理与两 job 拆分）+ 0.5（发布脚本）。若坚持「CI 不装重排依赖」，拆 `test-lite`（不装 transformers/onnxruntime）与 `test-full` 两个 job。

---

## 8. 可观测（P0-5）

| 层 | 内容 | 实现 |
|---|---|---|
| 请求日志 | `request_id, tenant, uid, path, status, latency_ms` | `logging` + JSON formatter（不引重依赖） |
| LLM 日志 | `model, prompt_tokens, completion_tokens, cost_usd, steps` | 复用 `app/agent_llm.py` 已有的 `cost_usd` |
| 指标 | `chat_requests_total`, `chat_latency_seconds`, `llm_tokens_total`, `llm_cost_usd_total`, `rate_limited_total` | `prometheus_client`，`/metrics` |
| 告警 | 5xx 率、p95 延迟、成本日增、备份失败 | 先接一项（备份失败） |
| 审计 | 配置变更、复核决策 `by` 身份 | 写当日 JSONL + 保留 90 天 |

依据：全仓 `grep -rn "logging\|logger" app/*.py` 零命中。人日：3。

---

## 9. 容量与性能

| 项 | 现状依据 | 目标 | 方法 |
|---|---|---|---|
| 语料规模 | 47,678 人 / 12,221 篇（`README.md:31`） | 单文件 ≤ 500 MB | 构建时校验 |
| Agent 延迟 | p50 7–8s、首答 ~4.6s（`README.md:133`、`DEPLOY.md:61`） | p50 ≤ 8s、p95 ≤ 20s | LLM 主导，不做 DB 优化；超时 90s |
| 并发 | 单机 SQLite 几十并发写排队（`DEPLOY.md:60`） | 50 并发用户 | PG + 连接池 10–20；压测 locust/k6 |
| 写放大 | 每次 `/chat` 写记忆/会话/episode | 每租户 ≤ 50 写/分钟 | 合并库 + 批量提交 |
| 扩容 | 单进程 | API 2–4 副本 | 无状态 + Redis 限流 |

**退路**：若 PG 迁移前并发顶不住，先做「读副本 + 单写」与「会话写异步化」，不提前做多租户。

---

## 10. 建议清单（P0/P1/P2 · 影响 · 改哪里 · 怎么改 · 人日 · 风险）

| ID | 级别 | 建议 | 改哪里 | 怎么改 | 人日 | 风险 |
|---|---|---|---|---|---|---|
| A1 | P0 | 版本闸门 + 迁移脚本 | `app/db.py:16-30` + 新增 `scripts/migrate.py` + `tests/test_migrate.py` | 打开只校验不迁移；显式 up/down | 3 | 旧库首次启动需显式迁移 |
| A2 | P0 | 备份/恢复 | 新增 `scripts/backup.sh`/`restore.sh`/`drill_restore.py` | 用户态 15min（litestream 或滚动 `.backup`）+ 语料每日 + 每周演练；**修订 R-02：2→3** | 3 | 备份文件本身要异地 |
| A3 | P0 | 容器化 | 新增 Dockerfile/.dockerignore/compose | 见 §7.1 | 2 | 语料挂载路径需配置化 |
| A4 | P0 | 密钥治理 | `app/model_config.py:19-71`、`app/llm.py:60-72`、`app/api.py:134-156` | 去明文、热轮换、脱敏；**修订 R-06：2→2.5**（配置迁移 + `read_auth` 同步 + runbook） | 2.5 | Windows 文件权限无效，需靠注入 |
| A5 | P0 | SSRF 出口 | `app/model_config.py:40-42`、新增网关校验 | 白名单 + 内网段拒绝 + 审计 | 1.0 | 自建模型端点需加白名单 |
| A6 | P0 | 首单运行态合并 | `app/context.py:21`、`app/user_memory.py:26` | 合并为 `tenant_state.db`，脚本迁移；**修订 R-01：1→1.5**（含运行态表） | 1.5 | 停机窗口 10 分钟；**不在 00 的 P0 矩阵内，属首单附加项** |
| A7 | P1 | PG 迁移 | 新增 `app/pg.py` + Alembic | 按 §2.3 逐租户切；**修订 R-03/R-06：4→6** | 6 | 中文排序/时间字段类型；双后端抽象 |
| A8 | P0 | Redis 限流 | `app/api.py:96-118` | 令牌桶移到 Redis，按租户键；**级别由 P1 改回 P0（R-06）** | 2 | Redis 故障策略要定 |
| A9 | P1 | CI 增补 | `.github/workflows/ci.yml` | requirements 真源 + ruff/import 冒烟/pip check/docker/迁移测试；**R-05：1.5→2** | 2 | 镜像构建时间；重依赖可拆 job |
| A10 | P2 | 语料版本化 | 构建脚本 + 对象存储 | sha256 校验 + 版本清单 | 1 | 多副本一致性 |
| A11 | P0 | 读写 key 分离 | `app/api.py:43/83-94/121-126/143-144`、`web/index.html:421-437` | `ST_READ_KEY` / `ST_ADMIN_KEY`；前端只持读 key | 2 | 前端需改 header；旧 key 迁移 |
| A12 | P0 | `/chat/stream` 闸门 | `app/api.py:1015-1017` + `96-118` | 入口加 `_chat_gate`；中间件按 `/chat` 前缀；删除 `_RATE.clear()` 重置 | 1.5 | 并发在途需压测 |
| A13 | P0 | 可观测 | 新增日志/metrics 层 | 请求ID + token/cost 字段 + `/metrics` | 3 | 无现成依赖，先只做核心指标 |
| A14 | P1 | 语料/运行态拆分 | `app/review.py:45-53`、`app/expand.py:149/171/604` | `people_status` 表 + 查询改 join；语料只读 | 1 | 跨库 join；统计口径重写 |
| A15 | P0 | 身份 token 化 | `app/api.py:575/583/981-983/1015-1017/590/605` | invite-only；`uid` 从 token 解析 | 4 | 与 A11 同批上线 |

**合计**：P0 = **25.5**（= `00-READINESS.md` 的 P0 24.0 + A6 的 1.5 运行态合并，后者不属 P0 矩阵）；P1 = **9.0**；P2 = 1。**A11/A12/A13/A15 是审稿 R-06 补的缺口，原 A 清单漏了 P0-1/P0-2/P0-5 与身份项。**

---

## 11. 未决问题（发布前需确认）

1. 开源默认形态确定为「单机 SQLite + 备份脚本」，PG 迁移作为可选方案保留在本文档——不阻塞发布。
2. 语料再分发条款（摘要字段）——需法务书面确认（02 §T6）。
3. 模型端点是否允许自建/内网——决定 SSRF 白名单策略。
4. 是否要求 SSO/自助注册——决定 P0-3 走 invite-only 还是 +5~8 人日。
