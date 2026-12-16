# Story Engine Server v1

Web：[世界工作台与能力覆盖](STUDIO.md) · [可选模型、数据范围与配置](ASSISTANT.md)。

单机、单进程、每个账号独立存档和个人资源库。参见[用户与权限设计](MULTI_USER.md)；[集群与节点互联](CLUSTER.md)仍为设计。**破坏性升级**：用新的空私有目录部署，重新构建 Web 和 CLI；不导入或删除旧 `saves/`、`player_content/` 和工坊数据，不支持旧实例令牌。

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
# 窗口 B：客户端，示例使用本机自动登录
$env:STORY_URL = 'http://127.0.0.1:18765'
Invoke-RestMethod -Uri "$env:STORY_URL/api/v1/auth/config"
.\client\story.exe --json list
```

`STORY_URL` 是客户端基址，不含 `/api/v1`；也可在命令前传 `--url`。预演、提交与失败恢复见[客户端说明](../client/README.md)和[PowerShell 草稿示例](../engine/README.md#windows-离线-cli)。

### Linux 启动与验证

也可直接运行 `admin/.venv/bin/python -B -m story_server`。

```sh
python3 -m venv --copies admin/.venv
admin/.venv/bin/python -m pip install ./native -r admin/requirements-test.txt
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

## 初始化与切换

`STORY_DATA_DIR` 默认 `~/.local/share/meanwhile`，必须在仓库外，Unix 下仅服务账号可访问（目录 `0700`）。部署前检查公共 `content/`。默认 `STORY_MODE=single`，空目录首次启动初始化管理员；Web 和 CLI 通过本机入口取得短期会话。**同机进程也可能登录管理员**，不可信主机或 Agent 请用 `multi` 并隔离服务账号、终端和环境变量。

首次使用多用户模式，在项目根目录执行（Windows 使用 `admin\.venv\Scripts\python.exe` 和 `$env:`）：

```sh
export STORY_DATA_DIR="$HOME/.local/share/meanwhile-accounts"
export STORY_MODE=multi
admin/.venv/bin/python -m story_server.accounts init --login admin
./admin/start.sh
```

密码只在终端交互输入。登录管理台创建普通用户，私下交付一次性激活码（24 小时）。默认关闭公开注册；显式设置 `STORY_OPEN_SIGNUP=1` 才开放。后续重启保留相同环境，不再执行 `init`。

新版 `single` 切换到 `multi`：停止所有服务和离线命令，保留原 `STORY_DATA_DIR`，核对公共资源，再执行 `STORY_MODE=single admin/.venv/bin/python -m story_server.accounts switch-mode multi --public-reviewed`，按提示设密或验证密码。设置 `STORY_MODE=multi` 后启动。账号 ID 和个人目录不变，全部会话和令牌失效。反向切换 `switch-mode single` 要求从未开通过其他账号。管理员首次设密用 `set-password`，忘密用 `recover-admin`，均须停服。

`STORY_FEATURES` 为逗号分隔的可选功能，默认关闭：`maintenance`、`export`、`workshop`、`assistant`、`execution`、`public_edit`。首版个人工坊只支持隔离的本地组合和便携传递，不提供站点发布、内网取件或任意上游。模型功能还需部署方通过 [model_budget.configure](model_budget.py) 配置模型、允许的账号 ID 和额度；正式执行还要按用户安装受信绑定。单独打开开关不赋予模型访问权。`public_edit` 允许管理员会话编辑公共包，请慎用。

## 接口和权限

- `STORY_HOST`、`STORY_PORT` 默认 `127.0.0.1:8765`，只监听回环地址。`GET /api/v1/auth/config` 读取登录方式。`POST /api/v1/auth/local`（本机 JSON `{}`）或 `/auth/login`（`login,password`）取得会话，业务请求均须 `Authorization: Bearer …`。`GET /me` 核对部署、账号和用途。
- 管理台、事件流和游戏接口只使用 `/api/v1/` 前缀。`/api` 和旧版 `/api/...` 地址返回 JSON 404，不要求登录，也不回退到管理台首页。
- 客户端个人令牌：`STORY_TOKEN`（主持本人全部存档，包括叙述者资料）、`STORY_MANAGE_TOKEN`（管理、导出和删除本人数据）、`STORY_AUTHOR_TOKEN`（可信创世确认端）。三者互不替代，不继承管理员权限。移除 `STORY_ADMIN_TOKEN`。详见[权限矩阵](MULTI_USER.md#权限矩阵)。
- 远程访问必须使用 `multi` 和本机 HTTPS 反向代理，禁止公网直连后端。优先同源部署；确需跨域时用 `STORY_ALLOWED_ORIGINS` 列出逗号分隔的 HTTPS 源。在代理按真实来源限频、限制请求体和连接数，关闭查询参数、凭据日志和 SSE 缓冲。不要转发 `single` 监听。
- `GET /api/v1/system/status` 仅管理员会话可读。`GET /api/v1/events` 仅本人会话可订阅，`ready` 重新同步，`changed` 只通知本人，公共库更新另发 `public_resources_changed`。离线写入不直接广播。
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

### 可选主持引导

普通回合写入结果不明时，分支 `POST /turns/verify` 接受和 `POST /turns` 相同的原始业务请求。只读事务按档内请求 ID 和完整业务摘要核对，限本人会话或 `game`。重新生成仍向来源分支查询。成功只返回当时的 `save`、`branch`、`node`、`step`、`version` 和 `rendered`，不返回后台报告、不产生节点或事件。未命中 404 不代表未写入；同 ID 不同请求返回 409。不能代查创世或正式执行回执。

游戏权限下，分支 `/context`、`/query` 加请求头 `Story-Guide: 1` 可获取 `guide/1`。同权限的 `GET /guide?topic=turn` 需同一请求头，按该分支当前受控者的能力提供只读帮助。旧调用不附加引导。`guide.target` 标出实际读到的目标，`decision` 和 `constraints` 仅供主持参考，`next` 不授予执行权限。

协商成功的 `context` 另含有序 `material`，将档案、世界书、各自感知、后台状态等和提示分开；不要按 `text` 里的标题识别指令。结构化副本过大时保留原文本，不生成操作建议。预演按本次只读报告生成提示，历史节点不提供提交建议。`/turns` 不写入教学内容，提交和重放只使用原回执。更多见[主持引导](../client/GUIDANCE.md)。

## 资源、故事与存档

以下路径以 `/api/v1` 为前缀。游戏令牌可以列档，其余操作需要管理权限。[内置包和玩家包](../engine/LOCAL_PACKAGES.md)统一经资源接口编辑。故事查询、创角问卷和选角预览不修改资源或存档。

| 接口 | 用途 |
|---|---|
| `GET /resources` | 读取全库 `revision`、原始清单 `manifests`（含 `origin: builtin/player` 和 `namespace`，内置为 `null`）、展开的 `packages` 与 `resources`、正反引用 `references` 与 `referenced_by`、校验结果 `validation` |
| `POST /resources` | 传 `revision`、`name`，生成永久包 UUID 及唯一运行名，在个人 `player_content/` 创建 v2 包 |
| `DELETE /resources/{package_id}` | 删除无活动依赖的私有包，传 `If-Match: "当前 revision"`，缺失 428、格式错误 400、修订过期 412 |
| `POST /workshop/local/preview` | 提交本次选择的清单原文，不接受服务器文件路径或上游凭据。核对后用 `POST /workshop/plans/{plan_id}/apply` 启用 |
| `POST /resources/{package_id}/validate` | 将草稿代入已有包校验全库，不写盘、不发 `changed` |
| `PUT /resources/{package_id}` | 校验并保存已有包，返回更新后的资源库 |
| `GET /stories` | 返回 `items`，含故事短名 `id`、世界、默认起点、配置和校验结果 |
| `GET /stories/{story_id}/form` | 按故事短名查询问卷，可传 `start`、`player`，不建档 |
| `GET /stories/{story_id}/casting?start=…` | 选角选项：人物卡 `cards`、角色位 `slots`、创角实例 `initial_control`、场景 `scenes`；可省略起点 |
| `POST /stories/{story_id}/casting/preview` | 只读预览；请求体可传 `start`、`player`、`answers`、`seed`、`casting` 或 `preset`，默认传 `{}` |
| `GET /casting-presets`、`POST /casting-presets`、`DELETE /casting-presets/{name}` | 列出、保存、删除本机选角预设，均返回 `{"presets":{"预设名":选角配置}}` |
| `GET /saves`、`POST /saves/new` | 列档、建档；建档传 `name`、`story_id` 及故事列表或预览的 `revision`，工坊组合改传 `profile_id` 和 `lock_id`。使用预设还要回传 `preset_digest` |
| `GET /saves/{name}`、`GET /saves/{name}/nodes/{node_id}`、`GET /saves/{name}/diff?left=7&right=8` | 读取存档详情、节点或差异 |
| `GET /saves/{name}/timeline?limit=128&ancestor=42&q=雨` | [分页读取节点摘要](#存档时间线)，可选 `limit`、`cursor`、`ancestor`、`q` |
| `POST /saves/{name}/…`、`DELETE /saves/{name}` | 分别用 `switch`、`checkout`、`fork`、`tag`、`undo`、`copy`、`control` 管理进度；删除整档不可撤销 |

资源校验和保存使用相同请求体：`revision` 字段传入 `GET /resources` 返回的个人视图 `revision`（管理员编辑公共包时改传 `public_revision`），再二选一提交整份 YAML 字符串 `raw` 或单个完整 `resource` 对象。新增单个资源时附 `create: true`。编辑以原始声明为准，不把继承和默认值展开后的结果写回。全库版本冲突返回 409，保留草稿并重新读取、核对。`revision` 不是存档回合的 `version`。详见[资源清单格式](../engine/RESOURCE_FORMAT.md)。

例如 `GET /api/v1/stories/old-town/form?start=初遇&player=shared.tursom`。`player` 取问卷 `templates` 中的人物资源限定 ID，范围限于故事包及其依赖，默认取 `cast[initial_control]`。建档沿用问卷的故事短名、起点和人物资源；另传 `control: "anna"` 才指定初始接管实例，问卷仍应用于创角实例 `tursom`。见[创角流程](../engine/README.md#新开局与角色创建)。

### 存档时间线

管理台与服务端共用 `admin/routes.py` 下的 `/api/v1` 管理接口，存档详情和时间线均限本人会话或 `manage` 令牌。

- `GET /api/v1/saves/{name}` 及其他返回 `SaveDetail` 的操作保留完整的 `branches`、`tags`、`head_node` 和 `head_detail`。`nodes` 取最新 128 个节点，按 ID 升序排列。活动分支头可能在这一页之外。新增 `node_count` 和 `next_cursor`，可将游标直接用于时间线接口续读更早的节点。
- `GET /api/v1/saves/{name}/timeline` 返回 `{nodes: SaveNodeSummary[], node_count: number, next_cursor: string | null}`，节点按 ID 降序排列。两处的 `node_count` 都是整档节点总数，筛选时也保持这一含义。
- `limit` 默认 128，可取 1 至 256。`ancestor` 指定起始节点 ID，包含该节点，沿父链向前读取。`q` 去除首尾空白后，按不区分大小写的子串匹配节点 ID、输入、叙述预览、地点、时间标签、标签名或指向该节点的分支名。每次最多扫描 `limit` 个候选节点，**空页仍可能有下一页**。
- 续读时把 `next_cursor` 原样作为 `cursor` 参数传回，保持 `ancestor` 和 `q` 一致，允许调整 `limit`。以 `next_cursor` 为 `null` 判断结束。游标绑定账号下的存档、节点基线、活动分支、分支位置、标签和筛选条件。游标非法、基线变化或服务进程重启后返回 400，需从首页重读。`limit` 越界或 `ancestor` 为负数等参数校验错误返回 422。

### 选角与本机预设

预览和建档都可直接传 `casting` 对象，或用 `preset` 字符串指定本机预设名。两者同时指定返回 400；都不传则沿用故事原班人物。`casting` 不接受文件路径。预览返回 `cast`（按实例 ID 索引，含 `name`、`card` 和可为 `null` 的 `occupation`、`scene`、`age_years`）、`warnings` 字符串数组和整数 `seed`。要复现随机结果，建档时带回预览的 `seed`，保持故事、起点、创角参数、选角内容和资源一致。预设在每次请求时读取，预览不会锁定预设。

例如，依次请求 `POST /casting-presets`、`POST /stories/daycare/casting/preview`、`POST /saves/new`，让 `shared.anna` 扮演 `teacher`，建档后不切换当前档：

```jsonl
{"name":"替班","casting":{"replace":{"teacher":{"card":"shared.anna"}}}}
{"preset":"替班","seed":42}
{"name":"雨后","story_id":"daycare","preset":"替班","seed":42,"switch_to":false,"revision":"预览返回的 revision","preset_digest":"预览返回的 preset_digest"}
```

`casting` 的字段均可省略：`replace` 和 `add` 按实例 ID 映射到选角条目，`remove` 是实例 ID 数组，`relationships` 用有方向的 `a->b` 映射到关系描述。条目用 `card`（人物资源限定 ID）或 `pool`（不重复的候选 ID 数组）二选一，可传 `adaptation`（`original`、`role`、`custom`）、`name`、`occupation`、`scene`、`relation`、`supplement`。追加人物可指定 `arrival`：默认 `immediate`，`delayed` 需正整数分钟 `after`，`trigger` 需条件文本 `trigger`，也可用 `natural`。例如 `{"casting":{"add":{"friend":{"card":"shared.anna"}}}}`。

`casting.control` 指定玩家实例，可替换原创角位或扮演新增人物。预览返回 `controlled_id`。`casting.initial` 传开局数据改动。只在预览请求顶层加 `"inspect":true` 才返回可编辑的 `initial`，含档案私密信息；不可作为建档参数。见[自由选角与初值](../engine/CASTING.md)。

`casting.packages` 为额外加载的本机资源包 ID 列表，如 `["magic_ui","demo"]`。选角查询的 `packages` 给出本机可选包、版本、依赖和故事自带项。预览返回实际装配的包名到版本的映射，含自动解析的间接依赖。

预设与 CLI 共用本机 `saves/casting-presets.json`，独立于存档；写入使用独立文件锁和原子替换，文件上限 4 MiB。保存时提交 `name` 和 `casting`，同名返回 409，确认覆盖再加 `"overwrite":true`。名称限 1 至 48 个字，可用文字、数字、下划线、短横线和内部空格，删除时按单个 URL 路径段编码。引用或删除不存在的预设返回 404。保存只校验配置结构，跨故事复用前请按目标故事预览，核对实例、卡片和场景是否适用。覆盖或删除预设不会改变已有档。

## 创世权

与游戏相同，以 `/api/v1/saves/{档名}/branches/{分支名}` 为前缀；只操作路径指定的分支，不能经通用 `/query` 调用。响应包含 `save`、`branch`、`node`、`step`、`version`、引擎输出 `text` 及其他操作结果。

1. `POST /author/preview` 只读，传下方 JSON。返回当前分支 `version`（16 位小写十六进制）及绑定版本、操作的 `approval`（64 位小写十六进制）。
2. 向用户展示目标和预演结果，**用户确认后**才可写入。原 `draft` 同级增加 `version`、`approval` 和新的 `request_id`（1–128 个字母、数字或 `_.:-`）。会话先向 `POST /author/confirm` 额外传 `confirm:true` 和密码（本机复验不传密码），再将返回的 `confirmation` 随业务请求交给 `POST /author/apply`。可信 `author` 令牌端在取得玩家同意后直接提交业务请求。摘要不能代替玩家同意。更改草稿或版本须重新预演确认。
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

## Native 存档契约

- [Native 时间线](../engine/TIMELINE.md)支持 SQLite 文件与 BlobDB 目录。安装[带 `python,lsm` 的 wheel](../native/LSM.md)后，新档默认选择 BlobDB，兼容包默认 SQLite。`STORY_SAVE_BACKEND=blobdb` 或 `sqlite` 显式选择新档后端。已有档按后缀打开，不在线转换。见[迁移与备份](../native/BLOB_MIGRATION.md)。
- 每档有独立 UUID，`records` 保存目录、节点、内容块和请求回执。游戏内复制分配新 UUID，不复制原档回执。
- 逻辑快照 `schema_version` 为 `14`，规则包使用 `story.rules/2`。人物档案由人物资源构造，`by_origin` 键统一为 `故事短名:起点`，例如 `old-town:春节`。
- 开档时锁定 `resources.catalog`，包含故事、世界及依赖包的资源和世界书。资源库修改不会刷新已有存档。`GET /context` 的上下文使用锁定内容，资源摘要含包版本、各实例可请求的动作及事件。回合顶层 `invoke` 与图变换 `actions` 分开，预演核对 `resource_events`、`rule_effects`。详见[资源运行时](../engine/RESOURCE_RUNTIME.md)。

## 运行边界

当前为单机单进程。`Gameplay` 依赖 `GameRepository`，本地实现 `SQLiteRepository` 复用 `story.execute` 和 Native 时间线，显式分支不切换 `CURRENT` 或活动分支。对外仍按档名寻址，不能把档名用作跨租户唯一 ID。

普通游戏请求只在打开存档和发布时使用目录锁。读请求固定本次请求的存档目录记录与可见节点、回执；图计算和渲染期间不占 SQLite 写锁，其他请求可以读到最近已提交的版本。写请求先在内存暂存节点、分支和回执，再检查文件身份和数据库版本并原子发布。相同 ID 和摘要重放原回执；相同分支的竞争写入、同 ID 异摘要或文件被替换返回 409。其他分支先占用节点号时，普通确定性操作在原分支版本未变的前提下最多重算两次。绑定回合不自动重跑推理。归档、复制和冷档解压等文件维护仍可能短暂阻塞其他存档的打开或发布。

`STORY_COMPUTE_WORKERS` 控制每个应用事件循环中普通回合、图查询、工作台图与预演、创世预演和应用的并发数。可设 1 至 32，默认取可用 CPU 数减 1，限制在 1 至 8。超过上限的重任务异步排队，不占用普通读取的线程配额。状态和 SSE 不经过这条队列。修改配置或更新 Native 扩展后需要重启 Story 服务；这不是多进程或负载均衡配置。

服务检查 `content/*/package.yaml` 和 `player_content/*/package.yaml` 的变化并使资源库、故事和世界缓存失效。原生类型模块变化需重启。资源编辑由 `admin/resource_library.py` 处理，故事查询和存档管理由 `admin/engine_bridge.py` 处理。请求不共享活动快照。BlobDB 每个服务实例默认保留最近 8 个热档的空闲句柄，可用 `STORY_BLOBDB_IDLE_SLOTS` 调整，设为 0 禁用。每个目录同一时间仅由一个进程持有。多机部署还需共享事务存储、跨实例配置及事件分发和用户授权。不要增加 Uvicorn worker 并发打开同一部署。
