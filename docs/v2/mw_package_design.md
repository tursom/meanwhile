# MW 目录包设计：`pack.toml` 与多文件源码

**状态：第一阶段已实现。** 参阅[可运行示例](examples/survey)、[MW 0.2](meanwhile_language.md) 和[蓝图开发](../../README.md#用-mw-编写蓝图)。下文特别标出的后续选项不属于当前语法。

## 1. 设计决定

**一个目录声明一个包，一个包可以有任意多个平等的 `.mw` 源文件。** `pack.toml` 是包身份、版本和直接依赖的唯一来源。源码描述领域逻辑，不声明自己属于哪个版本，也不负责选择依赖版本。

| 作者想做的事 | 应当改哪里 |
|---|---|
| 把日志功能从世界蓝图中拆出来，仍与世界一起发布 | 移动完整声明到同目录的 `journal.mw`，不用注册文件 |
| 升级当前包，或改用另一个版本的依赖 | 改 `pack.toml`；仅在接口不兼容时改业务代码 |
| 让日志功能可独立安装、复用、升级 | 新建目录和 `pack.toml`，在使用方声明依赖 |
| 调整面向主持人的引导、操作说明和查询入口 | 改 `.mw` 中的 `guide`，它仍是蓝图语义的一部分 |

不设主源文件，不按文件名创建命名空间，不按同名跨目录合并包。第一阶段不引入 `include`、`mod`、文件私有性、依赖下载、版本范围或新的锁文件。包目录是源码边界；工作区仍锁定标准蓝图，而不是源码目录。

## 2. 最小示例

下面是一个依赖 `std.math` 的测量包。即使只有一个源文件，也使用相同的清单格式。目录名 `survey` 仅用于组织文件，包名以清单为准。

```text
packs/demo/survey/
├── pack.toml
├── reading.mw
└── sample.mw
```

`pack.toml`：

```toml
[package]
name = "demo.survey"
version = 1
title = "距离测量"
description = "根据采样值计算整数距离"

[dependencies]
"std.math" = 1
```

`reading.mw`：

```mw
view Reading() {
    project where node has Sample {
        distance: distance(node:Sample.squared),
    }
}
```

`sample.mw`：

```mw
component Sample on node { squared: int, check SquaredRange: squared >= 0 }

fn distance(n: int) -> int {
    return std.math::isqrt(n)
}
```

`reading.mw` 排在 `sample.mw` 前面，仍能引用后者的组件和函数。外部看到的是一个 `demo.survey` 包、一个 `demo.survey.Sample` 组件和一个 `demo.survey.Reading` 视图，不会出现 `reading` 或 `sample` 子包。

大型包建议按业务能力拆分。例如 [nightbus](../../packs/story/nightbus/blueprint.mw) 可拆为 `world.mw`、`passenger.mw`、`facilities.mw`、`journal.mw`、`lore.mw`、`signal.mw`、`clock.mw`。光讯组件、公式、动作和读数视图放在 `signal.mw`，而不是分散到四个按语法类别命名的文件里。

## 3. 清单契约

`pack.toml` 使用 UTF-8 TOML 的受限写法（最多 1 MiB）：显式表头、单行键值、单引号或双引号字符串、无符号十进制整数和 `#` 注释。不接受内联表、多行字符串、数字分隔符或其他进制。拒绝未知字段、重复键、错误类型和缺失的必填项。报错指向清单中的具体位置。

| 清单字段 | 约束 | 对应的标准蓝图字段 |
|---|---|---|
| `package.name` | 必填；沿用 MW 包 ID 校验，点分 ASCII 标识符 | `pack.id` |
| `package.version` | 必填；沿用现行 `u32` 整数包版本，不是 MW 语言版本 | `pack.version` |
| `package.title`、`package.description`、`package.license` | 可选字符串，仅供包目录和发布工具展示 | 不写入标准蓝图，不覆盖 `guide` |
| `dependencies` | 可选；包 ID 到精确整数版本的映射，未写即无依赖 | `requires`，每项为 `{id, version}` |

带点的依赖名必须作为一个 TOML 键，例如 `"std.math" = 1`。`std.math = 1` 会产生嵌套表，应提示给键加引号。版本不写 `@`，不接受 `"1"`、`"^1"`、`1.0` 或 `latest`。依赖按清单中的声明顺序生成 `requires`，便于逐项保留原 `use` 顺序和错误位置；不得依赖哈希表遍历顺序。

包管理工具只读清单即可列出包和直接依赖，无须先解析业务源码。解析清单不意味着依赖已满足：完整检查仍由[现有依赖图校验](../../native/v2/crates/compiler/src/passes/dag.rs)处理缺包、版本不匹配和环。同一次编译中一个包 ID 只能出现一次，即使版本不同也不能共存。资源库可以保存多个版本，不等于一次编译可以选中多个版本。

### `use` 的职责

- **第一阶段**：清单包内不写 `pack` 或 `use`。本包用短名，跨包写 `std.math::isqrt` 这样的完整限定名。沿用现有依赖闭包和组件成员可见性，不因目录相邻或编辑器打开了某个包而获得访问权。`component … requires …` 和动作权限声明不属于包依赖，不搬入清单。
- **后续可选**：`use std.math as math` 或 `use std.spatial::Spatial` 只在当前文件内引入缩写，不含版本，不增加依赖，不改变其他文件的名称解析。别名冲突须报错。第一阶段不接受这些写法。

## 4. 文件发现与兼容边界

资源树仍只检查 `packs/<group>/<package>/`。先识别目录模式，再读取源码；不通过试编译失败后切换模式。独立路径入口只检查指定目录或指定文件的直接父目录，不向上搜索整个仓库。

| 包目录内容 | 行为 |
|---|---|
| `pack.toml` + 一个或多个 `.mw` | 清单包。收集所有直属 `.mw` 普通文件；`blueprint.mw` 如存在也只是普通成员 |
| `pack.toml` + 带旧 `pack` 或 `use` 头的 `.mw` | 报错，提示将元数据移入清单；即使值相同也不接受双写 |
| `pack.toml` + `blueprint.yaml`，或清单包没有 `.mw` | 报错；不回退到旧入口，不发布空缺源码的包 |
| 无清单，只有旧 `blueprint.mw` 或 `blueprint.yaml` 入口 | 保持旧单文件语义，不自动吸收旁边的 `.mw` |
| 无清单，两个旧入口同时存在 | 保持双源冲突错误 |
| 无清单、无旧入口 | 资源树不发现该目录；显式传入的独立旧 `.mw` 仍按原语法处理 |

不递归、不展开通配符、不跟随符号链接。对候选清单和源码中的链接、非普通文件、越界路径、不可读或非 UTF-8 输入报错，不静默漏编。草稿和测试样例放在 `drafts/`、`tests/` 等子目录；**任何直属 `.mw` 都会参与编译**。`studio.yaml`、`views/` 和 `vectors.yaml` 保持原位置和原用途，不是清单依赖，也不参与 MW 编译。

## 5. 编译与顺序

```text
pack.toml ──→ 包头、直接依赖及其位置 ────────────┐
reading.mw ─→ 文件级声明 + 来源 ─┐               │
sample.mw ──→ 文件级声明 + 来源 ─┴→ 包级符号表 ←─┘
                                      ↓
                            统一解析引用、检查、降级
                                      ↓
                          一个标准 BlueprintDoc
                                      ↓
                             原有编译器与运行时
```

1. 文件发现与读取在工具层完成。向 [MW 前端](../../native/v2/crates/blueprint/src/mw/mod.rs)传入清单信息和具名源码快照；解析器不自行打开文件。包名在解析声明时已知，不伪造源码头。
2. 每个文件独立分词、解析完整顶层声明。不能跨文件续写括号、注释或声明体。禁止拼接文本，也不能先把每个文件降级成独立蓝图再合并 JSON。
3. 按现有命名空间规则收集整个包的签名，再统一解析引用、展开组件成员并降级。跨文件前向引用合法；重复声明同时标出两处位置，不能以后者覆盖前者。包级 `guide` 全包至多一个，原有递归限制和权限检查不变。
4. 文件按相对文件名的 UTF-8 字节升序排列，区分大小写，不按语言环境或文件系统返回顺序排序。文件内保留源码顺序。对 `on` 反应等有序列表，以此顺序追加；不重新排列参数、`match` 分支或 `guide.note`。
5. **确定性不等于重命名无影响。** 若 `a.mw` 和 `b.mw` 都有反应，把 `a.mw` 改名为 `z.mw` 可能改变反应列表和摘要。对相对顺序有要求的反应应放在同一文件内；迁移时若无法保持原顺序，先集中到 `reactions.mw`。不为此引入新的运行时优先级。

### 来源与错误定位

作者工具为每个输入分配 `SourceId`，位置使用 `(SourceId, Span)`；字节范围和行列号都相对原文件。清单字段、声明、跨包调用和降级后的规则路径都保留来源。缺依赖指向 `pack.toml` 对应键，调用参数错误指向调用文件，重名诊断附带首次声明的位置。LSP 再按所属文件转换字符位置。

来源、文件名、清单展示字段、编辑器索引和校验专用动作只存在于工具侧。标准输出仍是 [`meanwhile.blueprint/2`](../../native/v2/crates/blueprint/src/ast.rs)。不改内核指令、PyO3 六入口、HTTP 信封、存档格式或工作区蓝图锁。等价拆分应产生相同的标准文档和编译摘要；已有工作区不会因磁盘源码改变而升级。

## 6. 工具行为

以下命令假设示例按第 2 节放在 `packs/demo/survey/`（仓库示例实际位于 `docs/v2/examples/survey/`）。前三条以同一个包为检查单位，依赖仍由调用方显式提供；清单描述需要什么，不指示去哪里下载或搜索。

```bash
mwc check packs/demo/survey/ --dep packs/std/math/blueprint.mw
mwc check packs/demo/survey/pack.toml --dep packs/std/math/blueprint.mw
mwc check packs/demo/survey/reading.mw --dep packs/std/math/blueprint.mw
mwc export packs/demo/survey/
mwc check --packs packs --summary
```

| 入口 | 目标行为 |
|---|---|
| [`mwc`](../../native/v2/crates/compiler/src/bin/mwc.rs) | `check`、`export`、`inspect`、`diagram` 接受清单包目录、清单或成员文件，作用于整包。`--dep` 可传清单包或旧依赖文件。单包 `export` 仍不替代完整语义检查；`--packs` 每包只输出一份文档 |
| `mwc syntax`、标准输入 | 对路径明确的成员只做该文件的声明语法检查；裸 `-` 保留旧单文件契约，不推断当前目录为包，也不偷偷读取相邻文件 |
| [Python SDK](../../meanwhile/sdk/mw/__init__.py)、宿主、[codegen](../../tools/codegen.py) | `read_packs`、`compile_packs` 继续调用同版本 `mwc`。路径读取按包解析，`read_documents` 保持输入输出一一对应，批量传入同包多个成员时提示只传一次。纯文本 `parse_mw`、`compile_mw` 不按 `filename` 访问磁盘。私有 SDK 适配保留多文件来源，不扩展公开蓝图 |
| [LSP](../../tools/mw-lsp/src/workspace/catalog.rs) / VS Code | 与 CLI 共用目录判定和排序规则。成员文件共享包级检查、补全和定义跳转，大纲仅列当前文件。用未保存的清单和源码覆盖磁盘快照；增删、改名及清单变更使相关检查失效，丢弃过期诊断 |
| [Studio](../../meanwhile/apps/core/studio_assets.py) 与测试工具 | 识别 `pack.toml` 作为新的包标记，保留配置、视图资源的独立校验及警告。将直接读取 `blueprint.mw` 的测试、示例与构建脚本逐步改为按包读取 |

## 7. 迁移与验收

**先搬元数据，再拆业务代码。** 旧包与清单包可以在同一资源树中互相依赖；不要求所有作者同时迁移。没有清单的独立 `.mw` 示例和旧 YAML 包仍可使用。

以 `story.nightbus` 为例，先记录原包导出、依赖闭包编译摘要和行为基线。把头部的 `pack story.nightbus @1`、`use std.spatial @1`、`use std.math @1` 原序迁到同目录 `pack.toml`：

```toml
[package]
name = "story.nightbus"
version = 1

[dependencies]
"std.spatial" = 1
"std.math" = 1
```

删除这三行后，先保留原 `blueprint.mw` 文件名和正文。核对标准文档相等，再按业务拆分并复验。比较时忽略 JSON 对象键顺序，不忽略数组顺序。发现差异先查依赖、反应、参数和合成声明，不通过升版本或重写存档掩盖差异。仅搬迁源码无需升级包版本。

### 建议实施顺序

1. **清单与发现**：按[冻结契约](v2_frozen_contracts.md)核对 TOML 解析依赖，若超出白名单先提交变更说明。建立共用的包输入模型和发现测试，覆盖旧包、新包、混合树、冲突、非法键及链接边界。
2. **前端与诊断**：实现无头声明解析、包级合并和来源映射。覆盖跨文件组件成员、函数前向引用、重名、重复 `guide`、反应顺序、中文诊断位置；打乱文件读取顺序仍应得出相同结果。
3. **工具接入**：对同一组合成输入比较 CLI、SDK、LSP 的包归属、标准文档或诊断；检查清单未保存、成员增删改名、缺依赖、版本不符、依赖环、Studio 资产发现和旧单文件入口。
4. **试迁移与发布**：先在临时目录验证单文件与多文件等价，再选一个实际包试迁移。运行相关 Rust、Python、LSP 测试和 `python3 tools/codegen.py --check`，核对标准文档、编译摘要及行为向量。更新语言手册和命令帮助后再批量迁移。旧入口的移除另行决定。
