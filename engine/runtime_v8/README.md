# v8 运行指南

v8 是显式启用的 Python 运行时。`Runtime` 仅执行内存 Level 0，`PersistentRuntime` 在同一计划上支持 SQLite、挂起和回复，`NativeTimeline` 组合原生回合与 v8 根。现有 `client/story`、服务端和旧档不会自动启用这些适配器。不要用旧客户端写入已由配对适配器管理的数据库。

## 复跑验收

在仓库根目录使用引擎 Python 3.14 环境。测试使用临时库、固定语义答复和本地提供者，不需要模型密钥，不读写游戏档。

```bash
engine/.venv/bin/python -B -m unittest discover -s engine/tests/compiler_v8 -t engine -v
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler_v8.test_cognition tests.compiler_v8.test_domain_timeline
```

| 场景 | 作者源 | 可执行验证 |
|---|---|---|
| 红石七号与三年后重逢 | [故事](../../content_v8/redstone.yaml)、[人类包](../../content_v8/human.yaml)、[命题证据](../../content_v8/human.rules.json) | [完整认知](../tests/compiler_v8/test_cognition.py)、[关库重开与分支](../tests/compiler_v8/test_domain_timeline.py) |
| 存储压力和插值 | [机器包](../../content_v8/machine.yaml) | [无损恢复](../tests/compiler_v8/test_runtime_transforms.py)、[100 人调度](../tests/compiler_v8/test_execution.py) |
| 部门报告 | [情报包](../../content_v8/organization.yaml) | [过滤与积分](../tests/compiler_v8/test_runtime.py)、[20 轮离线重放](../tests/compiler_v8/test_persistent.py) |

## 装配与权限

1. 受信宿主读取故事及对应包的 UTF-8 文件内容，将实际可用的宿主等级、实例代次、挂载和双端批准传入 `compiler_v8.checker.Bindings`。调用 `compiler_v8.lowering.prepare(assembly, packages, bindings=...)`。`candidate.report` 含源码到局部槽位映射、参数来源、替代路径和预算。映射与制品一起管理，不发给模型。
2. 独立核对依赖、作用域、授权、契约和预算，使用 `compiler_v8.verify(candidate.ir, trust_context)` 获得计划。测试夹具的 `approve` 仅模拟外部审批，不能用于服务端自动批准任意输入。锁文件、授权与程序变化必须重新装配。
3. [Authority](capabilities.py) 管理挂载、委托、撤权和代次；先 `mount`，分别 `grant` 源投影、目标入口和所需读写能力，再 `bind` 实际持有者得到可调用的 `session`。`session.pipeline()` 在整棵请求树中共用预算，临时投递票据只可消费一次。普通宿主也可直接提供返回 `Access` 的实时回调。动态批准与租约不能从历史快照重新授权。
4. [图计划](../compiler_v8/graph_plans.py) 只接收受信宿主绑定的静态声明和策略。`program` 命令按名字引用；禁止把玩家输入、模型自由文本或回复中的字典直接作为图操作。`recall` 只读，使用[有效关系视图](graph.py)和[有界传播](propagation.py)。私有续算状态不对角色开放；截断结果不能用于结算。

## 独立持久化

```python
from runtime_v8.persistent import PersistentRuntime
from runtime_v8.store import TimelineStore

store = TimelineStore(db)  # 调用方持有的 SQLite 连接
rt = PersistentRuntime.create(checked, session, store, initial=seed, contracts=policies)
trial = rt.preview(commands)
receipt = rt.commit(commands, expected_revision=trial['revision'], host=host)
historical = rt.view(scope_id, head=receipt['head'])
```

重开时改用 `PersistentRuntime.open(checked, session, store, branch, contracts=policies)`。`head` 是不可变提交标识，`revision` 只用于乐观提交。`fork` 和 `rewind` 共享历史对象但不恢复旧投递凭据。`store.load`、`history` 和 `meta` 是受信管理入口，不是角色视图。每个连接串行使用；并发写者使用独立连接。输入、单个作用域与执行根受原型规范 JSON 上限约束，超限拒绝，不能清掉幂等历史换取成功。

[MindTimeline](../domains_v8/timeline.py) 接收绑定后的 `rt`、报告、角色名和感官增益。`commit(action, expected_revision=...)` 的 `action` 是受信领域代码，操作一次性 [Mind](../domains_v8/mind.py) 副本。挂载后普通标量指令不能绕过领域适配器写该域；`view()` 只返回主观投影。`Mind` 的测试直接提供固定提案；接生产模型时只允许交付经隔离、证据核验的提案，不能直接执行模型文本。

## 语义任务

`host.Contract` 描述执行等级与模型输出指令。`tasks.Contract` 按编译报告中的本地契约槽位绑定版本化引用、可信归约器和可选的最小投影函数。两者的引用须一致。`Host.handshake()` 基于部署方可核实的证明；`LocalProvider` 仅用于测试。`ChatProvider` 支持受信 HTTPS 推理端点；独立请求和禁止工具不构成对远端文件系统、网络、缓存或日志的隔离证明。不具备能力时拒绝对应等级。

| 场景 | 调用与结果 |
|---|---|
| 查询或预演 | 无派发、无模型、无持久写入。`pending` 仅提示需要判断 |
| 本轮选择或正文依赖判断 | 在数据库事务外 `prepare(..., host=host)`，得到绑定基线的发布回调。L1 捎带先清理上下文，正式发布后才取 `narrative_blocks`；L2 不带主对话。直接 `commit` 合并两步 |
| 允许捕获先发布 | `commit(..., defer=True)` 是宿主对当前叙事无依赖的显式声明。后续正式操作检查屏障；当前对动态写操作保守锁定相关作用域，无关作用域可继续 |
| 后台执行 | 受信调度器按窗口 `dispatch()`、`host.infer_batch()`、`reply(token, proposal)`，或在非配对库用 `drain(host)` 处理一批。一个分支使用一个活跃投递协调器；超时重投换令牌和局部别名。失败达到上限进入 `fault`，撤权进入复核。未解决前不能强行通行 |
| 读取历史 | 直接读取已提交的内容根和执行记录，不调用模型。`subject_view` 删除审计来源和内部证据；审核记录和任务输入不能重新给角色使用 |

## 同步波次与宿主观测

同步 `prepare(..., host=host)` 按作用域内的读写冲突分波。独立 L2 任务共用 `Host.infer_batch`，按逻辑任务键归约；跨波保留因果顺序，整轮一次发布。L1、未知范围的相关命令和窗口上限会结束当前波次。没有批量接口的宿主仍可使用 `infer` 串行求值。

同一分支的旧待办仅在本批命令触及其作用域、任务为可领取的 L2 且已传宿主时自动尝试归约。无宿主、已发租约、待复核、故障或 L1 待办仍抛 `BarrierPending`（兼容 `Blocked`）。宿主应先完成或处理旧待办，再从新版本重试；不可循环重投。预演不代办，模型失败不能作为否定判断。同步准备失败丢弃工作图；持久重试与故障登记仍走后台 `reply` 路径。

```python
from runtime.telemetry import RuntimeTelemetryStore
from runtime.explain import explain_turn, explain_subject

stats = RuntimeTelemetryStore(max_turns=200)
rt = PersistentRuntime.open(checked, session, store, contracts=policies, telemetry=stats)
receipt = rt.commit(commands, expected_revision=rt.revision, host=host)
timing = explain_turn(stats, receipt['revision'])
history = explain_subject(stats, scope_id, output_slot)
summary = stats.summary()
```

每个获准的宿主会话和分支单独使用一个 `stats`，不交给角色或模型。自动采集限独立 v8 成功提交；外层事务尚未提交时跳过。`sync_blocked_ms` 按波次计墙钟，不累加并行 Worker 时间。`isolated_calls_per_commit` 只计同步调用，不含后台 `drain`。轨迹记录已归约的规则、槽位和来源标签，不是完整的信念证明。`rewind` 清空本实例的轨迹；外部切换分支或授权时换新实例。

`stats.shadow.compare(actual_bytes, reference_bytes)` 仅比较宿主提供的规范 JSON，结果赋给手动采样的 `turn.shadow`。`stats.cost_estimator` 按读机会记录失效，建议不参与正式执行。缺少端到端基线、见证计数或图规模采样时，相应指标为空；不要从 v8 局部耗时推断玩家等待。离线用例见[观测](../tests/compiler_v8/test_observability.py)和[波次](../tests/compiler_v8/test_waves.py)。

## 原生回合配对

在已执行 `timeline.schema(db)` 的**新临时库**上构建 `NativeTimeline(db)`。`start(native_state, create)` 在同一事务创建原生初始节点、v8 根和锚点；`create(store, branch)` 必须使用传入的 `store`。此后的推进、分叉、撤销必须走同一适配器。

```python
position = bridge.position(branch)
rt = PersistentRuntime.open(checked, session, bridge.store, branch, contracts=policies)
publish = rt.prepare(commands, expected_revision=position.revision, host=host)
position = bridge.play(native_turn, publish, expected=position)
```

`bridge.play` 在写事务里复核两条基线。后台任务在锁外派发和推理，用 `bridge.settle(rt, token, proposal, expected=position)` 结算；发生归约或登记失败时，追加配对管理节点，不推进游戏时间。仅确认重复消息不追加节点。`fork`、`rewind`、`replay` 同时定位原生节点和 v8 根。配对表不属于原生导出协议，不能用原生复制或裸迁移工具假定私有根也被带走。真实存档迁移与线上宿主隔离验收是单独的部署操作。
