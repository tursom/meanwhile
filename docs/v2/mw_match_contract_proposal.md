# 评审稿：MW 动作块与具名联合的 match

**状态：A、B 均已确认。** 涉及 `v2_frozen_contracts.md` §3、§4.1、§6。两项共用 `match`，不增加 `trait`、隐式分派或新关键字。

## A. 动作块

```mw
match approved {
    true => { emit Approved { order } },
    false => {
        check len(reason) > 0
        emit Rejected { order, reason }
    },
}
```

多个独立反应可能重新读到已修改的状态，无法替代一次选择。在 `ActionStmt<E, C, G>` 末尾追加 `Match { selector: E, arms: Vec<Vec<Self>> }`，标准蓝图使用 `op: match`。上例对应：

```yaml
op: match
selector: '__mw_match(approved, __mw_case(true), 0, __mw_case(false), 1)'
arms:
  - [{op: emit, occurrence: Approved, fields: {order: order}}]
  - - {op: guard, expr: 'len(reason) > 0'}
    - {op: emit, occurrence: Rejected, fields: {order: order, reason: reason}}
```

空分支写作 `[]`。选择器使用已有的值匹配或条件匹配表达式，结果是从 0 开始的分支序号。编译时校验所有分支、选择器的整数类型、非空分支表及相关预算；运行时非法序号拒绝执行，不默认为空操作。选择器、分支顺序和完整语句参与摘要、权限及依赖分析，工具无法判断的分支标为未知。

- 动作、成员动作及反应中的语句块支持 `match value { ... }` 和 `match { ... }`。分支都是块，可显式写 `{}`。不混用表达式与块，不把表达式里的记录构造误判为块。
- 被匹配值只求值一次；条件按顺序短路。沿用穷尽性检查和末尾 `_` 规则。只执行第一个命中块，结束后继续外层语句；局部绑定不逃逸。块内用 `check`，不新增入口 `guard`。
- 复用事务、授权视图、预算、随机序列与续算栈。挂起后从原分支继续，不重新选择；失败整体回滚，不重试另一分支。

## B. 具名联合的分支绑定

```mw
component Image { url: str }
component Video { seconds: int }
component Media = Image | Video

fn describe(media: Media) -> str {
    return match media {
        .image(image) => image.url,
        .video(video) => str(video.seconds),
    }
}
```

表达式和动作块均支持 `.image(image)`，按 `value_unions` 中的显式键验证，分支内绑定到相应具名记录类型。禁止未知、重复、遗漏的分支（除非有末尾 `_`）、跨分支引用、绑定名冲突、绑定模式与 `|` 混用。首版只对非空具名联合做一层解构，嵌套可再写 `match`。不按字段形状猜测类型，不允许直接访问联合的不确定字段。

建议扩展标准表达式的保留写法：在 `__mw_case` 内使用 `__mw_variant("image", "image")` 表示分支键和局部绑定名。复用已有 `Contains`、`Member`、寄存器和前向跳转；只在命中后取分支值。动作解构可通过编译器生成的唯一局部量保存一次求值的联合快照，选择器与块内绑定读取同一快照；保留内部 `__mw_payload(value, "image")` 用于已选块的类型化投影。校验联合、键和作用域，缺失时拒绝，不开放任意动态字段读取。标准蓝图重新编译也必须检查绑定，不能仅依赖 `.mw` 前端。

## 兼容性与验收

沿用 `meanwhile.blueprint/2`、现有值编码、VM 指令、依赖、错误码、存储、HTTP 和 PyO3 六入口。旧文档语义与摘要不变，新语句需要配套工具。验证源码与导出重编译一致、旧枚举及条件匹配回归、跨包联合、错误与作用域诊断、未选分支不读写、局部变量和循环、事务回滚、挂起恢复、预算、权限及模型检查。只使用合成数据与临时工作区。
