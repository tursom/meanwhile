# Story Rules v2

故事可以选用一组规则，缺省为空。`story.rules/2` 是创作工具和引擎之间的 JSON 契约。Python SDK 只是第一个生成器，运行时不导入 SDK，不执行包内脚本。规则包可按类型结算自定义图属性；需要沿投影传播时仍用 `graph.rules`。同一实例的同一属性不要交给两套规则重复结算。

引擎只接受 `story.rules/2`。旧版外部包需重新编译后用于新档，仅改 `ir` 不够。`ctx.select(Character)` 编译为 `"select":"core.Character"`，不接受旧的 `"Character"`。SDK 的 `follow` 使用 `core.LocatedIn`，装饰器覆盖规则名只用 `id`，不再接受 `rule_id`。

## 从示例开始

在项目根目录：

```sh
python3 examples/rest.py                      # 重新生成示例包，只运行可信的作者代码
python3 engine/story.py rulesets demo.rest    # 校验文件、依赖，打印版本和内容摘要
python3 engine/story.py schema ruleset        # JSON Schema Draft 2020-12
```

[示例源码](../examples/rest.py) 编译为 [demo.rest.ir.json](../rulesets/demo.rest.ir.json)。第三方包只需分发 IR，不要直接运行不可信的构建脚本。把下面一行放在自建 `stories/<故事>.yaml` 顶层（与 `world` 同级），然后按 [README](README.md) 的创角流程开新档：

```yaml
rulesets: [demo.rest]
```

示例按**步前** `posture: lying` 恢复已知的体力，每分钟 2 点。若当前体力 60、容量 100，预演 5 分钟后应为 70，效果为 `{"actor":"anna","field":"body.stamina","before":60,"after":70}`。`pose` 自由文本不充当姿势枚举。可在起点人物下声明 `posture: lying` 和 `body: {stamina: {current: 60}}`。在相应目标档和分支用 `graph preview` 传完整草稿，例如：

```json
{"input":"休息五分钟","narration":"窗外的雨声渐渐小了。","minutes":5}
```

`rule_effects` 是本轮实际变动列表，每项含 `actor`、`field`、`before`、`after`。仅供叙述者核对，不自动成为角色知识。提交只传正常草稿，引擎重新计算，不接受客户端回传效果或修改规则包。重复手改本轮已自动改变的字段会拒绝整步。

开档时只读 `rulesets/<包ID>.ir.json` 普通文件，校验后一并写入存档的内容寻址对象池。`context` 展示摘要，`show --json` 的 `snapshot.rulesets` 可查原始包。替换或移除外部 IR 不影响旧档、分支、复制档；仍需故事和世界配置。旧档不会自动启用新规则。服务端升级后需重启故事服务以加载新契约。

## 编写规则

作者脚本可用 `PYTHONPATH=engine python3 my_rules.py` 运行；SDK 和 [IR 校验器](rule_ir.py) 仅依赖标准库。以下示例沿原生 `core.LocatedIn` 查询步前所在房间，读取环境温度：

```python
from story_sdk import RuleSet, Character, Scene, Event

rules = RuleSet('demo.weather', version='1.0.0', requires={'demo.rest': '1.0.0'})

@rules.on(Event.TimeElapsed)
def cold(ctx):
    person = ctx.select(Character)
    room = person.follow('core.LocatedIn', Scene)
    with ctx.when(room.temperature < 0):
        person.prop('body.thermal_comfort').decrease(ctx.minutes)

rules.compile('rulesets/demo.weather.ir.json')
```

`compile()` 不传路径时返回 JSON 对象。普通函数、循环和常量在构建时执行，运行时条件用 `with ctx.when(...)`，嵌套表示逻辑与。对符号值使用 `& | ~`、`ctx.min`、`ctx.max`，不能用 Python 的 `if`、`and`、`or` 或链式比较。`adjust` 和 `increase` 传入有符号增量，`decrease(x)` 编译为 `0 - x`。默认用函数名作规则 ID，可用 `@rules.on(Event.TimeElapsed, id='cold')` 覆盖。

依赖不自动查找：上例需同时声明 `rulesets: [demo.weather, demo.rest]`，校验时也要列出全部包。`requires` 是 ID 到精确版本的映射，不决定执行顺序。重复包、包内重复规则、缺依赖、版本不匹配、循环依赖一律拒绝。

## 人物原生属性

`Character` 的 `prop` 使用相对人物的点分属性路径。例：

```python
@rules.on(Event.TimeElapsed)
def recover(ctx):
    person = ctx.select(Character)
    stamina = person.prop('body.stamina')
    with ctx.when(stamina == stamina.capacity):
        person.prop('body.health').increase(ctx.minutes)
    person.prop('mind.stress').decrease(1)
```

- `body.health` 编译为 `field: "body.health"`，读取时为 `get: "person.body.health"`。路径由 1 至 8 个标识符组成，每段匹配 `^[a-z][a-z0-9_]{0,47}$`。`posture` 是独立的只读姿势输入。资源属性本身表示当前值，`.capacity` 只读；不接受 `.current` 子路径。旧 SDK 的 `person.body.stamina.current` 应改成 `person.prop('body.stamina')` 并重新编译。快照和手写 `changes` 仍使用实际的 `current`、`capacity` 字段。
- SDK 和 IR 校验器只检查路径语法和表达式。结算时从该档 `definitions.structs["core.Character"]` 逐层沿结构体字段查找，允许穿过 `Optional`；末端必须绑定同类型的注册属性。不能穿过档案、列表、映射、扩展或派生拼接。只读父级、只读字段和无增减能力的值均不能写，资金仍只经 `payments` 变动。
- 若标准库未启用某原生能力、实例未挂载字段、可选父级为空或数值未知，相关输入视为未知，不创建字段。资源当前值未知时仍可读取已知容量。缺少身体不影响心理属性或组件结算。`room` 只来自本人的步前位置；无位置时温湿度未知，不借用观测来源。
- 同一回合不能手写已自动改变的属性、清空其父级或改写资源容量；其他同级属性可单独修改。没有实际变化时不占用该属性。

## 自定义节点与边

假设 `graph.Crystal` 的 `fields` 包含百分比 `energy` 和整数 `rate`，`graph.Charge` 边有整数 `power`。字段按[属性声明](GRAPH.md#属性声明与单属性编辑)定义，例如 `energy: {type: std.Percentage, label: 能量, audience: public, importance: normal}`。规则只读写实例的 `properties`，不改变字段定义或展示元数据。

```python
from story_sdk import RuleSet, Node, Edge, Event

rules = RuleSet('demo.magic', '1.0.0')

@rules.on(Event.TimeElapsed)
def charge(ctx):
    gem = ctx.select(Node('graph.Crystal'))
    energy = gem.prop('energy')
    with ctx.when(energy < 100):
        energy.increase(gem.prop('rate') * ctx.minutes)

@rules.on(Event.TimeElapsed)
def decay(ctx):
    link = ctx.select(Edge('graph.Charge'))
    link.prop('power').decrease(ctx.minutes)

pack = rules.compile()
```

例如经过 5 分钟，`gem` 的 `rate` 为 2，`rule_effects` 可以是：

```json
[{"actor":"node:gem","field":"energy","before":95,"after":100},
 {"actor":"edge:link","field":"power","before":2,"after":-3}]
```

每条规则只有一个选择器。图选择器的 IR 为 `{"kind":"node","type":"graph.Crystal"}` 或 `{"kind":"edge","type":"graph.Charge"}`。图内声明用 `graph.*` 命名空间，注册表类型沿用原名，例如 `Node('magic.Crystal')`、`Edge('magic.Channel')`。按限定名精确匹配，不可用短名、原生类型、通配符或实例 ID。`adjust.field` 只填裸键（`^[a-z][a-z0-9_-]{0,47}$`）。禁用边也参与按类型结算，`enabled` 只影响传播。

## 按组件类型选择

假设 `local.Caster` 组件的别名 `mana` 指向属性 `local.power`，该属性使用上限为 20 的整数类型。规则只需知道别名，无需知道属性 ID 或组件挂在哪类对象上：

```python
from story_sdk import RuleSet, Component, Event

rules = RuleSet('demo.caster', '1.0.0')

@rules.on(Event.TimeElapsed)
def recharge(ctx):
    caster = ctx.select(Component('local.Caster'))
    mana = caster.prop('mana')
    with ctx.when(mana < 20):
        mana.increase(ctx.minutes)

pack = rules.compile()
```

IR 使用 `select: {"kind":"component","type":"local.Caster"}`、`get: "properties.mana"`、`field: "mana"`。组件类型必须带命名空间，别名匹配 `^[a-z][a-z0-9_]{0,47}$`。若 `character:anna` 的 `mana` 为 18，5 分钟后的效果为 `{"actor":"character:anna","field":"local.Caster.mana","before":18,"after":20}`。同一主体的不同组件即使别名相同也各自结算。

[示例类型包](../packages/magic.ir.json)的 `Component('magic.Caster')` 也可按类型选择。`mana` 是带 `current`、`capacity` 的 `std.Resource`，表达式、增减及回执均针对 `current`，上限取实例 `capacity`，规则不能改写容量。

图和组件选择器每个步前匹配实例结算一次。未声明类型不匹配，新增类型和实例从后续回合生效。只能读取 `event.minutes` 和自身 `properties.<键>`，不跟随端点、不读写所有者或边的结构字段。

## 统一结算

- 按当前快照 `definitions` 解析属性。读值要求 `numeric`，写目标还要求 `additive`（同时支持 `increase` 和 `decrease`）；只读整数可作输入。条件为假也检查字段声明与能力。未绑定的字段、布尔值、十进制字符串和复合值不能参与整数运算。
- 同一实例同一字段跨包合计增量后加到步前值，按类型上下限截断一次，结果超出安全整数范围则拒绝整步。效果按人物、节点、边、组件分组，组内按实例或主体、组件 ID、字段名排序，只列实际变化。不要手动重复写入或移除已结算的目标。
- 人物、节点、边、组件每步共用 65536 个表达式节点的计算预算和 4096 项实际变更上限。各规则按 `匹配实例数 × 所有 when 和 value 的节点总数` 计费，条件未命中、属性未知或实例未挂载能力也计费。超过任一上限拒绝整步，不写入部分结果。

## 其他 SDK 和后端的契约

结构以 `schema ruleset` 为准；静态类型、引用、资源限制及下列语义也必须验证。[参考执行器](rules_runtime.py) 的 `settle(state, minutes, edits)` 操作已校验的快照或局部视图，`edits` 为本轮 `changes.characters`。使用 [v2 一致性向量](../examples/rules-v2.vectors.json) 时，按 `stdlib` 构造注册表，用各例的 `person`、`minutes` 整项替换同名默认值，比较单人的效果字段到变更后值的映射或溢出错误。

- UTF-8 JSON，无重复键，单文件不超过 131072 字节。包名和规则名为小写点分标识符，版本为 `x.y.z`。摘要为按对象键升序、无多余空白、保留数组顺序的紧凑 JSON 的 SHA-256，不包含末尾换行。字符串只允许 ASCII，转义遵循 Python `json.dumps(..., ensure_ascii=True, sort_keys=True, separators=(',', ':'))`。摘要用于识别内容，不是来源认证。
- 每档最多 16 包，每包 1 至 32 条规则、共 2048 个表达式节点，每条规则 1 至 8 个效果。`when` 和 `value` 分别从深度 1 开始，最大 16 层。字面量、`get` 和运算各算一个节点。
- 唯一触发器 `time_elapsed`，零分钟及管理操作不触发。按模拟实际终点计算 `event.minutes`，不按计划时长。`core.Character` 遍历全部人物实例（含访客，不含场景 `locals`）。每个实例读同一份步前事实，先结算规则，再应用本轮显式变更和路线。
- `core.Character` 的 `get` 允许 `event.minutes`、`person.posture`、`room.temperature`、`room.humidity`、`person.<原生属性路径>` 和 `person.<资源属性路径>.capacity`。`person.posture` 为字符串，其余为整数。
- 字面量限整数、布尔值和最多 64 个 ASCII 字符的字符串，不接受浮点数。`add/sub/mul/min/max` 和 `lt/le/gt/ge` 仅接受两整数；`eq/ne` 要求两端类型相同；`and/or` 取两布尔值，`not` 取一布尔值。无隐式类型转换。所有操作数均求值，任一未知则结果未知。目标未知时跳过；只在条件为真时计算 `value`，未知增量跳过。
- 整数范围为 ±(2⁵³−1)。读取、运算和最终合计增量越界均拒绝整步。资源上限取实例容量，其他数值遵循注册类型的上下限。不得依赖包的声明顺序或把中间结果反馈给另一条规则。

本版没有随机数、脚本执行、任意图遍历或自定义事件循环。扩展不兼容的计算语义时应增加 IR 版本，不能让旧存档静默改变运行规律。
