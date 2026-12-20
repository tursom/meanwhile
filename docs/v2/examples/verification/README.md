# 用真实 Runtime 检查提现模型

在仓库根目录、已安装项目 Python 依赖（含 PyYAML）并能构建 `native/v2` 的环境运行：

```sh
python3 tools/mw_verify.py
python3 tools/mw_verify.py docs/v2/examples/verification/verify.yaml --baseline-only
```

第一条命令读本目录的 [verify.yaml](verify.yaml)，先跑基线，再分别加载两个故障包。第二条只验证基线。可将配置和 `mutations/` 一起复制到临时目录，传入新配置路径。标准输出是 JSON，退出码 `0` 表示通过，`1` 表示反例、存活或命中集合不符，`2` 表示未决或输入/构建错误。

[Python 工具](../../../../tools/mw_verify.py) 用 Cargo `--locked` 构建一次 [JSON 入口](../../../../native/v2/crates/py/examples/mw_verify.rs)，每轮启动独立进程。入口与 [Rust 回归](../../../../native/v2/crates/runtime/tests/slice/withdrawal.rs) 共用 [Native BFS](../../../../native/v2/crates/runtime/tests/slice/verification/mod.rs)。只使用合成种子与内存存储，不调用 HTTP、PyO3 或部署工作区，不把验证配置、搜索队列或诊断写进蓝图或工作区锁。

## 如何读结果

- `baseline.status=PASS`：该有限模型队列耗尽，规则均实际绑定过、查询完整、目标全部可达，且没有违规。默认结果为 **19 个不同状态、21 次提交、111 次守卫拒绝**。种子和重放不计入提交数。
- `FAIL`：在同一状态检查所有规则，找到证据后从空存储重放，在完整图和全部违规行一致时才报告反例。`findings` 每行有 `rule_id / view / severity / subject / reason`，保留视图的 `expected / actual / related` 等附加字段（Native 带类型值）。同一组证据共用一条 `path`，每步是 `[权限, {action, scope, args}]`。`pack_digest` 标识该轮编译计划，`replayed` 表示反例重放成功。
- `INCONCLUSIVE`：查看 `reason`，例如预算用尽、执行异常、查询不完整、重放不符、MW 与独立求和结果不一致或覆盖不足。配置、解析或编译失败也不得当成通过。`complete` 仅表示队列是否耗尽；`states / checked` 区分已发现和已检查状态。`bindings / empty_bindings` 是各规则累计绑定次数和从未绑定的 ID，`reached / uncovered` 是已覆盖和未覆盖目标。反例提前终止时，这些仅描述已检查的前缀。

只有基线 `PASS` 才调度变异。否则 `mutations=[]`、`score=null`。每轮只编译一个额外的 MW 包，两个故障包故意同名以检验隔离。默认应看到：

| 故障包 | 最短反例 | `actual_rules`（集合） |
| --- | --- | --- |
| [残留手续费](mutations/residual_fee.mw) | `SubmitWithdrawal → ConfirmOfflinePayment` | `WrongHold`、`WalletTotal`（钱包应冻结 100 分、实际 0 分） |
| [尝试额少一分](mutations/incorrect_attempt_amount.mw) | `SubmitWithdrawal → StartPayout → RecordPayoutSuccess` | `InvalidProof`（应为 9900 分、实际 9899 分） |

`outcome` 区分 `killed`（可重放违规）、`survived`（完整通过，不推断等价）、`inconclusive`（未决）、`invalid`（文件、解析或编译无效）。仅当首个违规状态的规则 ID 集合与 `expected_rules` **完全相等**时 `expected_hit=true`。无关、漏报或额外命中均不计分。`score = 预期命中数 / (killed 数 + survived 数)`，分母为零时为 `null`。总 `status` 优先报告确定失败；没有确定失败但有无效或未决时为 `INCONCLUSIVE`，不能只看分数。

## 配置边界

- `model: withdrawal`：目前唯一适配器。固定使用 [业务包](../withdrawal.mw)、[只读检查包](../withdrawal_checks.mw) 和 [单订单输入域与种子](../../../../native/v2/crates/runtime/tests/slice/verification/withdrawal.rs)。`max_states` 是包含初态在内的正整数预算，不是模型状态上界的证明。
- `rules` 非空。每项声明唯一 ASCII `id`、唯一全限定 `view`、恰好一个节点参数的 `bind`、`expect: empty` 和 `severity: error` 或 `warning`。严重度是诊断标签，不屏蔽违规。`WalletTotal` 绑定 `{account: demo.withdrawal.Wallet}`，其余视图绑定 `{order: demo.withdrawal.Withdrawal}`。对每个匹配节点执行只读单投影，不能用分页列表替代全量绑定。返回行必须给出绑定节点 `subject` 和非空字符串 `reason`。Rust 独立求和只做交叉核对，不代替 MW 产生证据。
- `reachability` 非空。每项指定节点 `component`、字符串或枚举 `field` 和非空 `values` 列表；每个值都要在至少一个已检查状态出现。未知字段、错误类型、非法枚举或重复目标在搜索前拒绝。
- `mutations` 可省略。每项声明唯一 `id`、相对于配置文件的 `file: mutations/<name>.mw`、非空且不重复的已声明 `expected_rules`。可用较小的 `max_states` 单独限制一轮。首版故障只用数据反应（`let`、`set`、`patch`），不支持重写 AST 或扩展模型的动作域。
- 未知配置键、重复 YAML 键、别名及无效绑定均拒绝。单个故障包缺失或非法不阻断后续独立包。

每个候选从新 `MemoryBackend` 重放父路径，按作用域内所有实体引用和组件值精确去重。只有 `GuardRejected` 算拒绝且图必须不变。模型无删除、时间推进、随机抽取、消费投递或同请求 ID 重试；仅对[指定有限输入域](../../mw_model_checking.md)检查提交后状态，不证明任意订单数量或外部通道行为。

## 回归命令

Rust 回归还单独提交两张同钱包订单，结清其中一张并注入残留后，断言 `WalletTotal` 报出期望 10100 分、实际 10000 分。这条路径不计入单订单 BFS。

```sh
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-runtime --test slice memory::withdrawal -- --nocapture
python3 -m pytest -q tests/test_mw_verify.py
```
