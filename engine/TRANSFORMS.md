# 声明式变换与守恒转移

[transforms.py](transforms.py) 执行 [GRAPH_REWRITES.md](GRAPH_REWRITES.md) 的单动作子集。余额只存于 `graph.edges`，不保存第二份计数。下面的虚构数值只用于游戏。

## 运行眼药水例子

在工作区根目录运行，使用内存里的类型包和图，不需要存档或服务：

```sh
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v test_transforms test_transform_units
PYTHONPATH=engine engine/.venv/bin/python -B -c '
from test_transforms import example, APPLY, DRAIN
import transforms
s = example()
transforms.validate(s)
print(transforms.execute(s, APPLY))
print(transforms.execute(s, DRAIN))
print({e["source"]: e["properties"]["amount"] for e in s["graph"]["edges"].values() if "amount" in e["properties"]})'
```

[完整夹具](test_transforms.py) 用 `Module` 注册 `care.DropEquivalent`（`core.Integer` 子类型，`min=1, operations=[]`）和隐藏属性 `care.amount`。三种边的 `source` 分别为 `core.Item`、`care.Eye`、`care.Sink`，`target` 都是 `care.Batch`，均绑定 `properties={"amount": "care.amount"}`。人物携带瓶子，`composition.HasPart` 从人物指向 `node:eye_a`，属性为 `slot: left_eye`。开局只放一条 `care.BottleStock`，从 `item:bottle` 指向 `node:lot_a`，`amount: 100000`。

## 固定声明

世界或故事的 `rewrites` 由调用方固定到快照。以下是上述例子的声明（类型和初始实例另行安装）：

```yaml
rewrites:
  ledgers:
    care.Drops:
      quantity: care.DropEquivalent
      relations: [care.BottleStock, care.EyeStock, care.Loss]
      property: amount
      accounts:
        'item:bottle': {}
        'node:eye_a': {capacity: 2500}
        'node:lost': {}
  transforms:
    care.ApplyDrops:
      roles: {actor: core.Character, bottle: core.Item, eye: care.Eye, batch: care.Batch}
      params: {drops: std.Positive}
      require:
        - edge: {type: core.Carries, source: actor, target: bottle}
        - edge: {type: composition.HasPart, source: actor, target: eye, bind: mount}
        - edge: {type: care.BottleStock, source: bottle, target: batch, bind: stock}
      effects:
        - transfer:
            ledger: care.Drops
            from: bottle
            to: eye
            asset: batch
            ticks: {mul: [{param: drops}, 1000]}
            policy: exact
      record: {type: care.DropsApplied, capture: [mount.slot]}
    care.Drain:
      roles: {eye: care.Eye, lost: care.Sink, batch: care.Batch}
      effects:
        - transfer: {relation: care.EyeStock, property: amount, from: eye, to: lost, asset: batch, ticks: 500}
      record: {type: care.Drained}
  scheduled: [care.Drain]
```

`scheduled` 只是调用方的许可列表，不自动排期。两个独立的 `action` 参数如下：

```json
[
  {"id":"apply_01","type":"care.ApplyDrops","roles":{"actor":"character:anna","bottle":"item:bottle","eye":"node:eye_a","batch":"node:lot_a"},"params":{"drops":2}},
  {"id":"loss_01","type":"care.Drain","roles":{"eye":"node:eye_a","lost":"node:lost","batch":"node:lot_a"},"params":{}}
]
```

第一次的返回值如下。第二次后瓶中 `98000`、左眼 `1500`、流失账户 `500`，首次结果不变。没有显式 `write`，眼睛的疲劳属性就不会变化。

```json
{
  "type":"care.DropsApplied", "captured":{"mount.slot":"left_eye"},
  "effects":[{"ledger":"care.Drops","from":"bottle","to":"eye","asset":"batch",
              "quantity":"care.DropEquivalent","ticks":2000,
              "before":{"from":100000,"to":0},"after":{"from":98000,"to":2000}}]
}
```

## 变换契约

- `roles` 必填，1 至 16 个别名映射到具体节点或自定义边类型。`params` 可省略，最多 32 个别名映射到已注册标量值类型。请求的两组键必须与声明各自完全一致，实例须存在且类型匹配。`actor` 的行动授权由上层处理。
- `require` 可省略，最多 64 个 `edge`。`source/target` 只能引用具名角色，按方向、类型、端点及可选 `properties` 子集等值匹配，必须恰好一条启用边。`properties: {slot: left_eye}` 可限定槽位，也可用 `{param: side}` 代替常量。原生投影（含 `core.Carries`）只断言存在；持久边和 `composition.HasPart` 可 `bind`，不得与角色或其他绑定同名。
- `record.type` 是结果限定名；可选 `capture` 最多 64 个不重复的 `绑定名.属性别名`，读取前态。结果中 `from/to/asset` 是角色名，调用方需要同时保存当时的 `roles`。捕获值和余额仅供受信任的结果读取方，不自动公开。
- `effects` 必填，允许空数组。每项恰为一个 `transfer` 或 `write`，最多 64 次原始写入（转移算两次）。全部读取同一前态，写同一属性或同一 `(账本, 容器, 批次)` 两次均拒绝，包括别名重合。顺序复用余额请分成两个动作。不支持脚本、递归、任意路径或由请求传入效果。

### 属性写入

```yaml
effects:
  - write: {owner: eye, field: strain, op: decrease, value: 5}
  - write: {owner: bottle, component: care.Meter, field: level, op: set, value: {param: drops}}
```

`owner` 是角色名或匹配到的边绑定名。只能写已有自定义节点、普通边的已声明属性，或指定已挂载的 `component` 和属性别名；示例第二行需要先挂载 `care.Meter`。原生字段、组合边和存量边不可写。`op` 为 `set/increase/decrease`，遵守注册类型的操作权限、范围和引用约束，不截断。`set` 接受标量常量、参数或整数乘积；增减量同 `ticks`。返回 `{owner,field,op,before,after}`，这里 `owner` 是实例引用，组件字段为 `组件限定名.属性别名`。

### 本地数值计算

可在变换中声明 `compute`，最多 48 步。每步为 `{name: 变量, expr: 表达式}` 或 `{check: 条件}`。变量只能引用先前步骤、非账本数量的整数或 Decimal 动作参数以及 `pi`。`check` 必须返回布尔值；不成立、越界、缺参或运算无定义均拒绝整个动作。数值全部进入 `outcomes[].captured`（十进制字符串，供叙述者核验）。不会自动把结果放进人物记忆或公开视图。

```yaml
compute:
  - {check: 'x >= 0 and y >= 0'}
  - {name: length, expr: 'sqrt(x*x + y*y)'}
effects:
  - write: {owner: room, component: world.Meter, field: total, op: set, value: {formula: 'current+round(length)'}}
```

`formula` 只可用于 `set` 已声明的整数属性，额外可读目标属性的前态 `current`，结果须为有符号 64 位整数且满足属性契约。不开放其他字段读取、跨属性路径、循环、脚本或账本转移。`compute` 仅接收声明时锁定的公式，动作请求只能给值。公式不能修改绑定、同轮其他动作或直接发事件。

每式最长 512 字符，树深至多 24；使用整数常量，分数写 `1/2`，支持 `+ - * /`、比较、`and or not`、`choose(条件,真值,假值)`（只求选中分支）、`min max abs floor ceil round sqrt exp ln sin cos`。角度为弧度且绝对值不超过 10¹²。运算用 40 位有效十进制数字，指数范围 −96 至 96，回执保留 24 位有效数字，舍入为就近取偶。中间量未按回执精度重新取整。有限精度不保证近奇异问题的相对误差；依赖精确边界的实验应显式约束范围。此语法不扩展 v8 IR 的精确有理运算。

### 账本与精确转移

- `quantity` 是已注册的 Integer/Bounded 值类型限定名，绑定可选的 `rewrites.quantities` 条目。无条目时用类型 ID 区分存量，只接受 `ticks`。`relations` 列出专用边类型，每种只能归属一个账本。边必须 `unique`、目标类型统一、每个来源类型只对应一种边；唯一字段 `property`（默认 `amount`）必须为该类型、`hidden`、无期限。建议用 `operations: []` 关闭普通写权限。资产类型不能兼作容器类型。
- `accounts` 按实例引用显式、完整建账。固定账户必须存在，即使余额为零；不允许同一容器同量纲重复建账。`{}` 不另设容量，`capacity` 是非负整数上限，计算合并后的所有批次之和。未建账不能收付；已建账缺边为零，正数才存边，归零删边。新边 ID 按账本、容器、资产确定性生成，碰撞拒绝。存量边不能关闭、过期、挂组件或设置属性定时器；图 `adjust` 规则不得指向这些关系。
- `transfer` 选 `ledger`，或按设计示例用来源 `relation` 反查账本，二选一。可选 `property` 必须与账本一致。`from/to` 为不同已建账实例的角色，`asset` 为同一批次角色；去向边按其容器类型推导。不允许外部账户，流失也须转入显式账户。`policy: exact`（默认）须足额完成，否则整个动作失败。
- `ticks` 为正整数、`{param: 名称}` 或 `{mul: [因子, ...]}`（2 至 8 个正整数常量或整数参数，不嵌套，最多一个存量类型参数）。布尔、浮点、非正数及溢出均拒绝。存量、容量、转移量、乘积和求和上限均为 `2**63-1`。结算前后按 `(账本, 批次)` 核对总量。

### 显式单位换算

沿用上例的类型、角色、前置条件和账本。在 `rewrites` 下增加 `quantities`，把 `care.ApplyDrops` 的 `params` 和 `effects` **替换**为下列内容：

```yaml
quantities:
  care.DropEquivalent:
    dimension: care.drop_equivalent
    base_unit: milli_drop
    units:
      滴当量: 1000
      third: {numerator: 1000, denominator: 3}
      pair: '3/2'
```

```yaml
params: {drops: core.Decimal, measure: core.Text}
effects:
  - transfer:
      ledger: care.Drops
      from: bottle
      to: eye
      asset: batch
      amount: {param: drops}
      unit: {param: measure}
      policy: up_to
      on_zero: reject
```

- 量纲 `dimension` 用限定名。同一账户同一量纲只能建账一次，即便使用不同类型 ID。每个类型的单位表独立；同名单位、属性的 `unit` 标签、相同量纲都不授权跨类型转移。这里的虚构滴当量不能推算成毫升。
- `base_unit` 隐含为 1 tick，显式列出时倍率只能为 1。`units` 最多 64 项，名称区分大小写、无空白、最多 48 字符。倍率是每单位的 ticks 数，可用正整数、十进制字符串（如 `'0.25'`）、正整数比 `'3/2'` 或 `{numerator: 3, denominator: 2}`。分子分母上限同存量。计算用精确有理数，禁止浮点、布尔和指数记法。
- `ticks` 与 `amount` + `unit` 二选一。`amount` 接受正整数、十进制字符串或整数/Decimal 参数，`unit` 接受字面名称或 Text/Enum 参数。如 `amount: '0.5', unit: 滴当量` 即 500 ticks。十进制输入不带符号或多余前导零，最多 18 位小数，参数还须通过声明类型校验（`core.Decimal` 最多两位）。存量类型参数本身已经是 ticks，只能用于相同类型；作 `amount` 时须明写该类型的基本单位。未声明单位、请求量溢出、不能整除为正整数 ticks 时，`up_to` 也拒绝。
- 回执 `ticks`、`before`、`after` 总是基本单位。显式输入单位时，另返回实际成交的 `amount` 字符串和 `unit`；两种输入都能用 `output_unit` 指定输出单位，写法同 `unit`。有限小数去尾零，循环小数返回最简分数字符串（如 `'1/3'`），不舍入。原有 `exact` + `ticks` 回执不变。

### 部分转移与零成交

`policy: up_to` 取不超过请求量的最大合法整数。来源只看指定批次，去向剩余容量扣除**所有批次**，未设容量也受整数上限约束。两端每批余额都必须为零或在类型允许的正数范围内。例如下限 5，来源 15，去向为空且容量充足，请求 13 只能转 10；请求 15 可转完并删来源边。

同一动作仍读同一前态，不得重复触及同一个 `(账本, 容器, 批次)`，零成交也占用该位置。先预留所有 `exact` 的净容量，再按声明顺序为 `up_to` 分配，前一笔实际转出释放的容量可供之后的批次使用，不预借后续转出。回执仍按声明顺序排列。最终合并检查类型、容量和守恒，一处失败则整笔动作不发布。要复用同一批次的余额，拆成有序动作。

`up_to` 回执增加 `policy`、`requested_ticks`、`partial`（实际小于请求）和 `on_zero`。零成交默认 `reject`，显式 `record` 才返回 `ticks: 0, partial: true`，不创建、替换或删除存量边。该策略不跳过前置条件、权限、建账、输入校验，也不取消同动作的其他独立效果。只希望发生正数转移时才执行其他效果，应保留 `reject`。定时动作沿用 `scheduled` 许可和角色限制，到期时按当时余额走同一结算，不预扣或锁定存量。

**可运行示例**：[单位夹具](test_transform_units.py) 在 `node:eye_a` 另放 `node:lot_b` 的 750 ticks。请求参数 `{"drops":"2.25","measure":"滴当量"}` 换算为 2250 ticks，剩余容量 `2500 - 750 = 1750`。瓶中扣 1750，目标批次增加 1750，另一批次保持 750。

```sh
PYTHONPATH=engine engine/.venv/bin/python -B -c '
from test_transform_units import measured_example, MEASURED, Q
import transforms
s = measured_example()
transforms.validate(s)
assert transforms.to_ticks(s, Q, "2.25", "滴当量") == 2250
print(transforms.execute(s, MEASURED)["effects"][0])
assert transforms.from_ticks(s, Q, 1750, "third") == "5.25"'
```

```json
{"ledger":"care.Drops","from":"bottle","to":"eye","asset":"batch","quantity":"care.DropEquivalent",
 "policy":"up_to","requested_ticks":2250,"ticks":1750,"partial":true,"on_zero":"reject",
 "amount":"1.75","unit":"滴当量","before":{"from":100000,"to":0},"after":{"from":98250,"to":1750}}
```

`to_ticks(state, quantity, amount, unit)` 和 `from_ticks(state, quantity, ticks, unit)` 是只读换算，可用于零余额；不检查账户、可见性或转移许可。`quantity` 是值类型 ID，绝不是单位名。输入量按基本单位可表示时才转换成功，账户类型边界在实际转移时检查。

## 集成边界

`transforms` 接受已安装类型且结构合法的**完整**快照。不能传局部窗口；只看片段无法证明唯一性或余额覆盖。校验错误抛 `ValueError`（含 Pydantic 校验错误）。

1. `validate(state)` 只读，校验固定声明、引用和全图账目。开档或可信导入时由调用方设置初始边。单个快照无法证明是否曾被篡改。
2. `protected(state)` 返回与可变对象分离的规范 JSON 字符串，直接 `==` 比较。含固定声明、受管边完整记录及 ID、关系与量纲定义、账户及余额端点类型。每个非授权阶段（手写编辑、规则、期限、回收等）前后都比较，变化就回滚，不能只比整轮净额。还须对最终状态 `validate`，例如拒绝新设的存量属性定时器。相同终态的写入意图须由调用方检查请求。
3. `execute(state, action)` 在私有工作快照上执行一个已授权动作，先检查再发布；成功原地更新，返回 `{type,effects,captured}`，失败不写该动作。每次成功后刷新保护基线。动作队列、跨操作冲突、调度和投影许可、身份授权、结果落盘、时间、版本及整轮回滚仍归调用方。
4. `transfer_balance(source, destination, amount, *, capacity=None)` 是纯算术函数，返回 `(新来源, 新去向)`。余额非负，金额为正；至多一端可为 `None` 表示外部且该端返回 `None`。`capacity` 只约束内部去向。函数不识别账户身份，支付方须另查双方不同。例如 `transfer_balance(80, 15, 20, capacity=35) == (60, 35)`。
