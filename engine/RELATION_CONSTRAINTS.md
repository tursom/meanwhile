# 普通关系约束族

世界或故事在 `rewrites.constraints` 下按限定名声明，开档固定，默认 `{}`。每个族把若干**自定义边类型的全部实例**当作一个有向多重图检查。数据仍只存 `graph.edges`；不复制关系、不生成动作、不执行脚本，也不授予归属、可见性或写权限。与[组合实体](COMPOSITION.md)、[受管账本](TRANSFORMS.md)分开。

## 示例

一份目录允许两种条目边。任一目录下名称不能重复；一个条目必须恰有一个上级，目录本身可以是根。以下是故事配置片段：

```yaml
definitions:
  properties:
    story.name: {type: core.Text, label: 名称, audience: hidden}
  nodes:
    story.Folder: {}
    story.Entry: {}
  edges:
    story.Subfolder: {source: story.Folder, target: story.Folder, properties: {name: story.name}}
    story.Contains: {source: story.Folder, target: story.Entry, properties: {name: story.name}}
rewrites:
  constraints:
    story.Directory:
      relations: [story.Subfolder, story.Contains]
      source: story.Folder
      target: {one_of: [story.Folder, story.Entry]}
      unique: [[source, name], [target]]
      incoming: {scope: story.Entry, min: 1, max: 1}
      outgoing: {max: 32}
      acyclic: true
      on_source_delete: cascade
      on_target_delete: detach
```

对应的起点 `graph` 或回合 `graph` 片段：

```yaml
graph:
  nodes:
    root: {type: story.Folder}
    notes: {type: story.Folder}
    page: {type: story.Entry}
  edges:
    child: {type: story.Subfolder, source: 'node:root', target: 'node:notes', properties: {name: 笔记}}
    page_ref: {type: story.Contains, source: 'node:root', target: 'node:page', properties: {name: 首页}}
```

把 `page_ref.name` 改成「笔记」会撞到另一种边；同轮互换两个名字则按最终值通过。只删 `page_ref` 会让 `page` 的入度变为零。删 `root` 会级联删除 `notes` 与 `page`；若要保留某个条目，须同时显式解除其旧边，并用新边 ID 将它接到其他存活目录。

## 声明

| 字段 | 语义 |
|---|---|
| `relations` | 必填，1 至 64 个不重复的已安装自定义关系限定名。每种只能归属一个族。禁止原生投影、`composition.HasPart` 和账本关系。即使没有实例也检查声明。 |
| `source`、`target` | 可省略，分别从成员边签名取并集。显式指定时，接受单个类型、非空类型列表或 `{one_of: [...]}`，须与该并集相同。每条边仍须满足自己的精确端点签名，不取并集的笛卡尔积。 |
| `unique` | 可用单个复合键 `[source, name]`，或最多 16 个键 `[[source, name], [source, target]]`。列名 `source`、`target` 表示完整实例引用；其他列为所有成员边共有、值类型限定名相同的必填标量属性别名。Decimal 按精确数值比较。禁止空键、重复列和仅列顺序不同的重复键。 |
| `incoming`、`outgoing` | 分别统计目标入度、来源出度，按边计数，平行边各算一次。`min`、`max` 至少一个，均为 0 至 8192 的整数且 `min <= max`，缺省边界为 0、8192。`scope` 可按对应端点类型的非空子集收窄，写法同端点；省略时检查该侧全部实例，**包括没有任何边的实体**。 |
| `acyclic` | 布尔，默认 `false`。为真时联合检查所有成员边，拒绝自环和间接环。无论此值如何，跨族级联删除方向合并后必须无环。 |
| `on_source_delete`、`on_target_delete` | 两侧分别声明，默认 `detach`。仅接受下表三种策略，不能双向 `cascade`。 |

最多 128 个族。未知字段、显式 `null`、布尔冒充整数均拒绝。原有单关系的 `unique`、`allow_self` 和属性契约继续生效。受约束的边必须启用，不能独立过期；可用端点的 `lifecycle`。普通回合不能更改族成员的关系类型声明。`slot_accepts`、`ownership_path` 等不是本语言的权限开关。

## 删除与回收

| 策略 | 删除所声明一侧时 |
|---|---|
| `restrict` | 另一端仍存活则拒绝；两端一起删除不留下引用。 |
| `detach` | 只移除该边，不自动删除另一端。仍须满足存活实体的最低度数。 |
| `cascade` | 沿声明方向把另一端加入删除集合，跨族传递。只允许以普通自定义节点为被级联端，禁止原生实体、部件及带槽位的组合父级。 |

- 手动删除对照步前快照和实际剩余实体。`graph.nodes.id: null` 可能留下悬空边，组合删除则可能已清掉关联边。两种情况都检查旧依赖。显式 `graph.edges.id: null` 是解除引用；同轮不能用整边替换来掩盖已删端点，也不能新建指向消失实体的边。无关普通边仍遵守原有删除规则。
- 先算完整删除集合，再查外部强入边、规则来源、账本账户与存量端点。自动删除会清理普通弱边、组件和未到期的弱任务。与被自动删除对象冲突的手写编辑、到期任务、动作和自动结算拒绝整轮，不能靠删除吞掉一次写入。到期任务可以按原规则显式取消。
- GC 在删除之前展开级联候选。存活端的 `restrict`、外部强引用、规则来源、账本及最低基数会保留所需对象；若剩下的非候选边不足下限，保守保留该端的全部候选邻居，不任选一个。候选集团内部的引用不会自行成为存活根。后代受保护会阻止上游级联；上游不再回收时，不能误删没有独立到期的后代。保护原因记为 `reference`，隐式删除记为 `cascade`，失去端点的边记为 `endpoint`。

## 引擎接入与隔离测试

1. `_validated` 在完整快照上调用 `relation_constraints.validate(state)`，覆盖起点、读档、回合、回收后校验。不要把局部窗口当作全图。
2. `composition.finish` 后、`timers.finish` 前调用 `relation_constraints.finish(previous, state, request, plan=plan)`。三参也可用于独立结算；传入计划器才能检查自动写集和动作读取集。保留原有账本前后保护及最终图校验。
3. 更新生命周期后用 `lifecycle.collect(state, previous=previous, request=request, plan=plan)` 检查本轮实际回收冲突。分钟区间试算沿用单参 `collect(state)`，不把历史回合当成本轮操作。

在仓库根目录执行，使用内存快照和 SQLite `:memory:`：

```sh
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v test_relation_constraints test_lifecycle test_composition test_rewriting
```
