# 全局组件 ID 与 128 位边过滤

一组共同编译的蓝图共享一个 `CompTypeId(u32)` 编号空间。**ID 0～127 专供能挂到边上的组件使用**。编号本身就是位图中的位置。`CompBitset` 仍由两个 `u64` 组成，每个邻接条目的位图占 16 字节，无需额外的编号映射表。

例如，一个世界有 500 种节点组件和 2 种关系组件。两种关系组件使用 0、1，2～127 留空，节点组件使用 128～627。第 129 种可挂边组件可以使用 ID 128，此时节点组件从 129 开始。128 限制的是单个位图能直接表示的组件种类，世界仍可声明更多组件。

## 编译时分配

[访问检查](../../native/v2/crates/compiler/src/passes/access.rs)遍历动作、反应、查询和视图，包含 `step_loop` 与 `for_each` 的嵌套语句。编译器按照蓝图依赖关系解析组件引用，用全限定名汇总所有图算子的 `required_any` 与 `required_all`。同名的局部组件和依赖组件各自计入。

[模式检查](../../native/v2/crates/compiler/src/passes/schema.rs)按照下表从上到下分配编号。每个组件只进入首个匹配的组，组内按 `<pack>.<component>` 全限定名的字典序排列。`Node` 始终属于最后一组，在边过滤条件中误用 `Node` 会导致编译失败。

| 顺序 | 候选组件 | 原因 |
| --- | --- | --- |
| 1 | `required_any` 中的 `Edge` 或 `Any` | 任一成员溢出，整组或条件都要延后求值 |
| 2 | `required_all` 中其余的 `Edge` 或 `Any` | 每个低编号成员都可以独立提前排除候选边 |
| 3 | 其余 `Edge` | 专用于边的组件优先 |
| 4 | 其余 `Any` | 同时可用于节点和边 |
| 5 | `Node` | 从 `max(128, 可挂边组件数)` 开始分配 |

`primary_comp` 使用完整的 `u32` 索引键，单独使用它不会提升分配顺序。`edge_guard` 中手写的 `has()` 也不参与排序。分配依据是声明的查询条件，运行时访问频率不会改变编号。

同一套蓝图以不同输入顺序编译，编号一致。增加纯节点声明不会挤走任何边位。改变过滤条件、组件名或包组合可能改变编号。调用方应从当前编译结果的 `comp_by_name` 或 `CompiledSummary.schemas[name].id` 取值。编号允许有空洞，不能用声明数量推导最大 ID，也不能把 ID 当作紧凑数组下标。

## 运行时如何筛选

[存储层](../../native/v2/crates/store/src/graph.rs)为声明了 `edge_index: true` 的组件维护入边和出边索引。编号 0～63 对应 `lo`，64～127 对应 `hi`。高编号组件仍保存在边本体中，也能建立主索引。

[编译器](../../native/v2/crates/compiler/src/passes/lower/graph.rs)将可直接检查的条件写入 `EdgeFilter`，其余条件与已有的 `edge_guard` 合并。[运行时](../../native/v2/crates/runtime/src/view/adjacency.rs)扫描邻接记录时先屏蔽不可见位，再用位图排除不匹配的记录。事务内变动的边需要结合当前写集复核。通过初筛的边仍要检查访问权限、端点和剩余条件。

假设 `A` 为 0，`B` 为 127，`C` 为 128，且 `C` 已启用边索引。

| 过滤条件 | 邻接索引和位图 | 后续表达式 |
| --- | --- | --- |
| `primary_comp: C` | 直接选择 C 的邻接桶 | 无新增表达式 |
| `required_all: [A, B, C]` | 同时检查 A、B | `has(edge, C)` |
| `required_any: [A, B]` | 检查 A、B 是否至少有一个存在 | 无新增表达式 |
| `required_any: [A, C]` | 不用这一组条件提前排除边 | `has(edge, A) or has(edge, C)` |

最后一行如果只用 A 初筛，会漏掉单独带 C 的边。其他独立条件仍可提前执行。溢出后的表达式检查使用正常的扫描和虚拟机预算。性能收益取决于候选边数量、过滤选择性及缓存命中情况。

## 存档与版本边界

`config/4` 存档添加和升级蓝图时使用[继承布局](blueprint_evolution.md#组件编号与编译)。已有组件保持原编号，新组件按相同优先级使用剩余编号。以相同根包新建的工作区和从旧包逐步升级的工作区可以有不同布局。外部输入应绑定目标修订的 `lock_id`，并使用该修订的 `/studio`，不能重新编译资源库文档推断现有编号。

旧编译器按包依赖顺序和包内名称连续编号。同一份蓝图改用新规则后，旧数字可能指向另一个组件。即使两个组件的字段完全相同，单凭结构也无法识别这种变化。

[包摘要](../../native/v2/crates/compiler/src/passes/digest.rs)使用域标记 `b"meanwhile.blueprint/2\0edge-first-128/v1\0expr-ast/v1\0"`，每个 `\0` 表示一个零字节。按依赖顺序为每份经类型绑定的文档写入大端 `u64` 字节数及规范字节。继承布局模式还绑定实际的组件编号映射。修改编号规则或表达式编码时必须更新相应版本标记、摘要向量及客户端常量。

只有表达式槽位会被替换为[规范化语法树的后序编码](../../native/v2/crates/compiler/src/passes/expr/canonical.rs)。节点区分字面量、名字、组件选择器、调用、一元及二元运算，携带长度和调用实参数量。字符串按解码后的内容比较。空白、冗余括号和引号风格不影响 `pack_digest`，但字符串内部空白、运算顺序和短路顺序会影响它。不做代数化简。安装、迁移和断言也在摘要范围内，包括未绑定源表时的 `old.*` 名字。

缓存只对已通过校验的相同输入走快速路径。不同写法先各自通过语法、类型、深度和资源预算检查，随后可以共享同一语义摘要的编译计划。源码位置独立重映射。`doc_id` 与 `lock_id` 仍用于精确标识存储内容，不等于程序摘要。

**升级前保留旧存档、锁定蓝图及配套引擎版本。** 正常打开流程会校验存储元数据和包锁。旧规则的非空包锁与新摘要不匹配时返回 `VERSION_CONFLICT`，不会自动重排已有数据。恢复旧数据应使用匹配版本，或在副本上完成专门的迁移与验证。仅替换摘要会让组件、权限、邻接位图和索引中的旧编号失去原有含义。

## 验证

从仓库根目录运行以下命令。编译器测试覆盖稀疏编号、依赖环定位、跨包同名解析、嵌套图操作、位 127 和 ID 128 的边界。运行时测试在 Memory、SQLite 和 BlobDB 上检查混合或条件、高编号主索引、隐藏组件和旧包锁。两个磁盘后端会关闭并重开测试库。

```sh
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-compiler
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-runtime --test slice component_ids
```

按[开发环境说明](../../README.md)重建 Python 扩展后，可统计当前仓库的全部蓝图。统计只编译 `packs/`，不打开工作区。

```python
from collections import Counter
from pathlib import Path
from meanwhile.apps.core.local import read_packs
from meanwhile.sdk import compile_blueprint

schemas = compile_blueprint(read_packs(Path('packs'))).schemas
print(Counter((c.definition['target'], c.id < 128) for c in schemas.values()))
```

本次变更时，179 个组件中有 46 个 `Edge`、5 个 `Any`，全部进入低编号区。128 个 `Node` 全部位于该区之外。这组数量用于复核本次分配结果，蓝图扩展后会变化。
