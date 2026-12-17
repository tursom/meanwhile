# Meanwhile 现状架构梳理与痛点诊断报告

> 基线：当前工作区（`a184957`），覆盖全仓 8 个主要子系统与 4 种语言（Python / Rust / Go / TypeScript），不含构建缓存与用户存档约 **190K LOC**（生产代码约 130K LOC）。

## 1. 全景规模与子系统分布

| 子系统 | 语言 | 生产代码 (LOC) | 测试代码 (LOC) | 实际承担的职责 |
|---|---|---:|---:|---|
| `engine/` | Python | ~38,800 | ~39,900 | 核心世界引擎、类型系统、标准库、v8 作用域编译器/运行时、多主体认知、原生存储封装、CLI（`story.py`） |
| `native/` | Rust | ~24,700 (+4,073 `#[cfg(test)]`) | ~2,500 | `codec`、`compute`(petgraph)、`vm`、CAS 存储/时间线（SQLite/LSM/BlobDB）、结算校验、图算子与 PyO3 绑定 |
| `story_server/` | Python | ~7,100 | ~7,600 | FastAPI 统一服务、账号与权限表、容量/模型预算、Studio 读模型、AI 助手、正式回合执行、维护与导出、评测适配 |
| `admin/` | Python + TS/React | ~16,950 | ~4,900 | 管理台路由/桥接/资源库（Python 2.6K）+ Web 管理台 & Studio 工作台 SPA（React/TS 14.2K） |
| `client/` | Go | ~7,000 | ~3,200 | 零依赖 Agent CLI（`story`）、草稿工作区、本地引导（`guide/1`）、Host 协议与遥测 |
| `workshop/` + `registry/` | Python + JS | ~7,900 | ~2,200 | 本地/个人工坊锁文件、信任与分块传输；独立远程资源注册表与社区/治理服务 |
| `evaluation/` + `tools/` | Python + TS | ~5,800 | ~4,300 | 评测框架（`evaluation/` 较干净）、代码生成、存储迁移、基准测试与盲测夹具 |

---

## 2. 现有依赖拓扑（含违规边与循环环）

```mermaid
flowchart TD
    UI["admin/frontend (React/TS)"] -->|"手写 api.ts + 11处裸 request()<br/>(含12个已失效404端点)"| SS["story_server (FastAPI)"]
    CLI["client/ (Go CLI)"] -->|"HTTP /api/v1 (手写契约为主)"| SS
    CLI -.->|"prompts 子命令调 Python"| TOOLS["tools/"]

    SS -->|"挂载 routes + 调 9 个 _ 私有函数"| ADM["admin/ (Python)"]
    ADM -->|"反向 import engine_lock / disk_check"| SS

    SS -->|"import 37 个模块 + 拼 argparse.Namespace"| ENG["engine/ (无 __init__.py, 78 扁平文件)"]
    ADM -->|"import 15 个模块 + 调 _linked/_Loader"| ENG
    ENG -.->|"反向依赖! user_scope -> accounts/capacity"| SS
    ENG -.->|"反向依赖! story/setting -> resource_library"| ADM

    ENG -->|"27 处散落调用 meanwhile_native (JSON 字符串)"| NAT["native/ (Rust PyO3)"]
    NAT -.->|"持 GIL py.import() 回调 22 个 Python 模块"| ENG

    WS["workshop/"] -->|"裸 import resource_catalog/setting/user_scope"| ENG
    SS --> WS
    REG["registry/"] -.->|"subprocess 沙箱 + workshop.attest"| ENG

    TOOLS -->|"循环依赖: tools -> ss.evaluation -> tools -> ss.test_http"| SS
```

静态 AST 分析确认了 **7 个循环依赖强连通分量（SCC）**，其中最严重的是：
1. **`engine/` 55 模块巨型循环环**：通过 250+ 处函数内延迟 `import` 掩盖了顶层环，将 `state`、`worldgraph`、`contracts`、`setting`、`scenes`、`rewriting`、`transforms`、`timers`、`simulation`、`authoring`、`casting`、`views`、`type_system`、`stdlib`、`domains.evolution`、`domains.lifecycle` 全部锁成一个整体。
2. **`engine/` 12 模块 Native/Runtime/Domains 环**：`native_db`、`native_story`、`native_scopes`、`timeline` 与 `runtime.{activities,bindings,cognition_scheduler,manifestations,phenomenal,subjective_patch}`、`domains.{actions,communication}` 互相缠绕。
3. **`story_server/` 6 模块环**：`service`、`assistant`、`studio`、`studio_catalog`、`studio_operations`、`turn_execution`。
4. **跨包三方大环**：`story_server` ↔ `admin` ↔ `engine`。

---

## 3. 导致“功能扩展越来越困难”的七大结构性根因

### 根因一：`engine/` 扁平堆叠、上帝模块膨胀、缺乏显式扩展点
- **扁平结构与隐式 `sys.path`**：[engine/](../../engine) 没有 `__init__.py`，根目录平铺 **78 个生产模块**（占引擎近一半代码）和 **101 个测试文件**，全仓依赖 `sys.path` 裸导入（Rust `py.import()` 也硬编码了裸模块名，导致任何目录重组都会静默炸掉 FFI）。
- **上帝模块混杂职责**：
  - [engine/story.py](../../engine/story.py)（1,392 LOC，扇出 36）：同时承担 `.venv` 自举重启、CLI `argparse`、存档路径/配额/冷归档解压、版本令牌、`context()` 内硬编码中文提示词、回合预演、创世命令、服务端内部 `_assistant_read` 和命令总调度。
  - [engine/stdlib/behavior.py](../../engine/stdlib/behavior.py)（1,541 LOC）：把 9 个不相关标准库领域（`intimacy`/`sexuality`/`devices`/`fluids`/`exposure`/`play`/`physiology`/`excretion`/`reproduction`）的 56 个处理器堆在一个文件里。
  - [engine/worldgraph.py](../../engine/worldgraph.py)（741 LOC）、[engine/contracts.py](../../engine/contracts.py)（612 LOC）、[engine/compiler/verifier.py](../../engine/compiler/verifier.py)（873 LOC）、[engine/runtime/graph.py](../../engine/runtime/graph.py)（762 LOC）均高度臃肿。
- **开闭原则被破坏（无注册/插件机制）**：
  - 新增一个内置动作家族，必须在 4 处 Python 重复登记保留名（[rewriting.py](../../engine/rewriting.py#L79-L80)、[timers.py](../../engine/timers.py#L73-L75)、[author_rules.py](../../engine/author_rules.py#L160-L163)、[action_projection.py](../../engine/action_projection.py#L68-L70)）+ 修改 Rust [rewrite/queue.rs](../../native/src/rewrite/queue.rs) 并重编。
  - 新增标准库能力可能被迫侵入 [contracts.py](../../engine/contracts.py) 写特判（如 `equipment.Wearable` 硬编码了 3 处），且若漏改 `source_digest()` 硬编码文件列表会导致缓存指纹失真（目前该列表甚至把混在生产目录里的 `stdlib/test_settlement.py` 算进了指纹）。

### 根因二：Rust / Python 边界“半迁未迁”，形成双向回旋镖与逻辑双写
- **设计目标与现状严重背离**：[NATIVE_ENGINE.md](../../engine/NATIVE_ENGINE.md) 的目标是「Python 提交一次操作，Rust 单向计算、追踪变更并原子发布」。但实际一次普通回合的路径是：
  1. Rust `World::begin()` 将整库 public/private 序列化为 JSON 字符串 → Python `json.loads`；
  2. Python 调 `meanwhile_native.execute_turn` 进入 Rust；
  3. Rust [turn/python.rs](../../native/src/turn/python.rs)（40 方法 `Host` trait）持有 GIL 反向 `py.import()` 调用 **22 个 Python 模块**；
  4. 这些 Python 模块内部又各自再调 Rust（`settle_rules`、`world_graph`、`rewrite_dispatch`、`world_time`、`spatial_*`、`standard_action`、`resources`、`lifecycle`）；
  5. 回到 Python `Story.play()` 整库 `json.dumps` → 再次进入 Rust `Engine::settle()` 重新反序列化、重做结构校验并做**第 3 次状态 diff**。
- **Rust 内核缺乏类型化状态，领域特例反向污染内核**：
  - [world.rs](../../native/src/world.rs)（1,038 LOC）、[storage.rs](../../native/src/storage.rs)（885 LOC）、[journal/activity.rs](../../native/src/journal/activity.rs)（787 LOC）、[settlement/windows.rs](../../native/src/settlement/windows.rs)（757 LOC）全部在非类型化的 `serde_json::Value` 上手写路径读取与严格键数校验——Python 每给活动/认知加一个字段，Rust 结算就报错，必须双端同步手改。
  - 违反了 [DOMAIN_DESIGN.md](../../engine/DOMAIN_DESIGN.md#L60) 的「换包检验」：Rust 内核中直接硬编码了 `sexuality.Dilation`、`fluids.FluidDeposit`、`play.SensoryDeprivation`、`reality.Device`、`cognition.Memory`、编译期 `include_str!("../../engine/domains/communication_facets.json")`、以及大量中文用户报错文案。
- **核心逻辑双写**：手工编辑 patch（`state.py` vs `turn/edits.rs`）、时钟推进（3 处）、diff（3 处）、两套图表示（`meanwhile-compute` petgraph vs `world_graph.rs` 自研邻接表，再加 Python `networkx`）、两套事务封装（`NativeDB` vs `WorldStore::begin/settle`）。
- **试验代码侵入生产路径**：`native/src/` 内含 **4,073 LOC `#[cfg(test)]`** 试验代码（`bitmap/`、`layers/{projection,effect,witness}`、`recall/incremental`），在 6 个核心 Rust 文件中散布约 60 处 `#[cfg(test)]` 钩子。

### 根因三：三套并行运行时 + 历史双轨机制叠加，心智负担极高
- **三套并行状态写入者**（见 [GRAPH_ARCHITECTURE.md](../../engine/GRAPH_ARCHITECTURE.md)）：
  1. 经典原生回合引擎（`WorldGraph` + `runtime/turn.py`）
  2. 演化域 / 正交世界（`domains/evolution.py` + `runtime/evolution.py`）
  3. v8 作用域图与多主体认知（`compiler/*` + `runtime/graph.py` + `runtime/persistent.py` + `runtime/cognition_scheduler.py`），通过 `native_scopes.py` 挂在私有 KV 上，但服务端 `story_server/turn_binding.py` 至今未接入 `programs`。
- **同功能两套编排实现且不兼容**：
  - 回合预演：`story.py:preview_turn()` vs `native_simulation.py:settle()`；
  - 创世与管理：`story.py:author_command()` vs `native_management.py:Management._author()`（**审批摘要与 diff 格式互不兼容**）；
  - 版本令牌：`story.py:view_version()` vs `native_story.py:_version()`；
  - 提示词：`story.py:context()` 硬编码中文段落 vs `guidance/` + `prompts/` 模板系统。
- **历史格式包袱**：`meanwhile.scopes/1..6` 六代格式分支横跨 Rust `settlement`/`journal`/`recall` 与 Python `runtime/game.py`/`domains/retained.py`，形成组合爆炸。

### 根因四：核心层反向依赖应用层，服务接口沦为“CLI 模拟”与“私密侵入”
- **依赖方向倒置**：
  - [engine/user_scope.py](../../engine/user_scope.py#L70-L97) 反向导入 `story_server.accounts` 与 `story_server.capacity`；
  - `engine/{story,setting,domains/evolution_upgrade}.py` 反向导入 `admin/resource_library.py`；
  - [engine/runtime/host.py](../../engine/runtime/host.py) 在内核里直接建立 `HTTPSConnection`；
  - [engine/archive.py](../../engine/archive.py#L127-L167) 绕过 Rust `WorldStore` 直接用 `sqlite3` 探查表结构。
- **用 CLI 当内部 API**：[story_server/service.py](../../story_server/service.py#L63-L77) 把 HTTP 请求打包成 `argparse.Namespace` 去调用 `story.execute()` 再截获 `stdout`，`Gameplay.query()` 甚至拼出 CLI 参数串重新用 `argparse` 解析。
- **跨包访问私有实现**：`story_server/save_export.py` 直接调用 `admin` 的 9 个 `_` 私有函数；`studio_operations.py` 反射 `parser._actions` 与 `author_rules._OP`；`maintenance.py`/`service.py`/`turn_execution.py` 依赖 `archive._*`；`turn_binding.py` 直接 monkey-patch `host._generate`。
- **`story_server` 与 `admin` 职责割裂且不变量不一致**：存档写操作分布在两套代码里——`service.py` 走调度器并发与 `disk_check`，而 [admin/engine_bridge.py](../../admin/engine_bridge.py) 跑在默认线程池、全程持 `slots_lock` 且漏掉 `disk_check`；错误到 HTTP 状态码的映射在 5 个文件里各写一套。

### 根因五：四语言契约缺少单一事实源，漂移已经发生
- 全仓跨 Python / Rust / Go / TS 仅有 **2 个生成文件**（`client/guide_copy_gen.go` 与 `client/internal/story/operations_gen.go`，且后者未纳入 `.github/workflows/platforms.yml` 检查）。
- 大量核心协议靠手工同步：`building/1` 三语言各写一套；`guide/1` 的 18 个约束码硬编码在 [client/guide.go](../../client/guide.go#L274-L281)；动作词表在 Go/Python 7 处重复；`meanwhile.release/2` 与 `release_digest` 在 `workshop/` 与 `registry/` 各自维护一份。
- **已发生的真实契约漂移**：
  - `admin/frontend/src/api.ts` 与工坊页面仍在调用 **12 个后端已不存在的接口**（返回 404）；`LocalWorkshop.tsx` 提交了后端 `LocalImport(extra='forbid')` 明确拒绝的字段（返回 422）。由于前端 Playwright smoke 测试通过 `page.route` 全量 mock，CI 未能发现漂移。

### 根因六：前端巨型组件与评测/工具链耦合
- **前端缺少领域状态层与类型化 SDK**：5 个 600–960 LOC 巨型组件（[Atlas.tsx](../../admin/frontend/src/studio/Atlas.tsx)、[SavesPage.tsx](../../admin/frontend/src/components/SavesPage.tsx)、[Inspector.tsx](../../admin/frontend/src/studio/Inspector.tsx)、[Workbench.tsx](../../admin/frontend/src/studio/Workbench.tsx)、[Author.tsx](../../admin/frontend/src/studio/Author.tsx)）；`Author.tsx` 甚至在前端手写了一份引擎创世操作的迷你模拟器；半数组件绕过 `api.ts` 裸调 `request<any>()`；`App.tsx` 用单一全局 `revision` 触发全页重复拉取。
- **评测/工具环路**：`tools → story_server.evaluation → tools → story_server.test_http`（直接实例化 `unittest.TestCase` 并用 `unittest.mock.patch` 篡改进程全局状态）；`tools/guidance_cli.py` 用正则手工复制了整套 Go CLI 语法。

### 根因七：扩展成本放大实证——“新增一个功能要改 6–9 处”

以**新增一个支持创世/工作台/CLI 的领域操作**为例，现状需手工联动修改：
1. `engine/` 领域实现与模型 + `contracts.py`（含 `SOURCE_DIGEST` 检查）
2. 4 处动作名校验（`rewriting`/`timers`/`author_rules`/`action_projection`）
3. Rust `native/src/rewrite/queue.rs` 或 `turn/python.rs`（触发 Cargo 重编）
4. `engine/story.py` CLI 解析/输出 + `story_server/service.py` 适配器
5. `story_server/studio_operations.py` 反射补丁 + `studio_catalog.py`
6. `story_server/access.py` 路由策略表（漏改即静默 404）+ `main.py` 特性开关
7. `client/` Go CLI 命令与结构定义（+ `tools/guidance_cli.py` 正则）
8. `admin/frontend/src/api.ts` + `types.ts` + `Author.tsx` / `Workbench.tsx` 硬编码映射
9. 前端 mock smoke 脚本

---

## 4. 值得保留的优秀资产（重构时不要推倒重来）

并非所有代码都腐化了，以下模块边界清晰，应作为新架构的基石保留：
- **`native/{codec,compute,vm}`**：零 `unsafe`、零 Python 依赖、契约清晰的纯计算子 crate。
- **`client/internal/{contracts,workspace,operations,story,telemetry}`**：Go 客户端内部的分层相当克制——域无关状态机（`workspace`）、域无关参数解析（`operations`）、单点隔离的 `story` 适配器与硬化文件锁，是全仓最干净的分层范例之一。
- **`engine/prompts/` & `engine/guidance/`**：与主引擎低耦合的模板与只读引导层。
- **`evaluation/`**：纯 stdlib + YAML，完全独立于引擎和服务端。
- **`engine/DOMAIN_DESIGN.md` 的设计原则**（「换包检验」与分层决策表）与 **`engine/NATIVE_ENGINE.md` 的单向事务语义**。
