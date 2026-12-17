# Meanwhile v2 图邻接存储与遍历架构演进设计

> **文档定位**：本文件为 Meanwhile v2 图存储（`meanwhile-store`）与运行时图视图（`meanwhile-runtime`）的性能与结构演进设计规范，可直接拆分为独立工作包交给 Coding Agent 实施或评审调整。
>
> **前置基线**：
> - [目标架构 §3.2 & §4.3](target_architecture.md)
> - [冻结接口契约手册](v2_frozen_contracts.md)
> - [全局组件 ID 与 128 位边过滤](component_ids.md)

---

## 1. 背景与核心架构结论

### 1.1 问题背景

Meanwhile v2 的核心业务（空间感知、社会关系多跳扩展、物品归属链、寻路、有界扩散、关联记忆召回）均为典型多跳图遍历场景。但在审查当前实现后发现，虽然设计上已规划了 CAS 分片树与邻接分桶，代码落地仍存在若干显著短板：

1. **冷缓存局部读失守**：[snapshot.rs](../../native/v2/crates/store/src/backends/snapshot.rs#L41-L108) 中 `scan_adj` / `read_ordered_entries` / `read_search_postings` / `read_inbox` 全部调用 `resolve_scope()` 加载整个 Scope；且每次点读即便命中内存缓存也会开启一次 DB 事务。
2. **全边扫描回退风险**：[graph.rs](../../native/v2/crates/store/src/graph.rs#L337-L361) 中只要 Scope 内存在任意未标记 `edge_index: true` 的边，无主桶查询就会退化为全 Scope 边表归并扫描；且 `Pages` 目录内联在 HAMT 叶子中，对超级节点存在写放大隐患。
3. **热路径重复查表与深拷贝**：[adjacency.rs](../../native/v2/crates/runtime/src/view/adjacency.rs#L23-L75) 与 [view.rs](../../native/v2/crates/runtime/src/view.rs#L118-L154) 在单次遍历内反复查找、深拷贝相同节点/边并重复执行权限校验（起点被重查 $deg(v)$ 次，VM 每读一个边字段触发 3 次实体读取与深拷贝）。

### 1.2 核心架构结论（先定原则，再做改造）

1. **不在持久化底层采用传统“物理偏移指针”免索引邻接（Neo4j 风格）**：
   - 跨节点使用内容哈希直接引用会导致双向边/环路无法构造 Merkle 哈希，且节点属性修改触发全图级联写放大；
   - 原地可变的物理文件偏移链表会破坏任意历史修订读取、树状时间线分支（非线性 MVCC）、CAS 去重与 `scope_root_hash`，并与 `Memory` / `SQLite` / `BlobDB` 统一 KV 抽象及 `#![forbid(unsafe_code)]` 冲突。
2. **采用“CAS + CoW 持久化底座 + 局部零拷贝遍历层 + 演进式半免索引底层”混合路线**：
   - **短期（P0）**：先补多跳图基准，再修复冷读整 Scope 加载、消除全边扫描、隔离超级节点邻接页块、修复缓存命中仍开 DB 事务的问题。
   - **中期（P1）**：在 `Snapshot` 与 `Runtime::View` 层引入零拷贝 `Arc` 读取与请求级实体/可见性缓存；**依据实测基准数据**再决定是否在 `store` 内部引入修订级 `SlotId(u32)` 内存热句柄图。
   - **长期（P2，格式版本升级）**：若大规模多跳图查表仍为瓶颈，将底层存储演进为 **`NodeSlot`（节点直接块引用其出入边邻接表）+ Scope 内 `u32` 持久化基数数组（Persistent Radix Array）**，在 100% 保留 CAS、CoW、分支共享与多后端统一的前提下，把跨实体间接寻址压缩至 2–3 次位运算数组下标访问。

---

## 2. 不可违背的红线与契约边界

任何调整与代码实施必须严格满足以下约束，不得为了性能绕过：

1. **安全 Rust 与依赖白名单（[v2_frozen_contracts.md §1.2](v2_frozen_contracts.md#L56-L70)）**
   - `meanwhile-store`、`meanwhile-compute`、`meanwhile-runtime` 强制 `#![forbid(unsafe_code)]`。
   - 严禁引入白名单外的第三方 crate（禁止 `tokio` / `dashmap` / `rayon` / `lru` 等；缓存淘汰用纯 `std` 实现）。
   - 禁止在内存图结构中使用 `Arc` 双向互指（会导致循环引用内存泄漏）；如建图句柄必须使用整数槽位 ID（`u32` Arena 索引）。
2. **L2 平行隔离与冻结 Trait 边界（[compute/src/lib.rs](../../native/v2/crates/compute/src/lib.rs#L1-L4)）**
   - `meanwhile-compute` **不得**依赖 `meanwhile-store`，任何物理存储句柄或内部槽位号不得越过 `GraphView` 边界。
   - P0 / P1 阶段不得破坏已冻结的 `Snapshot` 与 `GraphView` 现有方法签名；如需增加零拷贝读取能力，只允许在 `Snapshot` 上追加带默认实现的方法（或走正式契约评审）。
3. **输入端裁剪与 5 条防侧信道铁律（[target_architecture.md §3.2](target_architecture.md#L341-L346)）**
   - 边必须自身与 `src`/`dst` 两端同时获准，隐藏节点不可作为中转跳板。
   - 被 `RedactingView` 裁剪的节点/边**不扣减 `BudgetMeter` 预算**。
   - 权限校验包含 `hidden_comps` 与基于字段值的 ABAC `allowed_tags`（[view.rs](../../native/v2/crates/runtime/src/view.rs#L159-L182)），并须正确处理 `CompTypeId >= 128` 溢出 `CompBitset` 的语义（[component_ids.md](component_ids.md)）。
   - 跨请求共享的任何结构缓存只能存**未裁剪的持久化基线数据**；含权限判定结果的缓存必须严格绑定单次请求上下文 `(principal, purpose, auth_epoch, snapshot_rev)`，不得跨主体共享，也不得跨挂起存活（[query.rs](../../native/v2/crates/runtime/src/query.rs#L1-L2)）。
4. **严格确定性**
   - 遍历输出、分页结果与 `BudgetMeter` 截断前缀必须与缓存冷热、内部句柄分配顺序完全无关。
   - 注意 [execution.rs](../../native/v2/crates/compute/src/execution.rs#L266) 按 `(dst, edge)` 排序，而 `Snapshot::scan_adj` 按 `edge_id` 排序：在未变更排序契约前，禁止在 `View::scan` 中截断前几页后声称返回了全局有序前缀。
5. **存储格式演进与旧存档兼容**
   - 不改变 `Scope` 持久化结构的改动（P0-a、P0-b、P1）保持与现有 `config/2` 存档完全兼容。
   - 凡改变 `Scope` 块序列化格式或摘要规则的改动（P0-c 若改动 `Scope` 结构、以及 P2），必须采用明确的格式版本标识（如 `config/3` 或向后兼容反序列化）并提供离线副本迁移与 Fail-Closed 校验（参考 [backends/migration.rs](../../native/v2/crates/store/src/backends/migration.rs)），禁止静默破坏已有存档。

---

## 3. 现状缺陷精确盘点

| 编号 | 所在位置 | 现状问题 | 性能 / 架构影响 |
|---|---|---|---|
| **D1** | [snapshot.rs:41-108](../../native/v2/crates/store/src/backends/snapshot.rs#L41-L108) | `scan_adj` / `read_ordered_entries` / `read_search_postings` / `read_inbox` 均调用 `self.scope(scope)?` → `resolve_scope()` | 冷读 1 个节点的 3 条边会递归加载整个 Scope 的所有节点、边、索引与收件箱 |
| **D2** | [graph.rs:67-91](../../native/v2/crates/store/src/graph.rs#L67-L91) | `resolve_changes()` 对任意写 patch 调用 `resolve_scope()` | 冷写修改 1 个节点会先加载整个 Scope |
| **D3** | [snapshot.rs:28-46](../../native/v2/crates/store/src/backends/snapshot.rs#L28-L46)、[backends/mod.rs:333](../../native/v2/crates/store/src/backends/mod.rs#L333) | `ColdSnapshot::read` 命中 `pages` 缓存仍开一次 DB 只读事务并锁 `Mutex`；缓存超 4096 项直接整表清空 | 高频点读出现锁竞争、多余 DB 事务开销与周期性缓存雪崩 |
| **D4** | [graph.rs:337-361](../../native/v2/crates/store/src/graph.rs#L337-L361)、[adjacency.rs:102-108](../../native/v2/crates/runtime/src/view/adjacency.rs#L102-L108) | `unindexed_edges != 0` 且 `comp.is_none()` 时全表扫描 `self.edges`；若 `primary_comp` 未启用 `edge_index` 同样退化为 `None`；翻页每页重扫全表 | 通用多跳遍历退化为 $O(E \times \text{pages})$ |
| **D5** | [graph.rs:41](../../native/v2/crates/store/src/graph.rs#L41)、[pages.rs:10-12](../../native/v2/crates/store/src/pages.rs#L10-L12) | `Buckets` 为 `Hamt<NodeId, BTreeMap<CompTypeId, Pages<EdgeId, AdjEntry>>>`，`Pages` 页目录直接内联在 HAMT 叶子块 | 超级节点的上千项页目录会拖累同 HAMT 叶子内其他普通节点的写放大与冷读反序列化 |
| **D6** | [adjacency.rs:23-75](../../native/v2/crates/runtime/src/view/adjacency.rs#L23-L75)、[view.rs:118-154,236-254,331-350](../../native/v2/crates/runtime/src/view.rs#L118-L154) | 每次 `read_node`/`read_edge` 深拷贝完整实体；`adjacent` 已校验起点但每条候选边再由 `readable_edge` 重查起点；VM 每次 `component()` 重跑 `readable_edge`（3 实体查找 + 3 次深拷贝） | 热路径 CPU 与内存分配严重放大，掩盖真实索引开销 |
| **D7** | [blocks.rs:331-343](../../native/v2/crates/store/src/blocks.rs#L331-L343) | `Hamt::read` / `get` 每次查找均对 `NodeId(String)` / `EdgeId(String)` 重新计算 SHA-256 | 热遍历下每跳均有不必要的加密哈希与字符串比较开销 |

---

## 4. 目标架构与分层设计

整体架构分为 4 个递增层次，前两层不改变持久化协议即可落地，第三层按基准门控决定，第四层作为未来存储格式升级蓝图。

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ meanwhile-compute (L2, 纯逻辑图算子, 零存储依赖, 通过 GraphView 访问)      │
└────────────────────────────────────┬────────────────────────────────────┘
                                     ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ meanwhile-runtime::View (L3, RedactingView<CompositeGraphView>)         │
│  • 叠加 Snapshot + WorkingSetOverlay + EphemeralBatch                   │
│  • 请求级只读缓存: Arc<Node>/Arc<Edge>、实体可见性判定（绑定 auth 上下文） │
│  • 起点免重查 + 安全快筛（无 allowed_tags / 无 working 冲突 / 未溢出）    │
└────────────────────────────────────┬────────────────────────────────────┘
                                     ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ meanwhile-store::Snapshot (L2, 版本化只读快照)                           │
│  • [P0] ColdSnapshot 全路径按需 Loader 局部读取（零 resolve_scope）      │
│  • [P0] 缓存先查后开 DB 事务 + 有界淘汰缓存                              │
│  • [P1-a] 零拷贝 read_node_arc / read_edge_arc（默认兼容冻结 Trait）     │
│  • [P1-b 可选门控] 修订级未裁剪 SlotId(u32) 内存热拓扑缓存               │
└────────────────────────────────────┬────────────────────────────────────┘
                                     ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ 持久化 CAS + CoW 存储层 (Memory / SQLite / BlobDB 统一 KV)               │
│  • [P0] 全边基础双向邻接 (all) + 独立 Block 化邻接页（隔离超级节点）      │
│  • [P2] NodeSlot{props, adj_out, adj_in} + Scope 内 u32 持久化基数数组   │
└─────────────────────────────────────────────────────────────────────────┘
```

### 4.1 阶段一（P0）：局部读取、缓存治理与消除全边扫描

#### 4.1.1 `ColdSnapshot` 全面局部读取（修复 D1、D3）
- 为 `Root` 补齐按需路径读取方法（仿照已有的 `node_at` / `edge_at`）：
  - `adj_page_at(scope, node, dir, comp, page, loader)`：只加载 `Scope` 根块 → `adj_out`/`adj_in` HAMT 单一路线 → 目标桶 → 对应偏移页块。
  - `ordered_entries_at` / `search_postings_at` / `inbox_at`：只加载对应索引或收件箱的局部块，彻底移除 `ColdSnapshot::scope()` 的全 Scope 解析。
- **缓存先查后开事务**：
  - `ColdSnapshot` 读路径实现两段式 `Loader`：优先在内存中尝试用 `BlockCache` 完成整条路径读取；只有真正出现缓存未命中（`CacheMiss`）时，才开启底层 `db.transaction(false, ...)` 回填缺失块并写入缓存。
- **替换 4096 整表清空**：
  - 用纯 `std` 实现有界淘汰缓存（例如两代热/温双表 `hot`/`warm` 轮转，容量各 2048–4096；读命中 `warm` 晋升到 `hot`，`hot` 满时淘汰旧 `warm`、`hot` 降为 `warm`），避免突发性全表抖动。
- **冷写局部化（D2，建议独立子任务）**：
  - `Hamt` 支持带 `Loader` 的按需路径加载（`resolve_key(&key, loader)`），`resolve_changes` 仅解析补丁实际涉及的 `NodeId`/`EdgeId`/桶路径，避免单节点写入拉起整个 Scope。

#### 4.1.2 全边基础双向邻接与独立块隔离（修复 D4、D5）
- **所有边均建基础双向邻接**：
  - 无论边上的组件是否声明 `edge_index: true`，每条边都在 `src` 的出边与 `dst` 的入边维护基础邻接条目（`all` 桶）；对 `edge_index: true` 的组件额外维护组件分桶。
  - 通用遍历（`comp == None`）或 `primary_comp` 未建桶时，直接读取 `all` 桶，**彻底删除 `unindexed_edges` 及 `self.edges.leaves()` 全边扫描回退路径**，同时免去 `comp == None` 时的多桶 k-way 归并。
  - 更新边时，若仅修改边组件字段值（`src`/`dst`/`generation`/组件键集合均未变），保持现有优化（[graph.rs:256-263](../../native/v2/crates/store/src/graph.rs#L256-L263)），**不触碰任何邻接桶**。
- **超级节点页目录块隔离**：
  - 将节点邻接容器与分桶页表独立封装进 `Block<...>`，避免把数百上千条页目录项内联在 HAMT 叶子块中：
    ```rust
    // 概念结构：HAMT 叶子仅存 32B 块哈希，不内联超级节点页目录
    type Buckets = Hamt<NodeId, Block<NodeAdj>>;

    struct NodeAdj {
        all: Block<Pages<EdgeId, AdjEntry>>,
        by_comp: BTreeMap<CompTypeId, Block<Pages<EdgeId, AdjEntry>>>,
    }
    ```
  - 当单桶边数超过阈值（如 > 4096 条，即 > 64 页）时，`Pages` 可进一步做成两级分块页表（叶页 64 条，目录页 64 项），保证超级节点单次加边只重写 $O(\log_{64} deg(v))$ 个小块。
- **兼容性边界**：
  - 该结构改动涉及 `Scope` 持久化布局与摘要，实施前须确认：**方案 A**（推荐）递增存储配置键并保留离线迁移（与 `backends/migration.rs` 同规范），或 **方案 B** 仅在无存量需迁移数据时随测试统一更新格式版本并让旧库返回 `VersionConflict`。

---

### 4.2 阶段二（P1-a）：`Snapshot` 零拷贝与 `View` 请求级缓存（修复 D6）

在引入独立句柄图之前，先消除热路径中最大的实体克隆与重复鉴权开销：

1. **`Snapshot` 增量零拷贝接口（向后兼容）**
   - 在 `trait Snapshot` 上追加默认方法（不破坏冻结接口签名）：
     ```rust
     fn read_node_arc(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Arc<Node>>, KernelError> {
         Ok(self.read_node(scope, id)?.map(Arc::new))
     }
     fn read_edge_arc(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Arc<Edge>>, KernelError> {
         Ok(self.read_edge(scope, id)?.map(Arc::new))
     }
     ```
   - 若将 HAMT 叶子中的 `Node` / `Edge` 存储为 `Arc<Node>` / `Arc<Edge>`（或在读缓存返回 `Arc`），热读可实现零深拷贝（序列化格式不变，因 `serde` 支持 `Arc<T>` 透传）。
2. **`Runtime::View` 请求级只读缓存**
   - `View` 的生命周期严格绑定单次只读查询或单个事务步骤（`working` 不变期间）。在 `View` 内部引入 `RefCell<ViewCache>`：
     - `nodes`: `HashMap<EntityRef, Option<Arc<Node>>>`（已合并 `working` 覆盖）
     - `edges`: `HashMap<EntityRef, Option<Arc<LinkedEdge>>>`
     - `node_allowed`: `HashMap<EntityRef, bool>`
     - `edge_allowed`: `HashMap<EntityRef, bool>`
   - **收益**：
     - `View::adjacent` 校验起点 `node` 后写入 `node_allowed`，后续每条候选边不再重查起点；
     - 同一边在 `adjacent()`、`edge_guard`（多字段 `get_field`）、`node_filter`、以及多跳 BFS 公共邻居访问中，仅从 `Snapshot` 读取和鉴权 **1 次**。
   - **安全与一致性**：
     - `ViewCache` 绝不跨请求、不跨 `AuthorityToken`、不跨 `working` 修改复用（在 `TransactionPipeline` 中每次变更 `working` 后本身就会重新构造 `View`）。
3. **邻接摘要安全快筛**
   - 在 `View::adjacent` 中，当同时满足以下条件时，对候选 `AdjEntry` 可跳过 `read_edge` 本体读取（直接用 `AdjEntry` 构造 `EdgeSummary`）：
     1. 当前作用域 `grant.allowed_tags.is_none()`；
     2. `self.inner.working` 不包含该边；
     3. 过滤器 `filter.primary_comp` 满足 `< 128`（或本身走的就是 `primary_comp` 索引桶），且 `entry.comp_bitset` 扣掉 `hidden_comps` 后非空且满足 `matches_mask`（注意：需确保边上不存在因 `CompTypeId >= 128` 而未反映在 `comp_bitset` 的组件影响“全隐藏判定”，即若存在 `>= 128` 的边组件或隐藏位可能覆盖全部低位组件时，保守回落到读边本体）；
     4. **仍必须校验对端节点 `peer` 存在且 `node_allowed` 为 `true`**（守住“隐藏节点不可作中转”铁律）。

---

### 4.3 阶段三（P1-b，门控可选）：修订级内存热句柄图

> **准入门槛（Gate）**：仅在完成 P0 与 P1-a 后，若多跳遍历基准显示“热缓存下 HAMT 查表（含 SHA-256）”在总耗时中的占比仍 **> 25%**，再启动本阶段；否则不引入额外状态复杂性。

如果触发门控，设计约束如下：

- **封装位置**：完全封装在 `meanwhile-store` 内部，不暴露给 `meanwhile-compute`。
- **数据结构**：
  - 按 `Scope` 维护未裁剪的基线热图索引，采用稳定整数槽位 `SlotId(u32)`（满足 `#![forbid(unsafe_code)]` 且无 `Arc` 环引用）：
    ```rust
    struct HotScopeGraph {
        rev: Revision,
        scope_hash: Hash32,
        node_ids: HashMap<NodeId, u32>,
        nodes: Vec<Arc<Node>>,
        out_adj: Vec<Arc<[HotAdjEntry]>>, // 仍按 EdgeId 有序，保证确定性
        in_adj: Vec<Arc<[HotAdjEntry]>>,
    }
    ```
  - **跨修订增量更新（禁止每回合全量重建）**：在 `commit` 发布新修订时，基于父修订的 `HotScopeGraph` 仅对本次 `ScopedChangeSet` 修改的节点/边做增量补丁更新（`Arc::make_mut` 或分块槽位数组），未改动的邻接切片零拷贝共享。
  - **版本隔离与内存上界**：按 `(ScopeId, scope_root_hash)` 索引并限制同时驻留的修订数量（默认仅保留各活跃分支 `HEAD`），历史冷修订不强行建热图。

---

### 4.4 阶段四（P2，长期持久化格式升级）：`NodeSlot` + `u32` 持久化基数数组

当单 Scope 规模进入十万～百万节点、多跳冷/温读仍受限于 3 棵 `String` HAMT 时，按此蓝图升级持久化格式（仍保持 CAS + CoW + 多后端 KV 统一）：

#### 4.4.1 `NodeSlot`：节点与自身邻接表合一（消除 ① 步二次查表）

将当前分散在 3 棵树的 `nodes`、`adj_out`、`adj_in` 收敛到单一节点树下，槽位仅保存极轻量的块引用外框：

```rust
#[derive(Clone, Serialize, Deserialize)]
struct NodeSlot {
    props: Block<Node>,        // 节点组件与属性
    adj_out: Block<NodeAdj>,   // 出边邻接（含 all + edge_index 分桶）
    adj_in: Block<NodeAdj>,    // 入边邻接
}
```

- **读**：定位节点即直接持有出/入边邻接块引用（热读直接解 `Arc`，冷读直接凭 `Hash32` 读块），零额外全局查表。
- **写**：改节点属性只重写 `props` 块，邻接块零拷贝复用；改边只重写受影响的 `adj` 块，`props` 块零拷贝复用。

#### 4.4.2 Scope 内 `u32` 整数槽位 + 64 路持久化基数数组（压缩 ② 步间接寻址）

```text
Scope (format v3)
├── next_node_slot: u32
├── next_edge_slot: u32
├── node_id_to_slot: Hamt<NodeId, u32>        # 仅入口查询使用
├── edge_id_to_slot: Hamt<EdgeId, u32>        # 仅按 EdgeId 点查使用
├── node_slots:      RadixArray64<NodeSlot>   # 按 NodeSlotId(u32) 64路分片数组
├── edge_slots:      RadixArray64<Edge>       # 按 EdgeSlotId(u32) 64路分片数组
├── indexes / inbox / delivered
```

- `AdjEntry` 存储紧凑整数槽位：
  ```rust
  struct CompactAdjEntry {
      edge_id: EdgeId,     // 保留有序遍历键与对外协议兼容（或按槽位回查）
      edge_slot: u32,
      peer_slot: u32,
      generation: Generation,
      comp_bitset: CompBitset,
  }
  ```
- **遍历路径对比**：
  - 现状：每跳算 `NodeId` 的 SHA-256 → 走 `adj_out` HAMT → 算 `EdgeId` 的 SHA-256 → 走 `edges` HAMT → 算 `peer` 的 SHA-256 → 走 `nodes` HAMT。
  - P2：入口查一次 `node_id_to_slot` → 之后每跳直接用 `peer_slot` / `edge_slot` 做 2–3 次位运算下标索引（`262,144` 节点仅 3 层，`16,777,216` 节点仅 4 层），**零哈希、零字符串比较、完全兼容 CAS + CoW + 分支共享**。
- **删除与复用策略**：删除节点/边时在 `RadixArray64` 中置空槽位并移除 `*_id_to_slot` 映射，**不复用旧槽位号**（单调递增 `u32` 可支撑 42 亿次创建，彻底杜绝跨修订 ABA 错指问题）。
- **离线迁移**：递增 `CONFIG` 格式标识（如 `config/3`），在 [backends/migration.rs](../../native/v2/crates/store/src/backends/migration.rs) 提供确定性离线副本重建工具（按历史修订拓扑顺序分配确定性槽位号，校验全量历史读结果比特级一致）。

---

## 5. 可拆分实施的工作包清单（WP）

以下任务卡按依赖顺序排列，每个工作包均可独立提交、独立验收：

### `ADJ-01`：建立多跳图遍历基准套件（优先落地）
- **目标**：补齐图遍历性能基线，替代仅测 2 节点点读的 [bench_world_store.rs](../../native/v2/crates/store/examples/bench_world_store.rs)。
- **覆盖场景**（同时跑 `Memory` / `SQLite` / `BlobDB`）：
  1. **冷读局部性**：1 万节点 / 5 万边 Scope 重开后，查单个 5 度节点的 1 跳和 2 跳邻居，统计耗时与读取块数 / `read_bytes`。
  2. **热读多跳 BFS / ShortestPath / Propagate**：3–4 跳遍历（分别测试带 `edge_guard` 读多字段、带 `allowed_tags`、不带 `allowed_tags`）。
  3. **未索引边退化场景**：Scope 内混入 1 条未标记 `edge_index: true` 的边，执行通用 2 跳遍历。
  4. **超级节点场景**：1 个 2 万边超级节点 + 若干普通节点，测普通节点邻接读取、超级节点单边写入放大、超级节点按组件桶查询。
- **验收**：基准程序可重复输出 JSON 指标（P50/P95 延迟、读取块数、字节数、峰值 RSS）。

### `ADJ-02`：修复 `ColdSnapshot` 局部读取与缓存路径（P0-b）
- **改动范围**：`native/v2/crates/store/src/graph.rs`、`backends/snapshot.rs`、`backends/mod.rs`、`blocks.rs`。
- **任务**：
  1. `ColdSnapshot` 的 `scan_adj` / `read_ordered_entries` / `read_search_postings` / `read_inbox` 全部改为按需单路径 `Loader` 读取，删除 `ColdSnapshot::scope()` 全 Scope 解析。
  2. 实现内存 `BlockCache` 先查、未命中再开 DB 事务的读路径。
  3. 用纯 `std` 双代有界淘汰替换 `cache.len() > 4096` 整表清空。
  4. （可选并入或拆出 `ADJ-02b`）将写入路径 `resolve_changes` 改为按补丁涉及的实体/索引局部加载。
- **验收**：
  - 新增单测统计冷读 `scan_adj` 实际访问底层 KV 的块数量，断言加载块数仅与路径深度成正比、与 Scope 总节点数无关（例如 100 节点与 5,000 节点 Scope 下冷读 1 个 3 度节点的 KV 读次数保持 $O(\log_{64} N)$ 级别）。
  - 跑通 `meanwhile-store` 全量契约测试（含 `sqlite`、`blobdb` features）。

### `ADJ-03`：全边基础双向邻接与邻接页块隔离（P0-c）
- **改动范围**：`native/v2/crates/store/src/graph.rs`、`pages.rs`、`backends/snapshot.rs`、`backends/migration.rs`（若涉及格式升级）。
- **任务**：
  1. 所有边写入 `all` 双向基础邻接桶，`edge_index: true` 组件维持分桶；彻底删除 `unindexed_edges` 与 `self.edges.leaves()` 全边扫描逻辑。
  2. 将 `NodeAdj` 及分桶 `Pages` 包装成独立 `Block`，防止超级节点页目录内联污染 HAMT 叶子。
  3. 明确存储格式版本处理：旧格式存档必须 Fail-Closed 或经明确迁移测试，不允许静默错读。
- **验收**：
  - 混入未索引边后，通用遍历（`comp == None`）与非索引 `primary_comp` 遍历不再扫描全边表，基准延迟出现数量级下降。
  - 超级节点所在 HAMT 叶子中其他普通节点改边，不触发超级节点页目录重写（通过 `block_count` / 写入字节单测验证）。
  - 跑通 `meanwhile-store` 与 `meanwhile-runtime` 全部测试（含 `component_ids`、自环去重、并行边、跨后端重开）。

### `ADJ-04`：`Snapshot` 零拷贝与 `View` 请求级缓存（P1-a）
- **改动范围**：`native/v2/crates/store/src/lib.rs`、`graph.rs`、`blocks.rs`、`native/v2/crates/runtime/src/view.rs`、`view/adjacency.rs`。
- **任务**：
  1. `Snapshot` 追加带默认实现的 `read_node_arc` / `read_edge_arc`（不改动现有冻结签名）。
  2. `Runtime::View` 内增加请求级 `RefCell<ViewCache>`，缓存实体与 `node_allowed`/`edge_allowed` 判定；`adjacent` 复用已验证起点。
  3. 在满足严格安全前提时启用 `AdjEntry` 摘要免读边本体快筛（仍必须校验对端节点可见性）。
- **验收**：
  - `meanwhile-runtime` 安全测试与 `proptest`（随机扰动无权节点/边，`RedactingView` 比特级观察不可区分性）100% 通过。
  - `ADJ-01` 多跳基准对比：记录 P0 → P1-a 的延迟、CPU 热点与分配次数改善，**作为决定是否启动 `ADJ-05` 的依据**。

### `ADJ-05`（门控可选）：修订级 `SlotId(u32)` 内存热拓扑缓存（P1-b）
- **触发条件**：仅当 `ADJ-04` 压测报告确认热遍历中 HAMT 查找占比 > 25% 时立项。
- **约束**：纯 `meanwhile-store` 内部实现；`u32` 槽位索引；仅存未裁剪基线；随 `commit` 增量维护；严格保持对外 `EdgeId` 有序性。

### `ADJ-06`（长期格式演进）：`NodeSlot` + `u32` 持久化基数数组（P2）
- **触发条件**：单 Scope 规模达到十万级节点以上且冷/温多跳遍历受限于 3 棵 `String` HAMT 时立项。
- **交付物**：`config/3` 持久化格式、`RadixArray64` CAS 结构、`NodeSlot`、`backends/migration.rs` 离线迁移重建与跨版本比特级一致校验测试。

---

## 6. 统一验证命令

每个工作包完成后，至少运行以下命令并核对真实输出（在仓库根目录执行）：

```sh
# 1. 核心存储契约（含 Memory / SQLite / BlobDB）
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-store --all-features

# 2. 图算子与确定性预算测试
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-compute

# 3. 运行时切片、组件 ID 溢出与防侧信道安全测试
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-runtime

# 4. 全 Rust 工作区回归（确保零警告、零 unsafe 违规）
cargo test --locked --manifest-path native/v2/Cargo.toml --workspace
```

如后续工作包触发协议或蓝图常量变更，额外运行：

```sh
python3 tools/codegen.py --check
```
