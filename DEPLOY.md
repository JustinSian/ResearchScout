# 部署说明

ResearchScout 默认是**单机演示模式**；公开部署前请看「公网模式」一节。

## 一键启动

```bash
git clone https://github.com/JustinSian/ResearchScout.git
cd ResearchScout
bash scripts/setup.sh
# 编辑 .env，至少填 LLM_API_KEY
ST_DB=data/snapshot/demo.db .venv/bin/uvicorn app.api:app --host 0.0.0.0 --port 8020
```

打开 <http://127.0.0.1:8020>。

## 环境变量（`.env`）

| 变量 | 默认 | 说明 |
|---|---|---|
| `LLM_API_KEY` | 空 | 模型 API key（任意 OpenAI 兼容端点）；也可放 `data/secrets.json`，支持热轮换 |
| `LLM_BASE_URL` | `https://api.deepseek.com` | 端点；默认只允许公网地址，内网需显式放行 |
| `ST_MODEL_HOST_ALLOWLIST` | 空 | 逗号分隔的可信内网模型主机；未列出的私网/回环地址一律拒绝 |
| `LLM_MODEL` | `deepseek-flash` | 模型名（需支持 function calling） |
| `LLM_PRICE_INPUT/OUTPUT` | 0.30 / 1.20 | 美元/1M tokens，成本核算用 |
| `LLM_JSON_MODE` | `json_object` | `text` 供不支持 response_format 的提供商 |
| `ST_DB` | `data/scholar.db` | 主库路径；演示用 `data/snapshot/demo.db` |
| `ST_RERANK_DIR` | 见代码 | 交叉编码器目录（可选，缺失时退回词法） |
| `ST_READ_KEY` | 空 | 只读 key，可交给浏览器；与 `ST_READ_AUTH=1` 配合 |
| `ST_ADMIN_KEY` | 空 | 管理写操作 key，仅服务端/CLI 使用，不能交给浏览器 |
| `ST_API_KEY` | 空 | 旧 admin 兼容别名；配置 `ST_ADMIN_KEY` 后不再接受旧值 |
| `ST_READ_AUTH` | `0` | `1` = 读接口也要 `X-API-Key` |
| `ST_USER_TOKEN_SECRET` | 空 | 用户令牌签名密钥；配置后 `uid` 只能来自 `X-User-Token` |
| `ST_TRUST_PROXY` | `0` | `1` = 信任 `X-Forwarded-For`（仅当反代已清洗该头） |
| `ST_TENANT_DIR` | `data/tenants` | 多租户库根目录；每个租户一个子目录 |
| `ST_MONTHLY_BUDGET_USD` | `0` | 单用户当月 LLM 预算（USD）；0 = 不限制 |
| `ST_TENANT_MONTHLY_BUDGET_USD` | `0` | 整租户当月 LLM 预算（USD）；0 = 不限制 |
| `ST_AUDIT_LOG` | `data/audit.ndjson` | 审计日志路径；多租户时跟随租户目录 |
| `ST_AUDIT_HMAC_KEY` | 空 | 设置后审计哈希改用 HMAC-SHA256 |
| `ST_AUDIT_WEBHOOK` | 空 | 审计条目实时 POST 到该 URL（http/https）；失败不阻塞业务 |
| `ST_CHAT_BURST` / `ST_CHAT_RPM` | 10 / 30 | `/chat` 每-IP 令牌桶限流 |
| `ST_OPENALEX_KEY` | 空 | 库自动扩充用（可选） |
| `ANYSEARCH_API_KEY` | 空 | 联网检索用（可选） |

## 安全模型

| 操作 | 鉴权 |
|---|---|
| 读接口 | 默认公开；`ST_READ_AUTH=1` 时要求 `X-API-Key: ST_READ_KEY`（服务端 admin 也可读）；漏配读 key 则 503 |
| 管理写接口（含 `/task`、`/feedback`） | 只接受 `ST_ADMIN_KEY` 或旧别名；未配 503，错误或缺失 403 |
| `/chat` 前缀（含流式与欢迎接口） | 共享限流桶（`ST_CHAT_BURST`/`ST_CHAT_RPM`）：有用户令牌按 `uid`，否则按可信 IP；超额 429 |
| 记忆读接口（`/memory/facts`、`/memory/timeline`） | 配置 `ST_USER_TOKEN_SECRET` 后必须带 `X-User-Token`，`uid` 从令牌解析，query 不可信 |
| 用户令牌签发（`POST /auth/token`） | 只接受管理 key |
| 租户选择 | 令牌内租户优先且不可被头覆盖；未配令牌时 `X-Tenant-ID` 是自声明，仅限内网/单机 |

**公网模式**（推荐）：

```bash
export ST_READ_AUTH=1
export ST_READ_KEY=<独立的只读随机串>
export ST_ADMIN_KEY=<独立的管理随机串>
```

前端首次收到读鉴权 401 时提示输入 **ST_READ_KEY**，只保存 `st_read_key` 并用于 GET/HEAD（流式使用 fetch 携带请求头）。旧 `st_key` 自动删除、不迁移；管理写操作请使用服务端 CLI，页面不再接受管理密钥。只配旧 `ST_API_KEY` 的写调用保持兼容；若同时启用 `ST_READ_AUTH=1`，升级时必须另配读 key。坏管理 token 的状态码从 401 改为 403，客户端需同步更新分支。

配置 `ST_USER_TOKEN_SECRET` 后，**匿名（不带 uid）只读问答仍然允许**，但一旦 `uid` 非空就必须带 `X-User-Token`；这样 demo 不需要 key，也不会允许冒充他人身份读写记忆。

## 密钥与轮换（P0-9）

`data/model_config.json` **不再保存 api_key**。密钥只从两处读取，优先级：

1. 环境变量 `LLM_API_KEY`（或兼容的 `DEEPSEEK_API_KEY`）；
2. `data/secrets.json`：`{"llm_api_key": "..."}`，目录 0700 / 文件 0600。

`/model/config` 提交的 key 会写入 secrets 文件；旧版本留下的明文 key 会在首次读取配置时自动迁移并从 JSON 中删除。`/model/status` 只回显 `has_key` 与末四位，任何日志都不打印 key。

**热轮换**：直接替换 `data/secrets.json`，下一个请求即生效（按 mtime 检测），不需要重启；环境变量优先级更高，若同时设置会覆盖文件值。Windows 上 `chmod` 不等于 ACL 隔离，需由管理员限制目录权限。

## 模型端点安全（P0-10）

`base_url` 只允许 `http/https`，且主机解析结果不能落在 loopback / 私网 / link-local / 保留 / 组播地址（含 `169.254.169.254`）。每次请求前都会重新解析并校验，HTTP 客户端 `follow_redirects=False`，避免 DNS rebinding 与 30x 跳转绕过。自建内网端点必须显式加入 `ST_MODEL_HOST_ALLOWLIST`。

## 可观测（P0-5）

- 每个请求生成/透传 `X-Request-ID`，响应头原样返回；
- 日志为单行 JSON（stderr），含 `request_id / method / path / status / ms`，不记录 Authorization；
- `GET /metrics` 输出 Prometheus 文本：`researchscout_http_requests_total`、`researchscout_chat_requests_total`、延迟 summary、累计 LLM 成本。

指标是**进程内**计数，重启归零；多 worker 部署需换成 Prometheus 多进程模式或每 worker 单独抓取。

## 用户身份令牌（P0-3）

公网/多用户部署必须设置 `ST_USER_TOKEN_SECRET=<随机串>`，否则 `uid` 仍是客户端自填：

```bash
# 管理端签发（X-API-Key 用 ST_ADMIN_KEY）
curl -X POST "http://127.0.0.1:8020/auth/token?uid=alice&ttl=604800" \
  -H "X-API-Key: $ST_ADMIN_KEY"
# → {"uid":"alice","token":"...","expires_in":604800}

# 客户端后续请求
curl "http://127.0.0.1:8020/memory/facts?uid=ignored" -H "X-User-Token: <token>"
```

令牌是 HMAC 签名（默认 7 天），过期或篡改返回 401；`/chat`、`/memory/*` 的 `uid` 一律以令牌为准，query 里的值被忽略。未设置密钥时保持旧的单机行为（demo/自托管），但公网实例不要这样跑。

## 多租户（P1-1）

库-per-tenant：每个租户独立目录 `data/tenants/<tid>/{scholar.db,chat_ctx.db,user_mem.db}`，租户之间不共享表，辅助库也不会写回全局 `data/`。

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

- **配了 `ST_USER_TOKEN_SECRET`**：`POST /auth/token?uid=alice&tenant_id=acme` 签发同时绑定 uid 与租户的令牌；请求带 `X-User-Token` 即可，若同时带的 `X-Tenant-ID` 与令牌不一致返回 403。
- **未配令牌**（单机/内网）：可直接带 `X-Tenant-ID: acme`；这是自声明，不是安全边界，不要用于公网多租户。

租户 id 只允许 `[a-z0-9][a-z0-9_-]{0,31}`，不存在返回 404；不带租户时走默认 `data/scholar.db`，旧部署行为不变。

## 用量与预算（P1-2）

每次成功的 LLM 调用写一行 `llm_usage`（uid / model / prompt+completion tokens / cost / 时间）。成本按**模型单价**计算（`app/pricing.py`，前缀匹配；未知模型退回 0.30/1.20），`LLM_PRICE_INPUT/OUTPUT` 仍可覆盖私有折扣价——换模型后不再沿用旧价。

- `ST_MONTHLY_BUDGET_USD`：单用户当月上限；`ST_TENANT_MONTHLY_BUDGET_USD`：整租户上限；`0` 表示不限制。
- 达到 **80%** 记 `quota_soft` 日志；达到 **100%** 后 `/chat` 与流式入口直接返回 **402**，不会调用模型。
- `GET /usage?uid=...` 返回当月用量、预算与是否可记账（uid 按令牌解析）。

只读 demo 库写不了用量，`/usage` 会返回 `usage_available: false`，但不影响回答。多租户下 `llm_usage` 随租户库隔离，租户预算天然按库统计。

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

正式切换时保持所有写进程停止，按部署服务的配置将 `ST_DB` 指向 `$RESTORE_DIR/scholar.db`、`ST_MEM_DB` 指向 `$RESTORE_DIR/user_mem.db`，会话库自动从主库旁读取；把恢复的 `model_config.json` 安全安装到应用固定路径 `data/model_config.json`（若 manifest 明确记录无配置，则确保服务固定路径也无旧配置）。检查服务账号对恢复目录有读写权限；Linux 可用 `sudo chown -R researchscout:researchscout "$RESTORE_DIR"`，账号名按实际部署替换。先保留原数据目录，再启动 API 和后台任务；确认 `/health` 与一个已知语料的真实检索成功后计入总耗时，要求总耗时 ≤7200 秒。任何失败都停写、回切原目录，勿在失败的恢复库上继续自动迁移。

只有计划内原位恢复才使用 `python scripts/restore_sqlite.py --from-dir "$BACKUP_DIR" --to /absolute/live-data --force --stopped`。必须先停所有写进程；旧的三个库、配置、WAL/SHM/journal 和旧 manifest 会保存在目标旁 `.restore-previous-*` 私有目录，其他文件保留。此模式是逐文件替换，**不是三库原子事务**：普通替换异常会尝试回滚，但断电/进程被杀需从该目录人工恢复，首选新目录恢复后切路径。恢复的配置固定路径与分散的 `ST_MEM_DB` 仍须按上段处理。

与 `06-OSS-LAUNCH.md §5` 的旧示例差异：本实现三库必需、含模型配置（或显式缺省声明）、记录并验证行数与时间、默认拒绝覆盖，且采用本节条件化的 15 分钟/2 小时目标；旧示例的“缺库跳过、不备份配置、默认每天一次”不能用来验收本轮 P0-8。

## 已知边界（上线前须知）

1. **单机 SQLite**：单进程 + WAL，适合小规模/内网；几十并发写会排队；
2. **Agent 延迟**：单轮 p50 约 7–8s（工具循环多次 LLM 调用）；
3. **记忆/经验**：长期记忆按 `uid` 隔离（由调用方传入）；共享经验记忆是全局的，无隐私边界；
4. **重排模型**：不随仓库分发（体积大），缺失时降级为词法匹配，`/status` 会标注；
5. **成本**：每轮 Agent 约 $0.002–0.03（DeepSeek 计价），限流是防刷底线。

## 反向代理 / HTTPS

生产建议前面挂 Nginx/Caddy 做 TLS。应用本身不处理 HTTPS；`X-Forwarded-*` 未做限流 IP 解析，
若走代理，限流会看到代理 IP（可用 `ST_TRUST_PROXY` 场景再细化）。
