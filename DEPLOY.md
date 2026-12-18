# 部署说明

## 本地离线试用

```bash
python -m pip install -r requirements-prod.txt
python scripts/demo.py
```

打开 [http://127.0.0.1:8020](http://127.0.0.1:8020)。该命令忽略 .env，清理子进程内继承的模型、网络检索与应用配置，强制 classic 引擎。端口被占用时加 `--port 8021`。用 Ctrl+C 停止自己启动的实例。

`ST_DB=data/snapshot/demo.db` 指向仓库标准演示快照时，每个进程建立临时工作副本，按实际署名重算边和篇数。会话、长期记忆、用量等由启动脚本分开存放在 `state/local-demo/`。本地浏览器的随机用户编号用于区分演示身份，不能用于公网认证。

## 原生 Python 启用模型

复制 `.env.example` 为 `.env`，保留已有的本地配置文件。填写 `LLM_API_KEY`、`LLM_MODEL` 和兼容的 `LLM_BASE_URL`，设置 `ST_CHAT_ENGINE=llm`。选择标准演示样本时，在 .env 另加以下两行。

```ini
ST_DB=data/snapshot/demo.db
ST_STATE_DIR=state/model
```

先创建可写状态目录，再从仓库根目录启动。

```bash
python -c "from pathlib import Path; Path('state/model').mkdir(parents=True,exist_ok=True)"
python -m uvicorn app.api:app --host 127.0.0.1 --port 8020 --no-access-log --no-proxy-headers
```

LLM 模式会把问题、相关上下文和工具结果发送给配置的模型服务商。请核实隐私条款、模型工具调用能力、输入和输出单价及可用余额。服务商不支持并行工具参数时设置 `ST_PARALLEL_TOOLS=0`。模型不可用时问答可降级到本地检索。明确选择 llm 且缺少密钥时 `/ready` 返回 503。

## 本机正式工作台

从仓库根目录运行，数据库须已建好，包含可发布的作者与论文。以下为 PowerShell 示例。先按上一节配置模型，确认数据库路径指向可写的独立语料，保留备份。首次启用混合检索时执行前四步，日常启动只需最后一行。

```powershell
python -m pip install -r requirements-prod.txt
$env:ST_DB = (Resolve-Path 'state/local-live/scholar.db').Path
python scripts/install_encoder.py
python -m app.indexing
python scripts/live.py --db state/local-live/scholar.db
```

- 启动器只监听 127.0.0.1，默认端口 8020。自动打开 LLM、按需补库与后台刷新。可用 `--no-expand` 禁用联网补库，用 `--no-model-panel` 关闭本机模型设置入口。
- 通过工作台页脚「模型设置」输入数据库同目录的 `model-access.key` 文件中的口令。它只授权本机的 `/model/test` 和 `/model/config` 写操作，对应 `X-Model-Key` 请求头。服务商 API 密钥和这个口令分开保管。先验证连接与工具调用，再保存。新请求使用新配置。公网模式不显示本机面板。
- 安装脚本固定 BGE-small-en-v1.5 的仓库版本，校验模型及 tokenizer 的 SHA-256。可选 `--mirror hf-mirror.com`。使用自定义目录时将 `--dir` 与服务和索引进程的 `ST_EMBED_DIR` 设为同一路径。缺少权重时可运行 `python -m app.indexing --graph-only`。更换权重后重启服务。向量只覆盖已发布学者和论文。
- 旧数据缺少机构地区时，可在写入前完成备份，运行 `python -m app.enrich_country`，然后重建索引。脚本按已发布学者的 OpenAlex 编号批量查询，只填空字段。多地任职且无法确定对应机构时留空。地区筛选表示机构所在地，无法据此判断学者国籍。
- 模型上下文最多注入最近 16 条消息和滚动摘要。同一进程内，一个会话已有请求执行时，重复提交返回 `finish_reason=busy`。建议单 worker。个人事件记录 `ST_STORE_EVENTS=1` 会保存问题片段。经验复用 `ST_SHARE_EPISODES=1` 只共享符合条件的规范主题和公开检索路径。两者默认关闭。

### 扩库后的发布条件与检索经验

通过 [扩库脚本](scripts/grow_library.py) 验收的数据库，将 `min_signed_papers` 存在主库的 `meta` 表中。该库对发布执行 6 篇本地署名作品的最低要求，单个方向的自动收录还要满足主题核对。其余署名保留作合作证据，不算入已发布专家。此前的演示快照未开启此门槛。

本机启动器加 `--reuse-experts` 可用匿名主题及公开作者编号复核已有候选。按库版本、主题、查询词、24 小时时效和公开状态核对。默认不打开跨用户模型提示注入。单独设置 `ST_SHARE_EPISODES=1` 还会向模型提供经筛选的路径，部署前核实业务授权。`/episodes/stats` 的 `prompted` 统计提示内容生成，`verified_reuses` 统计本地核验成功复用。模型是否遵循提示需要另行评估。

## 按需补充 OpenAlex 资料

准备已完成迁移、包含检索索引且可写的独立语料库。以下 PowerShell 命令使用本机开发库，路径可按需替换。先按上节在本地 .env 中配置模型。配置也可以写入 .env 以便重启后继续生效。

```powershell
$env:ST_DB = (Resolve-Path -LiteralPath 'state/local-live/scholar.db' -ErrorAction Stop).Path
$env:ST_STATE_DIR = Split-Path -Parent $env:ST_DB
$env:ST_CHAT_ENGINE = 'llm'
$env:ST_AUTO_EXPAND = '1'
python -m uvicorn app.api:app --host 127.0.0.1 --port 8020 --no-access-log --no-proxy-headers
```

- 访问 `/status`，确认 `auto_expand` 为 true、`data.demo_db` 为 false。`/ready` 应返回 200。标准演示快照与离线启动器不自动补库。设 `ST_AUTO_EXPAND=0` 并重启可停止自动导入，已入库的资料会保留。
- OpenAlex 只接收抽取的学者姓名、可能的拼音、作者编号或研究方向，以及检索参数。可在 .env 中设置 `ST_OPENALEX_KEY`。词表外的中文研究方向在模型模式下可能交给配置的模型翻译。不要将敏感数据作为检索词。复杂问题仍由原有问答流程处理。
- 仅明确的单人或主题请求会触发自动导入。比较、组合条件、最新成果、含个人联系方式的请求不走该路径。同名选择只对本轮候选及当前会话有效。查询词和新增记录保存在当前库，用户身份隔离不等于语料隔离。需要隔离语料时按租户分库。
- 每轮最多请求 OpenAlex 4 次，最多写入 24 篇论文和 300 条作者记录。按编号和 DOI 去重，过滤撤稿与署名不符的论文。作者、论文、署名、引用、共著边和全文索引在同一 SQLite 事务中更新。启用 `ST_INDEX_REFRESH=1` 时，后台从数据库快照重建图分析，并在有本地编码器时增量更新向量。仅在语料版本一致时提交整批派生结果。失败时保留上次结果，检查日志中的 `index_failed` 以及 `/status` 的 `data.indexes_current`、`indexed_works` 和 `vectors`。服务重启前尚未完成的后台工作需要重跑索引命令。已有的人工审核状态不会被覆盖。
- 单进程最多并行 3 组外部检索。已成功导入的相同检索键有 24 小时冷却期，外部故障可重试。进程内锁不提供跨进程配额保证。公网部署前应配置读鉴权、用户限流、数据库备份和外部服务配额。

## 受保护的单机部署

`docker-compose.prod.yml` 是待环境验收的单机模板，默认仍使用演示快照。真实持久语料需单独设置 `ST_DB` 和对应读写卷。不要依赖临时演示副本保存新增记录或后台产物。

1. 设置 `ST_DOMAIN` 为指向服务器的域名，确认 80 和 443 可达。只有 Caddy 对外暴露端口，应用端口 8020 留在内部网络。反代写入客户端地址，应用才启用 `ST_TRUST_PROXY=1`。前面再加负载均衡时需重新核对代理信任范围。
2. 在 .env 中为 `ST_ADMIN_KEY`、`ST_READ_KEY`、`ST_USER_TOKEN_SECRET` 分别设置不同的随机值。可独立执行三次 `python -c "import secrets; print(secrets.token_urlsafe(40))"`，结果存入受限密钥存储，不提交到仓库。建议固定镜像摘要并在构建环境完成依赖扫描。
3. 运行 `docker compose -f docker-compose.prod.yml config --quiet`，确认配置后执行 `docker compose -f docker-compose.prod.yml up -d --build --wait`。模板强制读鉴权、签名身份、独立状态卷及 `ST_PUBLIC=1`。密钥缺失、重复或去空格后少于 32 个字符时会拒绝启动。不要把展开了密钥的配置和容器检查结果粘贴至公开日志。
4. 服务端签发用户令牌。浏览器访问设置仅输入只读密钥和该用户的令牌。管理密钥留在管理端。建议将管理路径限制到单独网络，在外层增加全局限流和身份撤销机制。
5. 上线前在目标机器验证 TLS、重启后记忆与账本、停写备份与恢复。实际调用模型和并发压测单独设置费用限制。

### 访问约定

| 路径或操作 | 受保护模式 |
| --- | --- |
| `/`、工作台静态文件、`/health`、`/ready` | 开放工作台和最小探针，目录和问答数据仍须验证身份 |
| `GET /status`、数据查询和 `POST /chat` | 浏览器发送 `X-API-Key` 只读密钥及 `X-User-Token`。用户编号取自签名令牌 |
| `GET /chat`、`GET /chat/stream` | 只用于本地兼容。受保护实例用 POST JSON，流式加 `Accept: text/event-stream` |
| `/metrics`、审计、模型配置、任务、复核、管理写入 | 需要管理密钥。遗留的 `ST_API_KEY` 仅用于旧版单机兼容 |
| `/memory/facts`、`/memory/timeline` | 读取令牌对应的用户数据。停用偏好会结束其生效时间，历史版本可保留 |

浏览器工作台只在当前页面内存中保留访问凭据，受保护实例的对话历史同样保存在内存。未保护实例可在当前标签页缓存最近 30 轮展示记录。问答限流默认突发 10 次、每分钟 30 次，可通过 `ST_CHAT_BURST` 和 `ST_CHAT_RPM` 调整。有令牌时按租户和用户计数，其余按 IP 计数。令牌桶只在单进程内有效，容量为 10,000 个身份。读接口和多副本总量需另行控制。

### 运行状态与验收

- `/health` 检查进程。 `/ready` 还检查非空语料和 FTS 行数，一并检查生效的模型配置、账本写入及受保护模式的状态目录。不会远程试调或验证模型余额。
- `/status` 显示问答引擎、样本范围和索引状态。 `/metrics` 提供进程内指标。反代与应用日志应避免记录请求正文、令牌和查询字符串。
- `bash scripts/smoke.sh` 可在本地执行。远程验收将 `BASE` 设为 HTTPS 站点并通过环境注入 `ST_READ_KEY`、`ST_USER_TOKEN`。LLM 模式只有显式提供 `QUERY` 才会调用模型并验收引用。
- 指定 `ST_STATE_DIR` 时默认租户把会话、用户偏好、`usage.db`、审计和租户子目录置于该路径。模型配置和密钥目录由 `ST_MODEL_DIR` 指定，默认放在 `data/`，受保护的 Compose 模板存入 `/app/state/model`。共享经验和自动联网补库默认关闭。

## 密钥与轮换（P0-9）

模型配置目录中的 `model_config.json` 保存服务地址、模型和对应的密钥引用。密钥单独保存在 `secrets.json`。通过管理界面保存的新端点使用独立密钥。仅当当前地址与环境配置一致且没有专属密钥时，才会读取 `LLM_API_KEY`、旧版 `DEEPSEEK_API_KEY` 或默认文件密钥。切换服务商时需提供新密钥，试连不会修改现有会话的配置。

受保护部署使用管理密钥调用模型管理接口。轮换时先试连再保存，确认新请求成功后撤销服务商的旧凭据。旧密钥可能仍存在文件或备份中，单独保护并管理其保留期限。Windows 上文件模式不能替代目录 ACL。备份脚本中的配置文件不包含独立密钥文件，恢复前需从密钥管理系统重新注入或另行恢复匹配的密钥文件。

## 模型端点安全（P0-10）

公网模型端点使用 HTTPS。未列入受信名单的主机解析结果不能落在 loopback / 私网 / link-local / 保留 / 组播地址（含 `169.254.169.254`）。每次请求前都会重新解析并校验，HTTP 客户端 `follow_redirects=False`，禁用自动重定向。校验与实际连接之间仍有 DNS 变化窗口，请另配出口访问控制。自建内网端点必须显式加入 `ST_MODEL_HOST_ALLOWLIST`。

## 可观测（P0-5）

- 每个请求生成/透传 `X-Request-ID`，响应头原样返回；
- 日志为单行 JSON（stderr），含 `request_id / method / path / status / ms`，不记录 Authorization；
- `GET /metrics` 输出 Prometheus 文本：`researchscout_http_requests_total`、`researchscout_chat_requests_total`、延迟 summary、累计 LLM 成本。

指标是**进程内**计数，重启归零；多 worker 部署需换成 Prometheus 多进程模式或每 worker 单独抓取。

## 用户身份令牌

在受信任的管理环境向 `POST /auth/token?uid=alice&ttl=3600` 发送管理密钥请求头。返回的 `token` 需通过安全渠道交给目标用户。令牌签名用于绑定身份，载荷可读，建议使用无个人信息的用户编号。服务端接受的最短有效期为 60 秒。更换签名密钥会使已签发的令牌失效。

```bash
curl -fsS -X POST "$BASE/auth/token?uid=alice&ttl=3600" -H "X-API-Key: $ST_ADMIN_KEY"
curl -fsS "$BASE/chat" -H "X-API-Key: $ST_READ_KEY" -H "X-User-Token: $ST_USER_TOKEN" \
  -H 'Content-Type: application/json' -d '{"q":"介绍钟南山","sid":"session-1"}'
```

## 多租户（P1-1）

库-per-tenant：每个租户独立目录 `<ST_STATE_DIR>/tenants/<tid>/{scholar.db,chat_ctx.db,user_mem.db}`，租户之间不共享表，辅助库也不会写回全局 `data/`。

```bash
python scripts/tenant.py create acme --from-demo   # 复制演示库；不加 --from-demo 则建空 schema
python scripts/tenant.py list
```

管理 API（需 admin key，创建动作会进审计链）：

```bash
curl "http://127.0.0.1:8020/tenants" -H "X-API-Key: $ST_ADMIN_KEY"
curl -X POST "http://127.0.0.1:8020/tenants" -H "X-API-Key: $ST_ADMIN_KEY" \
  -H "Content-Type: application/json" -d '{"id":"acme","from_demo":true}'
curl "http://127.0.0.1:8020/tenants/acme" -H "X-API-Key: $ST_ADMIN_KEY"
```

没有删除接口：下线租户请停服后手工归档整个目录，避免误删。`GET /tenants/{id}` 返回库大小、人数/论文数、schema 版本与当月 LLM 花费。

请求如何选租户：

- **配了 `ST_USER_TOKEN_SECRET`**：`POST /auth/token?uid=alice&tenant_id=acme` 签发同时绑定 uid 与租户的令牌；请求同时带只读密钥和 `X-User-Token`，若同时带的 `X-Tenant-ID` 与令牌不一致返回 403。
- **未配令牌**（单机/内网）：可直接带 `X-Tenant-ID: acme`；这是自声明，不是安全边界，不要用于公网多租户。

租户 id 只允许 `[a-z0-9][a-z0-9_-]{0,31}`，不存在返回 404；不带租户时走默认 `data/scholar.db`，旧部署行为不变。

## 用量与预算（P1-2）

每次成功的 LLM 调用写一行 `llm_usage`（uid / model / prompt+completion tokens / cost / 时间）。成本按**模型单价**计算（`app/pricing.py`，前缀匹配；未知模型退回 0.30/1.20），`LLM_PRICE_INPUT/OUTPUT` 仍可覆盖私有折扣价——换模型后不再沿用旧价。

- `ST_MONTHLY_BUDGET_USD`：单用户当月上限；`ST_TENANT_MONTHLY_BUDGET_USD`：整租户上限；`0` 表示不限制。
- 达到 **80%** 记 `quota_soft` 日志；达到 **100%** 后 `/chat` 与流式入口直接返回 **402**，不会调用模型。
- `GET /usage?uid=...` 返回当月用量、预算与是否可记账（uid 按令牌解析）。

显式开启月度预算时，账本写入检查失败会返回 503。没有身份的请求无法使用已开启的个人预算。租户账本随租户库隔离。月度检查在请求开始时执行，没有跨请求预留额度。供应商未返回用量、账本在检查后发生错误、并发与单价变化均可能造成偏差。请在服务商侧另设限额。

## 审计（P1-7）

管理写操作（`/model/config`、`/review/`、`/library/`、`/memory/fact`、`/auth/token`）返回成功后，会向 `data/audit.ndjson`（多租户跟随租户目录）追加一行：

```json
{"ts":..., "seq":1, "actor":"admin", "action":"/model/config", "status":200,
 "request_id":"...", "tenant":"", "prev_hash":"000...", "hash":"..."}
```

每行 `hash = HMAC/SHA256(prev_hash + 本行字段)`，形成哈希链。改动、删除或插入任意一行，`GET /audit?verify=true`（需 admin key）都会返回第一个断点：

```bash
curl "http://127.0.0.1:8020/audit?limit=50&verify=true" -H "X-API-Key: $ST_ADMIN_KEY"
```

日志**不记录请求体**，避免把密钥或用户输入写进去；`actor` 只区分 `admin` / `denied`。`ST_AUDIT_HMAC_KEY` 可把哈希换成 HMAC，`ST_AUDIT_LOG` 可换路径。

**外送（可选）**：设置 `ST_AUDIT_WEBHOOK=https://siem.example/ingest` 后，每条审计记录会进入后台单 worker 队列，按 `seq` 顺序 POST JSON（头带 `X-Audit-Seq` / `X-Audit-Hash`，3 秒超时）。失败只增加 `researchscout_audit_webhook_failures_total`，不阻塞请求；队列满时丢最旧并计 `..._dropped_total`。外送成功后，日志即使在本机被重写，SIEM 里仍有原始链。

**局限**：日志与数据同机时，拿到文件写权限的人可以整链重写。真正的不可否认性需要把日志实时外送到 SIEM/WORM，或定期把链头哈希签名锚定到外部存储。

## 数据

- 仓库自带 `data/snapshot/demo.db`（约 6.9 MB，60 位专家/1200 篇论文的演示子集）；
- 完整库（约 4.7 万学者/1.1 万论文）需用采集脚本从 OpenAlex 构建（数小时，受 API 限速），
  见 `app/ingest_works.py`、`app/build_dossiers.py`；
- 任何旧库首次打开只做**基线采纳**（补列/补表/打版本号），不自动升级；版本不匹配时 `connect()` 报错，需显式运行迁移（见下节）。

## Schema 版本与迁移（P0-7）

数据库版本号写在 `PRAGMA user_version`，当前基线为 **1**。连接层只做兼容性检查：

- 空库：自动建表并打基线；
- 版本化之前的旧库：一次性补列、补缺失表、打基线（只读库不写，保持兼容）；
- 版本不匹配：直接抛 `SchemaVersionError` 并提示运行迁移，**不会自动升级**。

```bash
python -m scripts.migrate status --db data/scholar.db
python -m scripts.migrate up     --db data/scholar.db
python -m scripts.migrate down --to 1 --db data/scholar.db
```

迁移前必须先做一次备份（见下节）；`down` 只回滚已注册的迁移，不做破坏性 DROP。容器内的只读 demo 库已打 v1，连接不会写它。

## 备份与恢复（P0-8）

> 以下脚本面向独立可写的语料主库和传统三库布局。使用新的状态目录时，请额外在停写后备份整个 `ST_STATE_DIR`、独立的 `ST_MEM_DB` 和配置文件，包含 `usage.db`、各租户库及审计链。先在临时目录做完整恢复演练。恢复时把 `ST_STATE_DIR` 指向实际恢复路径。

可写自托管实例的运维目标是 **RPO ≤ 15 分钟 / RTO ≤ 2 小时**。这不是脚本自动提供的保证：必须配置周期任务、将成功快照保存在另一块盘或异地，并演练恢复。建议每 10 分钟启动一轮，要求停写、备份、异盘落盘合计 ≤5 分钟；最近成功快照的起始时间距现在超过 900 秒即视为 RPO 失守。主库、用户记忆、会话库统一参与，不依赖重新采集来补数据。只读演示仍可重拉镜像，无需启用这套调度。

`scripts/backup_sqlite.py`、`scripts/restore_sqlite.py` 仅使用 Python 标准库，不导入应用、不读取 `.env`，不触发迁移。WAL 库使用 SQLite backup API，禁止直接复制 `.db`。三个库必须同时存在；模型配置缺失默认失败，只有明确使用 `--allow-missing-config` 才在 manifest 记录“无配置”。不为缺失的会话/记忆库自动创建空库，避免把意外丢库当成成功备份。

> **两个实操坑**：
> 1. 全新实例在第一次会话前没有 `chat_ctx.db` / `user_mem.db`，此时备份会按契约失败（`source file missing`）。先跑一次聊天再备份，或明确接受该备份不完整。
> 2. 检查备份包时**不要**直接用 `sqlite3 backup/scholar.db` 打开——它会在包里生成 `-shm`/`-wal`，restore 会以 `unexpected SQLite sidecar` 拒绝整包。请用 `sqlite3 'file:...?immutable=1'` 或在副本上检查。

先停止 **所有** API worker、采集器和后台写任务，再执行以下命令（Linux 示例，仓库根目录执行；将 `python` 替换为部署使用的 Python）。`--stopped` 是操作者声明，不是跨进程锁；单库快照是一致的，三库只有在全部停写后才具有共同业务边界。

```bash
# researchscout.service 代表你配置的应用服务；后台采集任务也须单独停止。
sudo systemctl stop researchscout.service
BACKUP_RESULT=$(python scripts/backup_sqlite.py \
  --main-db "$PWD/data/scholar.db" \
  --context-db "$PWD/data/chat_ctx.db" \
  --memory-db "$PWD/data/user_mem.db" \
  --model-config "$PWD/data/model_config.json" \
  --out /mnt/rs-backups --stopped) || exit 1
BACKUP_DIR="${BACKUP_RESULT#BACKUP_OK }"
printf '%s\n' "$BACKUP_DIR"
sudo systemctl start researchscout.service
# 若备份失败，先调查错误，再由维护者恢复应用；失败不能算新恢复点。
```

路径必须与实际服务一致：主库默认 `ST_DB` 或 `data/scholar.db`，会话库是主库旁的 `chat_ctx.db`，记忆库支持 `ST_MEM_DB`（见 `app/config.py:30`、`app/context.py:21`、`app/user_memory.py:26`）；CLI 的显式路径优先，脚本不会自动解析 `.env`。三个输入统一以 `scholar.db/chat_ctx.db/user_mem.db` 的名字归档，因此演示库或其他主库文件名需显式 `--main-db`，恢复时需重新设置服务路径。`--out` 是备份根目录，脚本在其下创建 UTC 时间戳目录，只有三库及配置全部校验通过后才发布目录；`.incomplete-*` 不可用于恢复。

每份 manifest 包含版本、开始/完成 UTC 时刻，以及每个文件的 SHA-256、备份时刻和数据库全表行数（配置文件的行数为 `null`）。每个库在备份前、备份后均须 `integrity_check=ok`；主库必须具备六张验收表。模型配置当前可能含密钥（`app/model_config.py:18/68-71`），本轮按恢复需要原样备份，**不打印配置内容**；目录设为 0700、文件为 0600。在 Windows 上这些模式不等于 ACL 隔离，需由管理员限制目录 ACL。异地副本须放受控的加密存储，manifest 的 SHA-256 不能替代访问控制或签名。

可选的 Linux systemd 调度示例（仅写入你自己的运维配置，不随仓库新增 `.sh`；下面假定应用工作目录为 `/opt/researchscout`、独立备份盘已挂载）：

```ini
# /etc/systemd/system/researchscout-backup.service
[Unit]
Description=Stopped-writer three-database backup
RequiresMountsFor=/mnt/rs-backups
ConditionPathIsMountPoint=/mnt/rs-backups

[Service]
Type=oneshot
WorkingDirectory=/opt/researchscout
UMask=0077
ExecStartPre=/usr/bin/systemctl stop researchscout.service
ExecStart=/opt/researchscout/.venv/bin/python scripts/backup_sqlite.py --main-db /opt/researchscout/data/scholar.db --context-db /opt/researchscout/data/chat_ctx.db --memory-db /opt/researchscout/data/user_mem.db --model-config /opt/researchscout/data/model_config.json --out /mnt/rs-backups --stopped
ExecStopPost=/usr/bin/systemctl start researchscout.service

# /etc/systemd/system/researchscout-backup.timer
[Unit]
Description=Backup every ten minutes

[Timer]
OnCalendar=*:0/10
Persistent=true
Unit=researchscout-backup.service

[Install]
WantedBy=timers.target
```

启用：`sudo systemctl daemon-reload && sudo systemctl enable --now researchscout-backup.timer`。此配置只停止指定服务，独立采集/后台服务也必须加入同一停写边界；否则不能声称跨库一致。任务失败、备份盘未挂载或超过时间预算应报警；至少定期执行下面的硬失败检查，并将非零退出接入现有运维告警。保留最近 24 小时的滚动快照、7 份每日快照及升级前快照；确认异地副本可恢复后再手工/按自托管策略清理，脚本不自动删除旧备份。

```bash
python - <<'PY'
import json
from datetime import datetime, timezone
from pathlib import Path
manifests = [p for p in Path('/mnt/rs-backups').glob('*/manifest.json') if not p.parent.name.startswith('.')]
if not manifests:
    raise SystemExit('RPO_FAIL: no successful backup')
started = max(datetime.fromisoformat(json.loads(p.read_text())['started_at']) for p in manifests)
age = (datetime.now(timezone.utc) - started).total_seconds()
if not 0 <= age <= 900:
    raise SystemExit(f'RPO_FAIL: latest snapshot age={age:.0f}s')
print(f'RPO_OK: latest snapshot age={age:.0f}s')
PY
```

恢复演练每周一次、每次升级前另做一次，均先恢复到新目录。以下复用上面的 `BACKUP_DIR`；终端重开后先将其设为某个完整快照的绝对路径。**不要把目录指向生产路径试跑**：

```bash
RESTORE_DIR="$(mktemp -d)/data"
STARTED=$(date +%s)
python scripts/restore_sqlite.py --from-dir "$BACKUP_DIR" --to "$RESTORE_DIR" || exit 1
# 必须得到 RESTORE_OK，输出六表行数；哈希、缺文件、integrity 或任一表行数不符都会拒绝。
python scripts/check_demo_snapshot.py  # 仓库发布副本仍无问答缓存；不检查恢复的可写生产库。
ELAPSED=$(( $(date +%s) - STARTED ))
test "$ELAPSED" -le 7200 || { echo 'RTO_FAIL: restore drill exceeded 2h'; exit 1; }
printf 'RESTORE_DIR=%s\nRESTORE_SECONDS=%s\n' "$RESTORE_DIR" "$ELAPSED"
```

恢复先校验**整包** manifest、SHA-256、SQLite 完整性及全表行数，再到暂存目录恢复并复核主库六表 `people/works/work_authors/edges/people_fts/works_fts`，通过后才发布新目录。截断文件、篡改哈希、缺文件均在目标发布前拒绝；CLI 输出具体失败类别、不输出数据内容。`RESTORE_OK` 只代表存储恢复成功，RTO 的终点还必须包含下面的服务切换与真实请求成功，不能只计复制耗时。

正式切换时保持所有写进程停止，按部署服务的配置将 `ST_DB` 指向 `$RESTORE_DIR/scholar.db`、`ST_MEM_DB` 指向 `$RESTORE_DIR/user_mem.db`，未设 ST_STATE_DIR 时会话库从主库旁读取；把恢复的 `model_config.json` 安全安装到应用固定路径 `data/model_config.json`（若 manifest 明确记录无配置，则确保服务固定路径也无旧配置）。检查服务账号对恢复目录有读写权限；Linux 可用 `sudo chown -R researchscout:researchscout "$RESTORE_DIR"`，账号名按实际部署替换。先保留原数据目录，再启动 API 和后台任务；确认 `/health` 与一个已知语料的真实检索成功后计入总耗时，要求总耗时 ≤7200 秒。任何失败都停写、回切原目录，勿在失败的恢复库上继续自动迁移。

只有计划内原位恢复才使用 `python scripts/restore_sqlite.py --from-dir "$BACKUP_DIR" --to /absolute/live-data --force --stopped`。必须先停所有写进程；旧的三个库、配置、WAL/SHM/journal 和旧 manifest 会保存在目标旁 `.restore-previous-*` 私有目录，其他文件保留。此模式是逐文件替换，**不是三库原子事务**：普通替换异常会尝试回滚，但断电/进程被杀需从该目录人工恢复，首选新目录恢复后切路径。恢复的配置固定路径与分散的 `ST_MEM_DB` 仍须按上段处理。

与 `06-OSS-LAUNCH.md §5` 的旧示例差异：本实现三库必需、含模型配置（或显式缺省声明）、记录并验证行数与时间、默认拒绝覆盖，且采用本节条件化的 15 分钟/2 小时目标；旧示例的“缺库跳过、不备份配置、默认每天一次”不能用来验收本轮 P0-8。

## 已知边界

SQLite 和单进程令牌桶面向单机部署。模型调用在轮次之间检查取消和剩余时间，已发出的远程请求可能继续计费。用户偏好按有效期保存，清理浏览器会话不会物理删除服务端数据。正式运行前明确保留期限、擦除策略、日志访问权限和监控告警，并在目标环境验证。
