# Meanwhile v2 冻结接口契约手册（GPT 零自由发挥规范）

> **强制约束**：本手册中的**目录路径、Cargo 依赖白名单、Rust `pub struct` / `pub enum` / `pub trait` 签名、YAML 蓝图字段名、PyO3 6 入口 ABI、HTTP 错误信封与 Python 边界规则**均为**冻结契约**。
> 实现任意 `WP-XX` 时，**禁止重命名类型/字段、禁止私自引入白名单外依赖、禁止更改错误码或序列化标签、禁止擅自增加 trait 方法或 PyO3 函数**。若确实发现契约冲突，必须先停止编码并提交变更说明等待人工确认。

---

## MW 动作块与具名联合 match 增补（已确认）

按[分支与绑定评审 A、B](mw_match_contract_proposal.md)增补 §3、§4.1、§6。`ActionStmt<E, C, G>` 末尾追加 `Match { selector: E, arms: Vec<Vec<Self>> }`（`op: match`）。选择器求值一次，非空分支表按从零开始的整数序号选择唯一子块，非法序号拒绝。分支有独立局部作用域；续算不重新选择，权限、预算和回滚沿用当前事务。完整选择器和所有分支按顺序参与摘要和静态校验。

标准表达式保留 `__mw_case(__mw_variant("image", "binder"))` 和动作块绑定用的 `__mw_payload(value, "image")`。仅在命中的分支内绑定联合记录，不允许任意联合投影。复用现有指令和联合编码，不改变旧蓝图摘要、依赖、存储、错误码、HTTP 或六入口 ABI。

## MW 跨包值模板、具名联合和字典取值增补（已确认）

按[接口类型评审 A、B、C](mw_api_types_contract_proposal.md)增补 §3、§4.1、§6。`BlueprintDoc` 增加 `value_templates: BTreeMap<String, ValueTemplate>`、`value_applications: BTreeMap<String, ValueApplication>`；`ValueTemplate` 记录有序形参、数值约束、值模式及局部类型，`ValueApplication` 记录模板名和有序实参。`BlueprintDoc` 与 `CompiledPackSet` 各增加 `value_unions: BTreeMap<String, BTreeMap<String, String>>`，每个值显式选择唯一分支。新增表默认空、空表省略，参与摘要。`ExprOp` 末尾追加 `MapGet(Reg, Reg, Reg)`，按结果、字典、键排列，不更改其他指令编号。沿用值标签、依赖、存储格式、错误码、HTTP 信封和六入口 ABI。

## MW 具名组件约束增补（已确认）

按[组件约束评审](mw_component_checks_contract_proposal.md)增补 §3、§4.1、§6。`ComponentSchema`、`ValueSchema` 各增加 `checks: BTreeMap<String, ExprAst>`；`CompiledPackSet` 增加 `component_checks: BTreeMap<CompTypeId, BTreeMap<String, ExprPlanId>>` 和 `value_checks: BTreeMap<String, BTreeMap<String, ExprPlanId>>`。缺省为空，空表省略。规则参与规范化摘要，旧文档保持兼容。

只绑定当前候选值的字段，按字段名顺序分配 `Param` 槽。编译后检查整个内联计划的纯度，求值使用受限帧和有界预算。完整写入先验子值后验父组件，规则按名称排序。返回假报 `SchemaInvalid`，不泄漏候选值；求值错误保留错误码。复用现有 VM 指令、错误码、存储标签、HTTP 和六入口 ABI。

## MW 组件值与局部定义增补（已确认）

按[组件值评审](mw_value_components_contract_proposal.md)增补 §3、§4.1、§6。`BlueprintDoc` 和 `CompiledPackSet` 增加 `value_types: BTreeMap<String, ValueSchema>`，空表省略；`ValueSchema.fields` 复用字段表。局部路径用 `::` 分隔；编译时绑定为 `record(包名.类型路径)`，不分配实体组件 ID。原有文档摘要保持不变。

`ExprOp` 末尾追加 `MakeRecord(Reg, Vec<(String, Reg)>)`、`MakeList(Reg, SmallArgs)` 和 `Member(Reg, Reg, String)`。表达式保留 `__mw_record`、`__mw_list`、`__mw_member`。`SetField.field` 允许点分静态路径，按根字段授权、校验和写回。值复用 `Map`、`List`；不改变存储标签、HTTP 信封、六入口和依赖。新文档要求配套工具链。

## MW 0.2 集合表达式增补（已确认）

按[集合与验证增补范围](mw_collections_contract_proposal.md)扩展 §3、§4.1、§6。原指令和槽位序号、`meanwhile.blueprint/2` 外层字段、图算子、依赖白名单、HTTP 及 PyO3 六入口均不变。新表达式须配套编译器和运行时，旧工具不支持时必须拒绝，不得忽略。

- 保留 `__mw_collect(reducer, source, component, seed, filter, projection)` 和块内候选名 `__mw_item`。来源 `nodes` 使用 `true` 占位种子；`out/in/both` 使用节点种子和带索引的边组件。无过滤条件以及 `count/exists` 的投影使用 `true`。完整表达式参与规范化摘要。拒绝嵌套遍历及在索引条件、迁移中读取集合。
- `SlotRef` 末尾追加 `CollectionItem`；`ExprOp` 末尾追加 `Collect { dst: Reg, source: Option<(Reg, Direction)>, component: CompTypeId, reducer: AggregateKind, initial: Value, project: u16, resume: u16 }`。种子在执行过滤前捕获。过滤块和非空投影块各以 `Return` 结束，`project == resume` 表示无投影。`max_ops` 计单次最长路径，所有实际执行共享请求预算。读取依赖可从来源组件以及块内 `HasComp`、`GetField` 等指令提取。
- `EvalContext` 增加默认拒绝的 `visit_collection(&self, source: Option<(EntityRef, Direction)>, comp: CompTypeId, visit: &mut dyn FnMut(&EntityRef) -> Result<bool, KernelError>) -> Result<(), KernelError>`。`Frame` 在当前授权视图逐项访问，回调返回真则短路，错误立即传播。VM 对每个候选计扫描、节点和实际指令预算；单跳另验跳数。不可把未完成的扫描当成空集或返回部分归约值。已有图聚合的上限语义不变。

## MW 0.2 基础字符串增补

§3.2 的 `PureBuiltin` 白名单末尾追加 `Concat` 和 `ToStr`，复用 `CallBuiltin`。`str + str` 降为二元 `Concat`，`str(value)` 降为一元 `ToStr`，结果均为动态 `str`。`Add` 和数值归约仍只接受同域数值，不做隐式转换。每次执行新内建按结果 UTF-8 字节数累计计入 `BudgetKind::Bytes`，超限报 `BudgetExceeded`。具体类型与格式见[语言说明](meanwhile_language.md#字符串拼接与转换)。已有指令标签、标准文档格式、HTTP 信封和六入口 ABI 不变。

## 事务随机数增补

§3、§6 增加 `ActionStmt::Random { name: String, low: E, high: E }`，在 `meanwhile.blueprint/2` 表示为 `{op: random, name: n, low: '1', high: '100'}`。`.mw` 写作 `let n = random(1, 100)`。上下界为包含端点的 `int` 表达式，先按顺序求值，再向当前帧追加一个 `Int` 局部量。下界大于上界时 `SchemaInvalid`，事务整体回滚。两个表达式均参与规范化摘要。只允许可执行效果的动作及反应，不增加 `PureBuiltin`、`ExprOp`、权限、HTTP 字段、依赖或 PyO3 入口。

运行时调用已有 `meanwhile_vm::draw`，以事务请求摘要为种子，以事务内从零开始的抽取序号 `Value::Int` 为键。执行顺序包括命令、反应、循环和屏障续算；预演标记不参与摘要。沿用动作 VM 计量、局部值字节预算及回执重放。不从不可见图状态、系统时间或全局随机流取值。此机制用于可复演的模拟，不提供防试抽或保密承诺。详见[语法与边界](meanwhile_language.md#事务随机数)。

## MW 0.2 最小增补（已确认）

本节增补 §3、§4.1 和 §6。保持 `meanwhile.blueprint/2`、已有标签、五种 `GraphOpSpec`、错误码、宿主 HTTP 信封及六入口 ABI 不变。旧标准蓝图仍按原语义读取；旧 `.mw` 源文件按[函数迁移说明](meanwhile_domain_language.md#从-01-迁移源码)改写，二者不是同一层。新指令须使用配套编译器及运行时，不能降级后静默丢弃。

- `ActionStmt` 新增 `let {name, value}`、`require {expr, reason}`、`for_each_edge {seed, direction, component, bind, scan, limit, body}`。前者在当前位置求值一次并追加到当前帧的参数槽；嵌套作用域不泄露。带原因守卫失败仍为 `GuardRejected`，原因填入现有错误消息，不执行替代分支。顺序、权限、资源计量、挂起恢复、回滚与原事务一致。边循环绑定的是同一授权视图的边引用，保留平行边，结果不完整或超限拒绝。MW 的 `node`、`edge` 创建语句（原 `create`）复用 `CreateNode` / `CreateEdge`。
- 在标量表达式层增加 `EdgeSource(Reg, Reg)`、`EdgeTarget(Reg, Reg)`、`EdgeExists(Reg, Reg, Reg, CompTypeId, u16)`，不增加 `PureBuiltin`。存在性检查的末参数为过滤块之后的前向 PC；两端先求值，逐条候选使用 `CurrentEdge`，过滤块只读，命中即停，禁止嵌套，预算不足不得当作未命中。`match` 通过既有寄存器、比较与前向跳转执行，值匹配只求值一次。
- `EvalContext` 增加 `edge_endpoints(&self, edge: EntityRef) -> Result<(EntityRef, EntityRef), KernelError>` 和 `any_outgoing(&self, source: EntityRef, comp: CompTypeId, test: &mut dyn FnMut(&EntityRef, &EntityRef) -> Result<bool, KernelError>) -> Result<bool, KernelError>`，默认拒绝。执行上下文必须检查边和两端可见性，不绕过 `RedactingView`。索引条件和迁移表达式不允许使用新关系读取。
- 表达式文本中 `__mw_match`、`__mw_case`、`__mw_when`、`__mw_source`、`__mw_target`、`__mw_exists` 是编译器保留写法；普通函数和成员可降为内部谓词。保留标准表达式 `choose` 用于旧蓝图及短路降级，不作为 `.mw` 源函数。上述执行信息参与标准文档校验及摘要；编辑器与图分析元数据不参与。

## 具名枚举增补

§3 的 `meanwhile.blueprint/2` 新增可选的 `enums` 和 `extend_enums`。空声明表省略，不改变既有文档的规范字节。以下是两个独立的包：

```yaml
format: meanwhile.blueprint/2
pack: {id: demo.tasks, version: 1}
enums:
  Status: {values: [pending, done]}
  Category: {open: true, values: [work, personal]}
components:
  Task:
    target: node
    fields:
      status: {type: Status, default: pending}
      categories: {type: 'list(Category)', default: []}
      preferred: {type: 'optional(Category)', default: null}
```

```yaml
format: meanwhile.blueprint/2
pack: {id: demo.travel, version: 1}
requires: [{id: demo.tasks, version: 1}]
extend_enums:
  demo.tasks.Category: {values: [travel]}
```

- 枚举名使用普通声明标识符，不得占用基础类型或 `list`、`optional`。包内可写短名，跨包使用依赖闭包内的全名。`open` 默认 `false`，仅允许依赖方在编译时向开放枚举追加成员。声明与扩展的 `values` 必须是非空字符串列表，拒绝空白成员和任何重复成员。
- 字段和参数使用相同的类型语法。表达式可用 `status == 'pending'`，按枚举校验字面量；不同枚举和动态 `str` 不可混用。线上值仍为 `Value::Str`，例如 `{"t":"str","v":"pending"}`，开放枚举同样拒绝未知成员。
- `CompiledPackSet.enums` 和 Studio 的可选 `enums` 按全名列出 `open` 及本次锁定的合并成员，字段和参数类型使用全名。升级收紧成员时检查受影响的存量组件；迁移可按旧集合匹配 `old` 字段，写入按新集合校验。

### MW 枚举符号与数字存储（破坏性升级）

- `.mw` 推荐 `enum Status { pending, done }`。`.pending` 从上下文确定类型，`Status.pending` 显式指定类型，跨包用 `demo.tasks::Status.pending`。表达式降级为保留形式 `__mw_enum("", "pending")` 或 `__mw_enum("Status", "pending")`，不向 MW 开放同名函数。符号不能隐式当作 `str`。旧的带引号声明和字面量仍可编译；YAML、Studio、HTTP、Python 和六入口 ABI 保持名称表示。
- [BlueprintLock](../../native/v2/crates/store/src/blueprint.rs) 增加 `enum_layout: EnumLayout`（`BTreeMap<String, Vec<String>>`），非空布局参与锁 ID。每个全名枚举独立编号，初次按合并成员的字符串序确定从零开始的 `u32`；升级仅追加新增成员。移除后保留槽位，其他成员不能复用。授权和类型检查以当前编译成员集为准，不以历史槽位为准。分支、历史快照和撤销使用其各自的锁。**旧的含枚举蓝图锁不能直接复用，请使用新工作区。**
- [存储编码](../../native/v2/crates/store/src/graph/enums.rs)仅在节点、边组件的已知枚举字段中用 `Value::Int` 保存成员编号，递归处理 `optional`、`list`，不改变 `null`、普通字符串、索引排序键、回执或事件。`Snapshot` 新增 `enum_codec`、`packed_node`、`packed_edge`，默认无字典且返回逻辑值；物理值只能与同一快照的字典一起使用。普通读取和迁移遍历返回名称。授权标签按名称检查。
- `ExprOp` 末尾追加 `GetEnumField(Reg, Reg, CompTypeId, FieldIdx)`、`EnumLiteral(Reg, CompTypeId, FieldIdx, String)`。两者配对用于直接字段与成员比较、`match` 模式，分别通过 `EvalContext::get_enum_field` 和 `enum_literal` 在同一字典域中读值、解析常量。使用数字的优化路径也必须检查组件和字段可见性；无字典上下文默认用名称。物理编号不作为表达式结果、参数或对外可见值。

## 存档蓝图管理增补

本节将[存档蓝图管理](blueprint_evolution.md)对下列原始契约的变更集中列出。六个 PyO3 函数、现有错误码、事件信封及分层边界保持不变。

- §3 的 `BlueprintDoc` 增加可选 `migrations` 和 `installation`，类型见 [AST](../../native/v2/crates/blueprint/src/ast.rs)。缺省值不进入旧文档的规范字节。`compile_inherited` 和 `PlanCache::get_or_compile_inherited` 接受已有组件布局，编译摘要包含有效布局和算法标识。
- §5 的 `config/4` 引入 [BlueprintLock 和 BlueprintChange](../../native/v2/crates/store/src/blueprint.rs)。[Snapshot 与 WorldStore](../../native/v2/crates/store/src/lib.rs) 增加 `blueprint_lock`、`visit_entities`、`undo_target` 和 `evolve`，用于锁定版本、遍历旧图和发布一次受控变更。`config/3` 禁止蓝图写入。跨锁 `Diff` 同时返回两侧锁，跨锁撤销在时间线上带 `op=undo_blueprint`。
- §6–7 的 `RuntimeEngine::continuation_position` 在续算前定位原程序。运行时负责目标图和索引计划。`StoreOptions.roots` 区分旧单锁存储与新格式，`manage` 私有命令见 [blueprints.rs](../../native/v2/crates/py/src/blueprints.rs)，经 `EnginePort.blueprint` 传递结构化结果。客户端不得提交原生指令、布局或补丁。
- §8 的 `GET .../studio` 支持 `branch` 和 `at`，执行请求可声明 `expected_lock_id`。新增 `GET .../blueprints`、`GET .../blueprints/updates`、`GET .../blueprints/history` 和 `POST .../blueprints/resolve` 使用 `manage`。`POST .../blueprints/preview`、`POST .../blueprints/apply` 使用 `author` 并绑定管理选择，应用要求显式确认。请求与返回类型见 [DTO](../../meanwhile/contracts/blueprints.py) 和 [OpenAPI](../../schema/openapi.json)。

## 全文检索增补

- `index_upsert` 的全文行使用 `document: Value::Str`，按声明顺序以空格连接字段和列表中的字符串。`Snapshot` 读取指定快照和 Scope 的文档；`IndexPageReader` 在向检索引擎提供文档前裁剪不可见组件、字段和实体。旧的 `terms` 倒排数据不兼容，不得按新文档读取。
- `meanwhile-index` 独占 Tantivy 与 Jieba 依赖。`cjk_ngram` 使用 Jieba 搜索模式并补充低权重单字和双字，`token_bm25` 处理非 CJK 词及标识符，`fuzzy_trigram` 处理非 CJK 拼写容错。仅在授权快照文档上建立内存段，禁止使用未授权分区或历史删除行的统计量。扫描预算每个可见文档计一次；查询与文档按 UTF-8 输入字节计费。预算不足不返回部分语料的排名。
- 仅检索内部允许使用 Tantivy 的浮点得分及换算，输出前乘一百万并四舍五入为 `i64`，同分按 `EntityRef` 升序。世界值、PyO3 和 HTTP 不引入浮点分数。

### 增补：有限 binary64 与 `std.math @1`

§1、§3、§4.1 允许 `float`（`Value::Float(FiniteF64)`，标签 `float`，载荷为数值），不开放 `f32`、非有限值或混合数值域算术。零统一为正零。保持已有标签、规范编码及六入口 ABI。VM 独占固定版本 `libm =0.2.16`（`force-soft-floats`）；禁止 fast-math、隐式融合和动态装载宿主代码。跨平台一致性需在支持的目标上验证。

标准文档增加可选 `natives` 表，空表不参与旧文档编码。按包、版本、名称、位置类型及返回类型静态校验，只允许 `std.math @1` 的注册签名。`PureBuiltin` 追加 `Math(MathFn)`，复用 `CallBuiltin` 和 VM 预算，具体语义见[语言说明](meanwhile_language.md#数学标准库)。改变已发布函数的计算语义须升级包版本。

## §1 冻结的 Workspace 布局与依赖白名单

### 1.1 `native/v2/Cargo.toml`（与现有仓库锁版本对齐）

```toml
[workspace]
resolver = "2"
members = [
    "crates/codec",
    "crates/model",
    "crates/blueprint",
    "crates/compiler",
    "crates/vm",
    "crates/index",
    "crates/compute",
    "crates/store",
    "crates/runtime",
    "crates/py",
]

[workspace.package]
version = "0.2.0"
edition = "2021"
publish = false

[workspace.dependencies]
# 禁止引入 tokio / anyhow / eyre / dashmap；rayon 仅允许作为 Tantivy 的间接依赖。
tantivy = { version = "0.27", default-features = false }
jieba-rs = "0.12"
serde = { version = "1", features = ["derive"] }
serde_json = { version = "1", features = ["float_roundtrip"] }
serde_yaml = "0.9"
rmp-serde = "1"
thiserror = "2"
sha2 = "0.10"
hex = "0.4"
crc32fast = "1"
miniz_oxide = "0.8.9"
num-bigint = "0.4"
num-rational = "0.4"
num-traits = "0.2"
libm = { version = "=0.2.16", features = ["force-soft-floats"] }
petgraph = { version = "0.8.3", default-features = false, features = ["std", "stable_graph"] }
rusqlite = { version = "0.32", features = ["bundled"] }
rocksdb = { version = "0.25", default-features = false, features = ["bindgen-runtime"] }
fjall = { version = "3.1.13", default-features = false }
pyo3 = { version = "0.27", features = ["abi3-py310", "extension-module"] }
tempfile = "3"
proptest = "1"
```

### 1.2 Crate 间依赖白名单矩阵（禁止越界依赖）

| Crate | 允许依赖的内部 Crates | 允许的第三方 Crates | `#![forbid(unsafe_code)]` |
|---|---|---|---|
| `meanwhile-codec` | 无 | `crc32fast`, `miniz_oxide`, `sha2`, `serde`, `serde_json` | **强制** |
| `meanwhile-model` | 无 | `serde`, `thiserror`, `num-bigint`, `num-rational`, `num-traits`, `sha2`, `hex` | **强制** |
| `meanwhile-blueprint` | `model` | `serde`, `serde_json`, `serde_yaml` | **强制** |
| `meanwhile-compiler` | `model`, `blueprint` | `serde`, `sha2`, `hex` | **强制** |
| `meanwhile-vm` | `model`, `blueprint` | `num-bigint`, `num-rational`, `num-traits`, `sha2`, `libm` | **强制** |
| `meanwhile-index` | `model`, `blueprint` | `serde`, `sha2`, `tantivy`, `jieba-rs` | **强制** |
| `meanwhile-compute` | `model`, `blueprint`, `vm` | `petgraph` | **强制** |
| `meanwhile-store` | `codec`, `model`, `blueprint` | `serde`, `rmp-serde`, `sha2`, `hex`, `rusqlite`(opt), `rocksdb`(opt), `fjall`(opt) | **强制** |
| `meanwhile-runtime` | `model`, `blueprint`, `compiler`, `vm`, `index`, `compute`, `store` | `serde`, `sha2`, `hex` | **强制** |
| `meanwhile-py` | `model`, `blueprint`, `compiler`, `store`, `runtime` | `pyo3`, `rmp-serde`, `serde`, `serde_json` | PyO3 宏豁免，手写代码零 `unsafe` |

### 1.3 `pyproject.toml` 中冻结的 `import-linter` 契约（`WP-00` 必须原样落地）

```toml
[tool.importlinter]
root_package = "meanwhile"

[[tool.importlinter.contracts]]
name = "contracts is pure leaf"
type = "forbidden"
source_modules = ["meanwhile.contracts"]
forbidden_modules = ["meanwhile.sdk", "meanwhile.apps", "meanwhile.server", "meanwhile.cli"]

[[tool.importlinter.contracts]]
name = "sdk only depends on contracts"
type = "forbidden"
source_modules = ["meanwhile.sdk"]
forbidden_modules = ["meanwhile.apps", "meanwhile.server", "meanwhile.cli"]

[[tool.importlinter.contracts]]
name = "apps does not depend on delivery interfaces"
type = "forbidden"
source_modules = ["meanwhile.apps"]
forbidden_modules = ["meanwhile.server", "meanwhile.cli", "fastapi", "argparse"]

[[tool.importlinter.contracts]]
name = "vertical apps story and collab are isolated"
type = "independence"
modules = ["meanwhile.apps.story", "meanwhile.apps.collab"]
```

---

## §2 冻结的 `meanwhile-model` 公共 Rust 签名（`WP-01`）

```rust
#![forbid(unsafe_code)]

use std::collections::{BTreeMap, BTreeSet};
use num_bigint::BigInt;
use num_rational::BigRational;
use serde::{Deserialize, Serialize};
use thiserror::Error;

// === 1. 稳定身份类型（全部 newtype，禁止裸 String/u64 混用）===
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct ScopeId(pub String);
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct NodeId(pub String);
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct EdgeId(pub String);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct CompTypeId(pub u32);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Generation(pub u64);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Revision(pub u64);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Seq(pub u32);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct OverlayId(pub u32);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Hash32(pub [u8; 32]);

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum EntityId {
    Node(NodeId),
    Edge(EdgeId),
}

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(tag = "origin", rename_all = "snake_case")]
pub enum EntityRef {
    Persistent { scope: ScopeId, id: EntityId },
    Ephemeral  { overlay: OverlayId, id: EntityId },
}

// === 2. 纯 ECS 图容器（固定结构，严禁增加 kind / type / capabilities 字段）===
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Node {
    pub id: NodeId,
    pub generation: Generation,
    pub components: BTreeMap<CompTypeId, Value>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Edge {
    pub id: EdgeId,
    pub src: NodeId,
    pub dst: NodeId,
    pub generation: Generation,
    pub components: BTreeMap<CompTypeId, Value>, // 不变量：!components.is_empty()
}

/// 低 128 个全局 ID 留给可挂载到边的组件。溢出的过滤条件由编译器生成 edge_guard 检查。
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Hash, Serialize, Deserialize)]
pub struct CompBitset {
    pub lo: u64,
    pub hi: u64,
}
impl CompBitset {
    pub fn insert(&mut self, id: CompTypeId) -> bool { /* id.0 < 128 时置位返回 true，否则返回 false 标溢出 */ }
    pub fn contains(&self, id: CompTypeId) -> bool { /* ... */ }
    pub fn contains_all(&self, mask: CompBitset) -> bool { (self.lo & mask.lo) == mask.lo && (self.hi & mask.hi) == mask.hi }
    pub fn intersects(&self, mask: CompBitset) -> bool { (self.lo & mask.lo) != 0 || (self.hi & mask.hi) != 0 }
}

// === 3. 确定性值系统（浮点仅限上述 FiniteF64）===
/// 40 位有效数字精确十进制（系数 * 10^scale，规范化去尾零，提供严格全序 Ord）
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Decimal40 {
    pub coeff: BigInt,
    pub scale: i32,
}

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Serialize, Deserialize)]
#[serde(tag = "t", content = "v", rename_all = "snake_case")]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Decimal(Decimal40),
    Rational(BigRational),
    Str(String),
    Ref(EntityRef),
    List(Vec<Value>),
    Map(BTreeMap<String, Value>),
    Float(FiniteF64),
}

// === 4. 结构化错误与 SourceMap ===
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SourceSpan {
    pub pack_id: String,
    pub rule: String,
    pub line: u32,
    pub col: u32,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ErrorCode {
    NotFound,
    Unauthorized,
    AuthEpochExpired,
    VersionConflict,
    IdempotencyConflict,
    SchemaInvalid,
    CompileError,
    CycleDetected,
    BudgetExceeded,
    ClaimConflict,
    EphemeralWriteForbidden,
    InvalidContinuation,
    GuardRejected,
    StorageCorrupt,
    InternalError,
}

#[derive(Clone, Debug, Error, Eq, PartialEq, Serialize, Deserialize)]
#[error("{code:?}: {message}")]
pub struct KernelError {
    pub code: ErrorCode,
    pub message: String,
    pub span: Option<SourceSpan>,
}

// === 5. 预算与资源计量 ===
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BudgetKind { VmOps, Scans, Hops, Frontier, Nodes, Steps, Bytes }

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BudgetLimit {
    pub max_vm_ops: u64,
    pub max_scans: u64,
    pub max_hops: u32,
    pub max_frontier: u32,
    pub max_nodes: u32,
    pub max_steps: u32,
    pub max_bytes: usize,
}

#[derive(Clone, Debug)]
pub struct BudgetMeter {
    pub limit: BudgetLimit,
    pub vm_ops: u64,
    pub scans: u64,
    pub nodes: u32,
    pub steps: u32,
    pub bytes: usize,
}
impl BudgetMeter {
    pub fn charge(&mut self, kind: BudgetKind, amount: u64) -> Result<(), KernelError> { /* 超限返回 BudgetExceeded */ }
}

// === 6. 统一授权令牌（宿主实时签发，永不从历史恢复）===
#[derive(Clone, Copy, Debug, Eq, PartialEq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Purpose { UserQuery, UserWrite, AgentAssist, BackgroundSync, Export }

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ActionPerm { Read, Write, Approve, Author, Export, SystemSync }

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct ScopeGrant {
    pub perms: BTreeSet<ActionPerm>,
    pub allowed_tags: Option<BTreeMap<String, BTreeSet<String>>>, // None = 不按标签过滤；Some = 白名单
    pub hidden_comps: BTreeSet<CompTypeId>,
    pub redacted_fields: BTreeMap<CompTypeId, BTreeSet<String>>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AuthorityToken {
    pub principal: String,
    pub purpose: Purpose,
    pub auth_epoch: u64,
    pub scope_grants: BTreeMap<ScopeId, ScopeGrant>,
}

// === 7. 层级资源占用声明（用于动作写冲突检测）===
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Claim {
    pub owner: EntityRef,
    pub path: Vec<String>, // 层级前缀冲突：["a"] 与 ["a", "b"] 互斥
}
```

---

## §3 冻结的 `meanwhile.blueprint/2` 规范与编译产物（`WP-02` & `WP-03`）

### 3.1 YAML 蓝图顶层结构（所有 struct 必须加 `#[serde(deny_unknown_fields)]`）

```yaml
format: meanwhile.blueprint/2
pack:
  id: "std.time_stepped"
  version: 1
requires:
  - { id: "std.base", version: 1 }

components:
  SteppedClock:
    target: node               # node | edge | any
    ephemeral: false           # true = 只读临时组件，编译期禁止 Action 写入
    edge_index: false          # 仅 target != node 时有效；true = 在 meanwhile-store 建分桶邻接索引
    role: primary              # primary | auxiliary（仅元数据/可视化提示，不影响内核类型）
    requires: []               # 同主体前置组件全名列表
    fields:
      now:  { type: int, min: 0, default: 0 }
      unit: { type: str, default: "minute" }

capabilities:
  # 衍生 Trait 谓词，不是 Node 上的存储字段
  AdvancableClock:
    expr: "has(self, SteppedClock)"

scope_facets:
  # 可选：声明挂载在 Scope.facets 或 audit.privileged_facets 的扩展槽 Schema
  memory:
    privileged: false
    fields: { page_root: { type: optional(str), default: null } }

indexes:
  stepped_due:
    target: DueAt
    where: "active == true"
    order_by: ["clock", "at", "entity_id"]

search_indexes:
  # 可选：分区词项/模糊倒排（meanwhile-index 同事务维护）
  km_text:
    target: Summary
    fields: ["title", "body", "tags"]
    analyzers: ["cjk_ngram", "token_bm25", "fuzzy_trigram"]

extension_points:
  BreakpointSource:
    params: { clock: "ref(node)", now: "int", target: "int" }
    returns: "optional(int)"
    reducer: min_non_null      # min_non_null | max_non_null | sum | list_sorted

occurrences:
  IntervalElapsed:
    fields: { clock: "ref(node)", start: "int", end: "int", delta: "int" }

predicates:
  # 纯只读布尔/值函数，可被 Query / Guard / Reaction 调用
  is_due:
    params: { node: "ref(node)", now: "int" }
    expr: "has(node, DueAt) and get(node, DueAt.at) <= now"

actions: { ... }               # ActionSpec：params, required_perm, guards, body: Vec<ActionStmt>
reactions: [ ... ]             # ReactionSpec：on(Occurrence), where, body: Vec<ActionStmt>
queries: { ... }               # QuerySpec：params, body: Vec<QueryStmt>
views: { ... }                 # ViewSpec：只读结构化投影
```

### 3.2 冻结的表达式与字节码指令集

- **标量字节码 `ExprOp`**（寄存器栈帧最多 64 槽位 `Reg(u8)`）：
  - `LoadConst(Reg, Value)` | `LoadSlot(Reg, SlotRef)`（`SlotRef` 限 `Param(u16)` / `SelfEntity` / `CurrentNode` / `CurrentEdge` / `Accumulator` / `EventField(u16)` / `Local(u8)`）
  - `HasComp(Reg, Reg, CompTypeId)` | `GetField(Reg, Reg, CompTypeId, FieldIdx)`
  - `Add/Sub/Mul/Div/Mod/Neg(Reg, Reg, Reg)`（强类型：仅同数值域，严禁隐式混用 `Int` 与 `Decimal`）
  - `Eq/Ne/Lt/Le/Gt/Ge(Reg, Reg, Reg)` | `Not(Reg, Reg)`
  - `JumpIfFalse(Reg, u16)` | `JumpIfTrue(Reg, u16)` | `Jump(u16)`（仅允许**前向跳转** `target > pc`，从字节码层根绝表达式死循环！）
  - `CallBuiltin(Reg, PureBuiltin, SmallArgs)` | `Return(Reg)`
- **冻结的 `PureBuiltin` 白名单**（禁止随意扩展）：
  `Clamp`, `MinNonNull`, `MaxNonNull`, `Abs`, `Coalesce`, `Len`, `Contains`, `StartsWith`, `MergeRankRrf`, `Math(MathFn)`, `Concat`, `ToStr`。
- **编译入口与跨层产物（`meanwhile-compiler` → `vm`/`index`/`compute`/`runtime` 协作接口）**：
  ```rust
  pub type ExprPlanId = u32;
  pub type GraphSpecId = u32;

  #[derive(Clone, Debug, Serialize, Deserialize)]
  pub struct CompiledPackSet {
      pub pack_digest: Hash32, // 摘要包含组件 ID 分配规则版本，见 component_ids.md
      pub pack_order: Vec<(String, u32)>,                         // 拓扑排序后的 (pack_id, version)
      pub comp_by_name: BTreeMap<String, CompTypeId>,             // "<pack>.<Comp>" -> CompTypeId
      pub comp_schemas: BTreeMap<CompTypeId, CompiledCompSchema>, // 含 target/ephemeral/edge_index/fields/requires
      pub expr_plans: Vec<ExprPlan>,                              // ExprPlanId 为下标
      pub graph_specs: Vec<GraphOpSpec>,                          // GraphSpecId 为下标
      pub indexes: BTreeMap<String, CompiledIndexSpec>,
      pub search_indexes: BTreeMap<String, CompiledSearchSpec>,
      pub extension_hooks: BTreeMap<String, Vec<HookImpl>>,       // 确定性按 (pack_id, hook_name) 排序
      pub actions: BTreeMap<String, ActionPlan>,                  // "<pack>.<Action>" -> ActionPlan
      pub reactions_by_occ: BTreeMap<String, Vec<ReactionPlan>>,  // "<pack>.<Occ>" -> 确定性排序列表
      pub queries: BTreeMap<String, QueryPlan>,                   // "<pack>.<Query>" -> QueryPlan
      pub views: BTreeMap<String, ViewPlan>,                      // "<pack>.<View>" -> ViewPlan
      pub source_map: BTreeMap<u32, SourceSpan>,
  }

  /// 冻结的 5 算子规格（compiler 降级产出，compute 消费，禁止自由加变体）
  #[derive(Clone, Debug, Serialize, Deserialize)]
  #[serde(tag = "op", rename_all = "snake_case")]
  pub enum GraphOpSpec {
      Neighbors {
          direction: Direction,
          edge_filter: EdgeFilter,
          edge_guard: Option<ExprPlanId>,
          node_filter: Option<ExprPlanId>,
          limit: u32,
      },
      Aggregate {
          direction: Direction,
          edge_filter: EdgeFilter,
          edge_guard: Option<ExprPlanId>,
          value_expr: ExprPlanId,
          reducer: AggregateKind, // Sum | Min | Max | Count | Any | All | Exists
          limit: u32,
      },
      ShortestPath {
          direction: Direction,
          edge_filter: EdgeFilter,
          edge_guard: Option<ExprPlanId>,
          cost_expr: ExprPlanId,
          target_filter: Option<ExprPlanId>,
          max_cost: Option<Value>,
          budget: BudgetLimit,
      },
      Propagate {
          direction: Direction,
          edge_filter: EdgeFilter,
          edge_guard: Option<ExprPlanId>,
          hop_step: ExprPlanId,
          threshold: Value,
          merge: PropagateMerge,  // MaxStrength | MinCost | MultiLabel
          cycle: CyclePolicy,     // NoRevisitNode | NoRevisitEdge | AllowBounded
          budget: BudgetLimit,
      },
      Traverse {
          direction: Direction,
          edge_filter: EdgeFilter,
          edge_guard: Option<ExprPlanId>,
          node_filter: Option<ExprPlanId>,
          overlay_ref_comp: Option<(CompTypeId, String)>, // 发现未展开外部凭据字段时收集 pending_overlay_refs
          max_depth: u32,
          budget: BudgetLimit,
      },
  }

  pub fn compile_pack_set(docs: &[BlueprintDoc]) -> Result<Arc<CompiledPackSet>, Vec<KernelError>>;
  pub struct PlanCache { /* LRU by Hash32(pack_digest) */ }
  impl PlanCache {
      pub fn new(capacity: usize) -> Self;
      pub fn get_or_compile(&self, docs: &[BlueprintDoc]) -> Result<Arc<CompiledPackSet>, Vec<KernelError>>;
  }
  ```

---

## §4 冻结的 L2 引擎 Trait 签名（`WP-04` / `WP-05` / `WP-06`）

### 4.1 `meanwhile-vm`（`WP-04`）
```rust
pub trait EvalContext {
    fn param(&self, idx: u16) -> Option<&Value>;
    fn event_field(&self, idx: u16) -> Option<&Value>;
    fn current_node(&self) -> Option<EntityRef>;
    fn current_edge(&self) -> Option<EntityRef>;
    fn accumulator(&self) -> Option<&Value>;
    fn has_comp(&self, target: EntityRef, comp: CompTypeId) -> Result<bool, KernelError>;
    fn get_field(&self, target: EntityRef, comp: CompTypeId, field: &str) -> Result<Value, KernelError>;
}

pub struct ScalarVm;
impl ScalarVm {
    pub fn eval(
        plan: &ExprPlan,
        ctx: &dyn EvalContext,
        budget: &mut BudgetMeter,
    ) -> Result<Value, KernelError>;
}
```

### 4.2 `meanwhile-index`（`WP-05`）
```rust
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct IndexHit {
    pub entity: EntityRef,
    pub sort_key: Vec<Value>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct IndexScanResult {
    pub hits: Vec<IndexHit>,
    pub complete: bool,
    pub truncated_by: Option<BudgetKind>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SearchHit {
    pub entity: EntityRef,
    pub score_micros: i64, // Tantivy 内部得分换算为整数微分
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SearchResult {
    pub hits: Vec<SearchHit>,
    pub complete: bool,
    pub truncated_by: Option<BudgetKind>,
}

/// meanwhile-index <-> meanwhile-store/runtime 协作接口
#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum Bound { Unbounded, Included(Value), Excluded(Value) }

pub trait IndexPageReader {
    fn read_ordered_entries(&self, scope: &ScopeId, index_name: &str, prefix: &[Value]) -> Result<Vec<IndexHit>, KernelError>;
    fn read_search_documents(&self, scope: &ScopeId, search_name: &str) -> Result<Vec<(EntityRef, String)>, KernelError>;
}

pub struct IndexEngine;
impl IndexEngine {
    pub fn index_min(
        reader: &dyn IndexPageReader,
        scopes: &[ScopeId], // 已由 RedactingView 裁剪的授权 Scope 列表！
        index_name: &str,
        prefix: &[Value],
        lo: Bound,
        hi: Bound,
        budget: &mut BudgetMeter,
    ) -> Result<Option<IndexHit>, KernelError>;

    pub fn index_range(
        reader: &dyn IndexPageReader,
        scopes: &[ScopeId],
        index_name: &str,
        prefix: &[Value],
        lo: Bound,
        hi: Bound,
        limit: u32,
        budget: &mut BudgetMeter,
    ) -> Result<IndexScanResult, KernelError>;

    pub fn text_search(
        reader: &dyn IndexPageReader,
        authorized_scopes: &[ScopeId],
        search_name: &str,
        query: &str,
        limit: u32,
        budget: &mut BudgetMeter,
    ) -> Result<SearchResult, KernelError>;
}
```

### 4.3 `meanwhile-compute`（`WP-06`）
```rust
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Direction { Outgoing, Incoming, Both }

#[derive(Clone, Debug)]
pub struct EdgeFilter {
    pub primary_comp: Option<CompTypeId>, // 命中 edge_index: true 的邻接桶
    pub required_all: CompBitset,
    pub required_any: Option<CompBitset>,
}

#[derive(Clone, Debug)]
pub struct EdgeSummary {
    pub edge: EntityRef,
    pub src: EntityRef,
    pub dst: EntityRef,
    pub generation: Generation,
    pub comp_bitset: CompBitset,
}

pub trait GraphView {
    fn node(&self, id: EntityRef) -> Result<Option<Node>, KernelError>;
    fn edge(&self, id: EntityRef) -> Result<Option<Edge>, KernelError>;
    fn component(&self, id: EntityRef, comp: CompTypeId) -> Result<Option<Value>, KernelError>;
    fn edges(&self, node: EntityRef, dir: Direction, filter: &EdgeFilter) -> Result<Vec<EdgeSummary>, KernelError>;
}

#[derive(Default, Debug)]
pub struct ReadTracker {
    pub entities: BTreeSet<(EntityRef, Option<CompTypeId>)>,
    pub adj_scans: BTreeSet<(EntityRef, Direction, Option<CompTypeId>)>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ComputeHit {
    pub entity: EntityRef,
    pub score: Option<Value>,
    pub depth: u32,
    pub via_edge: Option<EntityRef>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ComputeResult {
    pub items: Vec<ComputeHit>,
    pub complete: bool,
    pub truncated_by: Option<BudgetKind>,
    pub pending_overlay_refs: Vec<String>, // traverse 遇到未展开外部凭据时收集
}

pub trait GraphOperator: Send + Sync {
    fn name(&self) -> &'static str; // 冻结 5 名: "neighbors"|"aggregate"|"shortest_path"|"propagate"|"traverse"
    fn execute(
        &self,
        spec: &GraphOpSpec,
        seeds: &[(EntityRef, Option<Value>)],
        view: &dyn GraphView,
        pack_set: &CompiledPackSet,
        tracker: &mut ReadTracker,
        budget: &mut BudgetMeter,
    ) -> Result<ComputeResult, KernelError>;
}

pub struct OperatorRegistry { /* BTreeMap<&'static str, Box<dyn GraphOperator>> */ }
impl OperatorRegistry {
    pub fn with_builtins() -> Self;
    pub fn register(&mut self, op: Box<dyn GraphOperator>) -> Result<(), KernelError>;
    pub fn execute(
        &self,
        spec: &GraphOpSpec,
        seeds: &[(EntityRef, Option<Value>)],
        view: &dyn GraphView,
        pack_set: &CompiledPackSet,
        tracker: &mut ReadTracker,
        budget: &mut BudgetMeter,
    ) -> Result<ComputeResult, KernelError>;
}
```

---

## §5 冻结的 `meanwhile-store` 契约与物理布局（`WP-07` & `WP-09`）

### 5.1 Scope 内物理 CAS 子树布局（单 Scope 绝不存成整块大文件）
```text
Root (Revision N)
├── meta: { revision, parent_rev, locked_packs, bridges_hash }
├── scopes/<scope_id> (ScopeRootHash):
│   ├── nodes/<shard_00..3f>              # 64 路 HAMT 分片节点块
│   ├── edges/<shard_00..3f>              # 边本体单份存储（完整 components）
│   ├── adj_out/<node_hash>/<comp_id>/<p> # 仅 edge_index=true 组件建桶，存 AdjEntry{edge_id, peer, gen, comp_bitset}
│   ├── adj_in/<node_hash>/<comp_id>/<p>  # 同上
│   ├── indexes/<index_name>/<page>       # OrderedIndex 有序分页块
│   ├── search/<search_name>/<term_shard> # 分区词项/n-gram 倒排页
│   └── inbox/<page>                      # 按 seq 分页的投递日志块
├── audit/<subkey>                        # 物理隔离：provenance / contributions / barriers / privileged_facets
└── outbox/<seq>                          # 供外置向量库/通知消费的可靠顺序日志
```

### 5.2 冻结的 `Snapshot`、`PatchOp`、`ManageCommand` 与 `WorldStore` Trait（`store` ↔ `runtime` 协作接口）
```rust
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AdjEntry {
    pub edge_id: EdgeId,
    pub peer: NodeId,
    pub generation: Generation,
    pub comp_bitset: CompBitset,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct DeliveryRecord {
    pub delivery_id: String,
    pub target_scope: ScopeId,
    pub channel: String,
    pub at_rev: Revision,
    pub at_seq: Seq,
    pub payload: Value,
    pub provenance_occ_id: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct OutboxEntry {
    pub outbox_seq: u64,
    pub revision: Revision,
    pub scope: ScopeId,
    pub kind: String, // "index_upsert" | "index_tombstone" | "delivery_notify"
    pub entity: Option<EntityRef>,
    pub payload: Value,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BridgeSpec {
    pub id: String,
    pub from_scope: ScopeId,
    pub to_scope: ScopeId,
    pub channel: String,
    pub allowed_fields: BTreeSet<String>,
}

/// meanwhile-store 暴露给 meanwhile-runtime 的唯一只读快照协作接口（严禁绕过！）
pub trait Snapshot: Send + Sync {
    fn revision(&self) -> Revision;
    fn locked_packs(&self) -> &[(String, u32, Hash32)];
    fn bridges(&self) -> &[BridgeSpec];
    fn scope_root_hash(&self, scope: &ScopeId) -> Result<Option<Hash32>, KernelError>;
    fn read_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Node>, KernelError>;
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>, KernelError>;
    fn scan_adj(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool), KernelError>; // (entries, has_more)
    fn read_ordered_entries(&self, scope: &ScopeId, index_name: &str, prefix: &[Value]) -> Result<Vec<IndexHit>, KernelError>;
    fn read_search_documents(&self, scope: &ScopeId, search_name: &str) -> Result<Vec<(EntityRef, String)>, KernelError>;
    fn read_inbox(&self, scope: &ScopeId, after_seq: u64, limit: u32) -> Result<Vec<DeliveryRecord>, KernelError>;
    fn read_audit(&self, key: &str) -> Result<Option<Value>, KernelError>;
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum PatchOp {
    PutNode { scope: ScopeId, node: Node },
    DeleteNode { scope: ScopeId, id: NodeId },
    PutEdge { scope: ScopeId, edge: Edge },
    DeleteEdge { scope: ScopeId, id: EdgeId },
    SetComponent { scope: ScopeId, entity: EntityId, comp: CompTypeId, value: Value },
    RemoveComponent { scope: ScopeId, entity: EntityId, comp: CompTypeId },
    AppendInbox { scope: ScopeId, delivery: DeliveryRecord },
    PutAudit { key: String, value: Value },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ScopedChangeSet {
    pub patches: Vec<PatchOp>,
    pub outbox: Vec<OutboxEntry>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Receipt {
    pub request_id: String,
    pub request_digest: Hash32,
    pub revision: Revision,
    pub payload: Value,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
pub enum ManageCommand {
    ListBranches,
    CreateBranch { name: String, from_branch: String, at: Option<Revision> },
    SwitchBranch { name: String },
    Tag { name: String, branch: String, at: Option<Revision> },
    Undo { branch: String, expected_rev: Revision },
    Timeline { branch: String, cursor: Option<String>, limit: u32 },
    Diff { from: Revision, to: Revision, authorized_scopes: BTreeSet<ScopeId> },
    Copy { target_uri: String, branch: String, at: Option<Revision> },
    Archive { archive_path: String },
    Restore { archive_path: String, target_uri: String },
}

pub trait WorldStore: Send + Sync {
    fn open_snapshot(&self, branch: &str, at: Option<Revision>) -> Result<Box<dyn Snapshot>, KernelError>;
    fn get_receipt(&self, request_id: &str) -> Result<Option<Receipt>, KernelError>;
    fn commit(
        &self,
        branch: &str,
        expected_rev: Revision,
        changeset: ScopedChangeSet,
        receipt: Receipt,
    ) -> Result<Revision, KernelError>;
    fn manage(&self, cmd: ManageCommand) -> Result<Value, KernelError>;
}
```

---

## §6 冻结的 `meanwhile-runtime` 顶层协作接口与挂起续算协议（`WP-08` & `WP-10`）

```rust
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct CommandCall {
    pub action: String,                      // "<pack>.<Action>"
    pub scope: ScopeId,
    pub args: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct AnchorEdge {
    pub edge: Edge,
    pub src_ref: EntityRef,                  // 允许一端 Ephemeral、一端 Persistent
    pub dst_ref: EntityRef,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct EphemeralBatch {
    pub overlay_id: OverlayId,
    pub authority_scope: ScopeId,
    pub nodes: Vec<Node>,
    pub edges: Vec<Edge>,
    pub anchor_edges: Vec<AnchorEdge>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct CommandBatch {
    pub request_id: String,
    pub commands: Vec<CommandCall>,
    pub overlays: Vec<EphemeralBatch>,
    pub budget: BudgetLimit,
    pub preview: bool,                       // true = 试算不落盘，不消费任务
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ApplyRequest {
    pub branch: String,
    pub expected_rev: Revision,
    pub token: AuthorityToken,
    pub batch: CommandBatch,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct QueryRequest {
    pub branch: String,
    pub at: Option<Revision>,
    pub token: AuthorityToken,
    pub query: String,                       // "<pack>.<Query>" 或 "<pack>.<View>"
    pub params: BTreeMap<String, Value>,
    pub overlays: Vec<EphemeralBatch>,
    pub budget: BudgetLimit,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ContinuationToken(pub String);    // 进程内/签名绑定 (branch, rev, auth_epoch, op_id)

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct BarrierRequest {
    pub task_id: String,
    pub target_scope: ScopeId,
    pub reason: String,
    pub input_slice: Value,                  // 已经过 RedactingView 裁剪的冻结输入
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct OverlayRequest {
    pub evidence_ref: String,
    pub required_comps: Vec<String>,
    pub authority_scope: ScopeId,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SearchRequest {
    pub search_index: String,
    pub query_text: String,
    pub authorized_scopes: Vec<ScopeId>,
    pub snapshot_rev: Revision,
    pub limit: u32,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum OverlayChunk {
    Loaded { evidence_ref: String, batch: EphemeralBatch },
    Unavailable { evidence_ref: String, reason: String },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum SearchChunk {
    Loaded { search_index: String, indexed_rev: Revision, hits: Vec<SearchHit> },
    Unavailable { search_index: String, reason: String },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ResumePayload {
    BarrierReplies { replies: BTreeMap<String, Value> },
    Overlays { chunks: Vec<OverlayChunk> },
    Search { chunks: Vec<SearchChunk> },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ResumeRequest {
    pub token: AuthorityToken,               // 必须校验 auth_epoch 未过期！
    pub continuation: ContinuationToken,
    pub payload: ResumePayload,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum ApplyOutcome {
    Committed {
        revision: Revision,
        view_version: Hash32,                // 仅散列 AuthorityToken 可见 Scope 根哈希！
        replayed: bool,
        deliveries: Vec<DeliveryRecord>,
        view_data: Value,
    },
    Suspended {
        continuation: ContinuationToken,
        barriers: Vec<BarrierRequest>,
        overlay_requests: Vec<OverlayRequest>,
        search_requests: Vec<SearchRequest>,
    },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum QueryOutcome {
    Done {
        revision: Revision,
        view_version: Hash32,
        data: Value,
        complete: bool,
        degraded: Option<String>,
    },
    NeedsOverlay {
        continuation: ContinuationToken,
        requests: Vec<OverlayRequest>,
    },
    NeedsSearch {
        continuation: ContinuationToken,
        requests: Vec<SearchRequest>,
    },
}

/// meanwhile-runtime 暴露给 meanwhile-py / Rust 测试的唯一门面
pub struct RuntimeEngine { /* 持有 Arc<PlanCache> + OperatorRegistry + ContinuationTable */ }
impl RuntimeEngine {
    pub fn new(plan_cache: Arc<PlanCache>, operators: OperatorRegistry) -> Self;
    pub fn apply(&self, store: &dyn WorldStore, packs: &CompiledPackSet, req: ApplyRequest) -> Result<ApplyOutcome, KernelError>;
    pub fn query(&self, store: &dyn WorldStore, packs: &CompiledPackSet, req: QueryRequest) -> Result<QueryOutcome, KernelError>;
    pub fn resume_apply(&self, store: &dyn WorldStore, packs: &CompiledPackSet, req: ResumeRequest) -> Result<ApplyOutcome, KernelError>;
    pub fn resume_query(&self, store: &dyn WorldStore, packs: &CompiledPackSet, req: ResumeRequest) -> Result<QueryOutcome, KernelError>;
}
```

**6 条运行期不可违反铁律（`WP-08` 必须有对应 `proptest` / 单测覆盖）**：
1. `RedactingView` 裁剪掉的无权实体/边**绝不调用 `budget.charge(...)`**；
2. 边通过 `RedactingView` 必须同时满足 `can_read(src) && can_read(dst) && can_read(edge)`；
3. `view_version` 仅哈希 `token.scope_grants` 中存在且本次快照包含的 Scope 根哈希（按 `ScopeId` 字典序）；
4. 任意 `Ephemeral` 目标被 `PatchOp` 触碰立即返回 `ErrorCode::EphemeralWriteForbidden`；
5. `NeedsOverlay` 返回 `Unavailable` 或 `NeedsSearch` 返回 `indexed_rev < snapshot_rev` 时，结果强制 `complete = false`；
6. `resume` 时核验 `token.auth_epoch == continuation.auth_epoch`，不一致立即返回 `ErrorCode::AuthEpochExpired`。

---

## §7 冻结的 `meanwhile-py` 6 入口 ABI（`WP-10`）

Python 扩展模块名固定为 **`meanwhile_v2`**，全模块**只允许导出以下 6 个入口 + 1 个异常类**（输入输出均走 `bytes` MsgPack 编解码，全程 `py.detach()` 释放 GIL，**零 `py.import` 回调**）：

```python
# meanwhile_v2.pyi —— 冻结接口桩文件，禁止增删函数
class MeanwhileNativeError(Exception):
    code: str                    # ErrorCode.SCREAMING_SNAKE_CASE
    detail: str
    span: dict | None            # {"pack_id", "rule", "line", "col"}
    written: bool | None

class StoreHandle: ...

def compile_blueprint(docs_msgpack: bytes) -> bytes: ...          # 返回 CompiledSummary (pack_digest, schemas, ops, views)
def open_store(uri: str, options_msgpack: bytes) -> StoreHandle: ...
def apply(store: StoreHandle, req_msgpack: bytes) -> bytes: ...   # 返回 ApplyOutcome
def query(store: StoreHandle, req_msgpack: bytes) -> bytes: ...   # 返回 QueryOutcome
def resume(store: StoreHandle, req_msgpack: bytes) -> bytes: ...  # 返回 ApplyOutcome 或 QueryOutcome
def manage(store: StoreHandle, req_msgpack: bytes) -> bytes: ...  # branch/fork/tag/undo/timeline/diff/copy/archive/restore
```

---

## §8 冻结的 Python 宿主 Ports、HTTP `/api/v2` 与 Codegen 契约（`WP-13`–`WP-16`）

### 8.1 Python 跨层协作 Ports（`meanwhile/apps/ports.py` —— `apps` 只依赖这些 Protocol，由 `server`/`cli` 注入实现）

```python
from contextlib import AbstractContextManager
from typing import Any, Protocol

class EnginePort(Protocol):
    """封装 meanwhile_v2 6 入口，apps 禁止直接 import meanwhile_v2 散落调用"""
    def compile_blueprint(self, docs: list[dict[str, Any]]) -> dict[str, Any]: ...
    def apply(self, workspace_id: str, req: dict[str, Any]) -> dict[str, Any]: ...
    def query(self, workspace_id: str, req: dict[str, Any]) -> dict[str, Any]: ...
    def resume(self, workspace_id: str, req: dict[str, Any]) -> dict[str, Any]: ...
    def manage(self, workspace_id: str, cmd: dict[str, Any]) -> dict[str, Any]: ...

class InferencePort(Protocol):
    """独立主体 AI / 助手 / 局部裁决调用接口；预算计量用装饰器包装，严禁 monkey-patch"""
    def invoke(self, *, principal: str, purpose: str, prompt_slice: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]: ...

class SearchPort(Protocol):
    """外置向量检索适配器（响应 NeedsSearch，必须执行 Pre-Filtering）"""
    def search(self, *, principal: str, req: dict[str, Any]) -> dict[str, Any]: ...

class OverlayAdapterPort(Protocol):
    """外部事实/日志/Git 临时子图适配器（响应 NeedsOverlay，必须按 principal 二次验权）"""
    def fetch_overlay(self, *, principal: str, req: dict[str, Any]) -> dict[str, Any]: ...

class QuotaPort(Protocol):
    """磁盘与计算配额守卫"""
    def reserve_disk(self, user_id: str, bytes_needed: int, *, archive: bool = False) -> AbstractContextManager[None]: ...
    def check_auth_epoch(self, principal: str, expected_epoch: int) -> bool: ...

class EventBusPort(Protocol):
    """主题化事件总线（仅在 commit 成功后发布）"""
    def publish(self, *, topic: str, workspace_id: str, branch: str, revision: int, view_version: str) -> None: ...
```

### 8.2 冻结的 HTTP `/api/v2` 核心路由与事件信封

| 路由分组 | 冻结端点（全部必须挂 `@policy(...)`） | 所属应用服务 |
|---|---|---|
| **Auth** | `POST /api/v2/auth/login`, `POST /api/v2/auth/logout`, `GET /api/v2/me`, `GET/POST/DELETE /api/v2/me/tokens` | `server/accounts` |
| **Workspaces** | `GET/POST /api/v2/workspaces`, `GET/DELETE /api/v2/workspaces/{id}`, `GET /api/v2/workspaces/{id}/timeline`, `POST .../branches`, `POST .../fork`, `POST .../tag`, `POST .../undo`, `POST .../copy`, `POST .../archive`, `POST .../restore` | `apps/core/workspace` |
| **Execution (通用)** | `POST /api/v2/workspaces/{id}/apply`, `POST /api/v2/workspaces/{id}/query`, `POST /api/v2/workspaces/{id}/resume` | `apps/core` |
| **Story (RPG)** | `GET /api/v2/stories`, `GET /api/v2/stories/{short}/form`, `POST /api/v2/stories/{short}/casting/preview`, `POST /api/v2/workspaces/{id}/story/context`, `POST .../story/turns`, `POST .../story/turns/verify`, `POST .../story/author/preview`, `POST .../story/author/apply` | `apps/story` |
| **Collab (KM)** | `POST /api/v2/workspaces/{id}/collab/changes`, `POST .../collab/reviews`, `POST .../collab/impact`, `POST .../collab/search` | `apps/collab` |
| **Studio & Library** | `GET /api/v2/workspaces/{id}/studio`, `GET /api/v2/library/packs`, `PUT/DELETE /api/v2/library/packs/{pkg}`, `GET /api/v2/events` (SSE) | `apps/core/{studio,library}` |

- **SSE 事件信封（固定格式，前端按主题精准失效缓存）**：
  ```json
  { "topic": "workspace.commit", "workspace_id": "...", "branch": "main", "revision": 43, "view_version": "sha256:..." }
  ```
- **统一 HTTP 错误信封（所有非 2xx 响应强制同构）**：
  ```json
  {
    "error": {
      "code": "VERSION_CONFLICT",
      "detail": "...",
      "written": false,
      "span": null,
      "context": {}
    }
  }
  ```
- **路由内联策略装饰器（`meanwhile/server/policy.py`）**：
  ```python
  def policy(
      *,
      scope: Literal["public", "session", "game", "manage", "author", "collab", "system"],
      feature: str | None = None,
      change_topic: str | None = None,
      require_confirmation: bool = False,
  ) -> Any: ...
  ```
  `create_app()` 启动结束前执行 `audit_route_policies(app)`：任何 `/api/v2/*` 路由未挂 `policy(...)` 直接抛 `RuntimeError` 拒绝启动。
- **无状态测试服务夹具（`meanwhile/server/testing.py`）**：
  ```python
  @contextmanager
  def ephemeral_server(*, mode: Literal["single", "multi"] = "single", features: set[str] = set()) -> Iterator[RunningServer]: ...
  ```
  禁止继承 `unittest.TestCase`，禁止使用 `unittest.mock.patch` 修改进程全局状态；允许同进程并发启动 2 个以上实例互不干扰。
- **统一代码生成命令与 `schema/protocols.json` 顶层结构（`tools/codegen.py`）**：
  - `python3 tools/codegen.py --write` / `--check`；
  - `schema/protocols.json` 冻结顶层键：`{"version": "2", "error_codes": [...], "guide_constraint_codes": [...], "queries": [...], "cli_operations": [...], "building_schema": {...}, "telemetry_schema": {...}}`。

---

## §9 跨层协作接缝总表（严禁绕行对照矩阵）

| 接缝 | 调用方 → 被调方 | 唯一合法协作接口 | 严禁出现的违规行为 |
|---|---|---|---|
| **S1** | `compiler` → `blueprint` / `runtime` | `compile_pack_set()` → `Arc<CompiledPackSet>`（含 `ExprPlan` / `GraphOpSpec`） | 禁止运行期重新解析 YAML 或跳过 `PlanCache` 校验 |
| **S2** | `runtime` → `store` | `WorldStore::{open_snapshot, get_receipt, commit, manage}` + `trait Snapshot` | 禁止 `runtime` 直接读 SQLite/RocksDB/文件或写裸 CAS 块 |
| **S3** | `runtime` → `compute` | `OperatorRegistry::execute(spec, seeds, &RedactingView, pack_set, tracker, budget)` | 禁止把未套 `RedactingView` 的 `Snapshot` 直接传给 `compute` |
| **S4** | `compute` → `vm` | `ScalarVm::eval(&pack_set.expr_plans[id], &ctx, budget)` | 禁止在 `compute` 里写领域特判逻辑代替 `ExprPlanId` |
| **S5** | `runtime` → `index` | `IndexEngine::{index_min, index_range, text_search}`（传已裁剪 `authorized_scopes`） | 禁止全量扫描未授权 Scope 再过滤 |
| **S6** | `py` → `runtime` / `compiler` / `store` | `meanwhile_v2` 唯一 6 个 MsgPack 函数（全程 `py.detach()`） | 禁止任何 `py.import()` 回调或按领域新增 PyO3 函数 |
| **S7** | `apps` → 外部依赖 | 仅通过 `EnginePort` / `InferencePort` / `SearchPort` / `OverlayAdapterPort` / `QuotaPort` / `EventBusPort` | 禁止 `apps` 导入 `fastapi`/`argparse`/`http.client` 或 monkey-patch |
| **S8** | `server` / `cli` → `apps` | 强类型 DTO 调用 `apps/{core,story,collab}`，写入口统一走 `WorkspaceUnitOfWork` | 禁止 `argparse.Namespace` 传参或绕过 `QuotaPort`/锁写库 |
| **S9** | `web` / `client` → `server` | 消费 `tools/codegen.py` 生成的 `web/src/gen/*` 与 `client/internal/gen/*` | 禁止手写 API 路径、禁止 `request<any>()`、禁止 Playwright mock 掉真实路由 |

## 启发式提示词元数据增补

本节仅增补 §3 的 `meanwhile.blueprint/2` 和编译产物，适用 [WP-H1](heuristic_client_design.md#7-分阶段任务卡wp-h1--wp-h5可直接交付-gpt-执行)。不改变依赖白名单、既有字段与序列化标签、编译入口、VM 指令、图算子、错误码、PyO3 六入口或 HTTP 信封。引导元数据不是授权或执行条件的替代品。

- [AST](../../native/v2/crates/blueprint/src/ast.rs) 中 `BlueprintDoc`、`ActionSpec<E,C,G>`、`QuerySpec<E,G>`（含 `ViewSpec`）分别增加可选 `guide: Option<PackGuide>`、`guide: Option<ActionGuide<E>>`、`guide: Option<ViewGuide<E>>`。缺省为 `None` 且省略序列化。新增结构拒绝未知字段，映射拒绝重复键。`.mw` 使用上下文关键字，包级至多一个块；操作级块只能位于动作、查询或视图体开头。组件说明放在包级 `components`，不改变组件声明。
- `PackGuide<E>` 的字段为 `title`、`role`、`focus`、`rules`、`entry`、`lenses`、`components`、`notes`。焦点使用 `type`、可选 `default` 和 `from_query`；`.mw` 的 `node`、`edge` 与 `T?` 分别降为 `ref(node)`、`ref(edge)` 与 `optional(T)`。`entry`、视角 `views`、`from_query` 指向查询或视图，组件键指向组件。`.mw` 短名限定到本包，跨包引用遵守依赖闭包。`note` 按声明顺序保留。
- 操作共用 `alias`、`label`、`summary`、`when`、`bind`、`params`。动作另有 `when_blocked`、`after`、`confirm`、`lens`，查询和视图另有 `hide_empty`、`fields`。动作使用一张别名表，查询与视图共用另一张；各表内别名区分大小写、全局唯一且不得占用对应全名。别名匹配 `^[a-zA-Z0-9_\p{Han}][a-zA-Z0-9_.\-\p{Han}]{0,63}$`。`bind` 从参数名映射到焦点名；未显式映射的同名兼容参数自动绑定。可选焦点仅在值非空时可绑定到必填参数。入口和视角引用的必填参数须能绑定，候选查询不得要求正在解析的焦点自身。
- [编译产物](../../native/v2/crates/blueprint/src/plan.rs) `CompiledPackSet` 增加可选 `guide: Option<CompiledGuide>`，含 `packs`、`focus_order`、`focus`、`action_aliases`、`query_aliases`。包按拓扑序合并焦点，拒绝不兼容的同名类型，后包可覆盖默认值或候选来源。所有 `when`（含提示、视角）只使用合并后的焦点参数帧，按 `focus_order` 对应 `SlotRef::Param`，结果必须为 `bool`。编译后 `E = ExprPlanId`，沿用既有计划表、源码定位和资源计量。
- 文本与规范化的条件表达式参与 `pack_digest`；空引导块不改变旧摘要。无引导的文档保持原规范字节和编译摘要。`compiled_summary` 仅在有引导时增加 `guide`，只投影 `titles`（按包 ID）、`focus`、`action_aliases`、`query_aliases` 及 `labels`（`actions`、`queries`、`components`、`lenses`），不输出条件、动态提示或求值结果。
