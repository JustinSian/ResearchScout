<div align="center">

# ResearchScout

**会记住你的科研 Agent —— 长期记忆 · 多轮对话 · 受控自我改进**

用自然语言找专家、查论文、追问合作关系；它会记住你的研究方向，并用自己的评测集持续改进自己。

[![CI](https://github.com/JustinSian/ResearchScout/actions/workflows/ci.yml/badge.svg)](https://github.com/JustinSian/ResearchScout/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11-blue.svg)](https://www.python.org/)
[![Test functions](https://img.shields.io/badge/tests-482%20functions-blue.svg)](#测试与评测)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[快速开始](#快速开始) · [核心能力](#核心能力) · [架构](#架构) · [评测](#测试与评测) · [API](#api) · [部署](DEPLOY.md)

</div>

---

## 产品是什么

科研人员找一个领域的专家，通常要跨三个工具：学术搜索引擎、机构主页、合作关系网。而且每次都要重新描述一遍"我是做什么的、我要什么条件"。

**ResearchScout 把这件事收进一个 Agent**：

- 你用一句话描述需求（"找做帕金森早期诊断、近三年活跃的专家"），它自己决定查什么、查几次；
- 它会记住你是做什么的（跨会话），下次只说"推荐几个"就够了；
- 它的每一条结论都能回溯到库里的专家/论文，查不到时明确说不知道；
- 它用一套评测集衡量自己，并在受控范围内改进自己的检索策略。

底库是 **47,678 位学者 / 12,221 篇论文 / 30,874 条库内引用边 / 101,564 条合作边**，国家覆盖 **99.8%**（带来源标记）。仓库自带的 `data/snapshot/demo.db` 是 60 位学者的**演示子集**，完整库需按 `scripts/` 里的采集脚本自建。

## 核心能力

| 能力 | 实现 | 用户看到什么 |
|---|---|---|
| **LLM Agent 循环** | 模型自主选择 8 个工具（找专家/画像/方向/合作者/论文/对比/引用/记忆），最多 3 轮 4 次调用，含预算与强制收尾 | "它自己查了 3 次，然后给出 5 位专家和依据" |
| **共享经验记忆** | 成功链路写入 `search_episode`（问题/工具序列/命中专家），同类问题把其他用户的路线注入 prompt | "别人查过的同类问题，它直接知道该查什么、找谁" |
| **长期记忆** | 三层结构（语义/情景/程序），事实带 `valid_from/valid_to`，转向后旧值失效但保留历史 | "我转做帕金森了" → 下次推荐自动切换，并能回答"我以前做什么" |
| **短期记忆** | 会话滚动摘要（超过 10 轮压缩）+ 最近 8 轮原文注入 | 第 10 轮之后它仍记得"你要的是医院的、被引高的" |
| **多轮对话** | 指代解析（"那这些人里谁被引最高"）+ 上一轮结果集继承 | 不用重复条件，追问能接上 |
| **检索与图分析** | FTS5 + 向量 + RRF 混合检索；引用链、PageRank、Louvain 聚类、割点/边介数桥接 | 专家、论文、合作网络、研究流派 |
| **库自动扩充** | 无相关专家 → OpenAlex 主题检索 → 标题验证（≥2 篇）→ 入库 + 补 FTS → 自动重试 | "这次没有 → 已为你扩充该领域专家 → 重试后给出结果" |
| **受控 RSI** | 白名单策略变异 → dev 评估 → held-out 闸门 → 晋级/回滚，全程预算与审计 | 检索策略变好，但可以被"拒绝"和"回滚" |
| **画像/方向可用性** | 修工具结果截断 + 本地兜底，47,654 人全部能回答"研究方向/合作者"（此前只有 102 人有深档案） | "换模型，刷新就生效" |
| **模型可切换** | 任意 OpenAI 兼容端点（OpenAI/DeepSeek/Moonshot/GLM/Qwen/OpenRouter/vLLM），界面填地址/模型/Key 即时生效，带连通性与工具调用探测 | "换个模型，刷新页面就生效" |
| **评测数据集** | Agent 14 条（多轮/记忆/拒答）+ 记忆 50 条（五能力）+ RSI dev/heldout/perturbed | 每个数字都有对应命令与数据口径（全量库指标需先建库） |

## 技术栈

| 层 | 选型 | 为什么 |
|---|---|---|
| API | **FastAPI** + uvicorn | 76 个端点、SSE 流式、写接口 `X-API-Key`、`/chat` 每-IP 限流 |
| Agent | **任意 OpenAI 兼容模型**（默认 DeepSeek；function calling）+ 自研循环 | 工具调用、强制收尾、成本/步数预算；**界面「模型设置」可热切换**，也可改 `LLM_*` 环境变量 |
| 短期记忆 | SQLite `session_turn` / `session_summary` | 滚动窗口 + LLM 摘要，控制 token |
| 长期记忆 | SQLite `mem_fact`（时间区间）/ `mem_event` / `mem_policy` | 可回答"以前/现在"，可回滚策略 |
| 检索 | SQLite **FTS5** + 本地向量 + **RRF** | 单机可跑，无需外部向量库 |
| 重排 | ONNX bge-reranker + 交叉编码器拒答 | 判定"库里到底有没有" |
| 图分析 | 纯 Python PageRank / Louvain / Tarjan / Brandes | 无重型依赖，可单测 |
| 自我改进 | 自研 RSI（变异 + 双闸门 + 快照） | 可控、可审计、可回滚 |
| 前端 | 单文件 `web/index.html`（10 视图，零构建） | clone 即跑 |

## 架构

```
                        ┌─────────────────────────────────────────────┐
用户 ── query, uid, sid ▶│ Agent（LLM 在环）                            │
                        │  system = 人设 + 长期记忆 + 会话摘要 + 策略     │
                        └───────────────┬─────────────────────────────┘
                                        │  function calling（≤3 轮 / ≤4 次）
              ┌─────────────────────────┼──────────────────────────┐
              ▼                         ▼                          ▼
      知识库工具                  remember 工具              强制收尾（预算/轮数）
  find_expert / profile /        写入长期记忆               不带工具再问一次
  research_area / collaborators       │
  / works / compare / citations       │
              │                       │
              ▼                       ▼
   证据（pid/wid + 计数）       mem_fact（时间区间）
              │                       │
              ▼                       ▼
        答案 + 引用 + trace      情景记忆 mem_event
              │
              ▼
   会话记忆：追加本轮 → 超 10 轮压缩摘要

离线两条回路：
  评测  eval/agent_cases · eval/memory.jsonl · eval/rsi_dev+heldout+perturbed
  RSI   变异（synonyms / plan_prompt）→ dev → held-out 闸门 → 晋级 / 回滚
```

## Docker 快速开始

需要 Docker Engine/Desktop 与 Compose v2，**无需任何 API key**；镜像包含 60 位学者的演示库。首次构建会安装 `requirements-prod.txt`（生产依赖，不含重排模型），耗时取决于下载速度。

```bash
git clone https://github.com/JustinSian/ResearchScout.git ResearchScout
docker compose -f ResearchScout/docker-compose.yml up --build -d
# 浏览器打开 http://localhost:8020
```

默认使用 `ST_CHAT_ENGINE=classic` 确定性链路，不调用 LLM，也不下载重排模型权重；缺少模型时使用词法匹配，中文与语义检索效果可能较弱。演示库含 1200 篇生物医学论文，可问「推荐几篇关于 jaundice 的论文」获取带引用的回答；语料外的问题可能拒答。

当前 classic 回答仍会带 `degraded="LLM 未配置"` 标签，这是旧代码把主动选择 classic 与缺少模型配置合用一个提示的结果，不表示检索失败；即使配置 key、仍选 classic，也会出现此标签。此演示库尚无向量与 chunks 索引，请保留界面默认 BM25，API 显式使用 `mode=bm25`；选择 dense 或混合（RRF）可能得到空列表，界面目前没有专门提示。

Compose 仅将演示库文件只读挂载到容器，服务只监听本机端口。当前应用尚无完整的 `ST_READONLY` 契约：缓存写入可能被只读库拒绝，会话与记忆等辅助库仍在容器可写层，删除容器后不保留。未配置 `ST_ADMIN_KEY` 或兼容别名 `ST_API_KEY` 时，管理接口（如 `/model/config`）返回 503；这不代表聊天等业务写路径均已禁用。此配置用于本地体验。完整 LLM 配置见下方原生 Python 启动方式。

在克隆目录运行 `docker compose logs app` 查看日志，`docker compose down` 停止服务。

### 生产模式（LLM + 反代 + 持久化）

```bash
cp .env.example .env      # 填 LLM_API_KEY，并设 ST_CHAT_ENGINE=llm
docker compose -f docker-compose.prod.yml up -d --build
bash scripts/smoke.sh     # health / status / chat 一条命令验收
```

- Caddy 监听 80/443，应用 8020 不暴露公网；
- 记忆库放在 `state` 命名卷，容器重建不丢；
- `/status` 直接返回 `engine` 与模型配置，便于运维定位。

### MCP server（Claude Desktop / Cursor）

仓库自带一个**不依赖 SDK** 的 MCP stdio server，暴露 6 个工具：
`search_experts` / `get_profile` / `compare_experts` / `find_reviewers` / `ask` / `health`。

```bash
ST_DB=data/snapshot/demo.db python -m app.mcp_server
```

Claude Desktop 配置（`claude_desktop_config.json`）：

```json
{
  "mcpServers": {
    "researchscout": {
      "command": "python",
      "args": ["-m", "app.mcp_server"],
      "env": {"ST_DB": "/absolute/path/to/ResearchScout/data/snapshot/demo.db"}
    }
  }
}
```

Docker 方式：

```bash
docker run -i --rm -e ST_DB=/app/data/snapshot/demo.db researchscout:prod   python -m app.mcp_server
```

### LangGraph 版本（可选）

默认 LLM 循环是自研的，便于控制预算、强制收尾和拒答；`app/langgraph_agent.py`
用 LangGraph 的 `create_react_agent` 提供一份**对照实现**，同一组工具挂到标准框架上。

```bash
pip install -r requirements-langgraph.txt
ST_DB=data/snapshot/demo.db python -m app.langgraph_agent "帮我找几位研究哮喘的专家"
```

classic 路径（`app/agent.py`）本来就用 LangGraph 的 `planner → execute → compose` 图；
这个文件补的是 **LLM 工具循环** 的图版本。它不进入生产镜像，避免为了演示把
`langchain-openai` 打进 407MB 的镜像。

## 快速开始

```bash
git clone https://github.com/JustinSian/ResearchScout.git
cd ResearchScout
bash scripts/setup.sh          # 建 venv、装依赖、生成 .env、检查演示库/模型
# 编辑 .env，填入 LLM_API_KEY（支持任意 OpenAI 兼容端点，见 .env.example）

ST_DB=data/snapshot/demo.db .venv/bin/uvicorn app.api:app --host 0.0.0.0 --port 8020
```

打开 <http://127.0.0.1:8020>：专家墙 / 检索 / 画像 / 合作图谱 / **Agent 问答** / 尽调 / 复核 / 记忆。

### 一次带记忆的多轮对话

```bash
# 第一轮：告诉它你是谁
curl "http://127.0.0.1:8020/chat?q=我研究帕金森&uid=demo&sid=s1"

# 第二轮：不用再说方向
curl "http://127.0.0.1:8020/chat?q=推荐几个专家&uid=demo&sid=s1"

# 第三轮：指代追问
curl "http://127.0.0.1:8020/chat?q=那这些人里谁被引最高&uid=demo&sid=s1"
```

返回里除了 `answer` / `citations`，还有 `engine: "llm"`、`steps`（每次工具调用与耗时）、`cost_usd`、`memory`（命中的长期记忆）。

## 测试与评测

482 个测试函数（pytest 收集 567 项，含参数化）；函数数由静态守护核对，是否通过以 CI 运行结果为准。

```bash
python -m pytest tests -q          # 482 个测试函数（pytest 收集 567 项，含参数化）
python -m app.eval_agent           # Agent 级：多轮 + 记忆 + 拒答（14 条）
python -m app.eval_memory          # 记忆五能力（50 条）
python -m app.rsi --generations 3 --dry-run   # 自我改进（不落库）
```

测试默认使用每进程独立的临时库；显式 `ST_DB` 指向仓库内路径会被拒绝，准备失败也不会回落到演示库。发布前运行 `python scripts/check_demo_snapshot.py`，要求演示库 `kv` 行数为 0；该命令只读检查，不自动清理二进制。检出缓存须经维护者确认后清理发布副本并 checkpoint，再复跑守护。

当前实测（DeepSeek V4.1 Flash）：

| 评测 | 结果 |
|---|---|
| **Agent 级（14 条）** | 通过率 **100%**（14/14）· 工具命中 100% · 记忆使用 21% · 平均 **1.14 轮** · 单次 **$0.0020** · 首个可见答案约 **4.6 s**（p50 完整返回 5–8 s，缓存命中 0 s） |
| 记忆五能力（50 条） | 通过率 **100%** · 过期事实误用 **0%** · 记忆进检索 76% |
| 受控 RSI（检索词） | dev 8% → **25%**，held-out 12% → **38%**；**1 代晋级 / 4 代被拒**（附拒绝原因） |
| 共享经验 + 自动扩充 | 经验跨用户复用生效；Gaucher 扩充 4 位可检索；误标审计降级 6 人 |
| **盲审（41 条）** | 总体严格精确率 **92.3%**；**金标 85.7%**（2 条判否、6 条边界 → 金标有噪声，recall 偏保守）；扩充 **0 条判否**，但核心贡献者仅 12/21（严格口径 57%） |
| **扩充隔离（影子索引）** | 自动扩充作者独立索引 + RRF 合并；主检索 R@10 **80.9% → 83.9%**（配对 Δ+3.0pt，CI [0.3, 6.3]）；缺口回答率 67%→89%；净收益待 40 题验证 |

| **受控 RSI（Agent 策略）** | 通过率保持 **100%**，平均工具调用 **4.12 → 2.75（−33%）**；先拒后晋，held-out 不退步 |
| 检索 / 路由 | nDCG 基线、路由留出集（脚本见 `app/eval_*.py`） |
| **专家发现（60 条概念）** | recall@5 **52.9%** · recall@10 **88.7%** · MRR **0.919** · 覆盖 **100%** · p50 **3 ms**（标签路径） |

> 专家发现评测用**库内 4.1 万人的 OpenAlex 概念标签**自建金标（60 个概念，取该标签下被引最高的人），
> 评测走产品实际路径。基线 recall@10 仅 12.7%，定位到两个问题——概念查询在论文标题里查不到、
> 概念查询被论文结果挤掉一半名额——修复后 **recall@10 88.7%、recall@5 52.9%**，
> 且概念路径延迟从 1.45 s 降到 **3 ms**（详见 [docs/m55](docs/m55-expert-finding-eval.md)）。

> 说明：这 14 条里有一条"库外主题该不该拒答"的边界 case，历史 3 次运行中有 1 次模型用常识作答被判失败（其余为 13/14）。上面是最近一次成绩，未为了凑 100% 改判定。

## 自我改进（RSI）

它改进的是**策略**，不是代码：

```
提议变异（模型/规则，白名单：synonyms / plan_prompt）
   → dev 集评估（不退化）
   → held-out 集闸门（提升 > 1pt）
   → 预算/代数上限
   → 晋级（写快照）或拒绝（记录原因）
可随时 rollback(gen)
```

`plan_prompt` 会直接进入 Agent 的 system prompt；`synonyms` 会进入检索词扩展。

> **数据口径**：RSI 的 dev/held-out 查询是“帕金森 / 阿尔茨海默病”等主题，仓库自带的 60 人
> demo 库覆盖不到，`python -m app.rsi --dry-run` 在 demo 上会得到 0%。上面的
> 8%→25%、12%→38%、4.12→2.75 来自 4.1 万人全量库（按 `scripts/` 自建）；
> demo 只用于跑通流程，不能复现这些数字。

Agent 级进化需要 `python -m app.rsi_agent --generations 1 --budget-usd 0.6`：
从失败/高开销轨迹里生成策略补丁，dev 通过率提升或工具调用下降 ≥20% 才晋级，held-out 不退步才采纳。
5 代实验里 4 代被拒，原因写进了 `rsi_log`——**能拒绝自己，才算受控**。

## API

| 端点 | 说明 |
|---|---|
| `GET /chat?q=&uid=&sid=` | 一次 Agent 会话（LLM + 长短记忆） |
| `GET /chat/stream` | SSE：叙述 → 逐字 → 引用 |
| `GET /search` | facet 检索（国家/机构/被引/排序/主题分层） |
| `GET /people/{pid}` · `/work/{wid}` | 专家 / 论文详情（引用、社区、桥接） |
| `GET /citations/top?sort=count\|pagerank\|pagerank_recent` | 引用榜三口径 |
| `POST /memory/fact` · `GET /memory/timeline` | 写 / 读长期记忆（写需 `X-API-Key`） |
| `POST /memory/feedback` | 采纳/否决反馈 |
| `GET /rsi/status` · `POST /rsi/run` · `POST /rsi/rollback` | 自我改进状态/运行/回滚 |
| `GET /health` | 六项健康检查 |

## 目录结构

```
app/
  agent_llm.py      ★ Agent 主循环（LLM 工具调用 + 预算 + 强制收尾）
  session_memory.py ★ 短期记忆（滚动摘要 + 最近轮次）
  user_memory.py    ★ 长期记忆（时间有效区间）
  memory_extract.py   记忆抽取（规则优先，模型可调用 remember）
  memory_recall.py    记忆召回与注入
  rsi.py            ★ 受控自我改进（变异 → 双闸门 → 晋级/回滚）
  eval_agent.py     ★ Agent 级评测（多轮/记忆/拒答/成本）
  eval_memory.py      记忆五能力评测
  supervisor.py       路由与仲裁（classic 回退路径）
  agent.py            知识库工具集
  facets.py / search.py / citations.py / cluster.py
  api.py            FastAPI（76 个端点）
web/index.html      单文件前端（10 视图）
eval/               agent_cases · memory · rsi_dev/heldout/perturbed · answers
docs/               里程碑设计文档
tests/              482 个测试函数（pytest 收集 567 项，含参数化）
```

## 设计取舍与局限

- **LLM 是默认路径，但不是唯一路径**：`ST_CHAT_ENGINE=classic` 可回退到确定性链路（演示/离线场景不依赖 key）。
- **工具调用有硬预算**（3 轮 / 4 次 / $0.03）：宁可强制收尾，也不让一次会话失控。
- **拒答优先于流畅**：所有工具都没返回条目时，即使模型写出了像答案的段落，也会被改成"没有找到"。
- **长期记忆只补空位**：用户这句话里显式给的条件永远优先于记忆。
- **RSI 的动作空间很小**：目前只接通 `synonyms` 与 `plan_prompt`，避免"自我改进"变成不可审计的漂移。
- **自动扩充默认开启**（`ST_AUTO_EXPAND=1`）：影子索引与主索引物理隔离，靠 OpenAlex **概念消歧**
  选人、"作者自身标签"二次核验挡脏数据；同一主题 24h 只采一次；每次补库结果都会在回答里**公示**
  （补了几人几篇 / 为什么没补）。能力缺口回答率 +22pt 的代价见 m58。
- **缓存只做精确匹配**：问答缓存带三重失效（语料变化 / 记忆变化 / 24h TTL）；拒答与中止不缓存。
- **限流与鉴权**：`/chat` 前缀统一共享每-IP令牌桶（默认 10 burst / 30 rpm，含流式接口）；管理写接口仅接受 `ST_ADMIN_KEY`（旧 `ST_API_KEY` 是兼容别名，错误 key 返回 403、未配返回 503）。读接口默认开放；设置 `ST_READ_AUTH=1` 时另配 `ST_READ_KEY`。浏览器仅保存读 key，管理写操作改用服务端 CLI；升级会删除旧共享 `st_key`，需要重新输入读 key。详见 [部署说明](DEPLOY.md)。
- **管理 UI 的取舍**：我们故意不给 admin 写 UI，原因是同时维护 CLI 与浏览器两条管理路径的实现和测试成本；UI 没有按钮 ≠ 服务端没有能力，API 仍可通过服务端管理密钥调用。以后若恢复管理 UI，须只在会话内存持有 admin key，刷新或退出即清空，绝不写入 localStorage、sessionStorage 或其他持久化，并补独立的浏览器写请求边界测试。
- **限流淘汰契约**：以有界内存换精度；超过 10,000 个不同 IP 时淘汰最旧条目，被淘汰者再次访问会获得满桶，因此高基数场景限额会退化，不能视为全局配额系统。
- 已知局限：库内引用链回率 5.3%；评测集偏小（Agent 14 / 硬 30 / 记忆 50）；
  单轮 p50 约 5–8s（首个可见答案约 4.6s，缓存命中 0s），单次成本约 $0.002；
  单机 SQLite、无登录/配额体系；中文复合主题依赖映射表（"建筑材料"这类已修，仍非全覆盖）。

## Roadmap

已完成（本轮工程化的部分）：

- [x] **真实流式输出**：首个可见答案 7.8s → 4.6s（`llm.chat_stream` 逐 token）
- [x] **多工具同轮**：一轮返回多个 tool_calls，减少 LLM 往返
- [x] **问答缓存**：精确匹配 + 语料/记忆/TTL 三重失效，重复问题 0s、$0
- [x] **自动补库闭环**：概念消歧 + 按人补全（`enrich_person`）+ 界面公示
- [x] **限流与引用锚定**：`/chat` 每-IP 限流；引用只锚"答案里确实出现"的文本
- [x] **体验层**：证据强度分级、成本/耗时透出、取消/超时、会话历史与导出

待做：

- [ ] 记忆冲突检测（同时有效的两个方向应告警）
- [ ] 情景记忆参与个性化排序（现在只记录，不参与排序）
- [ ] 评测集扩到 150 条并分层统计
- [ ] `plan_prompt` 纳入 RSI 的正式评测集
- [ ] 多用户隔离与配额（登录、租户级限流）
- [ ] 中文复合主题的映射表覆盖（当前靠人工补词 + 回归测试）

## 文档与贡献

README 里的每个数字都由脚本校验，改代码忘了改文档 CI 会红：

```bash
python scripts/check_readme.py    # 数字/章节/文件一致性
```

写作规范见 [`docs/readme-standard.md`](docs/readme-standard.md)：
数字必须可复现、默认值必须与代码同源、局限要写真话、Roadmap 完成项要附证据。

## License

[MIT](LICENSE) · 数据来自 [OpenAlex](https://openalex.org/)（CC0），LLM 使用 [DeepSeek API](https://platform.deepseek.com/)。
