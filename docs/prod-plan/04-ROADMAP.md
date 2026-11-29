# 04-ROADMAP：2 周 OSS 发布 + 2 周硬化

> owner：Claude Code。**本项目不做商业化**，目标是 GitHub 开源发布（仓库已公开、MIT）。
> 工程依据：`01-ARCH.md`、`02-SECURITY.md`、`06-OSS-LAUNCH.md`。验收ID 引用 `00-READINESS.md` 的 `A-P0-*`。
> 定价、毛利、客户、试点相关内容已全部移出，见 `docs/internal/`（不属于发布物）。

---

## 0. 验收口径（开源口径，替代原商业口径）

> 原 E1–E6（试点工程门槛）与业务指标已作废。本轮只认下面 5 条，**每条都能在干净机器上跑**。

| 编号 | 验收 | 命令 / 判据 |
|---|---|---|
| **O1** | 干净机器 `docker compose up` 后能打开页面并完成一次检索 | 新机器（无 Python 环境、无 `.env`）：`git clone && docker compose up -d` → 浏览器打开 `http://localhost:8020` → 输入一个检索问题 → **5 分钟内**拿到带引用的结果。**demo 库以只读卷挂载**（验证容器不写用户机器上的仓库文件） |
| **O2** | CI 全绿且含 docker build | `.github/workflows/ci.yml` 跑完全绿，且包含 `docker build` 步骤 |
| **O3** | 镜像内搜不到任何密钥 | `docker run --rm <img> sh -c 'test ! -e /app/.env && ! grep -rIl "sk-" /app 2>/dev/null; echo OK'` → `OK`；`docker history <img>` 无 key |
| **O4** | 备份恢复演练通过 | `bash scripts/backup.sh && bash scripts/restore.sh --to /tmp/chk` → 行数一致 + `PRAGMA integrity_check=ok` |
| **O5** | README 快速开始逐条可复现 | 由**未参与开发的人**照着 README 执行，每条命令都成功，不需要读源码补步骤 |

**出口定义**：O1–O5 全过即可打 tag 发布。O1 是最高优先级——它失败意味着没有人会留下来看第二眼。

---

## 1. W1 · 容器化 + demo 模式 + README 快速开始

**目标：让 O1 成立。** 本周结束时，陌生人应该能跑起来。

| 交付 | 内容 | 验收 | 人日 |
|---|---|---|---|
| Dockerfile | **单阶段**（仓库无 `[build-system]`，`pip install .` 不可用；按 `requirements.txt` 安装，与 `scripts/setup.sh:27` 同源） | **A-P0-6** + `docker build` 成功 | 1 |
| `.dockerignore` | 排除 `.env`、`.env.*`、`data/`、`logs/`、`*.db*`、`.git/`、`tests/`、`eval/` | **A-P0-6**、O3 | 0.3 |
| docker-compose.yml | `api` 服务 + 只读挂载 demo 库；一条命令起 | O1 | 0.7 |
| **demo 模式** | `ST_CHAT_ENGINE=classic` + `ST_DB=data/snapshot/demo.db`，**无需任何 API key**；`/status` 明确标注当前处于 demo 模式 | 不配 `.env` 也能完成一次检索 | 1 |
| **只读契约（新增，阻塞 O1）** | 当前**做不到只读**，但不是"启动即崩"，分三档（实测）：<br>① **`data/` 整体 ro 挂载 → 启动即失败**：`app/context.py:25-26` 先 `mkdir` 再 `connect` 会创建 `chat_ctx.db`，`app/user_memory.py:70-71` 同构；<br>② **`demo.db` ro + 任何问答 → 运行期失败**：`app/memory.py:77` `INSERT INTO kv`（`app/api.py:930` 每次问答都调）；<br>③ **`demo.db` 一旦落后于 schema → 启动即失败**：`app/db.py:26-28` 首次打开就写。**当前快照不触发**（实测缺失列 0、20 个对象全为 `IF NOT EXISTS`，只读连接上零写入），属定时炸弹而非现状缺陷。<br>修法是**同一个** `ST_READONLY=1`（关写路由 + 跳过 migrate/executescript + 跳过 mkdir），不是三个修法。<br>**⚠️ 写路由不能按 HTTP 方法判断**：`POST /chat`（`app/api.py:987`）与 `GET /chat`（`app/api.py:995`）**共用同一个 `_timed_supervise`**，拦 POST 不拦 GET 等于没拦；`GET /chat/stream`（`app/api.py:1015`）同理。完整写路由清单只在 `02-SECURITY.md` §9.5 维护一份，**本文件与 06 均引用、不复制** | 只读挂载下 `docker compose up` 能完成一次检索，且仓库文件 mtime 不变 | 1.5 |
| **精简依赖 + 词法总闸门（新增）** | demo 镜像装 `requirements-demo.txt`（`fastapi`/`uvicorn`/`langgraph`/`numpy`/`httpx`），**省掉 transformers/onnxruntime/torch**——这三个都是函数内延迟导入（`app/embed.py:22/34`、`app/rerank_ce.py:25`），省掉可大幅压缩镜像与首拉时间。<br>**⚠️ 但不能只删依赖**：`app/search.py:256` 的 `search_dense` 在函数内 `from app.embed import encode_one`（内部 `import torch`）**无 try/except**，`search_hybrid` 调用它同样不捕获 → 缺包时是 `ImportError` 崩溃，**不是降级**。必须新增词法总闸门：检测向量/重排不可用时整体走 FTS5 词法路径，并在 `/status` 与 UI 标注「当前为词法模式，语义与跨语言召回弱化」 | 最小集镜像下完成一次检索，`/status` 正确标注降级 | 1 |
| README 快速开始 | 三行以内起服务；写明 demo 模式与完整模式的区别；标注需要 key 的功能 | O5 | 0.5 |
| **周出口** | — | **O1 成立：干净机器 clone → up → 完成一次检索（demo 库只读挂载 + 最小依赖集）** | **6.0** |

> 为什么 demo 模式排在第一周：开源项目的第一道流失发生在「要我先去申请一个 API key」。`ST_CHAT_ENGINE=classic` 已有确定性链路，复用它即可实现零 key 体验，不需要新写引擎。

---

## 2. W2 · 安全默认 + 备份/迁移

**目标：公开演示不会被一夜刷爆，数据不会丢。**

| 交付 | 验收ID | 内容 | 人日 |
|---|---|---|---|
| 流式接口限流 | A-P0-1 | `chat_stream`（`app/api.py:1015`）加闸门 + 中间件按 `/chat` 前缀统一 + 删除 `_RATE.clear()` 重置分支（`app/api.py:110-111`） | 1.5 |
| 可信 IP 限流键 | A-P0-4 | 新增 `ST_TRUST_PROXY` 白名单并解析 `X-Forwarded-For`——`grep -rn ST_TRUST_PROXY app/` **零命中**，`DEPLOY.md:69` 只把它列为待细化设想，代码从未实现；`README.md:100` 的快速开始直接 `--host 0.0.0.0` | 2 |
| 读写 key 分离 | A-P0-2 | `ST_READ_KEY` / `ST_ADMIN_KEY`；**开源默认：读接口开放、写接口未配 admin key 时直接禁用**（fail-closed） | 2 |
| **补两条漏网写路由（新增）** | A-P0-11 | `POST /task`（`app/api.py:560-562`）**无鉴权无限流且跑子代理**、`POST /feedback`（`app/api.py:936-940`）**无鉴权写库** —— 此前所有文档漏报。连同**路由表断言测试**一起做：遍历 `app.routes` 断言所有非 GET 路由已被拦截，防止再漏 | 1.0 |
| SSRF 白名单 | A-P0-10 | `base_url`（`app/model_config.py:40-42`）加域名白名单 + 内网段拒绝 + 审计 | 1.0 |
| **密钥治理（补漏）** | **A-P0-9** | 此前 04 漏列。密钥只从环境/secret 注入；`data/model_config.json` 去 `api_key` 明文（`app/model_config.py:68-71`，且 `chmod 600` 在 Windows 无效）；支持热轮换不重建镜像；日志与 `/status` 统一脱敏（`app/api.py:141` 回显 `base_url`，另见 P1-5） | 2.5 |
| 备份/恢复 | A-P0-8 | `scripts/backup.sh` / `restore.sh` / `drill_restore.py`（`.backup`，不用 `cp`） | 2 |
| 迁移版本号 | A-P0-7 | `connect()`（`app/db.py:26-27`）改为版本不匹配报错，不再自动改库；`scripts/migrate.py` 显式 up/down | 3 |
| **周出口** | — | **A-P0-1/2/4/7/8/9/10/11 全绿；O4 通过** | **15.0** |

> 开源场景的 RPO/RTO 口径与 SaaS 不同：自托管者各自决定频率，我们只需交付**可用的脚本 + 一次可复现的演练**，不承诺 15 分钟 RPO。具体口径见 `06-OSS-LAUNCH.md`。

---

## 3. W3 · 发布工程 + CI 强化

**目标：让 O2 成立，并让贡献者有路可走。**

| 交付 | 内容 | 验收 | 人日 |
|---|---|---|---|
| CI 依赖真源 | 改为 `pip install -r requirements.txt`（现 `ci.yml:19` 硬编码 5 个包） | 新增依赖不会漏装 | 0.5 |
| CI 增强 | `ruff check`（`pyproject.toml:28-34` 已配但 CI 未跑）、`python -c "import app.api"` 冒烟（补 `compileall` 抓不到的导入错）、`pip-audit`、`docker build` | O2 | 1.5 |
| 迁移测试 | `tests/test_migrate.py` | A-P0-7 | 0.5 |
| GHCR 发布 | tag → 构建 → 推 `ghcr.io/<org>/researchscout` | 镜像可被 `docker pull` | 1 |
| 社区工程 | `SECURITY.md`（漏洞报告流程）、`CONTRIBUTING.md`、Issue/PR 模板、`CHANGELOG.md` | 文件齐备且链接可达 | 1 |
| **仓库门面清理（新增）** | `.gitignore:26` 只写了 `scripts/_*.sh`，**漏了 `.py`** → **25 个 `_*` 草稿被跟踪在 `scripts/` 直接目录下**（21 个调试/实验脚本如 `_core_dbg3.py`/`_route_probe2.py`/`_chan_matrix.py` + 3 个一次性运维 + 3 个杂项）。公开仓库第一眼看到的就是这些。<br>修法：`git rm --cached scripts/_*` + `.gitignore` 规则改为 **`scripts/_*`（不要写 `scripts/**/_*`）**。<br>**两条已验证的前提**：① `git grep "scripts/_"` 在所有被跟踪文件中**零引用** → 纯删，不会牵出 CI 红；② `scripts/archive/` 下另有 2 个 `_*`（`_archive_scripts.sh`、`_ls_scripts.sh`）属历史归档**应保留**，`scripts/_*` 只匹配直接子文件、正好避开，递归通配会误删 | `git ls-files scripts/ \| grep '^scripts/_'` 为空，且 `scripts/archive/` 下 49 个文件不变 | 0.1 |
| **NOTICE** | OpenAlex CC0 声明 + demo 子集来源与构建方式 + **abstract 再分发边界**（摘要源自 Crossref 倒排索引，与 CC0 不是同一回事）+ `data/snapshot/demo.db` 中 58 条 ORCID 的处置（首发走 A 方案：声明而非脱敏） | 见 §5 | 0.5 |
| demo 库改为构建时生成 | **与 D2 的 C 方案合并**：既脱敏，又顺带消除只读契约第 ③ 档（快照漂移）的隐患——两件事是同一个动作 | 构建脚本产出的库通过 O1 | （计入 D2 的 1.5） |
| 可观测（轻量） | 请求日志 + 基本指标（开源版不堆面板） | A-P0-5 | 1.5 |
| **周出口** | — | **O2、O3 成立；社区文件齐备；仓库目录干净** | **6.6** |

---

## 4. W4 · 发布演练

**目标：用别人的手验证，不是用自己的手。**

| 项 | 内容 | 判据 |
|---|---|---|
| 干净机器演练 | 全新环境：`git clone` → `docker compose up` → 跑通 demo | **O1**（含计时，必须 ≤ 5 分钟） |
| 第三方复现 | 找一位未参与开发的人照 README 走一遍，全程不许问作者 | **O5**；每个卡点都记成 issue |
| 全量验收 | O1–O5 逐条过 | 任一不过则不打 tag |
| 发布 | 打 tag → GHCR 镜像 → GitHub Release（附 CHANGELOG） | 镜像与 tag 一致 |
| **阶段出口** | — | **O1–O5 全过 → 发布** |

**合计：6.0 + 15.0 + 6.6 + 2（演练与发布）+ 0.5（D1/D2 的 NOTICE 与说明）= 30.1 人日**，约 1 人 5 周或 2 人 2.5 周。

---

## 5. 发布前的决策与待确认项

### 5.1 已决策（本轮确定，不再重开）

| # | 事项 | 决定 | 影响 |
|---|---|---|---|
| **D1** | **是否挂官方公开 demo 实例** | **不挂。** 仓库只提供 `docker compose up` + demo 模式（零 key、本地跑）；需要在线体验的用截图/GIF 代替 | 这是把多条风险「乘 0」的开关——不挂官方实例，就没有「用维护者的 key 给全互联网付费」这回事。`app/agent_llm.py:29` 的 `BUDGET_USD=0.03` 是**单次调用上限，挡不住刷量**，极易被误读为"已有预算控制"。额外成本 0.3 人日 |
| **D2** | **`demo.db` 的 58 条 ORCID** | **A 先发、C 排硬化期。** 发布前写 NOTICE 说明来源与依据（0.2 人日）；硬化期改为脱敏重建或构建脚本生成（1.5 人日） | 保住 O1 的「5 分钟跑起来」，同时给出处置路径 |

> **D2 的一条红线**：**不要用 `git filter-repo` 重写历史来「解决」这件事**。该文件存在于 **25 个 commit**（`git log --follow -- data/snapshot/demo.db \| wc -l` = 25），且仓库已公开——fork 与既有 clone 拿不回来。重写历史只会制造「已清理」的假象，比坦率声明更糟。

### 5.2 仍需确认（不阻塞发布，但 NOTICE 里要写实）

| # | 问题 | 现状 | 处理 |
|---|---|---|---|
| 1 | **abstract 再分发边界** | `README.md:256` 写「数据来自 OpenAlex（CC0）」，但摘要源自 Crossref 的倒排索引，是否同受 CC0 覆盖**未确认** | NOTICE 标【需自行核实】，不替上游下结论 |

---

## 6. 不做什么

| 不做 | 原因 |
|---|---|
| 多租户 / 租户隔离 | 开源自托管场景无此需求（原 P1-1） |
| 计量计费 / 配额闸门 | 同上（原 P1-2）；预算控制交给自托管者的限流配置 |
| 自助注册 / SSO | 开源版不提供账号体系 |
| **P0-3 的 token 化身份（4 人日）** | **开源版不做**——`uid` 越权面改用「读写 key 分离（A-P0-2）+ 写接口未配 admin key 时默认禁用 + 只读层」收敛。**代价要说清**：同一自托管实例内，使用者之间的记忆仍无隔离（`app/api.py:575/583` 的 `uid` 仍由调用方给），这是开源版的已知边界，须写进 README 与 SECURITY.md，不能默认用户知道 |
| 托管数据库迁移（PG） | 开源默认单机 SQLite 即可；PG 作为可选方案留在 `01-ARCH.md` |
| 官方公开实例 | **已决策不挂**（见 §5.1 D1）：避免用维护者的 key 给全互联网付费 |

---

## 7. 口径说明

- P0 编号与人日以 `00-READINESS.md` 为准；本文件只重排顺序与范围，不改单条估算。
- 原「4 周 MVP + 12 周 GA」及其里程碑 M1–M4 / G1–G7 已作废。
- 原 E1–E6 与业务验收指标已作废，由 §0 的 O1–O5 替代。
- `docs/internal/` 下的 03/05/EXEC-SUMMARY 保留作历史记录，**不属于发布文档**。
