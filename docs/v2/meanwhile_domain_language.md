# 组件成员与静态调用

[`.mw` 0.2](meanwhile_language.md) 的组件成员由[前端](../../native/v2/crates/blueprint/src/mw/lower.rs)静态解析。**组件决定实体拥有哪些能力，但不替实体决定使用哪种能力。** 不引入隐式属性查找或动态分派。

旧源码参阅 [0.2 函数归属与迁移](#02-函数归属与迁移)。

## 从调用处就能看出选择

```mw
call actor:Warrior.Attack(target)
call actor:Mage.Attack(target)
```

这是两条不同的指令，连续写出就表示按顺序调用两次。角色即使同时是战士和法师，第一条也只调用战士的实现。若要让玩家选择招式，应把选择体现在动作入口或世界规则中，而不是让引擎按组件加载顺序挑一个实现。

| 编译时决定 | 执行时检查 |
| --- | --- |
| 组件全名、成员名、成员种类、签名和调用目标 | 当前授权视图里，接收者是否拥有该组件 |
| `self` 和各实参如何绑定 | 接收者与实参的实际值，目标动作的权限与守卫 |
| 是否有重复定义、递归或非法写入 | 事务预算以及读取、写入和提交能否成功 |

即使只有一个候选实现，也不接受 `actor.Attack(target)`。新增其他组件不会改变已有调用的目标。不需要分派表、候选优先级或运行时消歧。

## 背包示例：谁能把剑交出去？

[std.inventory](../../packs/rpg/inventory/blueprint.mw) 的 `Placement.at` 记录直接放置位置，不代表所有权。假设林岚在客栈，剑可以移动，箱子未封：

| 剑的状态 | `sword:Placement.at` | 林岚直接携带 | 林岚能触及 |
| --- | --- | --- | --- |
| 放在客栈地上 | 客栈 | 否 | 是 |
| 林岚随身带着 | 林岚 | 是 | 是 |
| 放在林岚携带的箱子里 | 箱子 | 否 | 是 |
| 放在客栈地上的箱子里 | 箱子 | 否 | 是 |

箱子封好以后，剑的位置没变，但林岚不能再触及它。原包谓词 `owns` 检查直接携带，不记录产权。可以给这些规则起更准确的名字，同时明确它们属于哪个组件：

```mw
// 节选：沿用原包的组件、普通函数和 Relocated 事件。
fn movable() on Item -> bool {
    return movable(self)
}

fn carries(item: node) on Carrier -> bool {
    return owns(self, item)
}

fn canReach(item: node) on Carrier -> bool {
    return reachable(self, item)
}

action Give(actor: node, item: node, recipient: node) requires write {
    guard actor has Carrier and item has Item
    guard actor:Carrier.carries(item) and item:Item.movable()
    guard actor != recipient and recipient has Carrier
    guard actor:Carrier.scene == recipient:Carrier.scene

    emit Relocated { actor, item, destination: recipient, relation: "carried" }
}
```

`actor:Carrier.canReach(item)` 不能替代 `actor:Carrier.carries(item)`。林岚可以从未封的箱子里拾取剑，却不能直接把仍在箱里的剑交给别人。转交仍发送 `Relocated`，保留原包处理腾手和位置更新的反应。这里是规则改写示例，不要求生成与原包逐字相同的守卫列表。

## 成员如何解析

1. **查名字。** 每个组件有自己的成员表。字段、纯函数和动作不能在同一组件内重名。只在组件所属包中声明并使用自定义成员，不向依赖包注入实现；已有跨包字段访问不受影响。
2. **看使用位置。** `actor:Carrier.scene` 是字段，`item:Item.movable()` 和 `actor:Carrier.carries(item)` 是纯函数。只有 `call` 能调用成员动作，动作不返回表达式值。函数体只允许 `return` 一个纯表达式。
3. **绑定接收者。** `self` 是实体引用，类型由组件的 `on node`、`on edge` 或 `on any` 决定。仅当表达式实际求值或动作实际执行时，才检查接收者上的组件。缺失或不可见时不换实现、不默认为 `false`，也不暴露隐藏组件；需要条件判断时写 `actor has Carrier and actor:Carrier.carries(item)`。
4. **绑定参数。** 调用按源码声明顺序匹配位置参数，先绑定形参名，再转换为目标表示。不能直接拿 v2 有序映射的迭代顺序解释源码参数。

## 与 v2 的实现边界

静态解析只确定目标，不意味着可以把调用文本粘贴到调用点。[现有蓝图 AST](../../native/v2/crates/blueprint/src/ast.rs)没有通用 `call` 指令，也没有把任意成员声明作为跨包接口保存的机制。

- **纯成员**：生成以 `__mw_` 开头的内部谓词，由 Rust 编译器校验参数和返回类型并内联。若计算从读取自身存储字段开始，字段读取本身会检查组件存在性。否则需要显式证明接收者拥有组件，例如 `actor has Carrier and actor:Carrier.carries(item)`。前端只跟踪简单绑定上的 `has`、连续守卫和 `and` 短路等，不跨写操作推断；不能证明时拒绝展开。
- **成员动作**：仅能从同权限的动作中调用，不公开为外部命令。接收者和实参限稳定的参数或字面量，不接受会随写入变化的字段路径、计算式或隐式循环变量。前端在调用点生成签名与接收者检查，再按顺序展开被调动作的守卫和动作体，不把检查提升为入口守卫。禁止递归，调用链至多 32 层。
- **权限与事务**：`call` 不创建新事务，不增加权限。沿用调用者的授权视图、工作图、预算和挂起上下文。被调动作失败时整笔事务失败。无法证明权限要求与现有命令预检、回执重放一致时，拒绝编译，不把高权限动作展开到低权限调用者中。
- **不能安全展开时**：显式报错，不伪装成 `emit`，不拆成第二个外部命令。若以后需要原生调用帧，先修订冻结契约，再扩展[事务执行栈](../../native/v2/crates/runtime/src/pipeline.rs)；调用帧只需保存已解析的静态目标和绑定，不需要动态分派。

## 评审用例

| 用例 | 预期 |
| --- | --- |
| `Warrior` 与 `Mage` 都声明 `Attack` | 合法，两个调用分别指向各自实现 |
| `call actor.Attack(target)` | 编译错误：缺少组件限定，不自动补全 |
| `actor:Warrior.Attack(target)` 单独成句或用于 `guard` | 编译错误：动作必须用 `call`，不能当作表达式 |
| `call actor:Carrier.carries(item)` | 编译错误：纯函数不是动作 |
| `set item:Item.movable = false` | 编译错误：函数不是存储字段 |
| 只有 `Mage` 时执行 `call actor:Warrior.Attack(target)` | 拒绝执行，不改调法师动作 |
| 内层守卫失败，外层已修改字段 | 整笔事务不提交 |

## 0.2 函数归属与迁移

按[语言规范](meanwhile_language.md#成员只分字段函数和动作)，调用位置就能确定函数归属。作者只声明普通函数和组件函数，**不能给 `node`、`edge` 或 `ref` 添加成员**。

| 调用 | 静态查找位置 | 接收者 |
| --- | --- | --- |
| `owns(actor, item)` | 本包普通 `fn`；跨包须写限定名 | 无 `self`，所有输入显式传入 |
| `item:Item.movable()` | `Item` 的成员表 | `self` 为 `item`，必须拥有可见的 `Item` |
| `link.source()`、`link.target()` | 语言内建的边端点函数 | `link` 必须是 `edge`，结果为 `node` |

三种查找不互相回退。即使普通函数首参是 `node`，也不能将 `owns(actor, item)` 写成 `actor.owns(item)`。同名组件函数仍按组件选择，不能省略 `:Item`。业务包不能覆盖内建函数；`link:Route.target()` 若有声明，属于 `Route`，与 `link.target()` 无关。组件动作仍用 `call`，不增加动态分派。

### 从 0.1 迁移源码

| 0.1 | 0.2 |
| --- | --- |
| `property movable on Item -> bool { … }` | `fn movable() on Item -> bool { … }`，同步将 `item:Item.movable` 改为 `item:Item.movable()` |
| `capability Wearable = self has Garment` | 单处判断直接写 `item has Garment`；需要保留具名规则时写 `fn Wearable(item: node) -> bool { return item has Garment }` |
| `predicate owns(actor: node, item: node) = …` | `fn owns(actor: node, item: node) -> bool { return … }` |
| `owns(item: sword, actor: user)` | `owns(user, sword)`，以声明顺序而非旧调用的书写顺序传参 |

迁移时先解析旧声明和具名引用，不能按文本批量去掉参数标签。两个形参同为 `node` 时，即使传反也可能通过类型检查。原能力若可作用于节点和边，应根据实际用途选择 `ref`、`node` 或 `edge`，不能一律改成要求某个组件已存在的成员函数。

**前端边界。** 普通函数与组件函数共用参数和返回类型检查。保留源码有序签名，先按位置绑定，再按目标表示生成参数；不能依赖有序映射的键顺序恢复签名。跨包调用仍需可见的依赖和明确的签名，缺少顺序信息时拒绝猜测。现有成员的本包限制不因新增普通 `fn` 而放宽。若不能保持短路、权限或求值次数，拒绝降级。移除的是 `.mw` 的旧声明写法，不删 `BlueprintDoc` 的谓词和能力字段，也不重写已锁定蓝图。
