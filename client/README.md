# story：Go 命令行客户端

只用 Go 标准库，通过 HTTP JSON 调用 Story v1 服务。客户端不运行 Python，不访问本地存档。以下示例在 `client/` 目录执行。

```sh
# Go 1.22+；测试使用临时 HTTP 服务，不需要真实存档或凭据
go test ./...
go vet ./...
CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o story .
./story --help
./story list
```

## 配置和选档

全局选项放在命令**前**，优先于对应环境变量。

| 选项 | 环境变量 | 说明 |
| --- | --- | --- |
| `--url URL` | `STORY_URL` | 默认 `http://127.0.0.1:8765`。填服务基址，不含 `/api/v1`、账号密码、查询或片段。 |
| 无 | `STORY_TOKEN` | 可选，仅填令牌，由客户端加 `Authorization: Bearer …`。使用安全环境注入，勿放入 URL 或命令行。 |
| `--save 档名` | `STORY_SAVE` | 显式指定时直接访问该档，默认分支 `main`。 |
| `--branch 分支` | `STORY_BRANCH` | 覆盖默认分支或当前档的活动分支。 |
| `--request-id ID` | 无 | `commit` 默认生成 128 位随机 ID。仅重发同一次提交时复用。 |
| `--json` | 无 | 成功时原样输出完整 JSON 响应体，包括服务端额外字段，不补换行。 |
| `--render` | 无 | 仅用于 `commit`，在本地拼接已提交的正文与服务端状态栏。不能与 `--json` 同用。 |

不指定存档时，每次需要档名的命令先 `GET /api/v1/saves`，按 `active_slot` 精确匹配 `saves[].name`，默认使用该项的 `active_branch`。当前档缺失、损坏或活动分支无效时报错，不猜测其他档或分支。`list` 只请求列表一次，用 `*` 标出当前档，也显示归档和错误信息。

HTTP 明文仅允许回环 IP 和 `localhost`（固定连接 `127.0.0.1`）。远程服务必须使用 HTTPS，校验证书。客户端直连，不使用环境代理，不跟随重定向，不自动重试，不切换其他接口或本地引擎。单次 HTTP 请求超时 60 秒。

## 正文篇幅

`client/story length` 查询本机偏好，不连接服务器。`length short`（200–400 字）、`length medium`（500–800 字）、`length long`（1000–1500 字）、`length 1000` 或 `length 800-1200` 设置默认正文目标，`length auto` 恢复自动。设置保存在当前系统用户配置目录下的 `meanwhile/length`，Linux 默认是 `~/.config/meanwhile/length`，跨会话和存档生效。

`client/story --length 300 context '关键词'` 只覆盖本次读取，不修改偏好。文本 `context` 在首行版本后提示 Agent，适用于完整、增量和重新生成；原始 `--json` 不变。目标不计状态栏，客户端不截断正文或改变存档。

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

`commit 版本号 [文件或 -] [--regenerate 新分支名]` 默认打印服务端 `text`。全局 `--render` 只在成功且识别出状态栏时输出本次提交的 `narration` 和状态栏，去掉版本行，保留导演结算提示。遇到 `interrupted` 时保留警告与状态栏，不展示可能超出实际终点的正文。无法识别的回执按原文输出。提交失败不输出草稿。

查询支持 `scene map cast show panel player graph types history branches tree diff`。`./story show --json` 是向引擎查询完整快照；`./story --json show` 是查看普通 `show` 的 HTTP 响应对象。

`graph preview [--file 本地路径] [--brief] [--director] [--regenerate]` 与 `commit` 共用回合读取逻辑。省略文件或写 `-` 均读标准输入。`--file` 和路径不发往服务端，文件内容作为 `draft`；其余参数按原顺序转发，`--brief` 可与 `--director`、`--regenerate` 组合。输入必须是单个 UTF-8 JSON 对象（最多 16 MiB），只传[回合本身](../engine/README.md#每回合)，客户端组装请求外层。成功响应最多 64 MiB。

## v6 类型反射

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
| `POST /query` | JSON：`command`、`args` 数组，`graph preview` 另加 `draft` 对象；响应含 `text` |

非 2xx、网络故障、响应损坏或缺少必要字段时退出非零，错误写入标准错误。`commit` 失败会显示 `request_id`。超时或断线不代表服务端一定没有提交，先核对原档和分支的 `show --json`、`history`。确认需要重发时，保持原目标、版本、回合和重新生成参数不变：

```sh
./story --save 主线 --branch 出门 --request-id 原请求ID commit 原版本号 turn.json
```

版本冲突请重新读取上下文，不要换成新版本号强推旧稿。新的一轮使用新的 ID。
