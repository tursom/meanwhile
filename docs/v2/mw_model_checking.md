# MW 业务模型检查设计：资源包写规则，Rust 探索状态

**可运行的 MW 有限模型。** [运行说明](examples/verification/README.md)包含转账、战斗和提现三个例子。`mwc verify` 从主包的 `verify` 块编译输入域、动作和性质，直接执行 Rust BFS，无需为新模型写 Rust 适配器。`verify.yaml` 是旧版提现专用入口，保留其独立校验和变异计分。下文 §1.1 的额外回执断言和交叉求和特指该入口。自动推导任意业务的参数域、增量检查和时序验证仍是提案。

- 想看**验证器如何工作**：读 [verifier.mw](examples/verifier.mw)。用 MW 自己的实体、动作和视图演示广度优先搜索的队列、去重、反例和中断。候选与检查结果由调用者提供。
- 想看**验证器如何检查自己**：读 [search.mw](examples/verification/self/search.mw) 和[独立对照说明](examples/verification/self/README.md)。前者检查协议模型，后者用图上的最短距离核对真实搜索器的结论、预算行为及反例。
- 想看**业务方怎么写规则**：读 [withdrawal_checks.mw](examples/withdrawal_checks.mw)。它依赖已有的 [withdrawal.mw](examples/withdrawal.mw)，只读、不修改业务包，能在真实 Runtime 上查出违规订单。

- 想看**真正的搜索与反例回放**：读 [Rust BFS](../../native/v2/crates/runtime/examples/verification/mod.rs)、[声明模型](../../native/v2/crates/py/src/bin/verify/model.rs) 和[兼容的提现适配器](../../native/v2/crates/runtime/tests/slice/verification/withdrawal.rs)。它直接运行提现包和检查包，不调用教学模型的 `Accept`，也不把手工上报的候选数当作覆盖依据。

两份示例分属不同世界：前者记录搜索进度，后者读取被检查的业务世界。**不能把搜索队列、访问次数或报告写进业务状态**，否则两个本来相同的状态可能永远无法去重。

## 1. 从一个能被推翻的断言开始

[提现样例](meanwhile_withdrawal.md)中，申请 100 元时冻结 100 元。自动打款明确失败后，钱仍然冻结；只有驳回或结清才归零。假设手续费从申请额中扣，实付 99 元，结清时释放的仍是 **100 元**。如果只减了 99 元，流程图里的 `processing → paid` 看起来完全正常，账却错了。

把要求拆成五个订单断言和一个钱包断言。用 [verify.yaml](examples/verification/verify.yaml) 分别绑定 `Withdrawal` 和 `Wallet`，**返回行就是证据**。每行包含 `subject` 和机器可读的 `reason`；工具附加规则 ID、视图、严重度和可回放的路径。同一状态可以记录多条违规。

| 视图 | 违规条件 | 为什么分开查 |
|---|---|---|
| `MissingHold(order)` | 缺少 `FundsHold` | 记录丢失不等于金额为零，即使在终态也要检查 |
| `WrongHold(order)` | 有记录，但余额不等于该状态应冻结的金额 | 期望值来自订单申请额和状态，不复用扣款实现 |
| `PaidWithoutProof(order)` | 已打款却没有 `PaymentProof` | 有内部凭证仍不等于通道实际只付了一次 |
| `ProofBeforePayment(order)` | 非 `paid` 的单上已有 `PaymentProof` | 检查反方向，不能只看已打款单 |
| `InvalidProof(order)` | 已打款且有凭证，但说明为空；或自动结清缺少有效且匹配的当前尝试 | `reason` 区分缺尝试、错单、待处理、明确失败、渠道及金额不符等，`actual` 记录可得的自动尝试额 |
| `WalletTotal(account)` | 钱包冻结额不等于该账户现存冻结记录之和 | 用 `sum` 按 `Withdrawal.account` 过滤；记录本身缺失由 `MissingHold` 单独检查 |

[业务包](examples/withdrawal.mw)已声明 `FundsHold requires Withdrawal`。`WrongHold` 仍显式检查两者存在，避免对非订单求值。`PaymentProof` 只存 `actualChannel` 和 `evidence`，**没有金额**。自动结清比对的是 `PayoutAttempt.amountCents` 与 `Withdrawal.netCents`；不能用申请额代替实付额。人工登记有 `ManualEntry`，失败转人工时仍可能挂着旧的 `CurrentPayout`，不以旧尝试推断线下渠道或金额。检查包无法核实外部流水真实性，也不能证明线下实付额。

例如从检查包摘出的期望值函数：

```mw
fn expectedHold(order: node) -> int {
    return match order:demo.withdrawal::Withdrawal.status {
        "pending" | "processing" | "failed" => order:demo.withdrawal::Withdrawal.amountCents,
        "paid" | "rejected" => 0,
    }
}
```

这里故意不写兜底分支。[编译器](../../native/v2/crates/compiler/src/passes/expr/matching.rs)对封闭枚举做编译期穷尽检查。[CLI 回归](../../native/v2/crates/compiler/tests/mwc_inspect.rs)先检查原包，再只移除 `expectedHold` 的 `failed` 分支，确认 `mwc check` 报 `non-exhaustive match`，无需执行订单。检查只在**完整提交后**执行：`RecordPayoutSuccess` 会先写 `paid`，再由同一事务内的 `on PaymentConfirmed` 结清并写凭证。把两步之间的工作集当作提交状态会产生假反例。

**运行现有示例。** 在仓库根目录，使用已安装配套 `mwc` 和 `meanwhile_v2` 的 Python 环境：

```sh
python3 tools/mw_verify.py --baseline-only
python3 tools/mw_verify.py docs/v2/examples/verification/verify.yaml
python -m pytest -q tests/test_mw_verify.py
mwc check docs/v2/examples/verifier.mw
mwc check docs/v2/examples/withdrawal_checks.mw --dep docs/v2/examples/withdrawal.mw
python -m pytest -q tests/sdk/test_mw_runtime.py -k 'verifier_protocol or withdrawal_checks or withdrawal_example'
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-compiler --test mwc_inspect withdrawal_checks
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-runtime --test slice memory::withdrawal -- --nocapture
```

[SDK 测试](../../tests/sdk/test_mw_runtime.py)用独立的合成夹具动作构造三张单：缺冻结记录的 `pending`、仍冻结全额的 `failed`、仍冻结全额且缺凭证的 `paid`。第一张命中 `MissingHold`，第二张不命中，第三张同时命中 `WrongHold` 和 `PaidWithoutProof`。再给后两张补凭证，分别查出非已付误挂和缺少结清依据。**人为构造的坏状态能测试检查器，却不能证明业务动作能到达它。** 另一个已有回归用例走真实的申请、失败、重试、迟到回执和结清路径。

### 1.1 真实 Runtime 基线：一钱包、一单、一次代付

[Rust BFS](../../native/v2/crates/runtime/examples/verification/mod.rs)由命令行工具和[集成测试](../../native/v2/crates/runtime/tests/slice/withdrawal.rs)共用。每轮编译一套包；候选从独立的空 `MemoryBackend` 初始化并重放父路径，不共享兄弟分支的回执和工作集。按队列顺序检查初态及每个新状态。完整遍历作用域，按声明为订单或钱包绑定参数，逐一执行只读视图。`WalletTotal` 使用 MW 的集合归约；另在 Rust 中独立按全量明细求和（含空集），两者不符时报告未决，不把验证器偏差算作业务反例。

```mw
fn frozenTotal(account: node) -> int {
    return sum order has demo.withdrawal::Withdrawal
        where order:demo.withdrawal::Withdrawal.account == account and order has demo.withdrawal::FundsHold {
            order:demo.withdrawal::FundsHold.remainingCents
        }
}
```

| 有限输入 | 固定取值 |
|---|---|
| 初始世界 | 一个可提 30,000 分、冻结 0 的钱包；一个申请人和审核员，开关开启，手续费从申请额扣 |
| 创建 | 一个订单 ID，尝试申请 `199` 或 `10000` 分；一个尝试 ID、自动渠道 `alipay`。ID 使用后不再发起同 ID 创建 |
| 订单存在时 | 始终尝试驳回、二次确认（轮次 0/1）、线下登记（`wechat`，有号/无号）。不根据业务状态预筛选 |
| 尝试存在时 | 明确失败 9,900 分；成功回执 9,899 或 9,900 分。额外断言差一分的成功回执不能提交，因为回执金额并不持久化到凭证 |

每个候选使用父路径内的新请求 ID。重复业务命令不等于同 ID 的传输重放。本模型不删除实体、不消费投递、不读修订号或代际、不抽随机数、不推进时间；状态用作用域内全部实体引用和组件值逐一精确比较，不按 `status` 合并，不靠指纹剪枝。仅 `GuardRejected` 归为业务拒绝并检查图未变。其他错误、挂起、不完整查询、超出 128 状态保护上限或重放不符都使测试中止，不能算作通过。

**当前实测**：队列耗尽，19 个不同状态（含初态），132 个候选中 21 次提交、111 次守卫拒绝，不含种子初始化和重放开销。五种订单状态均有可达性断言，包含 `paid` 和 `rejected`；若业务守卫误封全部付款路径，不能只靠不变量空结果通过。数量仅适用于上表输入，不是通用性能指标。

[基线](examples/verification/verify.yaml)通过后，另两次运行各装入一个独立的 [MW 故障包](examples/verification/mutations)，故意在 `PaymentConfirmed` 反应中引入错误。BFS 保留完整命令和参数，在全新存储上重放并比较违规行：

| 注入错误（不是原包缺陷） | 最短反例路径 | 证据 |
|---|---|---|
| 结清后本单仍冻结 100 分 | `SubmitWithdrawal → ConfirmOfflinePayment` | `WrongHold`，且 `WalletTotal` 期望 100 分、实为 0 |
| 自动结清后尝试额被改为 9,899 分 | `SubmitWithdrawal → StartPayout → RecordPayoutSuccess` | `InvalidProof`，订单实付应为 9,900 分 |

## 2. 用 MW 逐步演示搜索

[verifier.mw](examples/verifier.mw) 是一份可执行的协议模型，不反射业务蓝图，不自行调用另一个世界。每个空作用域先执行一次 `demo.verifier.Initialize()`，得到 `search` 和 `initial`。下面用节点 ID 代替节点引用，省略包名前缀。

| 动作 | 含义 | `Report(search)` 的关键变化 |
|---|---|---|
| `Initialize()` | 初态也要检查 | `discovered=1, closed=0, queued=1` |
| `Accept(search, initial, 3)` | 初态检查完整且无违规，宿主声明有三个候选 | 还不能关闭队首 |
| `Discover(search, initial, "submitted", "SubmitWithdrawal")` | 第一个候选成功，出现新状态 | `discovered=2, queued=2` |
| `Reject(search, initial)` | 第二个候选被业务守卫拒绝 | `rejected=1` |
| `Revisit(search, initial, initial)` | 第三个候选成功但回到已知状态 | `revisited=1`，不重复入队 |
| `Close(search, initial)` | 三个候选均已处理 | `closed=1, queued=1`，仍是 `running` |

从这里任选**一条**路径继续，各分支在独立工作区演示：

| 后续动作 | 结论 | 证据 |
|---|---|---|
| `Violate(search, submitted, "WrongHold")` | `fail` | `Counterexample(search)` 给出规则和见证状态，`TraceStep(submitted)` 给出 `initial` 和 `SubmitWithdrawal` |
| `Stop(search, "budget")` | `inconclusive` | `Stopped(search)` 记录预算耗尽；不能把未检查的 `submitted` 算作通过 |
| `Accept(search, submitted, 0)`，再 `Close(search, submitted)` | `pass` | 本演示给定的安全性检查全部完成，队列已空 |

这三个分支是**协议测试输入**，不是提现模型的搜索结果。尤其 `candidates=0` 并不是说真实的待审核订单没有后续操作。协议模型能拒绝提前 `Close`、跳过队首或终止后继续推进；它不能证明调用者报告的数量正确、候选不重复、状态等价或规则真的检查过。正式实现必须由原生搜索器自己维护这些事实，不能信任客户端提交的 `Accept`。

## 3. 正式验证器的输入与结论

借鉴 TLA+ 的初态、下一步关系和性质分离，首期只检查**有限模型的状态不变量**，不要求业务团队再写一份迁移表。

| 输入 | 归属 | 提现示例 |
|---|---|---|
| 初态集合 `Init` | 合成夹具 | 一个钱包，可提 30,000 分，冻结 0，运营和商家归属固定 |
| 动作语义 | 锁定的业务蓝图 | `SubmitWithdrawal`、`StartPayout`、回执、驳回、线下登记等真实动作和反应 |
| 可选命令集合 | 验证配置 | 明列入口、角色授权、参数域、ID 池、允许的批次；不能只枚举 `guide` 推荐动作 |
| 环境状态和动作 | 可选模拟包 | 支付受理、实际扣付、回执延迟、重复和乱序分别建模 |
| 性质 | 只读检查包 + 工具侧绑定 | 五个订单视图和一个钱包视图都应为空，且五种状态应各有至少一个见证 |
| 搜索预算 | 工具 | 最大内存、耗时、展开数；与模型自身的有限域分开记录 |

**扩展顺序**：以 §1.1 的完整小图为对照，一次只增加一个维度（有效金额、尝试数、订单数、回执扰动），分别记录候选数与不同状态数。扩展目标可取两个订单 ID、两个尝试 ID、一个申请人与一个审核员，申请金额取 `199, 200, 10000, 10001` 分；回执可引用当前或历史尝试，金额可以正确或差一分。还要固定姓名、理由、凭据、请求 ID 及重发规则等其他输入的有限集合，明确哪些配置动作不对环境开放。不能因为某个守卫今天拒绝某类输入，就提前把它从验证域删掉。

每个状态包括业务图、环境、影响未来的协议事实和必要的历史观察量。一个合法的原子命令批次连同其反应产生一步；通道请求、外部付款和回执是不同步。只枚举原子批次的串行交错，不代表检查了事务内部的数据竞争。首期未建模的屏障、随机结果、时间推进等必须拒绝或报告不完整，不能选一次预演结果当作所有可能性。

```text
对每个初态做规范化、精确去重并入队
队列非空时：
    取出队首，检查当前状态的全部适用规则（包括初态）
    有违规：沿前驱链输出反例；检查不完整：报告未决
    对每一个授权上下文及有限参数域中的候选：
        从同一父状态独立执行，不让兄弟路径共享可变回执或待办
        已定义的业务拒绝：记录原因，不作为成功迁移
        执行异常、预算不足或未支持的行为：不能跳过并继续宣称完备
        成功：更新环境与观察量，得到后继状态
        后继未见过：记录首次到达的前驱和具体命令，入队
队列耗尽且覆盖完整：仅对所列模型和性质报告通过
```

- **PASS**：给定初态、输入域和环境下的可达图已完整检查。不是无界证明，也不表示每个业务终态都可达。报告应列出未触发的规则、空绑定域及从未成功过的入口，防止空模型掩盖问题。
- **FAIL**：有可达的具体违规。保存包版本及摘要、夹具、权限、参数、请求身份、环境选择、前驱链和违规行。单线程、等步长的完整 BFS 可给出步数最短的安全性反例；优化后端不得无条件承诺最短。回放不一致要报告验证器偏差，不能当作业务缺陷。
- **INCONCLUSIVE**：达到探索深度、时间或内存上限，或无法证明枚举、视图、授权范围完整。编译或运行异常另列错误原因，不得归类为守卫拒绝。模型声明只存在两个尝试 ID 与搜索跑到第二次尝试就被截断，是不同的结论。

检查器用隔离的、覆盖完整模型的只读视角，业务命令仍按各自角色执行。查询的 `complete`、分页、作用域与字段可见性须分别确认；正常返回空页不是无违规的充分条件。历史约束如「最多结清一次」要在事务外观察已提交事实，不能靠检查包增加 `guard` 或写反应来阻止错误发生。

## 4. 为什么资源包不必成为热路径瓶颈

```mermaid
flowchart LR
    B[业务包与环境包] --> C[编译一次]
    P[只读检查包] --> C
    C --> R[动作计划]
    C --> V[检查计划与依赖]
    D[有限域与夹具] --> S[Rust 搜索器]
    S --> R --> N[候选后继]
    N --> K[规范化与精确去重]
    K --> Q[新状态入队]
    Q --> V --> S
    V --> T[反例与回放]
```

资源包是规则的**来源**，不要求每步解释源码，也不要求每步经过 HTTP、Python 或序列化完整工作区。Rust 搜索器在进程内编译一次、反复执行，Python 工具只负责配置、进程调度和报告。上面的 `demo.verifier` 用多次事务演示一个搜索步骤，正式实现不逐步执行这个教学包。

| 计算 | 首选执行位置 | 不应做的事 |
|---|---|---|
| `expectedHold`、字段比较、枚举分支 | 现有编译计划和 VM | 为每个业务判断增加 Rust 回调 |
| 纯标量热点 | 确认瓶颈后考虑受控 `native fn` | 每次传入整个图，或由资源包加载动态库 |
| 跨订单按账户求和、存在性判断 | 需要时增加通用批量算子或验证计划 | 逐行跨语言调用，或将 `checkWithdrawal` 写进内核 |
| 派生状态、去重、队列、前驱与回放 | Rust 搜索器 | 用生产分支模拟每个搜索节点，或给每个状态建完整工作区 |

现有 [`std.math`](../../packs/std/math/blueprint.mw) 的 `native fn` 是受控先例：[VM](../../native/v2/crates/vm/src/builtin.rs) 执行已注册的纯函数，当前只允许规定的数学签名。**声明新包不能注册任意 Native 实现。** 如果数据证明有必要增加算子、crate、依赖或接口，先按[冻结契约](v2_frozen_contracts.md)评审类型、确定性、预算、错误语义与兼容性。首期不建议新增 PyO3 入口或领域回调。

### 4.1 先减少重复工作

以 `WrongHold(order)` 为例，它只读取该单的 `Withdrawal.status`、`Withdrawal.amountCents`、`FundsHold.remainingCents` 以及组件是否存在。父状态已全量通过时：

- 仅改变订单 A 的冻结额：单据视图只重查 A 的 `WrongHold`，另重算所属钱包的总额；不能因 `status` 未变而跳过。
- 新建订单 B：绑定域变化，检查 B 的全部适用规则，包括 `MissingHold`。
- `PaymentProof` 或 `FundsHold` 被卸载时，即使没有任何字段写入，依赖 `lacks` 的 `PaidWithoutProof` 或 `MissingHold` 也必须重查。若有 `TransferRecord`，先满足它对 `PaymentProof` 的依赖约束，不能把卸载失败当作缺失性测试。
- 只修改 `PayoutAttempt.pending`：`InvalidProof` 读取当前尝试，需沿 `CurrentPayout.attempt` 找到受影响订单；不能只检查尝试节点本身。
- 扩展到多钱包时，变更 `Withdrawal.account` 必须同时检查旧、新钱包。要计算的是变更前后归属，不只是写入后的引用。

依赖来自编译后的读取和完整提交变更集，覆盖实体增删、组件挂卸、查询索引、跨实体引用、环境与观察量；不能靠字段名文本搜索。依赖不明时全量检查。初态始终全量检查。首版先跑全量基线，再让增量模式与其逐状态对照。

### 4.2 状态等价比指纹速度更重要

[MemoryBackend](../../native/v2/crates/store/src/memory.rs) 的 `clone` 共享同一存储，**不是独立世界**；分支、历史、回执和投递也并非天然适合按搜索节点复制。原型先验证父状态隔离，量出快照、提交、编码和回收成本，再决定是否引入结构共享或有限域紧凑布局。

- 只允许合并对性质和未来迁移都等价的状态。两个同为 `paid` 的订单若一个仍有迟到回执、或累计实际付款次数不同，就可能不等价。
- 指纹只定位候选桶，命中后比较规范化状态；不能仅凭哈希相等剪枝。只有证明不影响未来时才能省略修订、请求回执、授权、时钟或随机上下文。
- 保留真实 Runtime 作为语义基线。紧凑执行、并行、偏序约简、对称约简或 AOT 都是后续选项。先比较小模型的拒绝分类、成功后继、违规行和反例回放，再谈吞吐。不能用更少的验证覆盖换速度。

## 5. 实施顺序与验收

| 阶段 | 交付 | 必须能发现的错误 |
|---|---|---|
| 示例（本文） | 手动搜索协议 + 只读业务检查包 | 提前关闭队首、预算耗尽误报通过、缺失与错误冻结记录混淆 |
| 原生小模型（已测） | 单钱包单订单 BFS、完整比较、全量检查、独立回放 | 资金残留、金额不符、终态不可达 |
| 声明与变异（已测） | `verify.yaml`、逐状态诊断、基线门槛、独立故障包 | 非法配置、空绑定、缺失可达目标、预算未决、非预期规则命中 |
| MW 声明模型（已测） | `domain`、`explore`、`invariant`、`cover`，跨包转账、回合战斗和提现 | 初态违规、参数类型不符、未覆盖、资金多扣、故障包诊断 |
| 热点优化（提案） | 依赖驱动检查、快照共享，按基准决定批量算子 | 组件增删、旧归属遗漏、指纹碰撞、优化前后结论不同 |
| 时序扩展（提案） | 终态谓词、死锁、可达性、时序性质和公平性 | 非终态无后继、不断重试但永不结清、环境永久不回执 |

**性能实验**：锁定相同源码摘要、初态、授权、参数域、环境和机器，分别测一个钱包一单、同钱包两单、不同钱包各一单。先固定单线程 release 模式，分开记录编译冷启动、候选数与拒绝数、成功迁移数、不同状态数、规则求值次数、执行/去重/检查耗时、峰值内存和每状态摊销字节。逐项打开优化，对照同一完整模型的结果。未完成探索的运行不能与完整运行只按总时间比较。当前示例没有给出吞吐指标。

**后续对照测试**：以全量版为基准，分别注入组件卸载、跨钱包换归属和所有状态落在同一指纹桶的情况；要求完整状态集合和违规证据一致。尚未启用增量或指纹后端，不能把这些验收条件算作已通过的测试。

**退款协议接入门槛（未接入）**：先固定不涉及时间推进的申请、通道确认、中转、凭证关联与重复/迟到回执子集。引入退避后，列出 `due_at_sec`、`query_after_sec` 等所有守卫变化点，覆盖刚到期和到期前的动作，保留同一时刻的交错。只有证明跳过区间不会改变可观察行为才能跳钟；时钟回拨要显式建模或排除。不能拿带 `limit 32` 或 `limit 128` 的业务列表当全量绑定域，即使查询自身已完成也要确认声明的上限没有漏项。验收应把唯一坏单放在上限之外。

**时序边界**：`processing → failed → processing` 可以无限重复，即使每一步的资金都正确。要验证最终完成，需要明确审核与通道的公平性、失败是否允许无限发生、如何处理终态停留，再分析带性质监视器的状态图及循环。届时必须保存指向已知状态的边或等价信息，只有首次前驱树不够。现阶段的 `pass` 不包含这些结论，更不能据内部凭证证明外部支付系统没有重复付款。
