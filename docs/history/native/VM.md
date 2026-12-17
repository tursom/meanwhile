# meanwhile-vm

Rust 2021，执行受限的 v8 标量表达式。输入是已降级的 JSON IR 和一次调用的局部值快照，不是表达式源码。无 Python、数据库或图访问能力。宿主负责在同一版本上提供已授权的局部值，校验声明、量纲与轴绑定；原始 JSON 的大小、重复键和数字拼写也应在转换成 `serde_json::Value` 前检查。

```rust
use meanwhile_vm::Plan;
use serde_json::json;

let expr = json!({"op":"div","args":[
    {"op":"delta_since","axis":"clock","anchor":"last"},
    {"field":"period"}
]});
let plan = Plan::compile(&expr)?;
let result = plan.run(&json!({"clock":11,"last":6,"period":3}))?;
assert_eq!(result, json!({"numerator":5,"denominator":3}));
# Ok::<(), String>(())
```

## 输入与输出

`Plan::compile(&Value) -> Result<Plan, String>` 只接受以下封闭节点。局部 ID 匹配 `[A-Za-z][A-Za-z0-9_]{0,63}`，不能带路径或作用域。

| 节点 | 含义 |
| --- | --- |
| `true`、`false`、有符号 64 位整数 | 字面量 |
| `{"field":"f"}`、`{"metric":"m"}` | 从同一个扁平对象读取局部值 |
| `{"op":"delta_since","axis":"m","anchor":"f"}` | 两个值必须是整数，且 `0 <= f <= m`，返回 `m - f` |
| `{"op":"...","args":[x]}` | `floor`、`ceil`、`not` |
| `{"op":"...","args":[x,y]}` | `add`、`sub`、`mul`、`div`、`min`、`max`、`lt`、`lte`、`gt`、`gte`、`eq`、`and`、`or` |
| `{"op":"clamp","args":[x,lo,hi]}` | `min(max(x,lo),hi)`；按 v8 验证规则，边界是有序的整数字面量 |

`plan.run(&values) -> Result<Value, String>` 要求 `values` 为对象，只解析实际读取的键。输入局部值和输出结果使用相同的标量约定：

- JSON 布尔值和 `i64` 整数严格区分。逻辑操作只收布尔值，`eq` 可比较两个布尔值或两个数，其余算术和顺序比较只收数值。不接收浮点数。
- 分数对象恰有 `numerator` 和 `denominator` 两个字段。分量可为 `i64` 或规范十进制整数字符串（无加号、前导零或负零），分母必须为正。输出约为最简分数，超出 `i64` 的分量用字符串。绑定层可用 `Fraction(int(numerator), int(denominator))` 还原。分数只作为局部值或结果，不是 IR 字面量。
- `div` 要求正除数，始终返回分数，包括分母为 1 时。加减乘有分数参与即保留分数；`min`、`max` 相等时保留首项类型。`floor`、`ceil` 显式返回整数。每次读取和每步计算都检查数值本身在 `i64` 范围内，不截断、不饱和。
- `compile` 对齐 `expressions.evaluate`，从左到右求值，`and`、`or` 两侧都会执行。另一个入口 `Plan::compile_short_circuit` 才开启短路并接受 `{"op":"choose","args":[condition,yes,no]}`。两臂都编译校验，只执行选中臂；此模式仍用精确比值，不是 Decimal 公式引擎。

错误字符串以 `E_INVALID_SCHEMA`、`E_CROSS_SCOPE_DIRECT_REF`、`E_UNRESOLVED_SYMBOL`、`E_TYPE_MISMATCH`、`E_BUDGET_EXCEEDED` 或内部校验错误 `E_INTEGRITY` 开头。静态可判定的形状和类型错误在编译时报错；无声明的局部值在执行时检查。

## 计划与预算

编译器生成前向寄存器指令，验证操作数已初始化、类型、分支汇合与跳转目标。根深度 0，最大深度 19；每个计划至多 1024 条指令和 1024 个帧槽。分子和分母各限 4096 位，输入十进制分量至多 1234 位数字，运算结果约分后检查位数。

`plan.instruction_count()` 返回单次执行的指令上界。`run` 使用该上界；跨行或跨计划可用 `plan.run_with_budget(&values, &mut remaining)` 共用 `usize` 额度。每条实际执行的指令扣 1，包括跳转、常量、读值和出错指令；跳过的指令不收费。额度不足即报错，不退还已消耗的额度。

`Plan` 可 `Clone + Send + Sync`，克隆共享只读代码，每次执行单独分配帧。`PlanCache::default().compile(&expr)` 的缓存实例可由宿主持有并复用，按完整 IR 相等性缓存最近 16 个成功的默认模式计划。按制品与语义隔离缓存，不能用命中代替授权检查。没有全局缓存，也不缓存快照或结果。

在 `native/` 下执行 `cargo test -p meanwhile-vm --locked`。
