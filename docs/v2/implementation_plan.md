# Meanwhile v2 可执行任务拆分清单（面向 GPT 分步实现）

> **配套文档**：
> - 架构总览：[target_architecture.md](./target_architecture.md)
> - **冻结接口契约（GPT 必须逐字遵守，零自由发挥）**：[v2_frozen_contracts.md](./v2_frozen_contracts.md)
> - 现状诊断：[architecture_audit.md](./architecture_audit.md)
>
> **使用方式**：每次只向 GPT 派发 **1 个 Work Package（WP）**，将「§0 全局执行约束」+「[v2_frozen_contracts.md](./v2_frozen_contracts.md) 对应章节」+「该 `WP-XX` 任务卡」一并喂给它；全部验收命令跑绿并 commit 后再开下一张。

---

## §0 给 GPT 的全局执行约束（每次派发任务时附带）

0. **契约优先，严禁自由发挥**：所有 Cargo 依赖白名单、目录名、Rust `pub struct` / `pub enum` / `pub trait` 签名、`meanwhile.blueprint/2` YAML 字段名、`meanwhile_v2` 6 入口 PyO3 ABI 与 HTTP 错误信封必须**逐字照搬** [v2_frozen_contracts.md](./v2_frozen_contracts.md)，严禁私自改名、增删字段或引入白名单外第三方库（如 `tokio`/`anyhow`/`eyre`/`dashmap`/`rayon`）。

1. **严格按任务卡边界工作**：只创建/修改当前 WP 明确列出的目录与文件；**严禁**提前修改或删除旧 `engine/`、`story_server/`、`admin/`（除任务卡显式要求外），旧代码仅作只读参考。
2. **严守分层 DAG**：
   - Rust workspace 依赖严禁倒置或成环：`L0(codec, model)` → `L1(blueprint, compiler)` → `L2(store, vm, index, compute，四者互不依赖，仅 compute 可依赖 vm)` → `L3(runtime)` → `L4(py)`。
   - Python 包严格遵守 `import-linter` 规则，禁止 `sys.path` 篡改与跨包导入 `_` 私有符号。
3. **绝对禁令**：
   - Rust 生产代码（`native/v2/` 各 crate）必须 `#![forbid(unsafe_code)]`（除非 FFI 绑定层 `meanwhile-py` 由 PyO3 宏生成）；
   - Rust 绝不调用 `py.import()`、绝不执行 Python 回调、绝不硬编码任何领域名词（如 `spatial`/`sexuality`/`fluids`/`git`/`api`/`character`/`narration`）或中文业务报错；
   - Rust 生产源码中严禁嵌入试验性 `#[cfg(test)]` 业务控制流钩子；
   - 严禁修改前置 WP 已冻结的公共 trait/struct 签名（如确需扩展，必须先显式提变更说明）。
4. **交付标准**：每个 WP 必须附带单元测试/属性测试，并实际运行任务卡里的全部验收命令全部通过后方可结束。

---

## §1 全局任务依赖拓扑（DAG）

```mermaid
flowchart TD
    WP00["WP-00: 工程护栏 + experiments 剥离 + packaging 共享"]

    WP01["WP-01 [L0]: meanwhile-codec + meanwhile-model"]
    WP02["WP-02 [L1]: meanwhile-blueprint (AST + CompiledPlan)"]
    WP03["WP-03 [L1]: meanwhile-compiler (静态校验 + 降级 + PlanCache)"]

    WP04["WP-04 [L2]: meanwhile-vm (Decimal/Rational/竞争)"]
    WP05["WP-05 [L2]: meanwhile-index (OrderedIndex + 分区倒排)"]
    WP06["WP-06 [L2]: meanwhile-compute (GraphView + 5 算子)"]
    WP07["WP-07 [L2]: meanwhile-store (CAS 分片树 + Memory 后端)"]

    WP08["WP-08 [L3]: meanwhile-runtime + Slice 1a 双域纯内存闭环"]

    WP09["WP-09 [L2+]: meanwhile-store 持久化 (SQLite/BlobDB/冷归档)"]
    WP10["WP-10 [L4]: meanwhile-py (6 入口) + meanwhile/sdk + contracts"]

    WP11["WP-11: 标准与 RPG 蓝图包迁移 (packs/std + packs/rpg)"]
    WP12["WP-12: 团队知识管理蓝图包 (packs/km)"]

    WP13["WP-13: meanwhile/apps + 薄 meanwhile/cli"]
    WP14["WP-14: 统一 meanwhile/server + testing.py + registry 切编译"]

    WP15["WP-15: 四语言 SSOT Codegen + Go client 升级"]
    WP16["WP-16: Web Studio 重构 + 统一切换与旧代码清场"]

    WP00 --> WP01
    WP01 --> WP02 --> WP03
    WP02 --> WP04
    WP02 --> WP05
    WP04 --> WP06
    WP02 --> WP07
    WP03 --> WP08
    WP04 --> WP08
    WP05 --> WP08
    WP06 --> WP08
    WP07 --> WP08

    WP07 --> WP09
    WP08 --> WP09
    WP08 --> WP10
    WP09 --> WP10

    WP10 --> WP11
    WP10 --> WP12
    WP11 --> WP13
    WP12 --> WP13
    WP13 --> WP14
    WP14 --> WP15
    WP15 --> WP16
```

> **并行机会**：`WP-04`、`WP-05`、`WP-07` 可在 `WP-02` 冻结后并行派发；`WP-09` 与 `WP-10`（先对接 Memory 后端）可并行；`WP-11` 与 `WP-12` 完全正交可并行！

---

## §2 逐项任务卡（可直接拆条交给 GPT 实现）

### Stage 0 · 工程底座与护栏

#### `WP-00` · 工程护栏、试验代码剥离与共享打包契约
- **依赖**：无
- **目标范围（允许修改/新建）**：
  - 新建根 `pyproject.toml`（声明正式包 `meanwhile`、`import-linter` 配置与 pytest/unittest 入口）；
  - 新建空骨架目录：`meanwhile/{contracts,sdk,apps,server,cli}/__init__.py`、`packs/{std,rpg,km}/`、`native/v2/Cargo.toml`（独立 v2 workspace，与旧 `native/Cargo.toml` 隔离）；
  - 将 `native/src/` 中 `#[cfg(test)]` 试验代码（`journal/bitmap*`、`journal/layers/{projection,effect,witness}.rs`、`recall/incremental.rs`）迁出至 `native/experiments/`，清除原生产文件中对应 `#[cfg(test)]` 控制流钩子；
  - 新建 `meanwhile/contracts/packaging.py`（统一 `PackageManifest v2`、`ReleaseDescriptor v2`、`release_digest` 与 Ed25519 `Attestation v1`），让 `workshop/` 与 `registry/` 改用这一份单一定义；
  - 更新 `.github/workflows/platforms.yml`：补齐 `import-linter`、`tools.test_generate_story_operations`、`admin/frontend` `tsc` + 单测。
- **参考旧文件**：`workshop/remote.py`、`workshop/locks.py`、`workshop/attest.py`、`registry/backend/publishing.py`、`registry/backend/validation.py`、`native/Cargo.toml`。
- **关键约束**：
  - `import-linter` 必须固化 4 条规则：① `meanwhile.contracts` 不依赖其他内部包；② `meanwhile.sdk` 仅依赖 `contracts`；③ `meanwhile.apps` 不依赖 `server`/`cli`，且 `apps.story` 与 `apps.collab` 互不依赖；④ `meanwhile.*` 禁止导入旧 `engine`/`story_server`/`admin`。
- **验收标准**：
  - `cargo test --manifest-path native/Cargo.toml` 全绿；
  - `lint-imports` 零违规；
  - `workshop` 与 `registry` 测试通过且 `release_digest` 仅存在 1 处实现。

---

### Stage 1 · Rust 核心内核 — Slice 1a（L0–L3 纯内存最小双域闭环）

#### `WP-01` · `[L0]` `meanwhile-codec` + `meanwhile-model`（纯 ECS 基础模型与值系统）
- **依赖**：`WP-00`
- **目标范围**：
  - `native/v2/crates/codec/`（迁移并清理现有 `native/codec`，保持 `#![forbid(unsafe_code)]`）；
  - `native/v2/crates/model/`（全系统唯一 L0 共享类型 crate，零其他内部依赖）。
- **参考旧文件**：`native/codec/src/*`、`native/src/formula/decimal.rs`。
- **冻结公共契约（必须精确定义并导出）**：
  - 身份与图容器：
    - `ScopeId(String)`、`NodeId(String)`、`EdgeId(String)`、`CompTypeId(u32)`、`Generation(u64)`、`Revision(u64)`、`Seq(u32)`、`OverlayId(u32)`
    - `EntityRef::{ Persistent { scope: ScopeId, id: EntityId }, Ephemeral { overlay: OverlayId, id: u32 } }`（区分 `EntityId::Node(NodeId)` / `EntityId::Edge(EdgeId)`）
    - `Node { id: NodeId, generation: Generation, components: BTreeMap<CompTypeId, Value> }`
    - `Edge { id: EdgeId, src: NodeId, dst: NodeId, generation: Generation, components: BTreeMap<CompTypeId, Value> }`（硬约束：`!components.is_empty()`）
    - `CompBitset`（至少 128-bit 位图，用于边组件 $O(1)$ 过滤）
  - 确定性值系统 `Value`：`Null | Bool(bool) | Int(i64) | Decimal(Decimal40) | Rational(BigRational) | Str(String) | Ref(EntityRef) | List(Vec<Value>) | Map(BTreeMap<String, Value>)`（实现确定性 `Ord` / 规范化哈希编码，严禁浮点数 `f64`！）。
  - 错误与诊断：`ErrorCode`（结构化枚举，含 `Unauthorized` / `NotFound` / `VersionConflict` / `BudgetExceeded` / `SchemaInvalid` / `ClaimConflict` / `EphemeralWriteForbidden` / `CycleDetected` / `CompilationFailed` 等）、`SourceSpan { pack_id, rule, line, col }`、`KernelError`。
  - 预算与授权：`BudgetLimit`、`BudgetMeter`（可计量 `vm_ops`/`scans`/`hops`/`frontier`/`nodes`/`bytes`，超限返回 `BudgetExceeded`）、`Purpose`、`ActionPerm`、`ScopeGrant`、`AuthorityToken { principal, purpose, auth_epoch, scope_grants }`。
- **验收标准**：
  - `cargo test --manifest-path native/v2/Cargo.toml -p meanwhile-codec -p meanwhile-model` 全绿；
  - 覆盖 `Value` 规范化序列化/反序列化往返、确定性排序与 `BudgetMeter` 边界测试。

---

#### `WP-02` · `[L1]` `meanwhile-blueprint`（`meanwhile.blueprint/2` AST + 6 族定义 + `CompiledPlan` 结构）
- **依赖**：`WP-01`
- **目标范围**：`native/v2/crates/blueprint/`（仅依赖 `meanwhile-model`）。
- **冻结公共契约**：
  - 对外规范 AST（支持 YAML/JSON/CBOR 反序列化，严格 `deny_unknown_fields`）：
    - `BlueprintDoc { format: "meanwhile.blueprint/2", pack: PackHeader, requires: Vec<PackRef>, components, capabilities, scope_facets, indexes, search_indexes, extension_points, occurrences, predicates, actions, reactions, queries, views }`
    - `ComponentSchema { target: TargetKind(Node|Edge|Any), ephemeral: bool, edge_index: bool, role: ComponentRole(Primary|Auxiliary), fields: BTreeMap<String, FieldSchema>, requires: Vec<CompRef> }`
    - `IndexSpec { name, target_component, filter_expr, order_by: Vec<String> }`
    - `SearchIndexSpec { name, target_component, fields: Vec<String>, analyzers: Vec<AnalyzerKind>, scope_partitioned: bool }`
    - 6 族语句/表达式 AST：`ExprAst`、`QueryStmt`（含 `index_min`/`index_range`/`text_search`/`semantic_search`/`graph_op`/`expand_overlay`）、`ActionStmt`（含 `guard`/`claim`/`transfer`/`patch`/`emit`/`step_loop`/`yield_boundary`）、`ReactionRule`（含 `on`/`for_each`/`reduce_hooks`/`deliver`/`bridge`/`barrier`）、`ViewSpec`。
  - 内部编译产物数据结构（供 `compiler`/`vm`/`compute`/`runtime` 共用）：
    - `CompiledPackSet`（含规范化 `pack_digest`、`CompRegistry` 映射表、`ExprPlan` 字节码表、`GraphOpSpec` 表、`ActionPlan` 表、`ReactionPlan` 表、`QueryPlan` 表、`SourceMap`）。
- **验收标准**：
  - `cargo test -p meanwhile-blueprint` 全绿；
  - 能无损解析包含 `std.time_stepped/1`、`std.time_wall/1`、`std.speech/1` 与 `km.api/1` 4 份真实 YAML 蓝图夹具，未知字段严格报错。

---

#### `WP-03` · `[L1]` `meanwhile-compiler`（唯一校验器、DAG 检查、降级编译与 `PlanCache`）
- **依赖**：`WP-02`
- **目标范围**：`native/v2/crates/compiler/`（仅依赖 `meanwhile-model` + `meanwhile-blueprint`）。
- **参考旧文件**：`engine/compiler/{verifier,lowering,expressions,canonical}.py`（仅参考校验逻辑边界，不照搬 Python 代码）。
- **必须实现的 6 个独立 Pass**（每 Pass 单独文件，严禁 800 行上帝类）：
  1. `passes/dag.rs`：解析 `requires` 依赖闭包并做拓扑排序，有环直接报 `ErrorCode::CycleDetected`；
  2. `passes/schema.rs`：分配全局唯一 `CompTypeId`，校验 `target`/`ephemeral`/`edge_index`/`requires` 合法性，验证所有组件字段类型；
  3. `passes/expr.rs`：静态类型推导与检查（`Int`/`Decimal`/`Rational`/`Bool`/`Str`/`Ref`/`Optional`），禁止未声明字段、禁止浮点数、降级为寄存器字节码 `ExprPlan` 并强制计算静态指令预算上界；
  4. `passes/access.rs`：安全边界验证——**编译期拒绝任何 `Action`/`Reaction` 对 `ephemeral: true` 组件执行 `patch`/`set_field`/`transfer`**；校验 `edge_guard`/`hop_step` 纯只读无副作用；校验 `step_loop.max_steps` 与全部 `limit`/`budget` 不超过全局硬顶；
  5. `passes/lower.rs`：将 Action/Reaction/Query/View 降级为 `CompiledPackSet`，保留完整 `SourceMap`，计算规范化内容寻址摘要 `pack_digest`；
  6. `cache.rs`：线程安全 LRU `PlanCache`（按 `pack_digest` 缓存 `Arc<CompiledPackSet>`）。
- **验收标准**：
  - `cargo test -p meanwhile-compiler` 全绿；
  - 负面单测覆盖：循环依赖、给 `node`-only 组件挂到 `edge`、向 `ephemeral: true` 写补丁、`step_loop` 缺 `max_steps`、越界预算、非法字段引用——全部返回带准确 `SourceSpan` 的结构化 `KernelError`。

---

#### `WP-04` · `[L2 · 可并行]` `meanwhile-vm`（寄存器标量 VM + 精确数值 + 确定性竞争抽签）
- **依赖**：`WP-02`
- **目标范围**：`native/v2/crates/vm/`（仅依赖 `meanwhile-model` + `meanwhile-blueprint`）。
- **参考旧文件**：`native/vm/src/*`、`native/src/formula/*`、`native/src/jobs/*`。
- **核心要求**：
  - 执行 `ExprPlan` 字节码，支持短路 `and`/`or`/`choose`、`i64` 溢出检查、40 位精确 `Decimal`、精确 `BigRational`、区间比较；
  - 每条指令扣减 `&mut BudgetMeter`，超限立即返回 `ErrorCode::BudgetExceeded`；
  - 提供白名单 `Pure Builtins`（`clamp`、`min_non_null`、`max_non_null`、`merge_rank` 等）与确定性竞争/SHA-256 抽签算子；
  - 支持读取外部传入的只读槽位（`node`/`edge`/`current`/`event` 字段，通过只读回调 trait `EvalContext`，无存储依赖）。
- **验收标准**：
  - `cargo test -p meanwhile-vm` 全绿；
  - 覆盖短路除零不报错、40 位 Decimal 精度、大整数溢出拒绝、预算超限中止、抽签确定性（同 seed 同输入比特一致）。

---

#### `WP-05` · `[L2 · 可并行]` `meanwhile-index`（通用 `OrderedIndex` + 分区全文模糊倒排 + 批量算分）
- **依赖**：`WP-02`
- **目标范围**：`native/v2/crates/index/`（仅依赖 `meanwhile-model` + `meanwhile-blueprint`）。
- **参考旧文件**：`native/src/cognition/*`、`native/src/recall.rs`（仅复用纯算分/分页算法，严禁迁入 `scopes/1..6` 硬编码）。
- **核心要求**：
  - `OrderedIndex`：按 `IndexSpec` 维护有序键 `(prefix..., sort_key, entity_id)`，支持 `index_min(prefix, gt, lte)` 与 `index_range(prefix, range, limit)`，返回显式 `complete` 标记；
  - `SearchIndex`（分区词项/模糊倒排）：物理按 `(ScopeId, Generation)` 分区，内置 CJK n-gram + 英文分词 BM25 + trigram 拼写容错，支持 `search(authorized_scopes, query, limit, budget)`，**无权 Scope 分区绝不参与打分与预算扣减**；
  - 批量曲线/保留算分接口（纯数据批输入 → 批量结果，支持活跃页裁剪）。
- **验收标准**：
  - `cargo test -p meanwhile-index` 全绿；
  - 单测验证：中文模糊词（如“老单 变了”）召回、跨 Scope 分区隔离（向无权 Scope 写入 1 万条高相关词条，授权查询结果与评分比特一致）。

---

#### `WP-06` · `[L2 · 可并行]` `meanwhile-compute`（`trait GraphView` + `trait GraphOperator` + 5 核心算子）
- **依赖**：`WP-04`
- **目标范围**：`native/v2/crates/compute/`（仅依赖 `meanwhile-model` + `meanwhile-blueprint` + `meanwhile-vm` + `petgraph`）。
- **参考旧文件**：`native/compute/src/*`（重点复用 `propagation.rs` 多标签前沿与舍入/环策略）。
- **冻结公共契约**：
  - `pub trait GraphView`：`node(EntityRef)`、`edge(EntityRef)`、`component(EntityRef, CompTypeId)`、`out_edges(EntityRef, EdgeFilter)`、`in_edges(EntityRef, EdgeFilter)`；
  - `pub trait GraphOperator: Send + Sync`：`name()`、`execute(spec, seeds, view, vm, tracker, budget) -> Result<ComputeResult, KernelError>`；
  - `OperatorRegistry` + 5 个内置算子：
    1. `neighbors`（直接流式扫 `GraphView`，不建 `petgraph`，保留平行边）；
    2. `aggregate`（流式融合调用 `vm` 归约 `sum/min/max/count/any/all/exists`）；
    3. `shortest_path`（Dijkstra 最小代价，支持 `edge_guard` / `edge_weight` `ExprPlanId`）；
    4. `propagate`（多标签有界前沿传播、逐跳舍入、环策略、最强到达合并）；
    5. `traverse`（有界有向子图遍历/反向血缘反查，支持返回未展开的 `evidence_ref` 列表供上层触发 `NeedsOverlay`）。
- **关键约束**：
  - 严禁向结果或平局裁决暴露 `petgraph::NodeIndex` / `EdgeIndex`；所有结果按 `(EntityRef, key)` 确定性排序；
  - 被 `edge_guard` 过滤掉的边也必须记入 `ReadTracker`；超预算返回 `ComputeResult { complete: false, truncated_by: Some(...) }`。
- **验收标准**：
  - `cargo test -p meanwhile-compute` 全绿；
  - 包含 [GRAPH_ARCHITECTURE.md §3](../../engine/GRAPH_ARCHITECTURE.md#L79-L81) 经典反例验证：直达低代价弱路径 vs 绕行强路径，验证 `shortest_path` 与 `propagate` 各自语义严格正确且不互混；验证平行边保留与插入顺序无关性。

---

#### `WP-07` · `[L2 · 可并行]` `meanwhile-store`（CAS 分片树 + 分桶邻接页 + `Memory` 后端 + `Outbox`）
- **依赖**：`WP-02`
- **目标范围**：`native/v2/crates/store/`（仅依赖 `meanwhile-codec` + `meanwhile-model` + `meanwhile-blueprint`）。
- **参考旧文件**：`native/src/blocks.rs`、`native/src/world.rs`、`native/src/world/{refs,timeline,copy}.rs`。
- **核心要求**：
  - 定义 `WorldStore` trait 与持久化契约：`open_snapshot(position)`、`read_node`、`read_edge`、`scan_adj_out(scope, node, comp_id, page)`、`scan_adj_in(...)`、`read_index_page(...)`、`receipt(request_id)`、`commit(expected_rev, ScopedChangeSet, Receipt, OutboxBatch)`、管理命令（`branch`/`fork`/`tag`/`undo`/`timeline`/`diff`/`copy`）；
  - 实现 Scope 内部 **64 路 CoW 哈希分片树（HAMT）** + **边本体单份存储（`edges/`）** + **仅对 `edge_index: true` 组件建 `(NodeId, CompTypeId)` 轻量邻接桶（存 `(EdgeId, dst, comp_bitset)`）** + 线程安全不可变 `BlockCache`；
  - 本 WP 先实现 `MemoryBackend`（让 `WP-08` 立刻跑通纯内存闭环，`SQLite`/`BlobDB` 在 `WP-09` 补齐）。
- **验收标准**：
  - `cargo test -p meanwhile-store` 全绿；
  - 覆盖：固定快照后提交不影响旧快照、任意节点 `fork`、撤销后旧修订不能提交、同 `request_id` 同摘要重放返回原回执/异摘要冲突、`Outbox` 严格单调 `seq`、1 万节点 Scope 修改 1 个节点仅写 ≤ 4 个新块。

---

#### `WP-08` · `[L3]` `meanwhile-runtime` + **Slice 1a 双域纯内存闭环验收**
- **依赖**：`WP-03`, `WP-04`, `WP-05`, `WP-06`, `WP-07`
- **目标范围**：`native/v2/crates/runtime/` + `packs/{std,rpg,km}/` 最小验收蓝图夹具。
- **核心实现**：
  1. `view.rs`：
     - `CompositeGraphView`（叠合 `PersistentSnapshot` + `WorkingSetOverlay` + `EphemeralOverlaySet`，自动构建跨层 `anchor_in_edges`/`anchor_out_edges`）；
     - `RedactingView<CompositeGraphView>`（严格按 `AuthorityToken` 在输入端裁剪：无权 Scope 零加载、隐藏组件/字段剥离、边需自身+两端均获准、**裁剪掉的项绝不扣减 `BudgetMeter`**、无权 ID 与不存在返回相同 `NotFound`）；
  2. `pipeline.rs`：`TransactionPipeline::apply` & `resume`（Phase 1 权限/幂等/SteppedLoop → Phase 2 Action/VM/Claim 冲突检测 → Phase 3 发生点 `seq` 瞬时拓扑投影 + `Bridge` 白名单脱敏投递 + `audit.provenance` → Phase 4 `Wake/Barrier` → Phase 5 索引更新 + `ScopedChangeSet` 原子提交 + 对外不透明 `view_version`）；
  3. `query.rs`：`QueryEngine::execute` & `resume_query`（支持 `EphemeralOverlay` 预挂载与 `NeedsOverlay` 批量挂起、支持 `NeedsSearch` 挂起与 4 道复验、显式返回 `complete / incomplete / empty`）；
  4. **属性测试（`proptest`）**：固定可见子图与 `AuthorityToken`，随机增删改无权 Scope 节点/边/大流量数据，断言查询结果、排序、分页、预算消耗与 `view_version` **100% 比特级一致**！
- **Slice 1a 强制验收门禁（纯 Rust `cargo test`，零 Python）**：
  - **门禁 A（RPG 闭环）**：编译最小 `std.time_stepped` + `std.spatial` + `std.speech`，验证「先发言再关门 vs 先关门再发言」门外安娜收到的感知不同；验证 `Advance` 在检查点触发 `Must-Complete Barrier` 无锁挂起与 `resume` 续算；
  - **门禁 B（知识管理闭环）**：完全不加载任何 RPG 蓝图，仅编译 `std.time_wall` + `km.api` + `km.collab`，验证 S-04（同快照双时间 7 天 vs 15 天）、S-05（冲突条款并列 + 屏障）、S-09（限权统计不泄露隐藏团队）、R7 `NeedsOverlay` 展开与 Arena 释放、S-08 `NeedsSearch` 降级与图核验。

---

### Stage 2 · 持久化后端完备 + 薄 Python 绑定（Slice 1b）

#### `WP-09` · `meanwhile-store` 持久化后端（`SQLite` + `BlobDB/LSM` + 冷热归档）
- **依赖**：`WP-07`, `WP-08`
- **目标范围**：`native/v2/crates/store/src/backends/{sqlite,lsm,archive}.rs`。
- **参考旧文件**：`native/src/storage.rs`、`native/src/storage/{sqlite,lsm}/*`、`engine/archive.py`、`engine/blob_slots.py`、`engine/win_files.py`。
- **核心要求**：
  - 将经过验证的 SQLite 并发事务/文件锁、BlobDB 进程内句柄槽池（`SLOTS`）与 Zstd 冷归档/解冻逻辑迁入 `meanwhile-store`；
  - 严禁绕过 `meanwhile-store` 从 Python 直接连 SQLite 查表。
- **验收标准**：
  - `Memory`、`SQLite`、`BlobDB` 三后端跑同一套 `store` 契约测试与 `WP-08` 双域集成测试 100% 等价；
  - 故障注入测试：在写块、写节点、写回执之间注入失败，重开库后只见完整旧态或完整新态；
  - 基准对比：单事务写放大与局部读性能优于旧版基准（`tools/bench_world_store.py`）。

---

#### `WP-10` · `[L4]` `meanwhile-py`（6 入口 PyO3 绑定）+ `meanwhile/sdk/` + `meanwhile/contracts/`
- **依赖**：`WP-08`, `WP-09`
- **目标范围**：
  - `native/v2/crates/py/`（仅暴露 6 个 PyO3 函数/方法：`compile_blueprint`、`open_store`、`apply`、`query`、`resume`、`manage`，使用 `rmp-serde` MsgPack 或紧凑二进制跨界，全程 `py.detach()` 释放 GIL，**零 Python 回调**）；
  - `meanwhile/contracts/`（SSOT 协议 DTO、`ErrorCode` 镜像与校验）；
  - `meanwhile/sdk/`（~400 LOC 极薄 Python Authoring DSL，只负责拼 `meanwhile.blueprint/2` AST 并调用 `compile_blueprint` 校验）。
- **验收标准**：
  - `maturin develop` 构建成功；Python 调用 `meanwhile/sdk` 编写 `std.time_stepped` 并通过 Rust 编译执行测试；
  - 静态检查确认 `native/v2/crates/py/` 零 `py.import` 调用、公开导出符号 ≤ 6 个入口。

---

### Stage 3 · 双域蓝图包全量迁移（Phase 2）

#### `WP-11` · 标准基础与 RPG 蓝图包全量迁移（`packs/std/*` + `packs/rpg/*`）
- **依赖**：`WP-10`
- **目标范围**：`packs/std/{time_stepped,time_wall,activities,cognition}/`、`packs/rpg/{spatial,inventory,speech,clothing,physiology,intimacy,building,narrative}/`、`tests/packs/rpg/`。
- **参考旧文件**：`engine/stdlib/*`（含 `behavior.py`）、`engine/{clothing,footwear_action,toy_actions,spatial_actions,building_actions,scenes,timers,domains/evolution*,domains/retained}.py`、`content/*`。
- **核心要求**：
  - 100% 使用 `meanwhile.blueprint/2` 表达（零 Python 运行期逻辑），每个包附带独立 YAML 行为向量测试；
  - `cognition` 包通过 `ScopeFacet` + `audit.privileged_facets` 实现 `vivid/gist/faded` 与 `EpistemicBindingTable`，支持同一角色从 `passive` 无缝切换至 `reactive` / `agentic`。
- **验收标准**（S1–S4 全部通过）：
  - S1：`old-town` 默认 `passive` 模式纯 Rust 单次提交跑通（零额外 AI 调用）；
  - S2：同一 `old-town` 档将安娜切为 `agentic`，发生点感知自动触发 `Barrier` 挂起与续算；
  - S3：`chime` 正交双时钟经 `std.time_stepped` + `bridges` 跑通；
  - S4（换包检验）：移除 `packs/rpg/{intimacy,building}`，内核与其余包全绿。

---

#### `WP-12` · `[可与 WP-11 并行]` 团队知识管理 / API 协作蓝图包（`packs/km/*`）
- **依赖**：`WP-10`
- **目标范围**：`packs/km/{git,api,release,check,collab}/`、`tests/packs/km/`。
- **参考旧文件**：`engine/TEAM_KNOWLEDGE.md`、`engine/API_COLLABORATION.md`、`engine/API_COLLABORATION_DOMAIN.md`。
- **核心要求**：
  - 严格落地 `git.Parent(edge_index=true)`、`api.{Field,FieldRevision,Evolution,Reads,Unit,OnMissing,OnNull}`、`release.{Build,Distribution,Traffic}`、`check.{Obligation,Comparison,Result}` + 临时组件 `check.{PageRun,Exchange,Invocation,FlagEvaluation}(ephemeral=true)`、`collab.{Receipt,Impact,RiskItem,ReviewPolicy,ReviewRequest}`；
  - 覆盖规则 P-00~P-15 核心逻辑与 S-08 三路模糊查询（词项 + `NeedsSearch` + 图核验）。
- **验收标准**（S5 换包检验）：
  - **完全卸载 `packs/rpg/*`**，仅加载 `std.time_wall` + `packs/km/*`，跑通 `TEAM_KNOWLEDGE.md` S-01~S-09 及 `API_COLLABORATION.md` 关键权限/回放/临时图场景（S-10、S-44~S-47、S-55~S-57）。

---

### Stage 4 · Python 薄宿主、统一服务端与评测解耦（Phase 3）

#### `WP-13` · `meanwhile/apps/` 应用服务层 + 薄 `meanwhile/cli/`
- **依赖**：`WP-11`, `WP-12`
- **目标范围**：`meanwhile/apps/{core,story,collab}/`、`meanwhile/cli/`、`tests/apps/`。
- **参考旧文件**：`engine/story.py`、`engine/{casting,creation,opening,visits,views,narrative}.py`、`engine/{prompts,guidance}/*`、`story_server/{assistant,studio*,save_export*,maintenance,model_budget}.py`。
- **核心要求**：
  - `apps/core/`：`WorkspaceService`、`LibraryService`（合并 `admin/resource_library.py` + `setting.py`）、`StudioService`（直接从编译后的 `Blueprint` 元数据直出 Schema，零 `argparse` 反射与 `_OP` 访问）、`OrchestrationService`（标准 `InferencePort` + `MeteredInferenceAdapter`，淘汰 `host._generate` monkey-patch）；
  - `apps/story/`：`PlayService`、`AuthorService`（唯一审批摘要格式）、`CastingService`、`GuidanceService`（整合 `prompts/` + `guidance/` 并吸收原 `story.py` 中文提示）；
  - `apps/collab/`：`ChangeService`、`ReviewService`、`ImpactQueryService`、外部 `SearchPort` / `OverlayAdapter` 接口；
  - `meanwhile/cli/`：薄 CLI（≤ 300 LOC），直接调 `apps/*`，彻底告别 `argparse.Namespace` 服务调用。
- **验收标准**：
  - `lint-imports` 全绿；`apps/*` 零 FastAPI/argparse 依赖；覆盖 Play/Author/Casting/Collab 全量用例。

---

#### `WP-14` · 统一 FastAPI 服务端（`meanwhile/server/`）+ `server/testing.py` + `registry` 切 Rust 验包
- **依赖**：`WP-13`
- **目标范围**：`meanwhile/server/`、`registry/backend/worker.py`、`evaluation/` 与 `tools/` 评测夹具适配。
- **参考旧文件**：`story_server/{main,service,access,accounts,account_store,capacity,identity,workshop*,maintenance,save_export,turn_execution}.py`、`admin/{routes,engine_bridge}.py`。
- **核心要求**：
  - 合并原 `story_server` 与 `admin` 路由至 `meanwhile/server/routers/*`（搬运复用 `accounts`、`capacity`、`model_budget`）；
  - 实现路由内联 `@policy(scope, feature, change_topic)` + 启动全覆盖 Fail-Closed 审计（漏标即拒绝启动）；
  - 统一 `WorkspaceUnitOfWork`（全部写入口强制走认证复验 + `Scheduler` + 磁盘配额 + 原子提交 + 主题化 SSE）与单一全局 `MeanwhileError → HTTP` 异常映射器；
  - 新建无状态 `meanwhile/server/testing.py`（`EphemeralServer` 上下文管理器，无 `unittest.TestCase`、无 `mock.patch` 全局变量），迁移 `story_server/evaluation` 与 `tools/guidance_*`；
  - `registry/backend/worker.py` 改调 Rust `meanwhile-compiler` 验包。
- **验收标准**：
  - 全仓跨包循环依赖 = 0；所有写路由均验证配额与并发冲突；无状态并发启 2 个 `EphemeralServer` 实例互不干扰；`lint-imports` 零违规。

---

### Stage 5 · 四语言契约生成、Go CLI、前端重构与旧代码清场（Phase 4）

#### `WP-15` · 四语言 SSOT 代码生成（`tools/codegen.py`）+ Go CLI 升级（`client/`）
- **依赖**：`WP-14`
- **目标范围**：`tools/codegen.py`、`schema/{openapi,protocols}.json`、`client/internal/gen/`、`client/*.go`、`web/src/gen/`。
- **参考旧文件**：`tools/generate_{client_guidance,story_operations}.py`、`client/*`。
- **核心要求**：
  - 单一入口 `tools/codegen.py` 从 FastAPI OpenAPI 3.1 + `meanwhile.contracts` + 编译后蓝图元数据自动生成 `web/src/gen/`（TypeScript SDK）与 `client/internal/gen/`（错误码、18+ 约束码、查询表、操作描述符、`building/1`、引导文案），支持 `--check` 鲜度校验接入 CI；
  - 升级 Go `client/` 消费 `client/internal/gen/`（完整保留 `client/internal/{workspace,operations,telemetry}`），支持统一 `apply`/`query`/`resume`。
- **验收标准**：
  - `python3 tools/codegen.py --check` 通过；`go -C client test ./...` 全绿；消除 Go 与 Python 间手写动作/约束码/查询表重复。

---

#### `WP-16` · Web Studio 重构（`web/`）+ 最终切换与旧代码清场
- **依赖**：`WP-15`
- **目标范围**：`web/`（由 `admin/frontend/` 迁移重构）、删除旧 `engine/`、`admin/` Python 后端、`story_server/` 旧入口及旧 `native/src/` 6 个回调/PyDict 模块。
- **核心要求**：
  - 切换至 `web/src/gen/` Typed SDK，删除手写 `api.ts`、11 处裸 `request<any>()`、12 个失效 404 工坊端点与 `LocalWorkshop.tsx` 422 字段；
  - 引入主题化查询缓存（按 SSE `{topic, workspace_id, branch}` 精准失效）替代 `App.tsx` 单一全局 `revision`；
  - 拆解五大巨型组件（`Atlas`、`SavesPage`、`Inspector`、`Workbench`、`Author` 均拆至单文件 < 350 LOC，删除 `Author.tsx` 客户端迷你模拟器）；
  - Playwright E2E 全部改跑 `meanwhile/server/testing.py` 真实服务（删除掩盖漂移的 `page.route` Mock）；
  - **最终清场**：全套 Golden 回归 + 性能基准对比达标后，切换入口至 `meanwhile` + `native/v2`，物理删除旧遗留模块并更新 `README.md` / `AGENTS.md`。
- **验收标准**：
  - `cargo test --workspace`、`pytest`、`go -C client test ./...`、`npm --prefix web run build && npm --prefix web test`、真实服务端 Playwright E2E、`lint-imports`、`tools/codegen.py --check` **全绿**。
