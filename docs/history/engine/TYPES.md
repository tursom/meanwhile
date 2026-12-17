# v13 类型与组件

类型决定值是否合法、可以参与哪些计算；属性定义引用类型，声明标签、可见范围与重要性；组件和图类型把局部字段名绑定到属性 ID。组件实例只保存值。例如 `magic.Caster.mana` 是组件 `magic.Caster` 的 `mana`，引用属性 `magic.reserve`，值类型为 `magic.Mana`。

## 查当前档

```sh
client/story types list
client/story types describe std.Percentage
client/story types usages std.Percentage
client/story types --step 0 dependencies biology.Body
python3 engine/story.py schema type-package
python3 engine/story.py schema definitions
python3 engine/story.py schema turn --story tide
```

省略定位时读当前节点。`dependencies` 和 `usages` 是直接定义依赖，不枚举人物实例。管理台的存档节点详情也支持按历史节点筛选、搜索和跳转。反射和 `graph properties` 是叙述者资料，人物视角由 [ObserverContext](observation.py) 筛选。

`types` 的 `digest` 标识完整反射目录，包括临场 `graph.*` 声明、原生图端点与依赖。仅调整实例数值不会改变摘要。存储层的 `$types` 只标识固定的 `definitions`，不用于缓存反射结果。`types describe core.LocatedIn` 可查看可用来源类型 `sources` 和目标 `target`。原生图投影只在相应模块启用时可用，例如 `core.Passage` 需要 `spatial`，`core.Feelings` 需要 `social`。

## 标准库选择

[内核](core/)提供实体、物品和快照基础结构，[标准库](STDLIB.md)提供按域选择的类型、属性、能力和组件。`stdlib: []` 只保留核心和 `std` 基础定义。故事显式列表替换世界列表，二者都省略时使用默认清单。原型需要的模块必须已启用，依赖缺失在开档时报错。`type_packages` 仍用于加载外部包，不能替代 `stdlib`。

本档 `definitions.stdlib` 保存模块名与版本，`types list` 返回同一清单。读档、预演、提交和生命周期按节点的清单执行；修改 YAML 只影响新开的档。未启用的原生字段不接受回合写入；没有社交或地图时，时间线仍保留相应的空集合。标准库声明与已保存的定义必须一致，不支持跨版本改写旧档。

官方组件和第三方组件共用 `story.types/1`。可用 [Module.struct](PACKAGE_STRUCTS.md) 把一组属性组合成可复用的字段，再用于组件、节点或边。类型包不能改变快照布局、绕过支付或给实体授予未启用模块的能力。

## 实体原型

`characters` 是可扮演实体的集合。`character:city` 和 `character:anna` 共用引用、控制和分支语义，不要求它们拥有相同的状态。最简卡片只需 `schema_version: 1`、`id`、`identity: {name: ...}`。没有配置原型时使用 `core.Entity`，实例只有 `profile`、`archetype`、`capabilities`、`extensions`。引擎不补人类字段，也不强制世界有地图或货币。

开局按顺序选择第一个明确指定的原型：故事 `cast_archetypes.<实例ID>`、应用世界覆盖后的卡片 `archetype`、故事 `default_archetype`、世界 `default_archetype`、`core.Entity`。不合并多个原型。世界与故事分别在顶层 `archetypes` 定义 `world.*`、`story.*`；类型包定义包内原型。引用不存在、能力重复、依赖缺失、组件字段或初值无效都会报错。`type_packages` 提供可用定义，不自动给任何实例安装能力。

```yaml
# 故事片段。创角预设及共享卡仍按 cast 指定。
archetypes:
  story.Treasury:
    capabilities: [economy.Wallet, cognition.Memory]
cast_archetypes: {republic: story.Treasury}
starts:
  建国:
    characters:
      republic: {cash: 1000}
```

原型的 `capabilities` 决定原生字段，`components` 给已注册的自定义组件提供完整初值。前者内联存储在实体上，后者在 `components.character:实例ID` 下。两者都可由起点覆盖初值，原型不会被改写。原生字段集合在开局固定，普通回合不能改原型、能力清单、感知授权，也不能靠写入不存在的字段挂载能力。自定义组件仍支持按回合挂载和移除。`cash` 缺席代表没有钱包，`cash: 0` 代表余额为零；`body` 缺席与有 `body` 但 `satiety: null`（未知）不同。

| 原生能力 | 字段或行为 |
|---|---|
| `biology.Body`、`psychology.Mind` | 分别拥有 `body`、`mind`，互不依赖 |
| `cognition.Memory`、`cognition.Planner`、`cognition.Skills` | 分别拥有 `knowledge`、`intentions`、`skills`；客观事件记录仍在世界图 |
| `social.Relations`、`social.Intimacy` | 原生关系要求两端有前者；后者提供 `intimacy` |
| `economy.Wallet` | `cash`，开局后仅通过 `payments` 结算，非外部双方都须有账户 |
| `inventory.Carrier`、`equipment.Wearable` | 分别拥有 `inventory`、`outfit` |
| `anatomy.Hands` | `hands`，依赖 `inventory.Carrier`；仅供需要左右手的实体 |
| `anatomy.Expression`、`anatomy.Pose` | 表情与注视；动作、摘要与姿势 |
| `spatial.Located` | `spatial`，需要自身 `scene` 或起点的默认 `scene` |
| `perception.Local` | 本地房间感知，依赖 `spatial.Located` |
| `perception.Network` | `observation_sources`，允许无位置的观察者通过指定实例接收现场信息 |

可复用组合参见 [人类类型包](../packages/human.ir.json)，SDK 写法为 `module.archetype('State', capabilities=['economy.Wallet'])`。非人类示例见 [回声湾](../worlds/tide/world.yaml) 和 [潮汐初醒](../stories/tide.yaml)。在对应存档用 `types describe world.City`、`types usages perception.Network` 查当时的声明和依赖。原型和实例能力随时间线保存，后续改动源文件不会为旧节点重建原型。

## 原生属性与观察者

原生模块在 [stdlib](stdlib/) 声明 `PROPERTIES`，用 `struct(..., properties={字段名: 属性ID})` 显式绑定，和组件、图类型共用 `PropertyDefinition`。同名绑定可用 `bindings(PROPERTIES)`。例如 `core.Character.cash` 绑定 `core.cash`，后者声明类型 `std.Money`、标签「资金」和范围 `self`。商店标价也能使用 `std.Money` 并单独声明 `observable`，金额格式不授予可见性。可执行 `types describe core.cash` 和 `types usages core.cash` 核对。

编译时校验字段与属性类型一致，可空字段按内部类型检查。未绑定的存储字段不自动成为属性。`joins` 只从指定文本映射按白名单和顺序拼接派生属性，不写回快照。组件、图、扩展均可复用已注册属性，仍须满足主体和类型的约束。

`scene`、`context.perceptions`、`panel` 和回合视图共用观察者判定。先检查主体、受众和 `importance`，再按引用类型的 `target` 检查目标。`core.ItemRef` 仅允许直接可见或自己持有的物品，`core.CharacterRef` 仅允许自己或可见角色，`spatial.SceneRef` 仅允许自己能感知的场景。派生引用继承范围；`public` 也不能绕过引用检查。目标不可见时整条属性省略。场景扩展保留可见引用的 ID，面板和回合视图显示名称。`context.state` 等叙述者资料不受此过滤。

## 加载一个包

已有存档可在「类型浏览」里预览并安装类型包，或使用创世操作 `{"op":"install_types","packages":["magic"]}`。只追加本分支的类型定义，不能替换已锁定的版本。见[存档中途安装类型包](AUTHOR.md#存档中途安装类型包)。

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

扩展键按所属结构查重。物品和人物都可以有名为 `weather` 的扩展，不会覆盖 `world.weather`。世界自身不能再声明同名扩展；人物也不能用 `outerwear` 覆盖当前契约中的派生属性。`payments` 是系统保留字。组件属性始终按 `组件ID.别名` 区分。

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

## 单向社交关系

`relationships.甲->乙` 记录甲对乙的看法，不推断乙对甲的态度。新字段都可留空；`null` 表示未知，不等于零。面板按 `source` 过滤。同一人可以既敬重又畏惧对方；熟悉不代表亲近，吸引也不代表意愿。

| 字段 | 含义 |
|---|---|
| `closeness`、`respect`、`admiration`、`loyalty`、`gratitude`、`attraction` | 亲近感、尊重、钦佩、忠诚、感激、甲受到乙吸引的程度。均为 0–100 |
| `fear`、`resentment`、`jealousy`、`guilt` | 畏惧、怨恨、嫉妒、愧疚。均为 0–100 |
| `address_form`（`social.AddressForm`） | 惯用称呼方式：`title` 头衔、`full_name` 全名、`surname` 姓氏、`given_name` 名字、`nickname` 昵称、`kinship` 亲属称谓 |
| `interaction_stance`（`social.InteractionStance`） | 本轮互动立场：`neutral` 中立、`cooperative` 合作、`conciliatory` 示好、`guarded` 戒备、`evasive` 回避、`confrontational` 对抗。下一模拟回合未重写则清空 |

例如 `changes.relationships` 中写 `{"anna->tursom":{"respect":80,"fear":40,"address_form":"title","interaction_stance":"guarded"}}`。下一轮即使改为合作，也不会自动修改尊重或畏惧。

## 属性期限

生命周期绑定在属性定义上，不改变值类型。原生结构体、组件、注册扩展、图节点和边共用同一种声明。例：挂载后有效两回合的通行许可：

```json
{
  "definitions": {
    "properties": {
      "local.authorized": {
        "type": "core.Boolean", "label": "通行许可",
        "lifecycle": {"turns": 2, "when": {"equals": true}, "on_expire": {"reset": false}}
      }
    },
    "components": {"local.Pass": {"properties": {"enabled": "local.authorized"}}}
  },
  "components": {"character:tursom": {"local.Pass": {"enabled": true}}}
}
```

- 正整数 `turns` 或 `minutes` 二选一。第 T 回合写入、期限 N 回合，在 T+N 回合到期；分钟同理。旧值在本步目标时钟到期后才结算规则和本轮写入。延迟加载按所在节点的时钟判断，不影响历史节点。
- `when: {equals: 值}` 可省略，比较值须符合属性类型。条件不再满足或回到重置值时取消期限。`refresh` 默认 `write`，同值显式赋值也续期；规则实际写入可续期。`once` 在有效期内保留首次期限。读取、复述和 `touch` 均不续期。
- `on_expire` 必填。`{"reset": 值}` 恢复为合法标量，不能生成引用。组件和图字段必填，只能重置；`"clear"` 仅用于可空原生字段，`"remove"` 仅用于删除整条扩展。扩展到期删除后需要重新声明。
- `Module.property(..., lifecycle={...})` 和 `definitions.properties` 接受同一份数据。已有属性期限时不能再给扩展实例指定 `remaining_minutes` 或实体回收策略。未声明属性期限的扩展仍可使用 `remaining_minutes`，其倒计时不随值更新重置。

## 复用属性与升级

类型、属性、组件和图类型统一使用限定名，如 `core.Integer`、`std.Percentage`、`biology.Body`、`core.Character`、`graph.Crystal`。图的直接声明使用 `graph.*`，注册类型包使用包名，故事动态声明使用 `local.*`。实例 ID 如 `character:tursom` 不变。创角控件的 `Text` 等、类型 IR 底层种类和宏观模拟的合并类型不是注册表引用。

带生命周期的临时状态也能直接绑定已注册属性：`{"property":"local.power","value":7,"remaining_minutes":10}`。放在相应 `extensions` 表里，直接复用类型、权限、标签和可见性。与组件一样，增减量必须符合类型的操作范围；不能通过实例修改元数据。跨档旅行的物品不转移来自来源档注册表的扩展。

v13 不兼容旧存档，也不提供迁移。自建卡的 `by_origin` 键须使用 `故事ID:起点`；更新包声明中的端点名，例如 `core.Character`，并用新版 SDK 重新编译 `story.rules/2`，装饰器只用 `id=` 指定规则 ID。

## 持久化

`definitions` 在开档时固定到本档内容寻址对象池，热帧 `$types` 保存规范化内容摘要。相同定义共享存储；新增定义只改变当前分支的新根。历史节点、撤销和复制使用各自的根，包文件变化不会追溯改写已开档内容。原生契约由引擎代码编译；角色、场景和结算仍依赖相同版本引擎与本地世界、故事配置。常驻服务处理请求时不检查 Python 源码变化，原生类型代码的修改在重启服务后生效。
