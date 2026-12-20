# mw-lsp

`.mw` 和 `pack.toml` 的独立 Rust 语言服务器。直接调用仓库内的 `meanwhile-blueprint` 和 `meanwhile-compiler`，不启动世界、不连接网络，也不执行用户脚本。VS Code 的安装包和用法见[插件说明](../../editors/vscode/README.md)。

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
- 对文件名为 `pack.toml` 的本地文件也发送全文同步，保留原有的语言 ID。清单可直接检查，依赖键支持悬浮和跳转到有源码位置的包名。无需同步其他 TOML 文件。
- 默认从 `workspaceFolders` 或 `rootUri` 下的 `packs/*/*/` 发现包。只有当前包与清单或旧 `use` 声明的传递闭包参与校验。自定义目录时在 `initialize` 中传入下面的 `initializationOptions`（其中 `uri` 为根的绝对文件 URI），配置改变后重启服务：

```json
{
  "folders": [{
    "uri": "file:///home/me/project",
    "packRoots": ["packs"],
    "dependencyFiles": ["lib/shared.mw", "lib/math/pack.toml", "lib/data.yaml", "lib/types.json"]
  }]
}
```

配置路径相对各自的工作区根。依赖的打开缓冲区覆盖磁盘内容；若想检查未保存的 YAML/JSON 依赖，也需同步相应文件，不需要为它们注册 MW 语言功能。执行 `workspace/executeCommand`，参数 `{"command":"meanwhile.checkCurrent","arguments":["file:///home/me/project/demo.mw"]}`，检查一个已打开的蓝图并返回状态文本。`meanwhile/status` 是补充的状态通知，含 `uri`、`state`、`message`。

## 清单包与快照

- 可以通过符号链接打开工作区根，跳转和诊断保留编辑器里的路径。工作区根下的包目录、清单和源码仍不允许使用链接。工作区外的文件会检查完整路径。
- 打开 `pack.toml` 或同级任意 `.mw` 都检查整个包。成员不写 `pack`、`use`。所有直属 `.mw` 普通文件按 UTF-8 文件名升序解析，`blueprint.mw` 也只是成员。无成员、混入 `blueprint.yaml`、链接、非普通文件或无效 UTF-8 均不能通过检查。没有清单时，资源树仍只认单个旧入口，独立 `.mw` 不吸收旁边的文件。
- `dependencyFiles` 指定清单或成员都索引同一个包；和 `packRoots` 重叠也只登记一次。仅打开文件不会把它变成别的包的候选依赖。即使没有工作区根，本地文件也会检查直接父目录的清单和成员，但不搜索上级或其他依赖目录。无文件路径的草稿保持单文件语法。
- 未保存的清单和成员覆盖磁盘，包括新文件。关闭缓冲区后恢复磁盘快照。请监听清单、直属 `.mw`、`blueprint.yaml` 以及其他显式依赖；改名同时通知旧路径删除和新路径创建。变更会取消旧检查、清理旧诊断并重新验证。每个快照内，同包打开的文档共用一次检查和状态。依赖出错时，除原始位置外还标记根包的依赖键。
- 同包跨文件使用短名，如 `Wallet`；跨包使用限定名，如 `std.inventory::Placement`。补全、定义、悬浮与签名使用包级符号，大纲和语义着色只看当前文件。编译器的文档序号选择包，`Span.file` 选择清单或原始成员，再用该文件的内容转换为 UTF-16。

## MW 0.2 编辑行为

- 包级和操作级 `guide` 使用前端语法诊断。`entry`、`views` 和 `from` 只补全或跳转到视图和查询；`components` 及其字段按组件解析。`when` 使用可见包的焦点变量，不借用操作参数；`bind` 左侧是参数、右侧是焦点。支持 `semanticTokens/full` 的编辑器还可高亮 `guide` 块标记、读操作、组件和函数引用。
- 普通函数（如 `fn canReview(actor: node) -> bool`）与组件函数（如 `fn balanceHint() on Wallet -> str`）分开查找。补全插入位置参数或空括号；签名提示按源码顺序计数，忽略嵌套调用、`match` 分支中的逗号。跨包普通函数使用限定名，如 `std.math::min`，不从 YAML/JSON 的映射顺序推测签名。
- 包 ID 仍为 ASCII；中文声明、引用、补全替换和诊断使用同一套 UTF-8 字节范围转 UTF-16 坐标。`let`、`node` 和 `edge` 的后续引用、组件字段、`exists … where` 候选边与 `for` 循环变量可跳转。边端点内建函数提供提示，不伪造定义位置。
- 顶层、`action`、`on` 和循环体内都可写 `node hall { Scene { name: "大厅" } }` 或 `edge door from hall to yard id "gate" { Route {} }`。省略 `id` 时以绑定名为 ID。端点、ID 和字段值按普通表达式补全；实体块内补全组件及其字段，后续更新仍用 `patch`。新名字只在当前作用域的后续语句可见，不能在自身初值中使用。
- 同包顶层实体按成员文件顺序、文件内源码顺序组成无参数的 `action Initialize() requires write`，需显式调用。补全和跳转只认同包排在当前实体之前的顶层绑定，其他动作、事件反应和依赖包不可见。大纲列出当前文件的各个实体，不为隐式动作虚构源码位置。
- `guard … else`、`match`、`exists`、节点与边创建及遍历沿用 Rust 前端检查。补全不是类型检查器；无法从源码确定为 `edge` 的表达式不推测端点。旧声明、`choose` 和旧具名调用按前端诊断迁移，不自动改写。

## 边界

语法恢复由 `mw::analyze_source` 或 `mw::analyze_member_at` 记录声明范围和语法角色，不会把残缺声明导出为可执行蓝图。严格检查使用 `Document::from_source` 或 `package::parse_header` + `mw::parse_package`，再调用 `compile_mw`。成员语法错误可通过 `mw::syntax_member` 一次报告多处，语义检查与 `mwc` 一样报告首个错误。编辑缓存只存在于进程内。检查如果遇到依赖缺失、同版本多来源、循环、包目录扫描超限等情况不会报告成功。

测试中的 [stdio 回放](tests/protocol.rs)直接启动真实二进制，覆盖 UTF-16 位置、编辑防抖、未保存清单与成员、关闭恢复、跨文件导航、旧新包互相引用和改名后的诊断清理。[目录测试](src/workspace/tests.rs)使用临时目录验证顺序、候选去重、冲突、链接和依赖边界。前端或编译器改动后请重新构建服务并重打 VSIX；单独更新 `mwc` 不会更新已安装的插件。
