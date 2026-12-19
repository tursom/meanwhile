# mw-lsp

`.mw` 的独立 Rust 语言服务器。直接调用仓库内的 `meanwhile-blueprint` 和 `meanwhile-compiler`，不启动世界、不连接网络，也不执行用户脚本。VS Code 的安装包和用法见[插件说明](../../editors/vscode/README.md)。

## 构建与测试

在仓库根目录用稳定版 Rust：

```sh
cargo build --locked --release --manifest-path tools/mw-lsp/Cargo.toml
cargo test --locked --manifest-path tools/mw-lsp/Cargo.toml
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-blueprint -p meanwhile-compiler
```

工具单独锁定依赖，不改变 `native/v2` 工作区。未设置 `CARGO_TARGET_DIR` 时产物为 `tools/mw-lsp/target/release/mw-lsp`。`--version` 输出版本；不加参数通过标准输入输出交换 LSP 消息。不要将 `mwc` 当作语言服务器启动。

## 接入其他编辑器

- 使用 LSP `initialize` → `initialized`，位置编码 UTF-16，文档同步方式 Full。发送 `didOpen`、`didChange`、`didSave`、`didClose`，对候选文件的磁盘变化发送 `workspace/didChangeWatchedFiles`。关闭时发送 `shutdown`、`exit`。
- 对 `.mw` 使用 `languageId: "meanwhile-mw"`；untitled 草稿也可用此语言 ID。服务通过 `textDocument/publishDiagnostics` 推送诊断，支持 `documentSymbol`、`definition`、`hover`、`completion` 和 `signatureHelp`。只为可定位的声明返回定义。
- 默认从 `workspaceFolders` 或 `rootUri` 下的 `packs/*/*/blueprint.{mw,yaml}` 建立目录。只有当前文件与显式 `use` 的传递闭包参与校验。独立文件无法发现工作区依赖时，请传入工作区根。自定义目录时在 `initialize` 中传入下面的 `initializationOptions`（其中 `uri` 为根的绝对文件 URI），配置改变后重启服务：

```json
{
  "folders": [{
    "uri": "file:///home/me/project",
    "packRoots": ["packs"],
    "dependencyFiles": ["lib/shared.mw", "lib/data.yaml", "lib/types.json"]
  }]
}
```

配置路径相对各自的工作区根。依赖的打开缓冲区覆盖磁盘内容；若想检查未保存的 YAML/JSON 依赖，也需同步相应文件，不需要为它们注册 MW 语言功能。执行 `workspace/executeCommand`，参数 `{"command":"meanwhile.checkCurrent","arguments":["file:///home/me/project/demo.mw"]}`，检查一个已打开的蓝图并返回状态文本。`meanwhile/status` 是补充的状态通知，含 `uri`、`state`、`message`。

## MW 0.2 编辑行为

- 包级和操作级 `guide` 使用前端语法诊断。`entry`、`views` 和 `from` 只补全或跳转到视图和查询；`components` 及其字段按组件解析。`when` 使用可见包的焦点变量，不借用操作参数；`bind` 左侧是参数、右侧是焦点。支持 `semanticTokens/full` 的编辑器还可高亮 `guide` 块标记、读操作、组件和函数引用。
- 普通 `fn` 与组件 `fn … on 组件` 分开查找。补全插入位置参数或空括号；签名提示按源码顺序计数，忽略嵌套调用、`match` 分支中的逗号。跨包普通函数使用 `包名::函数名`，不从 YAML/JSON 的映射顺序推测签名。
- 包 ID 仍为 ASCII；中文声明、引用、补全替换和诊断使用同一套 UTF-8 字节范围转 UTF-16 坐标。`let` 和 `create` 后续引用、`patch` 组件字段、`exists … where` 候选边与 `for` 循环变量可跳转。边端点内建函数提供提示，不伪造定义位置。
- `create node as hall id "hall"` 可单独使用；`create edge from event.a to event.b as door id event.route_id` 后必须紧接 `patch door:Route { … }`。首次挂载时，补全只推荐 `door` 作为目标，字段值还不能读取 `door`。组件一律通过 `patch` 挂载，不再在 `create` 中指定组件或字段。
- `guard … else`、`match`、`exists`、节点与边创建及遍历沿用 Rust 前端检查。补全不是类型检查器；无法从源码确定为 `edge` 的表达式不推测端点。旧声明、`choose` 和旧具名调用按前端诊断迁移，不自动改写。

## 边界

语法恢复由 `mw::analyze_source` 记录声明范围和语法角色，不会把残缺声明导出为可执行蓝图。严格检查使用 `Document::from_source` 与 `compile_mw`；语法诊断可以有多条，语义检查与 `mwc` 一样报告首个错误。编辑缓存只存在于进程内。检查如果遇到依赖缺失、同版本多来源、循环、包目录扫描超限等情况不会报告成功。

测试中的 [stdio 回放](tests/protocol.rs)直接启动真实二进制，覆盖 UTF-16 位置、编辑防抖、未保存依赖、关闭恢复、迁移诊断、跨包字段与函数。前端或编译器改动后请重新构建服务并重打 VSIX；单独更新 `mwc` 不会更新已安装的插件。
