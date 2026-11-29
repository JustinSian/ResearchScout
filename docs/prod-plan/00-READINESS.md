# 00-READINESS：上线就绪度（P0 + P1 + 审稿裁决 + 结论）

> 本文件已从「P0 清单」扩展为完整就绪度判断：P0 10 条、P1 7 条、02/03 审稿裁决、BRIEF 核对、以及文末「如果只能做三件事」。
> 所有结论均来自源码复核，证据为 `文件:行` 或命令输出。未修改任何代码。

判定基准统一为一句话：**「今天把这个仓库挂到公网、让陌生人自己 clone 跑起来，这条会不会出事？」**

「出事」指四类之一：**被刷爆账单 / 丢数据 / 泄露他人数据 / 跑不起来**。

---

## P0 差距矩阵（11 条）

| ID | 级别 | 问题 | 证据 | 影响 | 修复方案 | 人日 | 阻塞发布 | 公开后会出事吗 |
|---|---|---|---|---|---|---|---|---|
| P0-1 | P0 | `/chat/stream` **完全没有限流**。令牌桶 `_chat_gate` 只挂在 `POST /chat` 与 `GET /chat` 上，SSE 流式接口漏掉了，而它内部走的是真实 LLM 调用 | `app/api.py:115` 定义；`app/api.py:985`、`app/api.py:994` 是仅有的两处调用；`app/api.py:1015` 的 `chat_stream` 无调用；`app/api.py:1081` `agent_llm.chat(...)` 真实计费 | 匿名用户可无限刷流式接口烧 LLM 账单；`DEPLOY.md:64` 每轮 $0.002–0.03，一夜可刷到四位数美元 | 在 `app/api.py:1017` 的 `chat_stream` 入口加 `_chat_gate(request)`；同时把限流提到中间件按路径前缀 `/chat` 统一覆盖，避免再漏接口 | 1.5 | **是** | **会**（刷爆账单）。公开仓库任何人可无限刷流式接口，自托管者一夜收到四位数账单；官方若挂公开实例同理。按审稿意见上调：90s/req 下 10 burst 可积压约 45 并发，见 02 §5.1 |
| P0-2 | P0 | **一把 key 同时是读 key 和写 key，并且发到每个用户浏览器**。前端把 `ST_API_KEY` 存 localStorage 并对所有请求自动附带 | `app/api.py:43` 单一 `API_KEY`；`app/api.py:121-126` 写接口校验同一把；`web/index.html:423` 全局附带、`web/index.html:436` 写入 localStorage；`DEPLOY.md:49` 明确说明此行为 | 任何一个访问者按 F12 就能拿到写 key，进而调用 `/review/decide`（`app/api.py:877`）向知识库投毒、调用 `/library/publish`（`app/api.py:694`）发布任意候选 | 读写 key 拆分：新增 `ST_READ_KEY`（可下发到浏览器）与 `ST_ADMIN_KEY`（只在服务端/运维手里）；写接口只认 admin key；前端只持有读 key | 2 | **是** | **会**（泄露+投毒）。任何访问者按 F12 拿到 key 即可改写知识库；公开 demo 下等于把写权限发给全网 |
| P0-3 | P0 | **`uid` 越权**：`uid` 是客户端自填的 query 参数，长期记忆按它隔离，但读接口默认公开，没有任何身份绑定 | `app/api.py:575` `memory_facts(uid: str, ...)`、`app/api.py:583` `memory_timeline(uid, ...)` 均为 GET 且无 `Depends(require_key)`；`app/api.py:983` `/chat` 的 `uid` 同为 Query；`app/api.py:86` 读鉴权默认关闭 | 任意人改一个 query 参数即可读取他人全部长期记忆与行为时间线。多客户共用一套部署时等于跨租户数据泄露 | 引入最小账号体系：服务端签发会话 token（JWT 或不透明 token），`uid` 从 token 解析，**禁止从 query 读取**；所有 `memory_*` 接口加鉴权依赖 | 4 | **是** | **会**（泄露他人数据）。公开实例上改一个 query 参数即可读他人记忆；写侧还能向任意 uid 投毒。**读写两侧**：写侧匿名 `/chat` 可用任意 `uid` 让 Agent 写入记忆（`app/api.py:981-983` → `app/agent_llm.py:262`），见本文件「审稿裁决」中 02 §5.3 项与 02 §T8 |
| P0-4 | P0 | **限流键选错且不跨进程**。按 `request.client.host` 计数，内存字典保存 | `app/api.py:97` `_RATE` 是模块级纯内存 dict（`app/api.py:100-112` 整段无任何存储/中间件依赖）；`app/api.py:116` 取 `request.client.host`；`DEPLOY.md:68-69` 自认 `X-Forwarded-*` 未解析 | `README.md:100` 的快速开始直接 `--host 0.0.0.0`，而生产必然挂 TLS 反代（`DEPLOY.md:66-69`）——届时所有人共用一个桶，**一个人就能把全站限流掉**；多 worker 下限额又变成 ×N 形同虚设。另 `app/api.py:110-111` 到 1 万条就 `_RATE.clear()`，源码公开后这等于**一个人人可见的限流重置按钮**<br>**工时分布提醒**：这 2 人日里换数据结构只占很小一部分，**真正的难点是 `X-Forwarded-For` 的信任边界**——选"最左可信跳"还是"最右一跳"，选错等于让攻击者自己填 IP 绕过限流。不要把它当成单纯的"限流算法改造"。 | 限流键改为「可信 IP 优先」：**新增 `ST_TRUST_PROXY` 白名单并解析 `X-Forwarded-For`**（`grep -rn ST_TRUST_PROXY app/` 零命中——`DEPLOY.md:69` 只把它列为「可再细化」的设想，代码里从未实现）；删除 `_RATE.clear()` 改为 LRU 淘汰；开源版**不引入 Redis**（`_RATE` 本就是纯内存 dict，换 `OrderedDict`+maxsize 约 20 行，不新增依赖、不动接口语义）。 | 2 | **是** | **会**（刷爆账单）。自托管者挂反代后全站共用一个桶，正常用户互相挤；多 worker 下限额又形同虚设，P0-1 复发 |
| P0-5 | P0 | **零可观测**。全仓无结构化日志、无 metrics、无 tracing | `grep -rn "logging\|logger" app/*.py` 无任何命中（命令输出为空）；`app/api.py` 全文无日志调用 | 客户说"今天很慢/这条答错了/这个月为什么这么贵"，没有任何手段定位；也拿不出任何证据支持账单对账和故障复盘。（按新分级仍留 P0：它直接决定首单能否交付支持与事后对账，但**工作量可压**——先只做请求日志 + token 计数，不建面板。） | 接入 structlog + 请求 ID 中间件；对 `/chat` 全链路埋点（intent、工具调用次数、prompt/completion tokens、缓存命中、耗时分段）；暴露 `/metrics`（Prometheus），先只做这几个指标，不堆面板 | 3 | **是** | **会**（跑不起来/难排查）。自托管者报 issue 时拿不出任何日志，维护者也无法复现；账单异常时查不出是谁刷的 |
| P0-6 | P0 | **没有交付载体**。仓库无 Dockerfile / compose，部署是手工 bash | `ls Dockerfile docker-compose*` → `No such file or directory`；`DEPLOY.md:7-12` 为 `git clone` + `bash scripts/setup.sh` + 手敲 uvicorn | 每次交付/升级/回滚都是人肉操作，环境漂移不可控；自托管者与下游打包者都会直接要求容器镜像 | 新增 `Dockerfile`（**单阶段**：仓库无 `[build-system]`，按 `requirements.txt` 安装，见 01 §7.1）+ `docker-compose.yml`（app + Caddy TLS + Redis）+ **`.dockerignore` 排除 `.env`、`data/`**；CI 产出带 tag 的镜像 | 2 | **是** | **会**（跑不起来）。没有容器就没有「5 分钟跑起来」，这是开源项目第一道流失点 |
| P0-7 | P0 | **Schema 无版本号，迁移不可回滚，且会自动改写任何打开的库** | `app/db.py:42-49` 迁移就是一张硬编码的 `ADD COLUMN` 列表；`app/db.py:53-62` 只加列、无降级路径；全仓无 `user_version`/`schema_version`（grep 无命中）；`app/db.py:26-27` `connect()` 对任意 DB 首次打开即 `migrate` + `executescript` | 新版本一旦写坏客户数据，**没有回滚路径**——只能靠备份，而备份策略目前也不存在（见 P0-8）。另外「打开即升级」意味着拿客户库做一次只读排查就把它升级了 | 引入 Alembic（或最小版本表 + 显式 up/down 脚本）；`connect()` 改为**检查版本不匹配则报错**而非自动迁移，迁移只在显式命令中执行 | 3 | **是** | **会**（丢数据）。自托管者升级即改库、无回滚；只读排查一次就把对方的库升级了 |
| P0-8 | P0 | **三个 SQLite 文件无例行备份、无恢复演练、无 DR**。WAL 模式下直接 `cp *.db` 拷贝会丢已提交事务，且备份策略目前不存在 | `app/db.py:22-27` 打开即写（migrate）；`app/schema.sql:7` `journal_mode=WAL`；三库分散：`app/config.py:30`（`scholar.db`）、`app/context.py:21`（`chat_ctx.db`）、`app/user_memory.py:26`（`user_mem.db`）；`ls scripts/` 与 `grep -rln -i "backup\|restore" scripts/ tests/ docs/` **无任何备份/恢复脚本**；`DEPLOY.md` 全文无备份章节；`.github/workflows/ci.yml` 无恢复演练 | 一旦磁盘坏/误删/迁移写坏，**用户长期记忆与会话历史不可重建**（`scholar.db` 可从 OpenAlex 重采，另两个不能）。这是首单客户最直接的数据丢失面，也直接决定 P0-7 的回滚有没有退路 | ① 新增 `scripts/backup.sh`：用 `sqlite3 "$db" ".backup"`（或 `VACUUM INTO`，**不要直接 cp**）对三库 + `data/model_config.json` 统一打时间戳快照；② **用户态每 15 分钟（litestream/滚动 `.backup`）、语料每日**，归档到对象存储（版本化 + 生命周期）；③ 每次备份后做 `PRAGMA integrity_check`；④ 每周一次自动**恢复到临时目录并跑 `pytest` 冒烟**；⑤ 写 `DEPLOY.md` 恢复 runbook。**目标 RPO ≤ 15 分钟（用户记忆/会话）、≤ 1 小时（`scholar.db`）；RTO ≤ 2 小时** | 3 | **是** | **会**（丢数据）。自托管者的长期记忆与会话不可重建，一次误删或坏盘即永久丢失。**修订 R-02**：2→3（RPO 15 分钟需要 litestream 或滚动全量 + 异地，原 2 人日只够「每周演练」） |
| P0-9 | P0 | **密钥静态保护缺失**：`.env` 与 `data/model_config.json` 均明文落盘；容器化后极易被打进镜像；且只能改文件+重启轮换 | `.env` 存在且被 `.gitignore` 忽略（`git ls-files` 只列出 `.env.example`）；`app/model_config.py:8-9` 自述「key 以明文存在本机 JSON 里（与 .env 同等信任级别）」；`app/model_config.py:68-71` `write_text` 明文写 key，`chmod 600` 在 `except: pass` 中失败即静默；仓库**无 `.dockerignore`**（`ls -a` → NONE，与 P0-6 叠加即把 `.env` 打进镜像）；`app/llm.py:67-68` key 只来自 env、无轮换机制 | 密钥外泄 = LLM 账户被别人刷（直接账单损失）+ 可能的租户数据外流。首单客户安全评审会直接问「密钥怎么存、怎么轮换、会不会进镜像/日志」，答不上来就不签 | ① 加 `.dockerignore`（`.env`、`.env.*`、`data/`、`logs/`）；② 密钥只从 secret manager / K8s Secret / 环境注入，启动时若读文件配置则告警；③ `model_config.json` 改为只存非敏感项，key 引用名而非值；④ 配置轮换脚本（双 key 重叠期 + 热加载，**不重启**）；⑤ P0-5 的日志层统一做 header 脱敏，禁止记录 `Authorization`。**验收**：镜像 `docker history` 与镜像内 `find` 搜不到任何 key；日志全文 grep 不到 key 前缀 | 2.5 | **是** | **会**（密钥外泄）。容器化后 `.env` 极易被打进镜像并推到 GHCR——公开镜像里的 key 等于公开发布。「审稿裁决」02 §5.2 项与 R-06：当前仓库**无 Dockerfile**，「进镜像」风险随 P0-6 落地才成立；现存的真实暴露是明文配置 + Windows 下 `chmod 600` 无效 + `/status` 回显 `base_url`（后者另列 P1-5）。**修订 R-06**：2→2.5（旧配置文件迁移 + `read_auth` 同步 + 轮换 runbook） |
| P0-10 | P0 | **SSRF**：`/model/config` 的 `base_url` 只校验 scheme，可指向任意内网/云元数据地址；`/model/test` 可主动触发请求 | `app/model_config.py:40-42` 仅 `startswith(("http://","https://"))`；`app/api.py:173` `model_set`、`app/api.py:185` `model_test` 均直接落库并热生效；`app/llm.py:127/191/232/270` 对 `f"{base_url()}/chat/completions"` 发起真实 POST | 修完 P0-2/P0-9 后此风险由匿名降为「持有 admin key 的人」，但仍是完整的内网探测/元数据外带通道（`169.254.169.254`、`127.0.0.1:8020` 自身 API、同 VPC 任意服务）。客户安全评审必问 | ① `base_url` 加**出站域名白名单**（配置项，默认只放已知模型厂商域名）；② 解析后 DNS/IP 做内网段黑名单（`127/8`、`10/8`、`172.16/12`、`192.168/16`、`169.254/16`、`::1`、`fd00::/8`）；③ 禁止重定向（httpx `follow_redirects=False`）；④ 出口走固定 egress 代理/防火墙；⑤ `/model/config` 变更写审计日志（变更人、前后 base_url）。**验收**：对 `http://127.0.0.1:8020`、`http://169.254.169.254`、`http://10.0.0.1` 三例返回 400 | 1.0 | **是** | **会**（内网探测）。自托管者的实例可被诱导访问内网与云元数据地址。「审稿裁决」02 §5.4 项：httpx 默认已 `follow_redirects=False`，该项不计工时，故 1.5→1.0 |

| P0-11 | P0 | **`POST /task` 无鉴权、无限流，且会跑多步子代理；`POST /feedback` 同样无 `require_key`** —— 与 P0-1 同级的烧钱面，此前所有文档均漏报 | `app/api.py:560-562` `task_run(...)` 函数签名**无 `Depends(require_key)`**（对比 `app/api.py:681` 的 `/library/expand` 有）；该段 `grep -c "_chat_gate"` = **0**；`app/api.py:566` → `app/harness.py:221` `run()` → `app/harness.py:342/353` 调 `subagents.researcher` / `analyst` | 匿名请求可触发多步 Agent 链路，比单次 `/chat` 更贵；公开实例下是比 P0-1 更划算的刷钱入口。另 `POST /feedback`（`app/api.py:936-940`）同样无 `require_key`，可匿名写 `answer_feedback` 表<br>**全枚举已验证（Lead 复核）**：`app/api.py` 共 **69 条路由**，非 GET **13 条**，其中无 `require_key` 的恰好 **3 条**——`POST /chat`(980，**故意公开且有 `_chat_gate` 限流，不算问题**)、`POST /task`(561)、`POST /feedback`(936，后两条既无鉴权也无限流)。加上「GET 但写库」的 `GET /chat`(990)、`GET /chat/stream`(1015)，**权威写路由共 15 条**。除上述两条外无其他漏网，可据此固化断言清单 | ① `/task` 加 `Depends(require_admin)`（它本就不该对匿名开放）；② 并入 P0-1 的 `/chat` 前缀限流中间件，或单独加更严的闸门；③ `/feedback` 加写鉴权或按 uid 限流；④ **加一条路由表断言测试**：遍历 `app.routes`，断言「所有非 GET 路由 ⊆ 已拦截清单」，防止再漏。 | 1.0 | **是** | **会**（刷爆账单）。匿名可跑子代理链，单次成本高于 `/chat` |

**P0 合计工作量：25.0 人日**（逐项：1.5+2+4+2+3+2+3+3+2.5+1.0+1.0；不含已降级到 P1 的多租户 5 与闸门 1.5。P0-1 上调 +1.0、P0-8 上调 +1.0、P0-9 上调 +0.5、P0-10 下调 −0.5 已计入）

### P1 项（本轮确认降级 + 新增）

| ID | 级别 | 问题 | 证据 | 影响 | 修复方案 | 人日 | 为何不是 P0 |
|---|---|---|---|---|---|---|---|
| P1-1 | P1 | **无多租户**（原 P0-4） | `app/schema.sql:10-121` 全部表无 `tenant_id`/`org_id`；`app/config.py:30` 单一 `DB_PATH` | 卖不出第二单；数据边界靠部署隔离而非代码保证 | 库-per-tenant + 路由层（最省工），连接层强制注入租户过滤 | 5 | **开源版不做**（自托管场景无租户概念，见 `04-ROADMAP.md` §6）。**注意**：用户级隔离不在此列——它已并入 P0-3；共享经验记忆（`app/episodes.py:26-39`）无用户边界的问题同属 P0-3，见本文件「审稿裁决」中 02 §5.3 项与 02 §T8 |
| P1-2 | P1 | **无配额/预算闸门**（原 P0-10）。记账其实已有雏形：`search_episode` 带 `cost_usd/uid` | `app/episodes.py:26-39` 已存 `cost_usd` 与 `uid`；缺的是**闸门**与**价格映射**：`app/llm.py:88-100` 的 `price_input/output` 只读 env，与 `app/llm.py:75` 的 `model()` 不联动（换贵模型成本会低估数倍，闸门同时失效） | 任何访问者都能持续消耗自托管者的 LLM 额度；且现有 `cost_usd` 在换模型后**本身是错的** | ① 先做模型→价格映射（0.3 人日）；② 再做月度软/硬预算闸门（1.2 人日）；③ 配额表可复用 P0-4 的 Redis 计数 | 1.5 | **开源版不做**（预算控制交给自托管者的限流配置）。价格映射本身是个真 bug（换模型后 `cost_usd` 低估数倍），若日后要做需先修它 |
| P1-3 | P1 | **`/review/queue` 公开可读**，暴露待审候选（姓名/机构/引用数/主题/置信度）与队列统计 | `app/api.py:866-871` GET 无鉴权（对比 `app/api.py:874` 的 `/review/decide` 有 `require_key`）；`app/review.py:14-35` 返回 `pid/name/inst/works/cites/score/topics` | 未发布候选（含被二次核验中的人物）对外可见，可被批量爬取；与 P0-2 的读 key 下发叠加后，任何终端用户都能拿到 | 加 `Depends(require_key)` 或并入 P0-2 的读 key 体系；若确需只读，默认关闭 + `ST_REVIEW_PUBLIC=1` 显式开启 | 0.5 | 泄露的是**尚未发布**的候选，不是客户私产；首单客户通常不会访问该接口 |
| P1-4 | P1 | **README 自相矛盾**：徽章 403 passed vs 正文 236 项 | `README.md:11` vs `README.md:203`；`scripts/check_readme.py` 未覆盖此数 | 客户/尽调方 clone 下来看到数字打架，降低可信度 | 测试数改为 CI 自动生成并回写；`check_readme.py` 增加该字段校验 | 0.5 | 不影响功能与数据安全 |
| P1-5 | P1 | **`/status` 公开泄露 `base_url`**（模型端点地址） | `app/api.py:141` 返回 `"base_url": llm.base_url()`；`app/api.py:80` `/status` 在 `_READ_OPEN` 中，即使 `ST_READ_AUTH=1` 也永远匿名可读 | 暴露上游模型厂商/内网端点，为 P0-10 的探测提供现成目标；信息量不大但零成本可修 | 从 `/status` 移除 `base_url`（只保留 `configured/model`）；若运维需要，移到受鉴权的 `/model/status` | 0.2 | 是地址不是数据；但和 P0-10 一起修最省事 |
| P1-6 | P1 | **快照库入库且可公开枚举**：`GET /people` 公开，`data/snapshot/demo.db` 被 git track | `app/api.py:200-213` `/people` 无鉴权，返回 `name/name_zh/last_inst/topics/headline/source`；`git ls-files data/snapshot/demo.db` 有输出；只读实测：60 人、**58 个非空 ORCID**、**40 条摘要** | 姓名+ORCID+单位可被批量爬取（虽皆来自 OpenAlex 公开源，但聚合与再分发是另一回事）；demo.db 进 git 历史后**不可回滚** | ① `demo.db` 做最小化脱敏或移出 git（改由构建脚本生成）；② `/people` 并入读鉴权；③ 摘要字段的再分发条款找法务确认（见 02 §T6） | 1 | OpenAlex 是公开数据；问题在聚合/再分发与「已进 git 历史」 |
| P1-7 | P1 | **审计不可否认性缺失**：复核人 `by` 由调用方自填 | `app/api.py:875-877` `review_decide(..., by: str = "demo-reviewer", ...)`，`require_key` 只验 key 不验人 | 无法证明"谁批准了这条数据"，出事时审计留痕不可信 | `by` 改为从 admin key 绑定的身份读取（随 P0-2 的 key 拆分一起做） | 0.3 | 首单不靠多人复核；但 GA 前必须修 |

> **分级口径（开源版）**：P0 = 「公开发布后会被刷爆账单、丢数据、泄露他人数据，或让人根本跑不起来」；其余一律 P1/P2。多租户（P1-1）与计费闸门（P1-2）在自托管场景无需求，**开源版不做**（见 `04-ROADMAP.md` §6）。

### 每条 P0 的验收方式（一条命令或一个测试）

> 规则：验收必须是**一条命令/一个测试**，跑完能给出确定的通过/失败。`04-ROADMAP.md` 的每个里程碑**必须引用这里的验收 ID**（形如 `A-P0-1`），不得写「完成开发」。

| 验收ID | 对应 | 验收命令 / 测试 | 通过判据 |
|---|---|---|---|
| A-P0-1 | P0-1 | `pytest tests/test_chat_gate.py::test_stream_rate_limited -q`（新测试：连发 `ST_CHAT_BURST+1` 次 `GET /chat/stream`）；或 `for i in $(seq 1 11); do curl -s -o /dev/null -w "%{http_code}\n" "localhost:8020/chat/stream?q=hi"; done \| sort \| uniq -c` | 第 11 次起返回 `429`；测试断言 `status_code == 429` 且 `agent_llm.chat` 调用次数 ≤ `ST_CHAT_BURST` |
| A-P0-2 | P0-2 | `pytest tests/test_auth.py -q -k "read_key_cannot_write"`（新测试：以 `ST_READ_KEY` 调 `POST /review/decide`、`POST /model/config`） | 全部返回 `401/403`；以 `ST_ADMIN_KEY` 调同一接口返回 `200` |
| A-P0-3 | P0-3 | `pytest tests/test_auth.py -q -k "uid_from_token_not_query"`（新测试：带 A 的 token + `?uid=B` 读 `/memory/facts`） | 返回的是 A 的记忆，或直接 `400 query uid 不被接受`；**断言永不含 B 的数据** |
| A-P0-4 | P0-4 | `pytest tests/test_rate.py -q -k "xff_and_cross_process"`（新测试：`X-Forwarded-For` 两个不同值 + 两进程共享 Redis） | 不同来源 IP 各占独立桶；同键跨进程计数累加；`_RATE.clear()` 分支已删除或改为淘汰最旧条目（断言清理后旧键配额不重置） |
| A-P0-5 | P0-5 | `curl -s localhost:8020/metrics \| grep -E 'chat_requests_total\|llm_tokens_total'` 且 `pytest tests/test_obs.py::test_chat_log_has_no_secret` | `/metrics` 出现 `chat_requests_total`、`llm_tokens_total`；日志行含 `request_id/uid/tokens/latency_ms` 且 `grep -i authorization\|api_key` 无命中 |
| A-P0-6 | P0-6 | `docker build -t rs:test . && docker run --rm rs:test sh -c 'test ! -e /app/.env && test ! -d /app/data && echo OK'` | 输出 `OK`；`docker history rs:test` 中 grep 不到任何 key 前缀 |
| A-P0-7 | P0-7 | `pytest tests/test_migrate.py -q -k "version_mismatch_fails_and_down_works"` | 版本不匹配时 `connect()` 抛明确异常（不自动改库）；`migrate down` 后 schema 回到上一版且 `PRAGMA integrity_check` = `ok` |
| A-P0-8 | P0-8 | `bash scripts/backup.sh && bash scripts/restore.sh --to /tmp/restore-check && diff <(sqlite3 data/user_mem.db 'select count(*) from facts') <(sqlite3 /tmp/restore-check/user_mem.db 'select count(*) from facts')`；另 `python scripts/drill_restore.py --rto-budget 7200` | 行数一致、`integrity_check = ok`；演练脚本记录总耗时 ≤ RTO 预算（7200s）并以 0 退出 |
| A-P0-9 | P0-9 | `grep -rIl "$LLM_API_KEY" . --exclude-dir=.git` 在运行态工作目录为空；`pytest tests/test_secrets.py -q -k "no_plaintext_and_hot_rotate"` | 工作目录与镜像内均搜不到明文 key；`model_config.json` 不含 `api_key` 值；改环境注入值后**不重启**新请求即用新 key（测试断言新旧 key 两次调用） |
| A-P0-11 | P0-11 | `pytest tests/test_routes.py::test_all_write_routes_protected`（新测试：遍历 `app.routes`，对每条非 GET 路由断言其 `dependant` 含 `require_admin`；另断言 `GET /chat`、`GET /chat/stream` 在限流中间件覆盖内） | 15 条写路由全部命中；新增写路由若未登记，测试红 |
| A-P0-10 | P0-10 | `pytest tests/test_ssrf.py -q`（三例：`http://127.0.0.1:8020`、`http://169.254.169.254`、`http://10.0.0.1`） | 三次 `POST /model/config` 均返回 `400`；`httpx` 客户端配置 `follow_redirects=False`（断言） |

> A-P0-8 / A-P0-9 需在容器化（P0-6）之后才可完整执行，排期上放 W3 一起验。

### 审稿裁决（02/03 返回后，Lead 逐条复核）

> 复核方式：对每条「我不同意」回源码/命令验证，再定采纳与否。02 的 5 条 + 03 的 4 条 + 02 §9 的 6 条，逐条裁决如下（其中 R-05a 由审稿人自行撤回）。

| 来源 | 反对内容 | 复核结论 | 落地变更 |
|---|---|---|---|
| 02 §5.1 | P0-1 的 0.5 人日偏乐观 | **采纳**。90s/req × 10 burst 确实可积压约 45 个在途请求；且 `app/api.py:110-111` 表满即 `clear()` 会把配额整体重置 | P0-1 0.5 → **1.5**；整改拆 4 步（入口闸门 / 中间件统一 / 删除 clear 分支 / 并发压测） |
| 02 §5.2 | P0-9「无 .dockerignore → 打进镜像」证据链不成立 | **部分采纳**。现状确实无 Dockerfile（`ls` 已验），但 P0-6 一落地就会产生这条路径；且 Windows 下 `chmod 600` 基本无效，「明文落盘」是现存事实 | P0-9 保留 P0（**本次裁决时 2 人日；后续 R-06 已上调为 2.5，以 P0 矩阵为准**），描述改为「当前暴露 vs 容器化后暴露」两段；新增 P1-5 记 `/status` 泄露 `base_url` |
| 02 §5.3 | P1-1 降级不可接受：用户级隔离与租户数无关 | **采纳**。`DEPLOY.md:62` 自认「共享经验记忆是全局的，无隐私边界」；`app/episodes.py:26-39` 的 `search_episode` 无用户/租户过滤，且 `query_norm` 存原始提问 | 用户级隔离（含共享经验记忆无边界、匿名写记忆）**并入 P0-3 的范围**，保持 P0 总数 10 条；P1-1 仅保留「租户级」 |
| 02 §5.4 | P0-10 的 `follow_redirects=False` 是 httpx 默认值，虚增工时 | **采纳**。httpx 默认即不跟随重定向，该项计 0 | P0-10 1.5 → **1.0**；白名单 + 内网段黑名单 + 审计日志保留 |
| 02 §5.5 | P1-2「无 usage 表 → 算不出谁花的」不成立 | **采纳**。`app/episodes.py:26-39` 已有 `cost_usd+uid`，记账是一条 SQL | P1-2 改写为「闸门缺失」，人日 3 → **1.5**；同时标注 `query_norm` 存原问的 PII 留存问题（需法务） |
| 03 §7.1 | `DEPLOY.md:64` 的 `$0.002–0.03` 不能做测算（上界是硬顶不是观测） | **采纳**。`app/agent_llm.py:29` `BUDGET_USD = 0.03` 是预算常量 | 03 改三点口径（均值 / p95 / 硬顶）；05-PILOT 成本锚点改用 03 实测值 |
| 03 §7.2 | 缓存不是主要成本杠杆 | **采纳**。`app/qa_cache.py:58-66` key 含 `uid` 与记忆指纹，跨用户零复用 | 结论保留：缓存不是成本杠杆，Redis 优先给限流（P0-4）。原依赖此结论的商业假设已随 05 移出发布文档 |
| 03 §7.3 | 不能用 97–99% 毛利率讲商业模型 | **已失效**。项目改为开源发布，不再有商业模型 | 相关内容随 03/05 移入 `docs/internal/`，不属发布文档 |
| 03 §7.4 | P1-2 应先修价格映射再做配额表 | **采纳**。`app/llm.py:88-100` 单价只读 env，与 `app/llm.py:75` 的 `model()` 不联动 | P1-2 方案改为「先价格映射 0.3 人日、再闸门 1.2 人日」；03 的 `$0.002383` 注明是 DeepSeek 口径 |
| 02 §5.0 | 4 条「证据存疑」（`/chat/stream` docstring、`/status`、`by` 自填、`/people`/demo.db） | **全部复核成立**（`/status` 见 `app/api.py:141`；demo.db 只读实测 58 ORCID / 40 摘要） | 前两条落为 P1-5；`by` 自填落为 P1-7；`/people`+demo.db 落为 P1-6 |

| 02 §9 R-01 | 01 把 `scholar.db` 当只读语料，但运行期会写 | **采纳**。`review.py:49/53` 写 people/review_queue；`expand.py:149/171/604` 写 people/works/FTS | 01 §2.4/§7.1 改为「只读语料 + 可写运行态」；新增 A14（1 人日，P1）；首单若用复核/发布必须先做 |
| 02 §9 R-02 | RPO 15 分钟与 A2 的「每周演练」不匹配 | **采纳**。全量 `.backup` 每 15 分钟会与查询争 I/O | A2 2→3；P0-8 2→3；分两档：用户态 15min（litestream/滚动）、语料每日 |
| 02 §9 R-03 | 进程级 `ST_STATE_BACKEND` 无法逐租户切 | **采纳**。环境变量一改全租户生效 | 改为 `tenants.state_backend` 数据驱动 + 60s 缓存；`ST_STATE_BACKEND` 只作默认值 |
| 02 §9 R-04 | 版本闸门与「三条独立回滚」互斥 | **采纳**。新 schema 下旧镜像会被闸门拒绝 | 闸门方向化 + `ST_DB_READONLY_ON_NEWER` 只读降级 + 迁移作为 pre-deploy job |
| 02 §9 R-05a | Dockerfile 在 `COPY app` 前 `pip install .` 会构建失败 | **审稿人已自行撤回**（复核 01:224-230 后确认用的是 `requirements.txt`） | 无需改动；01 §7.1 保持现行版本 |
| 02 §9 R-05b | CI 硬编码 5 个包、不读 `requirements.txt`；A7/A8/A13 的新依赖合入即 ImportError | **采纳**。`ci.yml:19` 硬编码，`:27` 只有 `compileall`；`requirements.txt` 无 redis/prometheus/alembic/psycopg | 01 §7.2 改为 requirements 真源 + import 冒烟 + `pip check`；A9 1.5→2 |
| 02 §9 R-06 | A 清单漏 P0-1/P0-2/P0-5，A8 级别矛盾 | **采纳**（人日部分保留意见）。新增 A11（P0-2）、A12（P0-1）、A13（P0-5）、A15（P0-3）；A8 改 P0 | P0-2 人日维持 **2**（审稿建议 3，但改动仅一个中间件 + 一个依赖 + 前端 header + 测试；风险记入 01 §11） |

**未采纳**：02 对 `/chat/stream` docstring「没有 LLM」的措辞质疑——这是**文案 bug**（`app/api.py:1018-1022` 的 docstring 与 1081 的真实调用矛盾），不影响威胁定级，归到 P1-4 文档类，不值单独开一条。

> 复核中发现、00-READINESS 原先漏掉的一条**写侧**事实（已并入 P0-3）：`POST /chat` 无鉴权（`app/api.py:980-987`），`uid` 由 query 传入（`app/api.py:983`），Agent 的记忆工具会 `user_memory.add_fact(uid, ...)`（`app/agent_llm.py:262`）——任何人都能往任意 `uid` 里持久化写入事实，属于**持久化投毒**，不只是读越权。

| 里程碑 | 必须通过的验收 |
|---|---|
| M1 止血（W1） | A-P0-1、A-P0-2、A-P0-8、A-P0-6 |
| M2 身份与密钥（W2） | A-P0-3、A-P0-9、A-P0-4、A-P0-5 |
| M3 可回滚与出口（W3） | A-P0-7、A-P0-10、A-P0-8、A-P0-9（全量回归） |

### 给 01-ARCH.md 的一条硬性假设（必须原文写入 01）

**开源版不提供账号体系。** P0-3 的 `uid` 越权面改用「读写 key 分离 + 写接口未配 admin key 时默认禁用」收敛（见 `04-ROADMAP.md` §2、§6），不做 token 化身份（原估 4 人日）与自助注册（原估 +5~8 人日）——这两项仅作为自托管者自行改造时的参考估算，保留在 `01-ARCH.md` §5.3。

### P0 依赖链（排期时必须遵守）

```
第 0 天即可并行（互不阻塞）：
  P0-1（stream 限流，1.5）
  P0-6（容器化 + .dockerignore，2）  ← 覆盖 P0-9 的「不进镜像」部分
  P0-8（备份脚本 + 恢复演练，3）     ← 覆盖 P0-7 的回滚退路

串行主链：
  P0-2（读写 key 拆分）──> P0-9（密钥管理：轮换/脱敏/不进镜像）
        │                      └──> P0-10（SSRF：base_url 白名单 + 出口限制）
        └──> P0-3（会话 token，uid 出 token）──> [P1-1 多租户]

  P0-4（限流键 + Redis）──> [P1-2 配额/预算]
  P0-5（可观测/token 埋点）─> [P1-2 计量计费]
  P0-7（迁移框架）── 必须早于任何改 schema 的工作（P1-1、P1-2）
```

### 修复顺序（建议 3 周节奏，1 人 + 1 人）

| 周 | 工作 | 结束判据 |
|---|---|---|
| W1 | P0-1、P0-2、P0-8、P0-6 | 流式接口限流生效；无匿名写 key；定时备份可恢复；镜像里 grep 不到 `.env` |
| W2 | P0-3、P0-9、P0-4、P0-5 | `uid` 只能从 token 取；密钥可热轮换且日志无明文；限流按租户/可信 IP；`/chat` 有请求日志与 token 计数 |
| W3 | P0-7、P0-10 + 全量验收 | 迁移有版本号与 down；三例 SSRF 全部 400；上面每条「验收」逐项过 |

> 注意：**P0-7 必须排在 P1-1 和 P1-2 之前**。这两条都要改 schema，没有迁移框架就改表，等于把回滚问题永久固化。

---

## BRIEF.md 与代码不一致之处（按约定以代码为准）

| BRIEF 说法 | 代码/命令实际 | 判定 |
|---|---|---|
| `BRIEF.md:8`：69 个路由 | `grep -cE '^@app\.(get\|post\|put\|delete)' app/api.py` → `69` | ✅ 准确 |
| `BRIEF.md:12`：61 个测试文件 | `ls tests/*.py \| wc -l` → `62` | ⚠️ 差 1，无实质影响 |
| `BRIEF.md:12`：README 声称 403 passed | `README.md:11` 徽章写 403 passed，`README.md:203` 同一文件写「tests/ 236 项测试」——**README 自相矛盾**。本轮未运行测试，两个数字都未验证 | ⚠️ 需在 CI 中把数字自动生成，`scripts/check_readme.py` 显然没覆盖这处 |
| `BRIEF.md:22`：`/chat` 仅按 IP 限流 | 不完整。`POST/GET /chat` 有限流（`app/api.py:985`/`994`），但 `/chat/stream`（`app/api.py:1015`）**完全没有** | ❌ BRIEF 漏报，已升级为 P0-1 |
| `BRIEF.md:31`：数据再分发条款与署名要求「未在仓库中说明」 | `README.md:256` 已写明「数据来自 OpenAlex（CC0）」 | ❌ BRIEF 此条不准。但 CC0 声明是否覆盖 abstract 字段（`app/schema.sql:40`，OpenAlex 摘要源自 Crossref 的倒排索引）仍需法务确认，留到 `02-SECURITY.md` 处理 |
| `BRIEF.md:28`：未见可观测 | 确认：`grep -rn "logging\|logger" app/*.py` 零命中 | ✅ 准确，已列为 P0-5 |
| `BRIEF.md:27`：无 Dockerfile/compose | 确认：`ls` 报 No such file | ✅ 准确，已列为 P0-6 |

| 工作区（非 BRIEF 条目） | `git status --short` → ` D eval/expert_gold.jsonl`（删除，**不是本轮操作**）+ `?? eval/lung_cancer.jsonl`（新增未跟踪） | ⚠️ 若 04/05 要引用 m51/m53 的 eval 数字，golden set 缺失会影响可复现性；引用前先确认出处，不要默认它还在 |

### 一条 BRIEF 没提、但影响架构的发现
数据实际分散在**三个独立 SQLite 文件**：主库 `app/config.py:30`、会话上下文 `app/context.py:21`、用户记忆 `app/user_memory.py:26`。`app/user_memory.py:12-13` 的注释说明这是为规避锁竞争而刻意拆的。这意味着跨库写入**没有事务一致性**（例如一次 `/chat` 同时写记忆和会话，中途失败会留下半截状态），并且迁移到托管数据库时是三条独立迁移路径，不是一条。这条会直接影响 `01-ARCH.md` 的工作量估算。

---

## 如果只能做三件事（一页结论）

> 前提：这周就要把仓库公开、让陌生人自己跑。只允许做三组事，其余全部推后。排序依据是「不做的后果是否已发生且不可逆」。

### 第一件：把门锁上（P0-2 + P0-3 + P0-9 + P0-10 + P1-5）

- **做什么**：读写 key 拆分；`uid` 从服务端 token 解析（invite-only）；密钥只从 env/secret 注入；`base_url` 白名单 + 内网段拒绝；`/status` 去 `base_url`。
- **为什么第一**：这是唯一一类「已经发生就无法挽回」的问题——写 key 在用户浏览器里、匿名可写任意 uid 的记忆、`/model/config` 可把全部 prompt 指向外部。任何人打开一次开发者工具就能自己验证。
- **完成判据**：`A-P0-2`、`A-P0-3`、`A-P0-9`、`A-P0-10` 四条全绿。
- **人日**：约 9.7（2 + 4 + 2.5 + 1 + 0.2）。

### 第二件：让数据丢不了（P0-8 + P0-7 + P0-6）

- **做什么**：三库 `.backup` 快照 + 每 15 分钟 + 每周恢复演练；版本闸门（打开不自动迁移）；Dockerfile + `.dockerignore` + compose。
- **为什么第二**：用户记忆与会话**不可重建**（`scholar.db` 可重采，另两个不能）。没有备份的迁移等于赌博；没有容器的交付每次升级都是人肉事故。
- **完成判据**：`A-P0-8`（RTO ≤ 2h、行数一致）、`A-P0-7`（版本不匹配报错 + down 可执行）、`A-P0-6`（镜像内无 `.env`/`data`）。
- **人日**：约 8.0（3 + 3 + 2）。

### 第三件：让账单和故障看得见（P0-1 + P0-4 + P0-5）

- **做什么**：`/chat/stream` 限流 + 中间件统一覆盖；限流键改为租户/可信 IP + Redis；请求日志与 `/metrics`（含 tokens/cost）。
- **为什么第三**：它不直接导致事故，但决定「出事时能不能解释」。`/chat/stream` 无限流是一夜之间能把账单打穿的洞；没有 token 日志，自托管者查不出账单是被谁刷的。
- **完成判据**：`A-P0-1`、`A-P0-4`、`A-P0-5` 全绿。
- **人日**：约 6.5（1.5 + 2 + 3）。

**三件合计约 24.2 人日**，剩余 P0-8 之外的零头（P1-3/P1-4/P1-7）与全部 P1 功能（多租户 5、计费闸门 1.5、自助注册 +5~8）**明确不在首单范围**。

### 只做一件的话

做**第一件**。因为它是唯一「任何人打开开发者工具就能自己验证你不安全」的一组；第二、三件的问题通常在出事时才暴露，而第一件的问题按 F12 就能看到。

### 明确不做（首单）

- 多租户（P1-1）：自托管场景无此概念。
- 计量计费/配额闸门（P1-2）：自托管场景无需求，预算控制交给限流配置。
- 账号体系/自助注册/SSO：开源版不做，改用读写 key 分离收敛越权面。
- 托管数据库迁移（PG）：开源默认单机 SQLite，PG 作为可选方案留在 01。

---

*交付状态（2026-11-29，开源发布口径）：*

- *发布文档：`00-READINESS` / `01-ARCH` / `02-SECURITY` / `04-ROADMAP` / `06-OSS-LAUNCH`（本目录）。*
- *已移出发布物：`03-COST` / `05-PILOT` / `EXEC-SUMMARY` → `docs/internal/`，仅作历史记录。项目不做商业化，其中的定价与毛利结论已失效。*
- *审稿闭环：02/03 的「我不同意」9 条 + 02 §9 对 01 的 6 条，已全部在上文「审稿裁决」一节逐条处理；02 另有 §10（202 条引用全量核验）、§11（开源发布视角复审）、§12（引用纪律）。*
- *本文件的判定基准已由「客户会不会退款」改为「公开后会不会出事」，10 条 P0 的后果描述相应重写；P1-1 多租户与 P1-2 计费闸门标为开源版不做。*
