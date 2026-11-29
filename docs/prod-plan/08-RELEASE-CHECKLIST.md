# 08-RELEASE-CHECKLIST：发布前总检

> 日期：2026-11-29 · 代码：`4ef7811`（main） · 方式：从 GitHub **干净 clone**，本地起服务逐项打点；Docker 本机不可用，镜像部分由 CI 的 `docker` job 背书。

## 总检结果

| # | 检查项 | 命令/动作 | 结果 |
|---|---|---|---|
| 1 | 干净 clone 可启动 | `git clone … && uvicorn app.api:app` | ✅ `/health` 200 |
| 2 | demo 库 schema 版本 | `python scripts/migrate.py status --db data/snapshot/demo.db` | ✅ `current=v1 target=v1 pending=none` |
| 3 | 零 key demo 问答 | `GET /chat?q=推荐几篇关于 jaundice 的论文` | ✅ 200，`engine=classic`，`citations=1` |
| 4 | 写接口 fail-closed | `POST /model/config`（无 key 实例） | ✅ 503 |
| 5 | 读鉴权 | `GET /status`（带/不带 read key） | ✅ 200 / 200（`/status` 属开放端点） |
| 6 | 管理鉴权 | `POST /model/config` 用 read key | ✅ 403 |
| 7 | 用户令牌 | `POST /auth/token?uid=alice&tenant_id=acme` | ✅ 返回 69 字符令牌 |
| 8 | uid 不可自填 | `GET /chat?uid=demo`（无令牌） | ✅ 401 |
| 9 | 匿名问答仍可用 | `GET /chat`（不带 uid、不带令牌） | ✅ 200，citations=1 |
| 10 | 租户创建 | `POST /tenants {"id":"acme"}` | ✅ 200，含 `kv`/`search_episode` 表 |
| 11 | 租户隔离 | 用 acme 令牌查 jaundice | ✅ 200，`kb_refused=true`，citations=0（空库） |
| 12 | 租户列表 | `GET /tenants` | ✅ 返回 acme 的规模/花费 |
| 13 | 审计链 | `GET /audit?verify=true` | ✅ `ok=true`，条目带 `request_id` |
| 14 | 指标 | `GET /metrics` | ✅ HTTP/chat/延迟/审计外送计数均在 |
| 15 | 迁移闸门 | `scripts/migrate.py status` | ✅ 不自动升级，版本一致 |
| 16 | 备份/恢复 | 见 P0-8 演练（`RESTORE_OK`，六表行数一致） | ✅ 已单独验证 |
| 17 | CI `test` | GitHub Actions | ✅ 绿 |
| 18 | CI `docker` | 镜像构建/容器只读挂载/零 key 检索/空库负控 | ✅ 绿 |

## 总检查出并修复的两个 bug（`4ef7811`）

1. **新建租户的空库缺运行时表**：`ensure_schema` 只建 `schema.sql` 里的表，而 `kv`（问答缓存）和 `search_episode` 由 `memory.py` / `episodes.py` 运行时创建。新建租户后第一次 `/chat` 直接 500（`no such table: kv`）。
   修复：创建租户时同时执行这两个模块的 DDL，并加回归测试断言 `kv`/`search_episode` 存在。
2. **开启用户令牌后 demo 问答被误伤**：`ST_USER_TOKEN_SECRET` 一设，所有 `/chat` 都要求 `X-User-Token`，包括不带 uid 的匿名只读问答。
   修复：只有 `uid` 非空时才要求令牌；匿名问答保持可用，但不能冒充 uid。已写进 DEPLOY。

## 已知限制（发布时应写进 README/DEPLOY）

- 本机无 Docker，**镜像未在本机验证**；结论来自 CI 的 ubuntu runner。
- 审计 webhook 是 best-effort，进程崩溃会丢队列中的条目；WORM/链头锚定需部署方接 SIEM。
- 租户只有管理 API，没有 UI；没有删除接口（手工归档）。
- demo 子集（60 人/1200 篇）结论不可外推到全量库。
- `eval/lung_cancer_rewrite.jsonl` 是否定实验，不是基线。

## 结论

**可发布为公开开源版本**（单租户 + demo 开箱即用；多租户需配 `ST_USER_TOKEN_SECRET`）。发布说明里必须保留上面的已知限制，不要把 CI 的容器结果说成本机验证。
