# 07-STATUS：P0 实现状态

> 快照时间：2026-11-29。基线文档见 `00-READINESS.md`、`06-OSS-LAUNCH.md`；本文件记录**代码实际落点**与设计差异。

## 已完成（11/11，CI 绿）

| P0 | 实现 | 验证 |
|---|---|---|
| P0-1 流式限流 | `_chat_gate` 按 `/chat` 前缀中间件覆盖，含 `/chat/stream`；`OrderedDict` 有界淘汰 | `tests/test_chat_rate.py`、CI |
| P0-2 读写 key 分离 | `ST_READ_KEY` / `ST_ADMIN_KEY`；旧 `ST_API_KEY` 单向兼容；前端只持读 key | `tests/test_read_auth.py`、`test_api_security.py` |
| P0-3 uid 归属 | `app/user_auth.py`：HMAC 用户令牌，`POST /auth/token` 由 admin 签发；`/chat`、`/memory/*` 的 uid 从 `X-User-Token` 解析 | `tests/test_user_auth.py` |
| P0-4 限流键 | 有令牌按 `uid`，否则按 `ST_TRUST_PROXY` 可信 IP；有界淘汰 | 同上 + `test_chat_rate.py` |
| P0-5 可观测 | `app/obs.py`：`X-Request-ID`、JSON 日志、`/metrics` | `tests/test_obs.py` |
| P0-6 交付载体 | `Dockerfile` + `docker-compose.yml` + `.dockerignore`；非 root、只读 demo | CI `docker` job（15 步） |
| P0-7 迁移版本 | `app/migrations.py`：`PRAGMA user_version`、显式 `scripts/migrate.py up/down`；`connect()` 版本不匹配抛错 | `tests/test_migrations.py` |
| P0-8 备份恢复 | `scripts/backup_sqlite.py` / `restore_sqlite.py`；backup API、manifest 哈希/行数、暂存发布 | `tests/test_backup_restore.py` + 实测演练 |
| P0-9 密钥治理 | `data/secrets.json`（0600）+ 环境变量优先；旧明文自动迁移；热轮换 | `tests/test_secrets.py` |
| P0-10 SSRF | `app/netguard.py`：私网/回环/link-local 拦截、`ST_MODEL_HOST_ALLOWLIST`、请求前复核、禁重定向 | `tests/test_ssrf.py` |
| P0-11 匿名入口 | `/task`、`/feedback` 加 `require_key`；`/task` 不再匿名跑子代理 | `test_api_security.py`、CI |

## 与 00/06 设计的差异

- **P0-7**：用 `PRAGMA user_version` 而非版本表；旧库首次连接做一次性基线采纳（补列/补表/打版本），之后不再自动迁移；只读 demo 库已打 v1，连接不写。
- **P0-9**：密钥落 `data/secrets.json` 而不是只靠环境变量；环境变量优先级更高；`model_config.json` 不再含 `api_key`。
- **P0-10**：`ST_MODEL_HOST_ALLOWLIST` 显式放行自建内网端点；解析失败不在保存时拒绝（离线环境），在请求前复核。
- **P0-3**：是 invite-only 的 HMAC 令牌，不是完整账号体系；未配置 `ST_USER_TOKEN_SECRET` 时保持旧的单机行为，公网部署必须配置。
- **P0-5**：stdlib JSON 日志 + 进程内指标，未引入 Prometheus client；多 worker 需换多进程模式。

## P1-1 多租户（基础版已完成）

- `app/tenant.py`：库-per-tenant，`ST_TENANT_DIR`，请求级 ContextVar；
- `db.connect()` 与 `chat_ctx.db` / `user_mem.db` 全部跟随租户目录；
- 令牌可绑定租户（`POST /auth/token?...&tenant_id=`），头与令牌不一致 403；
- `scripts/tenant.py create|list`；
- 管理 API：`GET /tenants`、`POST /tenants`、`GET /tenants/{id}`（详情含规模/当月花费），创建动作进审计链。

**边界**：未配令牌时 `X-Tenant-ID` 只是自声明，不能作为安全边界；没有删除接口、按租户配额与跨租户统计。

## P1-2 用量与预算（基础版已完成）

- `app/pricing.py`：模型→单价映射，修掉“换模型仍按旧价记账”；
- `app/usage.py`：每次成功 LLM 调用落 `llm_usage`（uid/tokens/cost/时间）；
- `app/quota.py`：个人/租户月度预算，80% soft 日志、100% 402；
- `GET /usage` 返回用量与预算状态。

**边界**：只统计成功调用；流式路径的 usage 视提供商返回而定；只读库无法记账（`usage_available=false`），不影响回答。

## P1-7 审计（基础版已完成）

- `app/audit.py`：NDJSON 哈希链（`prev_hash`/`hash`/`seq`），支持 HMAC；
- 中间件对管理写路径（`/model/config`、`/review/`、`/library/`、`/memory/fact`、`/auth/token`）自动记录；
- `GET /audit?verify=true`（admin）返回条目并校验整链，篡改定位到行号；
- `ST_AUDIT_WEBHOOK`：后台单 worker 按 seq 顺序外送，失败只记指标，不阻塞业务。

**边界**：同机日志可被整链重写；外送可缓解，但真正的 WORM/外部锚定仍需部署方接入 SIEM。

## 剩余（GA/P1）

- 租户管理 UI、按租户配额与跨租户统计
- 外部 WORM / 链头锚定（SIEM 接入已有 webhook）
- ORCID 硬化、抽象再分发授权（法务）
- 全量库评测（demo 子集结论不可外推）

## 复验命令

```bash
python -m pytest tests -q          # 452 函数 / 537 项
python scripts/check_readme.py
python scripts/check_demo_snapshot.py
python -m scripts.migrate status --db data/scholar.db
```
