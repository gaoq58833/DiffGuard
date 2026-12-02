# DiffGuard

> 多 Agent 代码审查：规则先筛，专家并行复核，结论直接当 CI 门禁。

## 它解决什么问题

- 一次 PR 全量丢给模型，token 高、结论不稳、出了问题没法归因。
- 安全、规范、性能混在一个 prompt 里，三类判断互相稀释。
- 没有量化口径，"审查得准不准" 只能靠感觉。

DiffGuard 把这三件事拆开：规则做零成本初筛，三个专家 Agent 各看各的，最后由确定性规则收敛成放行 / 评论 / 阻断。

## 功能

- **规则前置**：14 条内置规则（安全 6 / 性能 3 / 规范 5），不调模型也能出结论。
- **三专家并行**：安全 / 规范 / 性能独立上下文，互不污染。
- **全链路异步**：模型调用用 `await`，等待期间不占线程；CPU 型解析走线程池。
- **确定性结论**：P0 一条即阻断，P1 累计达到 `verdict.p1_block_threshold` 阻断（低于阈值降为评论），P2 评论，仅 P3 放行，同一份 diff 结果可复现。
- **送审脱敏**：密钥类命中在发给模型前替换为 `<REDACTED>`。
- **无 key 降级**：未配置密钥时只跑规则，流程不中断。
- **输入有门槛**：只认真的 unified diff（解析不到 hunk 回 `422`）、一份上限 1 MB（回 `413`）。宁可拒收，也不给一个「0 缺陷 = 通过」的假结论。
- **HTTP 服务**：与 CLI 共用同一内核，FastAPI 暴露 `/review`，图在启动时编译一次。
- **审查记录入库**：每次审查写进业务库（MySQL / SQLite，SQLAlchemy 异步 ORM），可按时间倒序列出、按 id 取回；库连不上只降级，不影响审查返回。
- **可中途取消**：`POST /review/{id}/cancel` 真的停掉图（连同三路专家），并发槽立刻释放；取消的那次也入库，标记 `cancelled`、不给结论。
- **误报会被记住**：在结果页把某条标记为误报，指纹（规则 + 文件 + 归一化代码行）落进 PostgreSQL 的 LangGraph Store，下次同一处代码上的同一规则不再报；改过内容就重新报，可随时撤销。
- **断连与超时都会停图**：关掉标签页、断网、代理掉线，服务端在 `disconnect_poll_seconds` 内发现并停掉这次审查（记 `abandoned`）；跑超过等待上限则回 `504` 并记 `timeout`。绝不让一个没人要的结果继续烧 token、占并发槽。
- **可选多轮投票**：`--rounds 3` 并行三轮，P0/P1 取并集、P2/P3 取多数票，用于压低"同一份 diff 两次结果不一致"，默认单轮（收益实测见「多轮审查」）。

## 快速开始

前置要求：Python 3.11+、[uv](https://docs.astral.sh/uv/)。

```powershell
uv sync
Copy-Item .env.example .env
# 编辑 .env，把 DASHSCOPE_API_KEY 换成百炼控制台里的真实密钥
uv run diffguard review --diff tests/fixtures/sample.patch --title "feat: 按 uid 查询用户"
```

预期输出（节选）：

```text
## DiffGuard 审查报告

**PR**：feat: 按 uid 查询用户
**结论**：阻断 (BLOCK)
缺陷：3 (P0 1 / P1 2 / P2 0)  可选建议：0  去重折叠：0  步数：7
```

进程退出码为 `2`。跑单测：

```powershell
uv run pytest        # 121 passed, 3 skipped（跳过的是要真 PostgreSQL 的用例）
```

也可以起 HTTP 服务：

```powershell
uv run diffguard-serve --port 8000
```

用 `diffguard-serve` 而不是 `uvicorn diffguard.app:app`：前者显式指定事件循环。
uvicorn 0.54 在 Windows 上硬编码返回 `ProactorEventLoop`（绕过事件循环策略），
而 psycopg 的异步连接不接受它——结果就是检查点永远连不上，只在日志里留一行。

```powershell
$body = @{
    diff     = Get-Content tests/fixtures/sample.patch -Raw
    pr_title = "feat: 按 uid 查询用户"
} | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8000/review -Method Post -ContentType 'application/json' -Body $body
```

## 用法

| 命令 | 作用 |
| --- | --- |
| `uv run diffguard review --diff fix.patch` | 审查补丁并打印 Markdown |
| `uv run diffguard review --diff fix.patch --json` | 输出结构化 JSON |
| `uv run diffguard review --diff fix.patch --out review.md` | 报告写入文件 |
| `uv run diffguard review --diff fix.patch --no-llm` | 只跑规则，不调模型 |
| `uv run diffguard review --diff fix.patch --rounds 3` | 三轮并行后投票合并，只提稳定性（见「多轮审查」） |
| `uv run diffguard-serve --port 8000` | 启动 HTTP 服务（容器里也是这条） |
| `uv run uvicorn diffguard.app:app --port 8000` | 一样能起，但 Windows 上连不上检查点库 |

从管道读 diff：

```bash
git diff origin/main...HEAD | uv run diffguard review --diff -
```

退出码：`0` 放行或评论，`2` 阻断。CI 里不需要额外解析输出。

JSON 输出字段：`verdict`（`pass` / `comment` / `block`）、`issues`（P0~P2 缺陷）、`suggestions`（P3 建议，不影响定级）、`stats`、`trace`、`summary`（汇总节点生成的用户评论）、`summary_source`（`llm` / `fallback` / `fallback_rejected`，标明评语由谁产出）。

## HTTP 服务

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/health` | 返回模型映射、是否启用模型、并发上限、等待上限，以及业务库 / 检查点 / 误报记忆的启用状态与脱敏连接串 |
| `POST` | `/review` | 提交 diff，返回与 `--json` 同构的 `ReviewReport` |
| `POST` | `/review/{request_id}/cancel` | 取消一次正在跑的审查；找不到或已跑完回 `cancelled: false` |
| `GET` | `/reviews` | 审查记录列表（`limit`、`offset`），只回标量列，不含报告全文 |
| `GET` | `/reviews/{id}` | 取回一条记录：`{meta, report, diff}`；被取消的 `report` 为 `null` |
| `POST` | `/reviews/{id}/issues/{n}/false-positive` | 把第 n 条缺陷记为误报，body 可带 `{"note": "为什么"}` |
| `GET` | `/false-positives` | 列出已记录的误报（含 `key`，用于撤销与排查） |
| `DELETE` | `/false-positives/{key}` | 撤销一条误报，下次审查它会重新出现 |

请求体：

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `diff` | string | 必填 | unified diff，不能为空 |
| `pr_title` | string | `""` | PR 标题 |
| `use_llm` | bool | `true` | 置 `false` 只跑规则；未配密钥时自动降级 |
| `rounds` | int | `1` | `1~3`。大于 1 时并行多轮再投票合并，只提稳定性；规则链路忽略此字段 |

服务启动时编译一次图，后续请求只新建状态。超过 `service.max_concurrent_reviews` 的请求排队等待。等待上限有两层：图本身受 `budget.task_timeout_seconds` 约束，整个请求（含排队）受 `service.review_timeout_seconds` 约束，后者自动取 `max(review_timeout_seconds, task_timeout_seconds + 30)`；任何一层到点都回 `504`，并把这次审查记为 `timeout`。

`/review` 的状态码：`200` 有结论、`409` 被取消、`413`/`422` 输入不合格、`499` 客户端先断开（服务端停图后尝试回这条，通常发不出去）、`504` 超时。除 `200` 外都不带报告——没有结论就是没有结论。

`diff` 必须是 unified diff。解析不到任何 hunk 时接口返回 `422` 并说明原因——不这么做的话，把源码文件贴进来会得到「0 缺陷 = 通过」的假结论。只有二进制或纯重命名的 diff 同样返回 `422`。

一份 diff 上限 1 MB（1,000,000 字节），超过返回 `413`。请求体超过 1.4 MB 时在 ASGI 层就被拒，不会先解码成字符串。上限存在的理由不是省钱，而是超长输入下模型只能看到前几个文件（`budget.per_agent_context_tokens` 用尽后整文件丢弃），结论会失真。挑文件的做法：`git diff -- app/db.py > changes.patch`。

`POST /review` 成功落库时会在响应头带回 `X-Review-Id`（32 位 hex）；没带就是这次没入库，报告本身仍然有效：

```bash
curl -sD - -o /dev/null -X POST localhost:8000/review \
  -H 'content-type: application/json' \
  -d '{"diff":"...","use_llm":false}' | grep -i x-review-id
# x-review-id: fb0b53dff8e0484991fd5b78d0e8d31e
```

库没启用时 `/reviews` 返回 `503` 并说明原因，`/review` 照常返回 200。

### 主动取消

`POST /review` 可以带一个 `X-Review-Request` 头（32 位十六进制），服务端把它当成这次任务的名字；不带就自己生成一个，只是没法取消。要停的时候：

```bash
curl -s -X POST localhost:8000/review/3f2a9c8b7d6e5f403122334455667788/cancel
# {"cancelled":true,"stopped":true}
```

取消生效时 `/review` 那条请求回 `409`（`这次审查已被取消，没有结论。`），而不是 200——没有结论就是没有结论，不伪造一份 `pass`。四个细节：

- **并发槽立刻还回去**：信号量在任务内部，取消连同槽位一起释放；否则被取消的审查会继续占着名额。
- **仍然落库**，`review_runs.status` 记 `cancelled`、`verdict` 为 `NULL`、条数为 0。这样历史列表能看出「这次跑过又被放弃了」，而不是像什么都没发生。
- **检查点留下半截快照**：图跑到哪一步就停在哪一步，PG 里能查到 `2~5` 个快照而非完整的 7 个。这是有用的痕迹，不做清理。
- **只支持单副本**：任务表在进程内存里，多副本时取消请求落到别的实例会得到 `cancelled: false`；那种部署需要换成库里的取消标记。当前默认是单进程 4 槽。

### 客户端断连与服务端超时

浏览器关掉标签页不会给服务端发任何东西。只等图跑完的写法，在用户走掉之后仍然会跑到底：并发槽被占着、模型 token 照付、历史里还多一条没人看过的报告。所以 `/review` 同时盯三件事——图跑完、客户端断开、等待上限到点：

| 先发生 | 服务端动作 | `/review` 返回 | 存档 `status` |
| --- | --- | --- | --- |
| 图跑完 | 返回报告 | `200` | `completed` |
| 用户点了停止 | 取消图与三路专家 | `409` | `cancelled` |
| 客户端断开 | 取消图 | `499`（多半发不出去） | `abandoned` |
| 等待上限到点 | 取消图 | `504` | `timeout` |

断连探测是轮询：每 `service.disconnect_poll_seconds`（默认 2 秒）看一眼 `request.is_disconnected()`，也就是 ASGI 队列里有没有 `http.disconnect`。请求体此时已经解析完，队列里不会再有别的消息，所以轮询不会吃掉数据。代价是发现延迟最多一个间隔——对一次要跑几秒到几分钟的审查，这个延迟可以忽略。

三种中断共用一个存档口子（`archive.save_aborted`），`verdict` 为 `NULL`、报告为空对象，绝不给一个 `pass`。历史列表把它们分别显示成「已停止 / 连接中断 / 超时」，点开只有元数据，diff 仍在，换一份正确的重发即可。

前端与服务端的等待口径必须一致：`/health` 报出真正生效的 `review_timeout_seconds`，前端在它之上再加 15 秒缓冲才放弃本地等待。客户端若先放弃，用户永远看不到 `504`，只会看到一条「连不上」，而服务端那件任务还在跑。前端超时后还会补发一次取消请求，作为断连探测之外的第二道。

## 网页界面

`src/diffguard/web/` 是构建好的前端产物，同一个进程直接托管，不需要单独起前端服务。

```bash
uv run diffguard-serve --port 8000
# 打开 http://127.0.0.1:8000/
```

界面走的是同一套 `POST /review`，没有第二套逻辑。首屏是录入页（粘贴 diff 或拖入 `.patch`、选模式与轮次），提交后进结果底稿：A 审查结论、B 缺陷明细、C 代码与勾稽、D 可选建议、E 运行记录。

输入只有一种形态：**一个文本 diff**。不支持文件夹、压缩包、多选文件——`git diff > changes.patch` 产出的那一个文件就是全部输入。选文件时会当场按内容判断（认 `diff --git`、`@@ ... @@` 或成对的 `--- / +++`），不像 diff 就不填进输入框并说明原因；后缀不参与判断，因为把源码改名成 `.patch` 也骗不过内容。

三件值得注意的事：

- **勾稽列**：每条缺陷前是一个可点的方框，勾上表示"我看过这一条了"，状态按报告时间戳存在浏览器本地，区块标题旁实时显示「已核对 n/m」。
- **对回原文**：每条缺陷带 `B-01` 式引用编号与真实行号，点「查看原文」跳到 C 节对应代码行并描一圈铅笔框。
- **结果进业务库**：`/review` 返回前会往「审查记录」表落一行，响应头带 `X-Review-Id`，结果页 E 节显示「已存档 #id」；录入页底部的「最近审查」可直接点开重看。库不可用时审查照常返回，只是没有存档号——存档是附加动作，不挡审查链路（CLI 与 MCP 仍不写库）。

改前端要装 Node：

```bash
cd web && npm install
npm run dev      # http://localhost:5173/，把 /review、/health 代理到 8000
npm run build    # 产物写到 src/diffguard/web/，被 app.py 直接托管
```

界面设计规则写在 [DESIGN.md](DESIGN.md)（配色、字体分工、断点与禁止项），产品定位写在 [PRODUCT.md](PRODUCT.md)。

## Docker 部署

三个容器：`app`（FastAPI + ASGI）、`db`（MySQL 8.4，存结果）、`pg`（PostgreSQL 16，存过程）。
前端在镜像构建的第一阶段用 Node 编译，运行时镜像里只有 Python 与静态产物。

```bash
# 1. 口令与密钥写进 .env（compose 会自动读）
cat >> .env <<'EOF'
MYSQL_ROOT_PASSWORD=换成你的
MYSQL_PASSWORD=换成你的
PG_PASSWORD=换成你的
EOF

# 2. 起服务（三个容器一起）
docker compose up -d --build

# 3. 验证
docker compose ps                 # app 应显示 healthy
curl -s localhost:8000/health     # 看 archive.enabled / checkpoint.enabled / false_positive.enabled 是否为 true
open http://127.0.0.1:8000/
```

`app` 的 `depends_on` 等的是两个库的 **healthy**，不是「容器已启动」——MySQL 首次初始化要几十秒，只等启动会连出一个「表建不进去」的假成功。

**宿主端口是 13306 和 15432，不是 3306 和 5432。** 本机若已装了 MySQL 或 PostgreSQL 服务，默认端口会被占，compose 直接报 `port is already allocated` 起不来。容器之间仍走 3306/5432，改的只是你从宿主机连进去时用的端口。

### 业务库

一次审查一行，表 `review_runs`（启动时自动建，`database.auto_create`）：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `VARCHAR(32)` | uuid hex 主键 |
| `created_at` | `DATETIME` | UTC，列表按它倒序 |
| `pr_title` | `VARCHAR(200)` | PR 标题 |
| `verdict` | `VARCHAR(16)` | `pass` / `comment` / `block` |
| `use_llm` / `rounds` | `BOOL` / `INT` | 跑的是哪条链路 |
| `issue_count` / `p0` / `p1` / `p2` / `suggestion_count` | `INT` | 拍平成列，列表页不读 JSON |
| `duration_ms` | `INT` | 请求总耗时 |
| `diff_sha256` / `diff_bytes` | `VARCHAR(64)` / `INT` | 同一份 diff 重复审能认出来 |
| `models` | `JSON` | 当时用的模型名 |
| `report` | `JSON` | `ReviewReport` 全文 |
| `diff_text` | `LONGTEXT` | diff 原文，`database.store_diff=false` 时为空 |
| `error` | `VARCHAR(500)` | 预留，当前只存成功记录 |

两个容易踩的点：

- **字符集**：URL 必须带 `?charset=utf8mb4`，服务端也要 `--character-set-server=utf8mb4`，否则中文标题和 emoji 会报 `1366 Incorrect string value`。
- **`TEXT` 只有 64KB**：一段稍大的 patch 就溢出，所以 `diff_text` 在 MySQL 方言下映射成 `LONGTEXT`。

`cryptography` 是必需依赖：MySQL 8 默认 `caching_sha2_password`，PyMySQL 在非 TLS 连接上要做 RSA 公钥交换，缺它会报 "cryptography package is required"。

### 检查点库

业务库存的是**结果**，PostgreSQL 存的是**过程**——图每跑完一个节点就把完整 state 写一条，用于回放某一步的中间结论、排查"为什么这条没报出来"。

表不用我们建，LangGraph 自带 schema，`checkpoint.auto_setup` 为真时启动执行一次 `setup()`（幂等）：

| 表 | 存什么 |
| --- | --- |
| `checkpoints` | 每个节点一条：当时的状态元信息、下一节点 |
| `checkpoint_blobs` | 状态里的实际数据（serde 压缩后） |
| `checkpoint_writes` | 各分支的写入，并行专家各写各的 |
| `checkpoint_migrations` | LangGraph 自己的迁移版本 |

两个口径值得记住（实测出来的）：

- **`checkpoints` 行数 = 节点数**，一次审查 7 行；
- **LangGraph 的 `metadata.step` = 超步数**，是 5——三个专家并行跑在同一个超步里。

所以"几步"有两种答案，别混着说。

线程号走响应头 `X-Checkpoint-Thread`（32 位 hex）。有它才能去库里查这一次：`select * from checkpoints where thread_id = '<thread>' order by checkpoint_id;` 没配检查点时这个头不会出现——给了线程号却查不到，比不给更误导。

`serde` 显式声明了状态里的自定义类型（`Issue`、`FileDiff`、`Hunk` 等）。不声明也能跑，但每次读检查点都刷一串 `unregistered type` 警告，而且 LangGraph 说未来版本会直接拒绝。

### 误报记忆

检查点存的是**过程**，误报记忆存的是**跨审查的事实**：这套代码里哪些告警是噪音。它同样落在 PostgreSQL，但用 LangGraph 的 Store（`store` 表），与 checkpointer 的几张表互不相干。

**前提：默认是关的。** `store.url` 留空时沿用 `checkpoint.url`，两者都空就等于没开——`/health` 里 `false_positive.enabled` 为 `false`，界面点「标为误报」会回 `503`。开启只有一步：在 `.env` 里配上 `DIFFGUARD__CHECKPOINT__URL`（libpq 串），重启后看到 `checkpoint.enabled` 与 `false_positive.enabled` 同时为 `true` 即生效。`docker compose` 已注入该变量，容器里默认就是开的。

```
review_runs      结果：一次审查一行
checkpoints      过程：一次审查 7 行，按 thread 隔离
store            事实：人工判定过的误报，不分 thread、不过期
```

**记什么。** 在结果页点某条缺陷的「标为误报」，库里写下一条：

```json
{"rule_id": "SQL_INJECT", "file": "app/db.py", "line_text": "cursor.execute(f\"select {x}\")",
 "start_line": 42, "note": "输入来自内部常量", "created_at": "2026-12-01T21:40:00"}
```

按钮要求这次审查**已经入库**（响应头带 `X-Review-Id`）。位置字段一律从存档里取，不接受客户端自带，否则改了请求体就能让任意代码行被永久放过。没存档时按钮不可用——那种情况连「第几条缺陷」都没有可引用的依据。

**怎么认「同一条」。** 指纹 = `sha256(规则 + 文件 + 归一化后的那一行代码)`，取前 32 位当 key：

- 同一行代码在文件里挪了位置，仍算同一条——重构不该让误报复活；
- 代码改过就不算了——改动之后可能真的成了问题，必须重报；
- 拿不到行内容时（模型报在 hunk 之外、或存档关了 `store_diff`）退回「规则 + 文件 + 行号」，粒度粗一点，但照样生效。

**什么时候生效。** 过滤在汇总节点、去重之前做，所以规则链路与模型链路都会被挡住，不会出现"规则不报了、模型还在报"。被挡掉的条数进 `stats.muted_false_positives`，并在 trace 里留一条 `kind=skip` 的记录——静默少报比多报更难排查。

**读多少。** 一次审查只读一次库（默认 30 秒进程内缓存，`store.cache_ttl_seconds` 可调）。几十条 issue 逐条去查是最坏的写法；误报是人工低频操作，几十秒的延迟换一次查询很划算。

**降级。** 库连不上时只记 `error`，审查照常返回、只不过不过滤。这与检查点、业务库是同一个原则：附加能力出问题，不能让人连报告都拿不到。

**撤销。** `DELETE /false-positives/{key}`，下次审查它会重新出现。键来自 `GET /false-positives` 的 `key` 字段。

**已知边界。** 请求里没有仓库标识（只有 diff 和标题），所以误报是全局生效的：同一条规则命中在另一个仓库的同一个文件路径、同样的代码行上，也会被一起挡掉。要按仓库隔离，得先让客户端传 repo。

### 生产注意

- 默认口令只是「能跑起来」，对外暴露前改掉；`db` 与 `pg` 的端口映射只为宿主机排查，真部署把这两行删掉，两个库都只在内部网络可见。
- `auto_create` 适合单副本。要扩多副本或需要回滚时，关掉它改用 Alembic 迁移。
- 存档失败不会影响审查：连不上库时 `/review` 仍返回 200，只是没有 `X-Review-Id`，`/reviews` 回 503 并给出原因。检查点同理，连不上就退化成不带检查点，`/health` 里 `checkpoint.error` 会写明原因。误报记忆读不到时不过滤、照常出报告，`false_positive.error` 写明原因。
- **已实测**：检查点在 Windows 本机的 PostgreSQL 16 上跑通——表建出来、一次审查写 7 行、`/review` 带回 `X-Checkpoint-Thread`，`pytest` 里两个真库用例即为此（`DIFFGUARD_TEST_PG_URL` 打开）。误报记忆同样在本机 PG 16 上跑通完整闭环：跑一次 → 标记一条 → 再跑时该条不出现、`stats.muted_false_positives` 为 1 → 撤销 → 又出现；`store` 表的列是 `prefix / key / value / created_at / updated_at / expires_at / ttl_minutes`。
- **未实测**：`docker compose up` 本身。这台开发机没装 Docker，两个库都是本机原生安装的。MySQL 相关逻辑做过方言编译校验、DDL 与 INSERT 编译检查，存档读写用真实 SQLite 跑过往返；首次起来仍需确认 `/health` 里 `archive.enabled`、`checkpoint.enabled`、`false_positive.enabled` 是否都为 `true`。

## MCP 工具服务

工具层可以独立作为 MCP Server 启动，供 Claude Desktop、其他 Agent 或脚本复用。内部图仍然直接调用同一批函数，两条路径的结果完全一致。

```powershell
uv run diffguard-mcp                      # stdio，供本地客户端
uv run diffguard-mcp --http --port 8124   # streamable HTTP
```

| Tool | 说明 |
| --- | --- |
| `parse_diff` | 解析 unified diff，返回文件、hunk 与行号映射 |
| `scan_rules` | 跑内置正则规则，默认只返回新增行命中 |
| `scan_complexity` | 按圈复杂度阈值扫描改动触及的函数 |
| `scan_blocking_io` | 找出异步函数中的同步阻塞调用 |

客户端接入（以 Claude Desktop 为例）：

```json
{
  "mcpServers": {
    "diffguard": {
      "command": "uv",
      "args": ["--directory", "f:/DIffGuard", "run", "diffguard-mcp"]
    }
  }
}
```

按方案的分工表，只有依赖重、需要跨 Agent 复用的工具对外暴露；脱敏与编排逻辑留在进程内。

## 整体流程

```text
CLI / HTTP
    │
    ▼
parse_diff ──→ static_scan ──→ supervisor
                                  │
                ┌─────────────────┼─────────────────┐
                ▼                 ▼                 ▼
         security_agent     style_agent       perf_agent     （并行）
                └─────────────────┼─────────────────┘
                                  ▼  屏障：全部分支完成
                              aggregate
                                  │
                                  ▼
                     Markdown / JSON / 退出码
```

| 阶段 | 节点 | 做什么 | 写入状态 |
| --- | --- | --- | --- |
| 1 解析 | `parse_diff` | unified diff → 文件、hunk、新增行号映射 | `files` |
| 2 初筛 | `static_scan` | 14 条规则 + AST 扫描，零模型成本 | `candidates`、`issues` |
| 3 派发 | `supervisor` | 决定派发名单（当前恒为三路） | `dispatch` |
| 4 复核 | 三个专家并行 | 排序、裁剪、脱敏后交给模型，产出问题 + 建议 | `issues`、`expert_results` |
| 5 屏障 | — | 等全部分支完成，按 reducer 归并 | — |
| 6 汇总 | `aggregate` | 去重、按严重度分成缺陷与建议两条通道、排序、定级、统计，并生成用户评论 | `final_issues`、`final_suggestions`、`final_verdict`、`stats`、`summary`、`summary_source` |
| 7 输出 | `report` | Markdown 或 JSON；退出码 0 放行、2 阻断、1 错误 | — |

异步边界：专家节点是 `async def`，等模型返回时不占线程；`parse_diff` 与静态扫描是 CPU 型工作，放在 `asyncio.to_thread` 里；`aggregate` 也为异步节点——`verdict` 由代码计算，评论文字调用模型生成，模型不可用时降级为代码摘要。

三个专家拿的是同一份状态快照，静态候选只影响各自看到的上下文排序，不决定谁被执行：三路始终全量派发。归并发生在 superstep 屏障之后，并行不会互相覆盖。

## Agent 职责

| Agent | 模型 | 负责 | 明确不报 |
| --- | --- | --- | --- |
| `security_agent` | `qwen3.7-max` | SQL / 命令 / 模板注入、反序列化、硬编码凭据、`eval`/`exec`/`shell=True`、路径穿越、弱哈希 | 越权与权限模型（单文件 diff 判不了）、命名与格式 |
| `style_agent` | `qwen3.8-flash` | 命名与既有约定冲突、重复逻辑、异常处理缺失（裸 except / 静默吞）、圈复杂度过高、注释与实现不符 | 个人偏好（引号、空行、行宽）、架构选型、性能 |
| `perf_agent` | `qwen3.7-plus` | 循环内查询（N+1）、无界查询、重复 IO、热路径重计算、异步上下文中的同步阻塞 | 没有量级或 IO 次数证据的猜测 |

三个专家都只输出问题与文字建议，不下结论；`style` 与 `perf` 的提示词禁用 P0/P1，因此这两个维度不会导致阻断。系统提示在 [prompts/](file:///f:/DIffGuard/src/diffguard/prompts)。

## 状态字段

全局状态只有一份 `PRReviewState`，字段与写入方式如下（定义见 [state.py](file:///f:/DIffGuard/src/diffguard/state.py)）：

| 分组 | 字段 | 类型 | 写入方式 | 写入者 |
| --- | --- | --- | --- | --- |
| 输入 | `pr_title`、`diff` | `str` | 只读 | 入口一次性写入 |
| 输入 | `files` | `list[FileDiff]` | 覆盖写一次 | `parse_diff` |
| 候选 | `candidates` | `list[Issue]` | 覆盖写一次 | `static_scan` |
| 控制 | `dispatch` | `list[str]` | 覆盖写一次 | `supervisor` |
| 控制 | `steps` | `int` | 追加（`operator.add`，每次 +1） | 所有节点 |
| 结论 | `issues` | `list[Issue]` | 追加（`operator.add`） | `static_scan` + 三个专家 |
| 结论 | `expert_results` | `list[ExpertResult]` | 追加（`operator.add`） | 三个专家 |
| 结论 | `final_issues` | `list[Issue]` | 覆盖写一次 | **仅** `aggregate`（P0~P2 缺陷） |
| 结论 | `final_suggestions` | `list[Issue]` | 覆盖写一次 | **仅** `aggregate`（P3 建议，不参与定级） |
| 结论 | `final_verdict` | `str` | 覆盖写一次 | **仅** `aggregate` |
| 轨迹 | `trace` | `list[TraceEvent]` | 追加（`operator.add`） | 所有节点 |
| 出口 | `stats` | `dict[str, int]` | 覆盖写一次 | **仅** `aggregate` |
| 出口 | `summary` | `str` | 覆盖写一次 | **仅** `aggregate` |
| 出口 | `summary_source` | `str` | 覆盖写一次 | **仅** `aggregate` |

两条不变式：

- 带 reducer 的字段只能追加，不能替换。所以汇总结论放在 `final_*`，而不是覆写 `issues`。
- 无 reducer 的字段只有一个写入者；两个节点同时写会报并发写冲突。

## 工具清单

全部实现为同步 Python 函数。其中 4 个按方案分工表通过 MCP Server 对外暴露，图内部直接 import 调用，不经过 MCP。

| 工具 | 形式 | 实现 | 使用位置 | MCP |
| --- | --- | --- | --- | --- |
| diff 解析 | 纯函数（CPU 型，经 `to_thread`） | `tools/diff.py` | `parse_diff` 节点、MCP | `parse_diff` |
| 规则引擎 | 纯函数（正则） | `tools/rules.py` | `static_scan` 节点、MCP | `scan_rules` |
| 圈复杂度 | 纯函数（`ast` 模块） | `tools/ast_scan.py` | `static_scan` 节点、MCP | `scan_complexity` |
| 阻塞 IO 检测 | 纯函数（`ast` 模块） | `tools/ast_scan.py` | `static_scan` 节点、MCP | `scan_blocking_io` |
| 脱敏 | 纯函数 | `tools/redact.py` | 送审上下文、证据输出 | 否 |
| 上下文装配 | 节点内逻辑 | `nodes/experts.py` | 三个专家 | 否 |
| 模型调用 | `ChatOpenAI` + 结构化输出 | `nodes/experts.py` | 三个专家 | 否 |

## 去重与归并

规则和专家可能对同一个问题各报一条，汇总阶段按 `(文件, 起始行)` 归并，规则命中优先：

- **同一行上规则已命中**：模型在该行的发现整条丢弃。规则是确定性判定，同一份 diff 每次结果一致；模型只是拿到 diff 后的二次筛查。
- **规则之间按 `(文件, 起始行, rule_id)` 区分**：同一行上两条不同的规则各自成立，都保留，不因位置相同被合并。
- **模型之间同位置**：取置信度高的那条，平手保留先到的。
- **位置不同就不合并**，不做邻近行猜测。

为什么不再拿 `rule_id` 当键：候选清单确实进了上下文（`build_context` 末尾会附上本类别的候选，含 `rule_id`），模型也确实会复用——同一行、同一维度、判断一致时实测 3/3 都填回了候选的标识。但复用只在很窄的条件下成立：

| 条件 | 不成立时的后果 |
| --- | --- |
| 候选与模型同类别 | `build_context` 只喂本类别候选，跨维度的 `rule_id` 模型根本看不到 |
| 行号精确照抄 | 键里含行号，复用成功但写成 5 而非 6，照样撞不上 |
| 模型遵守命名约定 | 提示词要求了，但没有机制强制 |

第一条是主因。实测用例 `12_blocking_requests_async`，同一行 `requests.get(...)`（第 12 行）被三路同时报出：

```
perf      PERF_BLOCKING_IO_IN_ASYNC  app/notify.py:12   ← 有候选，复用了
security  SEC_LLM_FINDING            app/notify.py:12   ← 本类别无候选，只能自己命名
style     STY_LLM_FINDING            app/notify.py:12   ← 同上
```

同一个问题，三个 `rule_id`。按 `rule_id` 去重算出来三个键，三条全留；改成按位置后只剩一条。也就是说，`rule_id` 能否撞上取决于“候选是不是同类、行号抄得准不准、模型守不守约定”，这三件都不由代码控制，都在模型手里。

代价是模型若真在同一行发现了规则漏掉的**另一个**问题，这条会被吞掉。这是有意的取舍——模型只拿到 diff 片段，在同一行上复述已有问题的概率远高于发现新问题。被吞掉的条数记进 `stats.suppressed_llm`，不静默丢失。

`rule_id` 的取值规则：

| 模型写的 `rule_id` | 处理 |
| --- | --- |
| 已知规则名，且本次候选里有 | 保留 |
| 已知规则名，但本次候选里没有 | 退回 `<类别>_LLM_FINDING` |
| 形状不合法（小写、少于 4 字符等） | 退回 `<类别>_LLM_FINDING` |
| 形状合法但不是已知规则（如 `SEC_SSRF`） | 原样保留，不兜底 |

最后一行是有意的：模型报告规则库没覆盖的真实问题时，保留它自己的命名，报告里能看出具体风险类型。代价是这个 ID 游离在预定义集合之外，统计时会表现为只出现一次的条目。

去重键不再包含 `rule_id` 之后，模型写什么名字都不影响是否被合并——它只影响报告里显示成什么。命名的可读性归命名，重复消除归位置。

## 内置规则

规则只在新增行上运行，不调模型；产出的 `category` 决定候选进入哪个专家的上下文，不影响是否派发（三路始终全量）。

| 规则 | 维度 | 等级 | 触发条件 |
| --- | --- | --- | --- |
| `SEC_SQL_INJECTION` | 安全 | P0 | SQL 关键字与字符串拼接 / 格式化同现 |
| `SEC_HARDCODED_SECRET` | 安全 | P1 | 硬编码密钥、令牌、口令（证据自动脱敏） |
| `SEC_EVAL_EXEC` | 安全 | P1 | `eval` / `exec` / `shell=True` |
| `SEC_PICKLE_LOADS` | 安全 | P1 | 对不可信输入直接 `pickle.loads` |
| `SEC_PATH_TRAVERSAL` | 安全 | P1 | 外部输入直接参与路径拼接或读文件 |
| `SEC_WEAK_HASH` | 安全 | P2 | `md5` / `sha1` 用于口令或校验 |
| `PERF_LOOP_IN_QUERY` | 性能 | P2 | 循环体内逐条发起查询（N+1） |
| `PERF_BLOCKING_IO_IN_ASYNC` | 性能 | P2 | `async def` 内调用 `time.sleep`、`requests.*`、`httpx.*` 同步方法 |
| `PERF_RANGE_LEN` | 性能 | P3 | `for i in range(len(x))` |
| `STY_BARE_EXCEPT` | 规范 | P2 | 裸 `except:` |
| `STY_MUTABLE_DEFAULT_ARG` | 规范 | P2 | 可变对象作默认参数（`def f(x=[])`） |
| `STY_DEBUG_BREAKPOINT` | 规范 | P2 | 遗留的 `breakpoint()` / `pdb.set_trace()` |
| `STY_WILDCARD_IMPORT` | 规范 | P3 | `from x import *` |
| `STY_COMPLEX_FUNC` | 规范 | P3 | 函数圈复杂度超过阈值（默认 10），且本次改动触及该函数 |

`PERF_BLOCKING_IO_IN_ASYNC` 与 `STY_COMPLEX_FUNC` 走 AST，能判断「调用是否在异步函数内」「函数是否被本次改动触及」；其余为逐行正则。只报新增行，存量代码不会刷屏。

**构建产物不参与初筛。** 压缩后的 bundle 里到处是 SQL、`eval`、`path.join` 这类字面量，逐条报出来全是误报。所以两类文件会被整文件跳过：路径命中 `rules.skip_paths`（`*.min.js`、`*.lock`、`*/dist/*` 等），或新增行里有超过 `rules.max_line_chars`（默认 500）的长行。跳过的文件会写进报告的 `skipped_files`，结果页 E 节显示「规则初筛跳过 n 个文件」——沉默跳过会被读成「什么都没查出来」。

## 配置

`config/models.yaml` 集中管理模型与预算，代码里不出现模型名。

| 环境变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `DASHSCOPE_API_KEY` | 否 | — | 百炼密钥；缺失时只跑规则 |
| `DIFFGUARD_CONFIG` | 否 | `config/models.yaml` | 配置文件路径 |
| `DIFFGUARD__<分组>__<字段>` | 否 | — | 覆盖任意 YAML 节点，如 `DIFFGUARD__RULES__COMPLEXITY_THRESHOLD=8` |
| `DIFFGUARD__DATABASE__URL` | 否 | `sqlite+aiosqlite:///./data/diffguard.db` | 业务库 DSN，见下表；置空则完全不落库 |
| `DIFFGUARD__CHECKPOINT__URL` | 否 | 空（关闭） | 检查点库，libpq 串 `postgresql://…`；不是 SQLAlchemy 方言串 |
| `DIFFGUARD__STORE__URL` | 否 | 空（沿用 `CHECKPOINT__URL`） | 误报记忆库；留空即与检查点同库不同表，一般不用单独配 |
| `MYSQL_ROOT_PASSWORD` / `MYSQL_PASSWORD` / `PG_PASSWORD` | 否 | 占位符 | 只给 `docker-compose.yml` 用 |

常用参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `budget.per_agent_context_tokens` | `8000` | 单个专家的上下文上限，超出即裁剪代码块 |
| `budget.task_timeout_seconds` | `300` | 单个图的运行上限（秒），到点回 `504` |
| `service.max_concurrent_reviews` | `4` | 服务层同时运行的审查数，超出排队 |
| `service.review_timeout_seconds` | `300` | 整个请求的等待上限（含排队）；实际生效值取它与 `task_timeout_seconds + 30` 的较大者 |
| `service.disconnect_poll_seconds` | `2` | 客户端断开的探测间隔；越小发现越快，代价是更多空转 |
| `rules.complexity_threshold` | `10` | 圈复杂度阈值 |
| `rules.target_line_only` | `true` | 只对新增行报问题；设为 `false` 时连上下文行一起报 |
| `rules.skip_paths` | 见 `config/models.yaml` | 不参与规则初筛的路径 glob（`*.min.js`、`*.lock`、`*/dist/*` 等） |
| `rules.max_line_chars` | `500` | 单行超过该长度视为压缩/生成代码，整个文件跳过 |

业务库参数（`database.*`）：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `url` | `sqlite+aiosqlite:///./data/diffguard.db` | 本地零配置默认；Docker 里由 compose 注入 MySQL DSN |
| `auto_create` | `true` | 启动时建表；多副本部署应关掉改用迁移 |
| `store_diff` | `true` | 是否连同 diff 原文一起存；关掉省空间，但历史里看不到代码 |
| `pool_size` / `max_overflow` | `5` / `10` | 连接池；只对非 SQLite 生效 |
| `pool_recycle_seconds` | `1800` | 连接回收，避开 MySQL 的 `wait_timeout` |
| `echo` | `false` | 打印 SQL，排查用 |

检查点参数（`checkpoint.*`）：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `url` | 空（关闭） | `postgresql://user:pass@host:5432/db`；带 `+asyncpg` 之类方言后缀会被自动剥掉 |
| `auto_setup` | `true` | 启动时执行 `saver.setup()` 建 LangGraph 自带表；幂等 |
| `pool_size` | `5` | 连接池上限 |
| `connect_timeout_seconds` | `10` | 连不上时的等待上限，避免拖住启动 |

误报记忆参数（`store.*`）：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `url` | 空（沿用 `checkpoint.url`） | 与检查点同库不同表；单独配才需要填 |
| `auto_setup` | `true` | 启动时执行 `store.setup()` 建表；幂等 |
| `pool_size` | `3` | 连接池上限 |
| `connect_timeout_seconds` | `10` | 连不上时的等待上限 |
| `cache_ttl_seconds` | `30` | 指纹快照的进程内缓存；填 `0` 表示每次审查都读库 |

优先级：环境变量 > `config/models.yaml` > 代码默认值。

## 项目结构

```text
src/diffguard/
  cli.py            命令行入口（review 子命令、退出码）
  serve.py          服务启动器：显式指定事件循环（Windows 上必须）
  app.py            FastAPI 服务层（/health、/review、/reviews、/false-positives）
  persistence.py    业务库：SQLAlchemy 异步引擎 + review_runs 模型 + 存档读写
  checkpoint.py     检查点库：LangGraph 过程状态落 PostgreSQL（可关闭）
  falsepositives.py 误报记忆：LangGraph Store + 指纹计算与过滤（可关闭）
  mcp_server.py     MCP 工具服务（4 个 tool）
  graph.py          图编排：build_graph()、run_graph()、review()
  rounds.py         多轮结果的按位置投票合并（P0/P1 并集、P2/P3 多数票）
  state.py          全局状态契约与 reducer
  schemas.py        Issue / ExpertResult / Verdict / TraceEvent
  config.py         YAML + 环境变量配置
  models.py         模型构建与无密钥降级
  report.py         decide_verdict()、render_markdown()
  nodes/pipeline.py     解析、初筛、派发
  nodes/experts.py      三个专家 Agent
  nodes/aggregate.py    去重、定级、统计、生成用户评论
  tools/                diff 解析、规则库、AST 扫描、脱敏
  prompts/              三份专家系统提示 + 汇总评论提示（aggregate.md）
config/models.yaml  模型 ID、预算与阈值
tests/              单测与 fixture
eval/               标注集（30 用例 / 25 条标注）与评测脚本
web/                前端源码（React + Vite），构建产物落到 src/diffguard/web/
Dockerfile          两阶段镜像：Node 编前端 → Python 跑 uvicorn
docker-compose.yml  app + MySQL 8.4，含健康检查与启动顺序
```

## 接入 CI

```yaml
- run: git diff origin/main...HEAD > pr.patch
- run: uv sync
- run: uv run diffguard review --diff pr.patch --out review.md
```

阻断时退出码为 `2`，job 直接失败。需要把报告贴回 PR 时读 `review.md`，或加 `--json` 后解析 `issues`。

## 排障

| 症状 | 原因 | 解法 |
| --- | --- | --- |
| 结论恒为放行、`issues` 为空 | 未配置密钥，规则也未命中 | 检查 `DASHSCOPE_API_KEY`，用 `--json` 看 `trace` 是否进了专家节点 |
| 报 404 model not found | `models.yaml` 里的模型 ID 已下线 | 对照百炼模型页改 `models.<agent>.name` |
| 报告里出现 `<REDACTED>` | diff 含密钥，脱敏生效 | 预期行为，原文不会外发 |
| 本地退出码是 2 但 CI 没红 | 命令链吞了退出码 | 去掉 `\|\| true` 一类的兜底 |
| 改了 `config/models.yaml` 不生效 | 同名环境变量优先级更高 | 用 `DIFFGUARD__...` 统一覆盖，或先清空变量 |
| 专家 `status=error`，note 为「空响应」 | 思考型模型把预算耗在思考上，最终没发起 tool call | 给该模型设 `enable_thinking: false`（`qwen3.7-plus` 必设） |
| 回 `422`「内容不像 unified diff」 | 贴的是源码文件，不是 git diff 的输出 | `git diff > changes.patch`，或界面上点「载入示例 diff」看正确格式 |
| 回 `413`「超过 1 MB 上限」 | 送的是整仓 diff | 按目录或文件切：`git diff -- app/ > changes.patch`，分几次审 |
| 选文件后提示「看着是源码文件本身」 | 选中了 `.py` / `.js` 原件（改名成 `.patch` 也一样） | 同上，要的是 diff 输出而不是源码 |
| `/health` 里 `checkpoint.enabled` 为 `false`，`error` 含 `PoolTimeout` | 在 Windows 上用 `uvicorn diffguard.app:app` 起的服务，uvicorn 硬给了 ProactorEventLoop，psycopg 不接受 | 改用 `uv run diffguard-serve --port 8000`，它显式给 Selector 循环 |
| 日志刷 `unregistered type ... from checkpoint` | 状态的 serde 没有该类型的允许项 | 已在内置类型上声明；新增自定义类型时补进 `checkpoint._serde()` |

## 评测

`eval/` 是标注集与评测脚本：30 个用例，25 条标注，5 个误报对照（干净代码，期望全空）。

| 类型 | 覆盖 | 数量 | 规则能否抓到 |
| --- | --- | --- | --- |
| 安全 | SQL 拼接 / f-string、硬编码 Key / 口令、`eval`、`shell=True`、pickle、`yaml.load`、MD5、路径穿越 | 10 | 能 |
| 性能 | N+1（原生 SQL / ORM）、阻塞 IO（requests / httpx / time.sleep）、`range(len())` | 6 | 能 |
| 规范 | 裸 except、可变默认参数、调试断点、通配符导入、圈复杂度 | 5 | 能 |
| 规则盲区 | 明文口令入日志、静默吞异常、`%` 拼接 SQL、`os.popen` 命令拼接 | 4 | 不能 |
| 误报对照 | 参数化查询、`httpx.AsyncClient`、文本工具重构、dict 循环、单测 | 5 | 应全空 |

用例不是手写的：`eval/build_cases.py` 用真实 git 仓库生成 diff，标注行号由 `anchor` 子串反查，避免手工计数导致的行号漂移。调整用例后重新生成即可，不要手改 `diff.patch`。

```bash
uv run python eval/build_cases.py            # 重新生成 30 个用例
uv run python eval/run_eval.py               # LLM 链路 + 规则基线
uv run python eval/run_eval.py --rules-only  # 只跑规则
```

每次运行都会在 `eval/results/` 下写一个带时间戳的 JSON，作为基线快照的 `eval/results/baseline.json` 入库，其余时间戳文件在 `.gitignore` 中忽略，避免每次跑完都产生工作区噪音。

指标口径，对外只报五项：

- **召回率**：标注问题中，被报告以「同文件 + 行号 ±2 + 同类别」命中的比例。缺陷与建议**都算**——分层是为了展示，不该因为把问题降级成 P3 就白丢一次命中
- **结论准确率**：每个用例审完只落一个三档结论（`P0` 或有 `P1` → `block`；有 `P2` → `comment`；否则 `pass`，见 `report.decide_verdict`），该档位与标注的 `expect_verdict` 相同即算一次。分母是**用例数**（30），不是标注条数也不是报告条数——一个用例里错 10 条和错 1 条同样只扣一票；`P3` 不影响定级，多报建议不改变这一档
- **缺陷准确率（主指标）**：报告里 P0~P2 的条数中能对上标注的比例，纯报告侧口径（分子分母同源）。P3 建议不进这个分母——命名、注释这类问题的对错取决于团队约定，混进来会让指标失真，也会激励模型少说话换取高分
- **幻觉率**：被引用锚定拦下的条数 / 模型产出的总条数。拦下条件是 `evidence` 对不上本次新增的任何一行代码，或对上了但自报行号偏出 5 行以上
- **建议占比**：P3 条数 / 报告总数，衡量报告有多吵，不参与前四项

工程指标另列，不参与模型效果对比：降级率（三个专家中 `status=error` 的比例）、平均耗时。

分层只看严重度，不看来源：规则自己也产 P3（`PERF_RANGE_LEN`、`STY_WILDCARD_IMPORT`、`STY_COMPLEX_FUNC`），它们和模型的 P3 一样进 `suggestions`，不参与缺陷准确率。规则基线的 `14`/`20`/`21` 三个用例因此是「命中 1/1、缺陷 0/0、建议 1」。

2026-11-29 基线（`qwen3.7-max` / `qwen3.8-flash` / `qwen3.7-plus`，均关闭思考）：

| 指标 | 规则基线 | LLM 链路 |
| --- | --- | --- |
| 召回率 | 0.840（21/25） | **1.000（25/25）** |
| 结论准确率 | 0.833（25/30） | **0.933（28/30）** |
| 缺陷准确率 | **0.947（18/19）** | 0.676（23/34） |
| 幻觉率 | — | 0.043（3/69） |
| 建议占比 | 0.136（3/22） | 0.277（13/47） |

工程指标：降级率 0.000 / 平均耗时 8 ms（规则）、6.8 s（LLM）。

三个可读结论：

1. **模型的增量仍然集中在规则的结构性盲区。** 4 个规则盲区用例（22/23/24/25）全部命中，召回率 1.000。这 4 条分别依赖：口令落日志的风险语义、`except Exception: pass` 的吞异常模式、`%` 拼接 SQL、`os.popen` 的命令拼接——都不是正则能稳定覆盖的。
2. **分层把噪音挪出了主列表。** 报告从 68 条降到 47 条：主列表 34 条缺陷、13 条建议。缺陷准确率从 0.385（P3 混算时）提到 0.676，同时召回率与结论准确率都没掉。剩下的 11 条缺陷误报全部是 P2，且几乎都是模型把"建议"标成了 P2（例如 `02` 的重复查询、`11` 的两条风格意见），属于定级偏松而非定位错误。
3. **引用锚定拦下了 3 条（4.3%）**，`27_clean_async_client` 里那条 SSRF 误判不再出现；仍有两处结论判错：`26_clean_param_query` 因模型把"连接未用 `with`"标成 P2 而升为评论，`29_clean_dict_loop` 是规则把 `dict.get()` 当成 N+1（模型删不掉规则命中，见「限制」）。

按用例类型的噪音分布：`vuln` 9、`perf` 4、`llm_only` 5、`clean` 3、`style` 0。`style` 类用例已经清零——规则在那几行命中的，模型复述被位置归并折叠；模型自己也不再对命名、可读性额外输出。

### 多轮审查（`--rounds 3`，可选）

```bash
uv run diffguard review --diff pr.patch --rounds 3     # 命令行
uv run python eval/run_eval.py --rounds 3              # 评测：同时输出单轮/并集/多数票三种口径
curl -X POST localhost:8000/review -d '{"diff": "...", "rounds": 3}'   # HTTP
```

多轮并行执行，再按「文件 + 行号 + 类别」投票合并。聚合规则按严重度分开：

| 条目 | 规则 | 理由 |
| --- | --- | --- |
| 规则命中 | 直接保留 | 确定性输出，每轮一致，不参与投票 |
| P0 / P1 | 任一轮报了就算（并集） | 漏放的代价远高于多报一次 |
| P2 / P3 | 至少 ⌈n/2⌉ 轮报了才算（多数票） | 摇摆不定的判断不该进报告 |

不提供 2 轮：两轮分歧时是 1:1，没有多数，只能退化成"全进"（等价并集）或"全丢"（等价交集），两种都比 3 轮差。

2026-11-29 实测（30 用例、三轮并行、同一份提示词）：

| 口径 | 召回率 | 缺陷准确率 | 建议条数 | 结论准确率 | 单轮耗时 | 墙钟 |
| --- | --- | --- | --- | --- | --- | --- |
| 单轮（默认） | **1.000（25/25）** | **0.639（23/36）** | 12 | 0.900 | 7.1 s | 7.5 s |
| 3 轮多数票 | **1.000（25/25）** | 0.622（23/37） | **8** | 0.900 | — | 7.5 s |
| 3 轮并集 | **1.000（25/25）** | 0.561（23/41） | 18 | 0.900 | — | 7.5 s |
| 规则基线 | 0.840（21/25） | 0.947（18/19） | 3 | 0.833 | 8 ms | 8 ms |

「单轮耗时」是三轮并发时**每一轮各自的耗时**（`round_latency_ms`），不是独立运行时的延迟；「墙钟」是用户实际等待时间。三轮口径下三个视图共享同一次运行，所以单轮列的 7.1 s 与墙钟列的 7.5 s 差 0.4 s，就是并发带来的劣化。

四条结论：

1. **多轮只提召回，不提缺陷准确率。** 逐位置统计（上一轮同样的 3×30 实验）：39 条缺陷里 36 条（92%）三轮全部复现，投票对它们零作用；只有 3 条被投票改变，其中 1 条真、2 条假，净效果是准确率略降。
2. **投票删不掉系统性偏差。** `26_clean_param_query` 三轮给出几乎逐字相同的判断（"连接未使用上下文管理"），因为它源自提示词的固定倾向——采样次数再多也照报。投票能筛掉的只有"这轮想到、下轮忘了"的随机项。
3. **P3 是唯一稳定受益的通道。** 建议从 12 条降到 8 条（占比 0.250 → 0.178），报告更干净；这也是多数票对报告体感的实际贡献。
4. **延迟近似不变，成本 ×3。** 三轮并行，墙钟只比单轮多 0.4 s（+6%）——LLM 调用是 I/O 等待，并发不叠加时间；代价是三倍 token，不是三倍延迟。并集口径明显更差（缺陷 41 条、准确率 0.561），所以并集只给 P0/P1 用。

单轮数字本身有波动：同一配置两次运行，缺陷准确率分别是 0.611 与 0.639，召回一次 24/25、一次 25/25。**多轮的首要价值是压住这种波动**，而不是把指标刷高。

因此默认仍是单轮；多轮的定位是**降低同一份 diff 两次审查结果不一致的概率**，不是提高判断准确率。要提准确率得动提示词边界与标注口径，见「限制」。

## 限制

- M1 以单轮审查为主，`--rounds 3` 提供可选的投票合并；不做跨文件数据流分析。
- `verdict` 始终是确定性代码计算；用户评论（`summary`）由模型生成，模型失败时降级为代码摘要，不影响结论。评语里若出现与结论相反的表态（`block` 时说"可以合并"、`pass` 时说"必须阻断"），会被词表护栏丢弃并降级，`summary_source` 标记为 `fallback_rejected`。
- 专家对静态候选的「否定」不会移除该条命中：候选在 `static_scan` 阶段已写入 `issues`。
- 报告分两条通道：`issues`（P0~P2 缺陷）与 `suggestions`（P3 建议）。P3 不影响 `verdict`，也不进缺陷准确率。模型如果把建议标成 P2，会污染缺陷通道——当前 11 条缺陷误报里多数属于定级偏松，不是定位错误。
- 引用锚定是硬闸门：`evidence` 必须逐字对上本次新增的某一行，且自报行号与锚定行相差不超过 5 行，否则整条丢弃（计入 `dropped_ungrounded`）。代价是模型只写概括、不抄原文时，真问题也会被丢掉——宁可丢一条没定位到代码的发现，也不放一条编造的进来。
- 去重按 `(文件, 行号)` 归并：模型在规则已命中的行上再报一条会被丢弃，被丢弃条数见 `stats.suppressed_llm`。若同一行真有两个不同问题，模型那条救不回来——只能靠规则自身覆盖同一行上的第二个问题。
- 规则 N+1 检测按文本模式匹配「循环体内出现查询调用」，`.get(` 与 `.filter(` 都在模式内，因此字典 `.get()` 会被误判为查询（用例 `29_clean_dict_loop`）。修法是改走 AST 判断调用接收者，而非放宽或收紧正则。
- 服务层只有并发限流，没有鉴权，只应监听内网或置于反向代理之后。
- 评测集 30 例、单次运行，指标用来看方向与回归，不足以作为对外 SLA；门禁侧的误报率上限在 M2 落地。

## 许可证

内部项目，暂未附带开源许可证。
