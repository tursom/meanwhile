# 用 MW 描述执行它的运行时

[runtime.mw](runtime.mw) 用顶层 `node`、`edge` 语句创建 10 个架构单元和 23 条关系。**只想看架构，读到 `action Probe` 之前即可。** 编译器按顺序把顶层语句合并到 `demo.runtime.Initialize`。加载蓝图不会写数据；在空作用域执行一次该动作，就能用 `Catalog`、`Dependencies` 和 `Consumers` 查图。`Probe` 是独立的可见性实验。

## 读图：谁可以提交？

从 `tx` 节点和它指向 `store` 的边开始：

```mw
node tx {
    Unit { name: "TransactionPipeline", layer: "execution", role: "Run commands and reactions atomically" }
    Executor { writable: true }
}

edge receipt from tx to store { Uses { operation: "get_receipt" } }
edge commit from tx to store {
    Uses { operation: "commit" }
    Publishes {}
}
```

`Unit` 说明这个单元是谁、在哪一层；`Executor` 说明它能否写入。同一对节点有多条边，只有 `commit` 这条边带 `Publishes`。查询回执和发布修订是两种不同的能力。边的排列不是调用顺序。

| 想知道什么 | 查询（节点 ID 代表节点引用） | 结果 |
| --- | --- | --- |
| 读写两条路径共用哪个求值器？ | `Consumers(vm, "evaluate")` | `QueryEngine` 和 `TransactionPipeline` 都用 `ScalarVm` |
| 授权视图读哪些数据？ | `Dependencies(view)` | `Snapshot`、`WorkingSetOverlay` |
| 谁向存储提交？ | `Consumers(store, "commit")` | `TransactionPipeline` |

示例视图最多扫描 32 个单元。扩展模型时检查结果的 `complete`：为 `false` 时，空结果不能证明不存在该关系。图只描述普通 `apply`、`query`、`resume`，不涵盖图编辑、管理或迁移等其他入口，也不是从 Rust 自动采集的调用轨迹。

## 做实验：为什么已经创建了 10 个节点，独立查询却一个也看不到？

在空工作区的**同一个命令批次**中，先执行 `Initialize()`，再执行 `Probe(writer: tx, store: store)`。第二条命令的参数是刚创建的节点引用。分两次提交就无法观察到这个中间状态。

`Probe` 检查同一条边同时满足 `Uses.operation == "commit"` 和 `Publishes`，把结果放进 `before_commit` 屏障，然后挂起。这时宿主可以另发一次 `Catalog()` 查询：

| 观察者 | 工作集 | 已提交快照 | 结果 |
| --- | --- | --- | --- |
| 同批次内的 `Probe` | `Initialize` 刚建好的图 | R0，空 | `visibleInTx = true` |
| 独立的 `Catalog` | 自己的空工作集 | R0，空 | 空列表 |
| 正式提交后的 `Catalog` | 自己的空工作集 | R1，已建图 | 10 个单元 |

两边都通过 `RedactingView` 按权限读图。即使拥有相同的读取权限，独立查询也拿不到写事务的工作集。

在仓库根目录、已安装配套 `mwc` 和原生扩展的 Python 环境中运行：

```sh
mwc check docs/v2/examples/runtime.mw
python -m pytest -q tests/sdk/test_mw_runtime.py -k runtime_architecture
```

[内存测试](../../../tests/sdk/test_mw_runtime.py)还验证了这三个分支：预演答复屏障后仍停留在 R0；两个写请求同时挂起在 R0，一个提交后另一个续算得到 `VersionConflict`；原样重发成功请求则命中回执，不会再进入屏障。

## 对照 Rust 实现

| 关系 | 实际实现 |
| --- | --- |
| `py` → `engine` | [PyO3 入口](../../../native/v2/crates/py/src/lib.rs)按修订选择锁定的程序。 |
| `tx` → `working` | [TransactionPipeline::apply / run](../../../native/v2/crates/runtime/src/pipeline.rs)检查权限和动作计划，正式写先查回执，未命中才按预期修订执行命令。 |
| `query` → `view` | [Cursor::run](../../../native/v2/crates/runtime/src/query.rs)用自己的空工作集构造视图。 |
| `vm` → `view` | [Frame::any_outgoing](../../../native/v2/crates/runtime/src/eval.rs)通过[授权视图](../../../native/v2/crates/runtime/src/view.rs)检查出边。 |
| `tx` → `engine` → `tx` | [RuntimeEngine::suspend / take](../../../native/v2/crates/runtime/src/lib.rs)在进程内保存执行现场。写续算要求分支头没变；查询续算则重新打开原修订。 |
| `tx` → `store` | [TransactionPipeline::finish](../../../native/v2/crates/runtime/src/pipeline/changes.rs)在预演时只校验变更，正式写才调用 `store.commit`。 |
