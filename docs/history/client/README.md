# story：Go 命令行客户端

只用 Go 标准库，通过 HTTP JSON 调用 Story v1 服务。游玩和管理命令不运行 Python，不访问本地存档。只有源码工作区的 `prompts` 开发工具调用 Python。以下示例在 `client/` 目录执行。

```sh
# Go 1.22+；测试使用临时 HTTP 服务，不需要真实存档或凭据
go test ./...
go vet ./...
CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o story .
./story --help
./story list
```

## 主持引导

**外部 Agent 统一通过本 CLI 接入。** 在用户选择的 Agent 内运行推理，使用它已有的命令执行能力调用 `story`。草稿经标准输入或私有 JSON 文件传递。无需专用插件、自研 Agent、模型 API 密钥或费用数据。Story 游戏账号仍需[独立认证](#身份与个人令牌)。见[接入边界](HOST_DESIGN.md#21-接入边界)。

无参数 `./story` 是本地入门页，`./story --help` 列完整语法。全局 `--guide` 开启主持输出，和 `--json`、`--render` 互斥。提示里生成的 `client/story` 命令以仓库根目录为起点。详情见[交互设计](GUIDANCE.md)。

```sh
./story --guide list
./story --guide --save 雾松 --branch main context '门口 等雨'
./story --save 雾松 --branch main help turn
./story --save 雾松 --branch main help give
./story --guide --save 雾松 --branch main graph preview --brief --file turn.json
```

帮助和预演只读。仅当玩家要求推进且已核对实际效果时，用同一目标、原版本和同稿执行一次 `--guide commit 版本号 turn.json`。只把回执中的玩家视图交给玩家，不转述后台资料或提示。`--guide` 不会自动执行推荐命令。普通脚本仍可用原有 `--json` 或 `--render`。服务端不支持引导时按兼容提示核对，切勿重试已发出的写入。

**CLI 结构化输出（可选）**：仅在启动客户端子进程时设置 `STORY_HOST_PROTOCOL=1`。成功时 stdout 为一个 `{"format":"story-host/1","text":"原命令输出","event":null}` 对象；`text` 仅给主持，错误仍走非零退出码和 stderr。宿主应核对协议和目标，不能按文字标题识别回执。未设置此变量时原 CLI 格式不变。

- 当前 `context` 的事件含 `op: "context"`、`save`、`branch`、`version`、`mode`，重新生成的现场不算当前现场。
- 成功 `commit` 或只读 `verify` 的事件含对应 `op`、`save`、`branch`、`version` 和 `rendered`。宿主直接交付 `rendered` 字符串，保留首尾空白及换行，结束本轮。无事件或出现错误时不得从 `text` 中截取视图；写入结果未知时仍按原请求核验，不自动重交。
- 知道精确原文的宿主可另设 `STORY_INPUT_SHA256`，值为本条玩家消息 UTF-8 原始字节的 SHA-256 小写十六进制，不含入口和宿主前缀。普通提交在联网前核对 `input`（`building/1` 核对 `draft.input`），不一致时拒绝本次请求，不自动改稿。重新生成、预演和 `verify` 不受该摘要约束。摘要按消息更新，不要全局设置或写入日志。

**开局**：受信本机短会话或 `STORY_MANAGE_TOKEN` 可用以下入口。只有游戏令牌时请玩家先在管理台建档。问卷、选角预览都不写档。`--answers` 是已知答案的私有 JSON 文件，供主持避免重复询问。

```sh
./story --guide stories
./story --guide form herbalist
./story --guide casting options herbalist
./story --guide casting preview herbalist preview.json
```

确认玩家要开局且已收集必填项后才使用 `./story --guide new 雾松 opening.json`。本地库文件需含 `story_id` 和查询返回的 `revision`；用过选角预览时保持配置与 `seed` 一致。不要把问卷答案、私密资料放入命令行。建档不是幂等回合，结果不明时先核对列表。管理令牌不能替代游戏令牌主持。

**模板开发**：在受信源码工作区用 `./story prompts list`、`./story prompts show interaction.give`、`./story prompts preview interaction.give --fixture give_same_room`、`./story prompts explain --fixture give_remote`、`./story prompts stats --fixture ordinary_delta`。使用静态样例，不登录、不读取玩家数据。也可运行 `python3 -I -B -S ../tools/story_prompts.py --help`。更改 `engine/guidance/story/local/` 后执行 `go generate` 并重新构建；`python3 ../tools/generate_client_guidance.py --check` 核验生成物。场景模板由服务进程缓存，更新后重新加载服务。

## 草稿工作区

`./story look` 只读现场；查询到此为止。普通推进可使用 `draft`，无需自己构造 `ticket` 或 `replies`。从 `look` 确认目标后，实际调用时每条命令固定同一 `--save 档名 --branch 分支`（下例省略，假设当前档不变）。导演、待决选择、独立领域和重新生成仍走相应专项流程。

```sh
./story look
printf '%s' '我用台面上的咖啡机煮一杯咖啡。' | ./story draft new --stdin
./story draft action
./story draft action prepare --help
# 仅当本档现场候选与示例一致
./story draft action prepare --device brewer --ingredient grounds --recipe brew
./story draft time 2
./story draft text --stdin <<'EOF'
咖啡一滴滴落进杯里，热气在杯沿聚成了一圈小水珠。
EOF
./story draft preview
# 只在预演询问且确实匹配时答复，随后再次预演
./story draft reply source_1 --match
./story draft preview
# 核对实际产出，照预演给出的草稿 ID 和修订号执行一次（下例为首次建稿）
./story draft submit d1 --revision 5
```

- 原文和正文均为 UTF-8 纯文本，保留末尾换行。也可先 `draft new`，后用 `draft input --stdin` 补原文。`draft patch --stdin` 仅替换 `input`、`minutes`、`narration`。改稿会使预演和回答失效。
- `draft status` 查下一步，`draft show` 看原文和动作 ID。`draft action` 只列现场候选齐全的动作，`draft action give --help` 看具体参数。歧义时改用 ID 重跑，不用 `reply`。局部修改用 `draft action update 动作ID --to keeper`、`draft patch --action 动作ID --stdin`，删除用 `draft action remove 动作ID`。
- 工作区按服务、部署、用户、存档、分支隔离。在系统用户配置目录的 `meanwhile/drafts` 保存私有的**明文**草稿、现场投影和回执。每个目标只保留一份，子命令后可省略草稿 ID。已提交后 `new` 会替换旧回执。版本漂移时先 `look` 核对，确认放弃才 `draft discard`，不会自动重放。
- 断线或进程中断先查 `draft status`。`submit_unknown` 只用 `draft recover` 以原请求只读核验，未查到仍锁定，勿删除文件或另走 `commit`。已确认后可用 `recover` 取本地原回执。`--json draft submit` 和 `--json draft recover` 的 `rendered` 是玩家视图。

开发时在仓库根运行 `admin/.venv/bin/python tools/generate_story_operations.py` 编译动作描述符，`python3 tools/generate_client_guidance.py` 编译本地教学文案；二者均支持 `--check`。运行时无需 Python 或 YAML 库。

## 配置和选档

全局选项放在命令**前**，优先于对应环境变量。

| 选项 | 环境变量 | 说明 |
| --- | --- | --- |
| `--url URL` | `STORY_URL` | 默认 `http://127.0.0.1:8765`。填服务基址，不含 `/api/v1`、账号密码、查询或片段。 |
| 无 | `STORY_TOKEN` | 个人 `game` 令牌。游戏查询、提交、列档及创世预演和历史。 |
| 无 | `STORY_MANAGE_TOKEN` | 个人 `manage` 令牌。管理及工坊命令；未配置游戏令牌时也可 `list`。 |
| 无 | `STORY_AUTHOR_TOKEN` | 独立的个人 `author` 令牌。用于 `author apply`；未配置游戏令牌时也可指定档名和分支预演、查历史。 |
| `--save 档名` | `STORY_SAVE` | 显式指定时直接访问该档，默认分支 `main`。 |
| `--branch 分支` | `STORY_BRANCH` | 覆盖默认分支或当前档的活动分支。 |
| `--request-id ID` | 无 | `commit`、`author apply` 默认生成 128 位随机 ID。仅重发同一次提交时复用。 |
| `--json` | 无 | 成功时原样输出完整 JSON 响应体，包括服务端额外字段，不补换行。 |
| `--render` | 无 | 仅用于 `commit`，直接输出服务端的 `rendered`，不含版本行。不能与 `--json` 同用。 |

`author apply` 和用 `author` 令牌执行的读操作必须同时指定档名和分支，不会列档。其他需要档名的命令未指定存档时，先 `GET /api/v1/saves`，按 `active_slot` 精确匹配 `saves[].name`，默认使用该项的 `active_branch`。当前档缺失、损坏或活动分支无效时报错，不猜测其他档或分支。`list` 只请求列表一次，用 `*` 标出当前档，也显示归档和错误信息。

HTTP 明文仅允许回环 IP 和 `localhost`（固定连接 `127.0.0.1`）。远程服务必须使用 HTTPS，校验证书。客户端直连，不使用环境代理，不跟随重定向，不自动重试，不切换其他接口或本地引擎。单次 HTTP 请求超时 60 秒。

## 身份与个人令牌

**个人令牌**：只向可信的 `STORY_URL` 发送凭据。通过安全环境注入令牌原文，客户端添加 `Authorization: Bearer …`，勿放入 URL 或命令行。每次联网命令先对配置的每枚令牌分别请求 `GET /api/v1/me`，校验 `deployment_id`、`user_id`、`role`、`credential_id`、`credential_kind` 和 `expires_at`。用途必须与变量一致，且所有令牌属于同一部署、同一用户。`role: admin` 不增加令牌权限。`./story --json me` 显示本次身份；有多枚时按 `game`、`manage`、`author` 顺序取首枚显示。

`STORY_ADMIN_TOKEN` 已停用。设置旧变量、设置空值、复用同一令牌、缺少所需用途或验证失败都会停止，不换令牌、不尝试本机登录。请用 `unset` 移除不用的变量。`length` 和 `--help` 不联网。

**本机短会话**：所有凭据变量均未设置且目标是回环地址或 `localhost` 时，客户端先查询 `GET /api/v1/auth/config`。仅 `mode: single` 且 `local: true` 时，向受信回环入口 `POST /api/v1/auth/local`，发送 `{"cli":true}`。返回的管理员会话只在本次命令的内存中使用，最长 5 分钟。成功或失败都尽力 `POST /api/v1/auth/logout`（`{}`，超时 3 秒）；注销失败不改变命令结果。不会注销个人令牌。远端服务及 `multi` 模式必须使用显式凭据；通过 Web 本人会话签发个人令牌。

**令牌管理**：以下命令仅供受信本机短会话使用。`tokens list` 获取本人令牌元数据，`tokens create` 需要明确 `--confirm` 复验和未来的到期时间（Unix 秒），`tokens revoke` 按凭据 ID 撤销。分别对应 `GET/POST /api/v1/me/tokens`、`DELETE /api/v1/me/tokens/{id}`。默认输出缩进 JSON，`--json` 原样输出。**签发成功的标准输出包含仅返回一次的明文 `token`，请直接交给安全的凭据管理工具，不要写入日志或聊天记录。** 结果不明先查列表，勿重复签发。

```sh
./story tokens list
./story --json tokens create game --label narrator --expires-at "$EXPIRES_AT" --confirm
./story tokens revoke "$CREDENTIAL_ID"
```

按[权限矩阵](../story_server/MULTI_USER.md#权限矩阵)选择最小权限。`game` 能读取本人所有存档的叙述者资料并提交普通回合；`manage` 能查看完整节点、导出和删除存档；`author` 能写入创世变更，只交给可信的确认进程。普通主持 Agent 只配置 `game`，并隔离本机登录入口、数据目录和其他凭据。

## 正文篇幅

新开局默认中篇（500–800 字），分支和复制继承原档。`context` 优先使用档内提示 `narration_hint`，无此提示的旧档沿用本机偏好。`client/story length` 只查询本机偏好，不连接服务器。`length short`（200–400 字）、`length medium`（500–800 字）、`length long`（1000–1500 字）、`length 1000` 或 `length 800-1200` 设置本机偏好，`length auto` 恢复自动。设置保存在当前系统用户配置目录下的 `meanwhile/length`，Linux 默认是 `~/.config/meanwhile/length`。

`client/story --length 300 context '关键词'` 只覆盖本次读取的档内或本机提示，不修改偏好。文本 `context` 适用于完整、增量和重新生成；`--json` 原样返回服务端响应。目标不计状态栏，客户端不截断正文或改变存档。

## 使用

```sh
./story --json list
./story --save 主线 --branch 出门 context '买菜 超市'
# 同一会话继续，CURSOR 取上次 context 的 cursor；只复用静态资料用 turn，默认增量
./story --save 主线 --branch 出门 context '买菜 超市' --mode turn --since "$CURSOR"
./story --save 主线 --branch 出门 context '买菜 超市' --since "$CURSOR"
# 预演后核对结果，再用同一份草稿提交一次
./story --save 主线 --branch 出门 graph preview --brief --file turn.json
./story --save 主线 --branch 出门 --render commit 版本号 turn.json
# 下面是同类提交的标准输入写法，二选一，不要重复提交
./story --save 主线 --branch 出门 commit 版本号 - < turn.json

# 仅在需要重新生成时，用原分支的专用版本号提交到新分支
./story --save 主线 context --regenerate
./story --save 主线 commit 专用版本号 --regenerate 新路线 < rewrite.json

./story scene --as anna --after 60
./story show --json
./story graph memories anna --limit 5
./story graph preview --director < intent.json
./story graph preview < turn.json
./story diff 7 8
```

`context [关键词] [--mode full|turn|delta] [--since CURSOR] [--regenerate]` 默认打印服务端 `text`。`mode` 和 `since` 仅在显式指定时发送。用 `./story --json context '买菜'` 获取 `version`、`node`、`step`、`branch`、`save`、实际 `mode` 和 `cursor`。`version` 用于提交，`cursor` 仅用于下次读取。若已看到上次提交的正文和新版本，可传 `--since "$CURSOR:$COMMITTED_VERSION"` 省去该轮正文。游标无效或缺失时回到完整模式；会话压缩后主动用 `--mode full`。详见[增量规则](../engine/README.md#连续游玩的上下文)。提交前核对目标，读写时固定同一档名和分支。

`commit 版本号 [文件或 -] [--regenerate 新分支名]` 默认打印服务端 `text`：版本行、可能的中断或导演提示，以及完整的回合视图。全局 `--render` 直接输出响应顶层字符串 `rendered`，其中已包含提示和完整视图，不含版本行。中断时服务端省略正文。客户端不解析 `text`，也不拼接草稿。

若提交成功但 `rendered` 缺失或不是字符串，`--render` 会以非零状态退出，标准输出为空，标准错误含 `request_id`。**回合已提交，勿重试**，请在原档和对应分支核对记录。

查询支持 `scene map cast show panel player graph types views history branches tree diff`。`./story show --json` 是向引擎查询完整快照；`./story --json show` 是查看普通 `show` 的 HTTP 响应对象。

**按需构建**：`./story graph locate --version 版本 --name 名称` 在当前分支查物品与背景。启用 `building/1` 的档按 [交互协议](../engine/WORLD_BUILDING.md#实际入口) 使用 `graph preview --brief` 和 `commit`，二者均可读带 `draft` 和 `replies` 的协议对象。需要预演时提交还要附最终 `ticket`。仅在明确的 `preview_required` 未写入响应后转入预演；断线先核实回执。

`graph preview [--file 本地路径] [--brief] [--director] [--regenerate]` 与 `commit` 共用回合读取逻辑。省略文件或写 `-` 均读标准输入。`--file` 和路径不发往服务端，文件内容作为 `draft`；其余参数按原顺序转发，`--brief` 可与 `--director`、`--regenerate` 组合。输入必须是单个 UTF-8 JSON 对象（最多 16 MiB），只传[回合本身](../engine/README.md#每回合)，客户端组装请求外层。成功响应最多 64 MiB。

## 创世权

`author preview [文件或 -]` 和 `author apply 版本号 --approval 确认摘要 [文件或 -]` 读取同一份草稿。省略文件或写 `-` 时读标准输入。文件为单个 UTF-8 JSON 对象（最多 16 MiB），不含 HTTP 外层字段，例如 `author.json`：

```json
{"intent":"让天气放晴","operations":[{"op":"status","id":"test","target":"world","label":"晴朗"}]}
```

```sh
./story --save 主线 --branch 出门 --json author preview author.json
```

核对回执的 `save`、`branch`、`version` 和实际效果，向用户展示，等待明确确认。确认后才将本次预演返回的 `version`（16 位小写十六进制）和 `approval`（64 位小写十六进制）作为参数，单独执行一次：

```sh
./story --save 主线 --branch 出门 author apply "$VERSION" --approval "$APPROVAL" author.json
./story --save 主线 --branch 出门 author history --limit 5
```

`apply` 要求通过全局选项或环境变量指定档名和分支，不查询当前档。默认输出服务端 `text`，全局 `--json` 返回完整回执。`history` 默认查 20 条，范围 1 至 100。

- 个人令牌：预演和历史优先用 `STORY_TOKEN`，没有它时可用 `STORY_AUTHOR_TOKEN` 显式指定档名和分支。写入只用 `STORY_AUTHOR_TOKEN`，直接发送 `/author/apply`，不调用会话确认接口。`approval` 不能替代玩家同意。
- 本机短会话首次写入：**不要传 `--request-id`**。在玩家明确同意后执行上述 `apply`，客户端生成 ID，在同一会话内先用原请求和 `confirm: true` 调 `/author/confirm`，再用原请求和一次性 `confirmation` 调 `/author/apply`。确认失败不会写入。

`apply` 请求失败会显示 `request_id`。结果不明先查原分支 `author history` 和在途请求。需要核对回执时，保持原服务、用户、档名、分支、版本、摘要和草稿不变：

```sh
./story --save 主线 --branch 出门 --request-id "$ORIGINAL_ID" author apply "$VERSION" --approval "$APPROVAL" author.json
```

**本机短会话显式传 `--request-id` 只重放**。新会话直接调用 `/author/apply`，不先确认，也不带 `confirmation`。已成功时即使分支继续推进仍可取回原回执。同 ID 异请求返回 `409`；`403 confirmation_required` 表示未命中，客户端停止，不补确认、不换版本或 ID。核对原分支历史和在途请求，确定未提交且仍要写入时，重新预演并取得明确同意。个人 `author` 令牌可直接写入，显式 ID **不是**只读探测。改稿或更换目标、版本必须重新预演确认，不跨分支、跨入口或与普通回合共用 ID。

## 工坊（workshop）

工坊使用 `STORY_MANAGE_TOKEN` 或本机短会话，不回退到游戏或创世令牌。认证后每次只请求一次 Story 服务的 `/api/v1/workshop` 接口，不查询当前档，不使用存档、分支或 `--request-id`。源用服务端配置的别名，不传站点 URL 或远端凭据。仅服务端开放的功能可用，多用户首版不开放发布。默认输出带缩进的完整 JSON；全局 `--json` 原样输出响应体。

### 检索与组合计划

```sh
./story workshop profiles
./story workshop search community
./story --json workshop search community '魔法' --cursor "$NEXT_CURSOR"
```

`search 源别名 [关键词] [--cursor 游标]` 每次读取一页。首次省略游标，下一页沿用同一源和关键词，传入上一页的 `next_cursor`。

`plan`、`import-preview`、`publish-preview` 和 `bundle-preview` 的文件输入都是单个 UTF-8 JSON 对象（最多 16 MiB），省略文件或写 `-` 时读标准输入。

`plan` 只生成计划。**`install` 指定的是完整目标根列表，不是新增项**。更新组合时，先查 `profiles`，将要保留的根和新增的根一起列出。根包 `作者/包ID@精确版本` 默认使用指定的源；跨源时写 `源别名:作者/包ID@精确版本`。可重复使用 `--override 包ID=源别名` 为不同包指定源，同一包只能指定一次。`rollback` 回滚组合，`remove` 移除整个组合；按需选择一条：

```sh
./story workshop plan install demo community alice/magic@1.0.0 extra:bob/ui@2.0.1 --override shared=extra
./story workshop plan rollback demo
./story workshop plan remove demo
```

也可使用 `plan [JSON文件或 -]`，其中 `overrides` 是包 ID 到源别名的映射，仅用于 `install`。以下等价于上面的安装计划：

```sh
./story workshop plan <<'JSON'
{"action":"install","profile_id":"demo","source":"community","roots":["alice/magic@1.0.0","extra:bob/ui@2.0.1"],"overrides":{"shared":"extra"}}
JSON
```

### 导出、导入与更新建议

先用 `profiles` 查目标组合当前的 `lock_id`（64 位小写十六进制摘要，下文用 `$LOCK_ID` 表示）。`export` 和 `updates` 要求指定组合和锁，也可将第二个参数写为 `--lock-id "$LOCK_ID"`。

```sh
./story --json workshop export demo "$LOCK_ID" > demo.json
./story workshop import-preview demo_copy demo.json
./story workshop updates demo "$LOCK_ID"
```

`import-preview` 读取导出的文档本身，客户端将它与目标 `profile_id` 一起发送，返回 `action: install` 的计划。`updates` 只查询建议：`items` 对比 `current` 和 `latest`，**`roots` 是建议的完整根列表**，包含需要保留的根。核对后把整个 `roots` 数组用于 `plan install` 的根参数或 JSON 计划的 `roots` 字段，同时核对默认源和 `overrides`。

对 `plan` 或 `import-preview`，核对目标组合、操作、源、根列表和解析出的依赖，**明确确认后**才单独执行 `./story workshop apply "$PLAN_ID"`，使用该计划返回的 `plan_id`（标准 UUID）。

### 发布预览与确认

```sh
./story workshop publish-preview - <<'JSON'
{
  "source":"community", "namespace":"alice", "id":"magic",
  "license":"MIT", "rating":"general", "description":"魔法规则",
  "bindings":{"shared":"bob"}
}
JSON
```

单包发布可用 `bindings` 按依赖包 ID 指定作者；未指定的依赖默认与发布包同作者。整合包只能包含目标站点的包，跨站点组合请用 `export` 分享锁。对同站点组合，使用 `bundle-preview` 指定组合、当前锁和整合包的精确版本，不传 `bindings`：

```sh
./story workshop bundle-preview <<JSON
{
  "source":"community", "profile_id":"local_suite", "lock_id":"$SUITE_LOCK_ID",
  "namespace":"alice", "id":"suite", "version":"1.0.0",
  "license":"MIT", "rating":"general", "description":"魔法整合包"
}
JSON
```

两种发布的 `rating` 均为 `general`、`teen` 或 `mature`。核对将公开的完整原文 `raw`（包括注释和隐藏资料）、版本 `version`、许可、分级，以及 `requires` 中各依赖的 `namespace`、`version` 和 `sha256`。**明确确认后**才单独执行 `./story workshop publish-confirm "$PUBLISH_PLAN_ID"`，使用本次发布预览的 `plan_id`。

所有预览均不会自动确认。计划或发布内容变化后重新预览并确认。确认请求超时或断线时，先用 `./story workshop operation "$PLAN_ID"` 查询对应的组合或发布计划，不要盲目重发。

## 变换结果与部件

```sh
./story --save 主线 --branch 出门 graph outcomes --ref character:anna --limit 5
./story --save 主线 --branch 出门 graph outcomes --ref node:dial --generation 2 --role part
./story --save 主线 --branch 出门 graph --step 3 outcomes --role actor --type economy.Paid
./story --save 主线 --branch 出门 graph --node 7 parts character:anna
python3 engine/story.py graph --slot 主线 --tag 出门前 outcomes --id rent
```

两项都是**叙述者只读查询**，不代表角色知情。省略定位参数时从分支头查询；`--step`、`--node`、`--tag` 三选一，放在子命令前。默认直接打印 JSON；全局 `--json` 返回 HTTP 响应，查询结果需再解析 `text`。

- `outcomes` 只沿所选节点及其祖先回查，节点从新到旧，同节点按记录逆序。每条保留原结果并加 `node`、`step`；用 `node` 和 `id` 区分不同回合的同名请求。`--ref` 精确匹配当时 `roles` 中的实例引用，配合 `--role` 可指定角色名；`--type` 匹配结果类型，`--id` 匹配动作请求 ID。条件同时满足后取 `--limit` 条（默认 10，范围 1 至 100）。
- `--generation N` 必须与 `--ref` 同用，`N` 为正整数。按同一角色的 `roles[角色名]` 和 `generations[角色名]` 匹配。例如同名表盘删除后重建，`--ref node:dial --generation 1` 仍可查到旧表盘的删除记录，省略代次则查所有代。`external` 没有代次，加代次筛选不会命中。
- `parts character:anna` 或 `parts node:vehicle` 返回该节点下已挂接部件的相对槽位路径 `path`、实例 `ref`、类型等。需查属性时用同一节点的 `graph properties 实例引用`。

草稿顶层 `actions` 为 `[{"id":…, "type":…, "roles":…, "params":…}]`，`outcomes` 只读。普通 `graph preview`（含 `--brief`）返回本轮 `outcomes`，无结果时为 `[]`；`--director` 只查任务。`./story --json commit 版本号 turn.json` 的响应顶层也有 `outcomes`，不拼入 `rendered`。离线提交后可用 `graph --node 节点号 outcomes` 回查，或用 `show --node 节点号 --json` 核对 `snapshot.turn.outcomes`。

在快照 `schema_version=13`、SQLite `user_version=9` 中，`snapshot.generations` 按实例引用记录截至所选节点的最后代次，包含已删除的引用，不能据此判断实例仍存在。动作可加 `"expected_generations":{"part":2}`，例如删除前确认 `roles.part` 仍是第二代，代次不符时拒绝执行。这里的键是角色名，不是实例引用；不要为 `external` 或 `composition.Attach` 即将创建的 `part` 指定预期代次。

## 视图查询

```sh
./story views list
./story views --slot 主线 --step 0 list
./story --save 主线 --branch 出门 views --node 7 list
```

`views` 和 `types` 一样只读，不切档、不推进。紧跟命令的 `--slot` 用于选档，不能与显式 `--save` 冲突。其余参数（包括 `--step`、`--node` 或 `--tag`）按原顺序转发给服务端。默认打印响应的 `text`，全局 `--json` 输出完整响应。

## 类型反射

```sh
./story types list
./story types --slot 主线 --step 0 describe std.Percentage
./story --save 主线 --branch 出门 types --node 7 dependencies std.Percentage
./story types --tag 起点 usages std.Percentage
```

`types [--slot 档名] [--step 步数|--node 编号|--tag 标签] 子命令 [限定ID]` 只读指定节点，不切档、不推进。客户端的 `--slot` 紧跟 `types`，等同于全局 `--save`，不能与显式 `--save` 冲突。定位参数放在子命令前，三选一，省略时读取所选分支头。离线用 `python3 engine/story.py types ...`（从仓库根目录运行），按档内活动分支定位。

默认直接打印 JSON；全局 `--json` 返回 HTTP 响应，需再解析 `text`。所有结果含类型注册表摘要 `digest`，它不是提交版本 `version` 或增量游标 `cursor`。

| 子命令 | 结果 |
| --- | --- |
| `list` | `entries` 按限定 ID 排序，每项只含 `kind` 和 `capabilities` |
| `describe ID` | `id`、`kind`、`definition`、`dependencies`、`usages`、`capabilities` |
| `dependencies ID` | `id` 和该条目直接依赖的 ID 列表 `dependencies` |
| `usages ID` | `id` 和直接引用该条目的 ID 列表 `usages` |

`context` 不展开类型定义。叙述者资料中的 `components` 按主体引用（如 `character:anna`、`edge:link`）记录组件值，增量仍按 `changed`、`removed` 合并。需要解释某个字段时，先查 `types list`，再按 ID 查单条定义。

## 用户 Agent 的导演任务

`context` 提示场外模拟时，用同一档和分支执行 `graph preview --director`，输入仅需 `{"input":"等一会儿","minutes":10}`。默认输出可直接解析的 JSON；使用全局 `--json` 时从 HTTP 响应的 `text` 再解析一次。核对 `version` 后由用户自己的 Agent 回答 `simulation.director.requests`，把 `task_id` 到提案或 `null` 的映射放入回合的 `simulation.director_replies`。用完整 `graph preview` 验证，最后 `commit` 一次。重新生成时两次预演都加 `--regenerate`。详见[交互样例](../engine/SIMULATION.md#用户-agent-推演)。

## 协议和失败处理

以下路径以 `/api/v1/saves/{档名}/branches/{分支}` 为前缀，路径段和查询参数分别编码。

| 请求 | 参数 |
| --- | --- |
| `GET /context` | `keywords`，可选 `mode`、`since`，重新生成时加 `regenerate=true` |
| `POST /turns` | JSON：`version`、`turn` 对象、`request_id`，重新生成时加 `regenerate` 新分支名 |
| `POST /turns/verify` | 与原 `/turns` 请求相同的参数，只核对原回执，不写入 |
| `POST /query` | JSON：`command`、`args` 数组，`graph preview` 另加 `draft` 对象；响应含 `text` |
| `POST /author/preview` | JSON：`draft` 对象；回执含 `version` 和 `approval` |
| `POST /author/confirm` | 本机首次提交：`draft`、`version`、`approval`、`request_id`、`confirm: true` |
| `POST /author/apply` | JSON：`draft`、`version`、`approval`、`request_id`；仅本机首次提交加 `confirmation` |
| `GET /author/history` | `limit`，不读草稿 |

非 2xx、网络故障、响应损坏或缺少必要字段时退出非零，错误写入标准错误。`commit` 失败会显示 `request_id`。超时或断线不代表服务端一定没有提交。优先用**原服务、来源分支、原版本、请求 ID、同稿**只读核对，重新生成时还要带回原 `--regenerate 新分支名`：

```sh
./story --guide --save 主线 --branch 出门 --request-id 原请求ID verify 原版本号 turn.json
```

匹配时恢复提交当时的玩家视图，不代表最新进度；未命中可能仍在处理，不能据此重交。旧服务不支持时用 `show --json`、`history` 核实线索。版本冲突请重新读取上下文，不要换成新版本号强推旧稿。新的一轮使用新的 ID。
