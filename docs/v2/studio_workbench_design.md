# Meanwhile v2 配置驱动世界工作台（IDE 式 Studio）设计文档

> **文档定位**：本文件定义 Meanwhile v2 Web 端「世界工作台（Studio）」的重构设计，聚焦**能力边界、交互与使用体验、声明式配置模型及前后端分层边界**，用于实施前的方案评审。
>
> **前置基线**：
> - [目标架构总览](target_architecture.md)（特别是 §1「世界逻辑全蓝图化，世界外围全宿主化」）
> - [冻结接口契约](v2_frozen_contracts.md)
> - 现有实现：[SavesPage.tsx](../../web/src/components/SavesPage.tsx)、[Workbench.tsx](../../web/src/studio/Workbench.tsx)、[Atlas.tsx](../../web/src/studio/Atlas.tsx)、[cache.ts](../../web/src/cache.ts)

---

## 1. 背景与目标

Meanwhile v2 的核心理念是「**零领域硬编码内核 + 蓝图包驱动多领域**」（如 `std.time_stepped`、`packs/rpg/*`、`packs/km/*`）。但当前 Web 管理台中的世界工作台（Studio）仍停留在通用 RPC 表单阶段，暴露出三个结构性问题：

1. **领域特判开始渗入前端代码**：[Workbench.tsx](../../web/src/studio/Workbench.tsx#L28-L54) 中已经为 `std.time_stepped` 硬编码了操作标题和时钟渲染，[WorkbenchFields.tsx](../../web/src/studio/WorkbenchFields.tsx#L4-L9) 硬编码了参数标签与默认值。继续为 RPG 或 KM 写特判页面，会直接违背「换包即换领域」的架构原则。
2. **交互形态不匹配真实工作流**：工作台不是只读监控墙，用户往往需要**同时**看世界状态、查看实体/定义详情、对照提交历史、执行行动或核对创世预演 Diff、处理屏障挂起续算。目前这些元素分散在不同页面或竖向堆叠在一列中，上下文频繁丢失。
3. **缺少多包组合视图**：一个工作区通常会同时锁定多个蓝图包（例如 `std.time_stepped` + `std.spatial` + `std.narrative`），工作台需要能按锁定包自动拼装视图，同时允许工作区按需定制。

### 设计目标

以 **「IDE 式四区停靠外壳 + 中央声明式工作区」** 重构世界工作台：
- **左右下三个停靠区（Docks）**：统一承载平台内置工具窗与领域定制工具窗，每个工具窗可自由切换停靠位置（左 / 右 / 下 / 隐藏）。
- **中央工作区（Canvas）**：采用「声明式页面模板（`PageSpec`）+ 动态多实例标签页（`TabInstance` / `CanvasSession`）」模型，按领域包自动装配默认看板，并支持运行时按实体参数动态打开多个页面实例与工作区级自定义配置。
- **工作台与宿主解耦**：通过可注入的 `StudioClient` 访问工作区能力。当前只对接现有 HTTP 服务；浏览器本地引擎是远期选项，不是工作台交付前提。
- **零侵入内核**：全部能力收敛在 Layer 4（Web 前端与薄 Python 宿主），不修改 Rust 编译器、运行时及 `meanwhile.blueprint/2` 规范。

---

## 2. 能力边界与不可违背的红线

为了让复杂度长期可控，先明确「做什么」与「明确不做什么」。

### 2.1 能力边界矩阵

| 维度 | 范围内（In-Scope） | 明确不做 / 延后（Out-of-Scope） |
|---|---|---|
| **改造范围** | 仅重构进入工作区后的「世界工作台（Studio）」 | 不将工作区列表、新建工作区、分支/归档/删除（`Manage`）、资源库、个人令牌等平台级页面配置化 |
| **窗口布局** | 固定四区（左 / 右 / 下 / 中）、拖拽调整停靠区宽/高、工具窗通过菜单在 `left / right / bottom / hidden` 间切换、每个停靠区支持多标签与折叠 | 不做任意嵌套递归分屏树（如 GoldenLayout/Dockview）、不做弹出独立浏览器窗口、首期不做拖拽停靠物理交互 |
| **中央编排** | `PageSpec` + `TabInstance` + `CanvasSession`；固定、打开、关闭、按参数去重及安全恢复（§4.3）；4 种布局容器（`grid` / `split` / `stack` / `tabs`，深度 ≤ 3），`scroll` / `fill` 双高度模式，5 种数据渲染器（`stat` / `kv` / `table` / `feed` / `raw`）与独立 `form` 模块 | 不做坐标网格、所见即所得拖拽画布编辑器；首期不做 Tab 拖拽重排、分组或左右分屏对照 |
| **数据与交互** | 绑定蓝图 `query` / `view`；全局变量与实例身份参数；点击实体引用或表格行可选中、`click_set_var` 或 `click_open_page`；行级动作与工具栏快捷动作；按分支提交事件刷新可见模块，后台页懒失效 | 禁止任意 JS、动态 URL、客户端拼表 join；只允许 §4.4 规定的引用与展示格式化 |
| **配置分层** | 领域包默认配置（`studio.yaml`）→ 多包自动拼装 → 工作区级自定义覆写；与个人窗口摆放偏好（`localStorage`）物理分离 | 展示配置不进入 `meanwhile.blueprint/2`、不参与蓝图编译哈希锁定、不存入世界图存储（CAS） |
| **运行与调试** | 无配置或配置失效时，仍可用平台内置「原始执行台」访问当前会话支持的操作 | 不移除高级 JSON 输入与完整回执检查；不绕过受限执行入口 |

### 2.2 安全与语义红线

任何声明式配置都**不能**削弱 Meanwhile v2 的既有安全与一致性保证：

1. **操作需求不等于用户授权**：目标分支、修订的 `CompiledSummary` 只声明签名与 `required_perm`。实际授权由服务端认证、路由策略与运行时共同决定。配置不能授予权限、选择任意入口或将动作伪装成只读数据源。
2. **所有世界写入共用一个执行器**：工具栏、行操作、内联表单、原始台和停靠窗都是工作区级 `ActionRunner` 的入口，不各自持有事务。配置只能预填，不能自动提交、确认或续算。即使折叠了编辑控件，提交前仍须显示真实操作名、分支、作用域、目标、修订和全部实际参数，不能只显示配置提供的文案。
3. **残缺与降级结果强制显式警示**：只要 `query` / `view` 返回 `complete === false` 或非空 `degraded`，面板容器外壳必须统一展示降级/残缺警示条，配置无权隐藏该提示。
4. **静态校验与单点隔离降级**：工作台加载配置时对照 `CompiledSummary` 校验每个面板和动作引用的 `op` 及参数签名。若工作区锁定的蓝图版本缺少某个操作，仅该模块显示「配置与当前蓝图不兼容」占位卡片，不影响其他模块及整个工作台运行。
5. **只读预览不推进剧情**：新建/切换/关闭/恢复标签页、切换变量、点击实体下钻、查看时间线或图谱均只触发只读查询，绝不暗中发起写入。

### 2.3 平台执行策略与事务生命周期

`ActionRunner` 按摘要区分查询、视图和动作，调用 §5.1 的 `StudioClient` 业务方法。下表路径仅说明当前 `HttpStudioClient` 的映射，相对 `/api/v2/workspaces/{id}`，以 [执行路由](../../meanwhile/server/routers/execution.py) 和 [宿主续算规则](../../meanwhile/server/README.md) 为准：

| 类别 | 入口与限制 |
|---|---|
| query / view | `POST /query`，显式 `branch`、`at`；结果按 §4.6 分流。只有此类操作能作为 `source` 或 `options_from`。 |
| `read` / `write` 动作 | 通过 `POST /apply` 显式执行，不能因权限名是 `read` 就自动调用。 |
| `author` | `/story/author/preview` → 展示原稿、完整预演结果与实际影响 → 人工核对 → `/story/author/apply`，仅同目标、同修订、同稿、原 `approval` 与 `confirm=true` 可提交。遇屏障、缺审批或不完整预演均不可确认，不转入普通续算。 |
| `approve` | Phase 1 只展示需求并禁用。启用协作后由平台显式区分 `/collab/changes` 和 `/collab/reviews`，验证协作资格；不按动作名猜测、不回退到 `/apply`。 |
| `system_sync` / `export` / 未知权限 | `system_sync` 只供受信适配器；没有受支持入口的其他权限一律禁用并说明原因。 |

**从点击到提交**：`openAction` 在来源模块内一次解析参数并复制为独立草稿，显示来源和实际目标。缺参由用户补齐；切 Tab、关闭来源页、选择其他行或更改全局变量都不重算已有草稿。覆盖脏草稿须明确确认。首次预演或提交时冻结以下快照（仅内存；`Value` 使用协议类型）：

```ts
interface ActionInvocation {
  workspace: string
  branch: string
  lock_id: string
  expected_rev: number
  source_tab_id?: string
  scope: string
  op: string
  args: Record<string, Value>
  request_id: string
}
```

- 快照绑定当前认证会话。`request_id` 写入 `batch.request_id`，同一逻辑提交只生成一次。改稿清除预演、审批和勾选，新稿重新生成请求 ID；不把审批附到重建的请求上。修订前进、切分支/作用域、换锁或凭据失效时阻止旧稿提交，不静默抬高 `expected_rev`。异步返回的旧预演不能覆盖新稿。
- **写入中 / 结果未知 / 挂起**时所有入口禁止发起第二笔写入，允许只读浏览。执行器独立于 Tab 和停靠窗挂载；隐藏续算窗时保留可见的待处理入口。切换执行目标或离开前提示未决状态，不把事务迁移给新上下文。超时或结果不明先查原分支修订和回执；需要重试时仅使用原稿、原 ID，不自动重放。单例只约束当前前端会话，跨窗口并发仍靠服务端版本与幂等检查。
- `suspended` **不是已提交**。保留原工作区、分支、凭据与最新句柄，人工处理真实任务，`/resume` 仅提交 `continuation` 和匹配的 `payload`。下一轮只用新句柄；`retryable=true` 可更正原回复，`false` 停用句柄并核对结果。分支前进时挂起写入失效；不丢弃提示、不自动重发。刷新前提示内存状态会丢失，刷新后不重建审批、凭据或句柄。

---

## 3. 预期使用体验（UX 设计）

### 3.1 空间布局与视觉骨架

「世界工作台」是 v2 管理台的一级导航，和「资源库」「存档」共用深色顶栏、账号与当前档，不另起独立 IDE 页面。可直接从顶栏进入并选择存档，也可从存档详情带入当前工作区与分支。沿用原管理台的深色三栏与金色选中态，只展示 v2 实际提供的能力。多实例 Tab 嵌在中央内容区，切页不替换外层导航。

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ 多世界故事档案管理台   资源库   存档   [世界工作台]        当前档：钟楼   账号 │
│ [钟楼 ▾] [main ▾] 刷新  修订 4   蓝图管理   作用域 [main ▾]   自定义布局  窗口 │
├─────────────────┬──────────────────────────────────────────┬─────────────────┤
│ 变量与上下文 目录 │ [时钟总览] [蓝图图谱 ×] [原始执行台 ×] [+] │ 动作执行器 检查器 │
│ 搜索…            │                                          │                 │
│ 页面             │ 初始化时钟   安排定时事项   推进时钟        │ 操作：Advance    │
│ 变量             │                                          │ 参数表单         │
│  时钟节点 clock  │ 当前时间       下一到期事项                │ 目标核对         │
│  截止时间 100    │   5 步         task   8   取消            │                 │
│ 已锁定蓝图       │                                          │                 │
├─────────────────┴──────────────────────────────────────────┴─────────────────┤
│ 回执与投递    挂起续算    提交历史                                   执行行动 │
└──────────────────────────────────────────────────────────────────────────────┘
```

#### 交互细节约定
- **折叠与唤回**：桌面展开侧栏时不重复显示活动条，折叠后通过图标或「窗口」菜单唤回。底部默认只显示工具窗入口和当前可见执行表单的主操作，收到回执或挂起时展开。窄屏主操作跟随表单。
- **拖拽调尺寸**：左右栏初始宽度分别为 `248px` 和 `368px`，可调范围 `220px–480px`；下停靠区展开高度默认 `220px`，可调范围 `140px–50vh`。
- **工具窗自由换位**：每个工具窗标题栏右侧提供一个位置菜单按钮（`⋯` 或停靠图标），提供 4 个选项：
  - `停靠到左侧`
  - `停靠到右侧`
  - `停靠到底部`
  - `隐藏（可从右上角窗口菜单重新打开）`
- **中央多实例标签栏**：支持固定标签（`📌`，靠左排列、不可误关）、临时实例标签（带 `×` 关闭与右键/菜单固定），以及右侧 `[+]` 菜单用于新建任意已声明的 `PageSpec` 或内置页；重复打开同一页面模板与相同参数时自动激活已有标签，避免标签栏膨胀。
- **窄/宽容器自适应**：三个停靠区均声明 CSS `container-type: inline-size`。当用户把原本位于底部的宽表格工具窗移到 `280px` 宽的右侧栏时，组件自动通过 `@container (max-width: 360px)` 从多列表格切换为紧凑卡片列表，不出现横向滚动条挤压。
- **窄屏降级（`< 960px`）**：左右停靠区自动变为覆盖式抽屉（overlay drawer），底部停靠区默认收起，保证中央工作区完整可读。

### 3.2 跨区联动机制（IDE 体感的核心）

四个区域通过一个轻量的 `StudioContext` 共享实时状态，形成闭环：

```mermaid
flowchart LR
    Vars["全局上下文变量 ($scope / $actor / $clock)"]
    Select["当前选中实体 (selection: EntityRef)"]
    Open["打开页面实例 (openPage: page + params)"]
    Act["动作触发 (openAction)"]
    Bus["StudioContext 上下文总线"]
    Center["中央多实例标签区 (CanvasSession)"]
    RightAct["右侧 · 动作执行/创世预演 (单例)"]
    RightInsp["右侧 · 实体/定义检查器"]
    Bottom["底部 · 回执 / 续算 / 时间线"]
    Cache["QueryCache + 宿主变更通知"]

    Vars --> Bus
    Select --> Bus
    Open --> Bus
    Act --> Bus
    Bus -->|"驱动激活页重算 / 新建或激活 TabInstance"| Center
    Bus -->|"复制已解析的动作草稿"| RightAct
    Bus -->|"展示选中实体或蓝图定义"| RightInsp
    RightAct -->|"committed / suspended"| Bottom
    RightAct -->|"仅提交成功后失效"| Cache
    Cache -->|"激活页自动刷新，后台页标记 stale"| Center
    Cache --> Bottom
```

### 3.3 四类典型场景体验走查

#### 场景 A：步进时钟（`std.time_stepped`）——全链路闭环
1. 打开工作区，工具栏显示 `作用域=main`，左侧变量区带出 `时钟节点=clock`；中央默认打开「时钟总览」页，显示当前时间与下一到期事项。
2. 点击顶部工具栏「初始化时钟」→ 右侧「动作执行器」自动展开、预填 `clock=clock, now=0, unit=minute`；因 `Initialize` 声明 `required_perm: author`，按钮自动为「创世预演」。
3. 点击「创世预演」→ 预演 Diff 与核对勾选直接在右侧展开，**中央状态卡始终可见**；修改任一参数，预演自动失效并提示重演；核对勾选并「确认应用」后，右侧提交成功，底部回执窗记录「已提交 · 版本 2」，中央时钟卡自动从空状态刷新为 `0 步`。
4. 安排 `task` 在 `3` 触发后，点击「推进时钟」推进 `5` → 服务端返回 `suspended` 屏障任务 → 右侧/底部「挂起续算」面板自动高亮弹出，核对屏障并点击「提交回复并续算」→ 提交至版本 4，中央时钟自动刷新为 `5 步`，无需再手动切下拉框执行 `Clock` 查询。

#### 场景 B：RPG 多包组合工作区（`std.spatial` + `std.narrative` + `std.inventory`）
1. 当前分支锁定上述包，组合预设打开「叙事与场景」页，并注册 `actor_detail`。`packs/rpg/` 是目录名，匹配使用实际包 ID。
2. `$actor`、`$turn` 驱动 [TurnView(reader, turn)](../../packs/rpg/narrative/blueprint.mw#L284)、[Position(actor)](../../packs/rpg/spatial/blueprint.mw#L88) 与 [Inventory(actor)](../../packs/rpg/inventory/blueprint.mw#L191)。`reader` 显式绑定 `$actor`；变量不是授权凭据，不承诺所有查询具备相同的视角裁剪。
3. 通过 `[+]` 输入角色引用，或从实际返回角色引用的模块下钻，打开 `[角色·张三 ×]` 与 `[角色·李四 ×]`。两页独立绑定 `actor`，不改全局变量。背包行的 `item` 不能当成角色。检查器默认只显示已获准的引用信息；更多详情需显式绑定现有查询，不能由编译摘要推测实体数据。

#### 场景 C：KM / API 协作工作区（`km.api`）
1. [Terms](../../packs/km/api/blueprint.yaml#L224) 需要业务范围 `scope: str`（另设 `$termScope`，不等同于工作区 `$scope`）、`created`、`observed`。结果只有 `days/source/basis/effective`，不能据此下钻到接口定义。
2. 手动指定 `$definition` 驱动 `Readers(definition)`；也可用 `[+]` 打开多个接口详情页。若提供 `link` 与 `target`，可从 [BindingCheck](../../packs/km/api/blueprint.yaml#L322) 实际返回的 `$row.definition` 下钻。缺少输入时显示待输入状态，不构造虚拟关联。
3. `Lessons(text, current)` 独立输入检索文本与当前条款引用，不能把接口定义当作条款。`needs_search` / `needs_overlay` 显示待处理入口；已完成但不完整或降级的结果显示不可隐藏的原因提示。
4. 行操作只能唤起平台支持的执行流程；Phase 1 的审批动作显示权限与禁用原因，不能直接写入。

#### 场景 D：个性化窗口布局与定制看板
1. 用户习惯把「提交历史」放右边对照看：点底栏「提交历史」标题栏的停靠菜单 → 选「停靠到右侧」，该窗口立刻迁至右栏，下次刷新浏览器仍保持在右侧（保存在个人偏好中，不影响他人）。
2. 工作区管理员希望微调某张卡片宽度或新增一个自定义查询面板：点击右上角「自定义布局 ⚙」→ 在抽屉中编辑该工作区的 `studio` JSON/YAML，右侧实时显示对照 `CompiledSummary` 的校验结果（标出未知 `op` 或参数类型不匹配），确认保存后立即生效，也可随时一键「恢复默认配置」。

---

## 4. 核心抽象与配置契约

### 4.1 共享配置、个人布局与运行期状态

#### A. 共享领域配置（`meanwhile.studio/1`）
描述「这个领域/工作区应该有什么功能模块、有哪些页面模板、默认打开哪些标签、怎么绑定蓝图操作」：

```ts
export interface StudioConfig {
  format: 'meanwhile.studio/1'
  id: string
  title?: string
  /** 自动装配时目标分支锁须包含列出的所有包；省略则仅用于手动配置 */
  match_packs?: string[]
  /** 合并排序权重（多包自动拼装时决定默认标签页顺序，越小越靠前） */
  order?: number
  /** 工作区级全局变量声明（$scope / $branch / $revision 为内置只读隐式变量） */
  variables?: Record<string, VariableSpec>
  /** 操作与字段的友好展示名（替代原 Workbench 硬编码字典） */
  labels?: {
    ops?: Record<string, string>
    params?: Record<string, string>
  }
  /** 命名动作模板（供工具栏、表单卡、行级操作复用） */
  actions?: Record<string, ActionPreset>
  /** 可复用功能模块注册表（供中央 layout 叶子节点与左右下工具窗共同引用） */
  modules?: Record<string, ModuleSpec>
  /** 可停靠工具窗定义（可覆写内置窗默认停靠位，或声明新的领域工具窗） */
  tool_windows?: ToolWindowSpec[]
  /** 中央工作区：页面模板定义 + 默认打开标签 */
  workspace: {
    pages: Record<string, PageSpec>
    default_tabs: DefaultTabSpec[]
  }
}
```

关键子类型边界：

```ts
export type DockPosition = 'left' | 'right' | 'bottom' | 'hidden'

export interface VariableSpec {
  label: string
  type: 'ref(node)' | 'ref(edge)' | 'str' | 'int' | 'bool'
  default?: string | number | boolean
  placeholder?: string
  /** 可选：从只读查询结果填充下拉候选值 */
  options_from?: {
    op: string
    params?: Record<string, unknown>
    value_field: string
    label_field?: string
  }
}

export interface ActionPreset {
  op: string
  label?: string
  /** 字面量、"$var" 或 "$selection"；行数据另由 row_actions.bind 注入 */
  defaults?: Record<string, unknown>
  /** 仅折叠有有效默认值的编辑控件；实际提交核对区永远显示完整参数 */
  hidden_params?: string[]
}

export type ToolWindowSpec = {
  id: string
  title?: string
  icon?: string
  default_dock: DockPosition
} & (
  | { builtin: BuiltinToolWindowId; module?: never }
  | { module: string | ModuleSpec; builtin?: never }
)

export type BuiltinToolWindowId =
  | 'builtin.variables'      // 变量与上下文快捷栏
  | 'builtin.atlas_dir'      // 蓝图目录树（复用原 Atlas 左侧）
  | 'builtin.inspector'      // 实体与蓝图定义检查器（复用原 Inspector）
  | 'builtin.action_runner'  // 统一动作表单 + 创世预演（复用 WorkbenchFields + Author）
  | 'builtin.resume'         // 挂起屏障与续算（复用 WorkbenchResume）
  | 'builtin.receipts'       // 本次会话回执与投递日志
  | 'builtin.timeline'       // 分支提交历史（复用 Timeline）
  | 'builtin.raw_workbench'  // 原始通用操作台（全量操作下拉 + JSON 编辑）

/** 注册表 key 是唯一标识；无参页单例，有参页按身份参数去重 */
export type PageSpec =
  | { title: string; builtin: 'builtin.atlas' | 'builtin.raw_workbench'; layout?: never; params?: never }
  | {
      builtin?: never
      title: string
      /** 纯文本 + 身份参数占位符，如 "角色 · $actor" */
      title_template?: string
      /** 身份参数打开后不可变；无默认值即必填，不继承同名全局变量 */
      params?: Record<string, VariableSpec>
      toolbar?: string[]                  // 引用 actions 中的 key
      /** scroll：整页纵向滚动（默认）；fill：锁定中央视口高度，内部主模块各自滚动 */
      fit?: 'scroll' | 'fill'
      /** 中央布局树（最大嵌套深度 3） */
      layout: LayoutNode
    }

export interface DefaultTabSpec {
  page: string                            // 引用 workspace.pages 中的 key
  params?: Record<string, unknown>        // 静态初始参数（可为空）
  pinned?: boolean                        // 是否默认固定（固定标签靠左排列且不显示关闭按钮）
}

export interface OpenPageAction {
  page: string                            // 目标 workspace.pages 的 key
  /** 传给目标页面实例的参数，支持 "$var" / "$row.field" / "$selection" */
  bind?: Record<string, unknown>
}

export type LayoutNode =
  | {
      type: 'grid'
      columns?: number                    // 默认 12
      children: Array<LayoutChild & { span?: number }>
    }
  | {
      type: 'split'
      direction: 'horizontal' | 'vertical'
      ratios?: number[]                   // 权重比例，如 [8, 4]
      resizable?: boolean                 // 是否允许运行时拖拽分栏线
      children: LayoutChild[]
    }
  | {
      type: 'stack'
      gap?: 'sm' | 'md'
      children: LayoutChild[]
    }
  | {
      type: 'tabs'
      children: Array<{ title: string } & LayoutChild>
    }

/** 叶子节点：引用 modules 注册表中的 ID，或直接内联 ModuleSpec；也可继续嵌套容器 */
export type LayoutChild =
  | LayoutNode
  | { module: string | ModuleSpec }

export type ModuleSpec = {
  title: string
  /** 语义高度提示（仅在 scroll 模式生效，替代原始像素值） */
  size?: 'auto' | 'sm' | 'md' | 'lg'
} & (
  | {
      kind: 'query'
      source: { op: string; params?: Record<string, unknown>; auto_run?: boolean }
      viz: VizSpec
      action?: never
    }
  | { kind: 'form'; action: string | ActionPreset; source?: never; viz?: never }
)

export type FieldSpec = { field: string; label?: string } & (
  | { click_set_var?: string; click_open_page?: never }
  | { click_set_var?: never; click_open_page: OpenPageAction }
)

export type VizSpec =
  | { type: 'stat'; field: string; unit?: string; empty_text?: string }
  | { type: 'kv'; fields?: FieldSpec[] }
  | {
      type: 'table'
      columns: FieldSpec[]
      row_actions?: Array<{ label: string; action: string | ActionPreset; bind?: Record<string, unknown> }>
      empty_text?: string
    }
  | { type: 'feed'; text_field: string; title_field?: string; meta_fields?: string[] }
  | { type: 'raw' }
```

#### B. 个人布局与中央会话（独立存储）

`LayoutPrefs` 只保存窗口摆放。`CanvasSession` 是内存模型；持久化使用 §4.3 的安全投影，不存运行时 ID、标题缓存或任意 Tagged Value。

```ts
export interface TabInstance {
  /** 运行时实例 ID；去重索引见 §4.3，不用显示标题做键 */
  id: string
  /** 指向 workspace.pages 的 key */
  page: string
  /** 解析后的协议值；无参页为空对象 */
  readonly params: Readonly<Record<string, Value>>
  pinned: boolean
}

export interface CanvasSession {
  /** 当前打开的标签页实例集合（pinned 标签稳定排在左侧） */
  open_tabs: TabInstance[]
  /** 当前激活的 TabInstance.id */
  active_tab_id: string | null
}

export interface LayoutPrefs {
  version: 1
  /** 仅记录用户手动修改过的停靠位置 */
  dock_overrides: Record<string, DockPosition>
  /** 各停靠区当前激活的工具窗 ID（null 表示该停靠区已折叠） */
  active_window: Record<'left' | 'right' | 'bottom', string | null>
  /** 各停靠区拖拽后的尺寸（px） */
  sizes: { left: number; right: number; bottom: number }
}
```

### 4.2 中央工作区声明式布局模型

中央工作区采用 **「4 原语结构布局树 + 模块定义解耦」**，不引入坐标网格 `(x, y, w, h)` 或原始 CSS，确保手写 YAML/JSON 可读、Git diff 干净且窄空间自动适配。

#### 4 个布局容器原语（最大嵌套深度 ≤ 3）
- **`grid`**：默认 12 列流式网格，子项 `span` 不超过实际列数，适合指标行或同构卡片矩阵；
- **`split`**：按权重比例（`ratios`）水平或垂直切分空间，适合「左主右从 / 上表下详情」的非对称布局；
- **`stack`**：纵向自然堆叠，常放进 `split` 的某一列里上下叠放多个卡片；
- **`tabs`**：局部子标签容器，在有限区域内切换互斥模块，避免整页拉长。

#### 两种高度模式与容器自适应
- **`fit: 'scroll'`（默认）**：中央工作区整页垂直滚动，各模块按 `size: 'auto' | 'sm' | 'md' | 'lg'` 控制自身最大高度并内部滚动；
- **`fit: 'fill'`**：锁定中央视口 100% 高度，`split` / `stack` 中的主模块（如叙事流、长表格）各自独立滚动，旁侧状态卡与表单常驻视野；
- **容器宽度自动降级**：中央区域声明 `container-type: inline-size`；当左右边栏同时打开导致中央宽度 `< 720px` 时，`split(horizontal)` 自动退化为纵向 `stack`，`grid` 窄卡片自动放大跨度。

#### 声明示例：RPG 固定看板与角色页、KM 绑定表与接口下钻

```yaml
# 示例 1：RPG 工作区（固定主叙事页 + 可多实例打开的角色详情模板）
format: meanwhile.studio/1
id: rpg.dashboard
match_packs: [std.narrative, std.spatial, std.inventory]
variables:
  actor: { label: 视角角色, type: ref(node) }
  turn: { label: 回合, type: ref(node) }
modules:
  turn_feed:
    kind: query
    title: 叙事
    source: { op: std.narrative.TurnView, params: { reader: $actor, turn: $turn } }
    viz: { type: feed, text_field: text, title_field: speaker }
  position_card:
    kind: query
    title: 位置
    source: { op: std.spatial.Position, params: { actor: $actor } }
    viz: { type: kv, fields: [{ field: scene }, { field: anchor }] }
  move_form:
    kind: form
    title: 移动
    action: { op: std.spatial.Move, defaults: { actor: $actor } }
  inventory_table:
    kind: query
    title: 背包
    source: { op: std.inventory.Inventory, params: { actor: $actor } }
    viz: { type: table, columns: [{ field: item }, { field: name }] }
workspace:
  default_tabs:
    - { page: narrative, pinned: true }
  pages:
    narrative:
      title: 叙事与场景
      fit: fill
      layout:
        type: split
        direction: horizontal
        ratios: [8, 4]
        children:
          - module: turn_feed
          - type: stack
            children:
              - module: position_card
              - type: tabs
                children:
                  - { title: 移动, module: move_form }
                  - { title: 背包, module: inventory_table }
    actor_detail:
      title: 角色详情
      title_template: "角色 · $actor"
      params:
        actor: { label: 角色, type: ref(node) }
      fit: scroll
      layout:
        type: split
        direction: horizontal
        ratios: [6, 6]
        children:
          - module: position_card
          - module: inventory_table
```

```yaml
# 示例 2：从实际绑定行下钻到独立的接口详情页
format: meanwhile.studio/1
id: km.dashboard
match_packs: [km.api]
variables:
  link: { label: 绑定边, type: ref(edge) }
  target: { label: 目标定义, type: ref(node) }
modules:
  bindings:
    kind: query
    title: 绑定核对
    source: { op: km.api.BindingCheck, params: { link: $link, target: $target } }
    viz:
      type: table
      columns:
        - field: definition
          click_open_page: { page: api_detail, bind: { definition: $row.definition } }
        - { field: call }
        - { field: wireConflict }
  readers:
    kind: query
    title: 调用方
    source: { op: km.api.Readers, params: { definition: $definition } }
    viz: { type: table, columns: [{ field: application }, { field: site }] }
workspace:
  default_tabs:
    - { page: api_overview, pinned: true }
  pages:
    api_overview:
      title: 接口总览
      layout: { type: stack, children: [{ module: bindings }] }
    api_detail:
      title: 接口详情
      title_template: "接口 · $definition"
      params:
        definition: { label: 接口定义, type: ref(node) }
      layout: { type: stack, children: [{ module: readers }] }
```

模块可以复用，但绑定环境取决于挂载点。停靠窗只读全局变量和显式选中项，不隐式借用当前 Tab 参数。例如 `position_card` 可同时用于全局角色和详情页；上述 `readers` 仅在声明 `definition` 的详情页内有完整输入。

### 4.3 动态多实例标签与会话运行规则

#### 打开与关闭

1. `[+]`、下钻、默认页和恢复共用 `openPage`。先解析来源 `bind`，再按目标模板补默认值、拒绝多余键，并用 [buildArgs](../../web/src/studio/workbenchValues.ts) 的类型规则转为协议值。缺必填参数时交互入口弹出输入窗，取消不建页；错误的默认页跳过并告警，恢复项不得自动借用全局值。
2. 在当前会话中，实例键为 `canonical([限定页面名, 已解析身份参数])`，无参页参数为 `{}`。规范化递归排序对象键，保留数组顺序、类型标签、引用来源、scope、kind、ID 和精确数值，不取展示字符串。相同键仅激活，保持固定状态和草稿；身份改变须另开页。默认页重复时首次有效声明决定位置和固定状态。
3. 固定移至固定区末尾，取消固定移至普通区开头。固定页先取消固定再关闭；关闭脏表单前确认，取消则保留。关闭当前页激活右邻、无右邻取左邻；关闭后台页不抢焦点。最后一页关闭后 `active_tab_id=null`，展示空态和 `[+]`。标签溢出支持滚动、全部标签列表和键盘切换。
4. 切页卸载不可见组件及订阅。滚动、局部 `tabs`、排序、筛选、选中行和内联表单草稿按「会话 + 实例 ID + 布局节点路径」存在内存，不参与去重；关闭时释放。执行器和待处理任务另有所有者（§2.3、§4.6），不随页面卸载。

#### 持久化与隔离

| 数据 | 范围与规则 |
|---|---|
| `LayoutPrefs` | `localStorage`，按服务来源、`/me` 的 `principal`、工作区 ID 和格式版本隔离；仅窗口 ID、位置、尺寸。重置布局不清事务。 |
| 打开集合 | 每个浏览器标签独立的 `sessionStorage`，按上述身份再区分分支、作用域和可用的工作区实例标识。只保存格式版本、允许恢复的页面 key、顺序、固定标记和活动位置，不跨窗口同步焦点。 |
| 参数页 | Phase 1 没有可靠实例标识，只恢复无参页；参数页仅留模板入口，原位置提示重新输入，不存实体值。Phase 2 有实例标识时，只有用户明确选择记住、且平台判定允许的非敏感身份参数才可随集合恢复，默认仍不保存。 |
| 其他数据 | 不落盘：原始查询行、动态标题、临时引用、筛选与草稿、审批、令牌、句柄。实例去重键可能含参数，禁止当持久化 ID。浏览器存储不是授权依据。 |

首次无记录或记录整体损坏时按 `default_tabs` 初始化；**已保存的空集合保持为空**。先核验身份、分支、锁和配置，再逐项校验模板、签名与值，重算标题；失效项显示可关闭提示，不发查询。恢复活动页失败则选首个有效页。存储不可用时退回内存。退出、换账号或删除工作区时清理对应会话、缓存和未决状态，旧响应不得写入新会话。同名重建不能凭名称、`lock_id`、修订或 `delete_token` 恢复实体绑定。

切换分支或作用域先处理 §2.3 的未决操作，再切换会话，清除选中项和旧上下文草稿，绝不改写已绑定引用的 scope。换锁或配置更新时重新验证已开实例，移除失效绑定、隔离不兼容模块，旧预演不得转移到新定义。历史修订仅显示只读图谱，不读写分支头会话。

### 4.4 插值与表达式边界

为了避免配置退化为难维护的脚本语言，插值语法严格限制为 **4 种纯路径引用**（无运算符、无函数调用、无 `eval`）：
- `$scope` / `$branch` / `$revision`：当前工作区隐式上下文（始终取全局值，不可被 Tab 参数覆盖）；
- `$<varName>`：页面声明过的身份参数始终遮蔽同名全局变量，未绑定时等输入；只有未声明的名字才在全局查找。全局变量不随 Tab 切换；
- `$selection`：当前在工作台选中的 `EntityRef`；
- `$row.<field>`：仅在 `table.row_actions.bind` 与 `click_open_page.bind` 中有效，直接透传该单元格保留的原始 Tagged `Value`（避免 `ref` / `decimal` / `rational` 经字符串往返丢失类型与精度）。

`scope/branch/revision/selection/row` 为变量与页面参数保留名。绑定引用必须占整个值，只有标题可嵌入身份参数作为纯文本。`kv` 的行指当前记录；缺字段或类型不符时禁用入口并说明原因。行 `bind` 覆盖动作 `defaults` 后再做类型检查。`click_set_var` 只写已声明的全局变量，不改实例身份；同一点击不能同时设置变量和打开页面。全局候选查询不能依赖页面参数，循环依赖须报错。

### 4.5 多包组合装配与优先级规则

**装配基准**：沿用 [SavesPage](../../web/src/components/SavesPage.tsx) 的目标快照。对同一 `workspace + branch + at` 读取 `/blueprints` 的 `lock.packages`、`lock_id` 与 `/studio` 的摘要；`P` 为该锁的全部包 ID（含依赖）。[工作区详情的 packs](../../meanwhile/apps/core/local.py#L266-L278) 仅对应 `main`，不能替代目标锁。修订或锁不一致时先重新获取，不展示混合快照。普通提交不换锁时只刷新数据；换锁、切分支或配置变化才重新解析配置。历史图谱按历史锁只读展示。

1. **选择来源**：工作区自定义配置是完整替换，不与包配置隐式深合并。无覆写时只选显式声明非空 `match_packs` 且为 `P` 子集的预设；按 `(order ?? 0, 配置 id)` 升序，以同一规则拼接 `default_tabs`，经 §4.3 去重。排序不是覆盖权限。
2. **限定名**：`actions`、`modules`、`workspace.pages`、自定义工具窗按 `配置ID:局部名` 注册，源 ID 和局部名不得含 `:`。先在来源配置内展开局部短名，跨配置必须使用限定名。所有引用（包括默认页、工具栏、下钻、工具窗）一并解析；蓝图 `op` 保留实际全名。重复配置 ID、重复键和悬空引用报错并隔离相关项，不允许后来者替换已绑定动作。
3. **共享键**：`variables` 是显式全局声明；同名变量及 `labels` 的同一映射项仅在定义完全一致时合并。冲突变量及依赖项不可用，冲突文案回退真实名称，诊断标明来源。校验每个挂载点可用的变量、操作类别、参数签名和布局深度；摘要没有返回字段类型，数据到达后仍需检查实际字段。
4. **平台保底**：`builtin.*` 保留。自定义配置不得替换或删除内置页 `builtin.atlas`、`builtin.raw_workbench` 与内置工具窗。内置工具窗只接受对应 ID 的默认位置调整，不得重绑实现。平台在所有来源装配后补齐入口，原始台与停靠窗共用同一执行器。无可用配置时默认打开原始台和图谱，右侧检查器、底部时间线；已有合法空会话仍按 §4.3 处理。

### 4.6 查询生命周期、缓存与数据适配

`studioData.ts` 为看板、工具窗、下拉候选和原始台统一处理 [QueryOutcome](../../meanwhile/contracts/protocol.py#L302-L325)。请求前校验操作类别与参数；`auto_run` 默认开启，仅在模块可见、输入齐全且无相同待处理任务时生效。

| 状态 | 行为 |
|---|---|
| `idle` / `loading` / `error` | 前端状态。缺参、等待手动运行、加载、失败分别展示，均非空结果。 |
| `done` | 校验返回修订与请求一致，只有此时读取 `data`。先展示 `complete=false` 或非空 `degraded` 警示，再处理空态、行化和渲染，原始值可查。 |
| `needs_search` / `needs_overlay` | 保留原查询身份、修订、凭据、最新句柄和 `requests`，显示待补资料入口，不自动授权、回复或降为空表。用户核对授权后在续算窗按请求提供对应 `payload`；无法提供时明确说明缺口。 |

只读待处理任务按查询身份独立管理，可并存，不占用写入槽。多个消费者共享同一待处理任务，只允许一次在途续算；切页、缓存淘汰、SSE 重连均不重复发起。同样叫「续算窗」的界面只提供任务入口，不能用新任务覆盖已有句柄。查询续算沿用原修订，旧结果不得覆盖新修订；可标记为历史结果或显式放弃。换凭据不得继续使用旧句柄。退出或切换前提示仍在等待的任务。

**缓存键与失效**：复用每个认证会话独立的 [QueryCache](../../web/src/cache.ts)，`Key.workspace/branch/revision/lock` 绑定实际快照，`resource` 编码 `canonical([查询模式, op, 已解析协议参数, 其他影响结果的输入])`。显式包含影响请求的 scope、预算和覆盖批次等；临时组件沿用同修订 `expected_lock_id` 规则。不能只按操作名、模块 ID 或 Tab ID 区分。相同输入可跨页共享，不同实体、分支和修订不得串用。

- 复用 [commits](../../web/src/resources.ts#L45) 的 `workspace.commit`、`collab.changes`、`collab.reviews`。本地成功与 SSE 先刷新目标分支头并合并重复通知，再用新修订构造查询键，不能在旧 `at` 上反复刷新。重连也需校准分支头。无订阅的后台页只标记过期；激活页、可见工具窗按需重算。缓存命中同一新快照时无需再查。
- 旧请求迟到时按原键隔离；删除工作区、切换账号清理缓存。失效与重连不得触发写入、预演或自动续算。

**仅处理 `done.data`**：按 [Tagged Value](../../web/src/studio/workbenchValues.ts) 解码，显示值不用于回填参数。
- **行化（`toRows`）**：
  - `list` of `map` → 多行记录（供 `table` / `feed` 使用，`stat` / `kv` 取首行）；
  - 空列表 → 零行；其他列表按元素生成 `{ value }`，嵌套值保留原结构，字段不适配时提示并提供 `raw`；
  - 单个 `map` → 单行记录；
  - 标量 `Value` → 单行 `{ value }`；
- **双态保留**：每个字段同时保留 `{ raw: Value, display: string, ref?: EntityRef }`：
  - `display` 用于界面展示（`decimal` / `rational` 格式化为人类可读数值，`ref` 渲染为可点击实体芯片）；
  - `raw` 用于传递给 `row_actions`、`click_set_var` 或 `click_open_page`，保证与 `buildArgs()` 无缝衔接。

---

## 5. 与现有架构的集成方式

### 5.1 前端模块重构（`web/src/studio/`）

#### 工作台与宿主的最小接口（Phase 1A）

在 Studio 入口按当前认证会话注入 `StudioClient`。画布、工具窗、原始台和 `ActionRunner` 只依赖业务方法及结果，不直接使用 `fetch`、生成 SDK、路由常量、HTTP 状态码或 SSE。登录、工作区管理等平台页面不纳入此次抽象。

| 接口 | 约定 |
|---|---|
| `snapshot(target)` | 按工作区、分支和指定修订读取一致的锁、包集合、作用域与编译摘要。可复用入口已核验的快照，不新增聚合 API。 |
| `query`、`apply`、`resume` | 异步返回现有协议结果，保留 Tagged Value、修订、挂起任务和降级信息。只读加载支持 `AbortSignal`；中断等待不等于写入回滚。 |
| `authorPreview`、`authorApply` | 分开调用，沿用 §2.3 的原稿核对与审批流程，适配器不得代为确认。 |
| `timeline` | 按工作区、分支和游标分页，返回记录及下一游标。 |
| `subscribe(listener)` | 返回取消订阅函数。按会话传递变更范围和重连后的重新校准通知；由缓存层统一消费，不按 Tab 建连接。 |
| `capabilities: StudioCapabilities` | 只读声明当前用到的可选能力（首期为时间线、创世预演与确认流程）。不支持时禁用相应入口并说明原因。能力表示宿主能提供什么，不表示用户有权限；不由配置覆写。 |

首期 `HttpStudioClient` 复用生成的请求与结果类型、[会话 SDK 和现有 SSE 连接](../../web/src/session.tsx)；沿用 §4.6 的 `QueryCache`，同一事件只失效一次。传给上层的错误保留 `code`、`written`、`context.retryable` 等执行语义；无可靠回执的写入按结果未知处理。认证凭据留在宿主适配层。Phase 2 再按 §5.2 增加配置读写方法，首期不做占位实现。

**远期边界**：若以后在 Web Worker 中运行 Rust/WASM，可增加另一种客户端实现，沿用工作台业务接口而无需模拟 HTTP。该接口不是 Rust 六入口 ABI，也不把服务端的可信审批或多人隔离保证转移给浏览器。当前不新增 WASM crate、Worker 协议、本地存档、检索替代方案或运行模式开关；UI 不按 `isWasm` 分支。

#### 模块分工

保留现有协议、表单转换、回执与图谱逻辑，按职责拆分：

| 模块 | 职责 | 对现有代码的影响 |
|---|---|---|
| `studio/client.ts` & `studio/httpClient.ts` | 定义 `StudioClient`、`StudioCapabilities`；将现有 SDK 调用和会话通知适配为工作台业务接口 | 新增，仅 HTTP 实现 |
| `studio/schema.ts` | `StudioConfig` / `PageSpec` / `CanvasSession` / `LayoutPrefs` 类型、两级插值解析、去重键与对照 `CompiledSummary` 的静态校验器 | 新增 |
| `studio/context.tsx` | `StudioContext`（目标快照、全局变量、选中实体、`openPage` 调度、执行器与任务入口） | 新增 |
| `studio/studioData.ts` | 查询身份、结果分流、只读待处理任务、行化和原值保留；对接 `useResource` 和 `QueryCache` | 新增 |
| `studio/IdeShell.tsx` | 四区停靠外壳、活动栏、拖拽调尺寸、工具窗换位菜单、`localStorage` 偏好同步 | 新增 |
| `studio/Canvas.tsx` & `studio/widgets/*` | 多实例标签、安全恢复、局部状态、4 种布局容器、5 种数据渲染器与独立表单，共用降级警示外壳 | 新增 |
| `studio/ActionRunner.tsx` | 从 [Workbench.tsx](../../web/src/studio/Workbench.tsx) 抽离动作执行、创世预演（[Author.tsx](../../web/src/studio/Author.tsx)）与续算（[WorkbenchResume.tsx](../../web/src/studio/WorkbenchResume.tsx)） | 抽离复用，**删除 `Workbench.tsx` 中 `std.time_stepped` 硬编码** |
| `studio/Atlas.tsx` & `Inspector.tsx` | 拆出可独立停靠的 `AtlasDirectory` 工具窗，中央继续渲染 `AtlasGraph`，`Inspector` 升级为同时支持「蓝图定义」与「实体引用」检查 | 小幅解耦 |
| `studio/presets/*` | 首批领域预设配置（`std.time_stepped`、RPG 基础包、KM 基础包） | 新增（Phase 2 可下沉至各包 `studio.yaml`） |

### 5.2 后端增量设计（Phase 2，薄宿主层）

以下为拟新增管理面契约，不是现有 API。Rust 层零改动。

1. **旁路资产**：`packs/*/*/studio.yaml` 可与 `blueprint.yaml` 或 `blueprint.mw` 同目录。[read_packs](../../meanwhile/apps/core/local.py#L31) 不变；宿主安全解析 YAML，拒绝重复键、自定义标签和超限输入，按 Pydantic Schema 校验。宿主与前端用相同组合测试向量。无效包配置单独告警，不能阻止打开工作区。
2. **实例与配置**：[LocalWorkspaces](../../meanwhile/apps/core/local.py#L160) 为工作区提供非秘密、不随提交变化的 `instance_id`，新建、复制、恢复到新目标或同名重建均生成新值。旧工作区未具备可靠标识时按 §4.3 保守恢复，不在 GET 中写入。`studio.json` 是整个工作区共享的完整覆写，不归入世界图、世界修订或蓝图锁。配置编辑器保存前提示影响所有分支，各分支分别校验兼容性。
3. **管理接口**：在 [workspaces.py](../../meanwhile/server/routers/workspaces.py) 注册 `manage` 策略，沿用冻结的 HTTP 与错误信封。下列字段表示业务载荷：
   - `GET /api/v2/workspaces/{id}/studio-config?branch=…&at=…`：返回 `{ instance_id, branch, at, lock_id, config_revision, source, configs: StudioConfig[], warnings }`。`custom` 返回单份源配置，`composed` 返回按目标锁选中并排序的源配置列表，`fallback` 为空列表。客户端按 §4.5 解析一次；不能把已限定名的注册表当成新源配置再次拼装。历史 `at` 仅决定蓝图基准，不提供历史 UI 配置快照。
   - `PUT /api/v2/workspaces/{id}/studio-config`：`{ branch, expected_lock_id, expected_config_revision, config: StudioConfig | null }`；只针对分支头校验，`null` 清除覆写。编辑组合配置时先导出单份等价源配置，生成无冲突局部名并重写内部引用；预览与保存均校验同一稿。无效稿拒绝写入。
4. **并发与通知**：`config_revision` 是绑定工作区实例的独立版本，保存和重置都推进，不能用世界修订替代。在同一写锁内核验目标锁、配置版本、配额，并用 [publish](../../meanwhile/apps/core/local.py#L76) 原子替换（重置保留版本）；冲突返回版本错误，请求方重读后再编辑。成功后返回新配置版本并发布 `workspace.studio`，沿用现有 SSE 字段类型，不伪造世界提交。该主题按工作区而非分支失效，所有打开分支重读各自配置，不同步个人 Tab 焦点。
5. **协议生成**：Phase 2 以 Pydantic / OpenAPI 为准，在已安装扩展的环境先 `npm --prefix web ci`，再 `python3 tools/codegen.py --write` 和 `--check`；不手改生成物。

---

## 6. 兼容性与分期实施路线

### 6.1 现有 E2E 与用户流程兼容策略

查看 [web/e2e/studio.spec.ts](../../web/e2e/studio.spec.ts#L21-L57)，现有端到端测试覆盖了 `std.time_stepped` 的完整创世预演、定时事项挂起续算、查询与蓝图检索。重构时须保证：
- 在工作台内保留完整的「原始执行台」能力及相同的可访问性标签（`操作`、`创世预演`、`确认应用`、`执行行动`、`提交回复并续算`、`蓝图图谱`、`搜索蓝图定义`）；
- 原用例假设进入工作台立即出现操作选择器。默认看板上线后显式从 `[+]` 打开「原始执行台」和「蓝图图谱」，在对应区域内定位字段，避免同名控件误命中。保留改稿失效、确认、版本、完整回执、查询值和图谱搜索断言；另测不经原始台的看板闭环。
- 单元测试覆盖纯解析、状态转换和键计算；端到端使用真实临时服务和合成工作区，覆盖下方交互路径。每个前端里程碑运行 `npm --prefix web test` 和 `npm --prefix web run e2e`。

### 6.2 分期落地计划

| 阶段 | 交付内容 | 验收标准 |
|---|---|---|
| **1A：执行与数据基础** | 保留旧 UI，注入 `StudioClient` 与能力声明，仅实现 `HttpStudioClient`；抽离 `ActionRunner`、权限策略、参数快照、查询状态与缓存身份 | 可用测试替身验证宿主边界；真实 HTTP 执行、预演、续算、查询 E2E 不退化；待处理查询不占写入槽 |
| **1B：IDE 外壳** | `IdeShell`、四区、折叠、尺寸、停靠菜单、布局偏好 | 原始台与图谱可访问，工具窗换位后刷新保留，隐藏窗口不丢任务 |
| **1C：中央多实例引擎** | `StudioContext`、`openPage`、身份与局部状态、懒失效、安全恢复 | 多实例独立，固定及关闭行为确定；刷新保留安全集合，参数页需重新输入 |
| **1D：声明式看板** | 4 种容器、5 种数据渲染器、表单、装配校验；移除 `Workbench.tsx` / `WorkbenchFields.tsx` 的领域特判 | 依次验证时钟初始化/推进/续算/自动刷新、RPG 多实例和 KM 下钻及查询待处理；1A–1D 均零后端改动 |
| **Phase 2：包级 Sidecar + 工作区级持久化** | 1. 宿主支持扫描 `packs/*/*/studio.yaml` 并按锁定包自动拼装<br>2. 新增 `GET/PUT /api/v2/workspaces/{id}/studio-config` 并执行 `codegen.py --write`<br>3. 工作台右上角新增「配置编辑器（JSON/YAML + 实时校验 + 恢复默认）」抽屉 | 修改工作区配置可持久保存并通过 SSE 同步至其他标签页；非法配置与失效页面模板被清晰拦截/兜底且不影响原工作台可用性 |
| **Phase 3：按需演进（根据真实使用反馈决定）** | 1. 结合 RPG / KM 实际看板需求，在对应蓝图包补齐必要的实体列表 `queries`（支撑下拉候选、主表浏览与左侧运行态实体导航一键开页）<br>2. 新增 `graph` 关系图模块（复用 `AtlasGraph` 渲染能力）<br>3. 视需要补充 Tab 拖拽排序、轻量拖拽排布或工坊包随带 `studio.yaml` 打包规范 | 满足复杂领域（如多实体关系网、审批看板）的完整日常运维需求 |

---

## 7. 关键验收用例

以下是实施验收要求，非已通过的测试记录。

| 编号 | 场景 | 必须观察到的结果 |
|---|---|---|
| T01 | 同模板分别打开张三、李四 | 查询参数、显示数据、滚动、局部标签和表单草稿互不污染 |
| T02 | ID 字符串和等价的同作用域 Tagged ref 重复打开 | 只激活原实例；不同作用域引用不合并；同查询可跨模块共享 |
| T03 | 改全局角色，再打开缺 `actor` 的详情页 | 旧实例不变；新页要求输入，取消不建页 |
| T04 | 张三预演后切到李四，再改执行参数 | 切页不改变执行目标；改稿清空审批和勾选，迟到预演不可确认 |
| T05 | 后台页收到普通或协作提交事件 | 后台不新发请求；可见页读取新修订，本地回执与 SSE 不重复刷新 |
| T06 | 切回过期页、模拟断线重连和旧响应迟到 | 以最新分支头按需加载，旧结果不覆盖新结果 |
| T07 | 写入挂起后关闭来源 Tab、隐藏续算窗 | 可找回任务；阻止第二笔写入，允许只读；更正回复及下一轮句柄遵守协议 |
| T08 | 切到包集合不同的分支，再看历史锁 | 按目标 `lock.packages` 装配；不复用旧草稿或审批，历史图谱只读 |
| T09 | 同浏览器换账号打开同名工作区，或删除后同名重建 | 不展示旧标题、引用、草稿或结果，不用旧参数发起查询 |
| T10 | 两个查询分别需要检索和临时覆盖 | 分别待处理，不误报空表，不自动回复，不覆盖挂起写入；完成后显示降级警示 |
| T11 | 两包声明同名动作，另造冲突 ID | 局部名解析至各自操作；冲突拒绝或隔离，绝不按排序替换 |
| T12 | 自定义配置缺内置页、企图隐藏真实写入参数或自动调用动作 | 平台入口可达；提交前完整核对；动作不能成为数据源，受限权限无旁路 |
| T13 | 蓝图升级移除查询，或配置删除已开页 | 不兼容项局部提示，其他页面可用，原始台可打开 |
| T14 | 提交超时或结果未知 | 保留原稿及请求 ID；不自动重放或换 ID 重试 |
| T15 | 固定、取消固定、关闭脏页、关闭最后一页并刷新 | 取消关闭保留草稿；空集合不重开默认页；两个浏览器窗口不争抢焦点 |
| T16 | 刷新含实体的会话，浏览器存储损坏或禁用 | Phase 1 需重新绑定，不落盘业务值；无法恢复时仍可打开内置页 |
| T17 | Phase 2 两窗口跨分支同时保存与重置 | 旧版本写入被拒；成功后各分支重读配置，不推进世界修订；同名重建后旧版本不可用 |
| T18 | Phase 1A 单元测试注入不提供创世能力的 `StudioClient` 替身，模拟查询、挂起和变更通知 | 不发 HTTP 即可验证展示、续算与缓存失效；创世入口禁用且不回退普通写入；切页不重复订阅，会话释放时取消订阅 |
