# Meanwhile Language Tools

为 Meanwhile 蓝图 `.mw` 提供 VS Code 支持。首个目标为 **Linux x64 的工作区扩展宿主**（含在 Linux x64 上运行的 Remote SSH / WSL）。需要 VS Code 1.96 或更新版本。此版内置的 `mw-lsp` 需要 glibc 2.34 或更新版本和 `libgcc_s.so.1`。VSIX 已包含客户端运行依赖；安装、编辑和检查不需要 npm、Rust、Python、`mwc`、联网或启动 Meanwhile 服务。

## 安装与使用

在扩展视图选择 **从 VSIX 安装…**，或在目标宿主执行：

```sh
code --install-extension ./meanwhile-language-tools-linux-x64-0.1.0.vsix
```

打开工作区文件夹中的 `.mw` 或 `pack.toml`，或给未命名草稿选择 **Meanwhile** (`meanwhile-mw`)。仅在信任工作区内容时授予信任。

- **静态功能**：TextMate 着色、中文标识符、`//` 注释、括号与引号、缩进、按缩进及 `// #region` / `// #endregion` 折叠。输入 `mwcomponent`、`mwaction`、`mwevent`、`mwon` 或 `mwquery` 插入片段；`mwpack`、`mwuse` 只用于旧单文件。
- **检查**：受信任时启动一份内置服务。打开、编辑、保存或候选依赖变化后查看问题面板。状态栏 `MW` 显示当前文件状态，悬停查看详细结果。单击或执行 **Meanwhile: 检查当前蓝图**，对当前内存快照和依赖闭包执行完整检查，不必保存。
- **编辑**：按服务端能力启用大纲、悬浮、F12、补全和签名提示。跨包使用限定名，如 `std.math::min`；`use` 不导入短名。缺少精确位置时不保证能跳转。不会运行蓝图、改写源码或访问存档。
- **降级**：未受信任的工作区仅有静态功能。服务缺失、不兼容、启动失败或退出时状态为“未检查”，不自动循环重启。查看状态提示及输出面板 **Meanwhile**（扩展版本、打包时的 Git HEAD 和服务版本），排除问题后执行 **Meanwhile: 重启语言服务**。不从工作区选择可执行文件，也不会联网下载服务。

## 新建目录包

同一个目录中创建 `pack.toml` 和任意数量的 `.mw` 成员，例如：

```toml
[package]
name = "demo.wallet"
version = 1

[dependencies]
"std.math" = 1
```

```mw
// model.mw
component Wallet on node { availableCents: int, check AvailableCentsRange: availableCents >= 0 }
```

```mw
// read.mw
fn withdrawableCents(account: node, limitCents: int) -> int {
    return std.math::min(account:Wallet.availableCents, limitCents)
}
```

`std.math` 需在工作区依赖目录中。成员不写 `pack`、`use`。所有直属 `.mw` 都参与检查，按 UTF-8 文件名排序；草稿放子目录。不要混放 `blueprint.yaml` 或使用链接。`blueprint.mw` 也只是普通成员。没有清单时仍可用旧单文件格式。

- 打开清单或成员即可执行 **Meanwhile: 检查当前蓝图**。清单保留原有 TOML 文件关联。未保存的清单和成员一起参与检查；关闭未保存的文档后恢复磁盘内容。增删、重命名和清单变化会刷新检查并清除过期诊断。
- 在 `read.mw` 中输入 `account:Wallet.` 可以补全 `availableCents`，按 F12 跳到 `model.mw`。大纲仍只列当前文件。在依赖键或包限定名上按 F12 可跳到依赖包的清单或旧 MW 包头。

## MW 0.2 试写（旧单文件入口）

```mw
pack demo.wallet @1
component Wallet on node { availableCents: int, check AvailableCentsRange: availableCents >= 0 }
fn hasEnoughFunds(account: node, requestedCents: int) -> bool {
    return account:Wallet.availableCents >= requestedCents
}
fn balanceHint() on Wallet -> str {
    return match { self:Wallet.availableCents > 0 => "可用", _ => "余额不足" }
}

enum WithdrawalStatus { "pending", "processing", "failed", "rejected", "paid" }
component Withdrawal on node { status: WithdrawalStatus }
fn statusLabel() on Withdrawal -> str {
    return match self:Withdrawal.status {
        "pending" | "processing" => "处理中",
        "failed" => "打款失败",
        "rejected" => "已驳回",
        "paid" => "已打款",
    }
}
```

包 ID 保持 ASCII，也支持在包内使用中文标识符。示例中组件和枚举类型用 PascalCase，字段、函数和变量用 lowerCamelCase。`Withdrawal.status` 存储英文枚举值，`statusLabel()` 返回中文显示文案。

`mwfn` 插入普通函数，`mwmethod` 插入组件函数。调用使用声明顺序，如 `hasEnoughFunds(account, requestedCents)`；输入 `account:Wallet.` 可选字段 `availableCents` 或函数 `balanceHint()`，即便无参也保留括号。`mwmatch` / `mwmatchvalue` 插入条件或值匹配表达式，替代 `choose`。

动作内用 `mwguard` 插入带拒绝原因的守卫，`mwlet` 绑定局部值。`mwexists` 的边变量只在 `where` 中可用。`mwforedge` 逐边遍历，边引用的 `source()` / `target()` 始终按原方向取端点；原有 `for node in …` 仍遍历邻居。

`mwnode` / `mwedge` 插入节点或边，适用于顶层、`action`、`on` 和循环体。按 Tab 选中整个 `id` 子句后可删除，省略时用绑定名作为 ID。花括号内可以连续写多个组件，节点可以为空，边至少要有一个组件。端点、ID 和字段值都接受表达式。后续挂载或更新组件仍用 `mwpatch`。

```mw
component Scene on node { name: str }
component Passage on edge { open: bool }
component Exit on edge {}

node eastHall { Scene { name: "东厅" } }
node courtyard { Scene { name: "庭院" } }
edge gate from eastHall to courtyard id "east-gate" {
    Passage { open: true }
    Exit {}
}
```

名字只对当前作用域的后续语句可见，不能前向引用或在初值中读取自身。上例按顺序创建两个节点再连边。在 `eastHall` 的引用上按 F12 可跳到对应节点。在清单包里也可把节点放在 `01-rooms.mw`，边放在 `02-doors.mw`。同包顶层语句按成员文件名和文件内顺序合为无参数、要求 `write` 的 `Initialize` 动作，需显式调用。其他动作和事件反应不能直接使用这些局部名字。

## 多根工作区与依赖

设置按工作区文件夹读取，嵌套时使用最深根。设置或根列表改变会重启服务并同步已打开的文档。路径是相对该文件夹的字面路径，使用 `/`，不使用绝对路径、`..`、URI 或通配符。

```json
{
  "meanwhile.packRoots": ["packs", "extra"],
  "meanwhile.dependencyFiles": ["lib/math/pack.toml", "lib/shared.mw", "lib/types.yml", "lib/data.json"]
}
```

`packRoots` 默认 `["packs"]`；空列表也回退到 `packs`。每个根只发现 `分组/包目录/` 下的清单包或旧 `blueprint.mw`、`blueprint.yaml` 入口。`dependencyFiles` 默认 `[]`，可显式列举 `pack.toml`、`.mw`、`.yaml`、`.yml`、`.json`；清单或任一成员都指向整个包。仍需通过 `[dependencies]` 或旧 `use` 声明精确版本。工作区外的本地文件也会检查同目录的清单与成员，但不会发现外部依赖。无路径草稿只做单文件分析。

客户端通过 stdio 发送 `initializationOptions: { folders: [{ uri, packRoots, dependencyFiles }] }`。除了 `.mw` 和 `pack.toml`，仅同步上述候选 YAML/JSON 的打开、全文变更、保存和关闭，不为它们注册 MW provider。磁盘新增、修改和删除通过 `workspace/didChangeWatchedFiles` 转发。命令 `meanwhile.checkCurrent` 默认使用活动文档，也可传入已打开成员、清单或旧 MW 的 URI 字符串；LSP 请求为 `workspace/executeCommand`，`arguments: [uri]`，返回字符串。`meanwhile/status` 通知按 `{uri,state,message}` 分文件显示。

## 从仓库构建

构建机需要 Git、稳定版 Rust、Node.js 22+ 和 npm。请在**同一份干净检出**中构建服务和扩展。以下命令从仓库根目录开始；Cargo 使用独立清单和锁文件，保持默认 target 路径。

```sh
cargo build --locked --release --manifest-path tools/mw-lsp/Cargo.toml
cd editors/vscode
npm ci --ignore-scripts --registry=https://registry.npmjs.org
npm test
npm run package
```

`npm run package` 使用本地 `vsce package --target linux-x64`，预发布步骤重新编译 TS，检查 `../../tools/mw-lsp/target/release/mw-lsp` 为 x86-64 ELF 并复制到 `bin/mw-lsp`，记录提交，打包生产依赖及许可证。服务缺失时打包失败，不回退到旧副本。调试时可只执行 `npm run compile && npm run stage`，以本目录为扩展开发路径。`npm test` 不需要 Rust 服务或图形环境。

## 真实扩展宿主测试

从 `editors/vscode/` 运行。默认首次使用 `@vscode/test-electron` 下载 VS Code 1.96.4；已有离线安装可设置 `VSCODE_EXECUTABLE_PATH` 指向 **Electron 可执行文件**（例如解压目录的 `code`，而不是 `bin/code` 脚本）。桌面环境可省略 `xvfb-run -a`。

```sh
xvfb-run -a npm run test:host -- --static  # 刻意不提供二进制
xvfb-run -a npm run test:host -- --untrusted  # 有内置服务，受限模式不启动
xvfb-run -a npm run test:host                 # 重新暂存真实 release，使用开发扩展
xvfb-run -a npm run test:host -- --vsix ./meanwhile-language-tools-linux-x64-0.1.0.vsix
```

每次创建隔离的用户数据、扩展目录及多根合成工作区，结束后清理。VSIX 模式用本地 CLI 安装指定文件并验证加载的是生产扩展。宿主测试调用实际命令与 provider，不使用模拟服务；`--untrusted` 使用真实受限模式，其余测试关闭工作区信任提示。手工验收受限模式时，用新配置打开未受信任的文件夹，确认着色及片段可用、状态为未检查；授予信任后应无需重开文件即可检查。

在仓库中可只读打开 `packs/rpg/clothing/blueprint.mw`，在 `item:std.inventory::Placement.worn` 的 `worn` 上按 F12，应到 `packs/rpg/inventory/blueprint.mw` 的字段声明。打开 `tests/sdk/fixtures/battle.mw`，分别从 `Warrior.Attack` 和 `Mage.Attack` 跳转，应定位到不同实现。
