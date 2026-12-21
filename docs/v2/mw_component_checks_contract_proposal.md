# MW 具名组件约束：实现前契约评审

**已确认原生约束方案。** 基线 `05dd9ee`，增补[冻结契约](v2_frozen_contracts.md) §3、§4.1、§6。在嵌套值的类型表和读写指令基础上增加组件规则及执行计划。

## 作者写法

```mw
pack demo.shop @1
use std.checks @1

component Price {
    cents: int,
    currency: str,
    check NonNegative: cents >= 0
    check CurrencyRequired: std.checks::nonEmpty(currency)
}

component Offer on node {
    key: str,
    sale: Price,
    original: Price,
    check KeyRequired: std.checks::nonEmpty(key)
    check PriceOrder: std.checks::ordered<int>(sale.cents, original.cents)
}
```

`check 名称: 布尔表达式` 跟在字段之后，允许多条，规则名在所属类型内唯一。实体组件、顶层值、具名或匿名局部值、已支持的有限域泛型组件共用此语法。字段名指向当前完整候选值；`sale.cents` 是静态投影，不是可在运行时更改的路径字符串。允许调用本包、显式依赖包的普通纯函数（含显式泛型实例），如 `check ValidDays: customBusinessRule(days)`。不改变动作里的 `check expr`，不引入新 `guard`，不因函数存在而自动给其他包挂规则。

后续收敛：MW 源码去掉字段 `min/max`，不再提供两套范围约束语法。整数范围改用具名规则；数学函数和集合归约保持不变。标准蓝图中既有的字段模式不作为 MW 语法入口。

## 最小契约增补

1. `ComponentSchema` 与 `ValueSchema` 各增加 `checks: BTreeMap<String, ExprAst>`。默认空，空时不序列化，拒绝重复键。`mwc export` 在所属类型下导出规则名和表达式；规则参与规范化摘要、包锁及源码定位。使用已有表达式编码，包括 `__mw_member`。本次不增加通用反射或把任意函数还原为范围元数据。旧文档保持摘要，新文档在旧工具上须明确失败，不能静默丢失规则。
2. `CompiledPackSet` 增加两张可缺省的表：`component_checks` 按 `CompTypeId` 索引，`value_checks` 按限定类型名索引；表项均为规则名到 `ExprPlanId` 的有序映射。使用现有 `expr_plans`、参数槽和 VM。字段按模式键排序绑定，类型检查在编译时执行，包括未挂载的定义。要求返回严格的 `bool`；对展开后的指令执行白名单检查，拒绝直接或间接的图读取、集合扫描、外部状态和非确定性操作，运行帧也不提供图访问。
3. 在现有运行时层共享候选值检查入口，供动作、反应、直接图编辑、Python 初始化、临时覆盖层与演进验证调用。先完成权限检查、默认值及编辑合并、类型与边界检查；对存在的子对象自底向上执行，列表按下标，字段和规则按名称排序，`null` 不执行子规则。一次 `patch` 只检查最终候选值；独立的 `set` 逐次检查。事务内检查早于该写入对后续语句可见。使用请求预算；没有请求预算的入口也要共享有界计量，不为每条规则重置预算。升级涉及规则或传递依赖变化时重新校验历史候选值，不支持的演进须明确拒绝。
4. 约束返回假使用现有 `SchemaInvalid`，报告组件、子路径、规则名及源码位置，不输出候选值；算术错误、预算耗尽等保留原错误。预演和提交使用同一检查，任一失败拒绝整个批次。沿用现有持久化 `Map/List`、错误码、VM 指令、HTTP 信封及 PyO3 六入口，不增加依赖或领域回调。

## 验收

- 规则可从标准文档回读；无规则文档摘要不变；未知字段、错误形参、非布尔、重名、间接读图均被拒绝。
- `Price` 的同一规则分别检查 `sale`、`original` 和可空列表元素。单次 `patch` 同时改价能通过，拆成两个 `set` 时首步无效则整批回滚。反应、直接图编辑、初始化、覆盖层、演进和预演不能绕过检查。
- 用游戏接口的天数范围与价格顺序对比标准库规则和自定义函数，确认调用方能看到规则名与表达式；保留原接口基线和安装工具。
