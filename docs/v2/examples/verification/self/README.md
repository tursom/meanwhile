# MW 的自描述与自验证

在仓库根目录用 Python 3.13+ 和 Rust 工具链运行：

```sh
python3 tools/mw_self_check.py
```

[检查入口](../../../../../tools/mw_self_check.py) 用锁定的 Cargo 工作区构建 `mwc` 和 `mwc-verify`，不使用系统旧版，不读取部署数据。全部符合预期时退出 0 并输出 JSON。**汇总的 `PASS` 表示检查符合预期，包含故意触发的 `FAIL` 和 `INCONCLUSIVE`。** [回归测试](../../../../../tests/test_mw_self_check.py) 随仓库 pytest 运行。

## 1. 结构：模型写的是不是这个仓库？

[architecture.mw](architecture.mw) 用 `Crate`、`Tool` 和 `DependsOn` 声明工作区。检查入口从 `mwc export` 取得初始化声明，对照 `cargo metadata --locked --no-deps`：当前 10 个成员、24 条成员间普通路径依赖、`mwc` 和 `mwc-verify` 两个二进制目标的归属。增加、删除、重复或接错依赖都应该被发现，不能只靠“图无环”通过。这里只比较清单声明，不含第三方、开发或构建依赖，也不是链接器追踪。

`Architecture` 在初态检查依赖方向（每条边排名严格下降，因此不可能成环）和独立编译器边界。然后探索 `demo.runtime::Initialize`，加载 [runtime.mw](../../runtime.mw) 中的运行时单元与调用关系，检查授权读取、查询隔离和提交权限。若给查询执行器增加指向存储的发布边，`PublicationBoundary` 必须在初始化后失败。调用图是手写规格，不能将其当作 Rust 函数的实际调用记录。

## 2. 行为：检查搜索器的协议

[search.mw](search.mw) 导入 [verifier.mw](../../verifier.mw)，直接探索其初始化和七种协议动作，不复制队列初始数据。内层协议最多两个状态，每个状态声明 0、1 或 2 个候选；停止原因固定为 `budget`。外层 `mwc verify` 检查队列大小、序号、展开顺序、关闭条件、前驱深度与结论证据。还要求存在正常通过、初态违规、后继违规、预算中断以及拒绝和重访均发生的见证。

当前外层遍历 **95 个不同协议状态**（含初始化前空图），115 次提交、1,346 次拒绝。外层 `PASS` 并不意味着内层不能 `fail`；恰恰相反，必须覆盖正确报告反例的分支。临时移除 `Close` 的剩余候选检查后，必须独立回放 `Initialize → Accept(candidates=1) → Close`，命中 `NoEarlyClose`。两份故障都只在临时目录运行，不修改仓库源码。

两份模型也可以单独运行（默认 Cargo 目标目录）：

```sh
cargo build --locked --manifest-path native/v2/Cargo.toml --bin mwc --bin mwc-verify
M=native/v2/target/debug/mwc
E=docs/v2/examples
"$M" verify "$E/verification/self/architecture.mw" --dep "$E/runtime.mw"
"$M" verify "$E/verification/self/search.mw" --dep "$E/verifier.mw"
```

## 3. 实现：如果验证器总是回答通过呢？

协议模型依赖调用者上报候选数，不证明 Rust 正确枚举了候选。为此另用 [graph.mw](graph.mw) 表达游标沿有向边移动。脚本为全部 `2^9 = 512` 张三节点有向图（含自环）生成验证声明，初始位置为 0。独立参考算法 Floyd–Warshall 只用邻接关系计算距离，不复用 MW 的队列、状态键或路径。空图使用一个必拒绝的候选，避免把空绑定当覆盖。

| 状态预算 | 每张图的性质 | 预期结果 |
|---|---|---|
| 3 | 无禁点、分别禁止节点 0、1、2 | 896 个 PASS、1,152 个 FAIL |
| 1 | 无禁点 | 128 个 PASS、384 个预算未决 |

逐例核对完整搜索的状态数、提交数、候选总数，或反例的具体边、终点、最短长度和回放标记，以及预算未决原因。只比较汇总数字不足以发现两个结论恰好颠倒的错误。

## 4. 编译器：哪些程序应该通过？

`compiler_cases` 调用真实 `mwc check -`。对有三个成员的枚举，枚举全部 8 种成员子集，分别组合开放或封闭枚举、有无 `_`，共 32 个程序。封闭枚举可列全成员，开放枚举必须保留兜底；没有任何分支时应报告空 `match`。另有 6 个反例，检查重复模式、不同枚举的同名成员、非布尔守卫、函数参数类型、未声明字段和未知函数。合计 17 个接受、21 个拒绝。拒绝时同时核对退出码与对应诊断，不把无关编译错误算作命中。

## 5. 标量 VM 与事务：计算是否正确，拒绝后是否留下改动？

[scalar.mw](scalar.mw) 可以独立运行：

```sh
native/v2/target/debug/mwc verify docs/v2/examples/verification/self/scalar.mw
```

`ScalarVM` 在商、余数、复合算式三个操作间切换。`Select` 先写 `Machine.op`，同一事务中的反应读取新值，再根据 `accept` 接受或拒绝。`RejectedWrite` 单独探索两次会改变初值的拒绝操作。只看总数不够：把接受条件写反，仍然会有 9 次提交和 9 次拒绝，但被拒绝的写入会错误发布。此处只检查合成世界的可观察图，不验证持久化后端或并发。

直接运行使用文件里的 3 个手写样本。完整自检在内存中再添加 `[-7, -3, -2, -1, 0, 1, 2, 3, 7]` 的全部 81 个有序输入对。Python 用绝对值和符号计算向零截断的商，以 `x - quotient * y` 算余数，用代数展开式核对运算优先级。三个状态合计 252 次算术对照、504 次 `and` / `or` 短路检查。分母为零时返回 0 是该模型在 `match` 中选择的分支，**不是** MW 把除零定义成 0。

`scalar_vm` 还核对以下负例：去掉算式括号和反转接受条件分别触发可回放的 `Arithmetic`、`Unpublished` 反例；强制执行整数除零、取余零或溢出的分支时，必须得到带对应错误原因的 `INCONCLUSIVE`，不能记为守卫拒绝或普通性质失败。

## 6. 事务生命周期：挂起的写入何时可以发布？

[lifecycle.mw](lifecycle.mw) 同时提供规格和探针。`Publication` 用两个单次请求（增量 2 和 5）、一个初值为 0 的计数器和两种预演标记，描述 `Begin → Resolve → Repeat`。`Begin` 固定基线修订和暂存值；`Resolve` 先检查冲突，再区分预演和正式发布；`Repeat` 只能读取已有回执，不得再次加值。这里的 `Head.version` 只表示模拟的分支修订，不是执行模型动作所产生的外层修订。

模型检查遍历 60 个状态，108 次提交、372 次拒绝。七条不变量检查已发布值、版本数、回执归属与版本、同基线至多一笔成功等。五个覆盖目标包括同时挂起、正式写冲突、过期预演、成功预演和新的写入之后重放旧回执。自检还在内存中分别去掉发布条件的预演限制与版本限制，要求回放两步 `NoPreviewReceipt` 和四步 `NoConflictReceipt` 反例。

**模型不会替代真实的屏障和 Store 操作。** [原生对照测试](../../../../../native/v2/crates/runtime/tests/slice/lifecycle.rs) 在另一份独立世界执行 `Add`，写入计数器并暂存一次投递，然后用真实 `barrier` 挂起。以下四项在 Memory、SQLite 和 BlobDB 各运行一次，磁盘后端使用临时目录：

| 检查 | 期待的可观察行为 |
|---|---|
| `schedules` | 保持每个请求先挂起后恢复，交错共 6 种，乘以 4 种预演组合，每个后端 24 轮。逐步对照 MW 规格与实际分支头、查询值、屏障输入、收件箱、发件箱和回执。每个后端 48 次恢复中 20 次正式提交、20 次预演、8 次版本冲突。原样重放必须返回原修订、视图版本、答复和投递，不得重复发布。 |
| `concurrent_resume` | 两个线程从同一基线同时尝试恢复。任一方都可胜出，但必须恰好一次发布、一次版本冲突、一个通知。此项是实际竞争测试，不穷举线程调度。 |
| `continuation_identity_and_retry` | 错误身份或错误答复不能推进事务，正确答复仍可重试；授权代次变化使票据失效。预演不占用正式请求 ID，复用 ID 更改参数引发幂等冲突，无权限不能读取成功回执。 |
| `history_and_forks` | 从旧修订分叉，检查固定快照、分支历史隔离、过期撤销拒绝、连续撤销及重开后的读数和回执。撤销发布**新修订**，不抹去原修订。原请求重放不等于重做；当前没有 `Redo`，再次执行使用新请求。 |

可分别复现（先构建上文两个命令行工具）：

```sh
native/v2/target/debug/mwc verify docs/v2/examples/verification/self/lifecycle.mw
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-runtime --test slice -- ::lifecycle::
```

## 7. 权限隔离：不可读的行能否改变公开结果？

[visibility.mw](visibility.mw) 用自组合把两个副本放进一个模型，表达一条跨世界性质：当公开排名均为 `[2, 4, 6]` 时，任意一侧增减一条私有记录，未授权读者看到的总和与前两名都必须一致。私有排名取 `1、3、7`，分别能影响首位、第二位或只影响总和。每侧有 2 种存在标记和 3 种排名，外层 BFS 检查全部 **36 个组合、432 次操作**。公开数据保持固定，不声称覆盖任意规模的关系性质。

`SameTotal` 和 `SamePage` 判断未授权观察是否相同；四个 `cover` 要求授权后确实能看到差异，避免“所有查询都返回同样的空结果”通过。自检分别让总和误计私有行、第二名误取私有排名 3，两次都应通过一步 `Vary` 回放反例。若连授权读者都看不到差异，搜索穷尽也要报告覆盖不足，不能判为通过。

**规格里的 `granted` 不是实际授权。** [原生对照](../../../../../native/v2/crates/runtime/tests/slice/visibility.rs) 在不同存储实例中建立基线和扰动世界，直接向真实 Runtime 传入不同的 `ScopeGrant`。查询探针本身不写任何授权过滤条件。每项都覆盖 Memory、SQLite 和 BlobDB，磁盘上的扰动世界会重开。

| 检查 | 观察项 |
|---|---|
| `unreadable_scope` | 对另一作用域无授权或只有写权限时，统计、排序、首尾页、错误和 `view_version` 应与没有该行时相同。增加读权限后，用独立世界的 `Expected` 视图核对实际总和和前两名。 |
| `tagged_nodes_and_edges` | 同作用域内，若源、目标或边本身任一项的团队标签不符，则边不能参与正反向遍历或聚合；直接引用不可见节点或边，与缺失引用返回相同的错误代码、消息及位置。 |
| `hidden_components_and_index_fields` | 隐藏组件后 `has` 为假，遮蔽字段不能直接读取。索引的排序键或筛选条件依赖该字段时，整段受限结果应为空。完整授权读者仍应看到真实字段和索引变化。 |
| `restricted_write_is_atomic` | 只读、字段遮蔽或第二次写入被组件权限拒绝时，不发布数据、索引、回执或发件箱变化。授权后原请求 ID 仍能正常提交。 |

前三项还比较 `max_scans=0..6` 下的结果行、顺序、`complete`、`degraded` 和错误。总数与求和各扫描三行，5 次预算应不足，6 次应完成。这里检查的是**可观察的扫描预算边界**，不涵盖执行时间、全部计量项或底层 I/O。

**版本边界：** 全局 `revision` 随任意提交推进。当前 `view_version` 取决于具备读权限的作用域根；不可读作用域的变化不能改变它，但同一可读作用域内的标签过滤或字段遮蔽不保证版本不变。后两种比较不把 `view_version` 计入非干扰结论。

```sh
native/v2/target/debug/mwc verify docs/v2/examples/verification/self/visibility.mw
cargo test --locked --manifest-path native/v2/Cargo.toml -p meanwhile-runtime --test slice -- ::visibility::
```

以上是有限模型检查、实现差分测试与定向回归，并不证明任意规模的 BFS、编译器、VM、存储、并发调度或时序性质无误。通用 `mwc verify` 仍不直接枚举宿主屏障、分支管理操作或授权令牌。
