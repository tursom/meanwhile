# 评审稿：跨包值模板、联合与字典取值

**状态：A、B、C 均已获批准。** 对应 `v2_frozen_contracts.md` §3、§4.1、§6。HTTP 方法、路径、状态、字段文案和协议绑定仍由资源包或工具解释，不加进内核。

## 已有实现与冲突

同包 `Response<Page<GameCard>>` 已能按需展开，`Map<str, Price>` 使用已有 `Value::Map`，常量键投影复用 `Member`，字段文案复用 `guide.components`。这些做法没有改动冻结的公开结构。但只导出具体实例会丢失未被引用的模板；现有 `ValueSchema.fields` 只能声明固定的一组字段；`Member` 的第三个参数是常量字符串，不能接收 `prices[region]` 的求值结果。

## A. 导出可由其他包实例化的值模板（建议）

目标：库定义 `component Response<T> { data: T }`，使用方可以写 `common::Response<GameCard>`。没有 `use`、参数个数错误、局部类型逃逸和未解析的类型均拒绝。模板自身的名称按定义包解析，实参按使用包解析；两个包各自的 `GameCard` 不得串用。

- `BlueprintDoc` 增加 `value_templates: BTreeMap<String, ValueTemplate>`、`value_applications: BTreeMap<String, ValueApplication>`。新增 `ValueTemplate { parameters: Vec<String>, numeric: BTreeSet<String>, body: ValueSchema, locals: BTreeMap<String, ValueSchema> }` 和 `ValueApplication { template: String, arguments: Vec<String> }`。模板体的形参和嵌套应用使用保留的类型占位符，绑定发生在类型位置，不用正则替换任意表达式，不把 MW 源程序或文件路径嵌入蓝图。
- 标准文档可单独导出，能从应用表还原作者的实例名。依赖集齐后按确定顺序展开、去重，计入包预算；具体值仍进入现有 `CompiledPackSet.value_types`、`value_checks`，不新增运行时泛型。源码、标准文档、工作区锁重编译的语义与摘要须一致。

## B. 明确分支的具名联合（建议仅作为兜底）

建议写法 `component Media = Image | Video`，字段写 `media: Media`。优先使用普通组件或枚举。只有确实存在互斥形状时才声明联合，不允许后台按第一个能匹配的模式猜分支。

- `BlueprintDoc`、`CompiledPackSet` 各增加 `value_unions: BTreeMap<String, BTreeMap<String, String>>`，即联合名到「显式分支名 → 具名值类型」；编译后绑定为全名。只接受两个以上、名称唯一且可见的分支。联合不占实体组件槽。
- 运行时沿用 `Value::Map`，如 `{ image: { ... } }`，显式且恰有一个已知分支。逐层验证、执行所选分支的 `check`，拒绝无终止路径的递归；不允许把分支字段当成联合的公共字段。第一版不增加模式匹配指令。
- 这是 **MW 内部已解码值**，不要求外部 JSON 多包一层。协议层单独描述已有判别字段或分支选择方式。未映射的 JSON Schema `oneOf`、`anyOf`、protobuf 可全不选的 `oneof` 不自动转成同一种联合，也不会仅凭 MW 校验宣称外部协议无损。

## C. 字典变量键下标（建议）

在 `ExprOp` 尾部追加 `MapGet(Reg, Reg, Reg)`，依次为结果、字典和字符串键。保留常量键的 `Member` 快路径；`__mw_key` 接受字符串表达式。`prices[region]` 的类型为字典值类型，缺键报错而非返回 `null`，与常量键一致。可先用 `contains(prices, region)` 检查。按现有 VM 预算计费，不回显键；不引入动态组件反射或下标赋值。

## 兼容性与验收

新增表缺省为空，空表省略，非空参与规范摘要；不改已有指令编号、值标签、PyO3 六入口、HTTP 信封、错误码、依赖或存储格式。新蓝图要求使用配套工具，不静默降级。验证跨包同名模型隔离、导出再编译、变更模板后的锁校验、歧义及非法分支拒绝、预算耗尽、缺键与空值区别、失败回滚和诊断不泄露数据。未批准的部分继续使用第一阶段的边界。
