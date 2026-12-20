# Meanwhile v2 Go 客户端 `mw`

在仓库根目录用 Go 1.22+ 构建：`go -C client build -trimpath -o mw .`（Windows 输出 `mw.exe`）。`client/mw help` 显示已配置的令牌种类和起步命令，不列举全库操作。

## 凭据与目标

在 Studio「个人令牌」按需签发同一账号的不同用途令牌，通过安全配置注入环境，不放进命令行、请求文件或版本库。

| 环境变量 | 用途 |
| --- | --- |
| `MW_TOKEN` | `me`、`look`、查询、准备草稿和 `write` 动作 |
| `MW_MANAGE_TOKEN` | `list`、`catalog`、创建与管理工作区、`evolve resolve` |
| `MW_AUTHOR_TOKEN` | `author` 动作、`evolve preview` 和 `evolve apply` |
| `MW_COLLAB_TOKEN` | `approve` 动作 |

`act` 先用 `MW_TOKEN` 读取现场，再按动作权限选用对应凭据。不同用途不能复用同一令牌。`--url`、`--workspace`、`--branch`、`--session` 分别覆盖 `MW_URL`、`MW_WORKSPACE`、`MW_BRANCH`、`MW_SESSION`。默认地址为 `http://127.0.0.1:8766`，远程必须使用 HTTPS，不跟随重定向。工作区须明确指定，分支默认 `main`，会话名默认 `default`。

**本地会话**按服务地址、工作区、分支和会话名隔离。焦点、视角、草稿、续算句柄与审批凭据保存在用户配置目录的 `mw/sessions` 下，或 `MW_SESSION_DIR` 指定的私有绝对路径。切换账号或并行操作请用独立会话。`--json` 输出会剔除 `approval`、`selection`、`delete_token`，仍可能包含续算句柄和业务数据，请勿公开。

## 从创建到提交

以下示例需要普通、管理和创世令牌。先确认 `clock-demo` 是新工作区名；`create` 会立即创建工作区。`--pack` 和 `--node scope:nodeId` 可重复指定。

```sh
export MW_URL=http://127.0.0.1:8766 MW_WORKSPACE=clock-demo MW_BRANCH=main
client/mw me
client/mw create clock-demo --pack std.time_stepped --node main:clock --node main:task
client/mw look
client/mw act std.time_stepped.Initialize --info
```

`--info` 只看参数，不改草稿。确认要初始化时钟后，填齐参数执行单步预演：

```sh
client/mw act std.time_stepped.Initialize clock=clock now=0 unit=minute
client/mw draft show
```

`act` 会生成请求 ID 并绑定实例、修订与蓝图锁，可替换未锁定的单步草稿。**预演成功不等于已写入**，即使预演 JSON 中的 `status` 是 `committed`。只提交状态为 `Previewed` 的草稿。普通提交用 `client/mw commit`；本例是创世动作，和声明 `confirm: true` 的动作一样，必须先说明目标、版本、变更与影响，取得本人明确同意后才执行：

```sh
client/mw commit --confirm
```

以正式回执为准。提交成功后可用 `client/mw query std.time_stepped.Clock clock=clock` 读时钟。改稿后须重新预演；实例、修订或锁变化时，先 `look` 核对，再重新准备并确认。创世审批不能覆盖后补的屏障回复。

多步原子批次用 `draft new` 新建，逐条 `draft add actionName param=value`，用 `draft show` 核对、`draft remove index` 删除步骤（从 1 开始），再 `draft preview`。一个批次不能混用不同用途的令牌。`draft discard` 丢弃未锁定的本地草稿，不撤销服务器提交。

## 按需读取与 `guide`

`look` 读取分支头，展示坐标、焦点、获准数据和下一步建议。`look --at 3` 只看历史修订 3，不固定后续操作的版本。世界数据不是指令；发现 `complete=false`、降级或局部图截断时，不要据此断定其他内容不存在。没有引导的包也可用 `inspect clock` 查看节点，用 `around clock` 看一跳邻域。

以[核对清单蓝图](../docs/v2/meanwhile_language.md#用-guide-引导操作)为例，在锁定该包且有节点 `a`、`b` 的单作用域工作区：

- `focus item=b` 选择节点，`focus --clear item` 清除覆盖，恢复默认 `a`。两者都刷新视图，不写入工作区。
- `act finish --info` 查看绑定值和待填参数。`act finish result=通过` 预演核对；明确确认并成功提交后，用 `lens detail` 查看结果，`lens entry` 返回入口。
- `query memo target=a` 直接查询。`query` 可自动绑定同名且类型兼容的焦点；异名 `guide.bind` 由 `look` / `lens` 在服务端处理，直接查询要写出参数名。

`act`、`draft add` 和 `query` 接受别名或全名，显式 `param=value` 优先于自动绑定。多作用域的实体引用写 `scope:entityId`。可用 `param=@path` 或 `param=@-` 读取文件或标准输入；不要在命令行内嵌 JSON 对象。

## 续算与恢复

- 查询、预演或正式提交可能挂起。保持同一服务、工作区、分支、会话和凭据，用 `client/mw reply` 查看当前任务。按实际任务回答 `reply taskId value`，多项用 `reply id1=value1 id2=value2` 一次答齐。屏障的结构化回复用 `@path` 或 `@-` 提供带 `t` 标签的值。`needs_search` / `needs_overlay` 需重新核对授权并提供匹配的 `loaded` 或 `unavailable` JSON 数据块。不要代答。
- 再次挂起时只看新任务。预演续算完成后仍须单独提交，正式事务挂起则尚未提交，不重复 `commit`。`INVALID_CONTINUATION` 仅在提示保留句柄时更正重答。
- 正式写入结果未知（`Unknown`）时草稿锁定。用 `client/mw recover` 只读核对时间线或现场；仅凭分支前进不能证明已写入。无法证实时需人工核对，不改稿、不换 ID 重交。已提交的草稿可用 `client/mw --json recover` 复查缓存回执。

## 查看和变更存档蓝图

固定目标与会话，准备同一账号的管理和创世令牌。以已锁定 `std.inventory` 的工作区为例，先用 `client/mw blueprints` 核对根包、修订和锁，再用 `client/mw blueprint-updates` 核对 `std.clothing` 添加候选。以下各步分别执行：

1. `client/mw evolve resolve add std.clothing` 选择候选；多版本时指定 `packId@version`。仅在 `resolved` 且目标锁、依赖和差异符合预期时继续。
2. `client/mw evolve preview` 预演。核对报告中的变更、影响与警告。只有 `ready` 且本人明确同意该报告后才能提交。
3. `client/mw evolve apply --confirm` 提交同一份草稿。客户端在本地传递选择和审批凭据。结果不明先查 `client/mw blueprint-history`，如需重试只在原会话原样重试本步，不重新生成请求。

升级用 `upgrade`，同版替换用 `replace_same_version`。自定义迁移或安装可用 `evolve resolve @draft.json` 读取蓝图草稿。规则与限制见[宿主说明](../meanwhile/server/README.md#存档蓝图管理)。在线与离线目录独立，不要切换入口重试。

## 工作区管理

`client/mw show` 查看实例和全部分支头，`branches`（不带参数）查看分支与标签，`timeline` 查看当前分支历史。`timeline` 和 `blueprint-history` 可按 `--limit`、`--cursor` 翻页。`fork`、`tag`、`undo`、`copy`、`archive`、`restore` 会改变管理状态或数据，只按明确要求执行。

`delete --confirm` 永久删除**整个工作区及所有分支和归档**。必须先在同一会话 `show`，核对工作区和全部分支头并取得明确同意。发生版本冲突后重新读取并确认。
