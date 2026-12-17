# Meanwhile v2 目标架构设计与重构路线图（Blueprint 蓝图内核版）

> **设计定位**：全栈重构、全新理想架构优先（允许清理历史存档与协议包袱）。
> **双域北极星**：用**同一套零领域硬编码的 Rust 蓝图内核（`meanwhile.blueprint/2` → 内部 `CompiledPlan`）**，不改引擎一行代码，通过编译装配不同的领域蓝图包，同时原生支撑：
> 1. **多主体互动叙事 / RPG**（普通故事、正交多时钟演化、多主体隔离认知无缝融合）；
> 2. **团队知识管理 / 跨团队协作**（版本化决策、生效区间与乱序观测、授权影响面追踪、复验凭据与人工/AI 协作屏障，覆盖 [TEAM_KNOWLEDGE.md](../../engine/TEAM_KNOWLEDGE.md) 与 [API_COLLABORATION_DOMAIN.md](../../engine/API_COLLABORATION_DOMAIN.md) 的 C-01~C-06）。
>
> **命名约定**：
> - **对外（作者编写、工坊分发、存档锁定）**：统一称为 **`Blueprint`（蓝图，`meanwhile.blueprint/2`）**，由 6 族声明式原语组成；
> - **对内（Rust 编译器降级产物，外部不可见）**：称为 **`Plan` / `Bytecode`（`CompiledPlan`）**。
>
> **跨语言分工**：
> - **Rust 核心层（`native/`，100% 独立、零 Python 依赖）**：**纯 ECS 基础模型（`meanwhile-model`）+ 蓝图规范（`meanwhile-blueprint`）+ 唯一编译器（`meanwhile-compiler`）+ 纯蓝图执行运行时（`meanwhile-runtime`）+ 版本化 CAS 存储（`meanwhile-store`）**——零 Python 回调、零领域硬编码、全程释放 GIL，可脱离 Python 独立编译、执行与全链路测试；
> - **Python 宿主层（`meanwhile/`，极薄外壳）**：**可选 Authoring SDK（语法糖前端）+ 统一应用服务与 HTTP/CLI + 外部系统适配器 + AI 编排与自然语言渲染**（不再承载任何类型系统、校验器、图计算或领域逻辑）；
> - **四语言契约（SSOT + Codegen）**：协议、Blueprint Schema、ErrorCode 与 OpenAPI 唯一定义，自动生成 TypeScript SDK 与 Go 协议表。

---

## 1. 核心架构原则（不可违反的硬约束）

1. **世界逻辑全蓝图化，世界外围全宿主化**：
   - 所有世界内状态、类型、动作、时间、传播、规则、反应、投影、唤醒与视图数据全部表达为统一的、非图灵完备的 **`meanwhile.blueprint/2`**，由 Rust 编译为内部 **`CompiledPlan`**；
   - 外部 IO（Git/AST/CI/消息渠道）、AI 推理与向量检索、人类历法/时区/自然语言排版/UI、多租户认证与运维配额**绝不进入蓝图**，严格留在宿主层。
2. **Rust 零回调、零领域硬编码**：Rust 内核永不调用 `py.import()`、永不持 GIL 读写 `PyDict`、永不出现任何具体业务名词或中文业务报错；所有跨界交互均为单向纯数据批调用或无锁挂起/续算（`Suspended / NeedsOverlay`）。
3. **单一编译器、单一校验权威**：`meanwhile-compiler` 下沉至 Rust，所有本地包、存档锁定包与工坊包经同一套内存安全、有预算的编译器校验并生成原生 `CompiledPlan`（带 `source_span` Source Map），彻底消灭 Python/Rust 双端校验漂移。
4. **严格单向依赖（DAG）与换包检验**：
   - Rust 用 Cargo workspace 物理锁死单向依赖，Python 用 `import-linter` 在 CI 强制门禁，零循环依赖、零跨层私有符号（`_`）访问；
   - 卸载全部 RPG 蓝图包、仅装配知识管理蓝图包，内核无需任何修改即可运行 C-01~C-06 全部场景。
5. **非图灵完备 + 克制逃生舱**：蓝图严禁任意递归与无界循环，全部迭代/传播/检索均受显式预算约束；极少数通用纯计算热点经跨两域验证后以受控 `Pure Builtins` 接入，工坊不可自定义原生代码。

---

## 2. 目标分层全景图与目录结构

```mermaid
flowchart TB
    subgraph L4["Layer 4 · 宿主与交付界面 (Host & Interfaces)"]
        WEB["web/ (React/TS Studio & Admin)<br/>OpenAPI 生成 typed SDK + 主题缓存"]
        GOCLI["client/ (Go Agent CLI)<br/>保留 internal/workspace+operations + internal/gen"]
        PYCLI["meanwhile/cli/ (薄 CLI, ~250 LOC)"]
        HTTP["meanwhile/server/ (统一 FastAPI)<br/>合并 story_server + admin · 路由内联 @policy"]
        APPS["meanwhile/apps/ (应用编排 · 无核心世界计算)<br/>core(Workspace/Library/Studio/Orchestration)<br/>story(Turn 包装/Guidance/Rendering) · collab(外部摄入/审批)"]
        ADAPT["外部宿主适配器<br/>InferencePort(AI/预算) · Git/CI/Log Overlay 采集 · QuotaPort"]
    end

    subgraph L3["Layer 3 · 领域蓝图包与编写前端 (Authoring)"]
        SDK["meanwhile/sdk/ (~400 LOC 极薄 Python DSL + YAML 模板)<br/>仅产出标准 Blueprint AST，不含校验与执行逻辑"]
        PACKS["声明式领域蓝图包（全部采用 meanwhile.blueprint/2）<br/>基础: time_stepped · time_wall · cognition · activities<br/>RPG: spatial · inventory · speech · clothing · physiology · intimacy · building · narrative<br/>KM: git · api · release · check · collab"]
    end

    subgraph L2["Layer 2 · 单一事实源契约 (meanwhile/contracts)"]
        SSOT["Blueprint Schema · ErrorCode · Package/Release 规范 · OpenAPI / Go / TS Codegen"]
    end

    subgraph L1["Layer 1 · Rust 蓝图规范与统一编译器 (native/blueprint + compiler)"]
        COMP["meanwhile-blueprint + meanwhile-compiler (100% Rust 权威)<br/>DAG 环检 · target/ephemeral/权限/预算静态验证<br/>Source Map · 降级为 CompiledPlan + PlanCache"]
    end

    subgraph L0["Layer 0 · Rust 纯蓝图内核与存储底座 (native/, 零 Python 依赖)"]
        RT["meanwhile-runtime (统一执行引擎)<br/>TransactionPipeline · QueryEngine · CompositeGraphView<br/>RedactingView(先裁剪) · SteppedLoop · Barrier / NeedsOverlay 挂起"]
        STORE["meanwhile-store (CAS/时间线/回执/归档/SQLite+BlobDB)"]
        COMPUTE["meanwhile-compute (trait GraphOperator · CompTypeId 位图过滤)"]
        VM["meanwhile-vm (寄存器 VM · 40位 Decimal · 精确有理数 · 竞争抽签)"]
        INDEX["meanwhile-index (通用 OrderedIndex · 分页索引 · 批量曲线求值)"]
        MODEL["meanwhile-model + meanwhile-codec<br/>固定 Node/Edge · EntityRef · Value · CompTypeId · ErrorCode · MWBL"]
    end

    WEB -->|"HTTP (生成 SDK)"| HTTP
    GOCLI -->|"HTTP (生成契约)"| HTTP
    HTTP --> APPS
    PYCLI --> APPS
    APPS --> ADAPT
    SDK --> PACKS
    PACKS -->|"Blueprint AST"| COMP
    SDK --> SSOT
    APPS --> SSOT
    APPS -->|"单向纯数据批调用 (PyO3, 零回调, 释放 GIL)"| COMP
    APPS -->|"apply / query / resume / commit"| RT
    COMP -->|"CompiledPlan (内存原生)"| RT
    COMP --> MODEL
    RT --> STORE
    RT --> COMPUTE
    RT --> VM
    RT --> INDEX
    STORE --> MODEL
    COMPUTE --> MODEL
    COMPUTE --> VM
    VM --> MODEL
    INDEX --> MODEL
```

### 目标仓库目录布局（Rust Workspace 物理分层 DAG）

```text
native/                        # Rust 核心层（100% 独立、零 Python 依赖、生产零 #[cfg(test)] 钩子）
├── codec/                     #   [L0] meanwhile-codec: MWBL 二进制块编解码，零 unsafe
├── model/                     #   [L0] meanwhile-model: 固定 Node/Edge、EntityRef、Value、CompTypeId、ErrorCode、SourceSpan
├── blueprint/                 #   [L1] meanwhile-blueprint: meanwhile.blueprint/2 AST、6 族蓝图定义、CompiledPlan 结构
├── compiler/                  #   [L1] meanwhile-compiler: DAG 环检、target/ephemeral/权限/预算校验、字节码降级、PlanCache
├── store/                     #   [L2] meanwhile-store: CAS/时间线/回执/冷热归档（Memory/SQLite/BlobDB）
├── vm/                        #   [L2] meanwhile-vm: 寄存器标量 VM、40位 Decimal、精确有理数、竞争抽签
├── index/                     #   [L2] meanwhile-index: 通用 OrderedIndex、分页索引、批量曲线求值
├── compute/                   #   [L2] meanwhile-compute: trait GraphView + trait GraphOperator + OperatorRegistry（5 算子）
├── runtime/                   #   [L3] meanwhile-runtime: CompositeGraphView + EphemeralOverlay + RedactingView + Pipeline + QueryEngine
├── py/                        #   [L4] meanwhile-py: 极薄 PyO3 绑定（仅 6 个纯数据入口：compile/open/apply/query/resume/manage）
└── experiments/               #   原 4,073 LOC #[cfg(test)] bitmap/witness 试验代码迁出至此

packs/                         # Layer 3: 所有领域蓝图包（统一 meanwhile.blueprint/2，全部通过换包检验）
├── std/                       #   time_stepped · time_wall · cognition · activities
├── rpg/                       #   spatial · inventory · speech · clothing · physiology · intimacy · building · narrative
└── km/                        #   git · api · release · check · collab

meanwhile/                     # Layer 2 & 4: 正式可安装 Python 包（全 __init__.py，零 sys.path hack）
├── contracts/                 #   SSOT 协议模型、ErrorCode、packaging(package/release/attest)、Schema 导出
├── sdk/                       #   极薄 Python Authoring SDK (~400 LOC，仅构建 Blueprint AST，调 Rust 编译)
├── apps/                      #   强类型应用编排层（无 FastAPI、无 argparse、无世界规则计算）
│   ├── core/                  #     WorkspaceService, LibraryService, StudioService, OrchestrationService
│   ├── story/                 #     PlayService(Turn 包装/渲染), AuthorService, CastingService, GuidanceService
│   └── collab/                #     ChangeService, ReviewService, ImpactQueryService, ExternalOverlayAdapters
├── server/                    #   统一 FastAPI 服务（合并原 story_server + admin 后端）
│   ├── app.py                 #     应用装配、全局 ErrorCode 映射、SSE 主题总线
│   ├── policy.py              #     路由内联 @policy(scope, feature, change_topic) + 启动全覆盖审计
│   ├── accounts/              #     账号、令牌、确认、磁盘配额
│   ├── scheduler.py           #     并发计算池与 CancelScope
│   ├── routers/               #     auth, workspaces(saves), play, author, collab, studio, library, workshop, maintenance, export
│   └── testing.py             #     无 unittest/mock 的干净 EphemeralServer 测试夹具
└── cli/                       #   薄离线 CLI（原 1392L story.py 瘦身至 ~250L）

web/                           # 原 admin/frontend（生成 SDK + 主题缓存 + 拆解五大巨型组件）
client/                        # Go CLI（保留 internal/{workspace,operations,telemetry} + 新增 internal/gen）
workshop/ & registry/          # 共享 meanwhile.contracts.packaging + 直接复用 Rust meanwhile-compiler 验包
evaluation/                    # 保持纯 stdlib 独立，通过 server/testing.py + client 子进程集成
tests/                         # 统一集中测试目录（blueprint_vectors, kernel_rust, packs, integration, contract, e2e）
```

---

## 3. 核心设计深潜一：统一通用模型（`GraphRoot v2`）与 `meanwhile.blueprint/2`

### 3.1 `GraphRoot v2` 通用状态模型与纯 ECS 图类型系统（完全归属 Rust 层）

内核不感知任何业务名词（无 `clocks`、`characters`、`narration`、`episodes`、`activities`），每个时间线节点仅由以下 4 项组成（底层在 `meanwhile-store` 按 `scope_id` 分片做 CAS 写时复制，按需局部读）：

```yaml
format: meanwhile.graph/2

# 1. 元信息与因果版本（内核仅感知单调 revision 与事务内 seq）
meta:
  revision: 42
  locked_packs:                      # 建档锁定的蓝图包（含 content-addressed pack_digest）
    - { id: "std.time_stepped/1", digest: "sha256:..." }

# 2. 跨作用域声明式桥接（双端授权通道）
bridges:
  - id: "bridge_1"
    from_scope: "world:dream"        # 或 "org:product"
    to_scope: "world:main"           # 或 "team:frontend"
    channel: "signal.alarm"          # 或 "collab.decision_change"
    policy: { ... }

# 3. 统一作用域（全系统唯一的状态容器与权限边界）
scopes:
  "<namespace>:<id>":                # 如 world:main / actor:anna@1 / org:mall / team:frontend / env:staging
    generation: 1
    execution_mode: "passive"        # passive（被动记录）| reactive（确定性蓝图程序）| agentic（AI 或人工审批屏障）
    authority: { ... }               # 读/写/投影授权策略（C-02 先裁剪再求值）
    graph:                           # 纯 ECS 有向多重图：固定 Node/Edge 容器 + 类型化 Component（无 kind/type/activities 分表）
      nodes:
        n1:
          generation: 1
          components:                # 人物、物品、场景、时钟、活动、Git 提交、决策皆为挂载不同组件的普通 Node
            "<pack>.<Comp>": { ... }
      edges:
        e1:
          src: "n1"
          dst: "n2"
          generation: 1
          components:                # 关系本身与边属性皆为组件（如 git.Parent{order:1}, api.Reads{}, api.Unit, spatial.Door）
            "<pack>.<EdgeComp>": { ... }
    inbox:                           # 授权投递收件箱 + 因果水位（支持重放去重 C-06）
      watermark: { revision: 42, seq: 5 }
      pending: [...]
    subscriptions:                   # 显式 WakeTrigger（仅允许引用本域可知对象/索引事件）
      - { id: "sub_1", on: { ... }, urgency: "ready | must_complete" }
    programs: [...]                  # execution_mode=reactive 时运行的蓝图规则/演化程序引用
    facets:                          # 领域包按蓝图 Schema 声明的作用域扩展槽
      "cognition.memory": { ... }    #   [RPG/AI 可选] 分页根、遗忘策略
      "collab.ledger": { ... }       #   [KM 可选] receipts / obligations / coverage 摘要

# 4. 引擎特权隔离域（物理隔离，永不进入任何普通作用域或外部投影）
audit:
  provenance: { ... }                # grounded_in 硬溯源表
  contributions: { ... }             # 同源贡献归约与幂等账本（C-06）
  barriers: { ... }                  # 挂起中的 Must-Complete 屏障、SteppedLoop 续算点与依赖锥
  privileged_facets:                 # 领域包声明的特权映射（如 cognition 的 EpistemicBindingTable）
    "cognition.bindings": { ... }
```

#### 纯 ECS 图类型系统（100% 在 Rust `meanwhile-model` / `meanwhile-blueprint` / `meanwhile-compiler` 实现）

内核中只有两种**结构固定、不可继承**的图容器，全系统唯一可扩展的类型系统就是 **`Component`**：

```rust
pub struct Node {
    pub id: NodeId,
    pub generation: u64,
    pub components: BTreeMap<CompTypeId, Value>,
}

pub struct Edge {
    pub id: EdgeId,                               // 独立身份，原生支持同端点平行边
    pub src: NodeId,
    pub dst: NodeId,
    pub generation: u64,
    pub components: BTreeMap<CompTypeId, Value>,  // 至少挂载 1 个组件（禁止无语义裸边）
}
```

- **彻底消除冗余分类**：砍掉 `Node.kind`（消除会说话的剑/移动车厢的分类冲突）、砍掉 `Node.capabilities` 冗余列表（`Capability` 统一为基于组件的衍生 Trait 谓词或零字段标记组件）、砍掉 `Edge.type`（关系与边属性均统一为组件，天然支持单边叠加 `api.Reads + api.Unit + api.OnMissing + api.OnNull`）、砍掉 `Scope.activities` 分表（持续活动即挂了 `activity.State` 的普通 `Node`）。
- **`Component` 四条静态约束**：
  1. `target: node | edge | any`（如 `spatial.Position` 限 `node`、`git.Parent` 限 `edge`、`api.Unit` 与 `time.EffectiveInterval` 为 `any`）；
  2. `ephemeral: false | true`（临时组件仅允许出现在只读 `EphemeralOverlay`，编译期与运行期双层禁止写入）；
  3. **唯一性与完整性**：同一 `Node`/`Edge` 上同一 `CompTypeId` 至多 1 份，初挂必给全字段（多次回执/部署建新实体，不覆盖历史）；
  4. **前置依赖与索引**：支持声明同主体 `requires: [...]` 与 `OrderedIndex`；`meanwhile-compute` 按 `CompTypeId` 维护紧凑位图/索引，边过滤保持 $O(1)$。

### 3.2 `meanwhile.blueprint/2` 六族正交声明原语（替代旧版 5 套碎片协议）

将现状分散的 `story.rules/2`、`story.graph/1`、`v8-draft`、`transforms`、`view_ir` 统一收敛为 **6 族封闭、非图灵完备的蓝图声明原语**（由 Rust `meanwhile-compiler` 编译为内部 `CompiledPlan` 字节码）：

| 蓝图原语族 | 核心原语 | Rust 执行组件 |
|---|---|---|
| **1. Schema（结构）** | `component(target=node\|edge\|any, ephemeral=bool)` / `capability`(衍生 Trait 谓词) / `scope_facet` / `index` / `extension_point` / `occurrence` | `meanwhile-blueprint` + `meanwhile-compiler` + `meanwhile-store` + `meanwhile-index` |
| **2. Expr（纯表达式）** | 整数 / 40 位 Decimal / 精确有理数 / 区间比较 / 短路逻辑 / 白名单 `Pure Builtins`（带指令预算） | `meanwhile-vm` |
| **3. Query（图与索引查询）** | `index_min` / `index_range` / `graph_op(neighbors/aggregate/shortest_path/propagate/traverse)` / `expand_overlay`（显式三态：`complete / incomplete / empty`） | `meanwhile-compute` + `meanwhile-index` |
| **4. Action（状态变换）** | `guard` / `claim` / `transfer`(守恒) / `patch`(Node/Edge/Comp 增删改) / `emit` / **`step_loop` + `yield_boundary`**（有界 `max_steps`） | `meanwhile-runtime` |
| **5. Reaction（因果路由与唤醒）** | `on <Occurrence>` / `for_each`(有界) / `reduce_hooks` / `deliver`(先裁剪后投递) / `bridge` / `barrier(ready \| must_complete)` | `meanwhile-runtime` |
| **6. View（只读数据投影）** | 只读结构化投影（`TurnView` 块、Studio 面板、影响面与覆盖率摘要数据） | `meanwhile-runtime`（自然语言与 UI 渲染留给宿主） |

**4 条绝不进入蓝图的宿主红线**：
1. 外部系统 IO 与事实采集（读 Git、解析源码 AST、拉 CI/K8s/开关日志构造 `EphemeralOverlay`、发外部通知）；
2. AI 推理、局部现象裁决、语义向量检索（经 `InferencePort` 接入，`Barrier` 冻结输入切片）；
3. 复杂人类历法 / IANA 时区 / 自然语言排版 / UI 渲染（蓝图只存整数刻/UTC 毫秒和结构化数据）；
4. 多租户认证、令牌、磁盘/模型配额、工坊信任链与 HTTP/CLI 协议。

### 3.3 领域蓝图实现范例：时间包（`std.time_stepped/1` 与 `std.time_wall/1`）

- **`std.time_stepped/1`（服务 RPG / 正交多时钟演化）**：
  - 定义 `SteppedClock { now, unit }` 与 `DueAt { clock, at, kind, active }` 组件，声明有序索引 `stepped_due(clock, at, node_id)` 与扩展点 `BreakpointSource`；
  - `Advance(clock, delta)` 使用内核通用原语 `step_loop(max_steps=256)`：每子步调用 `index_min(stepped_due)` 与 `reduce_hooks(BreakpointSource, min_non_null)` 取最早断点 `step_to` → 更新 `now` → `emit(IntervalElapsed)` 与（命中时）`emit(PointReached)` → `yield_boundary` 跑完本子步的全部 Reaction/Projection/Barrier（遇 `Must-Complete` 立即冻结续算点无锁挂起）；
  - `std.physiology/1` 监听 `IntervalElapsed` 做区间衰减；`std.activities/1` 监听 `PointReached` 触发检查点并按需挂起 `barrier`；正交双时钟（如 `chime`）只需在不同作用域建两个 `SteppedClock` 节点 + 一条 `Bridge`，内核零特判。
- **`std.time_wall/1`（服务团队知识管理 / API 协作，无需装 `time_stepped`）**：
  - 定义 `EffectiveInterval { start, end }`、`ObservedAt { at }`、`WallDueAt { at, active }` 组件与 `wall_due` 索引；
  - 导出纯谓词 `is_effective(target, query_at)` 供知识管理查询与冲突检测（自然支持 S-04 双时间并存与 S-05 冲突并列），宿主定时发送 `WallTick(now)` 扫描到期排期。

### 3.4 统一双入口执行管线与 `EphemeralOverlay` 接入机制

#### A. 写入管线 `TransactionPipeline.apply` 与只读入口 `QueryEngine.execute`

```mermaid
sequenceDiagram
    participant Host as Python Host (App / Adapter / AI)
    participant RT as Rust meanwhile-runtime
    participant Store as Rust meanwhile-store / compute / vm / index

    Host->>RT: 1. apply(save, branch, expected_ver, CommandBatch, optional_overlay)
    RT->>Store: 打开只读 Snapshot + 核验版本与幂等回执（不持写锁）

    rect rgb(245, 250, 255)
        Note over RT,Store: 全程在 Rust 释放 GIL 执行 CompiledPlan（零 Python 回调）
        RT->>RT: Phase 1 · 权限核验、重放去重、SteppedLoop 展开子步
        RT->>Store: Phase 2 · Action 结算 + VM 批量执行 Rules/Evolution/Reactive Plan
        RT->>Store: Phase 3 · 发生点瞬时拓扑 compute 传播/遍历 → RedactingView 先裁剪 → inbox 投递 + grounded_in
        RT->>RT: Phase 4 · 评估 WakeTrigger 与依赖锥 → Deferred / Ready / Must-Complete
    end

    alt 命中 Must-Complete 屏障（AI 决策 / 人工审批 / 玩家决定）或 NeedsOverlay（按需拉取外部临时子图）
        RT-->>Host: 返回 Suspended(continuation, frozen_slices / overlay_request)（零数据库锁！）
        Note over Host: 执行 AI 推理 / 人工确认 / 采集外部凭据构造只读 EphemeralOverlay
        Host->>RT: resume(continuation, verified_reply / overlay_chunk)
    else 全部就绪
        RT->>Store: Phase 5 · 更新 OrderedIndex + 批量算分 + 单事务原子提交 ScopedChangeSet & Receipt
        RT-->>Host: 返回 CommitReceipt(new_version, view_data, deliveries)
    end
```

#### B. `EphemeralOverlay` 在 Rust 执行器中的无回调接入架构

1. **类型与来源双隔离（绝不污染持久存储）**：
   - 蓝图 Schema 中临时组件显式标注 `ephemeral: true`（如 `check.PageRun`、`check.Exchange`、`check.Invocation`、`check.FlagEvaluation`）；
   - Rust 执行器内所有实体引用携带来源标签 `EntityRef::{Persistent { scope, id }, Ephemeral { overlay, id }}`；
   - `meanwhile-compiler` 在编译期拒绝 Action 对 `ephemeral: true` 写补丁，`meanwhile-runtime` 在运行期再次拒绝向 `EntityRef::Ephemeral` 写入；Overlay 存活在单次执行的内存 Arena 中，结束即释放，永不进入 `ScopedChangeSet`。
2. **统一只读图接口 `trait GraphView` + 三层叠加 + 双向锚点索引**：
   - `meanwhile-compute` 与 `meanwhile-vm` 全部面向唯一只读接口 `trait GraphView` 编程；
   - 运行时装配 `RedactingView<CompositeGraphView>`：底层叠合 `PersistentSnapshot` + `WorkingSetOverlay`（写事务）+ `EphemeralOverlaySet`（只读临时层）；
   - 临时层入库时由 Rust 校验 Schema 与节点预算，并自动建立**反向锚点邻接表**（例如临时节点 `Invocation X2` 连向持久节点 `Deployment D3` 时，从 `D3` 查 `in_edges` 也能无感遍历到 `X2`）；
   - 最外层 `RedactingView` 对持久层和临时层执行**同一套 C-02 权限裁剪**，防止借助临时图反向探测无权访问的持久锚点。
3. **两种按需接入模式（均零 Python 回调）**：
   - **预挂载模式（90% 场景）**：宿主在调用 `query()` / `apply()` 时直接传入已采集的 `EphemeralBatch`；
   - **按需挂起续算模式（`NeedsOverlay` Continuation）**：查询执行到 `expand_overlay(evidence_ref)` 且本地未加载时，Rust 合并同波次请求暂停并返回 `NeedsOverlay(requests, authority_scope, continuation)`；宿主复核访问权限（定位符 ≠ 访问许可）、采集并脱敏构造临时子图后调用 `resume_query(continuation, chunks)` 续算；若无权或缺失则传入 `Unavailable`，显式输出 `complete = false` 而绝不伪装成空集。

### 3.5 蓝图调用图计算算子：`CallGraphOp + ExprPlanId + trait GraphOperator`

图计算算子采用**「封闭算法骨架 + 内联 Expr 微计划」**协作模式，同进程 Rust 栈直接调用，零 JSON 序列化、零 Python 回调、零领域硬编码：

1. **编译期降级**：蓝图中的 `graph_op` 调用将组件粗筛条件解析为紧凑 `CompTypeId` 位图，将 `edge_guard` / `hop_step` / `node_filter` 编译为只读、带指令预算的标量寄存器字节码句柄 `ExprPlanId`，校验预算边界后生成单条字节码指令 `Instruction::CallGraphOp { op_id, spec_id, seed_regs, dst_reg }`。
2. **运行期零拷贝互调**：`meanwhile-runtime` 直接将 `&RedactingView<CompositeGraphView>`（已包含当前 `seq` 瞬时写集、`EphemeralOverlay` 与 C-02 权限裁剪）、`&mut ScalarVm`、`&mut ReadTracker` 和 `&mut BudgetMeter` 传入 `meanwhile-compute`；算子每扫一条候选边以纳秒级 Rust 栈调用执行 `ExprPlanId`，并将访问记录自动写入 `ReadTracker`（含被 guard 过滤掉的边），超预算显式返回 `complete: false`。
3. **初始 5 个语义正交的核心算子**（配合 `meanwhile-index` 的 `index_min` / `index_range`）：
   - `neighbors`（一跳邻接筛选、平行边保留与确定性逻辑排序，直接流式扫 `GraphView` 不建图）；
   - `aggregate`（邻域流式融合归约 `sum/min/max/count/exists`，不分配中间列表）；
   - `shortest_path`（最小代价路径 Dijkstra，如移动路线/最小跳数依赖链）；
   - `propagate`（多标签有界前沿传播、逐跳舍入、环策略与最强到达合并，如声/光/气味/能量扩散）；
   - `traverse`（有界有向子图遍历/反向血缘影响面反查/可达闭包，支持遇未加载外部凭据触发 `NeedsOverlay`）。
   - *确定性保障*：局部 `petgraph` 的 `NodeIndex`/`EdgeIndex` 绝不暴露给蓝图或平局裁决，所有输出按稳定的逻辑 `(EntityRef, key)` 排序。
4. **清爽的算子扩展点（`trait GraphOperator` + `OperatorRegistry`）**：
   - 新增通用图算法（如 `subgraph_match`、`cycle_detect`、`toposort`、`k_shortest_paths`）只需在 `native/compute/src/ops/` 新增 1 个实现 `trait GraphOperator`（`name` / `compile_spec` / `execute`）的文件 + 在 `OperatorRegistry` 注册 1 行 + 补契约测试；
   - `meanwhile-compiler` 自动通过注册表校验并降级，存储、权限裁剪、`EphemeralOverlay`、`meanwhile-py` 与 Python/Go/Web 层**全部零改动**；严守 `DOMAIN_DESIGN.md` 纪律——只注册领域无关图算法，业务语义一律用蓝图组合。

### 3.6 三路检索与模糊查询（统一团队知识库 S-08 与多主体认知联想）

模糊查询绝不做“全局向量库 Top-K 后再事后过滤”，而是采用 **「分区词项倒排 + 预过滤外置语义 + 图结构核验（Graph Grounding）」**，与 `NeedsOverlay` / `Barrier` 共用同一套无锁续算状态机：

1. **内置确定性词项/模糊拼写检索（Rust `meanwhile-index`）**：
   - 蓝图声明 `search_indexes`（支持 CJK n-gram / BM25 / trigram 容错），底层按 `(scope_id, generation)` 物理分区并随 `meanwhile-store.commit()` 同事务更新；
   - 仅在调用方获准的 `Scope` 分区内打分，零版本漂移、零越权侧信道，天然支持历史分支回放。
2. **外置语义/向量检索（宿主 `SearchPort` + `Outbox` + `NeedsSearch` 续算）**：
   - `meanwhile-store` 同事务写入持久 `Outbox(scope_id, rev, entity_ref, visibility_epoch, text_or_tombstone)`，供外置向量库（pgvector / Qdrant / HNSW）异步建索引并强制按 `(authorized_scopes, snapshot_revision)` **Pre-Filtering 后再跑 ANN Top-K**；
   - 蓝图查询执行到 `semantic_search` 时，Rust 挂起返回 `QueryOutcome::NeedsSearch(continuation, authorized_scopes, snapshot_rev, query)`；宿主检索后调用 `resume_query` 回填候选。
3. **Rust 内核 4 道复验 + 图核验**：
   - 复核候选穿过 `RedactingView`、核对实体在当前快照 `revision` 存活且未 `fade`/撤销；
   - 若向量库滞后（`indexed_rev < snapshot_rev`）或不可用，由 `meanwhile-index` 补做增量词项兜底并显式置 `complete: false, degraded: "semantic_index_lag"`；
   - 模糊命中只作为 `seeds` 喂给 `meanwhile-compute`，沿图边核验适用条件、生效区间（`std.time_wall.is_effective`）、`Supersedes` 取代关系与原始凭据，绝不把历史经验错当当前规定（S-08）。

### 3.7 统一授权与防侧信道模型（`AuthorityToken` + `RedactingView` + `Bridge`）

**核心原则**：数据归属（`Scope` 与组件）存在图里，**权限裁决绝不存历史快照**——由宿主按当前实时组织/IAM/角色状态在每次入口现场签发限时 `AuthorityToken(principal, purpose, auth_epoch, scope_grants)` 传入 Rust 强制执行：

1. **三层权限粒度**：
   - **Scope 物理隔离**：未在 `scope_grants` 中的 `Scope` 连磁盘块都不加载、不扫索引、不进向量 Pre-Filter；
   - **组件 / 标签 / 写动作细粒度裁剪**：同一 `Scope` 内通过 `hidden_comps`、`redacted_fields`、`allowed_tags`（如仅限 `channel="merchant_web"`）与写权限位（`Read | Write | Approve | SyncGit`）控制可见性与操作权；
   - **跨 Scope 受控投影（`Bridge`）**：跨团队/跨世界只经双端授权的白名单 `Bridge` 将脱敏摘要写入目标 `Scope.inbox`，目标方绝不能沿 `audit.provenance` 反向穿透源域私有数据。
2. **输入端裁剪与 5 条防侧信道铁律（P-00 / S-10 / S-46 / S-55~S-57）**：
   - 边必须自身与两端同时获准，隐藏节点不可作中转跳板；
   - 被 `RedactingView` 裁掉的节点/边**不扣减 `BudgetMeter` 预算**；
   - 统计、覆盖率、分页与排序全在裁剪后视图内计算，不暴露「被过滤条数」或空页；无权 ID 与不存在 ID 返回一致的 `empty / NOT_FOUND`；
   - 缓存、摘要与分页游标绑定 `(principal, purpose, auth_epoch, snapshot_rev)`，对外 `view_version` 仅散列可见 Scope 根哈希；
   - 响应交付、翻页、续算与异步通知投递前均复验 `auth_epoch`，撤权立即作废在途与历史结果；`NeedsOverlay` / `NeedsSearch` 必须拿实时 `principal` 向外部源二次验权（定位符 ≠ 访问许可）。

---

## 4. 核心设计深潜二：Rust 清理清单与单一编译运行时

### 4.1 彻底删除现有 6 个 PyO3 回调/PyDict 业务模块

| 类别 | 现存 Rust 模块 | 现状问题 | 新架构去向 |
|---|---|---|---|
| **A. 回调壳** | `turn/python.rs` (+ `turn.rs`)、`rewrite/queue.rs`、`facets/turn.rs`、`simulation.rs` 回调适配器 | 持 GIL 通过 `py.import()` 反向回调 22+ Python 模块 | **彻底删除**；统一由 Rust `meanwhile-runtime` 替代（保留纯数据 `Claim` 冲突算法） |
| **B. 领域硬编码 PyDict 改写器** | `spatial.rs`、`standard/actions.rs`、`building/execute.rs` | 持 GIL 读写 `PyDict`，硬编码 `sexuality`/`fluids`/`reality.Device` 与中文报错，破坏换包检验 | **彻底删除**；全部重表达为 `packs/rpg/*` 蓝图包，由 Rust `meanwhile-runtime` 通用执行 |
| **C. 试验代码** | `native/src/journal/bitmap*`、`layers/{projection,effect,witness}`、`recall/incremental` (4,073L) | ~60 处 `#[cfg(test)]` 钩子污染生产路径 | 迁出至独立 crate `native/experiments/` |

### 4.2 Rust 核心 Crates 严格分层（100% 零 Python 依赖、可独立 `cargo test`）

- **L0 基础层**：`meanwhile-codec`（`MWBL` 块编解码，零 `unsafe`）+ **`meanwhile-model`**（固定 `Node`/`Edge`、`EntityRef`、`Value`、`CompTypeId`、`ErrorCode`、`SourceSpan`）。
- **L1 蓝图与编译层**：`meanwhile-blueprint`（`meanwhile.blueprint/2` AST 与 `CompiledPlan` 结构）+ `meanwhile-compiler`（唯一 DAG 环检、类型/权限/预算校验、Source Map、字节码降级与 `PlanCache`；删掉 3,425 LOC Python `engine/compiler/`，同时供 `registry/` 免沙箱验包）。
- **L2 四个互不依赖的平行引擎层**：
  - `meanwhile-store`（唯一 CAS、时间线、分支/标签、回执、冷热归档、`Memory`/`SQLite`/`BlobDB`）；
  - `meanwhile-vm`（寄存器标量 VM、40 位 Decimal、精确有理数、竞争抽签）；
  - `meanwhile-index`（通用 `OrderedIndex`、分页索引、批量曲线求值、策略驱动结构校验，废除 `meanwhile.scopes/1..6` 硬编码）；
  - `meanwhile-compute`（`trait GraphView` + `trait GraphOperator` + `OperatorRegistry`，仅依赖 `model` 与 `vm`）。
- **L3 运行时装配层**：`meanwhile-runtime`（`CompositeGraphView`、`EphemeralOverlay`、`RedactingView`、`TransactionPipeline`、`QueryEngine`、`SteppedLoop`、`Barrier / NeedsOverlay / NeedsSearch` 续算、`Claim` 冲突与可达性 GC）。
- **L4 极薄绑定层**：`meanwhile-py`（仅 6 个纯数据批入口：`compile_blueprint` / `open_store` / `apply` / `query` / `resume` / `manage`，二进制紧凑编解码，全程释放 GIL）。

### 4.3 大 Scope 规模化存储与局部性设计（防止单 Scope 膨胀劣化）

单个 `Scope`（如含数万 API 的 `org:api-contracts` 或大型城市场景）在底层**绝不是单个整体大块**，而是按内容寻址的细粒度分片树存储：

```text
scope/<scope_id> (逻辑 Merkle Root)
├── nodes/       → 64 路哈希分片树（HAMT），按 NodeId 局部读写，写放大仅 O(log_64 N)
├── edges/       → 边本体单份存储（完整组件数据仅存 1 份，避免多组件写放大）
├── adj_out/     → 仅对声明 edge_index: true 的核心关系组件按 (src_node_id, comp_type_id) 分桶分页，存轻量 (EdgeId, dst, comp_bitset)
├── adj_in/      → 同上，按 (dst_node_id, comp_type_id) 分桶分页
├── indexes/     → 有序二级索引与分词倒排页（B-Tree / 词项块，按需加载）
└── inbox/       → 按 seq 分页的投递日志块
```

1. **读写规模与 Scope 总大小解耦**：改 1 个 API 字段只重写根路径上 3 个小块（几 KB），其余 99.99% 块零拷贝复用；局部查询先走选择性邻接桶 + 内存 `comp_bitset` $O(1)$ 位运算过滤，命中后再读 `edges/` 本体，绝不加载无关节点；
2. **防超级节点（Super-Node）三道防线**：按 `(NodeId, CompTypeId)` 分桶隔离无关边；高频请求/观测明细绝不挂主图邻接表（走外部明细 + `EphemeralOverlay`）；大邻接表分页加载并受 `BudgetMeter` 有界截断（返回 `complete: false` + 同版本续查游标）；
3. **无锁不可变 `BlockCache`**：CAS 块内容不可变，多线程零失效共享热块缓存；权限边界决定 `Scope` 切分，性能由底层分片与局部加载兜底，不迫使业务为性能乱拆权限边界。

---

## 5. 核心设计深潜三：Python 宿主极简化、四语言 SSOT 与前端重构

### 5.1 合并 `story_server/` 与 `admin/`，彻底瘦身 Python 层

1. **极薄 `meanwhile/sdk/`（~400 LOC）**：提供强类型 Python Authoring DSL，只负责构造 `meanwhile.blueprint/2` AST 并调用 Rust `meanwhile-compiler` 校验。
2. **废除 `admin/` Python 独立包，消除三方环与 `argparse` RPC**：
   - `admin/routes.py` 拆入 `meanwhile/server/routers/`；`engine_bridge.py` 与 `resource_library.py` 收拢进 `meanwhile/apps/core/`；
   - 删除 `engine/story.py`（1,392L）上帝模块，拆为薄 `meanwhile/cli/`（~250L）+ `apps/story/`；
   - 所有写入口强制走同一个 `WorkspaceUnitOfWork`（统一认证复验、无锁计算、`Scheduler` 限流、`QuotaPort` 磁盘校验、原子提交、SSE 主题广播）。
3. **路由内联 `@policy` + 启动全覆盖 Fail-Closed 审计**：取代集中式 `access.py` 正则表，任何漏标策略的 `/api/v2/*` 路由拒绝启动。
4. **统一 `MeanwhileError(code, detail, written, source_span)`** + 单一全局 HTTP 异常映射器（删 5 处重复包装）。
5. **标准 `InferencePort` + `MeteredInferenceAdapter` 装饰器**：取代 `engine/runtime/host.py` 裸 `HTTPSConnection` 与 `turn_binding.py` 对 `host._generate` 的 monkey-patch。

### 5.2 四语言单一事实源（SSOT）与代码生成链

```mermaid
flowchart LR
    C["meanwhile/contracts/ + 编译后的 Blueprint 元数据"] --> EXP["tools/codegen.py"]
    EXP --> OA["schema/openapi.json (HTTP v2)"]
    EXP --> PROTO["schema/protocols.json (blueprint/building/guide/ops/errors/telemetry)"]
    OA -->|"openapi-typescript"| TS["web/src/gen/api.d.ts + client.ts"]
    PROTO -->|"go generate"| GO["client/internal/gen/ (errors/guide/queries/ops/building)"]
    PROTO -->|"cargo test"| RS["native/blueprint/ (跨语言协议向量校验)"]
```

- CI 强制 `tools/codegen.py --check` 校验 TS/Go/Rust 鲜度；
- `workshop/` 与 `registry/` 共享 `meanwhile.contracts.packaging`，并直接复用 Rust `meanwhile-compiler` 验包（取代 `registry/backend/worker.py` 的 Python `libseccomp` 子进程）。

### 5.3 前端（`web/`）架构重构

1. 全量切换至生成 Typed SDK，删除手写 `api.ts`、11 处裸 `request<any>()`、**12 个已失效 404 远程工坊端点**与 `LocalWorkshop.tsx` 的 422 字段；
2. 主题化查询缓存（按 `{topic, workspace_id, branch}` 精准失效）替代 `App.tsx` 单一全局 `revision`；
3. 拆解五大巨型组件（`Atlas` 960L、`SavesPage` 796L、`Inspector` 690L、`Workbench` 675L、`Author` 615L → 单模块 < 350L），删除 `Author.tsx` 客户端迷你引擎模拟器，改为服务端预览与蓝图 Schema 驱动；
4. Playwright E2E 改跑 `meanwhile/server/testing.py` 真实临时服务，淘汰掩盖漂移的 `page.route` 全 Mock 脚本。

---

## 6. 旧模块 → 新架构去向对照表

| 现状模块 | 问题摘要 | 新架构去向 |
|---|---|---|
| `engine/compiler/*` (3,425L) | Python 编译器与 Rust 运行时双端校验漂移 | **下沉重写为 Rust `native/compiler/`**；Python 仅留 ~400L `meanwhile/sdk/` |
| `engine/story.py` (1,392L) | 8 种职责混杂 + 硬编码中文提示 + CLI RPC | 拆散：`cli/main.py`（~250L）+ `apps/core/` + `apps/story/` |
| `engine/stdlib/behavior.py` (1,541L) + `clothing/spatial_actions/building_actions/...` | 巨型 Python 过程代码 + 4 处动作重复校验 | **全部重表达为蓝图包 `packs/rpg/*`** |
| `engine/worldgraph.py` + `runtime/graph.py` + `native/src/world_graph.rs` | 三套重复图表示 | 收敛为 Rust `meanwhile-runtime::CompositeGraphView` + `meanwhile-compute` |
| `engine/domains/evolution*.py` + `runtime/evolution.py` | 与原生回合割裂的独立运行时 | 收敛为 `packs/std/time_stepped`（多时钟节点）+ `bridges` + `reactive` 蓝图程序 |
| `native/src/turn/python.rs` + `rewrite/queue.rs` + `facets/turn.rs` + `spatial.rs` + `standard/*.rs` + `building/execute.rs` | 反向回调 22+ Python 模块或持 GIL 硬编码领域 | **彻底删除**；由 Rust 蓝图内核 + 蓝图包取代 |
| `native/src/journal/bitmap*` 等 4,073L `#[cfg(test)]` | 试验代码污染生产控制流 | 迁出至 `native/experiments/` 独立 crate |
| `engine/contracts.py` (612L) + `type_system/*` + `user_scope.py` + `archive.py` | 硬编码领域特判 + 双轨类型系统 + 反向 import + 裸 `sqlite3` | 类型系统全迁 Rust `meanwhile-model/blueprint/compiler`；协议归 `contracts/` SSOT；归档归 `meanwhile-store` |
| `story_server/*` + `admin/{routes,engine_bridge,resource_library}.py` | 双向循环 + 9 处 `_` 私有访问 + 锁/配额不一致 | 合并为 `meanwhile/apps/*` + `meanwhile/server/*` |
| `tools/guidance_blind.py` + `story_server/evaluation/*` | 依赖 `test_http.IsolatedHTTP` + `mock.patch` 全局状态 | 依赖无状态 `meanwhile/server/testing.py`；CLI 语法表由 `contracts` 生成 |

---

## 7. 分层实施策略与分阶段路线图

### 7.1 核心实施原则：Cargo DAG 锁层 + 窄垂直切片（Thin Vertical Slice）

切忌“横向铺开把整个编译器写到 100% 再写运行时”。推荐**按 Cargo 依赖自底向上搭骨架，用窄垂直切片尽早打通端到端双域验证**：

1. **Cargo Workspace 物理锁层**：`L0(codec, model)` → `L1(blueprint, compiler)` → `L2(store, vm, index, compute 四者平行零互依)` → `L3(runtime)` → `L4(py)`，编译期杜绝任何回环；
2. **先跑通内存后端的“双域最小垂直切片”**：在实现 SQLite/BlobDB 之前，先基于 `Memory` Store 用纯 Rust `cargo test` 打通 2 个最小蓝图闭环（RPG「先发言再关门」+ KM「双时间 S-04 / 权限裁剪 S-09 / `NeedsOverlay`」），最快暴露并收敛 90% 的内核接口风险；
3. **测试分层各司其职**：
   - Rust `model/compiler/compute/vm/index`：单测 + `proptest` 属性测试（随机扰动无权节点/边验证 `RedactingView` 比特级观察不可区分性）；
   - Rust `store`：故障注入（块/节点/回执间断电）+ `Memory` / `SQLite` / `BlobDB` 同一套契约向量对照；
   - `packs/*`：纯声明式 YAML 行为向量测试（输入 → 输出/错误 `source_span`）；
   - `server` + `web` + `client`：基于无状态 `server/testing.py` 跑真实 HTTP E2E。
4. **双轨渐进替换（Strangler Fig）**：新 crates 与 `meanwhile/` 在 Phase 1–2 与旧 `engine/`/`story_server/` 并行存在，沿用旧测试场景做 Golden 回归，待五大场景与基准压测全部达标后再统一切换删除旧代码。

### 7.2 分阶段里程碑与验收门禁

#### Phase 0：工程底座与边界护栏（低风险先行）
- 建立 `meanwhile/` 包骨架与 `pyproject.toml`，在 CI 引入 `import-linter` 4 条硬禁令（`contracts` 零内依、`sdk` 仅依 `contracts`、`apps` 不依 `server/cli` 且 `story`/`collab` 隔离、禁止 `sys.path` 篡改与跨包 `_` 导入）；
- 将 `native/src/` 中 4,073 LOC `#[cfg(test)]` 试验代码迁入 `native/experiments/`，清除生产路径钩子；
- 抽出 `meanwhile.contracts.packaging` 统一 `workshop` 与 `registry`；将 `test_generate_story_operations.py` 与前端 `tsc`/单测接入 CI。
- **门禁**：现有全仓 Rust/Python/Go 测试 100% 绿灯；CI 架构边界与跨语言检查通过。

#### Phase 1：最小双域垂直切片（Rust L0–L3 纯内存闭环 → 持久存储接入）
- **Slice 1a（最小内核闭环）**：实现 `meanwhile-model`、`meanwhile-blueprint`、`meanwhile-compiler`（最小 6 族蓝图 + Source Map）、`Memory` Store、`meanwhile-vm`、`meanwhile-index`、`meanwhile-compute`（`neighbors/propagate/traverse`）与 `meanwhile-runtime`（`CompositeGraphView` / `EphemeralOverlay` / `RedactingView` / `SteppedLoop` / `Barrier` / `NeedsOverlay`），纯 Rust 跑通 RPG「先发言再关门」与 KM「S-04 / S-09 / `NeedsOverlay`」两套最小蓝图；
- **Slice 1b（补齐持久与全量原语）**：接入 `SQLite` / `BlobDB` 与冷热归档、`Decimal`/`Rational` 完整 VM、全部 5 个核心图算子、`PlanCache` 与零回调 `meanwhile-py`（仅 6 个纯数据批入口，二进制紧凑传输）。
- **门禁**：`cargo test --workspace` 零 Python 依赖全过；纯 Rust 基准验证单事务 ≤ 1 次主跨界调用（无挂起时）且无全库 JSON 编解码。

#### Phase 2：双域蓝图包落地与换包验收（核心攻坚）
- 实现极薄 `meanwhile/sdk/`（Python Authoring SDK）并将现有全部 RPG 领域迁移为 `packs/std/*` + `packs/rpg/*`；同步删除旧 Python `engine/compiler/`、`behavior.py` 与 6 个 Rust PyO3 回调/PyDict 模块；
- 用同一套 `meanwhile.blueprint/2` 实现团队知识管理试点包 `packs/km/{git,api,release,check,collab}`；
- **五大端到端验收场景**：
  - **S1（普通故事零开销）**：`old-town` 默认 `passive` 模式纯 Rust 单次提交跑通，零额外 AI 调用；
  - **S2（普通故事无缝升多主体认知）**：同一 `old-town` 档内将安娜切为 `reactive` / `agentic`，「先发言再关门 vs 先关门再发言」经 Phase 3 发生点拓扑自动投射并触发 Phase 4 无锁屏障；
  - **S3（正交多时钟统一）**：`chime` 通过 `std.time_stepped/1` 多时钟节点 + `bridges` 跑在同一蓝图内核；
  - **S4（RPG 换包检验）**：移除 `packs/rpg/{intimacy,building}`，内核与其余包测试全绿；
  - **S5（团队知识管理换包检验）**：卸载全部 `packs/rpg/*`，仅装 `std.time_wall/1` + `packs/km/*`，跑通 [TEAM_KNOWLEDGE.md](../../engine/TEAM_KNOWLEDGE.md) 的 S-04（双时间）、S-05（冲突并存）、S-06/S-07（回执与用例冲突 + 屏障）、S-09（权限裁剪不泄露受限记录）以及 `EphemeralOverlay`（`NeedsOverlay` 按需展开 `PageRun/Exchange/Invocation`）查询。
- **门禁**：旧 `engine/` 55 模块环归零；五大场景全部通过；内核层零领域专有词。

#### Phase 3：应用服务层、统一服务端与评测解耦
- 实现 `meanwhile/apps/{core,story,collab}` 与薄 `meanwhile/cli/`；
- 合并 `story_server/` 与 `admin/` 为 `meanwhile/server/`（路由内联 `@policy` + 启动审计 + 统一 `WorkspaceUnitOfWork` + 全局 `ErrorCode` 映射 + `InferencePort` 装饰器）；
- 建立 `server/testing.py` 切断 `tools`/`evaluation` 对 `test_http.IsolatedHTTP` 的依赖；`registry/` 切换至 Rust `meanwhile-compiler` 验包。
- **门禁**：跨包循环依赖为 0；全仓零 `argparse.Namespace` 服务调用；所有写入口强制走统一锁与配额守卫。

#### Phase 4：四语言契约生成、Go CLI 升级与 Web Studio 重构
- 落地 `tools/codegen.py` 自动生成 `web/src/gen/` 与 `client/internal/gen/`，纳入 CI 鲜度门禁；
- 升级 Go CLI 消费生成契约；
- 清理前端 12 个失效工坊端点与 422 字段，重构 `web/` 为生成 SDK + 主题缓存 + 拆解五大巨型组件，E2E 改跑真实临时服务。
- **门禁**：四语言零手写契约漂移；前端单模块 < 350 LOC；真实服务端 E2E 与盲测评估全绿。

---

## 8. 关键风险与对策

| 风险 | 对策 |
|---|---|
| **蓝图膨胀成难用的弱鸡编程语言** | 坚持非图灵完备（硬预算 + 禁止任意递归）；开发者用 Python Authoring SDK / 高层 YAML 编写，绝不手写底层字节码；每条指令强制带 `source_span` Source Map。 |
| **前期编译器投入大、迭代周期拉长** | 严格走 **Slice 1a 窄垂直切片**：先用内存后端跑通 2 套最小双域蓝图闭环，锁定接口后再横向补齐剩余算子、持久存储与历史领域包。 |
| **大重构中途失去可测性** | 采用 Strangler Fig 双轨演进，按 Phase 0 → Phase 4 门禁验收，旧测试向量留作回归基线，全部达标后再统一切换删除旧代码。 |
