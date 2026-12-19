# Meanwhile 蓝图语言 `.mw` · 0.1

**状态：首版作者前端。** 一个文件声明一个包，生成现有 [BlueprintDoc](../../native/v2/crates/blueprint/src/ast.rs)，不经过 YAML，不引入第二套执行器。下文的 `@1` 是包版本，不是语言版本。宿主可直接扫描 `packs/<分组>/<包名>/blueprint.mw`。资源库和工作区仍使用标准文档，不会自动替换已有锁。

在仓库根目录安装 Rust 工具，试用[可运行样例](../../tests/sdk/fixtures/battle.mw)，不需要 Python 或运行中的服务：

```sh
cargo install --locked --path native/v2/crates/compiler --bin mwc
mwc syntax tests/sdk/fixtures/battle.mw
mwc check tests/sdk/fixtures/battle.mw
mwc export tests/sdk/fixtures/battle.mw > battle.json
mwc check --packs packs --summary
```

`mwc syntax -` 读取标准输入，只检查语法，可在声明边界恢复后继续报告语法错误。`mwc check` 严格检查完整包集，可加 `--summary` 输出编译摘要。存在依赖时应先用 `mwc check FILE --dep ...` 检查源文件，尤其是跨包谓词的实参名在导出后会变成位置参数。`check --packs DIR` 和 `export --packs DIR` 分别检查或导出整个两级包目录，采用与宿主相同的排序和冲突检查。

Rust 入口 `meanwhile_blueprint::mw::{lex, syntax_diagnostics, parse}` 和 `meanwhile_compiler::compile_mw` 可直接在进程内调用。词法流保留注释和空白；源码范围为 UTF-8 字节半开区间，显示行列从 1 开始，列按 Unicode 标量计数。编辑器接入时应按协商的编码转换位置。容错检查不生成可执行文档。

Python 兼容入口 `from meanwhile.sdk import parse_mw, compile_mw, MwError` 调用同一 `mwc`。`parse_mw(source, filename=...)` 返回可序列化文档，不代表已通过语义检查。`compile_mw(source, filename=..., dependencies=[...])` 校验完整包集并返回编译摘要。

## 1. 从一次拾取开始

下面是 [std.inventory](../../packs/rpg/inventory/blueprint.mw) 的节选。沿着 `PickUp → Relocated → FreeHands` 阅读，可以看到拾取和丢弃为什么能共用同一套位置更新规则。省略的 `movable`、`reachable`、`held` 等定义见原包。

```mw
pack std.inventory @1

component Item on node { name: str }

component Placement on node requires Item {
    at: node,
    relation: str,
    worn: bool = false,
}

index by_parent on Placement order by (at, relation, entity_id)

predicate owns(actor: node, item: node) =
    actor has Carrier and item has Placement
    and item:Placement.relation == "carried"
    and item:Placement.at == actor

event Relocated(actor: node, item: node, destination: node, relation: str)
event FreeHands(actor: node, item: node)

action PickUp(actor: node, item: node) requires write {
    guard movable(item: item)
    guard reachable(actor: actor, item: item) and not owns(actor: actor, item: item)

    emit Relocated { actor, item, destination: actor, relation: "carried" }
}

on Relocated {
    emit FreeHands { actor: event.actor, item: event.item }
    patch event.item:Placement {
        at: event.destination,
        relation: event.relation,
    }
}

query Inventory(actor: node) {
    scan by_parent prefix (actor, "carried") limit 256
    project where owns(actor: actor, item: node) {
        item: node,
        name: node:Item.name,
        held: held(actor: actor, item: node),
        worn: node:Placement.worn,
    }
}
```

这里的背包按位置索引查询，不假设存在一条 `Contains` 边。`patch` 没有写 `worn`，已有值就保持不变。`emit` 交给事务内的反应系统处理，不是发送外部通知。

## 2. 源码约定

- UTF-8，`//` 到行末为注释。缩进仅用于排版。块用 `{}`；参数、字段、集合元素用逗号分隔，允许尾逗号。语句由起始关键字和各自的语法定界，不用分号；换行等价于空格。表达式可以跨行。
- 标识符区分大小写，首版用 `[A-Za-z_][A-Za-z0-9_]*`。中文可用于注释和字符串。包名用点分段。关键字按上下文识别，`at`、`end` 等可以是字段名。禁止参数遮蔽隐式绑定及布尔、空值和逻辑运算关键字。
- 字符串可用单引号或双引号，支持转义当前引号以及 `\\`、`\n`、`\r`、`\t`。`true`、`false`、`null` 是字面量。整数为有符号 64 位十进制，精确数用 `decimal("1.25")`、`rational("1/3")`，不接受裸浮点数。
- 表达式直接跨行书写，不支持用行尾反斜杠续行。输出时按字符串的实际值重新转义，统一使用双引号。例如 `'it\'s "ok"'` 和 `"it's \"ok\""` 都输出为 `"it's \"ok\""`。
- 同一命名空间内重复声明、重复字段、重复实参均报错，不取最后一个。允许前向引用；保留各反应的源码顺序，不按名称重排。

### 包、组件和类型

```mw
pack demo.wardrobe @1
use std.inventory @1

open enum Slot { "coat", "shoes" }
enum State { "clean", "dirty" }

component Garment on node requires std.inventory::Item {
    slot: Slot,
    state: State = "clean",
    wear: int min 0 max 100 = 0,
    note: str? = null,
}

capability Wearable = self has Garment
```

`use` 声明精确依赖，不导入短名。`std.inventory::Item` 写入标准文档时是 `std.inventory.Item`。本包用短名。跨包字段访问写 `item:std.inventory::Item.name`，其中 `:` 选择组件，`::` 分隔包路径和声明名。依赖可见性仍由 v2 检查。

| 源码 | 标准表示或约束 |
| --- | --- |
| `node`、`edge`、`ref` 作为值类型 | `ref(node)`、`ref(edge)`、`ref`；是实体引用，不是 ID 字符串 |
| `int`、`bool`、`str`、`decimal`、`rational` | 保持原类型，不隐式转型 |
| `T?`、`[T]`、`[T?]` | `optional(T)`、`list(T)`、`list(optional(T))`；拒绝 `T??` |
| `enum`、`open enum` | 封闭或开放的具名枚举；值写字符串，由目标类型校验 |
| `extend enum demo.wardrobe::Slot { "hat" }` | 扩展已依赖包中的开放枚举；不得重复成员 |
| `on node`、`on edge`、`on any` | 组件适用目标。`on edge indexed` 对应 `edge_index: true`，不是有序索引 |
| `requires A, B` | 同一实体需要这些组件，不会自动创建它们 |

字段按 `名称: 类型 [min 下界] [max 上界] [= 默认值]` 书写。默认值只允许标准字段模式可接受的常量，省略默认值和显式 `null` 不等价。枚举语法针对当前工作树中的枚举模型，未支持枚举的编译器应明确拒绝。

作用域槽复用字段声明，必须明确选择 `ordinary` 或 `privileged`，对应 `scope_facets` 中的 `privileged` 标志。声明不授予访问权限，也不创建绑定。参见 [std.cognition](../../packs/std/cognition/blueprint.mw)。

## 3. 表达式与名字

**用 `:` 选择实体上的组件，用 `.` 访问成员。** 例如 `event.item:Placement.at` 先取事件的 `item` 字段，再选中该实体的 `Placement` 组件，最后读取 `at`。组件访问的冒号两侧不留空格；类型标注、具名参数和记录字段的冒号后留一个空格。这是排版约定，解析由语法位置决定，例如 `name: node:Item.name` 中第一个冒号分隔键和值，第二个选择组件。

| 写法 | 生成的 v2 表达式 |
| --- | --- |
| `item has Placement` | `has(item, Placement)` |
| `item lacks Seal` | `not has(item, Seal)` |
| `item:Placement.at` | `get(item, Placement.at)` |
| `event.item:Placement.at` | `get(event.item, Placement.at)` |
| `item:Placement.at:Carrier.scene` | `get(get(item, Placement.at), Carrier.scene)` |
| `choose(ok, a, b)` | 保留 `choose`，只求值选中的分支 |
| `owns(item: node, actor: actor)` | 按形参名排序，生成 `owns(actor, node)` |

访问链从左到右逐级检查类型。例如 `item:Placement.at` 的类型是 `node`，因此可以直接接 `:Carrier.scene`，跨实体访问不需要额外的括号。

只有实体引用才能继续访问组件。例如 `actor:Health.hp:Identity.name` 中的 `hp` 是 `int`，编译器应在 `Identity` 处报错。引用类型也不保证目标实体拥有相应组件；访问缺失的组件不会自动得到 `null`，可用 `item has Placement and item:Placement.at has Carrier` 逐级短路检查。

运算符从高到低：字段访问、调用及括号；一元 `-`；`* / %`；`+ -`；`== != < <= > >= has lacks`；`not`；`and`；`or`。算术同级左结合，比较不连写，`has/lacks` 右侧是组件名。`and/or` 短路。前端按解析树、优先级和结合性输出必要的括号。例如 `((a * b) + c)` 输出为 `a * b + c`，而 `(a + b) * c`、`a - (b - c)` 和 `(a < b) == (b < c)` 保留括号。

自定义谓词调用必须写 `名称: 表达式`，不依赖形参声明顺序。[现有编译器](../../native/v2/crates/compiler/src/passes/expr.rs)按有序映射绑定位置参数，前端检查缺项、多项、重复项，再按形参名排序输出。内建函数仍按位置调用。无显式参数的能力使用隐式 `self`，如 `Wearable(item)`。不支持递归谓词。

### 组件成员与静态解析

**组件决定实体拥有哪些能力，但不替实体决定使用哪种能力。** 每次访问都要写明组件，哪怕只有一个匹配项。编译器按组件全名和成员名确定实现，不从实体当前的组件集合中搜索。不同组件可以有同名成员；同一组件内字段、属性、函数、动作共享名字，不能重名。

| 成员 | 使用方式 | 含义 |
| --- | --- | --- |
| 字段 | `actor:Health.hp` | 存储的状态，可作为写入目标 |
| `property` | `actor:Health.alive` | 只读计算值，不存档、不带括号 |
| `fn` | `actor:Warrior.canAttack(target)` | 纯函数，返回值可用于表达式 |
| `action` | `call actor:Warrior.Attack(target)` | 动作语句，不产生表达式值 |

```mw
component Health on node { hp: int min 0 }
component Warrior on node requires Health { strength: int min 1 }
event Damaged(source: node, target: node, amount: int)

property alive on Health -> bool {
    return self:Health.hp > 0
}

fn canAttack(target: node) on Warrior -> bool {
    return self:Health.alive and target has Health and target:Health.alive
}

action Attack(target: node) on Warrior requires write {
    guard self:Warrior.canAttack(target)
    emit Damaged { source: self, target, amount: self:Warrior.strength }
}

action Battle(attacker: node, target: node) requires write {
    guard attacker has Warrior
    call attacker:Warrior.Attack(target)
}
```

`on Warrior` 指定成员所属的组件，`self` 绑定到调用处冒号左边的实体，不是组件值。成员函数和动作按声明顺序接收位置实参，区别于已有 `predicate` 的具名调用。`property` 和 `fn` 的主体只有一条 `return` 表达式，不得写状态、发事件或调用动作。`set`、`patch`、`step` 和 `transfer` 只能写存储字段。

`actor.Attack(target)`、`call actor.Attack(target)` 和省略 `call` 的 `actor:Warrior.Attack(target)` 都是编译错误。即使实体同时拥有 `Warrior` 和 `Mage`，`call actor:Warrior.Attack(target)` 也只会调用战士实现。执行时仍须确认接收者拥有可见的 `Warrior` 组件；缺失时不回退到 `Mage`。详见[组件成员与静态调用](meanwhile_domain_language.md)。

## 4. 动作、反应和只读查询

**条件失败的后果要能从关键字看出来。**

| 写法 | 目标及失败行为 |
| --- | --- |
| `action … requires write` | 必填 `required_perm`；声明权限要求，不授予权限 |
| `guard expr` | 只在动作开头出现，依次进入 `ActionSpec.guards`；失败拒绝事务 |
| `check expr` | 在当前位置执行 `ActionStmt::Guard`，包括循环体内；失败拒绝事务，不是 `continue` |
| `call actor:Warrior.Attack(target)` | 在当前事务内执行指定动作，检查其权限和守卫；失败拒绝整个事务 |
| `on Event when expr` | 进入 `ReactionRule.where`；条件为假仅跳过该反应 |
| `project where expr { … }` | 只对符合条件的行投影，不拒绝事务 |

权限名取自 `ActionPerm`：`read`、`write`、`approve`、`author`、`export`、`system_sync`。`on Event { … }` 反应不能声明自己的权限。反应只能看到事件字段及当前上下文允许的绑定，不能捕获发起动作的参数。

```mw
patch item:DueAt { clock, at, active: true }
set item:DueAt.active = false
transfer amount from source to destination field Lot.quantity
emit AlarmDue { item, clock, at }
deliver alarm { message: item:TimedAlarm.message }
```

`patch` 先求出各字段的值，再合并一次；`set` 只写一个字段。两者都经过原有组件校验，不能靠省略字段清空组件。`transfer` 保留为单个原语。记录中的 `{ clock }` 等价于 `{ clock: clock }`，不能用路径做简写。事件字段在 `emit` 处求值；`deliver` 对应投递操作，不能替代 `emit`。

`query` 与 `view` 共用只读语法，但保留不同的声明类别，不允许同名。查询体按书写顺序生成 `QueryStmt`，不自行移动过滤器。`scan` 对应 `index_range`，必须指定 `limit`；`first` 对应 `index_min`。`prefix` 按索引键顺序匹配，后续 `gt`、`lte` 分别是开下界和闭上界。`project` 输出一行的字段，不是提前退出的 `return`。

## 5. 完整试写：步进时钟

下例与 [std.time_stepped](../../packs/std/time_stepped/blueprint.mw) 对照。[回归测试](../../tests/sdk/test_mw_runtime.py)直接提取这段源码，比较标准文档、编译摘要和内存工作区的运行结果。

```mw
pack std.time_stepped @1

component SteppedClock on node {
    now: int min 0 = 0,
    unit: str = "minute",
}

component DueAt on node {
    clock: node,
    at: int,
    active: bool,
}

component TimedAlarm on node requires DueAt { message: str }
component Wakes on edge indexed {}

capability AdvancableClock = self has SteppedClock
index stepped_due on DueAt where active == true order by (clock, at, entity_id)

hook BreakpointSource(clock: node, now: int, target: int) -> int? reduce min_non_null

event IntervalElapsed(clock: node, start: int, end: int, checkpoint: bool)
event PointReached(clock: node, at: int)
event AlarmDue(item: node, at: int, clock: node)

action Initialize(clock: node, now: int, unit: str) requires author {
    guard clock lacks SteppedClock
    guard now >= 0 and len(unit) > 0
    patch clock:SteppedClock { now, unit }
}

action Schedule(item: node, clock: node, at: int) requires write {
    guard clock has SteppedClock and at > clock:SteppedClock.now
    patch item:DueAt { clock, at, active: true }
}

action Arm(item: node, clock: node, delay: int, message: str) requires system_sync {
    guard delay > 0 and len(message) > 0
    guard item lacks DueAt

    for node in item <- Wakes scan 2 limit 1 {
        check node == clock
        patch item:DueAt { clock, at: clock:SteppedClock.now + delay, active: true }
    }
    check item has DueAt
    set item:TimedAlarm.message = message
}

action Cancel(item: node) requires write {
    guard item has DueAt and item:DueAt.active
    set item:DueAt.active = false
}

action Advance(clock: node, delta: int) requires write {
    guard delta > 0
    step clock:SteppedClock.now to clock:SteppedClock.now + delta
        using stepped_due hook BreakpointSource limit 256 {
        emit IntervalElapsed { clock, start, end, checkpoint }
        yield boundary
    }
}

on IntervalElapsed when event.checkpoint {
    emit PointReached { clock: event.clock, at: event.end }
    barrier must_complete checkpoint { at: event.end }
}

on PointReached {
    for node in event.clock -> Wakes
        where node has TimedAlarm and node:DueAt.active
        scan 129 limit 128 {
        emit AlarmDue { item: node, at: event.at, clock: event.clock }
    }
}

on AlarmDue when event.item:DueAt.at == event.at and event.item:DueAt.clock == event.clock {
    set event.item:DueAt.active = false
    deliver alarm { at: event.at, message: event.item:TimedAlarm.message }
}

query NextDue(clock: node, through: int) {
    first stepped_due prefix (clock) gt clock:SteppedClock.now lte through
    project { item: node, at: node:DueAt.at }
}

view Clock(clock: node) {
    project { now: clock:SteppedClock.now }
}
```

**图遍历。** `seed -> Wakes` 沿出边，`seed <- Wakes` 沿入边；`Wakes` 是主过滤组件，必须有 `edge_index`。首版只绑定固定名 `node`。`where` 编译为图算子的 `node_filter`，不能捕获动作参数或 `event`；循环体可以使用外层参数或事件。`scan 129` 是邻居算子的结果上限，`limit 128` 是循环最多接受的条数。[运行时](../../native/v2/crates/runtime/src/pipeline.rs)在结果不完整或超出循环上限时拒绝执行，不静默处理前 128 条。保留两个数字是为了表达这种区别。

`<->` 表示双向。`via` 用 `edge` 过滤边；`where` 用 `node` 过滤节点。将 `scan N` 换成 `depth N` 表示有界的 `traverse`，它和单跳邻居查询的起点、去重语义不同。两者都必须写循环 `limit`。参见 [std.speech](../../packs/rpg/speech/blueprint.mw) 的 `Spoken` 和 `Utterance`。

**声明冲突路径。** `claim door path passage.lock` 在当前批次为实体 `door` 声明路径 `['passage', 'lock']`，相同实体上路径相同或互为前缀的声明会冲突。它不是字段赋值。参见 [std.spatial](../../packs/rpg/spatial/blueprint.mw)。

**时间与屏障。** `step` 是 `step_loop`，不是通用循环。`limit` 对应 `max_steps`，体内新增 `start`、`end`、`checkpoint`。`yield boundary` 是执行边界，不提交事务。`barrier` 后依次为种类、原因和字段；`must_complete` 不是自动确认。挂起和恢复由原有宿主协议负责。

## 6. 核心文法骨架

下列 EBNF 约定引号为字面符号，`[]` 为可选，`{}` 为重复。`list(X)` 表示逗号分隔、可带尾逗号的非空列表。`expr` 按第 3 节解析，包含 `access`。`refExpr` 的结果必须是实体引用；`slot` 最后一段必须是存储字段，`call` 最后一段必须是动作。显示主要产生式，不是解析器实现。

```ebnf
file      = "pack" path "@" uint { "use" path "@" uint } { decl } EOF ;
path      = id { "." id } ;
name      = [ path "::" ] id ;
type      = ( name | "[" type "]" ) [ "?" ] ;
params    = "(" [ list(id ":" type) ] ")" ;
record    = "{" [ list(id [ ":" expr ]) ] "}" ;
decl      = component | facet | enum | index | predicate | capability | hook | event
          | property | function | action | reaction | query ;
component = "component" id "on" ("node" | "edge" | "any") [ "indexed" ]
            [ "requires" list(name) ] "{" [ list(field) ] "}" ;
facet     = "facet" id ("ordinary" | "privileged") "{" [ list(field) ] "}" ;
field     = id ":" type [ "min" int ] [ "max" int ] [ "=" literal ] ;
enum      = ( [ "open" ] "enum" id | "extend" "enum" name ) "{" list(string) "}" ;
index     = "index" id "on" name [ "where" expr ] "order" "by" "(" list(id) ")" ;
predicate = "predicate" id params "=" expr ;
capability = "capability" id "=" expr ;
hook      = "hook" id params "->" type "reduce" id ;
event     = "event" id params ;
property  = "property" id "on" id result ;
function  = "fn" id params "on" id result ;
result    = "->" type "{" "return" expr "}" ;
action    = "action" id params [ "on" id ] "requires" perm "{" { "guard" expr } { stmt } "}" ;
reaction  = "on" name [ "when" expr ] block ;
block     = "{" { stmt } "}" ;
args      = "(" [ list(expr) ] ")" ;
member    = ":" name "." id ;
access    = ( id | "event" "." id | "(" expr ")" ) { member [ args ] } ;
refExpr   = access ;
slot      = refExpr member ;
stmt      = "check" expr | "patch" refExpr ":" name record | "set" slot "=" expr
          | "call" refExpr member args
          | "transfer" expr "from" expr "to" expr "field" name "." id
          | "claim" expr "path" path
          | "emit" name record | "deliver" path record
          | "barrier" ("ready" | "must_complete") id record | "yield" "boundary"
          | "step" slot "to" expr "using" name [ "hook" name ] "limit" uint block
          | "for" "node" "in" expr ("->" | "<-" | "<->") name [ "via" expr ] [ "where" expr ]
            ("scan" | "depth") uint "limit" uint block ;
query     = ("query" | "view") id params "{" [ source ] "project" [ "where" expr ] record "}" ;
source    = "scan" name bounds "limit" uint | "first" name bounds ;
bounds    = [ "prefix" "(" list(expr) ")" ] [ "gt" expr ] [ "lte" expr ] ;
```

## 7. 实现边界与验收

前端在 [meanwhile_blueprint::mw](../../native/v2/crates/blueprint/src/mw/) 中实现，[mwc](../../native/v2/crates/compiler/src/bin/mwc.rs) 和 Python 适配器共用这套实现。成员限本包定义和调用，具体限制见[静态展开](meanwhile_domain_language.md#与-v2-的实现边界)。实体创建与删除、全文检索、最短路、安装与迁移等未覆盖的构造请继续使用原蓝图。没有通用的 YAML 到 `.mw` 自动转换，不会执行任意脚本。

1. **编译入口**：源码解析为带位置的语法树，解析名字和语法糖，生成 `meanwhile.blueprint/2` 文档。`ExprAst` 目前是字符串，需用固定的表达式打印规则生成。交给现有编译器完成类型、权限声明、依赖与预算检查，不改六入口 ABI。
2. **诊断**：保留文档路径到源位置的映射。例如 `actions.Schedule.body.0.fields.at` 应定位到 `patch` 的 `at`，而非生成文档第一行。重复定义同时标记两处；缺少 `requires` 或循环上限在语法阶段报错。
3. **一致性**：不改变词法单元的排版和注释、冗余括号、同一字符串的不同引号写法应生成相同的标准文档。`PackDigest` 按规范化的表达式结构计算，不依赖源码排版。与 YAML 对照时还应检查声明、指令顺序和场景结果。
4. **回归命令**：`cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-blueprint -p meanwhile-compiler` 验证 Rust 工具链；`python -m pytest -q tests/sdk tests/apps/test_mw_loading.py` 验证 SDK 和宿主。时钟验证初始化、排程、取消、跨检查点挂起与恢复；战斗验证同名实现、组件缺失、内层守卫和事务回滚。第 1 节是省略其他声明的片段，不能单独编译。
