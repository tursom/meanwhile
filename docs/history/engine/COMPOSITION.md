# 组合实体：部件、槽位与归属

按[类型化时序属性图变换](GRAPH_REWRITES.md)实现。**组合只存 `graph.edges` 中的 `composition.HasPart`**，不接受 `graph.mounts`，不生成 `core.HasPart`。下文 YAML 是配置或回合片段，未包含其他必填字段。部件名称和属性由世界、故事或类型包声明。

## 一次交互

安娜说左眼发涩。仅出现一次的描写留在正文；只需跨回合记住一个整体感受时，现有 `extensions.eye_strain` 已够用。若左右眼要独立变化、被查询或参与计算，才启用组合。

```text
character:anna
  left_eye  左眼 → node:eye_a  anatomy.Eye  strain=40  redness=12
  right_eye 右眼 → node:eye_b  anatomy.Eye  strain=10  redness=0
```

`anatomy.Eye` 是类型，`left_eye` 是父实体内的槽位，`node:eye_a` 是实例。左、右是安装位置，不是两套类型。`strain` 是实例属性，不在人物上再存一份。将 `eye_a` 换到另一位置，数值跟实例走，位置标签不跟着走。

安娜休息后，叙述者只改左眼，沿用已有图属性操作：

```yaml
graph:
  property_edits:
    node:eye_a:
      strain: {decrease: 10}
```

结果：安娜看到「左眼 · 酸涩度 30/100」，右眼仍是 10。另一人即使看得见安娜，也不能直接读出她的主观感受。若能观察到眼红，可显示「左眼 · 发红程度 12/100」。眼红不由酸涩度自动推断，二者是否联动由领域规则决定。

## 核心模型

复用图节点、属性、组件、规则、时钟和时间线。只新增两种概念：**槽位定义**约束父实体允许装什么；**挂接记录**确定哪个实例装在哪里。组合是世界图中的一片有根森林，普通图边可以跨树、成环，不获得组合语义。

| 概念 | 唯一事实来源 | 不负责的事情 |
|---|---|---|
| 节点类型 | `definitions.nodes`，增加 `role: part` 标记 | 不指定属于哪个实例 |
| 槽位 | `definitions.archetypes` 或 `definitions.nodes` 中的 `slots` | 不保存当前状态 |
| 部件实例 | `graph.nodes[id]`，沿用节点属性和 `components['node:…']` | 不保存父路径或反向列表 |
| 组合关系 | `graph.edges[id]` 中的 `composition.HasPart`，父 → 部件 | 不复用场景专用的 `core.PartOf` |
| 查询索引 | `composition.Forest` 按当前快照重建父指针、槽位占用 | 不写入快照，不跨分支缓存 |

首版父引用接受 `character:`、`node:`，其中部件也能作为父节点。现有 `item:` 和 `scene:` 还没有实例类型或原型选择机制，待它们有明确的槽位来源再开放，不用任意字符串穿透契约。部件不是新的可接管角色，没有独立控制权、位置或背包。

### 声明和初始化

开头的 `anatomy.Eye` 是假想的领域类型。以下故事配置改用 `story.*`，无需修改标准库。选用原型时同时声明故事需要的其他能力，不继承旧原型。

```yaml
definitions:
  properties:
    story.strain: {type: std.Percentage, label: 酸涩度, audience: self}
    story.redness: {type: std.Percentage, label: 发红程度, audience: observable}
  nodes:
    story.Eye:
      role: part
      properties: {strain: story.strain, redness: story.redness}
  archetypes:
    story.Observer:
      capabilities: [spatial.Located, perception.Local]
      slots:
        left_eye:  {label: 左眼, accepts: [story.Eye], exposure: observable}
        right_eye: {label: 右眼, accepts: [story.Eye], exposure: observable}
cast_archetypes: {anna: story.Observer}
```

也可用原有的顶层 `archetypes`，不要两处重名。Python SDK 示例：

```python
from type_system.sdk import Module

m = Module('device', '1.0.0')
motor = m.node('Motor', role='part')
slots = {'drive': {'label': '驱动', 'accepts': [motor]}}
m.node('Vehicle', slots=slots)
m.archetype('Robot', slots=slots)
package = m.compile()
```

只接受展开的 `slots`，复用可在 SDK 端共享字典，不另设 `slot_groups` 表。每父最多 64 槽，`accepts` 为 1 至 64 个不重复的已声明部件类型。支持前向引用与递归类型。跨包须显式 `requires`；`types describe` 可查声明和依赖。选用原型只授予槽位，不批量创建实例。

```yaml
# 起点或回合片段：第一次需要独立状态时实体化
graph:
  nodes:
    eye_a: {type: story.Eye, properties: {strain: 40, redness: 12}}
    eye_b: {type: story.Eye, properties: {strain: 10, redness: 0}}
  edges:
    mount_a: {type: composition.HasPart, source: 'character:anna', target: 'node:eye_a', properties: {slot: left_eye}}
    mount_b: {type: composition.HasPart, source: 'character:anna', target: 'node:eye_b', properties: {slot: right_eye}}
```

沿用节点字段完整性规则，不能为凑齐必填值把未知量写成 0。若只追踪酸涩度，可将 `redness` 等可选指标放进另行挂载的组件；也可定义只含 `strain` 的部件类型并加入槽位的 `accepts`。已有图标量契约不放宽为随意嵌套对象，容量资源继续使用组件。

### 身份与操作

- 一个部件恰有一个父实体，一个 `(parent, slot)` 至多有一个部件。每个父实例可以重复使用同一份类型与槽位定义。多个使用者共享一台设备，用普通图边表达使用权，不授予多个组合父级。
- 多层结构按槽位逐级寻址，例如 `node:vehicle → drive → motor`。路径用于查询和视图；写入、期限、定时器、强引用都绑定实例 ID。提供查询 `graph parts character:anna`，返回槽位路径、节点引用与类型；叙述者随后用 `graph properties node:eye_a` 查值。任何路径快捷写法都必须先在同一版本解析为实例引用。
- 初次实体化允许同轮新节点和新结构边。已有组合边禁止整条替换、置空、属性编辑、挂组件和定时写入。禁止自挂、循环、重复占位、跨档引用、类型不符和游离部件。实际归属深度上限 16 条边，仍计入全图预算。
- 首版允许空槽，但不区分「未追踪」和「确认缺失」。需要确认缺失时使用显式领域事实，不能从空槽反推。部件离开原宿主而要继续存在，必须在同轮挂接到另一个接受它的宿主，如维修架。独立可拿取物件仍走物品系统。
- 换件要使用新 ID。禁止原地改写部件类型或借整条替换绕过属性写权限。槽位视图立即显示新部件；旧实例的状态、指向它的关系和计时器不会转移给新实例。

### 有序动作

以下均为 `actions` 的单项。动作按序执行，单个动作完成时必须已有合法森林。不能用两次移动穿过重复占位状态，请用 `Swap`。

| `type` | `roles` | `params` |
|---|---|---|
| `composition.Attach` | `parent`、`part`（新 `node:` 引用） | `slot`、已登记的 `type`、初始 `properties`（默认 `{}`）、可选结构边 ID `edge`（默认动作 ID，不带 `edge:`） |
| `composition.Move` | `parent`（目的父级）、`part` | `slot`（空槽） |
| `composition.Swap` | `a`、`b`（两个部件引用，可跨父级） | `{}` |
| `composition.Delete` | `part` | `{}`；删除其子树，单次最多删除 64 个节点与边合计 |

```yaml
actions:
  - {id: swap, type: composition.Swap, roles: {a: 'node:eye_a', b: 'node:eye_b'}, params: {}}
```

移动和交换保留随部件绑定的结构边 ID。每项效果为 `{part, before, after}`，位置是 `{edge, parent, slot}`，新建的 `before` 或删除的 `after` 为 `null`。例如在上述交换后的下一回合换掉左眼：

```yaml
actions:
  - {id: remove_b, type: composition.Delete, roles: {part: 'node:eye_b'}, params: {}}
  - id: mount_c
    type: composition.Attach
    roles: {parent: 'character:anna', part: 'node:eye_c'}
    params: {slot: left_eye, type: story.Eye, properties: {strain: 20, redness: 3}}
```

`graph parts character:anna` 是叙述者查询，按槽位键排序、深度优先列出所有已挂接后代。`path` 相对查询起点，空槽无记录。示例一行：

```json
{"path":["left_eye"],"parent":"character:anna","slot":"left_eye","label":"左眼","exposure":"observable","edge":"edge:mount_c","ref":"node:eye_c","type":"story.Eye"}
```

## 权限边界

扩展 [ObserverContext](observation.py)，所有人物视角先算普通实体的感知，再沿组合树逐层收紧，不从一般图可达性推断权限。部件节点不进入现有「自定义节点全局候选」捷径，普通边、组件、引用及视图都不能绕过挂接检查。

| 条件 | 自己的部件 | 他人的部件 |
|---|---|---|
| 槽位 `exposure: self`（默认） | 根为观察者本人时可继续 | 隐藏整个子树 |
| 槽位 `exposure: observable` | 可继续 | 根可感知且每级槽位都允许时可继续 |
| 属性 `audience: self` | 仅根为观察者本人时可读 | 不可读 |
| 属性 `observable` 或 `public` | 仍受整条槽位链限制 | 不突破任何祖先的限制 |
| 属性 `hidden` | 不展示 | 不展示 |

只对受组合约束的 `role: part` 开放节点及其组件的 `self`。普通节点不变。根为普通节点时没有人物本人，`self` 不授予任何人。持有、看见、远端感知源、普通强边均不转授「本人」。对外显示的挂接、引用、关联边和数量摘要也要过滤；不可见时不返回 ID、标签、占位符或隐藏部件数量。叙述者查询与人物面板继续区分。

例如 `node:vehicle → drive → motor`，外壳的 `exposure: self` 会阻止旁观者看到电机，即使电机温度是 `public`。若要公开仪表读数，应在可见主体声明独立的受控读数，不让视图越权读取内部状态。

## 计算与生命周期

- 每个部件仍是一个节点。`ctx.select(Node('anatomy.Eye')).prop('strain')` 对每个实例各结算一次。无需新增器官专用选择器。首版不赋予规则任意读取父级、兄弟或后代字段的权限。父级聚合、条件恢复等跨实体计算需另行声明允许的输入、归约方式与预算。
- `composition.HasPart` 是内建特殊结构边，不登记为普通精确端点 `edge_types`。仅 `properties.slot`，通用边字段必须保持默认值，不接受独立生命周期。只在显式选用它的投影中传播。默认声音、气味不经此边扩散。人物信号路径排除不可见部件，叙述者的图查询仍能查看完整拓扑。
- 使用步前拓扑结算已有规则与到期任务，再应用本轮最终挂接。新部件下步才参与自动规则。移动同一实例保留期限和任务，删除则取消未到期任务。同轮删除与到期写入冲突时拒绝，先显式取消。观察者按步后拓扑重新计算，不缓存旧宿主权限。
- 活着的父实体保留其部件；部件只能省略生命周期或声明永久，短期状态用属性期限。`graph.nodes.<父ID>: null` 按动作执行后的拓扑级联删除未迁出的子树、组件、期限、定时任务和弱边。外部启用的强入边或规则来源阻止自动回收。手写删除可以同轮解除引用；`Delete` 先于手写编辑执行，调用时就必须已解除。子树内部强边不阻止整树删除。
- 组合结构变更与节点的增删、引用校验和回收一次性提交。局部窗口无法证明祖先链、子树与反向引用完整时退回完整校验。CAS 持久化挂接记录，维护可重建的 `(parent, slot) → child` 索引；不把嵌套树重复写入人物快照。历史回看、撤销、复制、预演和分支都只读该节点的拓扑。首版跨档访问遇到已挂接子树应明确拒绝，待具备整树重映射与目标档契约检查再开放。

## 引擎接入

1. `_validated` 在类型和组件校验后调用 `composition.validate(state)`，读档、起点、回合及回收后均须验证。
2. 动作队列以 `name in composition.actions` 分派。`composition.action(state, action)` 接收规范化普通字典，在当轮副本上执行，返回 `list[dict]`，由调用方记录结果、检查读写冲突与受管余额。结构边不是存量边，普通端点类型仍用原有精确检查。
3. `request.graph._apply`、组件清理和编辑之后、`timers.finish` 之前调用 `composition.finish(previous, state, request)`。`request` 是已校验回合模型。之后保留 `timers.finish`、属性期限同步、回收和最终校验；每个非转移动作后、手写编辑后和回收后均检查受管余额。
4. `composition.parts(state, parent_ref)` 只读，返回 JSON 数组。CLI 用所选时间线节点的完整状态，不能把叙述者结果作为人物感知。人物输出走 `ObserverContext`。来访和离场均拒绝携带挂接子树。

专项回归见 [test_composition.py](test_composition.py)。

首版不做自动生成完整人体、不做任意数量的动态槽位、不做跨档搬运。不把器官清单、自动恢复速度或多感官推理写进内核。
