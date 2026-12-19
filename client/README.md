# Meanwhile v2 Go 客户端

在仓库根运行 `go -C client build -trimpath -o story .`。Windows 输出用 `story.exe`。`client/story --help` 查看命令。默认地址为 `http://127.0.0.1:8766`，可用 `STORY_URL` 或 `--url` 指定基址。远程服务必须使用 HTTPS。CLI 不跟随重定向，不自动改用另一组凭据或版本。

`--workspace` 或 `STORY_WORKSPACE` 选择工作区，`--branch` 或 `STORY_BRANCH` 选择分支。`--save` 保留为工作区名称别名。请求体可以放在文件中，也可用 `-` 从标准输入读一个 JSON 对象。未指定文件时默认读取标准输入。`--json` 保留原始 JSON，默认输出缩进后的 JSON。

| 用途 | 令牌变量 | 常用命令 |
|---|---|---|
| 读取与执行 | `STORY_TOKEN` | `context`、`query`、`verify`、`apply`、`turn`、`resume` |
| 管理 | `STORY_MANAGE_TOKEN` | `list`、`packs`、`stories`、`create`、`show`、`studio`、`timeline`、`branches`、`fork`、`tag`、`undo`、`copy`、`archive`、`restore`、`delete`、`blueprints`、`blueprint-updates`、`blueprint-history`、`blueprint-resolve` |
| 创世 | `STORY_AUTHOR_TOKEN` | `author-preview`、`author-apply`、`blueprint-preview`、`blueprint-apply` |
| 协作 | `STORY_COLLAB_TOKEN` | `change`、`review`、`impact`、`search`、`collab-resume` |

从 Studio 的「个人令牌」页签发所需用途的凭据。使用 `me` 核对当前身份。请勿把凭据写进命令行参数、请求文件或版本库。会话管理、签发和撤销由 Studio 提供。

## 从创建到提交

下列命令针对全新的演示工作区。`show` 返回所有分支头，`studio` 返回锁定的动作、权限、参数、视图和组件定义。脚本中固定 `expected_rev` 时应先核对实际分支头。

```sh
export STORY_WORKSPACE=speech-demo
client/story create - <<'JSON'
{"packs":["std.speech"],"initial_nodes":{"world":["speaker"]}}
JSON
client/story show
client/story studio
```

`studio` 中类型为 `float` 的参数用 `{"t":"float","v":1.25}`，`v` 必须是 JSON 数字，不能加引号。服务按有限 binary64 处理，`-0` 统一为 `0`。即使数值是整数也保留 `float` 标签，不与 `int`、`decimal` 或 `rational` 混用。

下面的对象可保存为一个私有文件。每个新请求使用新的 `request_id`。节点和边引用都要显式写出作用域和种类。

```json
{
  "expected_rev": 1,
  "batch": {
    "request_id": "demo-greeting-1",
    "commands": [{
      "scope": "world",
      "action": "std.speech.Say",
      "args": {
        "source": {"t":"ref","v":{"origin":"persistent","scope":"world","id":{"kind":"node","id":"speaker"}}},
        "text": {"t":"str","v":"晚上好。"}
      }
    }]
  }
}
```

```sh
client/story --branch main verify demo-request.json
client/story --branch main apply demo-request.json
client/story --branch main timeline
```

`verify` 是只读预演。`apply` 也可通过 `batch.preview=true` 预演。预演返回的结果不能当作已提交的回执。正式提交若发生网络错误，先核对时间线，重放时保留同一个请求 ID 和内容。`--request-id` 可填写缺失的批次 ID，与文件中已有 ID 冲突时客户端拒绝发送。

普通执行返回 `suspended`、`needs_search` 或 `needs_overlay` 时，使用同一服务、工作区和令牌，把返回的 `continuation` 与对应 `payload` 交给 `resume`。协作用 `collab-resume`。回复不匹配时可更正后用原句柄重试。再次挂起须使用新句柄。分支已推进导致写入冲突或凭据版本过期时，原句柄失效。

## 查看和变更存档蓝图

在线操作固定 `STORY_URL`、工作区、分支和同一账号的两枚独立令牌。读取默认选 `main`。`studio` 与 `blueprints` 接受 `--at`，包括修订 0。先读取锁，再用它的 `revision` 读取图谱，就能看到该修订实际使用的组件编号。历史修订要先分叉才能试装。

```sh
export STORY_WORKSPACE=demo STORY_BRANCH=main
client/story blueprints
client/story studio --at 0
client/story blueprint-updates
client/story blueprint-history --limit 10
```

这四个命令也可用文件或 `-` 输入一个 JSON 对象。`studio` 和 `blueprints` 接受 `{"branch":"main","at":0}`，`blueprint-updates` 接受 `{"branch":"main"}`，`blueprint-history` 接受 `{"branch":"main","limit":10}`。`limit` 为 1–100，默认 20。即使本页没有蓝图变化，也要按 `next_cursor` 翻页，直到其值为 `null`。下页将游标填入 `cursor` 或用 `blueprint-history --cursor CURSOR --limit 10`。指定 `--branch` 或 `STORY_BRANCH` 时，生效的分支必须与输入一致。

### 选择与预演

以下示例向已经锁定 `std.inventory` 的工作区添加 `std.clothing`。用 `blueprints` 的 `revision` 和 `lock_id`，以及 `blueprint-updates` 中目标候选的 `op`、`id`、`version` 和 `digest` 构造 `blueprint-resolve` 请求。每份新草稿使用唯一 `request_id`。示例用 `jq` 和 `python3`，请在私有终端逐段执行，关闭命令跟踪。`selection`、`approval` 和预演样例仅保存在私有目录或管道中。

```sh
umask 077
work=$(mktemp -d) || exit 1
client/story --json blueprints >"$work/lock.json"
client/story --json blueprint-updates >"$work/updates.json"
jq -en --slurpfile lock "$work/lock.json" --slurpfile updates "$work/updates.json" \
  --arg request_id "$(python3 -c 'import uuid; print(uuid.uuid4())')" '
  $lock[0] as $l | $updates[0] as $u |
  select($l.revision == $u.revision and $l.lock_id == $u.lock_id) |
  $u.candidates[] | select(.id == "std.clothing" and .version == 1 and .op == "add") |
  {draft: {branch: env.STORY_BRANCH, expected_rev: $l.revision, source_lock_id: $l.lock_id,
           request_id: $request_id, changes: [{op, id, version, candidate_digest: .digest}],
           migration_params: {}, installation: [{id, mode: "rules_only"}], accepted_losses: []}}' \
  >"$work/resolve.json"
client/story --json blueprint-resolve "$work/resolve.json" >"$work/resolved.json"
jq 'del(.selection)' "$work/resolved.json"
```

`blocked` 或 `no_change` 时停止。`resolved` 后核对目标锁、依赖和差异，再把原 `draft` 与 `selection` 一起预演。`--branch` 和 `--request-id` 在这三个阶段只核对草稿中的值，不能补填或改写。

```sh
jq -e --slurpfile r "$work/resolved.json" '
  select($r[0].status == "resolved" and $r[0].selection) | . + {selection: $r[0].selection}' \
  "$work/resolve.json" >"$work/preview.json"
client/story --json blueprint-preview "$work/preview.json" >"$work/report.json"
jq . "$work/resolve.json"
jq 'del(.approval)' "$work/report.json"
```

### 明确确认后提交

核对工作区、分支、原稿、权限变化、迁移、初始化、警告和影响统计。`rules_only` 不会给既有人物自动添加穿着。只有 `ready` 且玩家明确同意这份报告时，才执行下面的命令。取消时直接停止，选择和预演不会产生修订。

```sh
jq -e --slurpfile r "$work/report.json" '
  select($r[0].status == "ready" and $r[0].approval and ($r[0].blockers | length) == 0) |
  . + {approval: $r[0].approval, confirm: true}' "$work/preview.json" >"$work/apply.json"
client/story --json blueprint-apply "$work/apply.json"
client/story blueprints
```

以回执中的 `revision` 为准。超时或写入结果不明时先查 `blueprint-history`，保留并重发同一份 `apply.json`，核对 `replayed`，不要换请求 ID。发生 `VERSION_CONFLICT`、候选或参数改变时重新读取、选择、预演并确认。确认结果后清理私有目录。

升级使用 `op: "upgrade"`，同版替换显式选 `replace_same_version`。联动包放入同一 `changes` 数组。按蓝图声明填写 `paths`、`migration_params` 与 `installation`。普通 `undo` 返回 `blueprint_approval_required` 时，使用当前头和新的请求 ID，把 `changes` 单独设为 `[{"op":"undo_blueprint"}]`，省略迁移和初始化，走完整三步。恢复目标由服务端计算。

### 离线目录

`python -m meanwhile.cli` 使用本地身份、实例密钥和独立目录。六个命令与 `studio` 使用相同 JSON 对象，工作区放在命令后，分支放在读取对象或 `draft` 中。`blueprint-preview` 和 `blueprint-apply` 必须用 `-` 从标准输入接收，避免凭据进入进程参数和历史。离线操作从自己的 `blueprints` 和 `blueprint-updates` 开始生成文件，不能复用在线审批或在网络失败后切到离线重试。

```sh
python -m meanwhile.cli --root ~/.meanwhile blueprints demo '{"branch":"main"}'
python -m meanwhile.cli --root ~/.meanwhile blueprint-updates demo '{"branch":"main"}'
python -m meanwhile.cli --root ~/.meanwhile studio demo '{"branch":"main","at":0}'
python -m meanwhile.cli --root ~/.meanwhile blueprint-history demo '{"branch":"main","limit":10}'
# 依照上面的步骤分别准备离线请求，每一步都要先核对上一份结果
python -m meanwhile.cli --root ~/.meanwhile blueprint-resolve demo - <"$work/resolve.json" >"$work/resolved.json"
python -m meanwhile.cli --root ~/.meanwhile blueprint-preview demo - <"$work/preview.json" >"$work/report.json"
# 玩家明确确认后才执行
python -m meanwhile.cli --root ~/.meanwhile blueprint-apply demo - <"$work/apply.json"
```

## 创世预演与确认

`author-preview` 只有完整跑完才签发 `approval`。创世审批不能覆盖后补的屏障回复。遇到屏障时服务以 `422 GUARD_REJECTED` 终止本次操作，未写入，不保留续算句柄。请调整草稿，核对分支头后重新预演。

核对预演结果和玩家指令，等待玩家明确确认。仅在同一工作区、分支和修订上，向原稿添加返回的 `approval` 与 `confirm=true` 后提交 `author-apply`。改稿、变更版本或缺少审批时须重新预演确认。

## 删除工作区

`delete` 会永久删除整个工作区，包括所有分支和归档。先用 `client/story --workspace ID --json show` 核对 `id` 和全部 `branches`。确认删除后，用 `client/story --workspace ID --branch main delete -` 提交 JSON 对象，`expected_rev` 填此次 `branches.main` 的值，`delete_token` 原样填写同次返回的字符串，并显式传 `confirm=true`。选择其他分支时使用该分支的修订号。

同名重建、增加分支或任一分支推进都会使旧凭据失效。收到 `VERSION_CONFLICT` 后重新 `show` 并核对全部分支，重新确认后再提交。

## 契约与兼容性

`apply --help` 和 `query --help` 无需网络即可查看构建时的操作及查询表，插件包和已锁定的历史版本以 `studio` 为准。生成物在 `internal/gen/`。在完整开发环境运行 `go -C client generate` 或在仓库根运行 `python3 tools/codegen.py --write`。

只有需要连接另行维护的旧服务时才显式使用 `client/story v1 ...`。旧宿主协议 `STORY_HOST_PROTOCOL=1` 也只供旧版集成。两者均不启动旧服务，不读取本机旧数据库。旧版草稿、开局和工坊命令不能用于 v2 工作区。[历史客户端文档](../docs/history/client/README.md)中的命令使用旧协议。
