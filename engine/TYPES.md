# v7 类型与组件

类型决定值是否合法、可以参与哪些计算；属性定义引用类型，声明标签、可见范围与重要性；组件和图类型把局部字段名绑定到属性 ID。组件实例只保存值。例如 `magic.Caster.mana` 是组件 `magic.Caster` 的 `mana`，引用属性 `magic.reserve`，值类型为 `magic.Mana`。

## 查当前档

```sh
client/story types list
client/story types describe std.Percentage
client/story types usages std.Percentage
client/story types --step 0 dependencies biology.Body
python3 engine/story.py schema type-package
python3 engine/story.py schema definitions
```

省略定位时读当前节点。`dependencies` 和 `usages` 是直接定义依赖，不枚举人物实例。管理台的存档节点详情也支持按历史节点筛选、搜索和跳转。反射是叙述者资料，人物看到的内容仍由 `panel` 筛选。

## 加载一个包

运行 `PYTHONPATH=engine engine/.venv/bin/python examples/magic_types.py` 可从[可信作者代码](../examples/magic_types.py)生成 [magic.ir.json](../packages/magic.ir.json)。游戏只读 `packages/<ID>.ir.json`，不会导入作者代码。将 `type_packages: [magic]` 放在故事或世界顶层，再在起点下写：

```yaml
components:
  character:traveler:
    magic.Caster:
      mana: {current: 30, capacity: 120}
graph:
  nodes:
    gem: {type: magic.Crystal, properties: {energy: 400}}
  edges:
    feed: {type: magic.Channel, source: 'character:traveler', target: 'node:gem', properties: {rate: 3}}
```

换成实际人物 ID。下一回合可单独写 `components: {'character:traveler': {magic.Caster: {mana: {decrease: 5}}}}`。组件值在初次挂载时必须完整，资源实例包含 `current` 和 `capacity`，可不同于类型的默认容量。已有实例可以更新单个字段；在组件 ID 处写 `null` 解除挂载。主体可为 `world`、`character:`、`relationship:`、`item:`、`scene:`、`node:`、`edge:`。主体删除时组件随之消失。

`Module('alchemy', '1.0.0', requires={'magic': '1.0.0'})` 声明精确版本依赖，开局须同时选中两个包，装载顺序按依赖确定。包名使用小写字母开头的短标识符。内置命名空间不可覆盖。包内类型和成员 ID 必须位于自己的命名空间。世界、故事也可分别用顶层 `definitions` 声明 `world.*`、`story.*`。

## 临场定义

例：给当前线的设备挂载电池。`character:tursom` 只是本例的实例 ID。

```json
{
  "input": "查看电量",
  "narration": "屏幕上还剩七格电。",
  "minutes": 0,
  "definitions": {
    "types": {"local.Energy": {"base": "core.Integer", "min": 0, "max": 10}},
    "properties": {"local.power": {"type": "local.Energy", "label": "电量", "audience": "self"}},
    "components": {"local.Battery": {"properties": {"charge": "local.power"}}}
  },
  "components": {"character:tursom": {"local.Battery": {"charge": 7}}}
}
```

字段声明仅新增，不能覆盖、删除或执行表达式。同一批次允许前向引用，循环依赖拒绝。`core.Integer`、`core.Decimal`、`core.Text`、`core.Boolean`、`core.Enum`、`std.Resource`、`std.Percentage` 及已注册值类型可作为基类。`min`、`max`、`places`、`values`、`operations` 按基类约束；派生类型不能扩大数值范围或操作权限。`operations` 可取 `set`、`increase`、`decrease` 的子集，空列表表示不可经普通字段赋值或增减。原生资金只能通过 `payments` 变更。

图类型在 `definitions.nodes` 和 `definitions.edges` 下声明。`properties` 使用与组件相同的字段到属性映射，边另需 `source` 和 `target`，例见示例包。图字段只支持标量，带容量的资源用组件表示。图实例仍按 [GRAPH.md](GRAPH.md) 编辑。[规则包](RULESETS.md)通过 `Component`、`Node`、`Edge` 选择器操作具备数值和增减能力的字段，组件中的资源读写当前值，不修改容量。自动结算读步前值，新定义和新实例从下一步参与计算。

## 复用属性与升级

类型、属性、组件和图类型统一使用限定名，如 `core.Integer`、`std.Percentage`、`biology.Body`、`core.Character`、`graph.Crystal`。图的直接声明使用 `graph.*`，注册类型包使用包名，故事动态声明使用 `local.*`。实例 ID 如 `character:tursom` 不变。创角控件的 `Text` 等、类型 IR 底层种类和宏观模拟的合并类型不是注册表引用。

带生命周期的临时状态也能直接绑定已注册属性：`{"property":"local.power","value":7,"remaining_minutes":10}`。放在相应 `extensions` 表里，直接复用类型、权限、标签和可见性。与组件一样，增减量必须符合类型的操作范围；不能通过实例修改元数据。跨档旅行的物品不转移来自来源档注册表的扩展。

`tools/upgrade_v7.py` 转换存档内冻结的人物起点记忆键、图类型与字段、规则选择器、注册表和扩展。它不改共享源文件。自建卡的 `by_origin` 键须使用 `故事ID:起点`；更新包声明中的端点名，例如 `core.Character`，并用新版 SDK 重新编译 `story.rules/2`，装饰器只用 `id=` 指定规则 ID。

## 持久化

`definitions` 在开档时固定到本档内容寻址对象池，热帧 `$types` 保存规范化内容摘要。相同定义共享存储；新增定义只改变当前分支的新根。历史节点、撤销和复制使用各自的根，包文件变化不会追溯改写已开档内容。原生契约由引擎代码编译；角色、场景和结算仍依赖相同版本引擎与本地世界、故事配置。修改原生类型源码后必须重启服务。
