# 动态创世规则

规则只在本档本分支生效。通过**管理节点**的 `operations` 新增、整体替换或删除，不能在普通回合的 `changes` 里写。下面的管理草稿让安娜在蓝花生效时保持体力，并在每次成功付款后获得十分钟蓝花：

```json
{
  "intent": "设定蓝花与体力保护",
  "operations": [
    {"op":"rule", "id":"mist", "text":"每到月末，城外的雾就会变成蓝色。"},
    {"op":"rule", "id":"flower", "label":"蓝花祝福",
     "when":{"kind":"action", "type":"economy.Paid", "roles":{"actor":"character:anna"}},
     "effect":{"op":"status", "target":"character:anna", "id":"blossom", "label":"蓝花",
               "minutes":10, "policy":"rule_only", "stacking":"refresh"}},
    {"op":"rule", "id":"tireless",
     "when":{"kind":"turn"},
     "conditions":[{"op":"has_status", "id":"blossom"}],
     "effect":{"op":"prevent_decrease", "target":"character:anna", "field":"body.stamina.current"}}
  ]
}
```

省去 `tireless` 的 `conditions` 就是无条件「永不疲惫」。`mist` 只有叙事含义，不读写数值，也不自动生成事件。规则描述是数据，不执行脚本、模板、表达式或任意路径操作。

## 声明

- `{"op":"rule","id":"…",…}`：新建或同 ID 完整替换，重新绑定实例，清空余数和故障。`{"op":"remove_rule","id":"tireless"}`：删除已有规则，不撤回先前效果，也不解除已经授予的状态。
- 每档快照最多 128 条，ID 符合 `[a-z][a-z0-9_-]{0,47}`。可附 `label`（最多 32 字）和 `text`（最多 2048 字）。纯叙事规则需要 `text`；执行规则需要一个 `when`、至多 8 个 `conditions` 和一个 `effect`。未知字段、伪造运行时数据一律拒绝。
- 多个效果拆成多条规则。普通效果按规则 ID 字典序执行，所有 `prevent_decrease` 再按 ID 执行。顺序不依赖声明顺序或序列化顺序。每条规则读取轮到它时的状态，先前写入对后续规则可见，不会重入或重新扫描。

### 触发 `when`

| 声明 | 次数 |
| --- | --- |
| `{"kind":"turn"}` | 每个普通回合一次，包括零分钟。管理、读档、校验不触发。 |
| `{"kind":"every","minutes":10}` | 每满 10 个实际游戏分钟一次，不按钟表整点对齐。周期为 1 至 `2^53-1` 的整数。 |
| `{"kind":"action","type":"economy.Paid","roles":{"actor":"character:anna"}}` | 本轮 `turn.outcomes` 中符合的成功回执数。匹配**回执类型**，不是请求名 `economy.Pay`。可省略 `roles`，至多 16 个角色按子集匹配，核对实例代次；外部端点用 `external`。包括原生支付和定时动作产生的回执。 |
| `{"kind":"event","id":"first_rain"}` | 指定 `graph.events` 键在上一步不存在、本步存在时一次。保留、改摘要、删除不触发；删除后另一步重建可触发。 |

定时规则用 `次数, 余数 = divmod(旧余数 + turn.minutes, 周期)`。例如周期 10，先过 7 分钟，再过 25 分钟，第二步触发 3 次、余 2 分钟。跨日、中断、分支和撤销都以该节点的实际时间与余数为准。**一次结算只在终点判断一次条件**，不回放中间时刻；状态在终点已经到期则不算存在。条件不成立或写入被拒时也消耗本次周期，不欠账。只有 `add` 乘以次数；其余效果每条规则最多执行一次，包括 `stack`。没有逐分钟循环。

### 条件和效果

`conditions` 省略即无条件，否则各项必须同时成立。`has_status` / `missing_status` 只带 `id`，判断是否存在，与值为 `false` 或 `0` 无关。`eq` / `ne` / `lt` / `le` / `gt` / `ge` 带 `target`、`field`、`value`，严格同类型比较；大小比较仅支持整数。缺失或未初始化不等于比较成功，判断不存在用 `missing_status`。

以下也是一份完整管理草稿。先定义数值状态，处于饱食状态时每十分钟积累 2 点；新增 `first_rain` 事件解除蓝花。

```json
{
  "intent": "设定积累和解除条件",
  "operations": [
    {"op":"status", "id":"charge", "target":"character:anna", "label":"积累", "value":0, "policy":"rule_only"},
    {"op":"rule", "id":"gain", "when":{"kind":"every", "minutes":10},
     "conditions":[{"op":"ge", "target":"character:anna", "field":"body.satiety", "value":40}],
     "effect":{"op":"add", "target":"status:charge", "field":"value", "value":2}},
    {"op":"rule", "id":"wash", "when":{"kind":"event", "id":"first_rain"},
     "effect":{"op":"remove_status", "id":"blossom"}}
  ]
}
```

- `add`：有符号整数乘以触发次数，加到当前整数上。负值表示减少，单次增量绝对值不超过 `2^53-1`。`set`：写入指定整数、布尔或非空文本。两者都经 `authoring.set_value(..., source='rule')`，不能绕过类型、写权限、资金或移动限制。
- `prevent_decrease`：只带 `target`、`field`。若最后的整数比回合前低，恢复到回合前数值；保留增加。它不取消动作、不返还交易，也不恢复已经删除的主体或状态。
- `status`：直接使用 `author_contract.Attach`，期限 `turns` 或 `minutes` 二选一，从本轮终点开始。重复授予遵循 `stacking`：`reject`（默认）、`refresh`、`stack`。需要规则后续可改或解除时指定 `policy:"rule_only"` 或 `normal`。`remove_status`：只带 `id`；已不存在则无操作。级联解除也须通过子状态权限检查。

## 冲突与失效

原生结算、场景变化、状态到期及合法的本轮状态编辑先发生。规则在此基础上依次操作：多个 `add` 累加，`set` 覆盖先前值，保护效果最后兜底。受锁字段仍须通过授权检查，`prevent_decrease` 不是豁免锁的途径。规则之间不会绕过 `authoring` 的 `source='rule'` 权限。

普通实体在声明时检查存在性、读取字段并绑定代次；不会因旧规则而阻止回收。同 ID 新实例不能继承旧规则，需重新声明。没有稳定代次的 `local:`、`detail:` 不作绑定目标。`status:ID` 是动态槽位，只允许 `field:"value"`，可先声明规则再授予状态，过期后重新授予同 ID 会再次生效。事件触发器的 ID 是监听键，不要求预先存在。

快照 `author.rules[id]` 保存声明和可选的 `bindings`、`remainder`、`fault`，不含管理操作的 `op`、`id`。`fault` 记录上次触发的故障：`stale` 为代次不符，`unavailable` 为主体或条件读取失效，`rejected` 为效果不可用、越界或权限拒绝。跳过该条，其他规则继续；下次触发重新判断。未触发不清除旧故障。快照校验只检查结构、绑定键、代次格式和余数范围，不重新要求目标存活。

**最终校验失败时**，例如原生引用无效、跨字段约束或受管存量冲突，整轮回滚，不能吞掉校验错误保存半成品。在原分支头用管理草稿 `{"intent":"解除冲突","operations":[{"op":"remove_rule","id":"bad"}]}` 移除或同 ID 改写，再预演。管理节点不运行任何规则，不需要先成功推进一轮。

## 主模块接线

1. `authoring` 已鉴权的管理分发中，`op.get('op') in author_rules.OPS` 时调用 `author_rules.apply(state, op)`。使用完整工作副本，管理批次整体校验提交，不能开放普通回合写 `author.rules`。
2. `authoring.validate(state)` 调用 `author_rules.validate(state)`，不要在读档或校验时重放 `apply`。含创世数据的回合和预演须加载完整快照，不能把场外实体当作不存在。
3. `state._advance` 在时间、动作回执、场景、代次和图事件更新后，第一次 `_validated` 前调用 `computed.update(authoring.settle(previous, state, request.status_values))`。后者先处理到期及手动状态编辑，再 `return author_rules.settle(previous, state)`。返回的是成功写入的 `(target, field)` 集合，供属性生命周期跟踪。保留后续 `plan.guard()`、完整校验及回收。不要在第二次校验或管理节点再调用。
4. `authoring` 的单次写入须先完成权限和局部校验再修改，包括状态级联删除和锁值更新。规则仅捕获单条操作的 `ValueError` / `KeyError`，不接管事务或终检。预演使用独立副本，不能再把预演结果当作本步输入。

从仓库根运行 `engine/.venv/bin/python -B -m unittest discover -s engine -p 'test_author_rules.py' -v`。
