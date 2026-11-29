# ResearchScout 产品化简报（给 AionUi 团队）

> 本文件由外部技术顾问整理，用于让团队快速对齐事实。**所有“已核实”项都请自己复核一遍**，不要直接当结论。

## 1. 项目位置与运行方式

- 本地仓库：`E:\yolov7\researchscout`（git remote: `github.com:JustinSian/ResearchScout.git`）
- 后端：Python 3.10+，FastAPI + uvicorn，单文件路由 `app/api.py`（**已核实：69 个路由**）
- 前端：`web/index.html`（单文件，约 91 KB，无构建链）
- 依赖：`pyproject.toml` / `requirements.txt`（fastapi 0.104.1、uvicorn 0.24.0、langgraph 1.2.18、numpy、transformers、onnxruntime、httpx）
- 启动：`ST_DB=data/snapshot/demo.db uvicorn app.api:app --host 0.0.0.0 --port 8020`
- 测试：`tests/` 下 **61 个测试文件**（README 声称 403 passed）；CI 跑 pytest + `scripts/check_readme.py` + `compileall`
- CI：`.github/workflows/ci.yml`，只有上述三步；**无 lint / 类型检查 / 安全扫描 / 端到端**
- 部署：`DEPLOY.md`，目前是**单机演示模式**
- 数据：`data/scholar.db`（主库）、`data/user_mem.db`、`data/chat_ctx.db`、`data/snapshot/demo.db`（60 位学者演示子集）

## 2. 已核实的现状要点（供团队复核）

| 维度 | 现状 |
|---|---|
| 鉴权 | 写接口统一 `X-API-Key`（单把 `ST_API_KEY`）；读接口默认公开，`ST_READ_AUTH=1` 时才要求 key |
| `/chat` | 无鉴权，仅按 IP 令牌桶限流（`ST_CHAT_BURST`/`ST_CHAT_RPM`） |
| 用户隔离 | `/chat` 的 `uid` 是**客户端传入的 query 参数**，长期记忆按它隔离；没有账号体系把它和身份绑定 |
| 多租户 | 无。单库单进程，租户=无此概念 |
| 数据层 | 单机 SQLite；`app/schema.sql` 建表；未见迁移框架 |
| 配置 | `.env` 明文（**不要读取、不要输出其中任何值**） |
| 容器 | 仓库内**没有** Dockerfile / docker-compose |
| 可观测 | 未见 metrics / tracing / 结构化日志规范 / 告警 |
| 模型 | 任意 OpenAI 兼容端点；`LLM_*` 环境变量 + 界面热切换；模型 key 全局共享 |
| 成本 | 有 `LLM_PRICE_INPUT/OUTPUT` 用于核算，但无预算/配额/计费 |
| 数据合规 | 底库来自 OpenAlex 等公开源，再分发条款与署名要求**未在仓库中说明** |
| 评测 | `eval/` + `docs/m*.md` 有大量实验记录；评测集与 CI 未打通为发布闸门 |

## 3. 本轮任务

**只做方案，不改代码。** 输出一份“从单机 Agent 原型 → 可交付客户的 SaaS”的产品化方案，要求可执行、可估工、可验收。

## 4. 硬性约束

1. **只读源码**：不得修改 `app/`、`web/`、`data/`、`tests/`、`scripts/`、`.env`；不得运行会写库的脚本；不得 `pip install`。
2. **不要读 `.env`**，不要在任何输出里包含密钥、token、内网地址。
3. 所有结论必须带**证据**：`文件:行` 或命令输出；禁止“建议加监控”这类无落点的话。
4. 只写 `docs/prod-plan/` 下的文件。
5. 中文输出；表格优先；每条建议标注 **P0/P1/P2 + 影响 + 改哪里 + 怎么改 + 人日 + 风险**。

## 5. 交付物（全部放 `docs/prod-plan/`）

| 文件 | 内容 |
|---|---|
| `00-READINESS.md` | 差距矩阵：P0（阻塞上线）≤10 条，P1/P2 若干；每条含证据、修复路径、人日、依赖 |
| `01-ARCH.md` | 目标架构（单机 → 可托管多租户）：DB 选型与迁移、缓存/队列、模型网关、部署拓扑、回滚 |
| `02-SECURITY.md` | 威胁模型：`uid` 越权、单 key、`/chat` 成本滥用、密钥管理、租户隔离、数据许可与 PII |
| `03-COST.md` | 单位经济：单次查询 token 成本、100/1000 MAU 的月成本与毛利、模型路由/缓存/限流策略；给出可复算公式 |
| `04-ROADMAP.md` | 4 周 MVP + 12 周 GA 两阶段；里程碑、验收标准、人力投入 |
| `05-PILOT.md` | 3 个设计伙伴画像、试点验收指标、定价假设与不做什么 |

## 6. 评审要求

- 审稿人必须**明确挑战至少 3 条**团队自己的结论（写下“我不同意哪条、为什么”）；
- 每条 P0 必须回答：“如果这周就要给第一个付费客户用，这一条会不会让他退款？”
- 最后给出一页「如果只能做三件事」的结论。
