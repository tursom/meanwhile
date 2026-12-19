# 组件成员与静态调用

[`.mw` 0.1](meanwhile_language.md) 的组件成员由[前端](../../native/v2/crates/blueprint/src/mw/lower.rs)静态解析。**组件决定实体拥有哪些能力，但不替实体决定使用哪种能力。** 这版用组件成员取代先前的 `read` 别名提案，不引入隐式属性查找或动态分派。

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
// 节选：沿用原包的组件、谓词和 Relocated 事件。
property movable on Item -> bool {
    return movable(item: self)
}

fn carries(item: node) on Carrier -> bool {
    return owns(actor: self, item: item)
}

fn canReach(item: node) on Carrier -> bool {
    return reachable(actor: self, item: item)
}

action Give(actor: node, item: node, recipient: node) requires write {
    guard actor has Carrier and item has Item
    guard actor:Carrier.carries(item) and item:Item.movable
    guard actor != recipient and recipient has Carrier
    guard actor:Carrier.scene == recipient:Carrier.scene

    emit Relocated { actor, item, destination: recipient, relation: "carried" }
}
```

`actor:Carrier.canReach(item)` 不能替代 `actor:Carrier.carries(item)`。林岚可以从未封的箱子里拾取剑，却不能直接把仍在箱里的剑交给别人。转交仍发送 `Relocated`，保留原包处理腾手和位置更新的反应。这里是规则改写示例，不要求生成与原包逐字相同的守卫列表。

## 成员如何解析

1. **查名字。** 每个组件有自己的成员表。字段、计算属性、纯函数和动作不能在同一组件内重名。首版只在组件所属包中声明并使用自定义成员，不向依赖包注入实现；已有跨包字段访问不受影响。
2. **看使用位置。** `actor:Carrier.scene` 是字段，`item:Item.movable` 是只读属性，`actor:Carrier.carries(item)` 是纯函数。只有 `call` 能调用成员动作，动作不返回表达式值。属性和函数体只允许 `return` 一个纯表达式。
3. **绑定接收者。** `self` 是实体引用，类型由组件的 `on node`、`on edge` 或 `on any` 决定。仅当表达式实际求值或动作实际执行时，才检查接收者上的组件。缺失或不可见时不换实现、不默认为 `false`，也不暴露隐藏组件；需要条件判断时写 `actor has Carrier and actor:Carrier.carries(item)`。
4. **绑定参数。** 调用按源码声明顺序匹配位置参数，先绑定形参名，再转换为目标表示。不能直接拿 v2 有序映射的迭代顺序解释源码参数。成员内部调用已有 `predicate` 仍写具名实参。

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
| `set item:Item.movable = false` | 编译错误：计算属性只读 |
| 只有 `Mage` 时执行 `call actor:Warrior.Attack(target)` | 拒绝执行，不改调法师动作 |
| 内层守卫失败，外层已修改字段 | 整笔事务不提交 |
