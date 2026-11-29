# 06 · 开源发布清单：5 分钟启动只读演示

> 本文件是待实施的发布方案。本轮只交付本文，没有新增容器文件、脚本或应用开关，也没有运行安装、构建或数据库写入。代码块供后续实现时落到标明的文件；通过镜像集成检查后才能发布启动指引。

验收对象：一台已经装好并启动 Docker Engine/Desktop 与 Compose v2 的干净机器，不需要 Python、Git、模型文件或任何 API key。计时从下载 compose 开始，到浏览器能打开界面、查询一位演示人物并收到 SSE `done` 为止，目标不超过 300 秒。安装 Docker 本身另计；网络带宽与处理器架构必须记录，不将缓存镜像的成绩冒充首次启动成绩。

| 路径 | 选择 | 理由与证据 |
|---|---|---|
| 拉取预构建 GHCR 镜像 | 默认入口 | 将依赖解析、数据生成和 schema 迁移放到发布流水线，使用者启动时不访问 PyPI、不采集数据。当前安装入口为 `scripts/setup.sh:27`，CI 目前硬编码依赖（`.github/workflows/ci.yml:19`），必须先补真实镜像检查。 |
| 本地构建镜像 | 贡献者入口 | 保留完整 Dockerfile 与生成命令；不能把首次下载全部 Python 依赖的耗时算成已验证的 5 分钟路径。 |
| 原生 Python 安装 | 补充入口 | 沿用 `requirements.txt`；不作为本次最快启动路径。仓库当前无构建容器（已核实事实），不得把下列示例写成现有能力。 |

已核实事实直接沿用：代码 MIT；`.env` 从未进入 Git 历史，`.env.example` 无真实值，本次没有已知的该路径密钥泄漏。已跟踪的原始演示库有 60 人、58 条非空 ORCID、40 条摘要；发布数据处理见第 9 节。

已定发布边界：**不部署官方在线 demo**，本文的 demo 指使用者本地运行的演示容器。第3节的公开部署防护供自行开放网络入口的维护者使用。数据采用 **A（首发先补 NOTICE，保留原始字段）→ C（硬化期脱敏并由构建脚本生成）**；不得把硬化期的60/0/0写成首发已经达到的结果。

## 1. Dockerfile、compose 与真正只读的 demo

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| 新增 `Dockerfile`、`docker-compose.yml`；修改 `README.md:95` 启动段 | 下列完整容器内容与两条快速启动命令 | 在空目录下载 compose，执行 `docker compose up -d --wait --wait-timeout 120`；再执行本节的冒烟脚本 | 1.0 | GHCR 未公开、tag 不存在、目标架构没有镜像都会直接阻塞启动。 |
| `app/api.py:55/888/1015`、`app/supervisor.py:126`；`web/index.html:368/612/1429` | demo禁网络与任务分支、UI提示；持久化只读契约另见1.1a，不重复计入 | `docker compose exec -T app python scripts/check_demo.py`；SSE结束、写接口503 | 3.0 | classic不等于只读；必须先完成1.1a的W1阻塞项。 |

### 1.1 发布前必须实现的开关契约

| 环境变量 | compose 值 | 当前状态与实施要求 |
|---|---|---|
| `ST_CHAT_ENGINE` | `classic` | 已有；`app/agent_llm.py:897` 与 `README.md:208`。仅决定聊天引擎，不代表无写入。 |
| `ST_DB` | `data/snapshot/demo.db` | 已有；`app/config.py:30`。容器内该路径指向第 9 节生成的发布副本，原始工作区文件不直接打包。 |
| `ST_DEMO_MODE` | `1` | **新增**；强制classic、空uid；可使用匿名sid的进程内会话LRU。禁用模型配置加载、持久化记忆、采集、任务、反馈；同时强制ST_READONLY=1，禁止请求覆盖。 |
| `ST_READONLY` | `1` | **新增、统一只读开关**；只读URI及query_only，版本不符报错；缓存与会话走进程内LRU，不建库或目录。本文不再另设ST_DB_READONLY，避免两个开关互相冲突。 |
| `ST_SEARCH_MODE` | `lexical` | **新增的部署策略值**，映射API的`mode=bm25`；不增加`mode=lexical`（仍422）。demo将`/search`省略mode时的默认值从hybrid改为bm25，显式dense/hybrid在调用模型前503。 |
| `ST_NETWORK_ENABLED` | `0` | **新增**；关闭 LLM、AnySearch、OpenAlex、翻译与自动补库；库外问题正常拒答。需在所有网络适配器入口检查，不能只靠 UI 隐藏。 |
| `ST_WRITES_ENABLED` | `0` | **新增**；demo 强制为 0。非 demo 也须显式打开才提供管理写操作。 |
| `ST_READ_AUTH` | `0` | 已有；公开演示读接口开放。管理密钥仍不下发。 |
| `ST_CACHE_TTL` | `300` | 已有；ST_READONLY下改为进程内缓存TTL，不读写kv。现状仅设0不能关闭写入（`app/qa_cache.py:63/77`）；先实现下节后此值才有该含义。 |
| `ST_AUTO_EXPAND` | `0` | 已有；`app/agent_llm.py:762`。仍需 demo 的独立网络总闸门。 |
| `ST_RERANK_DIR` | `/opt/no-reranker` | 已有；固定到不存在的位置，防止从宿主模型目录取资源；`app/rerank_ce.py:42` 支持词法回退。演示不承诺有重排模型的质量。 |
| `LLM_API_KEY`、`DEEPSEEK_API_KEY`、`ANYSEARCH_API_KEY`、`ST_OPENALEX_KEY`、`ST_API_KEY`、`ST_READ_KEY`、`ST_ADMIN_KEY` | 空字符串 | 前四项清空已有凭据入口，后三项不要求配置；后两项是第 4 节新增。镜像中不放 `.env`，也不加载 `data/model_config.json`。 |

demo聊天继续调用classic规则规划与只读工具：`app/api.py:917/1158`统一使用只读classic分支；`app/supervisor.py:140`与`app/agent.py:376/406/491`的上下文读写转进程内LRU，`:224`长期记忆事件禁用。task路由返回“不支持此演示操作”，不调用`app/harness.py:222`。响应固定engine=classic，不转LLM；进程重启会清空会话。

读路径也要审计副作用：`GET /chat`（`app/api.py:990`）、`GET /chat/stream`（`:1015`）**现状是GET但会写库**。**02 §9.5附近旧清单有误，以本节15条权威清单为准**。改造前清单中的聊天入口也必须拦截；只有第1.1a的LRU/只读改造完成且验收通过后，三个聊天入口才改为允许的无持久化计算。不能因为HTTP方法是GET就放行。UI只显示已审核的只读能力，不自动加载禁用面板。

只读连接核心片段（放到 `app/db.py`，版本检查函数由第 6 节实现）：

```python
def open_demo_db(path):
    from app.dbconn import open_sqlite
    conn = open_sqlite(path, writable=False, immutable=True)
    ensure_version(conn, expected=1)
    return conn
```

`immutable=1`只用于已checkpoint且不会再变化的发布副本，不能用于普通库。`app/db.py:26-27`每次连接都会调用迁移/DDL，但当前demo快照结构齐全时这些操作可能空转，**不能据此声称当前connect在只读快照上必然写入或启动必崩**。实际阻塞须按下节三档区分。

### 1.1a W1阻塞：ST_READONLY=1的完整行为契约

**当前不具备完整只读运行能力，团队复测区分以下三档**：

| 只读场景 | 准确边界与证据 |
|---|---|
| ① data/目录ro挂载 | 启动路径需要建立辅助库时失败：`app/context.py:25-26`先mkdir再connect创建chat_ctx.db；`app/user_memory.py:69-71`同构。不能把仅主库ro与整个data目录ro混为一谈 |
| ② 仅demo.db为ro，执行问答 | 运行期仍有实际写入：`app/api.py:930 → app/qa_cache.py:77 → app/memory.py:77`的INSERT INTO kv；会话等也是副作用。只看启动/health通过不能验证完整只读 |
| ③ demo.db落后于代码schema | 首次连接尝试ALTER/DDL而失败（`app/db.py:26-28/53-66`）。**当前快照不触发**：团队复测6条MIGRATIONS均满足，schema.sql的20个IF NOT EXISTS对象已存在，迁移及DDL空转；这是后续漂移隐患，非当前启动必崩的证据 |

三档由**同一个ST_READONLY=1契约**处理：禁止写路径、迁移改版本校验、跳过mkdir，不能拆成三笔修复。新增工作量**1.5人日**归04的W1只读契约；W1为5.0人日。最新全量按04已定**27.6人日**（含P0-11写入口封口1.0），本文不重复累加。C阶段脱敏与schema预迁移合并为同一次构建生成动作，见第9节，不另计“修漂移”人日。

| 边界 | 必须实现的行为 | 验证断言 |
|---|---|---|
| 主库连接与版本 | `connect()`只以mode=ro打开，先校验预期版本；不符立即报错退出，不迁移、不executescript、不commit、不mkdir。普通运行库不滥用immutable | 正确版可检索；旧版/新版均启动失败且文件未变 |
| 三库与惰性DDL | context/session_memory/user_memory不能在任何读路径自动创建辅助库、WAL或表。只读演示的session不打开chat_ctx.db，长期记忆关闭；非demo需要读取已有辅助库时也必须只读且校验对应版本 | 缺少辅助库仍能跑本地演示；无新增db/WAL/SHM |
| qa_cache/memory | `qa_cache.get/put`及`memory.cache_get/cache_put`先分流到线程安全进程内LRU；不调用corpus_version的有副作用连接。256条、TTL300秒、总值≤16MiB、单值≤128KiB，超限逐出，不落盘 | 连问命中缓存；重启清空；不存在kv写入 |
| session/context | 匿名sid对应进程内LRU：512会话、每会话40消息、闲置TTL30分钟、总值≤32MiB；锁保护读改写，按LRU逐出。空sid按无会话单轮处理，超长sid拒绝。重启与单worker边界在UI说明 | 指代可在当前进程延续；无跨会话串数据；重启不保留 |
| 所有写接口 | 全局只读中间件先于鉴权/业务执行返回503，正文`{"detail":{"code":"READ_ONLY","message":"read-only mode"}}`；admin key不能绕过。使用下列15条清单，按能力而非HTTP方法判断；聊天仅在去持久化改造通过后作计算例外 | 清单中其余写能力全部503；未改造的GET聊天也不得放行 |
| 内部写路径 | hooks审计只输出脱敏stdout；建表/建档/扩充/后台构建禁用；持久化记忆、episode与RSI不执行。不能只靠捕获readonly异常掩盖失败 | 常规查询、SSE、库外拒答正常；任务拒答不写文件 |
| /status与界面 | 返回`read_only:true, cache_backend:"memory", session_backend:"memory", search_mode:"lexical", reranker:"lexical"`，展示会话不持久与词法限制；不回显模型端点或凭据 | 冒烟检查状态字段与UI提示，日志无readonly数据库异常 |

#### 三条聊天入口的degrade实现契约（追加⑥）

`readonly: "degrade"`表示**正常返回答案，但不持久化**：`POST /chat`、`GET /chat`返回JSON答案；`GET /chat/stream`仍发送token与done事件。允许本进程内有界QA缓存和sid会话延续，重启、TTL到期或逐出后丢弃；不把聊天整体503，也不把答案答完即丢弃。demo仍强制classic、无需模型key。此契约归W1既有1.5人日只读改造，不另加人日；风险是只改入口、漏掉内部工具或流式worker。

实现归属：新增`app/readonly_runtime.py`集中提供进程启动时确定的只读策略、QA LRU与session LRU（容量沿用上表），由缓存/会话适配器与三条聊天入口共同调用。只读中间件只依据权威清单选择503或允许进入该运行时，**字符串degrade本身不会自动改写任何底层写入**。`ST_DEMO_MODE=1`或`ST_READONLY=1`均启用此策略，不能只对demo分支生效。

**首选方案是在数据库连接层设置收口点，人工枚举探针仅作定位补充，两层均保留**：新增`app/dbconn.py`统一工厂`open_sqlite(path, *, writable=False, immutable=False)`。只需把四个已有薄封装改为该工厂的四个调用，不是重构十几处；`episodes.py`、`qa_cache.py`、`memory.py`直连数均为0，原本即经这些封装访问。此工作沿用W1只读契约估工，不重复加总。

| 当前直连（已核实） | 改法/豁免理由 |
|---|---|
| `app/db.py:18` | 主库封装改调open_sqlite |
| `app/context.py:26` | chat_ctx.db封装改调open_sqlite |
| `app/session_memory.py:37` | chat_ctx.db另一封装改调同一工厂，不漏改 |
| `app/user_memory.py:70` | user_mem.db封装改调open_sqlite |
| `app/snapshot.py:55/61` | 两处显式豁免：离线构建脚本，运行时无关；实施时在这两处添加此理由注释，聊天进程不得调用该脚本 |

工厂对每次连接请求计数；只读策略下收到`writable=True`必须**先增加write_attempts再抛READ_ONLY**，不能仅计数后照常写入，也不能先打开数据库后才判定。`writable=False`才以URI mode=ro打开，并由工厂设置sqlite3.Row、query_only及下述authorizer；immutable=True仅适用于已checkpoint的不可变发布副本。demo不允许辅助库连接。连接层计数线程安全、覆盖SSE worker，请求完成且worker退出后须断言write_attempts=0；业务层cache_put/会话保存/add_fact/add_event/episodes.record探针另留作定位，两层不能合并，异常被业务捕获也不能清除已记次数。

**唯一入口独立守护（Git Bash/Linux；当前排除离线脚本后为4，改造后必须为0）**：

```bash
git grep -n "sqlite3.connect" -- app/ | grep -v "app/dbconn.py" | grep -v "app/snapshot.py" | wc -l
```

该命令与连接工厂必须成组交付，CI下方用test断言计数为0；两项豁免仅限工厂实现与上述离线脚本。别名调用另由AST/运行时防绕过守护覆盖，不能以grep为0替代它们。

> **用"收口点"代替"清单"**——这是「审查动作必须由外部枚举清单驱动」在代码层的对应：**清单会漏，收口点不会。**

收口成立的前提必须由CI验证：运行模块的SQLite连接只能调用该工厂，AST检查覆盖sqlite3.connect、别名导入与别名调用，新增绕过必须红；测试再在应用导入前拦截sqlite3.connect，发现绕过工厂的连接先计数再报错。除工厂实现app/dbconn.py外，允许保留原始sqlite3.connect的离线迁移/构建脚本只限scripts/与app/snapshot.py；它们保留裸连接，不要求改调工厂的writable=True，且不得被app/导入，由下方CI的import文本守护检查。唯一入口grep的基线4仅表示app/中四处直接连接文本，不代表完整运行期调用图，须与AST及运行时防绕过配套。**连接计数不等于SQL写入计数**：工厂返回的只读连接还须安装set_authorizer，在DML、DDL、ATTACH/DETACH及可写PRAGMA执行前增加sql_write_attempts并返回SQLITE_DENY；这能发现“通过ro连接执行迁移后吞异常”的漏接。验收同时要求bypass_attempts、write_attempts、sql_write_attempts均为0，人工后端探针提供具体调用点。SQLite工厂不覆盖普通文件写入，审计日志仍只发stdout，文件写入用测试期进程审计钩子先计数再拒绝受保护目录的写操作，不能以数据库收口替代文件副作用验证。
受保护目录必须从与应用同源的`DB_PATH`、`MEM_DB`、`CTX_DB`最终路径的父目录派生并规范化去重，**禁止手写第二份目录清单**；测试启动器先通过无导入副作用的共享路径配置源取得这些值，再安装钩子，不能为读取路径而提前导入app。
文件审计钩子须**在import app或任何app子模块之前安装**，与sqlite3.connect拦截时机一致，覆盖导入期的文件写入；测试不变量是受保护目录内零写入，不强行把普通文件操作收敛到单一工厂。
普通文件写入的收口点仅测试期生效；生产环境的文件副作用由只读挂载保证，`ST_READONLY=1` + 可写主机的组合靠测试而非运行时拦截。

| 改哪里（当前证据） | 必须落地的分流，不由限流代劳 |
|---|---|
| `app/api.py:893-930/980-995`；`app/qa_cache.py:63/77`；`app/memory.py:73-81` | `_timed_supervise`执行前选择同一只读运行时；QA get/put在连接数据库和corpus_version之前切到LRU，禁止`INSERT INTO kv`。缓存键隔离uid、sid与相关会话上下文，保留发布语料版本；不可直接复用持久化缓存函数再吞readonly异常 |
| `app/context.py:24-29/56-60/84-92`；`app/session_memory.py:35-44/55-60/100-104`；`app/agent.py:376/406/491`；`app/agent_llm.py:875-877` | context与session读写都走同一个内存适配器；只读时不打开或创建chat_ctx.db，不做DDL、append落库、摘要持久化；空sid仍单轮 |
| `app/agent_llm.py:250-263/881-891`；`app/user_memory.py:62-79/121-125/201` | 只读时禁用持久化记忆读取与规则抽取；remember工具在`add_fact`之前返回`ok:false,error:"READ_ONLY"`，不得假称已保存；跳过`memory_extract.apply`与`add_event`，不能先连接user_mem.db再判断。底层持久化API仍拒绝只读调用，作为漏接时的保护 |
| `app/agent_llm.py:858`；`app/episodes.py:68/100-111/117-122/207/215-218` | 只读时在调用前跳过episodes.record及带DDL/计数的recall、使用反馈；不连接user_mem.db、不产出新episode_id。RSI与补库同样关闭，不用异常吞掉写失败来伪装完成 |
| `app/api.py:1015/1033-1035/1116-1118` | SSE在创建StreamingResponse前明确选择同一只读运行时，将其传入生成器和可能的worker；缓存get/put、会话及agent工具全部使用同一适配器，不能只改普通JSON聊天分支。断开连接释放在途名额，不触发后台持久化 |
| `app/api.py:115-118/985/994/1015`；第3节`app/rate_limit.py` | 当前`_chat_gate`**只做限流429，不做鉴权或写入拦截**，且SSE尚未调用它。按第3节由统一限流中间件替换现有两处调用，三条入口一并注册，SSE在响应头前拒绝超额请求（A-P0-1）；不得把“接了限流”当作degrade已实现 |

新增`tests/test_demo_readonly.py`，统一验收命令（待实现后）：`python -m pytest tests/test_demo_readonly.py tests/test_demo_rate.py -q`。fixture仅准备临时版本化三库，辅助库预置非空记录并完成checkpoint；检查器用标准库sqlite3的mode=ro直接统计每张业务表行数，不调用应用connect。参数化三条入口，在`ST_READONLY=1`下用同一非空uid/sid连发两次相同的库内问题，JSON两次均有答案；SSE两次均有答案token及done、连接正常结束。再覆盖辅助库完全不存在的启动场景，以及仅ST_READONLY=1、非demo的分支（LLM用可控stub，绝不调用真实provider）。

| 对照 | 必须断言；对应改动未做时的失败条件 |
|---|---|
| 重复问题与内存生命周期 | 两次都成功；允许第二次命中**内存**缓存；另用冻结会话上下文的缓存单测验证LRU命中。清空LRU后再问仍成功；进程重启缓存/会话清空。不能用“第二次命中缓存”本身判断是否写库 |
| 文件与行数 | 每次请求前后比较主库、user_mem.db、chat_ctx.db的mtime_ns、大小、SHA256及逐表行数，均不变；缺失辅助库仍缺失，无新增WAL/SHM。只读挂载下复跑同一三入口矩阵，不能只测health。**该行在只读挂载下恒真，鉴别力由下两行的收口点/探针与负控制承担** |
| 收口点与不吞异常的补充探针 | 首先断言统一工厂的bypass_attempts/write_attempts/sql_write_attempts及受保护文件写入尝试全部0；再对持久化cache_put后端（不拦截LRU适配器）、会话数据库连接/保存、user_memory.add_fact/add_event、episodes.record安装**先记调用再抛错**的定位探针，断言调用数全部0；同时用LLM工具stub主动请求remember/经验记录，确保该路径被覆盖。即使业务捕获异常返回了答案，任一计数非零也必须红 |
| 负控制与SSE限流 | 临时把任一适配器切回持久化后，必须在收口点计数或指定定位探针处失败；另故意以writable=True请求连接、绕过工厂、在ro连接执行DDL并吞异常，分别断言对应计数非零使验收红；受保护文件写入也须有同类反例。恢复后正常通过，不能以文件未变替代这些失败。三个入口都验证超额429，SSE断开释放额度；限流用独立进程/可控时钟，正常两次问答不得被默认burst误伤 |

**仅mtime/行数不变不足以证明无写入尝试**：只读挂载或既有try/except可能掩盖失败，同值UPDATE也可能不改变行数；因此文件快照必须和写入探针、强制缓存未命中的子用例、负控制一起验收。上述测试和新模块尚未落地，本轮未声称运行通过。

#### 写路由权威清单与CI闸门（L4-1 / P0-11）

02旧清单漏了管理写入口，且误写不存在的`POST /topic/expand`；实际是`POST /library/expand`。以下15条策略存入新增app/readonly_routes.py。显式区分拦截全集15、管理鉴权子集12与公开聊天3，以及503/degrade行为；**禁止给15条统一挂admin**。**路径必须与`@app.post(...)`等路由声明逐字一致，包括`:int`这类转换器**；CI直接比较`route.path`原始字符串，不删除转换器，也不做字符串前缀匹配。

```python
WRITE_ROUTES = {
    ("POST", "/model/config"): {"intercept": True, "auth": "admin", "readonly": "503"},       # api.py:172
    ("POST", "/model/test"): {"intercept": True, "auth": "admin", "readonly": "503"},         # api.py:184
    ("POST", "/task"): {"intercept": True, "auth": "admin", "readonly": "503"},               # api.py:561; no key/gate today
    ("POST", "/memory/fact"): {"intercept": True, "auth": "admin", "readonly": "503"},        # api.py:589
    ("POST", "/memory/feedback"): {"intercept": True, "auth": "admin", "readonly": "503"},    # api.py:604
    ("POST", "/library/expand"): {"intercept": True, "auth": "admin", "readonly": "503"},     # api.py:681
    ("POST", "/library/publish"): {"intercept": True, "auth": "admin", "readonly": "503"},    # api.py:693
    ("POST", "/people/{pid:int}/name-zh"): {"intercept": True, "auth": "admin", "readonly": "503"}, # api.py:718
    ("POST", "/review/decide"): {"intercept": True, "auth": "admin", "readonly": "503"},      # api.py:874
    ("POST", "/feedback"): {"intercept": True, "auth": "admin", "readonly": "503"},           # api.py:936; no key today
    ("POST", "/rsi/run"): {"intercept": True, "auth": "admin", "readonly": "503"},            # api.py:636
    ("POST", "/rsi/rollback"): {"intercept": True, "auth": "admin", "readonly": "503"},       # api.py:648
    ("POST", "/chat"): {"intercept": True, "auth": "public", "readonly": "degrade"},          # api.py:980
    ("GET", "/chat"): {"intercept": True, "auth": "public", "readonly": "degrade"},           # api.py:990; GET writes today
    ("GET", "/chat/stream"): {"intercept": True, "auth": "public", "readonly": "degrade"},    # api.py:1015; GET writes, no gate
}
WRITE_ROUTE_INVENTORY = frozenset(route for route, p in WRITE_ROUTES.items() if p["intercept"])
ADMIN_WRITE_ROUTES = frozenset(route for route, p in WRITE_ROUTES.items() if p["auth"] == "admin")
PUBLIC_CHAT_ROUTES = frozenset(route for route, p in WRITE_ROUTES.items() if p["auth"] == "public")
```

**P0-11 / A-P0-11，1.0人日，归W2**：`app/api.py:561-562/936-940`的task与feedback目前无`Depends(require_key)`；task经`app/harness.py:221/342/353`调用子代理，未走`_chat_gate`，形成匿名消耗模型资源的入口。实施时给两者绑定管理鉴权；task增加与聊天共用的限流/在途预算；只读模式一律503，不进入harness。不能只改现有require_key函数，因为这两个函数根本没有绑定它。验证：`python -m pytest tests/test_route_inventory.py tests/test_demo_auth.py tests/test_demo_rate.py -q`；覆盖无key拒绝且未调子代理、有key仍限流、只读有key也503。风险：只封UI入口仍可直接请求API。

**实施期独立守护（不依赖新模块；Git Bash/Linux）**：下列命令当前基线为**10**，改造后必须返回**0**。当前`app/api.py`旧依赖行号为173、185、590、605、637、649、682、694、720、877；12条管理写路由中10条须替换旧依赖，task（561）与feedback（936）原本没有，须新增管理依赖。

```bash
git grep -n 'Depends(require_key)' -- app/ | wc -l
```

CI必须另用`test "$(git grep -n 'Depends(require_key)' -- app/ | wc -l)" -eq 0`把非零计数变成失败，不能仅打印计数。该静态守护与下面递归运行期断言**两条都要，不是二选一**：前者现在即可执行、识别替换进度，后者检查路由级及嵌套绑定，防止换一种写法重新引入旧依赖。

CI新增`tests/test_route_inventory.py`，核心可粘贴；模块应在测试fixture中指向已准备的临时版本化数据库，禁止触碰原始演示库：

```python
from fastapi.routing import APIRoute
from app.readonly_routes import (WRITE_ROUTES, WRITE_ROUTE_INVENTORY,
                                 ADMIN_WRITE_ROUTES, PUBLIC_CHAT_ROUTES)

def test_every_non_get_business_route_is_intercepted(versioned_demo_env):
    from app.api import app
    actual = {(method, route.path)
              for route in app.routes if isinstance(route, APIRoute)
              for method in route.methods if method != "HEAD" or "GET" not in route.methods}
    non_get = {entry for entry in actual if entry[0] != "GET"}
    missing = non_get - WRITE_ROUTE_INVENTORY
    stale = WRITE_ROUTE_INVENTORY - actual
    assert not missing, f"new non-GET routes require read-only policy: {sorted(missing)}"
    assert not stale, f"inventory references absent routes: {sorted(stale)}"
    assert len(WRITE_ROUTE_INVENTORY) == 15
    assert len(ADMIN_WRITE_ROUTES) == 12 and len(PUBLIC_CHAT_ROUTES) == 3
    assert ADMIN_WRITE_ROUTES.isdisjoint(PUBLIC_CHAT_ROUTES)
    assert ADMIN_WRITE_ROUTES | PUBLIC_CHAT_ROUTES == WRITE_ROUTE_INVENTORY
    assert all(WRITE_ROUTES[r]["readonly"] == "503" for r in ADMIN_WRITE_ROUTES)
    assert all(WRITE_ROUTES[r]["readonly"] == "degrade" for r in PUBLIC_CHAT_ROUTES)
    assert {("GET", "/chat"), ("GET", "/chat/stream")} <= WRITE_ROUTE_INVENTORY

def test_admin_dependency_is_only_on_admin_subset(versioned_demo_env):
    from app.api import app, require_admin
    def calls(dependant):
        result = {dependant.call}
        for child in dependant.dependencies:
            result.update(calls(child))
        return result
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        deps = calls(route.dependant)
        for method in route.methods:
            pair = (method, route.path)
            if pair in ADMIN_WRITE_ROUTES:
                assert require_admin in deps, f"admin dependency missing: {pair}"
                assert "require_key" not in {getattr(c, "__name__", "") for c in deps}, \
                    f"legacy require_key still bound: {pair}"
            elif pair in PUBLIC_CHAT_ROUTES:
                assert require_admin not in deps, f"public chat accidentally requires admin: {pair}"
```

这里遍历`app.routes`中的业务APIRoute，不把框架生成的文档HEAD路由或只读StaticFiles挂载算作业务写接口。上方仅排除GET路由附带的HEAD，消除FastAPI版本是否自动附带HEAD的差异；独立声明的业务HEAD与OPTIONS仍须显式登记审核，不能静默排除。挂载子应用须递归纳入盘点。该测试负责清单完整性，不能证明新增GET无副作用；CI还须对清单内12个非聊天写入口逐个发合法形状请求，断言只读503且底层写/模型调用次数为0；三个聊天入口只在LRU改造完成后做无写入例外。后续新增写入口须同时更新集合与行为测试，不能为保持15这个历史数量删除新入口。

全量静态扫描覆盖`app/*.py`的SQL执行、DDL、连接、commit和文件写入；下表是底层副作用调用点。其中DDL可能因对象已存在而空转；普通SELECT也可能经connect触发落后schema升级，不能遗漏读路径：

| 当前调用点（文件:行） | 现有副作用 | 只读处理 |
|---|---|---|
| `app/db.py:17/25-28/33-38/53-66` | 建目录、自动迁移、schema脚本、补列 | 连接只校验；init/migrate仅显式离线命令可用 |
| `app/db.py:92/114/131/139/147/159-168` | meta、人物、论文、作者关系、边及FTS写入 | 底层写函数统一拒绝只读调用 |
| `app/api.py:930/1118`；`app/qa_cache.py:63/77`；`app/memory.py:34-40/77-81/124/144/165` | 普通/SSE缓存put、kv与档案diff，清理还会init | qa缓存LRU；档案diff/清理写接口503 |
| `app/context.py:24-29/56-60/84-92/147-148`；`app/agent.py:376/406/491` | 建chat_ctx.db、WAL、DDL、上下文save/reset | 全部context读写改LRU，不连接辅助库 |
| `app/session_memory.py:35-44/55-60/100-104/113-115`；`app/agent_llm.py:593-594/875-877` | 会话读取时建表；保存、截断、摘要、reset | 同一个会话LRU适配器，demo不启LLM摘要 |
| `app/user_memory.py:62-79/121-125/140/201/242-243`；`app/memory_recall.py:193`；`app/supervisor.py:224-227` | 建user_mem.db、事实更新、事件、删除 | demo关闭长期记忆；所有持久化入口拒绝 |
| `app/episodes.py:100-104/119-122/207/215-218`；`app/rsi.py:63-67/102-107/151`；`app/agent_llm.py:858/888` | episode“读”会DDL；使用计数、策略与日志写入 | 只读跳过episode/RSI，不允许读辅助功能反向建表 |
| `app/harness.py:73-85/93-94/215/235/242/263/273/282/453/476/491`；`app/hooks.py:102-107/133` | init多表、任务/span、VFS文件、audit | task禁用；hooks不初始化数据库且只发stdout |
| `app/api.py:950-955`；`app/model_config.py:68-71`；`app/zh_names.py:63-64/138-143`；`app/review.py:49-56` | 反馈、配置JSON、改名与重建FTS、复核 | 所有对应写路由503；原函数也校验只读总闸门 |
| `app/expand.py:78/137/148/170/402-406/484/504/594-604/716/730`；`app/expand_author.py:58/77/115/127/134-143/195-206` | 扩充日志、论文/作者、发布、FTS、回退更新 | demo禁止自动扩充，后台/写API不能绕过 |
| `app/graph_analytics.py:71-74`；`app/institutions.py:39-51/100/118/135`；`app/venues.py:57-61/85/96/109`；`app/impact.py:47-76`；`app/rank.py:115-135`；`app/cluster.py:126-146` | 社区、机构、期刊、影响与排序构建DDL/DML | 构建放发布准备期；UI缺少预计算数据时说明不可用，不现场补表 |
| `app/aliases.py:51/60-73`、`app/import_orgs.py:64-104`、`app/import_external.py:123-250`、`app/ingest.py:139`、`app/ingest_works.py:107-208` | 别名、组织、外部数据与采集入库 | 离线工具不加入demo路由，写函数启动前检查只读 |
| `app/build_dossiers.py:120-152/211-212`、`app/build_chunks.py:35-80`、`app/build_chunks_full.py:28-58`、`app/build_vectors.py:69-74` | 建档、摘要切块、向量表/FTS | 不在demo请求内调用，不需安装模型包 |
| `app/backfill_positions.py:87`、`app/dedupe_people.py:113-164`、`app/endorse_filter.py:99`、`app/enrich_country.py:90-177`、`app/enrich_people.py:86-97`、`app/enrich_works.py:71-104`、`app/fetch_fulltext_urls.py:86`、`app/fetch_pdfs.py:92`、`app/fetch_refs.py:118/133` | 数据修订、抓取与关系写入 | 只允许离线准备，不作为缺字段时的自动修复 |
| `app/rebuild_fts.py:17-28`、`app/rebuild_links.py:35-149`、`app/recompute_endorse.py:39-48`、`app/rejudge.py:34-66`、`app/repair_fts.py:31`、`app/snapshot.py:139-155`、`app/memory.py:165` | 重建、重判、导出及缓存清理 | 显式维护操作；只读进程不得启动 |
| `app/health_watch.py:30/41`及`app/harness.py:85/93-94` | logs目录/文件与VFS写入 | 禁止该后台写文件任务；运行日志stdout，不写仓库 |

一条验收命令（下列脚本落地且已准备版本匹配的demo-release/demo.db及manifest后执行）：`python -B scripts/check_readonly_mount.py --image researchscout:release-test`。当前代码尚未实现契约，本文未运行此脚本。验收挂载发布库只读、执行`/search`与聊天/SSE，并核对app/、data/snapshot/、web/、scripts/文件集合/size/mtime_ns；不快照data/*.db等可能有后台写入的工作库，也不读.env。独立的镜像内数据库hash检查覆盖实际绑定的demo-release副本。

`scripts/check_readonly_mount.py`完整内容：

```python
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

p = argparse.ArgumentParser()
p.add_argument("--image", required=True)
a = p.parse_args()
root = Path(__file__).resolve().parents[1]
def snapshot():
    result = {}
    for scope in ("app", "data/snapshot", "web", "scripts"):
        for base, dirs, names in os.walk(root / scope, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".env")]
            for name in names:
                if name.startswith(".env"):
                    continue
                path = Path(base) / name
                stat = path.stat(follow_symlinks=False)
                result[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns)
    return result
before = snapshot()
name = "readonly-check-" + uuid.uuid4().hex[:12]
data = root / "demo-release"
if not (data / "demo.db").is_file() or not (data / "manifest.json").is_file():
    sys.exit("缺少 demo-release/，先运行 python scripts/build_demo.py（默认C；首发A须加 --phase A --i-know-orcid）")
def docker(*args):
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True)
try:
    docker("run", "-d", "--name", name, "--read-only", "--network", "none",
           "--mount", f"type=bind,source={data},target=/opt/researchscout/data/snapshot,readonly",
           "-e", "ST_READONLY=1", "-e", "ST_DEMO_MODE=1", "-e", "ST_SEARCH_MODE=lexical",
           a.image)
    ready = "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8020/health',timeout=1)"
    for attempt in range(60):
        probe = subprocess.run(["docker", "exec", name, "python", "-c", ready],
                               capture_output=True, text=True)
        if probe.returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("container health timed out")
    docker("exec", name, "python", "scripts/check_demo.py")
    status_check = ("import json,urllib.request; "
                    "s=json.load(urllib.request.urlopen('http://127.0.0.1:8020/status')); "
                    "assert s['read_only'] is True and s['cache_backend']=='memory' "
                    "and s['session_backend']=='memory' and s['search_mode']=='lexical'")
    docker("exec", name, "python", "-c", status_check)
finally:
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)
    after = snapshot()
    changes = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
    if changes:
        for path in changes[:5]:
            print(f"CHANGED {path}: before={before.get(path)} after={after.get(path)}", file=sys.stderr)
        raise AssertionError(f"{len(changes)} files changed in app/data-snapshot/web/scripts")
print("READONLY_MOUNT_OK: search + SSE + status + unchanged scoped file mtime")
```

### 1.1b 精简依赖核实与检索质量说明

**顺序约束：`ST_SEARCH_MODE`闸门 + `/search`默认值修正合并前，不得产出精简依赖镜像。** 必须先让不带mode和显式bm25的API请求都通过，再移除模型包；UI默认bm25（`web/index.html:226`）不能替代API验证。

| 结论 | 证据 | 实施与验证 | 人日/风险 |
|---|---|---|---|
| 闸门合并后，classic/词法demo可不装transformers、onnxruntime；torch本来就不在现有requirements中 | `app/rerank_ce.py:25-26/42-55/75-80`支持惰性导入与回退。上轮隔离阻止三个模型包导入，输出available=False、英文[1.0,0.0]、纯中文[0.0]，未安装/卸载包 | 精简镜像断言transformers/onnxruntime缺席并完成API冒烟。保留原requirements作既有开发依赖；不能称其足以支撑全部能力，dense还需单独准备torch与模型资源（`app/embed.py:22-34`） | 0.5；单模块测试不等于全镜像验证；torch缺席无法区分新旧依赖集 |
| numpy、langgraph不能顺手删除 | `app/search.py:13`顶层import numpy；`app/agent.py:21`顶层import langgraph；`app/api.py:20`导入agent；httpx由模型/网络模块使用 | 精简集保留这三项，FastAPI/Uvicorn是Web入口。传递依赖由pip解析；发布前锁定完整依赖树 | 同上；“最小集”指当前入口的直接依赖，不承诺零传递依赖 |
| `/search`默认值与显式参数都必须受闸门控制 | `app/api.py:355`默认hybrid，`:399/401`可调用模型；`app/search.py:254-276`不捕获缺包 | lexical策略将默认改bm25；显式dense/hybrid在进入模型前503，文案“该检索模式在此镜像未启用，请用mode=bm25”；UI隐藏对应选项 | 同上；只拦显式mode会漏掉API默认hybrid |

实施片段（新增到`app/api.py`的配置/校验处）：

```python
SEARCH_POLICY = os.environ.get("ST_SEARCH_MODE", "hybrid")
DEFAULT_SEARCH_MODE = "bm25" if SEARCH_POLICY == "lexical" else "hybrid"

def ensure_search_mode_enabled(mode):
    if SEARCH_POLICY == "lexical" and mode in {"dense", "hybrid"}:
        raise HTTPException(503, "该检索模式在此镜像未启用，请用 mode=bm25")
```

把`app/api.py:355`替换为`mode: str = Query(DEFAULT_SEARCH_MODE, pattern="^(bm25|dense|hybrid)$")`，并在search函数首行调用`ensure_search_mode_enabled(mode)`。进程启动前确定策略，demo强制lexical；不在请求期间热改默认值。保留API取值bm25/dense/hybrid，`mode=lexical`返回422，环境值lexical映射bm25。新增tests/test_demo_search.py覆盖省略mode→200、mode=bm25→200、dense/hybrid→503且模型调用为0；与只读挂载冒烟一起作为镜像构建前置。

新增`requirements-demo.txt`（候选最小直接运行集，沿用现有requirements版本；不含pytest、模型包；必须经干净镜像解析及启动验证才冻结）：

```text
fastapi==0.104.1
uvicorn==0.24.0
langgraph==1.2.18
numpy==1.26.4
httpx==0.28.1
```

发布镜像内一条验证命令：`docker compose exec -T app python -c "import importlib.util; assert all(importlib.util.find_spec(n) is None for n in ('transformers','onnxruntime')); from app.rerank_ce import available,scores; assert not available(); assert scores('cancer research',['cancer research','quantum gravity'])==[1.0,0.0]; print('DEMO_LEXICAL_ONLY_OK')"`。torch从未列入requirements.txt，不以其缺席鉴别精简效果。CI须执行真实无key/无模型API冒烟，不用pip check代替。

补充静态证据：全量AST扫描`app/*.py`的第三方导入仅发现fastapi、httpx、langgraph、numpy、onnxruntime、torch、transformers，以及离线PDF抓取器的fitz（`app/fetch_pdfs.py:45`）；uvicorn由容器命令启动。fitz不加入演示集，PDF抓取在demo禁用。静态导入扫描与单模块隔离测试已完成；无精简环境安装、完整API导入或镜像启动测试结果。

UI顶部和README直接使用：“本地演示使用关键词/名称检索与词面重排，不包含语义向量模型或交叉编码器。近义表达、跨语言查询和‘库内是否有足够证据’的判别可能弱于完整模式；英文原名/论文术语通常更适合本演示。会话仅保存在当前进程，重启即清空。”词法打分提取英文/数字token，纯中文查询可能全0（`app/rerank_ce.py:58-68`）；不能套用完整模型的质量指标或任意降低拒答阈值。硬化期C还会去掉摘要，届时注明仅按标题/人物字段检索。

### 1.2 完整 Dockerfile

第 9 节先生成 `demo-release/demo.db`，该目录只容纳发布数据和清单。将以下内容保存为仓库根 `Dockerfile`：

```dockerfile
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1
WORKDIR /opt/researchscout
COPY requirements-demo.txt ./requirements-demo.txt
RUN python -m pip install --no-cache-dir -r requirements-demo.txt \
    && python -m pip check \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home app
COPY --chown=10001:10001 app ./app
COPY --chown=10001:10001 web ./web
COPY --chown=10001:10001 skills ./skills
COPY --chown=10001:10001 scripts/check_demo.py ./scripts/check_demo.py
COPY --chown=10001:10001 LICENSE NOTICE ./
COPY --chown=10001:10001 demo-release/demo.db ./data/snapshot/demo.db
COPY --chown=10001:10001 demo-release/manifest.json ./data/snapshot/manifest.json
ENV ST_CHAT_ENGINE=classic \
    ST_DB=data/snapshot/demo.db \
    ST_DEMO_MODE=1 \
    ST_READONLY=1 \
    ST_SEARCH_MODE=lexical \
    ST_NETWORK_ENABLED=0 \
    ST_WRITES_ENABLED=0
USER 10001:10001
EXPOSE 8020
HEALTHCHECK --interval=5s --timeout=3s --start-period=15s --retries=12 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8020/health', timeout=2).read()"
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8020", "--workers", "1", "--no-proxy-headers"]
```

单阶段安装第1.1b节的requirements-demo.txt，不使用pip install .，启动时不安装或迁移；以词法闸门及API默认值修正已合入为前提。requirements.txt仍是既有安装入口，但未列torch，不能直接称全功能依赖全集。发布前在干净构建中pip check、真实import与API冒烟，再锁定依赖树和镜像digest；目前未实测大小或拉取耗时。

### 1.3 完整 docker-compose.yml

发布 `v0.1.0` 时，GHCR 镜像标签对应 `0.1.0`。发布前以下 tag 尚不能视为存在。

```yaml
services:
  app:
    image: ghcr.io/justinsian/researchscout:0.1.0
    pull_policy: always
    ports:
      - "127.0.0.1:8020:8020"
    environment:
      ST_CHAT_ENGINE: classic
      ST_DB: data/snapshot/demo.db
      ST_DEMO_MODE: "1"
      ST_READONLY: "1"
      ST_SEARCH_MODE: lexical
      ST_NETWORK_ENABLED: "0"
      ST_WRITES_ENABLED: "0"
      ST_READ_AUTH: "0"
      ST_DOCS_ENABLED: "0"
      ST_CACHE_TTL: "300"
      ST_AUTO_EXPAND: "0"
      ST_RERANK_DIR: /opt/no-reranker
      ST_CHAT_BURST: "2"
      ST_CHAT_RPM: "6"
      ST_CHAT_INFLIGHT: "1"
      ST_CHAT_GLOBAL_INFLIGHT: "4"
      ST_TRUSTED_PROXIES: ""
      LLM_API_KEY: ""
      DEEPSEEK_API_KEY: ""
      ANYSEARCH_API_KEY: ""
      ST_OPENALEX_KEY: ""
      ST_API_KEY: ""
      ST_READ_KEY: ""
      ST_ADMIN_KEY: ""
    read_only: true
    cap_drop: [ALL]
    security_opt:
      - no-new-privileges:true
    pids_limit: 128
    mem_limit: 1g
    cpus: 2
    networks: [demo]
    restart: unless-stopped
networks:
  demo:
    internal: true
```

仅绑定本机回环地址，不部署官方在线demo。自行公开部署时需同网代理并移除app宿主端口映射，具体防护见第3节。internal网络限制容器出口；镜像拉取由Docker daemon完成。实际Docker/Desktop平台仍须跑启动与断网验证；不需要Redis、外部模型、管理员口令或常驻宿主数据卷。第1.1a的只读绑定卷专用于验收。单worker与进程内LRU/限流相匹配。

默认 compose 只拉已发布镜像，不含本地构建回退，因此空目录不需要 Dockerfile。贡献者在生成发布数据后执行 `docker build -t ghcr.io/justinsian/researchscout:0.1.0 .`，再执行 `docker compose up -d --pull never --wait --wait-timeout 120`；镜像只复制冒烟脚本，不将归档诊断脚本打包。

### 1.4 给陌生人的启动命令与发布冒烟

**验收断言必须有鉴别力：若对应改动未实施，断言必须失败；每个0/1开关同时验证合法启用路径和必然失败的反例。主动把关键输入改错时断言必须红，否则该断言不得作为发布依据。** 不以旧行为的状态码或UI路径代替API覆盖。以下脚本验证只读演示；非只读鉴权的正/反对照在第4节，不能在只读镜像要求管理POST成功。

**会写库的路由与需要管理鉴权的路由是两个不同集合，绝不能共用一个常量驱动策略。** 拦截全集15；admin子集12；故意公开聊天3。只读行为为12条503、3条不落库降级，后一类不挂admin但必须走_chat_gate与只读层；CI同时验证集合切分与实际依赖绑定。

**同一条不变量，检查手段必须能匹配违反者实际会写出的文本。** 直连守护看得见新增connect，看不见import后的间接连接；import文本守护覆盖显式app.snapshot/scripts.引用，不等于完整依赖图验证。派活时须连同“守护能否看见违反”一起写，涉及别名或动态导入时不能声称已被简单grep覆盖；守卫自身也须用真实反例验证，避免模块说明文字触发假红。

发布 tag 和公开 package 就绪后，在空目录执行（POSIX shell；Windows 用 PowerShell 的 `curl.exe` 执行首行）：

```sh
curl -fL --retry 2 -o docker-compose.yml https://raw.githubusercontent.com/JustinSian/ResearchScout/v0.1.0/docker-compose.yml
docker compose up -d --wait --wait-timeout 120
```

浏览器打开 `http://localhost:8020/ui/`。无需复制 `.env.example`，无需输入 key。随后一条验证命令：

```sh
docker compose exec -T app python scripts/check_demo.py
```

新增 `scripts/check_demo.py`，只用标准库，可粘贴：

```python
import argparse
import hashlib
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:8020"
parser = argparse.ArgumentParser()
parser.add_argument("--negative-control-empty-people", action="store_true")
args = parser.parse_args()
db = Path("data/snapshot/demo.db")
before = hashlib.sha256(db.read_bytes()).hexdigest()
manifest = json.loads(db.with_name("manifest.json").read_text(encoding="utf-8"))
assert before == manifest["sha256"]

def fetch(path, data=None):
    req = Request(BASE + path, data=data,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=30) as response:
        return response.read()

assert json.loads(fetch("/health"))["status"] == "ok"
assert fetch("/ui/")
seed_path = ("/people?limit=1&min_works=0" if args.negative_control_empty_people
             else "/experts?sort=cites&limit=1")
people = json.loads(fetch(seed_path))["items"]
assert people, f"{seed_path} returned no entries; empty-people negative control must fail"
search = json.loads(fetch("/people?" + urlencode({"q": people[0]["name"], "min_works": 0})))
assert any(item["pid"] == people[0]["pid"] for item in search["items"])
term = people[0]["name"]
default_search = json.loads(fetch("/search?" + urlencode({"q": term})))
assert default_search["mode"] == "bm25" and default_search["items"], "default /search must use bm25 and return results"
bm25_search = json.loads(fetch("/search?" + urlencode({"q": term, "mode": "bm25"})))
assert bm25_search["mode"] == "bm25" and bm25_search["items"]
query = urlencode({"q": "介绍一下" + people[0]["name"], "sid": "demo"})
answer = json.loads(fetch("/chat?" + query))
assert answer.get("engine") == "classic" and answer.get("answer")
events = fetch("/chat/stream?" + query).decode()
assert "event: done" in events
feedback = "/feedback?" + urlencode({"q": "read-only smoke", "rating": "up"})
try:
    fetch(feedback, b"")
except HTTPError as exc:
    rejection = json.loads(exc.read())
    assert exc.code == 503 and rejection["detail"]["code"] == "READ_ONLY"
else:
    raise AssertionError("formerly unguarded feedback route bypassed the read-only gate")
assert before == hashlib.sha256(db.read_bytes()).hexdigest()
assert not db.with_name("demo.db-wal").exists()
assert not db.with_name("demo.db-shm").exists()
assert not db.with_name("chat_ctx.db").exists()
assert not db.with_name("user_mem.db").exists()
print("DEMO_OK: UI, classic, SSE, write denial, unchanged database")
```

`/people`是搜索接口，空q返回空，不是列表接口（`app/search.py:139-144/165-167`）；脚本先用/experts浏览取人，再用姓名真正搜索。W1另列可选待办：若要支持空q列表，在app/api.py:200的people分支显式转top_experts并测分页；本轮不依赖、不实施该接口变更。

鉴别力反例命令：`docker compose exec -T app python scripts/check_demo.py --negative-control-empty-people`（需已按本文compose启动app服务；或等价地用`docker exec <容器名> python scripts/check_demo.py --negative-control-empty-people`，CI容器名为demo），故意换成空q搜索，必须非零退出且失败消息含`/people?limit=1&min_works=0 returned no entries; empty-people negative control must fail`；不能用启动失败、ImportError等无关异常冒充反例生效。CI先通过正例，再验证此特定失败；反例变绿也失败。若未来W1改变空q语义，改用保持为空的注入输入重建反例，不删除负控制要求。

两条/search断言均经urlopen要求HTTP 200，结果真实字段为items（`app/api.py:499-509`）；默认请求刻意不带mode。禁写断言改用原本无require_key的/feedback，合法q/rating应先被只读闸门503+READ_ONLY拦截；不再用/model/config的旧版“未配key即503”当证据。两次聊天使用burst=2，限流测试另开进程。首次拉取300秒计时留发布记录，本轮未实测。

## 2. .dockerignore 与镜像无密钥检查

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| 新增 `.dockerignore`；第 8 节加入镜像检查 | 下列完整内容；整个原始 data 目录不进入构建上下文，仅允许单独生成的发布数据目录 | 构建后执行下列标准库检查；CI 用唯一 canary 验证排除规则 | 0.3 | `.dockerignore` 只能控制上下文；误写 Dockerfile ENV/ARG 或 workflow 输出仍可能泄漏，因此也检查镜像内容和配置。 |

```dockerignore
.env
.env.*
**/.env
**/.env.*
data/
logs/
**/logs/
.git/
.venv/
venv/
**/__pycache__/
**/*.py[cod]
.pytest_cache/
.ruff_cache/
.coverage
htmlcov/
tests/
eval/
docs/internal/
*.db
**/*.db
**/*.db-wal
**/*.db-shm
*.pem
**/*.pem
*.key
**/*.key
!demo-release/demo.db
demo-release/*.json
!demo-release/manifest.json
```

例外只有生成的 `demo-release/demo.db`；不是对 `data/` 放开例外。其余私有配置不能靠“Git 没跟踪”推断不会进入镜像。镜像内部无 `.env`、明文模型配置、运行期凭据的一条检查命令：

```sh
docker compose exec -T app python -c "import os,pathlib; r=pathlib.Path('/opt/researchscout'); assert not list(r.rglob('.env*')); assert not list(r.rglob('model_config.json')); names=('LLM_API_KEY','DEEPSEEK_API_KEY','ANYSEARCH_API_KEY','ST_OPENALEX_KEY','ST_API_KEY','ST_ADMIN_KEY','ST_READ_KEY'); assert not any(os.environ.get(k) for k in names); print('NO_RUNTIME_SECRETS')"
```

这是结构与运行态检查，不是任意未知密钥的数学证明。新增 `tests/test_image_context.py`：在临时构建上下文创建 `.env`、`.env.local`、`data/model_config.json`、`logs/example.log`，每个放唯一的无真实权限 canary；构建并 `docker save`，解包遍历所有 layer 的文件内容及镜像配置，断言均无 canary，输出只给 PASS/FAIL。验证命令 `python -m pytest tests/test_image_context.py -q` 在 CI 容器构建环境执行；不得用真实 key 当搜索词。历史事实已核实无 `.env` 入库，本节不虚构已发生泄漏。

## 3. 自行公开部署时的限流与可信代理

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| `app/api.py:96-118/985/994/1015`；新增 `app/rate_limit.py`、`tests/test_demo_rate.py` | 对三个聊天入口统一计数，替换无界字典与 `_RATE.clear()`；在响应启动前检查 SSE | `python -m pytest tests/test_demo_rate.py -q`；用可控时钟，不依赖真实 sleep | 1.0 | SSE 如果在生成器内才限流，HTTP 200 已发出，客户端看不到429；连接数未释放会逐渐拒绝全部请求。 |

| 默认配置 | 值 | 规则 |
|---|---|---|
| 单来源突发/补充 | burst=2，6 次/分钟 | 比现状10/30更严；GET/POST `/chat` 与 GET `/chat/stream` 共用一桶，欢迎页不消耗桶。 |
| 并发在途 | 单来源1，总计4 | 新增 `ST_CHAT_INFLIGHT`、`ST_CHAT_GLOBAL_INFLIGHT`；SSE直至完成、异常、断连后才释放。 |
| 请求/响应边界 | 查询最多500字符；单请求30秒 | 超长422，超额429带 `Retry-After`；查询参数上限也覆盖流式入口。 |
| 来源条目上限 | 4096，空闲10分钟淘汰 | 只回收空闲项；满且无可淘汰项时新来源429，不清空已有配额。 |

源码当前两个普通聊天入口调用 `_chat_gate`，流式入口漏掉（已核实 `app/api.py:985/994/1015`）。统一中间件后删除旧入口的重复扣量，不能一次请求扣两次。

可信来源策略：默认完全忽略 `X-Forwarded-For`。公开演示代理加入同一个隔离网络，app 不向宿主发布端口；仅把该代理的实际地址/CIDR写入新增 `ST_TRUSTED_PROXIES`，不信任全部私网或 `*`。代理覆盖客户端传来的 XFF，并只写实际远端。app从 socket peer 开始，由右向左剥离受信代理，首个非受信地址才是来源；无效地址直接拒绝，限制链长。Uvicorn 保持 `--no-proxy-headers`，避免中间件拿到已经被无条件改写的 peer。IPv4映射IPv6先归一化。

测试必须断言：同来源第3次请求429；先GET再SSE共用额度；伪造XFF无法换桶；可信代理后的两个不同来源不共桶；填满条目不重置既有额度；SSE断连能释放在途；超过全局4条同时拒绝。此处只支持单worker演示，多副本时必须改成共享原子计数后再开放，不能机械加worker。

## 4. 读写 key 分离与默认禁写

W2a 有意不提供 admin 写 UI：这是减少 CLI 与浏览器双路径实现、测试成本的产品取舍，UI 缺少管理按钮不代表服务端 API 不存在。若恢复，admin key 只允许保存在会话内存，刷新/退出即清空，绝不落盘（含 localStorage/sessionStorage），并补浏览器管理写请求的独立边界测试；不能借恢复 UI 再引入旧共享持久化 key。

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| `app/api.py:43/83-94/121-126`；`web/index.html:421-437`；新增 `tests/test_demo_auth.py` | 公开读、demo禁写；自建可写模式单独启用admin key；前端移除写key存储与统一注入 | `python -m pytest tests/test_demo_auth.py -q`；无key的容器冒烟仍通过 | 0.8 | 只拦POST会漏掉GET聊天的内部写入；必须与第1节的只读/LRU分支一起落地。 |

默认ST_WRITES_ENABLED=0。**ST_READONLY=1时所有写接口先返回503，即使有admin key也一样**；demo强制只读。非只读但未启用写入时403；只有显式ST_WRITES_ENABLED=1且配置非空管理密钥才启用管理写接口。管理密钥优先取ST_ADMIN_KEY，未设或空值时回退ST_API_KEY；两者都有值时只接受ST_ADMIN_KEY。可选ST_READ_AUTH=1时读key只允许读。ST_API_KEY只作旧admin兼容别名，不作为读key下发，逐步移除。

可粘贴的管理依赖核心（app/api.py）：**只绑定ADMIN_WRITE_ROUTES的12个非聊天入口**；这些路由原有的`Depends(require_key)`由`Depends(require_admin)`**替换，不是叠加**（含路由级与嵌套依赖中的旧校验）；task/feedback原本无旧依赖，直接新增require_admin。PUBLIC_CHAT_ROUTES的三个聊天入口不挂require_admin，走_chat_gate+只读层。绝不能按WRITE_ROUTE_INVENTORY全集绑定鉴权。

```python
def require_admin(x_api_key: str | None = Header(default=None)):
    import hmac
    demo = os.environ.get("ST_DEMO_MODE") == "1"
    writable = os.environ.get("ST_WRITES_ENABLED", "0") == "1"
    expected = os.environ.get("ST_ADMIN_KEY") or os.environ.get("ST_API_KEY", "")
    if demo or os.environ.get("ST_READONLY") == "1":
        raise HTTPException(503, {"code": "READ_ONLY", "message": "read-only mode"})
    if not writable:
        raise HTTPException(403, "write operations are disabled")
    if not expected:
        raise HTTPException(503, "admin authentication is not configured")
    if not hmac.compare_digest(x_api_key or "", expected):
        raise HTTPException(403, "invalid credentials")
```

浏览器不保存admin key；公开demo不需要任何key。管理操作由单独的本地CLI或管理页面完成，不复用演示页面的localStorage。测试覆盖读key不能写、无key禁写、demo有admin仍禁写、正常只读请求200，且日志不记录请求凭据。

#### 升级兼容说明：管理鉴权状态码（追加⑤）

选择保留403：**管理写接口缺失或错误token由HTTP 401改为HTTP 403，这是对外行为变化（breaking change）**；原行为证据为`app/api.py:125-126`，新行为见上方require_admin与下方矩阵。客户端若按401弹出重新输入密钥或执行重试，须同步处理403；不要自动无限重试。`ST_API_KEY`回退兼容只保留配置读取，不保留旧401状态码。服务端未配置管理密钥仍503，只读优先503+READ_ONLY，保持各自含义。

`curl -f`对401与403都会以退出码22失败，其退出码本身不变；需要区分状态的脚本应另外读取`curl -sS -o /dev/null -w '%{http_code}' <管理接口URL>`，并更新401分支。升级验收沿用`python -m pytest tests/test_demo_auth.py -q`：旧key兼容、新key优先、无/错token精确断言403（不能接受401或仅断言任意4xx），且保存stub调用0次。

#### 鉴权与禁写的正反对照（追加L2-5）

新增到tests/test_demo_auth.py；**每种配置在独立进程导入app**，fixture使用临时版本化库，stub模型配置持久化/子代理并记录调用次数，不写真实数据、不调用模型。随机测试token仅在测试内生成，不输出。统一验证命令`python -m pytest tests/test_demo_auth.py -q`。

| 模式/请求 | 必须断言 | 对应改动未做时为什么会红 |
|---|---|---|
| 非demo、ST_READONLY=0、ST_WRITES_ENABLED=1，仅设置ST_ADMIN_KEY而清空旧ST_API_KEY；合法POST /model/config携带该token | HTTP200，ok=true，配置保存stub恰好调用1次 | 旧require_key只认ST_API_KEY，即使带新admin token仍503；证明新鉴权确实接通 |
| 同上可写模式，删除ST_ADMIN_KEY、仅设置ST_API_KEY，合法POST /model/config携带旧token；另复测ST_ADMIN_KEY为空字符串 | 两种情形均HTTP200且ok=true，保存stub各调用1次；无token/错误token为403且不调用保存 | 若兼容回退未实现，旧token正例503；仅文字承诺兼容无法通过 |
| 同上可写模式，ST_ADMIN_KEY与ST_API_KEY均非空且值不同 | 新token为200且保存1次；旧token为403且保存0次 | 若错误地同时接受两把key，旧token反例变绿；若叠加旧require_key，新token正例失败 |
| 同一可写模式、相同合法请求、不带token或带错误token | 403，保存stub调用0次；503只用于未配置admin的另一个反例 | 若新admin依赖未绑定或未校验，将200并触发保存；与上一条配对，不能只测试拒绝 |
| ST_READONLY=1，POST /feedback?q=read-only-smoke&rating=up，无token | 503且detail.code=READ_ONLY；INSERT/子代理stub调用0次 | 旧feedback没有鉴权，可能200或因ro库500，均不满足新闸门503及标记 |
| 同一只读模式，带已配置admin token重试feedback | 仍503+READ_ONLY，底层写stub调用0次 | 鉴权成功不能覆盖只读总闸门，否则该反例暴露越权写入 |

验收不再把ST_API_KEY为空时/model/config固有503当新能力证据（`app/api.py:123-124`）。只读模式不要求任何管理写操作成功；“有admin成功”的正例严格在非只读临时环境完成。上方require_admin与测试统一为：错误/缺失请求token返回403，服务端未配admin返回503，只读返回503+READ_ONLY。

## 5. 备份、恢复与适合开源自建的恢复目标

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| 新增 `scripts/backup_sqlite.py`、`scripts/restore_sqlite.py`；新增 `tests/test_backup_restore.py` | 以下标准库脚本；只读演示无运行态数据，重拉同digest即可；启用写入的自建实例每日备份并在升级前再备份 | `python -m pytest tests/test_backup_restore.py -q`，测试仅操作临时三库并比较行数与完整性 | 0.7 | 在线依次备份三库不构成跨库一致快照；脚本要求进程全部停写，并由CI验证。 |

默认目标（明确是运维目标，不是测量结论）：只读演示无新增数据损失，恢复目标≤10分钟；普通自建可写实例RPO≤24小时，恢复演练目标≤30分钟（同机、备份可访问、三个库总量≤1GB的测试条件）。升级前快照用于尽量回到升级前状态。磁盘损坏需要另一块盘或远端备份；不把同盘备份当灾难恢复。

`scripts/backup_sqlite.py`：

```python
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--db-dir", required=True)
p.add_argument("--out", required=True)
p.add_argument("--stopped", action="store_true", required=True)
a = p.parse_args()
src, out = Path(a.db_dir).resolve(), Path(a.out).resolve()
assert src != out and src not in out.parents, "backup must be outside data directory"
out.mkdir(parents=True, exist_ok=False)
manifest = {}
for name in ("scholar.db", "chat_ctx.db", "user_mem.db"):
    file = src / name
    if not file.exists():
        continue
    with sqlite3.connect(file.as_uri() + "?mode=ro", uri=True) as source:
        with sqlite3.connect(out / name) as dest:
            source.backup(dest)
            assert dest.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    manifest[name] = hashlib.sha256((out / name).read_bytes()).hexdigest()
assert manifest, "no database found"
(out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
print("BACKUP_OK")
```

`scripts/restore_sqlite.py`：

```python
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--from-dir", required=True)
p.add_argument("--to", required=True)
a = p.parse_args()
src, target = Path(a.from_dir).resolve(), Path(a.to).resolve()
assert not target.exists(), "restore to a new directory; do not overwrite live data"
manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
allowed = {"scholar.db", "chat_ctx.db", "user_mem.db"}
assert manifest and set(manifest) <= allowed
for name, expected in manifest.items():
    file = src / name
    assert hashlib.sha256(file.read_bytes()).hexdigest() == expected
    with sqlite3.connect(file.as_uri() + "?mode=ro", uri=True) as con:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
target.mkdir(parents=True)
for name in manifest:
    with sqlite3.connect((src / name).as_uri() + "?mode=ro", uri=True) as source:
        with sqlite3.connect(target / name) as dest:
            source.backup(dest)
            assert dest.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
print("RESTORE_OK")
```

使用方式：先停止所有进程/后台任务，再在仓库Python环境执行 `python scripts/backup_sqlite.py --db-dir data --out ../backup-2026-11-29 --stopped`；恢复到新目录执行 `python scripts/restore_sqlite.py --from-dir ../backup-2026-11-29 --to ../restore-check`。`--stopped` 是操作者声明，不是自动锁；独立写进程不能继续运行。保留每日7份及升级前2份，另存远端；不备份模型密钥JSON，后续改为只存非敏感配置。若主库另命名，脚本文件清单须显式配置，不能静默遗漏。

证据：三库路径为 `app/config.py:30`、`app/context.py:21`、`app/user_memory.py:26`；WAL见 `app/schema.sql:7`。使用SQLite backup API，禁止直接复制正在写入的db文件。只读演示无需为了备份引入定时服务。

## 6. Schema版本与回滚：启动不改库

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| `app/db.py:16/33/53`、`app/context.py:24/56`、`app/user_memory.py:62/83`；新增 `scripts/migrate.py` 与 `tests/test_schema_version.py` | 每库 `PRAGMA user_version`；显式初始化/up/down；发布demo在构建期升级，普通连接只校验 | `python -m pytest tests/test_schema_version.py -q`，覆盖三库、缺失库、旧版/新版、只读打开、down后完整性 | 1.5 | 仅改主库会留下记忆库自动建表；旧演示库没有版本必须在发布前生成新副本。 |

版本检查核心（由第1节调用；普通可写连接也执行）：

```python
def ensure_version(conn, expected):
    actual = conn.execute("PRAGMA user_version").fetchone()[0]
    if actual != expected:
        conn.close()
        raise RuntimeError(f"schema version {actual}, expected {expected}; run explicit migration")
```

新CLI统一语法：`python scripts/migrate.py up --db PATH --component core --to 1`；component分别为core/context/memory；down使用同样参数。`--db`必须存在，只有显式 `init` 可创建库。迁移注册表版本0→1纳入现有 `app/db.py:53` 的加列逻辑和 `app/schema.sql`、对应辅助库DDL；每个迁移检查前置版本，在显式命令中写版本号。FTS/WAL变更若不能放一个事务，应先在副本完成并校验，再停写替换；禁止把 `executescript` 的隐式提交当成整次迁移原子性。

版本1→0的down只撤回版本登记，保留兼容的新增列，明确这是“兼容结构降级”；仅当已验证旧版本能读取该结构时允许执行，否则拒绝并恢复快照。后续破坏性迁移必须有具体逆向脚本或拒绝down并要求恢复快照，不能承诺空down可还原删掉的数据。版本不匹配一律报错退出，不以“打开即升级”修复；也不通过只读降级悄悄掩盖不匹配。

回滚步骤固定为：停写所有进程→恢复第5节快照到新目录→切到与快照版本匹配的旧镜像digest→重启并跑冒烟。镜像单独回退只适用于schema不变。demo的恢复为重拉已验证的旧digest，镜像里数据与代码一起回退，不复用旧版本之外的数据库卷。

## 7. 模型端点SSRF白名单

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| `app/model_config.py:38/117`、`app/llm.py:79`及所有HTTP客户端创建处；新增 `app/egress.py`、`tests/test_egress.py` | demo完全禁止外部请求；非demo严格端点白名单、实际连接IP校验、重定向关闭 | `python -m pytest tests/test_egress.py -q`，模拟DNS及transport，不探测真实内部服务 | 1.0 | 只验证保存配置不覆盖环境变量；只验DNS一次不能阻止DNS重绑定。 |

可粘贴的配置校验核心（默认精确域名列表；可由管理员环境显式修改）：

```python
from urllib.parse import urlsplit
import ipaddress
import socket

def validate_base_url(value, allowed_hosts):
    u = urlsplit(value)
    if u.scheme != "https" or u.username or u.password or u.query or u.fragment:
        raise ValueError("https provider URL required")
    host = (u.hostname or "").encode("idna").decode("ascii").lower()
    if host not in allowed_hosts or u.port not in (None, 443):
        raise ValueError("provider not allowlisted")
    for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        addr = ipaddress.ip_address(item[4][0])
        addr = getattr(addr, "ipv4_mapped", None) or addr
        if not addr.is_global:
            raise ValueError("provider resolved to a non-global address")
    return value.rstrip("/")
```

例如新增 `ST_MODEL_ALLOWED_HOSTS=api.openai.com,api.deepseek.com`，精确匹配而非字符串后缀匹配；拒绝userinfo、混淆端口、保留/回环/link-local/ULA/IPv4映射地址。上面只是配置入口片段：**发请求时还要用受控transport固定本次已校验的IP并保留原始TLS SNI/Host，或经固定出口代理逐次解析并拒绝非公网IP**。禁止“检查一次然后普通httpx自行重新解析”的实现。`follow_redirects=False` 是httpx默认值，显式保持并测试，不能把它当成额外修复成果；`trust_env=False` 防止意外继承代理。

同一校验覆盖环境变量、旧配置加载、`/model/config`与`/model/test`；只读demo这些路由直接503。非demo允许本地模型须采用独立明确的私有部署配置，不能为公开访问实例放开私网白名单。检查失败输出原因类别，不输出凭据、完整请求头或输入查询。

## 8. 社区文件、真实依赖CI与GHCR发布

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| 新增下列社区文件；修改 `.github/workflows/ci.yml:19/27`；新增 `.github/workflows/release.yml` | 完整依赖安装 + pip check + 实际import + demo构建/无key冒烟/镜像检查；下列GHCR片段 | 在GitHub tag流水线看检查全绿；退出登录后 `docker pull ghcr.io/justinsian/researchscout:0.1.0` | 1.2 | 仅compileall不能暴露运行期ImportError；package首次创建可能默认为私有；未经测试的多架构不能贴支持标识。 |

社区文件可粘贴的最小正文：

| 文件 | 内容 |
|---|---|
| `SECURITY.md` | “请勿在公开Issue提交可复用漏洞、凭据或个人数据。请使用本仓库Security → Advisories → Report a vulnerability私密报告；提交版本、影响、最小复现、预期/实际行为，所有凭据先替换。维护者目标7天内确认收到并协商披露时间；未启用私密报告前不得发布该入口承诺。”维护者在GitHub设置启用Private vulnerability reporting后验证。 |
| `CONTRIBUTING.md` | “从Issue讨论开始；使用Python 3.11，python -m pip install -r requirements.txt，python -m pytest -q。演示修改先运行scripts/build_demo.py再构建镜像；测试只使用临时库。不要提交.env、运行态数据、原始查询或未确认再分发权限的摘要。PR说明改动、验证命令、兼容性及NOTICE影响。” |
| `.github/ISSUE_TEMPLATE/bug_report.md` | 下列模板；功能请求另建同结构模板，字段为目标、现有行为、最小方案。 |
| `.github/PULL_REQUEST_TEMPLATE.md` | “问题/行为变化：\n验证命令与结果：\n兼容性：\n数据与NOTICE变化：\n确认未包含凭据或运行态数据库：[ ]” |
| `CHANGELOG.md` | “# Changelog\n## [Unreleased]\n## [0.1.0] - 发布日期\nAdded：只读classic演示与GHCR镜像。Security：默认禁写、统一聊天限流与端点白名单。Data：演示ORCID/摘要处理见NOTICE。Migration：显式schema版本；旧库须先备份。”发布日期在tag前填实际值，不伪造已发布。 |

`.github/ISSUE_TEMPLATE/bug_report.md`：

```markdown
---
name: Bug report
about: 可复现的运行问题；安全漏洞请使用私密报告
title: ""
labels: bug
---
版本/tag、系统与CPU架构：
Docker与Compose版本：
执行命令：
预期结果 / 实际结果：
脱敏日志（不要包含key、原始私人查询或数据库）：
能否在默认只读demo复现：
```

CI安装行改为 `python -m pip install -r requirements.txt`，随后 `python -m pip check`、`python -c "import app.api, numpy, langgraph, httpx"`；导入时指向临时数据目录，demo标志使其不建库。常规pytest使用临时库，避免自动迁移原始演示库。容器检查以第1节完整镜像为准，额外断言基础SQLite带FTS5、非root、断外网仍能完成classic与SSE。

`.github/workflows/release.yml`（假设本节及第1/2/9节脚本已实现）：

```yaml
name: Release demo image
on:
  push:
    tags: ["v[0-9]*"]
permissions:
  contents: read
  packages: write
jobs:
  image:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: python -m pip install -r requirements.txt
      - run: python -m pip check
      - run: python -m pytest -q
      - name: Required route policy and search gates
        run: |
          test "$(git grep -n 'Depends(require_key)' -- app/ | wc -l)" -eq 0
          test "$(git grep -n 'sqlite3.connect' -- app/ | grep -v 'app/dbconn.py' | grep -v 'app/snapshot.py' | wc -l)" -eq 0
          # Exclude the offline script itself: its usage docstring names app.snapshot twice.
          test "$(git grep -n 'app\.snapshot\|scripts\.' -- 'app/*.py' | grep -v '^app/snapshot.py:' | wc -l)" -eq 0
          python -m pytest tests/test_route_inventory.py tests/test_demo_search.py tests/test_demo_auth.py tests/test_demo_readonly.py tests/test_demo_rate.py -q
      - run: python scripts/build_demo.py --phase A --i-know-orcid
      - name: Verify container before publishing
        run: |
          docker build -t researchscout:release-test .
          docker run --rm --read-only --network none --entrypoint python researchscout:release-test -c "import app.api, numpy, langgraph, httpx"
          python -B scripts/check_readonly_mount.py --image researchscout:release-test
          docker network create --internal demo-test
          docker run -d --name demo --network demo-test --read-only --cap-drop ALL --security-opt no-new-privileges:true researchscout:release-test
          for i in $(seq 1 60); do
            if docker exec demo python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8020/health', timeout=1)"; then break; fi
            sleep 2
          done
          docker exec demo python scripts/check_demo.py
          if docker exec demo python scripts/check_demo.py --negative-control-empty-people > "$RUNNER_TEMP/empty-people-control.log" 2>&1; then
            echo "Negative control unexpectedly passed; smoke assertion is ineffective"
            exit 1
          fi
          python -c "import os,pathlib; s=(pathlib.Path(os.environ['RUNNER_TEMP'])/'empty-people-control.log').read_text(); assert '/people?limit=1&min_works=0 returned no entries; empty-people negative control must fail' in s, 'negative control failed for an unrelated reason'"
          python -m pytest tests/test_image_context.py -q
      - name: Resolve lowercase registry name
        id: registry
        shell: bash
        run: |
          echo "image=ghcr.io/${GITHUB_REPOSITORY,,}" >> "$GITHUB_OUTPUT"
          echo "version=${GITHUB_REF_NAME#v}" >> "$GITHUB_OUTPUT"
      - uses: docker/login-action@v3
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}
      - uses: docker/setup-buildx-action@v3
      - uses: docker/build-push-action@v6
        with:
          context: .
          platforms: linux/amd64
          push: true
          tags: |
            ${{ steps.registry.outputs.image }}:${{ steps.registry.outputs.version }}
            ${{ steps.registry.outputs.image }}:sha-${{ github.sha }}
          provenance: mode=max
          sbom: true
      - name: Verify anonymous public pull
        shell: bash
        env:
          IMAGE: ${{ steps.registry.outputs.image }}
          VERSION: ${{ steps.registry.outputs.version }}
        run: |
          docker logout ghcr.io
          mkdir -p "$RUNNER_TEMP/anonymous-docker"
          DOCKER_CONFIG="$RUNNER_TEMP/anonymous-docker" docker pull "$IMAGE:$VERSION"
```

登录仅用平台短期 `GITHUB_TOKEN`，不是产品启动所需API key。首次发布需维护者把GHCR包设为公开并关联仓库，匿名pull检查不通过就不发启动公告。发布workflow中actions在正式使用前固定审核后的commit SHA；镜像用digest回滚，版本tag不覆盖。

上例只发布实测的linux/amd64。Apple Silicon等架构须先验证对应依赖轮子、构建并跑相同容器检查，才增加linux/arm64 manifest；否则README写清x86_64要求，不能声称覆盖所有干净机器。公开指引还需在Windows Docker Desktop和Linux各记录首次下载到可用的耗时，超过300秒就减镜像/依赖或撤回5分钟承诺。用户端不运行pytest、不安装依赖。

## 9. NOTICE、演示子集来源与可复现构建

| 改哪里 | 加什么 | 怎么验证 | 人日 | 风险 |
|---|---|---|---|---|
| 新增NOTICE、scripts/build_demo.py；调整数据发布流程 | 首发A补NOTICE且保留原始58 ORCID/40摘要；硬化期C同次构建完成脱敏、schema预迁移及版本校验，产出60/0/0 | 首发`python scripts/build_demo.py --phase A --i-know-orcid`；硬化`--phase C`，分别验60/58/40和60/0/0 | 1.0（含C的schema准备，不另计漂移修复） | 默认C；A必须显式确认保留ORCID，不能误称脱敏完成 |

原始事实：`data/snapshot/demo.db`已跟踪；60人、58条非空ORCID、40条摘要。证据为团队已执行的 `git ls-files data/snapshot/demo.db` 和只读计数结果，本轮不重新打开数据库。结构位置：`app/schema.sql:10-24`人物字段、`:35-44`论文摘要、`:97-107`全文索引。

| 方案 | 取舍 | 本次选择 |
|---|---|---|
| A：NOTICE先发 | 保留原始ORCID/摘要，明确来源、数量及待确认边界；不能称已脱敏 | **首发已定口径**，命令必须带--phase A --i-know-orcid。NOTICE随源码/镜像发布；CC0不扩展到摘要全文。 |
| B：仅手动脱敏副本 | 去ORCID与摘要，但手动过程不易复核 | 不单独作为长期流程。 |
| C：脱敏并由构建脚本生成 | 保留60人基本关系、移除ORCID/摘要，可复核，不让首次启动现场采集 | **硬化期目标**，用--phase C生成；姓名/机构仍是真实人物公开资料。 |

`NOTICE`最小正文可粘贴：

```text
ResearchScout code is licensed under MIT; see LICENSE.

Data source: OpenAlex public metadata, https://openalex.org/ .
OpenAlex describes its metadata release as CC0. This statement does not
automatically determine rights in every upstream text field.

The tracked source demo, data/snapshot/demo.db, contains a 60-person subset;
the inspected source has 58 non-empty ORCID fields and 40 non-empty abstracts.
It is not a complete or authoritative directory. Names and institutions are
public person-related information, not anonymized data.

Initial release (phase A): NOTICE is published first. The demo retains the
58 ORCID fields and 40 abstracts described above; it is not yet de-identified.
There is no official hosted demo service.

Hardening target (phase C, not completed by this notice): scripts/build_demo.py
will generate a separate copy, remove ORCID values, clear abstract text, rebuild
title-only work search indexes, and remove runtime records. Phase A must never
be presented as having already achieved phase C. manifest.json records hashes,
record counts, recipe version and the source path. Prior Git clones may retain
the original subset; removing fields in a new image does not recall old copies.
The dossier_work table contains publication metadata (title, venue, DOI and
related identifiers/counts), not abstracts; retaining those rows does not mean
the abstract text is retained. Phase C also clears work_text.text, chunks.text
and dossier.metrics_json, and removes/rebuilds text-bearing search indexes.

Abstract redistribution boundary: [需确认]. The source description identifies
the abstracts as reconstructed from Crossref inverted-index data, obtained via
the metadata collection path. Upstream rights and redistribution conditions
need separate confirmation; OpenAlex CC0 metadata
status alone is not a conclusion about abstract text. Initial phase A retains
the inspected text with this unresolved boundary disclosed. Phase C is planned
to exclude it; no rights clearance is implied by either phase.

This source/rights description is not a finding that publication is unlawful.
Corrections or data concerns can be raised through the repository maintainers;
do not post additional personal data in a public issue.
```

生成脚本在后续实施时新增：**默认C**；首发按已定A执行`--phase A --i-know-orcid`，缺少确认参数在创建目录/复制数据前报错退出。A保留ORCID/摘要，C清除；两者只读原库、只改demo-release副本，显式补schema，不在应用启动时迁移。默认C是防误发布保护，不改变首发A的决定。

#### 数据实现清单：57表覆盖与C阶段清理（L3-1 / L3-2）

团队只读核验当前57张表，旧白名单覆盖30、遗漏27；新增三组全部纳入下面代码，未知表仍中止但输出分组清单及处置建议：

| 分组 | 本轮补齐的表与已核实计数 | 实际处置 |
|---|---|---|
| 领域/派生14 | dossier(60)、dossier_work(19355)、dossier_change、work_refs(1806)、work_cluster(1200)、work_rank(1200)、venues(419)、person_impact(60)、orgs(11)、person_org(11)、person_alias、person_community、work_text(0)、work_fulltext(0) | 保留已审核元数据；dossier_change历史清空；C显式清work_text.text/chars与dossier.metrics_json。dossier_work仅title/venue/doi等元数据、不含摘要（`app/build_dossiers.py:41-51`） |
| 运行期/可重建6 | chat_ctx、vectors、spans、steps、name_zh_log、chunks | A/C均清空；C在删除chunks前显式置空text，确保清理动作可审计 |
| FTS相关7 | chunks_fts及其_config/_content/_data/_docsize/_idx五张影子表、chunks_vec_meta | 只通过虚拟表DELETE清理文本，不直接修改影子表；清chunks_vec_meta。C保留works_fts先DELETE再按标题重建，覆盖其1200行旧摘要影子内容 |

C的**必做实现**：people.orcid=NULL、people.evidence={}、works.abstract=''、work_text.text=''且chars=0、chunks.text=''且chars=0、dossier.metrics_json={}；删除运行记录及dossier_change，清chunks_fts、chunks_vec_meta；works_fts只按标题重建。不能因今天work_text/chunks/work_fulltext为空就省略这些动作。metrics_json清空会降低画像指标展示，UI须说明该硬化副本不提供未审核派生详情；work_fulltext仅URL/来源元数据（`app/fetch_fulltext_urls.py:22-29`），不伪造其text列。

`scripts/build_demo.py`拟实施完整内容：

```python
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import argparse
parser = argparse.ArgumentParser()
parser.add_argument("--phase", choices=("A", "C"), default="C")
parser.add_argument("--i-know-orcid", action="store_true")
args = parser.parse_args()
phase = args.phase
if phase == "A" and not args.i_know_orcid:
    parser.error("phase A retains 58 real ORCID fields and 40 abstracts; add --i-know-orcid after reviewing NOTICE")
source = Path("data/snapshot/demo.db").resolve()
folder = Path("demo-release")
folder.mkdir(exist_ok=True)
target = folder / "demo.db"
assert not target.exists(), "use a fresh demo-release directory"
source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as src:
    with sqlite3.connect(target) as dst:
        src.backup(dst)
subprocess.run([sys.executable, "scripts/migrate.py", "up", "--db", str(target),
                "--component", "core", "--to", "1"], check=True)
with sqlite3.connect(target) as con:
    con.execute("PRAGMA secure_delete=ON")
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    fts_names = ("people_fts", "people_fts_exp", "works_fts", "chunks_fts")
    domain = {"people", "institutions", "works", "work_authors", "edges",
              "dossier", "dossier_work", "dossier_change", "work_refs", "work_cluster",
              "work_rank", "venues", "person_impact", "orgs", "person_org",
              "person_alias", "person_community", "work_text", "work_fulltext"}
    runtime = {"meta", "candidates", "review_queue", "answer_feedback", "kv", "audit",
               "tasks", "vfs", "search_episode", "chat_ctx", "vectors", "spans", "steps",
               "name_zh_log", "chunks"}
    shadows = {name + suffix for name in fts_names
               for suffix in ("_data", "_idx", "_content", "_docsize", "_config")}
    fts = set(fts_names) | shadows | {"chunks_vec_meta"}
    system = {"sqlite_sequence", "sqlite_stat1", "sqlite_stat4"}
    reviewed = domain | runtime | fts | system
    report = {"domain_or_derived": sorted(tables & domain),
              "runtime_or_rebuildable": sorted(tables & runtime),
              "fts_and_shadow": sorted(tables & fts),
              "sqlite_system": sorted(tables & system),
              "unreviewed": sorted(tables - reviewed)}
    print("TABLE_REVIEW:", json.dumps(report, ensure_ascii=False))
    if report["unreviewed"]:
        raise SystemExit("Unreviewed tables listed above. Classify domain/derived fields for retention or scrubbing; "
                         "clear runtime/rebuildable data; clean FTS via its virtual table. "
                         "Review columns before extending the corresponding allowlist; do not bypass this gate.")
    if phase == "C":
        con.execute("UPDATE people SET orcid=NULL, evidence='{}'")
        con.execute("UPDATE works SET abstract=''")
        for table, column, value in (("work_text", "text", ""),
                                     ("chunks", "text", ""),
                                     ("dossier", "metrics_json", "{}")):
            if table in tables:
                columns = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
                if column not in columns:
                    raise SystemExit(f"Expected scrub column missing: {table}.{column}; review schema")
                con.execute(f'UPDATE "{table}" SET "{column}"=?', (value,))
                if table in {"work_text", "chunks"} and "chars" in columns:
                    con.execute(f'UPDATE "{table}" SET chars=0')
    for table in runtime | {"dossier_change", "chunks_vec_meta"}:
        if table in tables:
            con.execute('DELETE FROM "' + table + '"')
    if "chunks_fts" in tables:
        con.execute("DELETE FROM chunks_fts")
    if phase == "C":
        con.execute("DELETE FROM works_fts")
        con.execute("INSERT INTO works_fts(rowid,title,abstract) SELECT wid,title,'' FROM works")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("VACUUM")
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    people = con.execute("SELECT count(*) FROM people").fetchone()[0]
    orcids = con.execute("SELECT count(*) FROM people WHERE coalesce(orcid,'')<>''").fetchone()[0]
    abstracts = con.execute("SELECT count(*) FROM works WHERE coalesce(abstract,'')<>''").fetchone()[0]
    expected = (60, 58, 40) if phase == "A" else (60, 0, 0)
    assert (people, orcids, abstracts) == expected
manifest = {"recipe_version": 1, "schema_version": 1, "phase": phase,
            "source": "data/snapshot/demo.db", "source_sha256": source_hash,
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "people": people, "nonempty_orcid": orcids, "nonempty_abstract": abstracts}
(folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
assert source_hash == hashlib.sha256(source.read_bytes()).hexdigest()
print("RELEASE_DATA_OK:", phase, people, orcids, abstracts)
```

新增tests/test_release_data.py：先验证当前57表全部分类，再用非空work_text/chunks/dossier.metrics_json及旧FTS摘要的临时数据检验C清理，不能只用今天0行空表过关；断言work_text.text为空、chunks及chunks_fts为空、metrics_json为{}、works_fts_content无旧摘要。A断言60/58/40；C断言60/0/0且无运行记录。未知表/缺少预期清理列须报清楚名称与审核建议。命令`python -m pytest tests/test_release_data.py -q`，仅用临时库。数据集变化更新recipe、NOTICE与测试，不静默截断；A/C不得共用输出目录覆盖已验证产物。

发布总闸门：待实施代码通过后，维护者在无项目缓存机器上计时完成第1.4节；确认无key、只读、UI与classic/SSE有结果，NOTICE准确标注A/C。首发不要求C已完成，不部署官方在线demo。前三个阻塞风险仍为：①只读副作用或schema准备；②精简依赖兼容性、模型检索遗漏与拉取耗时；③GHCR可拉取性。第③项留W4发布演练，本轮未追加调整。
