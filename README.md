# ResearchScout

ResearchScout 是一个学术检索 Agent，支持找专家、查论文和核对合作关系。问「周玉民和冉丕鑫有哪些共著论文？」，接着问「他们哪年合作最多？」，再从年度统计点进论文，核对作者署名和 DOI。

[![CI](https://github.com/JustinSian/ResearchScout/actions/workflows/ci.yml/badge.svg)](https://github.com/JustinSian/ResearchScout/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11-blue.svg)](https://www.python.org/)
[![Test functions](https://img.shields.io/badge/tests-554%20functions-blue.svg)](#测试与评测)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[快速开始](#快速开始) · [核心能力](#核心能力) · [架构](#架构) · [RSI 对照实验](docs/rsi-growth.md) · [评测](#测试与评测) · [部署与边界](DEPLOY.md) · [手机端预览](docs/screens/workbench-390.png)

**离线演示**随仓库提供 60 位学者、1,200 篇论文，无需 API 密钥。**LLM 模式**可自主调用工具，接入独立可写库后还能在本地证据不足时从 OpenAlex 补充资料并重查。

![研究助手与库内合作网络](docs/screens/workbench-1400.png)

## 快速开始

建议在 Python 3.11 虚拟环境中运行。已有仓库时从项目根目录的依赖安装步骤开始。

```bash
git clone https://github.com/JustinSian/ResearchScout.git
cd ResearchScout
python -m pip install -r requirements-prod.txt
python scripts/demo.py
```

打开 [本地工作台](http://127.0.0.1:8020/)，试试下方的[示例问题](#建议体验顺序)。本地启动器只监听 127.0.0.1，跳过 `.env` 和模型密钥。可用 `--port 8021` 修改端口。演示采用 classic 规则规划、SQLite FTS5 和图查询，重排权重、向量索引及外部服务均可缺省。需要大模型自主选工具时，可用同一份样本[启用 LLM 模式](DEPLOY.md#原生-python-启用模型)。

也可以执行 `docker compose up --build` 启动本地容器。受保护的部署另有 `docker-compose.prod.yml`，需要域名、独立的读密钥、管理密钥和用户令牌签名密钥。

已有独立可写库和模型密钥时，可运行 `python scripts/live.py --db state/local-live/scholar.db` 启动本机正式工作台。启动器默认打开 OpenAlex 补库和后台索引刷新。模型设置、安装向量编码器及受保护部署见 [运行说明](DEPLOY.md#本机正式工作台)。

## 核心能力

| 能力 | 实际行为与验收方法 |
| --- | --- |
| Agent 工具循环 | 8 个学术工具、1 个受限记忆工具，默认最多 3 轮决策、4 次工具执行、1 次收尾。明确的人名、论文和关系查询可直接走本地路径 |
| 经验共享 | `ST_SHARE_EPISODES=1` 后，仅同库复用符合条件的规范主题、工具序列和公开学者编号。默认关闭，不共享提问原文和个人偏好 |
| 长期记忆 | 事实按时间生效，转向后可问「我以前研究什么」。个人问答事件另由 `ST_STORE_EVENTS` 控制，检索策略按版本保存 |
| 会话记忆 | 第 10 组问答开始滚动压缩。模型最多收到 600 字摘要及最近 8 组问答，每条最多 400 字 |
| 连续追问 | 试问「对比周玉民和冉丕鑫」，再问「他们中谁被引最多」。按上一组编号和库内署名作品比较，空结果不自动放宽地区或被引要求 |
| 检索与图分析 | 目录支持 FTS5、向量和 RRF 融合。论文可查引用链、PageRank 与 Louvain 聚类。向量不可用时退回词法检索 |
| 自动补库 | 本地证据不足先提示，按需核对 OpenAlex 编号、署名及主题。导入后重查，后台按配置重算图和向量 |
| 受控策略迭代 | 词表候选在隔离环境评测。检查开发集、留出集、预算，记录晋级和回滚。扰动集只报告。留出集无匹配证据时跳过生成 |
| 学者画像 | 按已发布记录汇总机构、研究方向、论文及共同署名。资料不足时只显示可核实的字段，人数取当前库的 `/status` |
| 模型切换 | 本机页脚「模型设置」可试连并验证工具调用。保存后新请求生效，进行中的请求沿用先前配置 |
| 评测 | 14 条 Agent 用例、5 类共 50 条记忆用例、策略开发集 12 条、留出集和扰动集各 8 条。数据与执行方法见下文 |

### 建议体验顺序

以下结果来自仓库自带的离线样本。换库或补充资料后，数量会随实际署名记录变化。

| 操作 | 可以核对的结果 |
| --- | --- |
| 问「周玉民和冉丕鑫有哪些共著论文？」 | 共 22 篇。点选 2020 年后剩 4 篇，打开论文核对两人署名 |
| 在合作网络输入「关伟杰」和「钟南山」 | 53 篇。选择第三位作者可以继续筛选三人共同署名的论文 |
| 问「论文 8030 引用了哪些论文？」 | 样本内 4 条参考文献，2 篇论文引用它。详情可查看来源 |
| 问「介绍陈荣昌」 | 按英文名和机构区分两条同名记录 |
| 先说「我研究哮喘」，再问「推荐几位专家」 | 省略主题时可用记忆补全。换问「找量子光学专家」应提示缺少资料 |
| 问「钟南山发表过哪些关于哮喘的论文」 | 核对每条结果的作者和主题。点作者姓名可切换到画像 |

### 连续对话与来源

工作台按会话保存最近的问答。可以先问「周玉民和冉丕鑫有哪些共著论文」，再问「他们哪年合作最多」「第一篇的作者有哪些」「这篇论文被谁引用」。回答旁会标明追问引用的学者或论文编号。点击某轮的来源按钮可回看当时的证据，手机上点「返回对话」继续提问。

![多轮追问与当前回答的论文来源](docs/screens/conversation-1400.png)

每次新建会话都会更换会话编号。切换检索页后回到研究助手，或从「历史」选择旧会话，可继续原来的对话。未保护的本地模式支持在同一标签页刷新恢复，浏览器最多保留最近 30 轮，受保护模式仅保留在当前页面内存中。服务端按会话记录有序的候选编号、选中的作者、论文及作者对。30 分钟未活动后，短期指代需要重新指定对象。切换到另一轮的来源仅供查阅，追问默认沿用最近的回答。

[查看共著图表与年度分布](docs/screens/coauthors-1400.png) · [手机端对话](docs/screens/conversation-390.png)

### 缺少资料时通过 OpenAlex 补库

在独立可写库上启用 `ST_AUTO_EXPAND=1` 后，工作台会显示「按需查 OpenAlex」。直接询问某位学者、某个方向的专家或论文时，系统先核对本地资料。证据不足时，对话框先提示「本地资料不足」，再显示检索、核对署名、入库和重查进度。补充成功会显示新增的论文和作者记录数。网络故障、配额不足或证据仍然不够时，回答会说明原因。

可以用以下几组问题验收。每组先提问，再在同一会话中追问。已收录时将直接返回本地结果。

| 首次提问 | 追问 | 核对内容 |
| --- | --- | --- |
| 介绍一下张钹 | 看看这位学者的代表作 | 核对作品的 OpenAlex 作者编号。已有简介但没有论文时按编号补充 |
| 找研究量子光学的专家 | 介绍第一位 | 核对推荐依据和作者资料，检查来源能否打开 |
| 推荐几篇光子晶体光纤的论文 | 第一篇的作者有哪些 | 核对论文署名，再问同方向的专家是否能直接命中本地 |

同名、只有拼音或别名匹配时，先展示机构、作品数和作者编号供选择。一个署名不代表领域专长，自动推荐新作者需要至少两篇不同的匹配论文。材料写入当前语料库，同库用户可检索。离线演示关闭联网补库。[启用方法和数据边界](DEPLOY.md#按需补充-openalex-资料)。

[查看量子光学补库实测截图](docs/screens/openalex-1400.png)（使用独立的开发库副本）。

### RSI 策略迭代与经验复用

[对照实验与原始结果](docs/rsi-growth.md)来自独立开发库。扩库后，已发布专家从 140 位增至 328 位，论文从 441 篇增至 2,168 篇。按已发布专家的署名论文统计，学科从 11 个增至 26 个，研究主题从 74 个增至 425 个。每位入选专家至少有 6 篇可按 OpenAlex 作者编号复查的论文。

| 同一份开发库上的检索策略 | 开发集 | 留出问法 | 改写问法 |
| --- | ---: | ---: | ---: |
| 未启用增量词表 | 1/12 | 1/8 | 1/8 |
| 完整人工词表 | 12/12 | 8/8 | 8/8 |
| 根据失败题生成候选并通过评测晋级 | 12/12 | 8/8 | 8/8 |

每题至少有一位推荐专家的主题或署名论文标题命中标注词即算通过。逐人核对时，晋级策略在留出集命中 29/36 人。留出集沿用开发集主题，结果与完整人工词表持平。回滚后 12 题均恢复基线结果。

换身份和会话重问同一主题，12 组测试都复核了历史候选，返回的作者编号和顺序与初查一致。复核仍需访问数据库，实验没有测量端到端延迟。

**复查方法**　需自备[独立可写库](DEPLOY.md#本机正式工作台)，仓库不分发开发库。以下命令在临时副本上离线比较三种策略，检查回滚和候选复用，不改变原库策略。结果取决于库内覆盖。

```bash
python -m scripts.check_learning --db state/local-live/scholar.db --out state/learning-check.json
```

配置好模型后，用 `python scripts/live.py --reuse-experts` 启动本机工作台并启用候选复核。先问「找研究空间转录组的专家」，再问「推荐空间转录组专家」，检查回答下方的实际检索词和复核记录。向模型注入历史检索路径由 `ST_SHARE_EPISODES` 单独控制，默认关闭。

## 数据范围

随仓库分发的 [OpenAlex](https://openalex.org/) 生物医学样本包含 **60 位学者、1,200 篇论文**。启动时在进程临时副本上按 `work_authors` 重算样本内作品数和共著边。原始快照与运行副本分开。临时副本随进程结束失效，长期导入请使用独立可写的语料库。

- 2,827 条署名对应 403 对直接共著学者。同一篇论文可同时贡献给多个作者对。
- 人物的来源总被引、样本内收录篇数、论文的库内引用次数分别计算。收录范围有限，无直接证据不能推断现实中从未合作。
- 原快照中周玉民与冉丕鑫缺少直接边。按两名作者编号对署名表取交集，按论文编号去重，可以核实 22 篇共著，包括 [论文 8030](https://doi.org/10.1056/NEJMoa1700228)。回归测试将每一页和署名逐条比对。
- 本地启动器把会话、偏好等运行数据放在 `state/local-demo/`。新会话更换会话编号，保留长期偏好。停用方向后，服务端保留历史版本。页面清空历史只清理本标签页。

## 架构

```mermaid
flowchart TD
  A[研究助手 / 目录 / 合作网络] --> B[FastAPI 身份与租户解析]
  B --> C[问答限流与月度用量检查]
  C --> D{问答引擎}
  D -->|classic| E[Supervisor 与 LangGraph 规则规划]
  D -->|llm| F[工具调用循环与请求预算]
  E --> G[检索 / 画像 / 共著 / 引用 / 对比]
  F --> G
  G --> H[(SQLite FTS5 / 署名 / 引用)]
  H --> I[整理证据与拒答]
  I --> J[JSON 或 SSE 最终结果]
  B --> K[目录与关系查询]
  K --> H
```

| 代码入口 | 关键决策 |
| --- | --- |
| [api.py](app/api.py) | 普通和流式请求共用执行入口。会话编号按租户、用户和客户端会话分隔。带身份或上下文的会话跳过全局答案缓存 |
| [agent_llm.py](app/agent_llm.py) · [request_budget.py](app/request_budget.py) | 模型可选择 8 个学术工具和 1 个受限记忆工具。默认最多 3 轮工具决策、4 次工具执行和 1 次可选收尾，重试共享计数。默认单请求预估上限 0.03 美元 |
| [agent.py](app/agent.py) · [coauthorship.py](app/coauthorship.py) | 确定性规划与模板回答。先核对两人直接署名，再查间接合作路径。论文和学者支持编号定位 |
| [evidence.py](app/evidence.py) | 专家、论文结果做词面相关性检查。无有效条目时拒答。共著和单工具引用请求按结构化数据生成结论 |
| [dialogue.py](app/dialogue.py) · [user_memory.py](app/user_memory.py) · [context.py](app/context.py) | 长期事实带生效时间，指代追问保留上轮候选范围。用户可以查看生效中的偏好 |
| [web/workbench.html](web/workbench.html) | 原生 JS 模块、响应式 CSS 与 SVG，无需构建。本地高级检索、画像和图谱仍可通过页脚访问 |

**交互契约**　`POST /chat` 接收 JSON。提供 `Accept: text/event-stream` 时以 SSE 发送进度、核验后的内容、来源和唯一的 `done`。工作台以 `done.answer` 为准。工具进度可以先到达，未经核验的模型草稿不会传给浏览器。

```bash
curl -N http://127.0.0.1:8020/chat \
  -H 'Content-Type: application/json' -H 'Accept: text/event-stream' \
  -d '{"q":"周玉民和冉丕鑫的关系","sid":"session-1","uid":"demo"}'
```

| API | 用途 |
| --- | --- |
| `GET /health` · `GET /ready` · `GET /status` | 进程、生效的就绪检查、引擎与语料范围 |
| `GET /search?q=哮喘&kind=people&mode=bm25` | 学者检索，设置 `kind=works` 可查论文 |
| `GET /people/527` · `GET /work/8030` | 画像、合作者、论文署名和来源 |
| `GET /collaboration?a=36171&b=36177&limit=20&offset=0` | 共同论文总数、分页列表和作者字典 |
| `GET /work/8030/citations` · `GET /work/8030/cited-by` | 区分引用方向 |
| `GET /memory/facts?uid=demo` | 查询有效偏好。启用签名令牌后由令牌决定用户身份 |

## 测试与评测

```bash
python -m pip install -r requirements-langgraph.txt pytest
python -m pytest tests -q
python scripts/check_demo_snapshot.py
python scripts/check_readme.py
python scripts/eval_demo.py --rows
```

当前有 554 个测试函数，参数化展开后的用例数以 pytest 输出为准。静态计数不能代替测试运行。测试会复制演示库，运行前请移除指向仓库内文件的 `ST_DB`。模型边界用模拟响应覆盖，不需要付费调用。

**工作台评测**　在独立语料库上设置 `ST_DB`。记忆评测走规则路径，策略命令以零美元预算试跑。最后一条命令需提前配置模型，允许访问模型商和 OpenAlex，可能产生费用。评测中的补库使用临时语料副本。

```bash
python -m app.eval_memory --json
python -m app.rsi --dry-run --generations 1 --budget-usd 0
python -m app.eval_agent --with-discovery --json
```

[Agent](eval/agent_cases.jsonl) 用例核对工具、引用、拒答及各题指定条件。[记忆](eval/memory.jsonl) 同时报告过期事实误用和实际填入检索条件的比例。[策略留出集](eval/rsi_heldout.jsonl) 与开发集共享主题，留出的是问法。标注词只用于核对引用学者的主题或署名标题，缺少词面证据的题目列入 `unsupported`，仍计入分母。这些检查不能代替人工审核每句话。

**离线专家检索**　[15 条查询](eval/expert_gold_demo_v3.jsonl) 走 `tool_find_expert`，每个问题按已标注作者编号计算，取所有问题的平均值。脚本同时打印逐题结果、数据文件 SHA-256 和按查询有放回重采样 5,000 次得到的区间。

| 指标 | 演示库结果 | Bootstrap 95% 区间 |
| --- | ---: | ---: |
| Recall@5 | 75.17% | 62.08%–88.00% |
| Recall@10 | 98.67% | 96.00%–100.00% |
| MRR@10 | 0.9222 | 0.8111–1.0000 |

每题前十至少命中一名已标注学者。样本小，主题集中。这些数字只描述该快照上的检索，不能代表开放领域准确率、模型生成质量或在线延迟。旧版大库、付费模型与实验记录见 [专家发现](docs/m55-expert-finding-eval.md)、[记忆](docs/m52-memory-eval.md)、[Agent 难例](docs/m60-agent-hard-eval.md)、[策略迭代](docs/m56-agent-self-evolution.md)。

**可选浏览器验收**　保持本地演示运行，在另一个终端执行以下命令。脚本在 1400、390 和 320 像素宽的 Chromium 视口检查共著筛选、论文和学者跳转、同名选择、对话历史及记忆。

```bash
python -m pip install playwright
python -m playwright install chromium
python scripts/check_ui.py
```

## 扩展和限制

- 双路检索需要额外构建向量索引。演示库使用关键词检索。中文主题依赖词表，生僻主题建议补充英文名。
- 引用可以回查，词面相关性不能保证每条生成陈述都被原文支持。对外展示重要结论前请核对论文。
- 默认不共享跨用户经验。离线演示禁止自动联网补库，本机正式启动器可用 `--no-expand` 关闭。启用模型前先确认服务商数据处理和计费设置。费用预估与月度检查存在并发和价格误差，不能代替供应商支出上限。
- 本地模式信任浏览器传入的身份，只适合个人演示。受保护的部署需要签名令牌，迁移、备份和上线前检查见 [DEPLOY.md](DEPLOY.md)。
- [MCP 入口](app/mcp_server.py) 提供 stdio 工具。[LangGraph 对照实现](app/langgraph_agent.py) 用于离线实验。主工作台使用 FastAPI 路径的会话与预算控制。

## Roadmap

- 扩充跨学科语料和独立人工标注，按同名、歧义、拒答、指代和引用方向分层报告。
- 增加逐条声明与来源的人工核验，跟踪错误接受和错误拒答。
- 验证真实模型、反向代理和并发场景下的超时、断连、配额与数据恢复。

## License

代码采用 [MIT](LICENSE)。演示学术元数据来自 [OpenAlex](https://openalex.org/)。
