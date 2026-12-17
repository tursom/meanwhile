# v8 运行指南

CLI、服务端和 Studio 的世界结算统一走 [turn.execute](turn.py)，普通回合和独立演化分别执行受信算子序列。每个存档使用[单一时间线](../TIMELINE.md)。`blocks.View` 从同一节点读取世界窗口和 `game` 管理的主体经历，不依赖全局事件反查。旧库先[离线迁移](../TIMELINE.md#离线迁移)。

高级图程序及隔离任务仍要求宿主显式装配。`Runtime` 在内存执行 Level 0，独立的 `PersistentRuntime` 使用 [ProgramStore](program_store.py)。正式故事由 `Story` 和部署方绑定共同发布，[TimelineStore](store.py) 只读检视绑定回合。普通故事不会自行获得隔离推理能力；`engine/domains/scopes` 下的声明不是可直接开局的故事包。

## 复跑验收

在仓库根目录使用引擎 Python 3.14 环境和已构建的 `meanwhile_native` 扩展。`-t engine` 保留测试包的相对导入。测试使用临时库、固定语义答复和本地提供者，不需要模型密钥，不读写游戏档。

```bash
PYTHONPATH=native/target/debug:engine engine/.venv/bin/python -B -m unittest discover -s engine/tests/compiler -t engine
PYTHONPATH=native/target/debug:engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_persistent tests.compiler.test_domain_timeline
```

| 场景 | 作者源 | 可执行验证 |
|---|---|---|
| 红石七号与三年后重逢 | [故事](../domains/scopes/redstone.yaml)、[人类包](../domains/scopes/human.yaml)、[命题证据](../domains/scopes/human.rules.json) | [完整认知](../tests/compiler/test_cognition.py)、[关库重开与分支](../tests/compiler/test_domain_timeline.py) |
| 存储压力和插值 | [机器包](../domains/scopes/machine.yaml) | [无损恢复](../tests/compiler/test_runtime_transforms.py)、[100 人调度](../tests/compiler/test_execution.py) |
| 部门报告 | [情报包](../domains/scopes/organization.yaml) | [过滤与积分](../tests/compiler/test_runtime.py)、[20 轮离线重放](../tests/compiler/test_persistent.py) |
| 入选帧确定性追加 | [规则契约](../V8_DRAFT.md#入选帧的确定性追加)、[测试包](../tests/compiler/fixtures/pulse.yaml) 的 `automatic` 预设 | [权限、竞争与预算](../tests/compiler/test_frame_journal.py)、[原生回执与同根发布](../tests/compiler/test_graph_expressiveness.py) |
| 入选值驱动跃迁 | [标量绑定](../V8_DRAFT.md#入选帧的标量绑定)、同一测试包的 `tracked` 预设 | [同步赋值、顺序、屏障与回滚](../tests/compiler/test_frame_binding.py) |
| 原话与模糊人声 | [有界文本投影](../V8_DRAFT.md#有界文本投影)、[发言测试包](../tests/compiler/fixtures/speech.yaml) | [精度、授权收窄、竞争与持久化](../tests/compiler/test_frame_text.py) |

## 装配与权限

1. 受信宿主读取故事及对应包的 UTF-8 文件内容，将实际可用的宿主等级、实例代次、挂载和双端批准传入 `compiler.checker.Bindings`。调用 `compiler.lowering.prepare(assembly, packages, bindings=...)`。`candidate.report` 含源码到局部槽位映射、参数来源、替代路径和预算。映射与制品一起管理，不发给模型。
2. 独立核对依赖、作用域、授权、契约和预算，使用 `compiler.verify(candidate.ir, trust_context)` 获得计划。测试夹具的 `approve` 仅模拟外部审批，不能用于服务端自动批准任意输入。锁文件、授权与程序变化必须重新装配。
3. [Authority](capabilities.py) 管理挂载、委托、撤权和代次；先 `mount`，分别 `grant` 源投影、目标入口和所需读写能力，再 `bind` 实际持有者得到可调用的 `session`。`session.pipeline()` 在整棵请求树中共用预算，临时投递票据只可消费一次。普通宿主也可直接提供返回 `Access` 的实时回调。动态批准与租约不能从历史快照重新授权。
4. [图计划](../compiler/graph_plans.py) 只接收受信宿主绑定的静态声明和策略。`program` 命令按名字引用；禁止把玩家输入、模型自由文本或回复中的字典直接作为图操作。`recall` 只读，使用[有效关系视图](graph.py)和[有界传播](propagation.py)。私有续算状态不对角色开放；截断结果不能用于结算。

## 独立图程序持久化

`ProgramStore()` 使用关闭即清理的临时文件。要持久化，使用独立的新路径；它不是故事档，不带故事标记。原生 `World` 管理节点、分支、事务和私有数据，Python 不直接访问存储表。不要把故事路径传给 `ProgramStore`。

```python
from contextlib import closing
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore

with closing(ProgramStore(program_path, create=True)) as store:
    rt = PersistentRuntime.create(checked, session, store, initial=seed, contracts=policies)
    trial = rt.preview(commands)
    receipt = rt.commit(commands, expected_revision=trial['revision'], host=host)

with closing(ProgramStore(program_path, create=False)) as store:
    rt = PersistentRuntime.open(checked, session, store, 'main', contracts=policies)
    historical = rt.view(scope_id, head=receipt['head'])
```

`head` 是不可变节点标识，`revision` 用于乐观提交。`fork` 和 `rewind` 共享历史对象但不恢复旧投递凭据。跨多步撤销在一个原生事务内逐步回退，后续提交使用返回的新版本。`store.export(branch, destination)` 只复制该线历史到全新的 `ProgramStore`，不继承投递身份。`store.load`、`history` 和 `meta` 是受信管理入口，不是角色视图。每个实例串行使用；并发写者使用独立实例。输入、单个作用域与执行根受规范 JSON 上限约束，超限拒绝。

[MindTimeline](../domains/timeline.py) 接收绑定后的 `rt`、报告、角色名和感官增益。`commit(action, expected_revision=...)` 的 `action` 是受信领域代码，操作一次性 [Mind](../domains/mind.py) 副本。挂载后普通标量指令不能绕过领域适配器写该域；`view()` 只返回主观投影。`Mind` 的测试直接提供固定提案；接生产模型时只允许交付经隔离、证据核验的提案，不能直接执行模型文本。

## 语义任务

`host.Contract` 描述执行等级与模型输出指令。`tasks.Contract` 按编译报告中的本地契约槽位绑定版本化引用、可信归约器和可选的最小投影函数。两者的引用须一致。`Host.handshake()` 基于部署方可核实的证明；`LocalProvider` 仅用于测试。`ChatProvider` 支持受信 HTTPS 推理端点；独立请求和禁止工具不构成对远端文件系统、网络、缓存或日志的隔离证明。不具备能力时拒绝对应等级。

| 场景 | 调用与结果 |
|---|---|
| 查询或预演 | 无派发、无模型、无持久写入。`pending` 仅提示需要判断 |
| 本轮选择或正文依赖判断 | 在数据库事务外 `prepare(..., host=host)`，得到绑定基线的发布回调。L1 捎带先清理上下文，正式发布后才取 `narrative_blocks`；L2 不带主对话。直接 `commit` 合并两步 |
| 允许捕获先发布 | `commit(..., defer=True)` 是宿主对当前叙事无依赖的显式声明。后续正式操作检查屏障；当前对动态写操作保守锁定相关作用域，无关作用域可继续 |
| 后台执行 | 受信调度器按窗口 `dispatch()`、`host.infer_batch()`、`reply(token, proposal)`，或用 `drain(host)` 处理一批。一个分支使用一个活跃投递协调器；超时重投换令牌和局部别名。失败达到上限进入 `fault`，撤权进入复核。未解决前不能强行通行 |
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

`stats.shadow.compare(actual_bytes, reference_bytes)` 仅比较宿主提供的规范 JSON，结果赋给手动采样的 `turn.shadow`。`stats.cost_estimator` 按读机会记录失效，建议不参与正式执行。缺少端到端基线、见证计数或图规模采样时，相应指标为空；不要从 v8 局部耗时推断玩家等待。离线用例见[观测](../tests/compiler/test_observability.py)和[波次](../tests/compiler/test_waves.py)。

## 与世界一起发布

正式绑定由受信宿主在开局前装配 [TurnBinding](../../story_server/turn_binding.py) 和 [Binding](../native_scopes.py)。只通过 `Story.start` 或 `start_facts` 初始化；重开使用同一部署策略和实时权限。`intent` 只含 `input`、`minutes` 和可选 `actions`，命令和正文由绑定生成并校验。

```python
from contextlib import closing
from native_story import Story
from runtime.store import TimelineStore

with closing(Story(story_path, create=True, binding=binding)) as story:
    story.start_facts(opening)
    position = story.info()['branches']['main']
    receipt = story.play(intent, branch='main', expected=position, request_id=request_id)
    snapshot = TimelineStore(story).load('main', head=receipt['result']['node'])
```

推理在写锁外完成。发布时复核权限和分支位置，故事、作用域和回执在同一原生节点提交。`TimelineStore` 只检视当前分支头，不提供补写、绑定或独立提交接口。不得用独立程序、后台回复或原始编辑改写故事节点。私有内容只通过授权视图公开。
