# Meanwhile 蓝图语言 `.mw` · 0.2

**作者约定：代码标识符统一用英文 ASCII。** 组件、枚举类型、事件、动作和视图用 `PascalCase`，枚举成员、函数、参数、字段与局部变量用 `lowerCamelCase` 或沿用所在包的英文风格。用 `Withdrawal.status` 和 `WithdrawalStatus.pending` 表示内部状态，用 `guide` 或视图输出「待审核」等中文文案。此约定同样适用于 AI 生成的示例。

目录包和独立文件都生成一个 [BlueprintDoc](../../native/v2/crates/blueprint/src/ast.rs)，不经过 YAML，不引入第二套执行器。下文独立文件的 `@1` 是包版本，不是语言版本。资源库和工作区仍使用标准文档，不会自动替换已有锁。

0.2 用 `fn` 统一纯计算，用 `match` 表达分支，优先用 ECS 建模业务。第 8 节以[提现与审核打款](meanwhile_withdrawal.md)说明关系、状态和工具边界。旧源码见[迁移说明](meanwhile_domain_language.md#从-01-迁移源码)。

在仓库根目录安装 Rust 工具，试用[可运行样例](../../tests/sdk/fixtures/battle.mw)，不需要 Python 或运行中的服务：

```sh
cargo install --locked --path native/v2/crates/compiler --bin mwc
mwc syntax tests/sdk/fixtures/battle.mw
mwc check tests/sdk/fixtures/battle.mw
mwc export tests/sdk/fixtures/battle.mw > battle.json
mwc check --packs packs --summary
mwc check docs/v2/examples/survey/reading.mw --dep packs/std/math/blueprint.mw
mwc check docs/v2/examples/generics.mw --dep packs/std/checks/blueprint.mw
mwc check docs/v2/examples/api_types.mw
mwc check docs/v2/examples/api_catalog.mw --dep docs/v2/examples/api_shared.mw
mwc check docs/v2/examples/checks.mw --dep packs/std/checks/blueprint.mw
mwc check docs/v2/examples/withdrawal.mw
mwc check docs/v2/examples/withdrawal_checks.mw --dep docs/v2/examples/withdrawal.mw
mwc inspect docs/v2/examples/withdrawal.mw --field Withdrawal.status
mwc diagram docs/v2/examples/withdrawal.mw --field Withdrawal.status
```

`mwc syntax -` 读取标准输入，只检查语法，可在声明边界恢复后继续报告语法错误。`mwc check` 严格检查完整包集，可加 `--summary` 输出编译摘要。存在依赖时应先用 `mwc check FILE --dep ...` 检查源文件和跨包函数签名。`check --packs DIR` 和 `export --packs DIR` 分别检查或导出整个两级包目录，采用与宿主相同的排序和冲突检查。

Rust 入口 `meanwhile_blueprint::mw::{lex, syntax_diagnostics, parse}` 和 `meanwhile_compiler::compile_mw` 可直接在进程内调用。词法流保留注释和空白；源码范围为 UTF-8 字节半开区间，显示行列从 1 开始，列按 Unicode 标量计数。编辑器接入时应按协商的编码转换位置。容错检查不生成可执行文档。

Python 兼容入口 `from meanwhile.sdk import parse_mw, compile_mw, MwError` 调用同一 `mwc`。`parse_mw(source, filename=...)` 返回可序列化文档，不代表已通过语义检查。`compile_mw(source, filename=..., dependencies=[...])` 校验完整包集并返回编译摘要。

### 用 `pack.toml` 组织多个文件

看[距离测量示例](examples/survey)：[清单](examples/survey/pack.toml)声明 `demo.survey` 和依赖版本，[reading.mw](examples/survey/reading.mw) 直接用 [sample.mw](examples/survey/sample.mw) 的组件和函数。创建同目录 `.mw` 就会加入编译，草稿请放子目录。成员只写完整声明，不写下文独立文件示例中的 `pack`、`use` 头。跨包仍写 `std.math::isqrt`。文件名按 UTF-8 字节升序排列，前向引用不受影响；多个文件的 `on` 按此顺序追加，顺序敏感的反应建议保留在同一文件。

`check`、`export`、`inspect`、`diagram` 对包目录、`pack.toml` 或任意成员检查或导出整包。`syntax` 只检查指定文件。Rust 用 `package::parse_header` 和 `mw::parse_package` 解析具名快照；Python 用 `meanwhile.sdk.mw.read_documents([Path('docs/v2/examples/survey')])` 按路径读取。纯文本入口不会通过 `filename` 查找磁盘依赖。详见[目录包与迁移](mw_package_design.md)。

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

fn owns(actor: node, item: node) -> bool {
    return actor has Carrier and item has Placement
        and item:Placement.relation == "carried"
        and item:Placement.at == actor
}

event Relocated(actor: node, item: node, destination: node, relation: str)
event FreeHands(actor: node, item: node)

action PickUp(actor: node, item: node) requires write {
    guard movable(item)
    guard reachable(actor, item) and not owns(actor, item)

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
    project where owns(actor, node) {
        item: node,
        name: node:Item.name,
        held: held(actor, node),
        worn: node:Placement.worn,
    }
}
```

这里的背包按位置索引查询，不假设存在一条 `Contains` 边。`patch` 没有写 `worn`，已有值就保持不变。`emit` 交给事务内的反应系统处理，不是发送外部通知。

## 2. 源码约定

- UTF-8，`//` 到行末为注释。缩进仅用于排版。块用 `{}`；参数、字段、集合元素用逗号分隔，允许尾逗号。语句由起始关键字和各自的语法定界，不用分号；换行等价于空格。表达式可以跨行。
- 标识符区分大小写。仓库代码用 ASCII 字母、下划线和非首位数字。编译器也兼容汉字（统一汉字及扩展 A、B），包名用点分段且仍限 ASCII。单个名称最多 128 个 UTF-8 字节。关键字按上下文识别，`at`、`end` 等可以是字段名。禁止参数遮蔽隐式绑定及布尔、空值和逻辑运算关键字。
- 字符串可用单引号或双引号，支持转义当前引号以及 `\\`、`\n`、`\r`、`\t`。`true`、`false`、`null` 是字面量。整数为有符号 64 位十进制，`1.25`、`-2e-3`、`1E+6` 为 `float`，精确数用 `decimal("1.25")`、`rational("1/3")`。
- 表达式直接跨行书写，不支持用行尾反斜杠续行。输出时按字符串的实际值重新转义，统一使用双引号。例如 `'it\'s "ok"'` 和 `"it's \"ok\""` 都输出为 `"it's \"ok\""`。
- 同一命名空间内重复声明、重复字段、重复形参均报错，不取最后一个。允许前向引用；保留各反应的源码顺序，不按名称重排。

### 包、组件和类型

```mw
pack demo.wardrobe @1
use std.inventory @1

open enum Slot { coat, shoes }
enum State { clean, dirty }

component Garment on node requires std.inventory::Item {
    slot: Slot,
    state: State = .clean,
    wear: int = 0,
    note: str? = null,
    check WearRange: wear >= 0 and wear <= 100
}

fn wearable(item: node) -> bool { return item has Garment }
```

`use` 声明精确依赖，不导入短名。`std.inventory::Item` 写入标准文档时是 `std.inventory.Item`。本包用短名。跨包字段访问写 `item:std.inventory::Item.name`，其中 `:` 选择组件，`::` 分隔包路径和声明名。依赖可见性仍由 v2 检查。

| 源码 | 标准表示或约束 |
| --- | --- |
| `node`、`edge`、`ref` 作为值类型 | `ref(node)`、`ref(edge)`、`ref`；是实体引用，不是 ID 字符串 |
| `int`、`float`、`bool`、`str`、`decimal`、`rational` | 保持原类型，不隐式转型 |
| `T?`、`[T]`、`[T?]` | `optional(T)`、`list(T)`、`list(optional(T))`；拒绝 `T??` |
| `enum`、`open enum` | 分别声明封闭、开放的具名枚举；成员直接写标识符 |
| `extend enum demo.wardrobe::Slot { hat }` | 扩展已依赖包中的开放枚举；不得重复成员 |
| `on node`、`on edge`、`on any` | 组件适用目标。`on edge indexed` 对应 `edge_index: true`，不是有序索引 |
| `requires A, B` | 同一实体需要这些组件，不会自动创建它们 |
| `component Price { ... }` | 不带 `on` 的组件定义一种值类型，不占用实体组件槽 |
| `Map<str, Price>` | 字符串键的字典；导出为 `map(str,Price)`，每项按 `Price` 校验 |

字段只写 `name: type [= defaultValue]`。数值范围与其他条件统一写为组件级具名 `check`；不再接受字段修饰符 `min`、`max`。默认值只允许标准字段模式可接受的常量，省略默认值和显式 `null` 不等价。默认值参与合并后再校验，不将任意谓词反推成字段上下界。

作用域槽复用字段声明，必须明确选择 `ordinary` 或 `privileged`，对应 `scope_facets` 中的 `privileged` 标志。声明不授予访问权限，也不创建绑定。参见 [std.cognition](../../packs/std/cognition/blueprint.mw)。

### 组件值与局部定义

**定义的位置决定名字在哪里可见，字段的类型决定数据如何存储。** 例如售价、原价是两个独立的值，不需要为每个价格创建节点。可直接运行 `mwc check docs/v2/examples/values.mw`，完整的[商品与递归菜单示例](examples/values.mw)还包括匿名类型、复制和读回。

```mw
pack demo.shop @1
component Price { cents: int, currency: str = "CNY", check CentsRange: cents >= 0 }
component Offer on node {
    component Window { begin: int, end: int }
    window: Window,
    sale: Price,
    original: Price,
}
node item {
    Offer { window: { begin: 1, end: 7 }, sale: { cents: 600 }, original: { cents: 900 } }
}
action Discount(item: node, cents: int) requires write {
    set item:Offer.original = item:Offer.sale
    set item:Offer.sale.cents = cents
}
```

- **定义与作用域**：顶层 `Price` 可在本包使用，也可由显式依赖方写作 `demo.shop::Price`。`Window` 只在 `Offer` 与其局部定义中可见，允许前向引用和内层遮蔽。写 `component Window` 不创建字段；只用一次也可以写 `window: component { begin: int, end: int }`。两个父组件下同名同形的局部类型仍是不同类型。局部声明不能带 `on`。实体组件不能作为值类型，值类型不能挂载、`has`、`requires` 或声明实体成员。
- **构造与更新**：创建、`patch` 和 `set` 中的 `{ ... }` 与 `[ ... ]` 由目标字段提供类型，不做通用记录推断。构造按声明补默认值；`Price?` 允许传 `null`，只有 `Price? = null` 才能在构造时省略。整体赋值替换旧对象，不递归合并。宿主传入的记录是完整的 `map` 值，必须包含所有键。`set item:Offer.sale.cents = cents` 仅更新该子字段，再按根字段校验和写回；失败回滚整笔事务。复制记录内的 `node` 仍是复制引用，不会复制被引用的实体。
- **读取**：`item:Offer.sale.cents` 连续读取值字段；`price: Price` 参数可以写 `price.cents`。在点选表达式中，同名参数优先于枚举类型名。可空记录和列表不支持直接点选或下标更新。`component Menu { children: [Menu] = [] }` 合法；`component Loop { next: Loop }` 没有有限实例，编译时报错。
- **导出**：用 `mwc export` 或 `parse_mw` 查看 `value_types` 的完整模式，例如 `Price`、`Offer::Window`。字段中的短名由声明作用域解析；编译后是 `record(demo.shop.Price)`、`record(demo.shop.Offer::Window)`。`::` 在导出的局部路径中表示归属，不能用来从外部引用私有类型。`--summary` 仍只给出摘要，不代替完整模式。运行时使用嵌套 `map` 和 `list`，不是扁平的 `sale__cents`。
- **边界**：局部定义最多嵌套 32 层，类型字符串受 128 字节限制；值验证最多嵌套 64 层。构造表达式共享 VM 的 64 个寄存器槽位，过宽的字面量会被拒绝，这不是声明字段数的上限。记录不作有序索引键或索引过滤输入；暂不支持原地更改已锁定的值类型布局。旧工具不能读取新模式，编译器和运行时需一起更新。

### 组件级 `check`：每次写入都要满足的规则

在字段后写 `check 规则名: 布尔表达式`。例如，历史价格的查询范围是 1 至 7300 天，默认 365 天。把规则放在请求值上，不必在每个使用它的动作里重复校验。

```mw
pack demo.history @1
use std.checks @1

component HistoryRequest {
    days: int = 365,
    check ValidDays: customBusinessRule(days)
}
fn customBusinessRule(days: int) -> bool {
    return std.checks::within<int>(days, 1, 7300)
}
component Search on node {
    request: HistoryRequest,
    key: str,
    check KeyRequired: std.checks::nonEmpty(key)
}
node sample { Search { request: {}, key: "game" } }
```

- **挂在哪里**：实体组件、顶层值、具名或匿名局部值、泛型组件都支持。每条规则在所属类型内有唯一名称，必须返回非空 `bool`。先声明字段和局部类型，再写规则；最后一个字段与第一条规则之间用逗号分隔，规则之间可以省略逗号。`check: bool` 仍是普通字段。组件级规则不改变动作里的 `guard` 和 `check expr`。
- **能读什么**：直接引用当前候选值的字段，例如 `sale.cents <= original.cents`。可以调用本包或依赖包的纯函数，包括 `std.checks::ordered<int>(sale.cents, original.cents)`。编译器会检查内联后的所有分支，拒绝读图、实体存在性、端点、集合扫描和隐式上下文。`std.checks::accepts<int>` 需要读取规则节点，不能挂载；身份、库存和跨实体条件仍在动作中判断。
- **何时生效**：先合并默认值和本次编辑，完成类型与边界检查；再按字段名和列表下标检查非空子值，最后按规则名检查父组件。每次 `set` 单独生效，一次 `patch` 只看合并后的完整候选值。需要一起成立的改动应放进同一个 `patch`。[商品示例](examples/checks.mw)中原售价 600、原价 900，同时改为 1200 和 1300 合法；先单独改售价则被 `PriceOrder` 拒绝。
- **执行边界**：动作和查询收到的具名值参数、动作写入、反应、直接图编辑、初始数据、临时覆盖层接收和演进校验均检查规则。宿主输入的 `map` 仍需传完整键集合。规则返回假报 `SchemaInvalid`，提供子路径、规则名和定义位置，不回显候选值；求值出错和预算耗尽保留原错误。预演和提交都不会留下部分写入。目标蓝图有规则时，升级会在演进预算内重新检查历史值，即使只改了被调用的函数。
- **如何导出**：`mwc export docs/v2/examples/checks.mw` 中 `value_types.HistoryRequest.checks.ValidDays` 为 `customBusinessRule(days)`，实体规则在 `components.Offer.checks`。导出保留规则名和标准表达式；泛型实例名和字段投影使用编译器内部编码。它不会把任意函数自动反推为 `minimum` / `maximum`。`mwc check` 只做静态校验，实际候选值是否满足规则由运行时决定。

## 3. 表达式与名字

**用 `:` 选择实体上的组件，用 `.` 访问成员。** 例如 `event.item:Placement.at` 先取事件的 `item` 字段，再选中该实体的 `Placement` 组件，最后读取 `at`。组件访问的冒号两侧不留空格；类型标注、具名参数和记录字段的冒号后留一个空格。这是排版约定，解析由语法位置决定，例如 `name: node:Item.name` 中第一个冒号分隔键和值，第二个选择组件。

| 写法 | 生成的 v2 表达式 |
| --- | --- |
| `item has Placement` | `has(item, Placement)` |
| `item lacks Seal` | `not has(item, Seal)` |
| `item:Placement.at` | `get(item, Placement.at)` |
| `event.item:Placement.at` | `get(event.item, Placement.at)` |
| `item:Placement.at:Carrier.scene` | `get(get(item, Placement.at), Carrier.scene)` |
| `owns(actor, node)` | 按声明顺序调用 `owns(actor, node)` |

访问链从左到右逐级检查类型。例如 `item:Placement.at` 的类型是 `node`，因此可以直接接 `:Carrier.scene`，跨实体访问不需要额外的括号。

只有实体引用才能继续访问组件。例如 `actor:Health.hp:Identity.name` 中的 `hp` 是 `int`，编译器应在 `Identity` 处报错。引用类型也不保证目标实体拥有相应组件；访问缺失的组件不会自动得到 `null`，可用 `item has Placement and item:Placement.at has Carrier` 逐级短路检查。

运算符从高到低：字段访问、调用及括号；一元 `-`；`* / %`；`+ -`；`== != < <= > >= has lacks`；`not`；`and`；`or`。算术同级左结合，比较不连写，`has/lacks` 右侧是组件名。`and/or` 短路。前端按解析树、优先级和结合性输出必要的括号。例如 `((a * b) + c)` 输出为 `a * b + c`，而 `(a + b) * c`、`a - (b - c)` 和 `(a < b) == (b < c)` 保留括号。

普通函数和成员函数均使用位置参数。前端以 `p00000`、`p00001` 等内部参数名保留声明顺序，避免底层有序映射改变参数含义。跨包普通函数用 `demo.base::canReview(operator, order)` 这样的全名；多参依赖若没有明确的位置签名则拒绝调用。不支持递归。

### 枚举成员

**声明时写 `clean`，使用时写 `.clean` 或 `State.clean`。** 裸名 `clean` 在表达式中是普通名字，不会自动查找同名枚举成员。

- 已知枚举类型时可以省略类型名，保留点号。例如 `item:Garment.state == .clean`、`set item:Garment.state = .dirty`。字段和 `guide` 焦点的默认值也有声明类型，如 `statusFilter: WithdrawalStatus default .pending`。
- 没有预期类型时要写明枚举，如 `let initial = State.clean`。跨包显式引用写 `demo.wardrobe::Slot.hat`。编译器检查类型和成员，即使成员同名，不同枚举也不能混用。
- 旧源码中的引号写法仍受支持，如 `enum State { "clean", "dirty" }` 和 `item:Garment.state == "clean"`。普通字符串仍用引号，动态 `str` 不能当作枚举值。

### 集合查询与聚合

集合表达式在当前授权视图上计算**一个标量**。例如下面的独立包既能按组件选取所有批次，也能沿货架的出边统计重量：

```mw
pack demo.stock @1
component Lot on node { grams: int, check GramsRange: grams >= 0 }
component Holds on edge indexed {}

view Summary(rack: node, threshold: int) {
    project {
        found: exists lot has Lot where lot:Lot.grams > threshold,
        valid: forall lot has Lot { lot:Lot.grams >= 0 },
        batches: count lot has Lot,
        weight: sum lot in rack -> Holds where lot has Lot { lot:Lot.grams },
        smallest: min lot has Lot { lot:Lot.grams },
        largest: max lot has Lot { lot:Lot.grams },
    }
}
```

| 运算 | 投影与结果 | 空集（含全部被过滤） |
|---|---|---|
| `exists` | 无投影，首个符合条件的候选使结果为真 | `false` |
| `forall` | 布尔投影，首个假值使结果为假 | `true` |
| `count` | 无投影，返回 `int` | `0` |
| `sum` | 非空数值投影，返回同域数值 | 对应 `int`、`float`、`decimal` 或 `rational` 的零 |
| `min`、`max` | 非空数值投影，返回同域可空值，如 `int?` | `null` |

- `x has C` 对所有可读作用域中具有可见组件 `C` 的节点各绑定一次。`x in seed -> Link` 逐条已授权的索引边绑定对端节点，支持 `<-` 和 `<->`。自环按边一次，平行边不合并。不是按对端 ID 去重。旧式 `exists a -[e:Link]-> b` 仍判断指定端点之间是否有边。
- `where` 是可选的布尔条件，先过滤再投影。可以捕获外层参数，候选只在当前过滤、投影中可用。不向调用方暴露集合、函数值或迭代器。`count`、`exists` 的 `where` 后没有投影分隔符；和外层表达式组合时用括号明确范围，如 `(count x has Lot where x:Lot.grams > 0) >= 2`。
- 不允许集合与关系存在性扫描嵌套，包括通过 `fn` 间接嵌套。不允许在索引条件、迁移表达式或图计算算子内部启动集合扫描。可在动作、反应、纯函数及普通查询投影中使用。动作看到执行到该处的工作集，独立查询读已提交快照。
- 逐候选计入 `Scans`、`Nodes`，包括被 `where` 排除的可见候选；表达式按实际执行计 `VmOps`。短路以外必须完整遍历，预算耗尽、非法字段读取或算术溢出不返回部分值。当前组件来源可能扫描整个可读作用域，预算不是物理存储访问次数上限。可见集合不等于全世界；全局规则必须另外保证检查权限和覆盖完整。

实际跨包例子见 [WalletTotal](examples/withdrawal_checks.mw) 和[验证工具](examples/verification/README.md)。

### 字符串拼接与转换

用 `+` 拼接两个 `str`，用 `str(value)` 显式转换其他标量。两者都不需要 `use`。

```mw
pack demo.orders @1

fn orderId(sequence: int) -> str { return "order_" + str(sequence) }

fn receipt(name: str, amount: decimal) -> str {
    return name + "，金额：" + str(amount) + " 元"
}
```

`orderId(42)` 得到 `"order_42"`，可以直接用于 `node order id orderId(sequence) {}`。`"order_" + 42` 编译失败，不做隐式转换。`+` 从左到右结合；要先求和，写 `"合计：" + str(a + b)`。

| `str(value)` 输入 | 结果 |
| --- | --- |
| `str`、枚举 | 原文、枚举成员值，不加引号 |
| `bool` | `"true"` 或 `"false"` |
| `int`、`float` | 十进制文本，`str(1.0)` 得到 `"1"`，负零为 `"0"` |
| `decimal` | 不保留小数末尾的零，如 `decimal("12.50")` 转为 `"12.5"`。规范化系数的十进制指数绝对值超过 40 时输出 `系数e指数`，避免展开海量零 |
| `rational` | 约分后输出 `"2/3"` 这样的分数，分母为 1 时只输出整数 |

`null`、可空值、列表和实体引用不能直接转换。可空值先给出默认值，例如 `str(coalesce(count, 0))`。枚举参与拼接要显式转换。拼接和转换结果都是动态 `str`，不能当成枚举字面量赋值。每次拼接或转换按结果的 UTF-8 字节数计入预算，包括链式拼接的中间结果。

已有本包 `fn str` 优先于内建转换；要使用内建转换先改名。使用新表达式需同步更新 `mwc` 和运行时。

### 数学标准库

```mw
pack example.trajectory @1
use std.math @1

view Measure(x: float, y: float, samples: int) {
    project {
        distance: std.math::hypot(x, y),
        area: std.math::PI * x * x,
        root: std.math::isqrt(samples),
        ratio: float(samples) / 1e3,
        near: std.math::is_close(x, y, 1e-9, 1e-12),
    }
}
```

`float` 是有限 IEEE 754 binary64，适合近似计算。小数点两侧均须有数字；没有小数点和指数的 `1` 仍是整数。`float(n)` 显式转换 `int`，超过 2⁵³ 的整数可能舍入。表达式不隐式混合数值类型，`==` 和 `match` 按实际值比较。范围检查也用同域字面量，例如 `check RatioRange: ratio >= 0.0 and ratio <= 1.0`。协议示例：`{"t":"float","v":1.25}`；负零归一为正零，非有限数、除零、越界转换和产生非有限结果的运算报错。低于表示范围的极小数可能舍入为零。

完整签名见 [std.math @1](../../packs/std/math/blueprint.mw)。使用 `mwc check file.mw --dep packs/std/math/blueprint.mw` 检查上述示例。

| 函数 | 语义 |
| --- | --- |
| `abs`、`min`、`max`、`clamp`、`sign` | 同域数值，`sign` 返回 `int`；原有裸 `abs`、`clamp` 仍可用 |
| `isqrt`、`gcd`、`lcm` | 非负整数平方根向下取整、最大公约数、最小公倍数 |
| `floor_div`、`ceil_div`、`round_div`、`mul_div(a,b,d)` | 整数商向下、向上、最近舍入；最后一项以 i128 计算 `a*b/d`，向零截断 |
| `floor`、`ceil`、`round`、`trunc` | 返回 `float`；加 `_int` 后缀则检查范围并返回 `int`。显式 `round` 系列恰好一半时远离零 |
| `sqrt`、`cbrt`、`pow`、`hypot` | 浮点平方根、立方根、幂、二元欧氏长度 |
| `exp`、`exp2`、`expm1`、`log`、`log2`、`log10`、`log1p` | `log` 为自然对数；`expm1(x)` 和 `log1p(x)` 适合接近零的输入 |
| `sin`、`cos`、`tan`、`asin`、`acos`、`atan`、`atan2(y,x)`、`sinh`、`cosh`、`tanh` | 三角函数以弧度为单位；另有双曲函数 |
| `is_close(a,b,rel,abs)` | 两容差非负，判断 `\|a-b\| ≤ max(abs, rel * max(\|a\|, \|b\|))` |
| `PI`、`E`、`TAU`、`SQRT_2`、`LN_2`、`LN_10` | 零参数 `float` 常量，限定名后可省略 `()` |

`native fn` 没有函数体。只有注册包能声明匹配的函数，`number` 在原生签名中代表同一个数值域。标准文档以 `natives` 存储位置类型数组和返回类型；编译器检查完整签名和依赖可见性，直接生成 VM 内建调用，不查找外部代码。使用新语法需同步升级 `mwc`、`meanwhile_v2` 和客户端。

### 泛型值组件与字典

如果响应外层的字段固定、内部数据类型因接口而异，可写一个值组件模板。完整可运行的[目录示例](examples/api_types.mw)还包括字段说明、初始化、替换和读取。

```mw
pack demo.search @1
component Response<T> { code: int, data: T }
component Page<T> { items: [T], total: int, check Total: total >= len(items) }
component Price { cents: int, check NonNegative: cents >= 0 }
component GameCard { prices: Map<str, Price>, ratings: Map<str, Map<str, str>> = {} }
component Result { body: Response<Page<GameCard>> }
```

- **何时展开**：不带 `on` 且至少有一个开放形参的组件按使用点展开。可前向引用。相同实参只生成一份具体模式；未引用的模板检查声明语法，不对假想实参检查规则。形参须在类型位置使用。包内展开共用 200,000 词元预算，开放模板重放的词元文本另限 8 MiB。链接阶段还限制模板展开字节和替换步数。
- **类型边界**：开放形参可接收基础类型、枚举、顶层值组件、具名联合、列表、可空值、字典和具体泛型值。`Pair<T, N: number>` 的 `N` 仍只接收数值类型。不能捕获局部类型或把 `on node` 的组件当值。实例短名和字段类型分别受 128 字节限制，类型实参嵌套最多 16 层。
- **跨包**：可写 `Page<other.pack::Card>`，也可在 `use demo.shared @1` 后写 `demo.shared::Response<demo.shared::Page<Card>>`。实参 `Card` 在使用包查找；模板中的局部类型、规则和函数在定义包查找。模板包不会因此获得任意读取业务包类型的权限。参见[模板包](examples/api_shared.mw)和[调用包](examples/api_catalog.mw)。
- **导出**：`mwc export` 一次导出一个包。同包实例可直接沿字段 `type` 查找 `value_types`。`value_templates` 保留有序形参、数值限制、字段、局部定义和规则；`value_applications` 记录模板名与实参，也保存模板内尚待替换的嵌套应用。跨包实例在依赖集齐后才生成。工具应使用表中的关联，不拼接内部实例名。重新编译标准文档无需访问模板源码。
- **字典与记录**：`{ "cn.web": { cents: 500 } }` 在 `Map<str, Price>` 位置构造字典。键可以是标识符或字符串，不能重复；键集合不固定，每个值必须同型。空字典写 `= {}`，标量、列表和字典可以作字典默认项；非空组件值在构造处提供。`Map<str, Price?>` 允许空值，`Map<str, Price>?` 允许整个字典为空。`?` 不代表 HTTP 字段可省略。
- **操作**：`len(prices)` 统计键数；`contains(prices, region)` 判断键是否存在。`prices["cn.web"].cents`、`prices[region].cents` 接受字符串字面量或非空 `str` 表达式。缺键报错，不等同于键存在且值为 `null`；可写 `contains(prices, region) and prices[region].cents >= 0`。下标只读，写入时整体替换字典。字典不作有序索引键。底层复用 `BTreeMap<String, Value>`，按键序校验子值；规则错误中的 `[#0]` 表示该序列的第一项，不回显请求中的键。记录和字典共用 `map` 值编码，但前者必须包含模式中声明的完整字段集合。

### 具名联合：只在形状确实互斥时使用

相同字段、仅状态不同的情况优先用枚举，普通互斥条件用 `check`。必须在不同对象形状中选一个时，仍使用 `component`：

```mw
pack demo.assets @1
component Image { url: str }
component Video { seconds: int, check Duration: seconds > 0 }
component Media = Image | Video
component Card on node { preview: Media }
node sample { Card { preview: { video: { seconds: 30 } } } }
```

`Media` 是值类型，不占实体组件槽。`value_unions.Media` 导出 `image → Image`、`video → Video`。分支须是至少两个不同的具名记录，键由短名的首个 ASCII 字母小写得到；重名会被拒绝。构造和宿主传参必须显式给出且只给出一个分支，按所选类型校验其字段与规则。不支持直接点选不确定的分支字段；用 [`match` 绑定已选分支](#82-条件分支统一用-match)，如 `.video(video) => video.seconds`。递归联合必须有有限构造路径。

这里的单键对象是 **MW 已解码值**，不要求外部接口改变 JSON。由接入层根据原协议决定分支，不能按声明顺序试到第一个成功为止。JSON Schema `anyOf`、对象内互斥字段及允许全部缺省的 protobuf `oneof` 不能直接等同于此语法。

### 有限类型集合上的泛型

组件、普通函数和组件的纯成员函数可以声明一至两个类型参数，调用时显式指定。用 [std.checks](../../packs/std/checks/blueprint.mw) 的 `within` 复用上下界规则：

```mw
pack demo.window @1
use std.checks @1

component Window<T: number> on node { first: T, last: T }

fn covers<T: number>(x: T) on Window<T> -> bool {
    return std.checks::within<T>(x, self:Window<T>.first, self:Window<T>.last)
}

node example { Window<int> { first: 1, last: 7300 } }

view Test(item: node, days: int) {
    project where item has Window<int> { ok: item:Window<int>.covers(days) }
}
```

- `T: number` 限定为 `int`、`float`、`decimal`、`rational`；`T` 不写约束时还包括 `str`、`bool`、`node`、`edge`。`number` 本身不是字段类型。`Pair<A, B: number>` 中只有 B 限定为数值。实参按声明次序绑定，不隐式转换，也不从值参数猜测类型。
- 可以在声明体中用 `T?`、`[T]`、`[T?]`，或将 `T` 传给另一项泛型。`Range<int>` 和 `Range<float>` 是两种组件，可挂在同一实体，不共享值。带 `on` 的组件、函数和仅有数值形参的值组件仍采用有限展开，不接受复合实参；`node` 仍是引用。`action`、`event`、`view` 等未增加类型形参。
- 接收组件决定成员实现。例中的 `.covers(days)` 已经选定 `Window<int>`，不用给成员再传类型实参。跨包仍以 `包::函数<类型>(...)` 或 `包::组件<类型>` 引用，不允许跨包调用成员。`std.checks::accepts<int>(rule, days)` 在节点没有 `Range<int>` 时返回假；`within<int>(days, 1, null)` 只有下界。普通函数只有显式挂在 `check` 上才会自动拦截写入。
- `mwc` 检查全部允许的具体实例，包括未调用的实例。每项声明最多 64 个实例，每个包按泛型体展开后的有效词元累计上限 200,000。类型参数只在类型位置替换。`__mw_generic_` 保留给内部符号；具体短名受 128 字节上限约束。
- `mwc export` 仍输出普通 `meanwhile.blueprint/2`，实例名由声明名和有序类型实参确定，和调用顺序无关。工具读标准文档中的实际名称，不自行拼接内部名称。旧编译器不能解析新源码；处理源码、打包或生成协议时使用新 `mwc`。这不是运行时泛型或新的值编码。已有工作区锁不会自动升级。

完整运行样例：[同一实体上的两个区间](examples/generics.mw)。

### 组件成员与静态解析

**组件决定实体拥有哪些能力，但不替实体决定使用哪种能力。** 每次访问业务成员都要写明组件，哪怕只有一个匹配项。编译器按组件全名和成员名确定实现，不从实体当前的组件集合中搜索。不同组件可以有同名成员；同一组件内字段、函数、动作共享名字，不能重名。

| 成员 | 使用方式 | 含义 |
| --- | --- | --- |
| 字段 | `actor:Health.hp` | 存储的状态，可作为写入目标 |
| 无参 `fn` | `actor:Health.alive()` | 只读计算值，不存档 |
| `fn` | `actor:Warrior.canAttack(target)` | 纯函数，返回值可用于表达式 |
| `action` | `call actor:Warrior.Attack(target)` | 动作语句，不产生表达式值 |

```mw
component Health on node { hp: int, check HpRange: hp >= 0 }
component Warrior on node requires Health { strength: int, check StrengthRange: strength >= 1 }
event Damaged(source: node, target: node, amount: int)

fn alive() on Health -> bool {
    return self:Health.hp > 0
}

fn canAttack(target: node) on Warrior -> bool {
    return self has Health and self:Health.alive() and target has Health and target:Health.alive()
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

`on Warrior` 指定成员所属的组件，`self` 绑定到调用处冒号左边的实体，不是组件值。成员函数和动作按声明顺序接收位置实参。`fn` 的主体只有一条 `return` 表达式，不得写状态、发事件或调用动作。`set`、`patch`、`step` 和 `transfer` 只能写存储字段。

`actor.Attack(target)`、`call actor.Attack(target)` 和省略 `call` 的 `actor:Warrior.Attack(target)` 都是编译错误。即使实体同时拥有 `Warrior` 和 `Mage`，`call actor:Warrior.Attack(target)` 也只会调用战士实现。执行时仍须确认接收者拥有可见的 `Warrior` 组件；缺失时不回退到 `Mage`。详见[组件成员与静态调用](meanwhile_domain_language.md)。

## 4. 动作、反应和只读查询

**条件失败的后果要能从关键字看出来。**

| 写法 | 目标及失败行为 |
| --- | --- |
| `action … requires write` | 必填 `required_perm`；声明权限要求，不授予权限 |
| `guard expr [else "原因"]` | 只在动作开头出现；失败拒绝事务。第一个带原因的守卫及之后的守卫按顺序放在动作体开头，之前的守卫进入 `ActionSpec.guards` |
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

### 用 `guide` 引导操作

`guide.components` 可为实体组件、值组件和具体泛型实例写字段说明。`Page<GameCard>: { fields: { total: "游戏总数" } }` 按具体实例校验；`Snapshot.Window` 指本包 `Snapshot` 声明的局部值组件，导出时写作 `Snapshot::Window`。字段名拼错会编译失败。该写法不改变局部类型的可见性。

每个包至多声明一个顶层 `guide`。`action`、`query` 和 `view` 也可在体内开头各写一个，放在 `guard`、`scan` 或 `project` 之前。下面是独立文件 `checklist.mw`，可用 `mwc check checklist.mw --summary` 检查：

```mw
pack demo.checklist @1
component Done on node { result: str }

guide {
    title: "核对清单"
    focus: { item: node default "a" }
    entry: [Status]
    lenses: { detail: { label: "核对结果" when: item has Done views: [Memo] } }
    note when item lacks Done: "尚未核对。"
}

view Status(item: node) {
    project { done: item has Done }
}
view Memo(target: node) {
    guide { alias: "memo" bind: { target: item } fields: { result: "结果" } }
    project { result: target:Done.result }
}
action Finish(item: node, result: str) requires write {
    guide {
        alias: "finish" label: "完成核对" when: item lacks Done
        params: { result: "填写核对结果" } confirm: true
    }
    guard item lacks Done and len(result) > 0
    patch item:Done { result }
}
```

- 本例的 `item` 默认指向已有节点 `a`，不会创建节点。假设工作区锁定了这个根包，唯一作用域中有裸节点 `a`。`client/mw look` 展示入口 `Status`、提示“尚未核对。”和 `finish`。`client/mw act finish --info` 可查看参数；完成核对并提交后，提示和动作从入口消失，`client/mw lens detail` 可查看结果。
- 入口和视角中的必填参数必须能从焦点绑定。同名兼容参数自动绑定；异名写 `bind: { target: item }`，把焦点 `item` 绑定到参数 `target`。直接查询时需显式传异名参数，如 `client/mw query memo target=a`。动作别名在动作中唯一，查询与视图共用另一张别名表。
- `when` 在授权快照上求值，只用合并后的焦点变量作为参数，结果必须是 `bool`。它控制引导展示，不替代权限和 `guard`。`confirm: true` 要求 [Go 客户端](../../client/README.md)在提交前取得明确确认，不是新的服务端权限。

包级还可写职责 `role`、规则 `rules` 和组件说明 `components`。引导文本和规范化的条件表达式参与包摘要；编译摘要只提供静态信息，不代表当前可操作列表。详见[引导元数据契约](v2_frozen_contracts.md#启发式提示词元数据增补)。

更多示例（剧情源码含剧透）：[雾港来信](../../packs/story/harbor/blueprint.mw)按调查进度显示动作，[山脊客运驿站](../../packs/story/nightbus/blueprint.mw)按乘客位置切换可用视角，[提现审核](examples/withdrawal.mw)用可选焦点选择单据，[API 变更协作](../../packs/km/collab/blueprint.yaml)用 YAML 声明交接与进度视角。

### 用 `verify` 声明有限模型

`verify` 是顶层工具声明，不是一个返回通过与否的函数。它组织输入域、探索动作和检查目标。条件沿用普通布尔表达式，可调用 `fn`；需要逐行诊断时绑定只读 `view`。见[完整示例、构建命令与结论边界](examples/verification/README.md)。以下摘自跨包转账模型：

```mw
verify TransferModel {
    domain Player = nodes has demo.trade::Wallet
    domain Amount = [-1, 0, 1, 2, 5]
    explore demo.trade::Transfer { sender: Player receiver: Player amount: Amount }
    invariant Conservation: moneyConserved()
    invariant NonNegative(player: Player): player:demo.trade::Wallet.balance >= 0
    cover EmptyWallet(player: Player): player:demo.trade::Wallet.balance == 0
}
```

`mwc check FILE` 静态检查主包的验证声明，不执行模型；`mwc verify FILE` 在隔离的内存世界中执行。`mwc export`、SDK 和普通业务编译不注册验证视图。**普通的顶层实体和函数仍是包内容**，合成数据应放在独立验证包中，不要添加到生产包。

### 创建实体与挂载组件

`node` 创建节点，`edge` 创建有向边。两种语句都可以写在顶层、动作、反应或其循环体中。花括号内是随实体一起创建的组件，`patch` 是创建后单独执行的挂载或更新。

```mw
pack demo.rooms @1

component Name on node { label: str }
component Next on node requires Name { room: node }
component Passage on edge indexed { open: bool = true }
component Locked on edge requires Passage {}

node kitchen { Name { label: "Kitchen" } }
node hall { Name { label: "Hall" } Next { room: kitchen } }
edge front from hall to kitchen { Passage { open: false } Locked {} }
edge back from hall to kitchen { Passage {} }

action Extend(origin: node, roomId: str, doorId: str, label: str) requires write {
    node room id roomId { Name { label } }
    edge door from origin to room id doorId { Passage {} }
    patch origin:Next { room }
}
```

**绑定名和 ID。** `node hall { ... }` 等价于 `node hall id "hall" { ... }`，边同理。不加包名前缀，不生成随机 ID。`node room id roomId` 中 `room` 是局部引用，`roomId` 是持久 ID 的字符串表达式。显式 ID 可以来自参数、事件或计算结果。多次执行或循环创建时要提供不同 ID；用新请求创建已有 ID 会使整批回滚，不会覆盖它。

**执行顺序。** 端点、ID 和组件初值只能读取已经可见的绑定，新实体从下一条语句起可见；不会为前向引用重排语句。节点允许空块，边至少要有一个组件，可以有自环、双向边和平行边。组件可以来自依赖包，例如 `demo.base::Name`。同一创建块内组件名不能重复，字段支持表达式、同名简写和默认值。需读取新实体或建立互相引用时，在动作中先创建，再 `patch`。

**顶层初始化。** 只要有顶层创建语句，编译器就把它们按源码顺序合并成包内一个无参数 `Initialize` 写动作。目录包按成员文件名排序。上例在目标作用域显式执行 `demo.rooms.Initialize`，之后即可调用 `demo.rooms.Extend`。初始化的局部名不是其他动作的全局变量。包内没有顶层创建语句时不生成入口，可以自行定义同名动作；两者并存时报重名错误。

编译、安装、升级、打开工作区均不自动执行 `Initialize`。初始化沿用普通结构编辑的完整读写权限、预算、索引、预演、回滚和回执规则。参见[运行时自描述示例](examples/runtime.md)。

**源码迁移。** 不再接受 `graph Name { ... }` 和 `create node/edge ... as ...`。要保留原来具名的入口，把创建语句放在 `action Name() requires write { ... }` 中。迁移旧 `create` 时，把原先合入创建指令的初始化组件移进花括号；后续 `patch` 不再隐式合并。YAML / JSON 的 `create_node`、`create_edge` 和 `exists` 关系匹配语法不变。

### 事务随机数

在动作或反应里用独立的 `let value = random(low, high)` 取得一个**均匀分布的整数**，两端都可取。上下界可以是参数、组件字段或已有局部量的整数表达式。下界等于上界则结果固定，下界更大则整批失败。要在多个地方使用同一个结果，引用同一个变量；要独立抽取多次，分开写多条 `let`，结果可以相同。

```mw
pack demo.weather @1
action Forecast(minMinutes: int, maxMinutes: int, rainPercent: int) requires write {
    guard minMinutes >= 0 and minMinutes <= maxMinutes and rainPercent >= 0 and rainPercent <= 100
    let waitMinutes = random(minMinutes, maxMinutes)
    let roll = random(1, 100)
    deliver forecast { waitMinutes, raining: roll <= rainPercent }
}
```

`random` 不是纯函数。不能放进查询、视图、守卫、普通 `fn`、迁移、`requires read` 动作，也不能嵌在算术或 `match` 的结果表达式里。动作块的命中分支内可写独立的 `let n = random(1, 6)`。例如求两次抽取之和，写 `let a = random(1, 6)`、`let b = random(1, 6)`、`let total = a + b`。已有本包自定义 `fn random` 的调用保留原语义，使用新语法前先改名。YAML / JSON 等价语句为 `{op: random, name: a, low: '1', high: '6'}`。使用新语句需同步更新 `mwc` 和运行时。

抽取顺序属于本事务，不是工作区共享的游标。锁、修订、分支、授权、请求 ID、命令与其他请求内容不变时，预演与提交沿用相同序列；屏障续算从原处继续，已提交请求重放原回执。另一个请求 ID 会产生另一个序列，**不保证数值不同**。请求方可以换稿预演，这不是防作弊服务，也不要用来生成密钥。结果只在本帧有效，需要留档时由蓝图显式写组件或投递，例如[两团的检定记录](../../packs/rules/investigation/blueprint.mw)。

## 5. 完整试写：步进时钟

下例与 [std.time_stepped](../../packs/std/time_stepped/blueprint.mw) 对照。[回归测试](../../tests/sdk/test_mw_runtime.py)直接提取这段源码，比较标准文档、编译摘要和内存工作区的运行结果。

```mw
pack std.time_stepped @1

component SteppedClock on node {
    now: int = 0,
    unit: str = "minute",
    check NowRange: now >= 0
}

component DueAt on node {
    clock: node,
    at: int,
    active: bool,
}

component TimedAlarm on node requires DueAt { message: str }
component Wakes on edge indexed {}

fn AdvancableClock(clock: node) -> bool {
    return clock has SteppedClock
}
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

下列 EBNF 约定引号为字面符号，`[]` 为可选，`{}` 为重复。`list(X)` 表示逗号分隔、可带尾逗号的非空列表。`expr` 按第 3 节解析，包含 `access`。`refExpr` 的结果必须是实体引用；`slot` 最后一段必须是存储字段，`call` 最后一段必须是动作。显示主要产生式，不是解析器实现。`packGuide`、`actionGuide`、`viewGuide` 分别表示[对应位置的引导块](#用-guide-引导操作)。

```ebnf
file      = "pack" path "@" uint { "use" path "@" uint } { decl } EOF ;
path      = id { "." id } ;
name      = [ path "::" ] id ;
typeVars  = "<" list(id [ ":" "number" ]) ">" ;
typeArgs  = "<" list(type) ">" ;
compName  = name [ typeArgs ] ;
type      = ( compName | "Map" "<" "str" "," type ">" | "[" type "]" ) [ "?" ] ;
params    = "(" [ list(id ":" type) ] ")" ;
record    = "{" [ list(id [ ":" expr ]) ] "}" ;
decl      = component | facet | enum | index | hook | event | entity
          | function | native | action | reaction | query | packGuide | verify ;
verify    = "verify" id "{" { domain | explore | property } "}" ;
domain    = "domain" id "=" ( "nodes" "has" name | [ "fresh" ] "[" list(int | string | bool) "]" ) ;
explore   = "explore" name "{" { id ":" id } "}" ;
bindings  = "(" [ list(id ":" id) ] ")" ;
property  = ("invariant" | "cover") id [ bindings ] ":" expr
          | "invariant" id "{" "expect" "empty" name bindings "}" ;
entity    = "node" id [ "id" expr ] "{" { name record } "}"
          | "edge" id "from" expr "to" expr [ "id" expr ] "{" name record { name record } "}" ;
native    = "native" "fn" id params "->" type ;
component = "component" id [ typeVars ] [ "on" ("node" | "edge" | "any") [ "indexed" ]
            [ "requires" list(compName) ] ] schema
          | "component" id "=" name "|" name { "|" name } ;
schema    = "{" { "component" id schema [ "," ] | componentField "," } [ componentField | checks ] "}" ;
checks    = "check" id ":" expr [ "," ] [ checks ] ;
componentField = field | id ":" "component" schema ;
facet     = "facet" id ("ordinary" | "privileged") "{" [ list(field) ] "}" ;
field     = id ":" type [ "=" (literal | enumValue) ] ;
enum      = ( [ "open" ] "enum" id | "extend" "enum" name ) "{" list(enumItem) "}" ;
enumItem  = id | string ;
enumValue = [ name ] "." id ;
index     = "index" id "on" name [ "where" expr ] "order" "by" "(" list(id) ")" ;
hook      = "hook" id params "->" type "reduce" id ;
event     = "event" id params ;
function  = "fn" id [ typeVars ] params [ "on" id [ typeArgs ] ] result ;
result    = "->" type "{" "return" expr "}" ;
action    = "action" id params [ "on" id ] "requires" perm "{" [ actionGuide ] { "guard" expr [ "else" string ] } { stmt } "}" ;
reaction  = "on" name [ "when" expr ] block ;
block     = "{" { stmt } "}" ;
args      = "(" [ list(expr) ] ")" ;
member    = ":" compName "." id ;
access    = ( id | name [ typeArgs ] args | "event" "." id | enumValue | "(" expr ")" )
            { member [ args ] | "." id | "[" expr "]" | "." ("source" | "target") "(" ")" } ;
exists    = "exists" expr "-[" [id] ":" name "]->" expr [ "where" expr ] ;
collection = ("exists" | "count") candidates
           | ("forall" | "sum" | "min" | "max") candidates "{" expr "}" ;
candidates = id ("has" name | "in" expr ("->" | "<-" | "<->") name) [ "where" expr ] ;
refExpr   = access ;
slot      = refExpr member ;
stmt      = "check" expr | "patch" refExpr ":" name record | "set" slot "=" expr
          | "let" id "=" expr | matchStmt
          | entity
          | "for" id "in" expr ("->" | "<-") name "scan" uint "limit" uint block
          | "call" refExpr member args
          | "transfer" expr "from" expr "to" expr "field" name "." id
          | "claim" expr "path" path
          | "emit" name record | "deliver" path record
          | "barrier" ("ready" | "must_complete") id record | "yield" "boundary"
          | "step" slot "to" expr "using" name [ "hook" name ] "limit" uint block
          | "for" "node" "in" expr ("->" | "<-" | "<->") name [ "via" expr ] [ "where" expr ]
            ("scan" | "depth") uint "limit" uint block ;
query     = ("query" | "view") id params "{" [ viewGuide ] [ source ] "project" [ "where" expr ] record "}" ;
source    = "scan" name bounds "limit" uint | "first" name bounds ;
bounds    = [ "prefix" "(" list(expr) ")" ] [ "gt" expr ] [ "lte" expr ] ;
```

## 7. 实现边界与验收

前端在 [meanwhile_blueprint::mw](../../native/v2/crates/blueprint/src/mw/) 中实现，[mwc](../../native/v2/crates/compiler/src/bin/mwc.rs) 和 Python 适配器共用这套实现。组件成员限本包定义和调用，具体限制见[静态展开](meanwhile_domain_language.md#与-v2-的实现边界)。实体删除、全文检索、最短路、安装与迁移等未覆盖的构造请继续使用原蓝图。没有通用的 YAML 到 `.mw` 自动转换，不会执行任意脚本。

1. **编译入口**：源码解析为带位置的语法树，解析名字和语法糖，生成 `meanwhile.blueprint/2` 文档。`ExprAst` 目前是字符串，需用固定的表达式打印规则生成。交给现有编译器完成类型、权限声明、依赖与预算检查，不改六入口 ABI。
2. **诊断**：保留文档路径到源位置的映射。例如 `actions.Schedule.body.0.fields.at` 应定位到 `patch` 的 `at`，而非生成文档第一行。重复定义同时标记两处；缺少 `requires` 或循环上限在语法阶段报错。
3. **一致性**：不改变词法单元的排版和注释、冗余括号、同一字符串的不同引号写法应生成相同的标准文档。`PackDigest` 按规范化的表达式结构计算，不依赖源码排版。与 YAML 对照时还应检查声明、指令顺序和场景结果。
4. **回归命令**：`cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-blueprint -p meanwhile-compiler` 验证 Rust 工具链；`python -m pytest -q tests/sdk tests/apps/test_mw_loading.py` 验证 SDK 和宿主。时钟验证初始化、排程、取消、跨检查点挂起与恢复；战斗验证同名实现、组件缺失、内层守卫和事务回滚。第 1 节是省略其他声明的片段，不能单独编译。

## 8. 0.2：用 ECS 表达业务，用 `match` 做选择

**优先写领域包，其次做作者语法糖，最后才考虑增加执行指令。** 产品、开发和 AI 评审同一份 `.mw`；图和文档都是只读输出。执行层变更见[冻结契约增补](v2_frozen_contracts.md)。

### 8.1 先分清数据、行为与视图

提现单、钱包和每一次打款尝试都有独立身份，分别是实体。提现单的审核状态、冻结记录、打款凭证可以是不同组件。不要为每个组合状态定义一类订单，也不要把一次失败尝试覆盖成下一次尝试。互斥且必须恰有一个值的状态用封闭枚举；可以并存、独立增减的能力用组件。

| 需求 | 首选表达 | 不增加的机制 |
| --- | --- | --- |
| 谁能审核 | 操作者实体、岗位组件或授权关系、返回 `bool` 的普通 `fn`、动作 `requires` 与 `guard` | 不设 `actor` 声明；身份由可信宿主绑定 |
| 开关、账期、费率 | 配置实体和组件，`fn` 读取 | 无独立 `policy` 求值器；定时器由宿主触发有界动作 |
| 提现状态与迁移 | 枚举字段、动作守卫、写字段；从受限写法提取状态图 | 暂不引入 `flow`、`terminal` 或工作流执行器 |
| 多端文案、入口显隐 | `fn`、`match` 和授权 `view` | `present` 不再定义一套映射语法，不保存可推导的展示状态 |
| 冻结、解冻、结清 | 账务包的组件、动作、事件与 `on` 反应 | 不把 `post`、支付渠道或币种做成内核指令 |
| 多个独立后果 | 一次 `emit`，多个 `on … when …` 可分别命中 | 不用排他的分支模拟事件广播 |
| 二次确认、外部代付 | 表单交互留在宿主；需留证的确认、尝试和待发送意图用实体记录 | 不在事务中等待用户或发 HTTP；提交后由适配器投递、去重、核对回执 |
| 验收、未决事项 | 独立夹具调用动作并检查视图；未决事项留在评审文档或需求管理包 | 不引入 `scenario`、`decision` 生产语法 |

#### 成员只分字段、函数和动作

**字段表示存储，`fn` 表示纯计算，`action` 表示事务行为。** 0.2 从 `.mw` 移除 `predicate`、`capability` 和 `property` 声明，不保留别名。判断条件只是返回 `bool` 的表达式，不需要单独的函数类别。

| 写法 | 含义 |
| --- | --- |
| `order:Withdrawal.status` | 读取存储字段，可作为写入目标 |
| `canReview(operator, order)` | 调用普通纯函数，无隐式接收者 |
| `order:Withdrawal.resultText()` | 调用组件的无参纯函数，结果不存储 |
| `order:Withdrawal.amountHint(availableCents)` | 调用组件的有参纯函数 |
| `call account:Wallet.Freeze(amountCents)` | 调用组件动作，沿用权限与事务检查 |
| `grant.source()`、`grant.target()` | 调用 `edge` 引用的内建纯函数，分别返回起点、终点 `node` |

**业务函数只有两种声明形式。** `on` 后只能写具体组件名。两种形式都显式声明返回类型，函数体只返回一个纯表达式；不能写字段、发事件或调用动作。

```mw
fn canReview(operator: node, order: node) -> bool {
    return operator has Reviewer and operator:Reviewer.merchant == order:Withdrawal.account:Wallet.merchant
}

fn hasBalance(amountCents: int) on Wallet -> bool {
    return self:Wallet.availableCents >= amountCents
}
```

普通函数没有 `self`，适合跨实体规则和需要先检查组件是否存在的判断。仅检查存在时直接写 `operator has Reviewer`。不能把它机械改为成员调用：缺少审核岗时，前者可返回假，后者要求该组件已存在且可见。特定组件负责的计算写为成员函数，必须用 `account:Wallet.hasBalance(amountCents)` 显式选择实现。

两种函数均按**源码声明顺序**传位置实参，零参数也必须写 `()`。不把 `canReview(operator, order)` 改写为 `operator.canReview(order)`，也不从实体当前拥有的组件中搜索同名函数。只有成员动作使用 `call`。名称解析和迁移见[静态调用设计](meanwhile_domain_language.md#02-函数归属与迁移)。

#### 基础类型只提供内建成员

`node` 和 `edge` 的成员由语言定义，业务包不能写 `fn … on node`、`fn … on edge` 或在基础类型上声明动作。首轮只需要 `edge.source()` 和 `edge.target()`，不为对称性给 `node` 增加方法。以下是**边授权**建模示例，与提现试写中单商家岗位的做法不同：

```mw
component ReviewGrant on edge indexed {
    enabled: bool, limitCents: int,
    check LimitCentsRange: limitCents >= 0
}

fn allows(operator: node, merchant: node, amountCents: int) on ReviewGrant -> bool {
    return self:ReviewGrant.enabled and self.source() == operator
        and self.target() == merchant and amountCents <= self:ReviewGrant.limitCents
}

// Action guard: check the endpoints, flag and limit on the same edge.
guard grant has ReviewGrant and grant:ReviewGrant.allows(operator, merchant, amountCents)
```

端点属于边本身，不属于某个组件。因此只有这两个内建调用直接写在 `edge` 引用后，业务成员仍须显式选组件。反向遍历不交换起终点，可以继续写 `grant.target():Merchant.platform`。端点函数无参数、不可赋值；不能在 `node` 或未确定为边的 `ref` 上调用。读取受授权视图约束，不通过不可见端点泄露身份。此能力需执行层支持，不要求作者把端点再存一份。

#### 单跳关系判断和边遍历

单值指向仍用引用字段。需要多对多、独立额度或撤销历史时才建边。创建用 `edge … from … to …`，判断关系用 `exists`。两端直接接受已有的 `node` 表达式。以下分别是三个动作的节选。

```mw
edge grant from operator to merchant id grantId {
    ReviewGrant { enabled: true, limitCents }
}

// Review: a single grant must meet both conditions.
guard exists operator -[grant:ReviewGrant]-> order:Withdrawal.account:Wallet.merchant
    where grant:ReviewGrant.enabled and grant:ReviewGrant.limitCents >= order:Withdrawal.amountCents
    else "无有效审核授权"

// Revoke: bind each outgoing edge, including parallel grants.
for grant in operator -> ReviewGrant scan 101 limit 100 {
    set grant:ReviewGrant.enabled = false
}
```

- `exists` 不引入新节点，只在过滤条件中绑定候选边；无需引用边时写 `-[:ReviewGrant]->`。命中即可短路，只有在授权视图内完整排除候选后才能返回假。预算耗尽而结果未定时拒绝执行，不能让 `not exists` 因截断而放行。
- 边遍历用索引组件选边，沿 `->` 取出边，沿 `<-` 取入边。相同端点间的不同边分别处理，需要对端时显式调用 `grant.target()` 或 `grant.source()`。保留 `scan`、`limit` 和不完整结果拒绝执行的规则。0.1 的 `for node in …` 是邻居遍历，不得悄悄改为按边执行；边绑定使用非保留的变量名。
- 只支持单跳存在性判断，不支持嵌套 `exists`、在索引条件中读取关系、完整 Cypher、基础类型扩展或 Trait。按边执行使用独立循环指令，不从邻居去重后的结果还原边。

### 8.2 条件分支统一用 `match`

**0.2 移除内建函数 `choose`，不保留兼容别名。** 二选一也写成 `match { ok => a, _ => b }`，只求值命中的结果。旧调用在编译时直接报错，诊断给出对应的 `match` 写法。

值匹配用于分类，条件匹配用于按优先级判断。两者共用分支规则，不另设 `if / else if / else`、`switch` 或三元表达式。`guard` / `check` 表达拒绝事务，`on … when` 表达是否运行某个反应，均不替代分支选择。

```mw
enum WithdrawalStatus { pending, processing, failed, rejected, paid }
component Withdrawal on node {
    status: WithdrawalStatus, amountCents: int,
    check AmountCentsRange: amountCents >= 0
}

fn resultText() on Withdrawal -> str {
    return match self:Withdrawal.status {
        .pending | .processing | .failed => "审核中",
        .rejected => "审核未通过",
        .paid => "已打款",
    }
}

fn amountHint(availableCents: int) on Withdrawal -> str {
    return match {
        self:Withdrawal.amountCents < 200 or self:Withdrawal.amountCents > 1000000 => "超出单笔限额",
        self:Withdrawal.amountCents > availableCents => "可提余额不足",
        _ => "可申请",
    }
}
```

`match` 从被匹配值确定枚举类型。上例的 `.paid` 也可以显式写成 `WithdrawalStatus.paid`，旧写法 `"paid"` 仍有效。三种写法表示同一成员，在同一次匹配中重复列出会报错。箭头右侧的 `"已打款"` 是返回给用户的字符串。

`match` 在表达式位置选择一个值，在语句位置选择一个动作块。两处使用同一套模式。`expr`、`block` 见第 6 节：

```ebnf
matchExpr = "match" ( expr "{" list(pattern "=>" expr) "}"
                    |      "{" list(condition "=>" expr) "}" ) ;
matchStmt = "match" ( expr "{" list(pattern "=>" block) "}"
                    |      "{" list(condition "=>" block) "}" ) ;
pattern   = "_" | caseValue { "|" caseValue } | "." id "(" id ")" ;
caseValue = literal | enumValue ;
condition = "_" | expr ;
```

- **有被匹配值**时，值在进入时求值一次。标量模式接受同类型字面量、`|` 并列项或 `_`，不做隐式类型转换。布尔和封闭枚举可列全所有值；开放枚举、整数、字符串等不能靠有限列举保证穷尽，必须有 `_`。
- **具名联合**按分支键匹配。`.image(image)` 左侧的 `image` 是键，括号内的 `image` 是仅在该分支可用的 `Image` 值，可以换名。非空联合须列全分支或用末尾 `_` 兜底。不能用 `|` 合并绑定模式，不匹配可空联合，不猜测对象形状；嵌套联合可在分支里再写 `match`。
- **无被匹配值**时，逐项求值布尔条件，最后必须有 `_`。本例同时超限且余额不足时提示超限。条件和结果都按源码顺序短路，只执行首个命中项，绝不落入下一项。
- 两种形式都要求穷尽。`_` 只能在最后单独出现一次。拒绝重复模式、非法枚举值、非布尔条件和不可穷尽的匹配。不承诺判定任意两个布尔表达式是否逻辑重叠。展示封闭状态时应逐项列全，不用 `_` 吞掉新状态。
- **表达式**的各个结果须能统一为同一类型，未命中项不读取组件。
- **动作块**用于动作或反应中的条件执行。各项都写 `{ ... }`，`{}` 显式表示无操作；不混用表达式和动作块。局部绑定仅在块内可见，块内检查用 `check` 而非入口 `guard`。成功后继续外层语句；挂起后从原分支续算；失败回滚整个事务，不尝试下一项。

[可运行示例](examples/media_match.mw)中，展示标签只需返回一个值；发布预览时，只有视频才累计播放时长。图片或视频校验失败，之前对 `preview` 的写入也会撤销。

```mw
fn describe(media: Media) -> str {
    return match media {
        .image(image) => image.url,
        .video(video) => str(video.seconds) + "s",
    }
}

action Publish(card: node, media: Media) requires write {
    set card:Card.preview = media
    match card:Card.preview {
        .image(image) => { check len(image.url) > 0 },
        .video(video) => {
            check video.seconds > 0
            let total = card:Card.playSeconds + video.seconds
            set card:Card.playSeconds = total
        },
    }
    set card:Card.published = card:Card.published + 1
}
```

标准蓝图以 `op: match`、整数选择器 `selector` 和有序分支表 `arms` 表达动作块。联合分支的快照与绑定由编译器生成，参见[执行契约](mw_match_contract_proposal.md)。`mwc inspect` 会遍历所有分支，把动作分支内的状态写入标为 `match_write`，不当成无条件迁移。使用新语法时请同步更新 `mwc` 和运行时。

### 8.3 不写 `flow`，从 ECS 动作提取可能的迁移

[提现试写](examples/withdrawal.mw)中，自动打款只写一个动作。下例省略了岗位核验和尝试记录，完整逻辑见样例。

```mw
action StartPayout(operator: node, order: node, attemptId: str, channel: Channel) requires approve {
    guard order:Withdrawal.status == .pending or order:Withdrawal.status == .failed
    // Create and bind the payout attempt here.
    set order:Withdrawal.status = .processing
}
```

`order:Withdrawal.status` 是普通封闭枚举字段。初次与重试共用守卫和一次写入，不需要再给「流程」赋予身份或运行能力。动作负责合法性，图只负责解释。建议工具按以下顺序工作：

1. 选定组件字段，按绑定后的实体引用找写入点。`node` 创建块内的字面量初值给出起点；同一实体的显式来源等式、`or` 和无条件常量写入给出候选边。此例两条边分别从待审核（`pending`）、打款失败（`failed`）出发，都指向打款中（`processing`）。只有读取或只写其他组件不构成迁移。
2. 保留入口名、其他守卫和源码范围。不能把 `requires approve` 猜成某个具体岗位，也不能把可能迁移说成对所有人开放。解析角色、回调或页面顺序超出已知事实时留空。
3. 遇到动态状态、间接写入、不能解析的反应、别名或依赖，报告具体未知点和分析范围。没有已知出边最多表示候选终点，不生成拒绝规则，也不对不完整的图作不可达性保证。
4. 暂不引入 `flow`。只有后续样例证明需要静态禁止未声明迁移，且普通动作与分析不能满足时，才重新评估显式迁移约束。

### 8.4 试写所需的最小增量

| 试写形式 | 语义与边界 |
| --- | --- |
| 英文标识符 | 本仓库使用英文命名；符号解析、冲突检测、诊断和编辑器位置仍兼容 Unicode |
| `fn name(params) [on Component] -> type` | 统一普通函数和组件函数，保留显式接收者和返回类型；`has` 仍是存在性检查 |
| `match` 表达式 | 见 8.2；本例用于多端开关、账期、计费、凭证依据和文案，不承担事务编排 |
| `let name = expr` | 局部不可变绑定，在声明处求值一次。不能把可变实体上的读取推迟到写入之后 |
| `node order id orderId { Withdrawal { … } }` | `orderId` 是宿主稳定分配的字符串 ID，`order` 是随后可用的节点引用。不自动重建已有实体 |
| `guard condition else "拒绝原因"` | 使用 `require` 保存原因，拒绝时仍返回 `GuardRejected`，不执行替代分支 |

### 8.5 工具与验收

- 迁移作者源码时，无参计算成员的声明和引用同步补上 `()`，能力检查改用 `has` 或普通 `fn`。拒绝旧声明、漏写调用括号、给字段加括号、给函数结果赋值和自定义基础类型成员。另测旧具名实参换序、`has` 短路、反向遍历的端点方向、无权读取端点、平行边和不完整的存在性判断。此处是 `.mw` 前端设计，不删除现有标准蓝图字段。
- `mwc inspect` 输出指定枚举字段的 JSON 事实，`mwc diagram` 导出 Mermaid 候选图。人或 AI 改源码后重生成，不反编译图片。分析结果不写入蓝图，不改六入口 ABI。
- [提现试验](meanwhile_withdrawal.md)应能从 6 个写状态的动作读出 5 个状态、8 条迁移（含创建）和本包内 2 个候选终点。另用动态目标反例检查未知标记。新增第六个封闭枚举值时，遗漏展示映射必须定位到 `match`。
- 切换到 0.2 时一并改写仓库内的 `.mw` 包和测试样例，验证二选一的两个结果和旧调用被拒绝。另测重复模式、条件首项优先、未选分支不访问缺失组件、绑定后写入不改变已取值、建单失败整笔回滚。测试只用临时工作区和合成回执。
