# Meanwhile v2 Go 客户端

在仓库根运行 `go -C client build -trimpath -o story .`。Windows 输出用 `story.exe`。`client/story --help` 查看命令。默认地址为 `http://127.0.0.1:8766`，可用 `STORY_URL` 或 `--url` 指定基址。远程服务必须使用 HTTPS。CLI 不跟随重定向，不自动改用另一组凭据或版本。

`--workspace` 或 `STORY_WORKSPACE` 选择工作区，`--branch` 或 `STORY_BRANCH` 选择分支。`--save` 保留为工作区名称别名。请求体可以放在文件中，也可用 `-` 从标准输入读一个 JSON 对象。未指定文件时默认读取标准输入。`--json` 保留原始 JSON，默认输出缩进后的 JSON。

| 用途 | 令牌变量 | 常用命令 |
|---|---|---|
| 读取与执行 | `STORY_TOKEN` | `context`、`query`、`verify`、`apply`、`turn`、`resume` |
| 管理 | `STORY_MANAGE_TOKEN` | `list`、`packs`、`stories`、`create`、`show`、`studio`、`timeline`、`branches`、`fork`、`tag`、`undo`、`copy`、`archive`、`restore`、`delete` |
| 创世 | `STORY_AUTHOR_TOKEN` | `author-preview`、`author-apply` |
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

## 创世预演与确认

`author-preview` 只有完整跑完才签发 `approval`。创世审批不能覆盖后补的屏障回复。遇到屏障时服务以 `422 GUARD_REJECTED` 终止本次操作，未写入，不保留续算句柄。请调整草稿，核对分支头后重新预演。

核对预演结果和玩家指令，等待玩家明确确认。仅在同一工作区、分支和修订上，向原稿添加返回的 `approval` 与 `confirm=true` 后提交 `author-apply`。改稿、变更版本或缺少审批时须重新预演确认。

## 删除工作区

`delete` 会永久删除整个工作区，包括所有分支和归档。先用 `client/story --workspace ID --json show` 核对 `id` 和全部 `branches`。确认删除后，用 `client/story --workspace ID --branch main delete -` 提交 JSON 对象，`expected_rev` 填此次 `branches.main` 的值，`delete_token` 原样填写同次返回的字符串，并显式传 `confirm=true`。选择其他分支时使用该分支的修订号。

同名重建、增加分支或任一分支推进都会使旧凭据失效。收到 `VERSION_CONFLICT` 后重新 `show` 并核对全部分支，重新确认后再提交。

## 契约与兼容性

`apply --help` 和 `query --help` 无需网络即可查看构建时的操作及查询表，插件包和已锁定的历史版本以 `studio` 为准。生成物在 `internal/gen/`。在完整开发环境运行 `go -C client generate` 或在仓库根运行 `python3 tools/codegen.py --write`。

只有需要连接另行维护的旧服务时才显式使用 `client/story v1 ...`。旧宿主协议 `STORY_HOST_PROTOCOL=1` 也只供旧版集成。两者均不启动旧服务，不读取本机旧数据库。旧版草稿、开局和工坊命令不能用于 v2 工作区。[历史客户端文档](../docs/history/client/README.md)中的命令使用旧协议。
