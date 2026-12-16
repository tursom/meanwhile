# Story Engine Server v1

Web：[世界工作台与能力覆盖](STUDIO.md) · [可选模型、数据范围与配置](ASSISTANT.md)。

设计草案：[多用户与个人数据隔离](MULTI_USER.md) · [集群与节点互联](CLUSTER.md)。当前版本仍使用实例级令牌，运行于单机单进程，不提供用户间隔离或集群能力。

在项目根目录启动 `./admin/start.sh`（Linux）或 `.\admin\start.ps1`（Windows）。服务前台运行，Ctrl+C 停止。管理台 http://127.0.0.1:8765/ ，交互文档 `/docs`，机器可读契约 `/openapi.json`。默认只允许本机访问。无需启动第二个 Admin 后端。

## 安装与验证

已有虚拟环境、前端产物和客户端时可跳过构建。新环境使用 Python 3.14（含 `compression.zstd`）、Go 1.22+、Node.js 及 npm。

### Windows 启动与验证

先按[Windows 初始化](../README.md#windows-初始化)准备 `admin\.venv`、`admin\dist` 和 `client\story.exe`。PowerShell 5.1 / 7 可从任意目录运行 `& 'C:\My Projects\Meanwhile\admin\start.ps1'`。脚本继承当前进程的配置，不激活或创建环境。若策略不允许执行脚本，从**项目根目录**直接运行等价命令，无需更改执行策略：

```powershell
& '.\admin\.venv\Scripts\python.exe' -X utf8 -B -m story_server
```

默认 TCP 端口为 `8765`。若已占用，在两个新窗口进入项目根目录，改用同一个空闲端口，例如：

```powershell
# 窗口 A：服务端，只监听本机
$env:STORY_HOST = '127.0.0.1'
$env:STORY_PORT = '18765'
.\admin\start.ps1
```

```powershell
# 窗口 B：客户端，示例假定本机免认证
$env:STORY_URL = 'http://127.0.0.1:18765'
Invoke-RestMethod -Uri "$env:STORY_URL/api/v1/system/status"
.\client\story.exe --json list
```

`STORY_URL` 是客户端基址，不含 `/api/v1`；也可在命令前传 `--url`。已启用认证时，状态接口需管理令牌，Go 列档从 `STORY_TOKEN` 读取令牌。预演、提交与失败恢复见[客户端说明](../client/README.md)和[PowerShell 草稿示例](../engine/README.md#windows-离线-cli)。

### Linux 启动与验证

也可直接运行 `admin/.venv/bin/python -B -m story_server`。

```sh
python3 -m venv --copies admin/.venv
admin/.venv/bin/python -m pip install ./native -r admin/requirements.txt
npm --prefix admin/frontend ci
npm --prefix admin/frontend run build
CGO_ENABLED=0 go -C client build -trimpath -ldflags='-s -w' -o story .
./admin/start.sh
```

另一终端执行 `client/story list`、`client/story context '关键词'`。显式传档名和分支可以省去每次查询当前档的开销。提交、预演、重新生成及失败恢复见 [客户端说明](../client/README.md)。

```sh
go -C client test ./...
admin/.venv/bin/python -B -m unittest story_server.test_http story_server.test_casting
admin/.venv/bin/python -B -m unittest discover -s admin
engine/.venv/bin/python -B -m unittest discover -s engine
```

## 接口和权限

- `STORY_HOST`、`STORY_PORT` 设置 TCP 监听地址和端口，默认 `127.0.0.1:8765`。无令牌时限制本机 Host、来源和对端。默认模式信任本机用户；共享主机也应配置令牌。
- 管理台、事件流和游戏接口只使用 `/api/v1/` 前缀。`/api` 和旧版 `/api/...` 地址返回 JSON 404，不要求登录，也不回退到管理台首页。
- `STORY_ADMIN_TOKEN` 提供管理权限。另设不同的 `STORY_TOKEN` 作为游戏令牌，可列档、使用下述三条游戏接口、预演创世和查创世历史。**只设置 `STORY_TOKEN` 时它仍兼任管理员，但不能写入创世操作**。管理页面按提示输入，不写本地存储。令牌通过 `Authorization: Bearer …` 发送。游戏令牌可查看所有档的叙述者私密信息，不是玩家级或按档隔离的授权。
- 创世写入需独立的 `STORY_AUTHOR_TOKEN` 或 `STORY_ADMIN_TOKEN`，与 `STORY_TOKEN` 相同的值一律拒绝写入，即使是回执重放。独立的创世令牌只授权下述三条创世接口，不授予列档、提交普通回合或管理权限。单设创世令牌也会开启认证，其他接口将不可用。建议分设游戏、管理和创世令牌，只向负责确认的可信进程提供写令牌。
- 远程访问必须配置令牌，使用 HTTPS 反向代理，阻止公网直连 HTTP 后端；在代理限制请求体、连接数并关闭日志中的查询参数、凭据和 SSE 缓冲。不要把本机免认证服务经代理公开。配置变化后重启服务。
- 管理：见[资源、故事与存档](#资源故事与存档)。`GET /api/v1/system/status` 返回进程运行时间、最近 1024 个 API 响应头耗时的 P95 及缓存计数。`GET /api/v1/events` 是 SSE，连接时发送 `ready`，本进程写成功后发送可合并的 `changed`，客户端重新拉取数据。不是持久消息队列，离线写入或别的进程不会直接广播。
- 游戏：前缀 `/api/v1/saves/{档名}/branches/{分支名}`。`GET /context?keywords=...` 取得 `version`、`node`、`step`、`branch`、`save` 和与 CLI 同格式的 `text`。`POST /query` 只允许查询白名单，不执行 shell、不读客户端指定的服务端文件。`POST /turns` 传 JSON，`turn` 为原引擎[单步契约](../engine/README.md#单步格式虚构示例不属于任何存档)：

```json
{
  "version": "0123456789abcdef",
  "request_id": "a1b6c093-acde-472e-9ae2-d669d4a5a467",
  "turn": {"input": "等一会儿", "narration": "雨声稍歇。", "minutes": 1}
}
```

`POST /turns` 成功后，`rendered` 是服务端生成的[完整回合](../engine/VIEWS.md)，包含可能的结算提示，不含版本行。`text` 另带首行版本信息。不要用提交草稿重组正文。`POST /query` 支持 `views`，例如 `{"command":"views","args":["describe","ui.Turn"]}`。

`GET /context` 可传 `mode=full|turn|delta` 和 `since=上次cursor`。响应 `mode` 为实际模式，`cursor` 是下一次读取的凭据。`since` 可追加 `:上次提交返回的新版本` 确认已读该轮正文。服务端不保存会话缓存，无法复用时返回完整上下文。`POST /query` 的 `graph preview` 支持 `--brief`，详细语义见[连续游玩的上下文](../engine/README.md#连续游玩的上下文)。

每次正式提交使用新 ID。事务内先查该档的请求回执，再校验版本、结算、追加节点并写回执。相同 ID 和内容返回原结果和 `Idempotency-Replayed: true`，即使之后已经撤销也不会再追加。原结果不代表最新进度。复用 ID 提交不同内容、版本过时或再生成目标重名返回 409，需重新核对。管理写接口不具备回合幂等保证。重新生成用 `GET /context?regenerate=true` 获取专用版本，再按原输入提交 `regenerate` 新分支名，不自动切换全局分支。

导演推演由用户的 Agent 执行。`POST /query` 传 `{"command":"graph","args":["preview","--director"],"draft":{"input":"等一会儿","minutes":10}}`，解析 `text` 中的版本及任务。答复随 `POST /turns` 的 `turn.simulation.director_replies` 提交；工作流程与约束见[导演交互协议](../engine/SIMULATION.md#用户-agent-推演)。不需要服务器模型凭据或长连接。

## 资源、故事与存档

以下路径以 `/api/v1` 为前缀。游戏令牌可以列档，其余操作需要管理权限。[内置包和玩家包](../engine/LOCAL_PACKAGES.md)统一经资源接口编辑。故事查询、创角问卷和选角预览不修改资源或存档。

| 接口 | 用途 |
|---|---|
| `GET /resources` | 读取全库 `revision`、原始清单 `manifests`（含 `origin: builtin/player` 和 `namespace`，内置为 `null`）、展开的 `packages` 与 `resources`、正反引用 `references` 与 `referenced_by`、校验结果 `validation` |
| `POST /resources` | 传 `revision`、`name`，离线生成永久包 UUID 及唯一运行名，在 `player_content/` 创建 v2 包，返回新资源库 |
| `POST /workshop/local/preview` | 本机清单和外部文件的组合预览，返回依赖冲突、可选绑定和计划。解决冲突后用 `POST /workshop/plans/{plan_id}/apply` 启用，见[工坊说明](../workshop/README.md) |
| `POST /resources/{package_id}/validate` | 将草稿代入已有包校验全库，不写盘、不发 `changed` |
| `PUT /resources/{package_id}` | 校验并保存已有包，返回更新后的资源库 |
| `GET /stories` | 返回 `items`，含故事短名 `id`、世界、默认起点、配置和校验结果 |
| `GET /stories/{story_id}/form` | 按故事短名查询问卷，可传 `start`、`player`，不建档 |
| `GET /stories/{story_id}/casting?start=…` | 选角选项：人物卡 `cards`、角色位 `slots`、创角实例 `initial_control`、场景 `scenes`；可省略起点 |
| `POST /stories/{story_id}/casting/preview` | 只读预览；请求体可传 `start`、`player`、`answers`、`seed`、`casting` 或 `preset`，默认传 `{}` |
| `GET /casting-presets`、`POST /casting-presets`、`DELETE /casting-presets/{name}` | 列出、保存、删除本机选角预设，均返回 `{"presets":{"预设名":选角配置}}` |
| `GET /saves`、`POST /saves/new` | 列档、建档；建档必填 `name`、`story_id`，可传上述预览参数及 `switch_to`、`control` |
| `GET /saves/{name}`、`GET /saves/{name}/nodes/{node_id}`、`GET /saves/{name}/diff?left=7&right=8` | 读取存档详情、节点或差异 |
| `POST /saves/{name}/…`、`DELETE /saves/{name}` | 分别用 `switch`、`checkout`、`fork`、`tag`、`undo`、`copy`、`control` 管理进度；删除整档不可撤销 |

资源校验和保存使用相同请求体：传入 `GET /resources` 返回的 `revision`，再二选一提交整份 YAML 字符串 `raw` 或单个完整 `resource` 对象。新增单个资源时附 `create: true`。编辑以原始声明为准，不把继承和默认值展开后的结果写回。全库版本冲突返回 409，保留草稿并重新读取、核对。`revision` 不是存档回合的 `version`。详见[资源清单格式](../engine/RESOURCE_FORMAT.md)。

例如 `GET /api/v1/stories/old-town/form?start=初遇&player=shared.tursom`。`player` 取问卷 `templates` 中的人物资源限定 ID，范围限于故事包及其依赖，默认取 `cast[initial_control]`。建档沿用问卷的故事短名、起点和人物资源；另传 `control: "anna"` 才指定初始接管实例，问卷仍应用于创角实例 `tursom`。见[创角流程](../engine/README.md#新开局与角色创建)。

### 选角与本机预设

预览和建档都可直接传 `casting` 对象，或用 `preset` 字符串指定本机预设名。两者同时指定返回 400；都不传则沿用故事原班人物。`casting` 不接受文件路径。预览返回 `cast`（按实例 ID 索引，含 `name`、`card` 和可为 `null` 的 `occupation`、`scene`、`age_years`）、`warnings` 字符串数组和整数 `seed`。要复现随机结果，建档时带回预览的 `seed`，保持故事、起点、创角参数、选角内容和资源一致。预设在每次请求时读取，预览不会锁定预设。

例如，依次请求 `POST /casting-presets`、`POST /stories/daycare/casting/preview`、`POST /saves/new`，让 `shared.anna` 扮演 `teacher`，建档后不切换当前档：

```jsonl
{"name":"替班","casting":{"replace":{"teacher":{"card":"shared.anna"}}}}
{"preset":"替班","seed":42}
{"name":"雨后","story_id":"daycare","preset":"替班","seed":42,"switch_to":false}
```

`casting` 的字段均可省略：`replace` 和 `add` 按实例 ID 映射到选角条目，`remove` 是实例 ID 数组，`relationships` 用有方向的 `a->b` 映射到关系描述。条目用 `card`（人物资源限定 ID）或 `pool`（不重复的候选 ID 数组）二选一，可传 `adaptation`（`original`、`role`、`custom`）、`name`、`occupation`、`scene`、`relation`、`supplement`。追加人物可指定 `arrival`：默认 `immediate`，`delayed` 需正整数分钟 `after`，`trigger` 需条件文本 `trigger`，也可用 `natural`。例如 `{"casting":{"add":{"friend":{"card":"shared.anna"}}}}`。

`casting.control` 指定玩家实例，可替换原创角位或扮演新增人物。预览返回 `controlled_id`。`casting.initial` 传开局数据改动。只在预览请求顶层加 `"inspect":true` 才返回可编辑的 `initial`，含档案私密信息；不可作为建档参数。见[自由选角与初值](../engine/CASTING.md)。

`casting.packages` 为额外加载的本机资源包 ID 列表，如 `["magic_ui","demo"]`。选角查询的 `packages` 给出本机可选包、版本、依赖和故事自带项。预览返回实际装配的包名到版本的映射，含自动解析的间接依赖。

预设与 CLI 共用本机 `saves/casting-presets.json`，独立于存档；写入使用独立文件锁和原子替换，文件上限 4 MiB。保存时提交 `name` 和 `casting`，同名返回 409，确认覆盖再加 `"overwrite":true`。名称限 1 至 48 个字，可用文字、数字、下划线、短横线和内部空格，删除时按单个 URL 路径段编码。引用或删除不存在的预设返回 404。保存只校验配置结构，跨故事复用前请按目标故事预览，核对实例、卡片和场景是否适用。覆盖或删除预设不会改变已有档。

## 创世权

与游戏相同，以 `/api/v1/saves/{档名}/branches/{分支名}` 为前缀；只操作路径指定的分支，不能经通用 `/query` 调用。响应包含 `save`、`branch`、`node`、`step`、`version`、引擎输出 `text` 及其他操作结果。

1. `POST /author/preview` 只读，传下方 JSON。返回当前分支 `version`（16 位小写十六进制）及绑定版本、操作的 `approval`（64 位小写十六进制）。
2. 向用户展示目标和预演结果，**用户确认后**才可另发 `POST /author/apply`。请求体在原 `draft` 同级增加 `version`、`approval` 和新的 `request_id`（1–128 个字母、数字或 `_.:-`）。本机免令牌也必须显式传入确认摘要。摘要是内容校验值，不能代替写权限或用户同意。更改草稿或版本后须重新预演和确认。
3. `GET /author/history?limit=20` 只查本线创世历史，不传草稿。`limit` 默认 20，范围 1 至 100。

```json
{"draft":{"intent":"让天气放晴","operations":[{"op":"status","id":"test","target":"world","label":"晴朗"}]}}
```

`apply` 与普通回合共用每档的事务回执表。同一 ID、同分支、同版本、同摘要和草稿返回原回执；跨接口、不同分支或修改参数复用 ID 返回 409。只有首次成功写入触发 SSE `changed`，预演、历史和幂等重放均不触发。结果不明先核对原分支历史，再决定是否用原 ID 原参数重发。见 [Go 客户端](../client/README.md#创世权)。

## 变换结果与部件

游戏接口 `POST /query` 示例（各行是独立请求）：

```jsonl
{"command":"graph","args":["outcomes","--ref","character:anna","--limit","5"]}
{"command":"graph","args":["outcomes","--ref","node:dial","--generation","2","--role","part"]}
{"command":"graph","args":["--node","7","outcomes","--role","actor","--id","rent"]}
{"command":"graph","args":["--step","3","parts","character:anna"]}
```

响应的 `text` 是 JSON 数组。`outcomes` 从所选节点沿祖先链倒查已记录的结果，不重放动作；每条附加 `node`、`step`。`parts` 只查该节点的部件树。两者都不接受 `draft`、`--slot` 或观察者参数。定位、筛选和顺序见[客户端说明](../client/README.md#变换结果与部件)。

`--generation` 只匹配动作发生时同一角色的 `roles` 引用和 `generations` 代次。缺少 `--ref` 或代次不是正整数时返回 400。只传 `--ref` 时跨代查询。无实际主体的 `external` 在 `generations` 中没有对应键，按代次筛选不会命中。

动作请求放在预演的 `draft.actions` 或提交的 `turn.actions`。每个动作可用 `expected_generations`（角色名 → 正整数）校验已有实例的代次，例如 `"expected_generations":{"actor":1}`。`graph preview`（包括 `--brief`，不含仅领取任务的 `--director`）在 `text` 的 JSON 中返回 `outcomes`；`POST /turns` 成功回执顶层返回 `outcomes`，重试复用原回执。每条含 `id`、`type`、`at`、`roles`、`generations`、`params`、`effects`、`captured`，不可作为输入提交。

管理台「存档与故事线 → 变换结果」按 `snapshot.turn.outcomes` 展示动作发生时各角色的代次。展开节点代次表可查看 `snapshot.generations`（实例引用 → 最后代次，含已删除的引用）。完整记录和部件查询仅供叙述者核对，不自动进入人物感知、面板或正文。`GET /context` 不展开代次表、固定声明 `rewrites`、动作请求和结果明细。

## 类型反射

用游戏令牌向 `POST /api/v1/saves/{档名}/branches/{分支名}/query` 发送只读查询，例如：

```json
{"command":"types","args":["--step","0","describe","std.Percentage"]}
```

与 `graph` 一样，档名、分支只从路径读取。`args` 可先传 `--step`、`--node`、`--tag` 之一及其值，再传 `list` 或 `describe|dependencies|usages` 和限定 ID。不接受 `--slot`、`draft`；未知 ID 返回 400。响应的 `text` 是 [JSON 查询结果](../client/README.md#类型反射)，`kind` 为 `type`、`property`、`component`、`node`、`edge` 或 `struct`。`digest` 来自所选节点的类型注册表，不替代 `version`。

`GET /context` 的完整、复用和增量模式均省略 `definitions` 和图类型声明，保留按主体引用组织的局部组件值。反射查询不改变分支头、版本或游标。

## v13 数据契约

- SQLite `user_version` 必须等于 `timeline.DB_VERSION`（10）。管理台列表对版本不符的档标明错误，不读取分支头或摘要。服务拒绝旧库，不补表、不提供迁移；不能只修改版本号。
- 建档时统一创建存档 UUID、分支修订表和回合回执表 `turn_receipts`。复制存档会分配新 UUID，不复制原档回执。
- 快照 `schema_version` 为 `13`，规则包使用 `story.rules/2`。人物档案由人物资源构造，`by_origin` 键统一为 `故事短名:起点`，例如 `old-town:春节`。
- 开档时锁定 `resources.catalog`，包含故事、世界及依赖包的资源和世界书。资源库修改不会刷新已有存档。`GET /context` 的上下文使用锁定内容，资源摘要含包版本、各实例可请求的动作及事件。回合顶层 `invoke` 与图变换 `actions` 分开，预演核对 `resource_events`、`rule_effects`。详见[资源运行时](../engine/RESOURCE_RUNTIME.md)。

## 运行边界

当前为单机单进程。`Gameplay` 依赖 `GameRepository`，本地实现 `SQLiteRepository` 复用 `story.execute` 和 Native 时间线，显式分支不切换 `CURRENT` 或活动分支。对外仍按档名寻址，不能把档名用作跨租户唯一 ID。

普通游戏请求只在打开存档和发布时使用目录锁。读请求固定本次请求的存档目录记录与可见节点、回执；图计算和渲染期间不占 SQLite 写锁，其他请求可以读到最近已提交的版本。写请求先在内存暂存节点、分支和回执，再检查文件身份和数据库版本并原子发布。相同 ID 和摘要重放原回执；相同分支的竞争写入、同 ID 异摘要或文件被替换返回 409。其他分支先占用节点号时，普通确定性操作在原分支版本未变的前提下最多重算两次。绑定回合不自动重跑推理。归档、复制和冷档解压等文件维护仍可能短暂阻塞其他存档的打开或发布。

`STORY_COMPUTE_WORKERS` 控制每个应用事件循环中普通回合、图查询、工作台图与预演、创世预演和应用的并发数。可设 1 至 32，默认取可用 CPU 数减 1，限制在 1 至 8。超过上限的重任务异步排队，不占用普通读取的线程配额。状态和 SSE 不经过这条队列。修改配置或更新 Native 扩展后需要重启 Story 服务；这不是多进程或负载均衡配置。

服务检查 `content/*/package.yaml` 和 `player_content/*/package.yaml` 的变化并使资源库、故事和世界缓存失效；原生类型模块变化需重启。资源编辑由 `admin/resource_library.py` 处理，故事查询和存档管理由 `admin/engine_bridge.py` 处理。现阶段不持有跨请求的活动快照或 SQLite 长连接，SQLite 事务是权威状态。更换数据库时需同时适配管理操作和游戏读写、保留分支版本及请求去重语义。多机部署还需共享事务存储、跨实例配置及事件分发和用户授权；不能通过增加 Uvicorn worker 或共享 SQLite 文件获得这些能力。
