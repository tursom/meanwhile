# 类型化时序属性图变换

**状态：v13 已实现。** 下文第 1 至 8 节保留设计推演，片段不是可直接提交的契约。实际接口见[关系约束](RELATION_CONSTRAINTS.md)、[声明式变换](TRANSFORMS.md)、[组合实体](COMPOSITION.md)、[空间动作](SPATIAL_ACTIONS.md)、[标准库动作](DOMAIN_ACTIONS.md)与[定时任务](GRAPH.md)。

## v13 执行接口

开档将世界和故事的 `rewrites` 合并到本档 CAS，拒绝重名。`actions` 是最多 32 项的有序数组。请求 ID 在本轮唯一，角色使用实例引用，`params` 只提供输入。内核生成 `turn.outcomes`，禁止草稿写入。`graph outcomes` 是叙述者查询，不能据此推断人物知道什么。

```json
{"input":"付茶钱","narration":"付了茶钱。","minutes":1,"actions":[
  {"id":"tea","type":"economy.Pay","roles":{"actor":"character:tursom","recipient":"character:anna"},"params":{"amount":2,"reason":"茶钱"}}
]}
```

在实际交易双方都有钱包、余额足够的节点预演。原生 `payments` 也经过同一转移函数，排在有序动作之后，结果 ID 为 `@payment/下标`。`narrative.Event.payment` 仍只索引 `payments`；同笔交易只用一种入口。`external` 只表示外部收支，不能作为直接 `actions` 的人物行动者。自动调度仅开放给本档 `rewrites.scheduled` 许可且不含人物角色的声明变换。结果的 `at` 是游戏内累计分钟，不是墙钟。

完整示例：[故事](../examples/eye-rewrites.yaml)、[回合](../examples/apply-drops.json)。在项目根目录运行以下测试，不接触真实存档：

```sh
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest test_rewriting
```

故事用 `rewrites.quantities` 给整数类型 `story.MilliDrop` 绑定单位表，1 `drop` 等于 1000 `milli_drop`。在空的左眼账户上请求 4 滴，`story.ApplyDrops`（`exact`）因容量不足拒绝；`story.ApplyAvailable`（`up_to`）实际转入 3 滴，返回 `requested_ticks: 4000`、`ticks: 3000`、`partial: true`。同一账本可有多种单端点类型关系。没有显式声明的单位和不能精确表示的换算均拒绝。

`rewrites.constraints` 按关系族检查端点、联合唯一键、基数、无环和删除策略。`composition.HasPart` 是受保护的内建边，普通约束不会授予感知权限。反向索引和局部加载见[存储与时间线](TIMELINE.md)，无法证明局部闭合时仍走完整校验。

### 实例代次

`generations` 是时间线节点内只读的 `实例引用 → 最后代次` 映射，首次出现为 1。删除后保留计数，不表示对象仍然存在。再次创建同名实例、替换图节点类型或更换边端点会递增；只修改属性或移动原部件不改变部件代次。分支各自计数，比较两个不同分支的实例时还要考虑节点祖先关系。

请求可以带 `expected_generations: {eye: 1}`，键对应 `roles` 中的角色名。代次不符时拒绝整轮。回执的 `generations` 始终记录实际绑定的代次，删除动作记录旧代，挂接新部件记录新代，`external` 不分配代次。属性和动作定时器将目标与引用参数的代次固定在 `bindings`，同名重建不能继承待办。叙述者可用 `client/story graph outcomes --ref node:eye_a --generation 1` 查所选节点祖先链上的第一代实例。

## 1. 先回答三个不同的问题

| 问题 | 查什么 | 示例答案 |
|---|---|---|
| 安娜打算滴几滴？ | 请求中的参数 | 2 滴 |
| 安娜实际给哪只眼滴了几滴？ | 已提交的动作结果，按当时的实例和槽位 | 左眼 `node:eye_a`，2 滴 |
| 安娜左眼里现在还有多少？ | 在指定时间线节点解析当前左眼，再查它与指定批次的存量关系 | 1.5 滴当量 |

动作请求可以失败。成功事实不随当前存量修改。当前存量不靠重放正文、累计请求或猜测生理反应得到。这里的数值是虚构游戏数据，不代表现实中的体积换算或生理模型。

## 2. 最小内核

**实体有身份，关系有方向和身份，两者都能拥有属性。约束检查状态，变换产生一组原子编辑，规则决定何时请求变换。** 游戏时间和分支来自既有时间线。没有第二套事件溯源数据库。

| 层 | 声明 | 实例或产物 |
|---|---|---|
| 类型 | 值、属性、节点、边、组件 | 沿用[类型注册表](TYPES.md)及 `ownerRef` |
| 关系约束 | 端点、唯一键、基数、无环、生命周期、可见性作用域 | 关系仍存 `graph.edges`，索引可重建 |
| 变换 | 具名角色、参数、匹配、前置条件、允许的操作、结果 | 只生成受限的读写计划，不执行作者脚本 |
| 调用 | 回合 `actions`、已批准的规则或定时器 | 有序请求，不直接指定结算后的余额或成功事件 |
| 事实 | 只读结果类型、参与角色、可公开字段 | 记录写在当步 `turn.outcomes`，记忆或因果投影引用结果 ID |

不必把所有东西都建成节点。一份可互换的同批物质用一个批次节点；各容器中的数量放在各自的边上。对每滴独立编号没有收益。若某份物质具有独立的成分、来源或生命周期，再通过显式拆分变换创建新批次，并记下父批次和分配量。一个持续存在、需要被其他关系引用的多方协议可以建节点；瞬时动作只需要结构化结果，按需投影为事件节点。

## 3. 关系就是带约束的事实

### 3.1 组合

```yaml
edges:
  composition.HasPart:
    source: {declares: slots}
    target: {role: part}
    properties: {slot: composition.slot}
    constraints:
      - unique: [source, slot]
      - incoming: {min: 1, max: 1, scope: part}
      - acyclic: true
      - slot_accepts: {key: slot}
    on_source_delete: cascade
    visibility: ownership_path
    propagation: explicit_only
```

`source` 匹配声明了槽位的类型或原型，允许部件继续声明槽位。基数针对所有已实体化的 `part`，不是针对每条边各算一次。跨多个具体组合类型时用同一约束族一起检查，防止混用边类型绕过单父和无环限制。

`slots` 和 `slot_groups` 只是声明父端允许的槽位、类型和暴露范围。运行时**只存组合边**。上一篇提议的 `graph.mounts` 不再作为存储或写入接口，也不新增一份 `core.HasPart` 数据。`core.PartOf` 仍表示原生场景层级。受约束的组合边不能关闭、定时过期或绕过变换整条替换。

```yaml
edges:
  left_mount:
    type: composition.HasPart
    source: character:anna
    target: node:eye_a
    properties: {slot: left_eye}
```

查当前位置用 `(parent, slot)`；写入、定时器和历史事实绑定实例。换件时原子解除旧边并建立新边，旧部件须迁出或销毁。按最终图检查占位和环，允许同一步交换。换件后槽位查询跟新实例走，原效果不跟着槽位走。部件内部的 `self` 只由可信的组合关系追溯到人物根；普通自定义边不能自行声明拥有者权限。

### 3.2 存量

```yaml
quantities:
  care.DropEquivalent:
    dimension: care.drop_equivalent
    base_unit: milli_drop
    display_unit: 滴当量
    ticks_per_display_unit: 1000
properties:
  care.amount: {type: care.DropEquivalent, label: 存量, audience: hidden}
edges:
  care.Contains:
    source: {one_of: [core.Item, anatomy.Eye, care.Reservoir]}
    target: care.Batch
    properties: {amount: care.amount}
    constraints:
      - unique: [source, target]
      - nonnegative: amount
    managed_by: transfer
```

数值以最小单位整数存储，禁止浮点。`unit` 文案不授予换算能力。滴数是离散计数，滴当量是本例对某一批次的计量约定；不得直接换算成毫升。跨量纲必须用显式领域变换。范围、乘法和求和均检查溢出，不可整除时拒绝，不默默四舍五入。批次不能充当另一批次的余额。

未建模和零必须区分。只有容器对该存量类型明确建账并有完整覆盖时，缺少 `(容器, 批次)` 边才表示 0；未建账为未知，不能扣减、转入或汇总成确定值。非零时创建唯一存量边，归零可移除；容量若启用，按容器内同量纲的**所有批次**求和。局部窗口拿不到完整账目则加载全量。正余额禁止随容器销毁而消失，必须先转到其他容器或明确的去向账户。

## 4. 一次变换如何声明

规则包负责命名具体行为。以下示例中 `care` 是虚构领域包；类型和依赖在开档时链接，声明随本档固定。示例默认所有容器已经建账。

```yaml
transforms:
  care.ApplyDrops:
    roles: {actor: core.Character, bottle: core.Item, eye: anatomy.Eye, batch: care.Batch}
    params: {drops: std.Positive}
    require:
      - edge: {type: core.Carries, source: actor, target: bottle}
      - edge: {type: composition.HasPart, source: actor, target: eye, bind: mount}
      - edge: {type: care.Contains, source: bottle, target: batch}
    effects:
      - transfer:
          relation: care.Contains
          property: amount
          from: bottle
          to: eye
          asset: batch
          ticks: {mul: [{param: drops}, 1000]}
          policy: exact
    record: {type: care.DropsApplied, capture: [mount.slot]}
```

`actor`、`bottle` 等都是编译期绑定的具名角色。上例只匹配直接挂眼睛的模型；若有头部层级，改用有界的归属祖先匹配。不能由调用者传入一个无限制路径。动作的角色不是授权凭证，仍需由当前操作上下文授权行为主体，并遵守不得替受控者自动行动的限制。

```yaml
actions:
  - id: apply_01
    type: care.ApplyDrops
    roles: {actor: 'character:anna', bottle: 'item:bottle', eye: 'node:eye_a', batch: 'node:lot_a'}
    params: {drops: 2}
```

编译器检查角色类型、读写能力、引用、参数、可见性和预算。运行时只接受已登记的操作：匹配已绑定端点、断言、创建和解除关系、改写允许的属性、守恒转移。创建和删除节点仅在声明允许的类型及生命周期范围内进行。匹配必须唯一；未命中或多命中都不能任取第一项。首版不允许递归调用、任意脚本、自由图扫描或同轮事件连锁触发。

`transfer` 是受保护的双边操作。输入量必须为正，来源与去向不同、资产相同、量纲一致。先检查可用量和剩余容量，再同时扣增，验证每个 `(关系族, 资产, 量纲)` 的数量变化之和为零。`exact` 不足即拒绝整轮；后续可选 `up_to`，必须记录实际数量，不能把截断当成足额。初始建账只在开档或获授权的导入中执行。普通赋值、增量、整边替换、规则、期限、回收和定时器都不能直接改受管存量。

## 5. 时序与冲突

沿用 [simulation.py](simulation.py) 的实际终点、[state.py](state.py) 的结算过程和 [timeline.py](timeline.py) 的事务。预演与提交运行同一个计划器。

1. 校验版本、分支、输入及定义。按当前模拟管线决定实际结束时间。如果中断，放弃原定终点的动作和正文，只提交到断点已发生的系统变化。
2. 先按现有语义处理期限、时间规则和到期任务。终点动作不能倒算进刚过去的时间。到期的受管变换由同一个计划器执行，不允许裸定时赋值绕过约束。
3. 以自动结算后的图为基线，按 `actions` 数组顺序在隔离副本上执行。每项看到前一项已完成的结果；同一动作内读取同一前态，一次合并写入。普通手写编辑不能给同轮动作偷偷补前提，首版动作只引用步前已登记的类型与实体。
4. 所有入口提交标准化读写集，键包括 `(实例, 属性)`、槽位、关系唯一键、余额、容量及对象生死。自动或手写操作与动作触及同一写目标，或破坏动作读取的前提时拒绝；只有同一有序变换队列允许顺序复用余额。不同别名命中同一事实仍算冲突。交换部件必须由单个原子变换完成。
5. 校验最终图、级联与强引用，执行回收后再验不变量。任一步失败整轮回滚，不留下成功事件、余额变动或已消费的任务。成功才追加一个节点和结果索引。重试复用提交回执，不二次执行。预演只返回计划、结果和诊断，不写入。

建议首版每轮最多 32 个动作、每个 16 个角色、64 条原始编辑、归属深度 16，另受既有整轮计算和容量预算限制。局部读无法证明唯一性、缺边、容量、祖先链或反向引用时，先退回全图校验，仍不足则拒绝。禁止用未加载代替不存在。

## 6. 结果、记忆与感知

`turn.outcomes` 只能由引擎产生。每项保存请求 ID、变换及版本、实际分钟、具名角色引用、当时的必要标签或槽位、实际效果和可核对的前后值。请求参数留在 `turn.actions`。结果定位键为 `(时间线节点, 请求 ID)`，在本线祖先链内查询；实例引用同时保留创建代次，防止删除后同名复用。存档复制按时间线规则重映射。正式历史查询不依赖当前世界包或当前槽位。

```yaml
outcomes:
  - id: apply_01
    type: care.DropsApplied
    at: 1170
    roles: {actor: 'character:anna', bottle: 'item:bottle', eye: 'node:eye_a', batch: 'node:lot_a'}
    captured: {mount.slot: left_eye}
    effects:
      - {from: bottle, to: eye, asset: batch, quantity: care.DropEquivalent, ticks: 2000}
```

这只是结果节选。默认仅叙述者能读完整账本。通过显式声明把同一结果投影到现有 `graph.events` 的参与者、目击者与主观摘要，或[场外因果系统](SIMULATION.md)。投影只引用结果，不重复扣账。约束不满足返回诊断；若剧情要保留「尝试失败」，应声明一个无转移的失败结果分支，不把无效输入冒充世界事实。

关系可见性与执行权分离。组合树逐级收紧 `self` 和 `observable`；公开的批次、普通边或感知来源不能泄露私有余量。显示眼内存量需要声明「来源容器的本人」读权限，这与现有 `source`（边端点本人）不同。未知或无权读时不通过计数、聚合或诊断暴露差额。安娜的 `strain` 是另一条属性，不能因为转移完成就自动下降。

## 7. 可核对的例子

下表数据用最小单位，`lost` 是显式去向账户。第二次转移是虚构世界规定的独立延时动作，不是自然科学假设。电池例使用相同的 `transfer`，资产为一类可转移电荷，单位完全独立。

```yaml
cases:
  - name: eye
    asset: lot_a
    ticks_per_unit: 1000
    initial: {bottle: 100000, eye: 0, lost: 0}
    transfers:
      - {at: 1170, from: bottle, to: eye, ticks: 2000}
      - {at: 1180, from: eye, to: lost, ticks: 500}
    expected: {bottle: 98000, eye: 1500, lost: 500}
  - name: battery
    asset: charge_a
    ticks_per_unit: 1
    initial: {station: 80, cell: 15}
    transfers:
      - {at: 12, from: station, to: cell, ticks: 20}
    expected: {station: 60, cell: 35}
```

眼药水例中，查询 19:30 的事件得到两滴，查询 19:40 的存量得到 1.5 滴当量，两个答案都正确。若只知道滴入两滴，未定义初始存量或后续流失，则只能给出有依据的事实，不得凭空报出 1.5。若是已有钱包，仍由 `payments` 负责扣款和叙事余额；后续可让支付编译到同一计划器，不另建平行账本。

## 8. 实施边界

| 阶段 | 交付 | 必须通过的反例 |
|---|---|---|
| 1. 计划和校验 | 在现有注册表增加约束族和变换定义，按档固定；先用普通节点和边实现精确转移、预演、只读结果 | 少一单位、容量不足、伪造结果、绕过整边赋值、第二个动作失败均零写入 |
| 2. 组合和权限 | 槽位编译为组合边约束，加入生命周期、观察者过滤和按当时位置查询 | 多父、间接环、换件串任务、借普通边读私有属性、级联丢失余额 |
| 3. 时间和查询 | 有界延时变换、结果投影、CAS 反向索引、CLI、HTTP、管理台 | 分支串账、提前中断仍执行终点动作、重试重复扣账、局部与全量结果不一致 |

完整存档契约变化须单独定版。首版不做自动物理模拟、任意图模式语言或跨档迁移。领域声明放在对应标准库或作者包，不在内核维护领域动作列表。
