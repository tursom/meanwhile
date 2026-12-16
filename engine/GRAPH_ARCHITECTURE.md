# 图计算架构审计：事实、求值与发布

**基线：`7d5bc9a` 及审计时工作区。** 这是现行实现的调用链和复用评估，不是新的执行协议。范围为故事引擎、正式回合宿主和相关读路径；不把编辑器画图、包依赖解析、CAS 树遍历算作世界内计算。下文标明实测、代码推断和待验证项。

**更新**：§1–19 按各节基线保留。Native 迁移后的普通回合、`/4` 至 `/6` 试用实现及上线前问题见 §20，修复和当前调用顺序见 §21；不要按 §2 的历史调用图寻找当前写入口。

## 1. 结论

普通故事缺少的是让**发生时仍可验证的事实进入已有计算**的完整路径。没有证据表明需要另一套订阅、路由、传播、队列或发布机制。暂停 [OUTCOME_BINDINGS](OUTCOME_BINDINGS.md) 的独立绑定表和执行路径，保留其场景作为验收输入。

1. **共享存储和算子不等于共享状态。** 原生关系、演化域图、已装配程序的局部图分别有自己的写入者。演化域已复用作用域执行器，但不会因此读到原生房间、动作和主体经历。
2. **可查询不等于会触发。** 原生 `signal` 在读视图时计算；演化域 `changed` 在本域稳定批次中观察；作用域 `frame` 由显式采样触发。把查询结果直接当刺激会让玩家多查几次就改变世界。
3. **单个算子存在不等于入口可达。** `PersistentRuntime` 支持宿主图程序，现有服务端 `TurnBinding` 不传 `programs`；普通故事也不自动装配高级运行时。领域样例通过不能证明普通故事已接通。
4. **先区分两种缺失。** 世界没有记录某次发声，和接收者已经听清但无法把本帧内容写入局部图，是两个独立问题。前者在事实生产端核验，后者在现有程序表达能力上核验。

## 2. 执行地图

```text
普通提交 → timeline.play → [可选 SimulationPipeline：计划、断点、Overlay]
                       → timeline._play → View.commit 局部闭包或 state.advance 全量
                                         → WorldGraph.commit → runtime.turn.execute
                                             ├─ 原生算子序列（可推进当前原生层的演化钟）
                                             └─ advance 专用序列（pulse、render）
                                         → View.update → timeline._append

绑定档确认执行 → 原生只读试算 → TurnBinding.plan → PersistentRuntime.prepare_turn
              → 授权投影、正文、同基线复验 → TimelineStore.bind 中调用上述原生提交
                                         + PreparedTurn.publish → 同一事务的请求回执
```

图中为成功路径，`Review`、权限校验和失败分支从略。这里的 `WorldGraph.commit` 返回候选图；`Runtime.commit` 针对内存实例；持久化以外层事务成功为准。相同的方法名不表示多个分支头。

### 2.1 原生回合

- [timeline.play / _play](timeline.py) 选择仿真或直接路径。仿真用 [SimulationPipeline](simulation.py) 确定实际前缀、导演答复和断点，冻结的工作覆盖层随正式写入合并。它不替原生执行器执行第二次动作。
- [blocks.View](blocks.py) 的 `_slice`、`commit` 与 [rewrite_index](rewrite_index.py) 按需装载。结构编辑、结果投影、关系约束、演化等会要求全量校验。局部路径失败可在私有副本重算，不可对外重复发布。局部切片是优化，不是权限边界。
- [runtime/turn.py](runtime/turn.py) 固定阶段：`endpoint → elapsed → dispatch → apply_edits → resources → bind → project → statuses → render → arrivals`，之后校验、回收。见 [world](domains/world.py) 和 [world_actions](domains/world_actions.py)。定时动作与请求动作在 `dispatch`，手工编辑及路线收尾在后；阶段顺序不由正文段落顺序决定。
- [Plan.record](rewriting.py) 在执行处保留动作身份、时间、角色代次、参数、实际效果和捕获；可选记录器另存读写依据。`turn.outcomes` 不包含整个发生点的房间、遮挡和在场者快照。一次手工编辑或一句 `narrative.Dialogue` 也不会自动生成一项 `Outcome`。
- 原生预演有不同入口：[story.preview_turn](story.py)、`View.preview`、[Studio 试算](draft_projection.py)。[TrialReceipt](trial_receipts.py) 保护被后续使用的试算事实，不是所有提交的持久事件流。正式入口的 `_plan` 还会重新比较命令和试算报告，不能据此假定所有发生点已有人物视角见证。

### 2.2 演化域已经是复用实例

[domains/evolution.py](domains/evolution.py) 管理形态、轴、桥、消息、选择与中断。`native` 可在原生 `endpoint` 推进当前原生形态；`play` 的 `advance` 不运行原生分钟、背包、任务或回合计数管线。两条路径均可到达 `_run`。

`_run → Domain.settle → Runtime.commit(advance, program) → programs.execute → runtime.evolution.execute → _Settlement`。有图订阅时，[Domain](runtime/evolution.py) 只选择当前时钟拥有的节点与边，构造一次工作实例，结算后回填局部时钟、节点属性、余数、观察锚点与待发事件。无订阅的快路径可只推进计数器。结果属于 `state.evolution`，不另建一个 `PersistentRuntime` 分支。

`_Settlement.react` 按批读取、合并写入、再处理变化与事件，检测振荡和预算；`advance` 支持可证明的静默段跳跃及逐刻参考执行。跨层 `Domain.signal` 已调用 `Authority` 的 `pipeline.project/deliver`，投影中传通道代码，目标消息受桥声明限制。不能把它当任意原生快照的传输口。[演化任务](domains/evolution_jobs.py) 另管本钟任务和资源竞争，不直接写图或原生账本。

### 2.3 显式装配的作用域程序

路径为 [lowering.prepare](compiler/lowering.py) → [verify](compiler/verifier.py) → [Authority](runtime/capabilities.py) → [Runtime._run](runtime/runtime.py)。`_Batch` 的入口是封闭命令集：

| 输入 | 实际触发 | 不会自动做的事 |
|---|---|---|
| `advance`、`gauge`、`assign` | [度量](runtime/metrics.py)事件或派生状态跨档 | 不监听原生人物同名字段；`assign` 不是任意路径写入 |
| `window` | 显式选路，从源域当前字段与度量投影；竞争入选后 `fire(frame)` | 不读取 `turn.outcomes`，不接收客户端任意帧，同一路由不能在同一命令中重复 |
| `share`、`invoke` | 比例分配、显式规则 | 不遍历全世界寻找可能的触发者 |
| `program` | 按已绑定名称执行 [rewrite、aggregate 或 evolution](runtime/programs.py) | 不解释正文、模型提供的图操作或任意 IR；只读 `recall` 另走查询路径 |

`fire` 的守卫可读本帧；确定性分支调用 [transforms.apply](runtime/transforms.py) 时传入变换、已有选择和作用域，**没有把帧当作动态写入参数**。现有分支有封装、解包、有损降级与断言合并。另一条 [graph.rewrite](runtime/graph.py) 支持更多结构操作，但 [compile_graph_programs](compiler/graph_plans.py) 编译的是受信固定操作。不能从「能添加节点」推导出「任意被接收的名字可以自动写入新节点」。任务分支可以有可信归约器，仍需核实任务等级、证据和写入权限。

[PersistentRuntime](runtime/persistent.py) 给上述执行添加版本、屏障、语义任务与发布。`create/open` 支持 `programs`，装配摘要和 `programs_cid` 需匹配。[服务绑定](../story_server/turn_binding.py) 的 `start/open` 目前传入契约而未传该程序表；[正式执行](../story_server/turn_execution.py) 的 `_plan` 只给受信函数 `controlled_id, intent, outcomes`，要求非空命令，`Runtime._run` 也拒绝空批。不能靠生成占位写入表达「没有接收者」。需先区分本来就有的源域工作和真正空批。

## 3. 计算语义与归属

| 能力 | 当前输入和输出 | 复用判断 |
|---|---|---|
| 原生世界拓扑 | [WorldGraph](worldgraph.py) 将对象、原生关系和自定义图索引为多重有向图；`_search` 按代价、透过率和可达范围命中点或边 | 继续作为原生路径与传播依据。网络索引是投影，不能独立修改后当权威状态 |
| 场景与观察 | [scenes](scenes.py)、[ObserverContext](observation.py)、[面板投影](projection.py) 处理位置、授权来源、组合部件和可见字段；`perceive` 查询 `signal` | 可复用发生点的可见性判定；不能通过查询顺便写入接收域。能看见人物不等于已识别姓名 |
| 时间积分 | `worldgraph.settle` 按前态拓扑和期限分段，对 `adjust` 同步累计；[规则包](domains/rules.py) 用 [adjustments](runtime/adjustments.py) 计算受管属性 | 已有写冲突保护。与演化域逐刻触发、余数、阈值并非同一语义，不重复积分 |
| 原生动作与结构 | [动作计划](rewriting.py)、[声明变换](transforms.py)、[账本](transform_ledger.py)、[组合](composition.py)、[关系约束](relation_constraints.py) 管角色、所有权、守恒、引用与联合校验 | 结构操作名称相似不构成替代依据。局部程序不能绕过原生动作或再执行一次转移 |
| 资源与规则反应 | [资源调度](resource_runtime.py) 的 `drain` 处理本系统发出事件和字段 `core.Changed`；[标准库](stdlib/__init__.py) 按装配结算；[创世规则](author_rules.py) 按周期、回执、登记事件等触发 | 是不同生产者。资源队列并不捕捉所有原生编辑；创世写权限和时间语义必须保留 |
| 演化图 | [编译](compiler/evolution.py)、[求值](runtime/evolution.py) 处理局部派生、邻域聚合、变化监听、事件及时间推进 | 优先复用已有反应与参考执行，前提是状态确属该轴。不可向原生域再复制一份可写图 |
| 作用域图 | [有效关系](runtime/graph.py)、[传播](runtime/propagation.py)、[归约](runtime/reducers.py)、[竞争](runtime/projection.py) 分别处理可用边、定点传播、贡献与窗口 | 可组合，不是统一的全局遍历。局部传播不跨域，跨域须双端批准；入选不等于永久写入 |
| 生命周期 | [原生生命周期](domains/lifecycle.py) 调用 [通用保护闭包](runtime/lifecycle.py)，[属性期限](domains/property_lifecycle.py) 与局部图的代次、保活、降级各有约束 | 可复用闭包与期限算法；保活、可读、可传播是三个独立判定 |
| 仿真与因果 | [EventProjector](causality.py) 校验不可变事件、父项和双时间，投影[约束](constraints.py)、[信念](beliefs.py)、导演候选；[动作投影](action_projection.py) 只选已声明事实 | 记录「有何依据」而非隐式重播世界。因果父项、计算失效依赖、允许感知不是同一种边 |
| 执行规划 | 现有切片、局部反向索引、静默跳跃、[任务波次](runtime/waves.py) 和[影子比较](runtime/shadow.py) 均有特定范围 | 增量规划器是草案。不能把 `dirty`、试算凭据或波次当全局依赖图；优化不得决定领域内是否发生变化 |

### 两种传播不能直接互换

设直达路径代价 1、透过率 0.3，绕行代价 2、透过率 0.8，均在预算内。原生 `_search` 首次命中该点按低代价报告 0.3，仍能沿更强的绕行继续搜索下游。作用域 `propagate` 在固定精度、无额外阻尼且均未截断时可保留更强的到达分支。前者还可命中平行边本身，后者跟踪跳数、已访集合与环策略。相同输入边并不保证相同答案。可共享测试向量，不能无证明地替换算子。

### 四种容易混淆的记录

| 记录 | 写入与查询 | 边界 |
|---|---|---|
| 本轮动作结果 | `Plan.record → turn.outcomes`；历史节点保留当轮回执 | 表明执行过，不授予任何人全部参数和捕获 |
| 原生事件与主体记录 | `graph.events → blocks._put_event → game.capture → @scope/actors/…/episodes/…`，`View.memories` 读主体记录 | 名单即授权；不同代次隔离。删除客观事件不等于移除已登记经历；`graph.recall` 是显式巩固写入 |
| 仿真事实 | `Overlay → causal/events/…` 及派生索引 | 有效时点与记录节点分开；存有信念不代表 `graph memories` 有经历 |
| 装配程序 | [TimelineStore](runtime/store.py) 存 `scope/program/{content,exec,meta,artifact}`；可经授权投影读取 | `Runtime.recall` 是局部传播查询，和 `graph.recall` 不同。[MindTimeline](domains/timeline.py) 在所属作用域维护 `domain_private`，不是原生记录的别名 |

这些数据可共享一个不可变提交根，读写协议仍不同。`knowledge` 是[可选能力字段](stdlib/cognition.py)，`state.memory` 是叙述者资料，均不能替代上述事实。`graph memories` 不会自动转向 `MindTimeline.view`。`Runtime.view` 主动移除 `domain_private`；不能靠开放整个作用域补齐读取缺口。

## 4. 证据与反例

### 4.1 实测：同一时间线上的四步

使用 SQLite `:memory:`、`state.initial(story_id='herbalist', seed=3)` 和 [test_worldgraph.magic](test_worldgraph.py) 的水晶夹具。每步经 `timeline.play`，用 `timeline.reader` 取得同节点的状态与 `memories('keeper', 100)`，信号取 `WorldGraph(state).perceive('keeper', None)`。下表最后一列按相对开局的条数计算。

| 顺序 | 输入 | 动作回执数 | 水晶能量 | 可查询信号 | 主体记录增量 |
|---|---|---:|---:|---|---:|
| 1 | 仅 `narrative.Dialogue`，旅人说「我叫安娜。」 | 0 | 无 | 无 | 0 |
| 2 | 推进 3 分钟并装入 `magic()` 的图和规则 | 0 | 15 | `glow` | 0 |
| 3 | 再推进 3 分钟 | 0 | 21 | `glow` | 0 |
| 4 | 零分钟，显式登记 `probe`，`keeper` 为目击者 | 0 | 21 | `glow` | 1 |

这验证了三个不同的时点：当前视图能查到规则，下一段积分才使用它，原生主体记录另由事件登记驱动。它没有证明旅人声音在物理上必然可达，也不说明所有事件都必须手填。[test_action_projection](test_action_projection.py) 已验证另一条正例：配置过的动作能投影不同个人摘要及独立的信念、约束，未配置则不授予知识。

### 4.2 现有测试证明到哪里

| 证据 | 已覆盖 | 不能由此推出 |
|---|---|---|
| [动作试算](test_trial_actions.py)、[观测复验](test_trial_observations.py) | 等值写、执行顺序、代次、观测与编辑 | 任意动作前后的可见邻域都可重建 |
| [演化程序](test_evolution_program.py) | 通过内核分发、撤权回滚、同值多次事件、反馈中止、参考执行 | 所有原生改动都进入演化 `changed` |
| [作用域图](tests/compiler/test_scoped_graph.py)、[原生事务](tests/compiler/test_native.py) | 局部有效性、断言、保护、传播、同根回滚和历史 | 所有宿主均已装配图程序 |
| [人类样例](tests/compiler/test_cognition.py)、[领域时间线](tests/compiler/test_domain_timeline.py) | 受信适配器、脚本化刺激、固定语义答复、跨节点恢复 | 普通剧情能自动生成刺激；领域 Python 适配器已变成包声明 |
| [正式入口](../story_server/test_turn_execution.py) | 本地提供者、撤权、并发、回执故障回滚与幂等 | 测试 `plan` 使用固定命令，未验证原生感知到动态局部写入的全过程 |

### 4.3 需要优先验证的断点

| 顺序 | 待证问题 | 先用现有能力验证 | 何时才值得改动 |
|---|---|---|---|
| 1 | 动作发生点是否有充分证据？ | 从已有结构化动作开始，比较先开门再发信号与相反顺序；再做同一调用重绘、两个调用同值、途中中断 | 只有实际回执和当前取证确实无法区分时，才在该生产者处补最小见证。旧正文不是证据 |
| 2 | 能否将已验证的输出交给既有窗口？ | 临时装配中先用受信 `assign → window`，检查投影、代次、撤权、多来源竞争与空匹配。测试两次更新同源同槽，中间是否被覆盖 | 确认需瞬时多值且现有投影接口不能安全保序时，再评估现有接口；不加旁路帧或广播队列 |
| 3 | 目标域能否保留不同内容？ | 两次输入不同值，要求产生不同且可重读的本域结果；对照固定 `program`、领域适配器、语义归约器各自的权限与成本 | 若只缺宿主传参，修装配即可。若多领域都需要受限动态值且现有声明无法表达，再讨论在原验证器和算子中补充能力 |
| 4 | 如何在下一轮只读本域结果？ | 换主持、切视角、重开数据库；将全局原文和摘要排除，检查正式投影、人物查询与增量缓存 | 若持久化已有结果，只补授权读取。不得双写原生经历、开放审计字段或把缺权限解释为没发生 |
| 5 | 是否需要更通用的调度？ | 同一时间点多次变化、终态相同、跨段快进、隐藏候选与旧路由撤权；对照完整参考执行 | 只有局部执行器均不能保证因果顺序才讨论调度语义；仅耗时问题交给已有规划工作 |

**关键反例：** `assign(x=甲) → assign(x=乙) → window` 只看到源槽当前值。改成两次 `window` 又可能把同窗竞争变成先后竞争。前者适合读取最新温度，后者只适合两个不同采样点。应先让领域定义采样语义，再验证适配方式。不能把拆两次调用当作无损优化。

## 5. 取舍与下一步

**优先统一的是验证标准和入口接线。** 每次检查现有生产者、实际稳定点、读写所有者、授权、贡献身份和回滚边界。以现有调用身份与代次核对，不要求所有执行器使用同一对象格式。调度与上层语义分别验收，禁止用不完整结果决定正式结算。

**保持区别：** 路径最短与传播最强、查询与写入、物理可达与授权、存量与瞬时发生、领域配额与宿主预算、仿真事实与主观解释。只有具备相同输入、精度、排序、失败和副作用契约的部分才考虑合并。原生规则、资源监听与演化反应不应依次重算同一字段。

**第一轮夹具结果见 §7。** [初遇](OUTCOME_BINDINGS.md)的完整语音传播、听辨与假名核实仍是待验场景。**两个领域共用的反例才是评估通用扩展的依据**；仅缺发言动作或领域解释时留在对应包和适配器。

## 6. 本次验证范围

仓库根目录分组运行，使用已有测试和临时库。四组分别通过 278、84、175、24 项，共 561 项。另一次 `unittest discover -s engine -q` 在 240 秒超时，不计入通过数；未验证全库通过。上面的四步对照是单独运行的探针，不计为现有自动化用例。

```bash
engine/.venv/bin/python -B -m unittest discover -s engine/tests/compiler -t engine -q
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -q test_worldgraph test_evolution_program test_action_projection test_trial_actions test_trial_observations test_resource_runtime test_engine_boundaries
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -q test_causality test_constraints test_simulation test_projection test_rewrite_index test_rulesets test_world_turn test_evolution test_evolution_jobs test_trial_receipts test_blocks test_observation test_scheduling test_timers test_lifecycle test_relation_constraints
admin/.venv/bin/python -B -m unittest -q story_server.test_turn_execution story_server.test_subjective story_server.test_studio_graph
```

## 7. 表达能力实验：输入怎样成为局部状态

[9 个测试](tests/compiler/test_graph_expressiveness.py)使用[测试包](tests/compiler/fixtures/pulse.yaml)和[双接收域装配](tests/compiler/fixtures/pulse_rooms.yaml)。原生输入来自 `automatic-door` 实际执行的 `world.Pulse` 与 `spatial.SetDoor`，读取 `world.PulseReading.captured`，不从请求参数重算。设备接收紫、红两项读数；观察者仅在门开时接收紫光读数。测试适配器负责把回执转换为 `assign` 和 `window`，并按固定初态和有序门操作求可见性。**这是人为给定的单门条件，不是引擎自动建立的光路或听觉模型。**

| 对照 | 实测结果 | 结论边界 |
|---|---|---|
| 不挂观察者；同刻两次距离 6 | 原生回执 `p0`、`p1` 各一条，两次独立采样均得到紫 2、红 6 | 同值不等于同一次调用；拆成两个窗口是测试宿主的选择 |
| 不挂任何接收者 | 原生动作成功；仅更新源槽也成功，无接收事件。`preview([])` 拒绝空批 | 没有接收者不等于没有源域工作；不能用假写入掩盖真正的空批 |
| 先关门与后关门 | 最终门、组件、设备视图一致；观察者分别得到空集和仅紫 2。仅持观察域读权时不能读源或设备 | 本例的有序回执足以还原条件，不证明所有发生点均足够 |
| 同源依次产生紫 4、2 | 两次赋值后采一次得 `[2]`；分两次采得 `[4,2]`；同一次 `window` 重复路由被拒绝。`Authority.pipeline` 一次给两个快照，容量 1，正序逆序都选 `[4]` | 底层已有同路多候选竞争。票据投递本身不写 `Runtime` 窗口，不等于已触发持久规则 |
| 观察者分别接收紫 2、4 | 两者命中同一守卫，均成功对旧选择执行 `Collapse`。窗口能区别新值，去掉窗口后两份本域视图相等 | 现有这个确定性变换可以根据值决定是否执行，但未将值追加到本域记录。不能据此断言所有形式的局部存储都做不到 |
| 本域 `Text` 与跨域投影 | 本域可存「安娜」，同一槽加入投影字段列表时编译报 `E_TYPE_MISMATCH`，位置为 `lod_levels/0/fields/1` | [验证器](compiler/verifier.py)的投影字段仅接受 `Integer`、`Boolean`；本域能存文本不等于路由能传任意名字 |
| 单独调用人类包的 `Mind.observe` | 已投递的两句不同自我介绍在重新挂载后分别保留原话，锚点为 `uninterpreted`，无词句则无新条目。断言和情景集合未改变 | [领域适配器](domains/mind.py)已有局部语言记录；测试直接提供获准词句，不涉及跨域文本传输、身份核实或从正文自动捕获 |
| 准备后撤权 | 发布被拒，原生组件、分支位置及程序快照恢复为发布前状态 | 必须在事务内重验，成功准备不构成发布权 |
| 带契约的追加写入 | 预演和准备不写库；主线记录 `[2,4,2]`，分支 `[4,4]`。关库重开仅授权观察者读取，日志保留各自顺序和重复值，窗口各只保留末次结果 | 现有 `Journal` 足以追加。测试宿主固定返回证据别名，受信归约器从冻结刺激取值；无真实模型调用，但依赖语义任务路径，不是纯声明式追加 |

**后续判断：** 优先复用已有窗口、竞争和日志。先验证能否让已批准的确定性规则把入选的白名单字段写入已有局部目标，保留同一受众、逻辑顺序和事务边界；不要让纯复制为此依赖模型。自由姓名还需单独判断文本授权和最小投影策略，不能借客观 ID 或全局词典绕过。此次没有验证自动装配、HTTP 正式入口、任意时点的空间求值或全部固定图程序。

复跑（仓库根目录，临时库，新增 9 项及相关回归 57 项通过）：

```bash
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_graph_expressiveness
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -q tests.compiler.test_runtime tests.compiler.test_capabilities tests.compiler.test_persistent tests.compiler.test_cognition tests.compiler.test_domain_timeline test_nightbus
```

## 8. P0 深入验证：入选值能驱动什么

**原始基线：** `window` 已持久化最近一次竞争结果。受信宿主可以显式编排 `assign`，将有效值写入局部标量并触发现有度量跃迁。两者都不保证形成带来源的逐次记录。以下 §8.1 至 §8.3 描述扩展前的结论；新增的确定性路径见 §8.4。

[第二轮测试](tests/compiler/test_frame_values.py)沿用 §7 的装配和测试授权，在作用域入口开始，直接构造源槽数值，不重演原生动作。新增测试用 `last` 标量、派生度量 `level`，以及从低档 `0..2` 跨到高档 `3..100` 时对旧选择执行的 `Collapse`。用旧细节是否还在判断跃迁有没有实际生效。未改生产协议。

### 8.1 三个不同问题

| 要问的问题 | 最小对照与实测 | 可用能力 |
|---|---|---|
| 这一窗接收了什么？ | 先收到 4，下一窗没有入选项，当前 `accepted=[]`，历史头仍可查到 4。两次提交都没有自动更新 `last` | 直接读获准的当前窗口；历史头只作实验对照，不给接收者回查后台的权利 |
| 上一次真正接收了什么？ | 宿主把入选值逐次赋给 `last`，空窗不写。`2 → 4 → 2 → 空` 最后读到 2。只写末项也读到 2，却没有发生中途的 `Collapse` | `assign` 可维护标量；有副作用时必须保留发生次序。初值缺失时首次赋 4 仅建立度量，初值为 0 时赋 4 才触发低到高跃迁 |
| 到底接收过几次、按什么顺序？ | `assign` 写 `Journal` 或 `Selector` 被拒，直接在规则效果写 `append_to` 也被拒。固定贡献 7 的 `aggregate` 在 2、4 两次输入后都为 7，新增次数分别为 1、0 | 聚合按预绑定的贡献身份去重，不会把前一窗口当新参数。§7 的 `Journal` 可保留顺序及重复项，但其输入来自经验证的任务归约 |

### 8.2 为什么「预演后补一条赋值」只适合受限适配

正例中测试宿主从预演回执读取本域 `accepted`，逐次插入赋值，用同一基线复验所有窗口后才提交。两个限制可独立复现：

- **结果可能依赖前次写入。** 用已接收的 0 更新本域竞争容量，原先下一窗能入选的 4 就不再入选。不能把整轮第一次试算看见的值全部照抄。零值、无候选、没有前态和计算未完成是四种不同情况。
- **赋值权限不证明值来自某次投递。** 同批 `window + assign` 在准备后撤权会被拒绝；有本域写权限的宿主依然能单独赋另一个合法值。旧版本写入也会被拒绝。现有版本检查和授权是必要条件，但 `assign` 本身并不表达「只能来自这一次入选」。

### 8.3 声明与运行时的具体限制

1. [作者格式](compiler/schema.py)的 `_effect` 只接受 `transform` 或 `task`；[降级到 IR](compiler/lowering.py)和[独立验证](compiler/verifier.py)分别推导并核对读写集。`append_to` 只在任务结果绑定中对应 `Journal`。不能只在执行端放开字典字段。
2. [采样和规则](runtime/runtime.py)先对每个入选项调用 `fire(frame=item['fields'])`，最后才替换 `local['windows']`。因此在 `fire` 中重读窗口可能读到上一窗。确定性效果传的是变换和原选择；[固定程序](runtime/programs.py)也没有动态 `fields` 参数。
3. [持久化任务](runtime/persistent.py)的 `capture` 以实际提供的字段冻结证据。实验中容量 1 只收到紫 4，容量 2 才收到紫 4 和红 9，待答任务中所见也相同。无宿主同步提交抛出 `SemanticRequired` 并回滚；显式延期只留下窗口与一个待办，不是已追加记录。
4. `PreparedTurn.project` 按绑定只取 `result` 时，改变未投给观察者的红值不影响投影。此结论限于该白名单视图，不能外推至完整日志。当前条目中的 `logical_event` 来自头节点与整批命令摘要，`frame` 触发的 `at` 也不能替代原生动作时刻。不要向角色透传批次摘要，也不要用它区分同批两次相同输入。

### 8.4 确定性帧追加（已实现）

现有 `frame` 规则可用[受限效果](V8_DRAFT.md#入选帧的确定性追加)将入选值直接追加到 `Journal`。以 §7 的原生回执为输入，不装配语义契约，关库重开后主线仍为 `[2,4,2]`、分支为 `[2,4,2,4]`。只改图程序的效果，原生回执到源槽的映射仍由测试宿主提供，普通对白不会自动变成事实。

- 静态目标只能是本域获准的 `Journal`；输入限所有精度层均具备的整数及布尔字段，缺字段不能回源补全。编译和独立验证核对读写集与预算，制品按效果区分版本。
- 沿用窗口内的处理顺序，同值不同次分别保留。预演只写私有副本；撤权、旧修订和容量超限不发布。每个自动日志只允许一个写入点，装配时拒绝与语义任务混写。见[帧日志边界测试](tests/compiler/test_frame_journal.py)。
- 追加只解决保留问题，不自动生成图节点、身份断言或可检索关系。依赖最新值继续演化使用 §8.5 的独立标量绑定，不能把日志尾项默认为可读字段。跨域文本授权仍独立评估。

本轮新增 10 项、相关回归 58 项通过，均使用离线测试数据：

```bash
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_frame_values
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -q tests.compiler.test_graph_expressiveness tests.compiler.test_runtime tests.compiler.test_runtime_metrics tests.compiler.test_persistent tests.compiler.test_prepared_turn tests.compiler.test_execution tests.compiler.test_runtime_projection
```

### 8.5 入选值驱动派生跃迁（已实现）

`tracked` 预设把同一投影的 `violet` 分别交给日志规则和[标量绑定](V8_DRAFT.md#入选帧的标量绑定)。测试宿主只将原生回执映射到源域并请求窗口，无需再预演提取值、拼接接收端 `assign` 或调用语义宿主。`latest` 的变化通过原有 `metrics.values → transitions → fire` 驱动 `Collapse`。

| 对照 | 结果 |
|---|---|
| 原生回执 `2 → 4 → 2` | 上升跃迁一次，旧选择的细节移除；重开主线得到末值 2、三条日志，分支独立得到末值 4、四条日志 |
| 同项两个值由 `(0,0)` 变为 `(4,4)` | 依赖差值的度量没有看到虚假的 `(4,0)` 中间态 |
| 同窗两个候选，按分数先 4 后 2 | 容量 1 只绑定 4；容量 2 时第二项守卫看到第一项产生的高档，最终绑定 2 |
| 缺基线、隐藏帧、撤权或失败 | 首次无基线不制造跃迁，未入选不覆盖。发布前撤权或关联变换失败不会留下半个批次 |

这一阶段限于已装配的局部标量。复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_frame_binding tests.compiler.test_graph_expressiveness`。

### 8.6 有界文本投影（已实现）

§7 的私有 `Text` 仍不能投影。新增的 [`FrameText`](V8_DRAFT.md#有界文本投影) 只服务于明确声明、具备双端授权的原文。复用 `window`、`bind`、`append_to` 和原有持久化事务；不引入专用对白或记忆执行阶段。

同一个源声明 `words="我叫安娜。"`，另有不投递的后台真名。测试控制接收域容量：2 获得原话和音量并保留日志；1 只收到音量；0 没有入选项。把原话换成不同长度的文本，后两者视图不变。一次清晰后又一次模糊，历史原话保留，模糊帧不会把旧话重记一遍。竞争无法仅凭非文本特征和档位区分候选时拒绝该窗口。详见[测试](tests/compiler/test_frame_text.py)。

这是已装配程序的接收端验证。容量由测试设置，不代表原生声学、语言能力或注意力已自动求值。没有从 `narrative.Dialogue` 或玩家原文生成发言事实，也没有写 `knowledge`、认定真名或自动调用 `Mind.observe`。下一步仍需证明实际发言动作如何在发生点生成授权输入，以及后续角色行动如何读取本域结果。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_frame_text`。

### 8.7 从原生发生点到正式回合（显式装配）

`Plan.record` 产生回执时及定时写入生效时，可由[请求内记录器](native_facts.py)在该执行点采样。场景环境补丁以 `dispatch` 后和 `apply_edits` 后的差异为准，避免把刚经过的灯光任务重复计算。只对装配了[采样策略](../story_server/ASSISTANT.md#发生点取证可选)的路径启用，走全图复验；未引入另一个持久事实库、路由表或任务队列。

[发言示例](domains/speech.py)使用现有 `Transform`，校验 `core.LocatedIn` 后只产生 `speech.Spoken` 结果。示例将原生 `sound` 路径的透过率乘 100 取整，代价大于 2 或不可达时为 0；强度至少 50 时可传原话，非零且不足 50 时只传音量。阈值、端点与专用精度槽均由示例策略选定，不属于通用图计算。

在[正式回合 HTTP 测试](../story_server/test_spoken_turn.py)里，两个回合均以关门结束。先发言后关门得到强度 80，听者日志追加一次「我叫安娜。」；先关门后发言得到 35，听者只有音量。试算、请求重放、错误角色、位置不符与最后一次执行时的证据漂移分别验证不误写。测试使用临时档且没有推理提供者。

目前并非所有变化都有这一出口。尚未覆盖任意规则中间量、资源内部事件和独立域，未把原文或 `narrative.Dialogue` 反推为动作，也没有把日志自动转成可识别身份、信念或 `graph memories`。正式服务仍按原限制拒绝中断；[引擎测试](test_native_facts.py)单独检查中断前缀、环境改动和取证对象的生命周期。

## 9. 跨回合反馈：局部状态能改变下一次感知吗？

[五项实验](tests/compiler/test_scope_feedback.py)用临时 SQLite 时间线和两个分支验证了一个完整回路。复用 §8.7 的原生发言与听辨，在测试包中把入选音量绑定到 `strength`。第二回合只推进本域 `Counter`，`Derived` 求 `max(0, strength - elapsed)`。这一步在图程序中完成。另由测试宿主通过 `PreparedTurn.project` 读取听者的派生值和最多八条本域日志；若值至少为 50 且曾听清「蓝风铃。」，仅输出 `open=true`。宿主把这个布尔值映射成固定的 `spatial.SetDoor` 动作，和程序状态在同一个 `TimelineStore.bind` 内发布。原话不作为命令，也不进入第二回合回执。

| 对照 | 实测结果 |
|---|---|
| 一边先说后关门，另一边先关门后说，关库重开 | 门都关着。两边都等一分钟，局部值分别为 79、34。只有前者由听者开门。第三回合同说「明天见。」，实测强度分别为 80、35，只有前者收到原话 |
| 首句分别为「蓝风铃。」「红风铃。」，末句同为「晚安。」 | 去掉日志，听者视图完全相等。两边日志等长，只有首句不同，仍只有前者开门。决策时无源域和路由权限 |
| 同一条清晰记录，分别试算等待 30、31 分钟 | 派生值为 50、49，决策不同。丢弃候选不写库；正式等待 31 分钟后门仍关着 |
| 无输入；已经响应后再次试算 | 缺失的派生值不触发。读过的信号仍在，第二次试算仍可提出开门；没有发布第二次动作 |
| 原生动作引用不存在的通道，或原生动作后、程序发布前撤销读权 | 均失败，原生节点数、分支头、域状态和修订不变 |

**结论边界。** 已证实的是图程序和受信适配器可以配合闭环。标量可直接参与表达式；日志匹配和动作选择是测试宿主的显式规则，不是通用 IR 能直接查询日志或理解语言。示例把最近音量和任意历史匹配组合，计时起点是实验开始，不代表每条经历自己的强度、年龄或有效期。

[正式服务](../story_server/turn_execution.py)目前在准备程序前已校验原生行动，投影结果用于正文，未自动追加 NPC 动作。本实验没有改该契约。下一步应区分持续条件和一次性响应：在相同信号被重复读取、相同内容再次到达、动作失败重试、分支回退时，验证用本域已有状态标识哪一次已经响应。仅当动作成功时一起发布进度，不把读取当消费。若接入正式回合，还要复验行动者代次、动作授权、动作产生的新样本与循环上限。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_scope_feedback`。

## 10. 一次性响应：经历与进度分开存放

[六项实验](tests/compiler/test_response_progress.py)沿用 §9 的临时档，单独检验顺序响应，不沿用最近音量和等待时长的门槛。听清的词句仍进入同一份只追加的 `Journal`。开门和答复各用一个本域 `Counter`，初值为 0，表示从哪一行开始查找。读者不持有源域和投递路由权限。

测试宿主在 `TimelineStore.bind` 内从各自进度开始，按固定词句匹配，选取第一条待响应记录 `i`。只有本规则永久不匹配的行可以跳过。宿主核对原生回执中的行动者、代次和实际结果，再用 `advance` 把对应计数推进至 `i + 1`。动作与进度一起提交。这个顺序适用于同步、无推理的实验，不能持有写事务等待模型。

| 对照 | 实测结果 |
|---|---|
| 反复查询、开门后关库重开、再答复 | 查询不写入。开门不再触发，但仍可答「收到。」一次；两者都完成后原始日志不变 |
| 同一回合连续两次同句；上一次完成后新回合再说同句 | 每次清晰投递各有位置。无关话语和隔门只听到音量不产生新的匹配 |
| 门已开，再执行开门 | 动作回执存在但 `effects=[]`，第二条仍待处理，门关上后可以再试。答复则以 `speech.Spoken` 为成功依据，即使没有字段变化 |
| 通道不存在、原生动作后撤销写权 | 两次失败都保持原节点和程序快照；恢复条件后仍能从同一项重试 |
| 响应前后分别分叉，主线回退到响应前 | 两个分支分别保留待处理、已完成状态。旧修订被拒；主线用新修订可再次响应，不改变其他分支 |
| 八条日志中已响应一条，再清晰投递一条 | 仍然超出容量，整步回滚。响应进度和日志保留策略彼此独立 |

**边界。** 这是每条规则在一条分支上按顺序记录已完成前缀，不保证外部副作用恰好执行一次。行号依赖只追加、无重排的日志和固定匹配规则。若第 1 项暂时不能做而第 2 项必须先做，单个前缀计数无法同时表达两者。删去旧行、压缩、改变匹配规则时也不能直接沿用旧下标。下一步优先验证现有图实体与关系能否按发生身份表达乱序完成，再讨论是否缺少通用能力。实验未改正式服务、运行时或编译协议。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_response_progress tests.compiler.test_scope_feedback`。

## 11. 乱序响应：哪些经历促成了哪次行动？

[七项实验](tests/compiler/test_response_relations.py)用 `Selector` 中的本域图、预绑定 `program` 和 `rewrite/assert` 表达响应关系。沿用八条上限的 `quotes`，预留八个经历位置及各自的答复位置，另有一个由 B、C 共同触发的开门位置。位置本身不表示发生过。测试宿主读取听者本域实际入选的 `Journal`，用其中的 `logical_event` 关联位置，核对词句及是否已有完成关系。在同一事务中执行原生动作、核对回执，最后从响应位置向参与的经历写 `Used` 边。无模型调用，不读取发送域。

| 对照 | 结果 |
|---|---|
| 三次同句，先答 B，关库再开 | A、C 仍待答，重复答 B 被拒。再答 A 后 C 仍待答 |
| B 单独触发答复，随后 B、C 共同触发开门 | 两个响应、三条边。开门不算答复 C |
| 首句匹配、次句不同、第三句隔门未听清 | 仅首句可答。两个分支各自的 `frame:0` 不共享完成状态 |
| 开门后写第二条边时引用错误代次 | 整笔失败，第一条边和原生节点都未留下。重新执行合法程序成功 |
| 在脱离存档的图副本上，把已答 B 的原话加入节点后执行 `GC` | `keep_dormant` 保留端点身份和完成关系，节点原话移除。持久化日志仍保留原文；没有证明日志可安全裁剪或释放容量 |
| 没有任何发言，直接预演预绑定的答复图程序 | 预演能产生变更，未发布。图验证端点和代次，但单凭这些不能证明接收或行动发生；该检查在受信宿主 |

**适用范围。** 适合位置和组合预先确定的小规模装配。`frame:n` 只在本分支、本域、本日志的只追加历史内有意义；编号来自追加次序，不能当作独立于裁剪和复用的全局身份。响应位置表示固定规则的一次完成，不是任意原生回执的长期引用。幂等地重复断言边不能撤销已重复执行的动作，因此须在动作前检查完成状态。正式服务没有自动安装此策略。

下一步先比较现有的动态实体、受信领域适配器与固定图程序：能否从已入选的记录和已核验的回执生成本域引用，不预枚举组合；再验证裁剪、同位复用、代次变化和撤权。要分开检验关系的表达能力、端点的发生依据和实际保留期限。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_response_relations`。

## 12. 从实际接收与动作结果生成局部身份

| 现有路径 | 能力与限制 |
|---|---|
| [原生代次](generations.py) | [原生测试](test_generations.py)中删除后重建同名节点会递增代次，旧动作被拒。原生对象的身份不能证明听者收到信息，不能将世界节点当成本域接收记录 |
| [固定图程序](compiler/graph_plans.py) | 操作和策略绑定到制品、域、代次和选择槽，按种子验证。运行时只接受程序名；§11 的预留端点方案不支持任意新组合 |
| [领域适配器](domains/timeline.py) | [Mind](domains/mind.py)已有域内递增编号。`domain_private` 会阻止普通命令继续写同一域，不能直接挂在仍需 `window` 的听者上。下述实验复用其受信事务模式，独占一个专用 `Selector`，不占用整个域 |

[七项实验](tests/compiler/test_dynamic_occurrences.py)从空图开始。发言回合按 §8.7 投递。下一步中，测试宿主在 `TimelineStore.bind` 内检查本域授权和任务屏障，从已提交的 `quotes` 增量导入，分配本域递增的 `id` 与 `gen=1`。响应仅允许固定的答复和开门模板，组合在运行时给定。重新核对每个引用、原话匹配和既有完成关系；动作后校验回执标识、角色和代次、类型、参数及必要的门状态变化，再生成响应节点和 `Used` 边，复验写权后与原生动作一起发布。

- 同句两次投递生成两个节点，隔门未听清的发言不生成词句节点，重复扫描不新增。五条记录中第 5、2、4 条共同触发答复，第 2、4 条再触发开门。重开数据库后五条边仍在，颠倒同一组的顺序不会再次答复。后续普通窗口仍能接收新句。
- 对图中原话执行 `GC` 后，无引用节点退役，已响应节点保留最小身份。重复扫描不恢复旧词句，新记录获得新编号，旧引用、错误代次和将响应凭据当原话回收均被拒。当前图槽的细节回收不删除原始日志、最近值或历史快照，也不释放日志容量。
- 无实际开门效果或动作后撤销写权均不产生完成记录。回退再演后局部编号可能相同，绑定旧修订的请求被拒。引用不得脱离存档、分支、修订、作用域及其代次使用。
- **裁剪反例**：在脱离存档的输入副本上，日志变短能被发现；若替换成同样长度且复用 `frame:0`，已导入进度会跳过新内容。当前生产者只追加，此反例针对未来的裁剪方案。`logical_event` 是日志内位置，和节点的独立身份不是一回事。

**结论边界。** 不必预枚举节点和组合，但仍有日志、图规模和字节上限。宿主在私有候选图中构造新节点，调用 `rewrite` 校验整图与关系；图算子本身既不生成发生依据，也不验证日志到节点的映射。实验依赖 `PersistentRuntime` 内部加载、验权和发布接口，不是新的公开指令或已接入的正式服务能力。若要支持裁剪，先验证在投递时分配不依赖当前长度的本域序号，以及导入进度、保留范围与原子发布如何配合；不得靠原文相等判断是否为同一次发生。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_dynamic_occurrences`。

## 13. 日志裁剪后，怎样识别下一次投递？

[六项实验](tests/compiler/test_retained_occurrences.py)复用 §12 的动态建图与动作回执。测试适配器独占一份确定性帧日志及其本域 `Counter`，在同一事务内裁剪、执行窗口、核对实际追加数、给新增行编号并发布。编号在整批窗口完成后、候选发布前确定；没有验证同批后续规则读取稳定编号。未改变生产端 `frame:{len(entries)}` 的默认行为。

`issued` 为累计成功追加数，`imported` 为图已经导入的连续前缀长度。只保留连续后缀时，`start = issued - len(rows)`。要求 `0 ≤ start ≤ imported ≤ issued`，逐条核对保留的编号为 `[start, issued)`。最多裁去 `imported - start` 条，从 `rows[imported - start:]` 继续导入。每批只给新增行分配从原 `issued` 开始的编号。图节点另用本域 `serial` 分配；查询、GC 和动作不会占用投递序号。

| 对照 | 实测结果 |
|---|---|
| 八条同句已导入，裁三条再补三条同句 | 保留 `frame:3` 到 `frame:10`，图中共十一条不同经历，重扫不重复 |
| 裁空后只听到模糊声音，关库重开后再听清同一句 | 空窗不分配词句编号，下一条为 `frame:1` |
| 尝试裁掉尚未导入的尾项 | 整步拒绝。只裁已导入前缀则可继续，图中按序得到甲、乙、丙 |
| 裁一条后新增两条导致满额，或分配后撤销路由 | 两次失败均保留原快照，重试从 `frame:8` 开始，旧修订被拒 |
| 响应后回收节点细节、裁掉原话，再听到同句 | `frame:0` 对应的旧节点 `n1` 休眠，`frame:1` 对应新节点 `n3`，两次响应关系分别指向自己的端点 |
| 分叉和回退后重演 | 不同历史可以各有 `frame:1`，旧修订不能继续提交。序号只在各自日志的连续历史内有效，不能当跨分支凭据 |

**边界。** 这是一个可信写入方、一个图导入方、连续前缀裁剪的验证。图已导入不代表其他读者也已处理，更不等于主体已遗忘；最近值、图槽、旧快照各有生命周期。若多个独立读者都要求不漏投递，需验证各自进度与最慢读者对容量的影响。测试使用私有候选状态和专用无订阅计数器；只靠发布前改号不能使一般规则在发生点获得稳定身份。生产接入前应明确编号所有者、读取时点和旧档兼容策略。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_retained_occurrences tests.compiler.test_dynamic_occurrences`。

## 14. 多项计算共享一份原文：谁还需要保留它？

[七项实验](tests/compiler/test_reader_liveness.py)保留 §13 的单一日志导入方，每条已导入的原话在听者图内生成两个独立任务：统计字数和匹配信号。每个任务通过 `Needs → Quote` 声明 `keep_alive`；原生答复的 `Used → Quote` 仍只要求 `keep_dormant`。测试宿主把已完成任务及原话列为 `GC` 候选，未完成任务和答复留作根。任务结果、依赖释放和回收在同一事务内发布。任务属于测试领域节点，不是运行时的语义任务队列。

| 对照 | 实测结果 |
|---|---|
| 原话已从日志裁掉，答复已完成，字数已统计，匹配尚未执行 | 匹配任务保留图中原文。关库重开后匹配成功，原话降为最低态，仅答复关系继续指向它 |
| 第二句话先完成所有计算，第一句仍有一项未完成 | 第二句可先回收；重复完成被拒。撤销写权时统计与回收均回滚，重试只计一次 |
| 脱离存档的图副本中，根经任务间接依赖原文 | 有效期内与 `runtime.lifecycle.protected` 的二值保活集合一致。关系过期或仅有 `strict` 且无强制基数时，不再保活。晚到的 `keep_alive` 不能恢复已经丢掉的细节 |
| 限制为六个节点，每句含一个原文节点和两个任务 | 两个慢任务和两份原文占四个位置，下一句无法导入。先完成一项可继续。积压八句后日志也满；即使图已清空，也放不下整批所需的 24 个节点 |
| 同一批八句分别整批和每次两句导入 | 小图分四次导入，每批完成任务并回收，最终图及统计与大图完全相等。只比较局部图，不比较回合数、原生时间或中间状态 |

**判断。** 一个导入方将记录和已知依赖一起放进图后，各任务不必再各自阻止日志裁剪。资源压力仍会从图传回日志。这个结论只适用于已声明、同域、能从图取得所需字段的计算，不涵盖独立直读日志的读者。显式销毁不能替代自动回收。保护不会授予读取权限，也不代表全档原文已删除。

**待验证。** 分批对独立求和有效，但不保证同窗竞争、跨项规则、计时或行为反馈等价。下一步应将同一逻辑批次的完整参考结果与受预算限制的执行对照，区分可分批结算、必须保留同窗候选和须整批拒绝的情形。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_reader_liveness`。

## 15. 物理分片不能重开逻辑窗口

[八项实验](tests/compiler/test_window_slicing.py)将八路发言接到同一听者。基准为一次 `Runtime.commit` 中的一个 `window`。替代路径只在测试中替换 `projection._rank`：对同一输入分片调用原排序器，按原许可排序键合并，最后由原仲裁器统一分配精度、触发规则并发布。另以多次 `window` 为反例。没有接入执行规划器草案。

| 对照 | 实测结果 |
|---|---|
| 容量 4，清晰成本 2、模糊成本 1，焦点请求 2 | 一窗只记录强度 95、90 的原话。即使同一提交内，两路一组开四窗也会记录全部八句，最后绑定值也不同 |
| 容量 0 至 4，四组输入，分片宽度 1、2、3、5 | 80 组对照的完整回执、八个源域和接收域后态均与整窗一致。该配置至多使用两项报告，因此每片合并后只需保留前两项报告 |
| 容量改为 5，却沿用两项上限 | 原话日志仍相同，但遗漏强度 80 的模糊报告，剩余容量误从 0 变为 1。不能仅比日志，也不能把固定候选上限迁移到其他配置 |
| 不同片的两个落选文本无法合法定序；第八个输入不合格但访问上限为七 | 两类输入整窗和分片均拒绝，修订及各域不变。发布前撤销落选路由也拒绝整批 |
| 同源先后为 20、90，两个采样点都延至最后一次写入之后 | 末窗、末值和源域一致，日志却由 `[20,90]` 变成 `[90,90]`。只能延迟对同一冻结输入的计算，不能移动采样点 |
| 后窗失败 | 同一事务撤销前窗效果；分成两个提交会留下第一条日志。事务边界与竞争窗口是不同约束 |

**复用边界。** [窗口](runtime/projection.py)负责许可特征、平局、降级、抢占与余量。实验只保留两项候选报告，但仍累计所有访问次数、保留全部有效文本排序键以发现跨片冲突；调用方仍先构造完整候选列表。没有证明常量内存、节省时间或支持一般流式窗口。普通 `top_k` 归约不能替代这些检查。

[传播](runtime/propagation.py)已有 `batch_hops` 私有续算，检查输入与修订绑定并继承累计预算；[语义任务波次](runtime/waves.py)按读写冲突结清冻结请求。两者的暂停位置和副作用不同，不能直接当作窗口分片器。下一步应验证在候选产生处就分片，能否在保留累计预算、跨片冲突检查、授权复核和唯一提交的前提下，实际降低峰值驻留；先测量再选择实现。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_window_slicing`。

## 16. 从路由生成处分片：峰值与耗时

[测试原型](tests/compiler/test_stream_window.py)在同一工作图和同一逻辑窗口内，按需生成有效投影配置、源字段和源度量。宽度 3、八路输入时，实测排序依次收到了 3、3、2 项，第一批排序发生在第四路取值之前。沿用 §15 的同构发言配置，容量扩到 5，因此最多保留三项报告（两条原话和一路降级声音）。排序完后只结算一次。仅测试中替换 `_Batch.sample` 和 `_rank`，未改变生产路径。

**正确性。** 生成器和生成器加配置键复用两种路径，分别在容量 0 至 5、三组输入、三种宽度下与基准比对完整回执及各域后态，共 108 组。跨片文本平局、最后一路超限、生成中撤销落选路由均拒绝发布。复用的只是分片器上一个已验证投影配置的规范键；相邻配置不等则重新编码，交错出现的相同配置仍累计访问。预算检查不依赖是否入选。

**本机测量。** [基准](tests/compiler/bench_stream_window.py)使用 Python 3.14.10，预先编译并装入不同强度的源，测 `Runtime.preview` 的单个窗口，容量 5，分片宽度 4。每格为毫秒 / KiB。墙钟为七组每组五次的单次均值取中位数；另跑五次单次预演取 `tracemalloc` 峰值中位数。不含编译、装载、进程常驻内存、数据库或 HTTP。各模式预演回执先与基准比较。

| 路数 | 整窗 | 仅排序分片 | 按需生成 | 按需生成并复用相邻配置键 |
|---|---|---|---|---|
| 8 | 0.981 / 69.3 | 1.079 / 71.9 | 1.229 / 69.4 | 1.034 / 67.4 |
| 32 | 3.066 / 198.5 | 3.558 / 193.7 | 3.655 / 177.0 | 3.370 / 175.4 |
| 64 | 5.597 / 334.7 | 6.719 / 320.7 | 7.247 / 236.8 | 6.054 / 214.6 |

**判断。** 在本次 64 路测量中，按需生成并复用键比整窗降低约 36% 的峰值分配，耗时增加约 8%；八路时收益很小。全窗仍保留文本冲突键和各配置访问计数，不是常量内存。不能据此设定通用切换阈值、推断所有仲裁模式或承诺服务提速。优先保留整窗参考实现；若实际工作负载确有峰值压力，再评估以已验证配置和预算选择路径。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m tests.compiler.bench_stream_window`；`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_stream_window tests.compiler.test_window_slicing`。

## 17. R3：接收规则能否复用现有声明

**基线 `7539cc8`。** [七项对照实验](tests/compiler/test_reception_rules.py)使用[接收包](tests/compiler/fixtures/reception.yaml)、现有编译器、`Runtime` 和 `PersistentRuntime`。测试中由宿主预批固定端点和图程序，不调用模型。普通故事与作用域程序分别使用临时存储，不代表已经接入普通回合的同一事务。两项普通故事反例刻画此基线的缺陷，修复时应将相应断言改为目标行为。

### 17.1 R1：资格、容量和记录条件

| 对照 | 实测结果 | 解释 |
|---|---|---|
| 同室或异室 × 视线开放、受限、阻断 | 六种组合中 `eligibility_expr: local and sight` 与普通 `recognition.marks` 的单目标结果相同；阻断时普通 `scenes.view` 仍返回对方姿势 | 宿主在可信来源端提供逐观察者的局部性、视线和候选特征；表达式不能自行获取世界图或另一主体的私有状态 |
| 入选后 `guard_expr: before != after` 不成立 | 无追加，接收域 `windows` 仍有原字段；资格不成立时接收域不含该字段 | 需要保密的字段必须在投影入选前裁剪，不能把记录条件当授权 |
| 一源两端、相同来源值 | 容量均为 1 时两端都收到。第二端容量改为 0 时只有第一端收到 | [窗口](runtime/runtime.py)的资格表达式只读源域。容量可以拒收整帧，但不能代替逐对象、逐感官授权，尤其不能为隐藏视觉而阻断可听声音 |
| 真实交付、开门、重复开门 | 同一份变化规则只追加 `held` 与 `door` 两行 | 交付用交出者回执中的物品栏成员关系，门使用单动作前后快照。只验证变化判断，未验证多动作终态反推、双方授权、文本生成或自动角色发现 |

应先由现有观察投影提供发生点的按主体、通道、目标裁剪的证据，供场景、正文和经历共用。不能把 `sight` 当作所有接收者共享的世界字段，也不能把已入选帧作为保密前提。遮挡时看不到交付物仍可能有交付经历，实验的视觉帧不代表整个交付事实。

### 17.2 R2：关系唯一性不等于投递一次

1. **普通档反例（CR1 已修复）**：基线中 `inventory.Give` 同轮关联无受众 `gift`，下一轮将 `gift` 改为包含接收者。接收者由仅 `acted_0` 变成 `acted_0` 和 `gift`。现行 [CR1](CONDITIONAL_REDUCTION.md#21-发生和客观事件) 按事件实例保存来源，原反例已改为拒绝后补受众的回归测试。
2. **已有能力**：用 [compile_graph_programs](compiler/graph_plans.py) 预批同一主体域内 `Fact → Account` 的两种 `assert`，`Delivered.max_out=1`。自动路径先提交，重开后手工路径触发基数冲突，连同该批已追加的行一起回滚。分叉前另开的分支可独立选择手工路径。此处只代表一个主体内的单个来源，不是全世界每个事实只能有一名接收者。
3. **重放反例**：在新修订重新执行相同 `assert` 和窗口，边仍只有一条，日志却有两行。不是同一 HTTP `request_id` 的回执重放。
4. **空投递反例**：窗口资格为假，独立 `assert` 仍然成功；日志零行，关系一条。批次原子性只保证一起提交或失败，不保证两项互为条件。

**结论与下一步**：复用投影、窗口、条件追加、图约束和现有发布事务。优先验证两处连接：其一，场景和发生点使用相同的授权判断；其二，在现有 Native 私有写入路径中，按本线来源实例、接收主体代次及通道查重，只有实际生成个人记录才一并登记来源。无受众客观事件与原动作的关联应独立于个人投递保留，并在后续编辑时核验；不能用可复用的事件标签、动作 ID 或原话作长期身份。固定图程序没有动态参数，本实验未证明可直接绑定任意新动作。暂不增加新执行器或指令。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_reception_rules`。

## 18. 条件归约：实际接收与来源登记能否共同提交

后续设计见[条件贡献归约](CONDITIONAL_REDUCTION.md)。实验中相同重放拒绝整批，目标契约要求只跳过相同贡献，不能吞掉同批其他新项。

**基线 `7539cc8`，沿用 §17 的实验包。** [六项对照实验](tests/compiler/test_conditional_reduction.py)只修改测试夹具。受信入口给每次发生分配接收域内的 `ticket`，同一次重放沿用原凭据，两个同文事件用不同凭据。票号由测试提供，不是世界序号、客户端动作 ID、日志下标或内容哈希。实验没有解决从普通故事的历史引用恢复该凭据的问题。

| 路径 | 实测行为 | 能保证什么 |
|---|---|---|
| `frame → guard → append_to + bind` | `before != after and ticket > high` 同时控制日志和局部字段，`high` 从上次绑定值派生。资格拒绝和无变化都不推进序号。`1,1,3,2` 只留下 `1,3`；再次投递内容不同的 `3` 也被静默跳过 | 适合保证严格递增、重放内容不变的单路输入；不能用于乱序首次投递或冲突检查 |
| 固定 `aggregate` 程序 | 无入选帧仍可 `added=1`；重放时同名程序 `added=0`，日志仍可追加。另一程序名下的同一贡献又是 `added=1` | [程序](runtime/programs.py)按程序名持有独立账本，静态贡献不依赖本次是否接收，不能自动仲裁两个写入方 |
| 候选日志 + `record_contributions` | 按实际追加记录重建贡献集合。相同内容、不同凭据的 `1,3,2` 全部保留；重复凭据、同凭据不同内容、同批重复或超过保留上限，整批不发布 | 在完整保留、有限条目的日志中，记录本身可携带来源。无需额外写一份原文，代价是每次重读日志 |
| 再加固定 `Delivered` 关系 | 没有记录的关系、没有关系的记录、错误票号和错误目标均被拒；匹配时一起发布，相同关系重放不能再追加 | 需宿主核对实际绑定，只有一条预批来源；仅比较数量或依赖 `max_out=1` 不够 |

**谁保证发布条件。** 测试宿主在 [PreparedTurn.project](runtime/persistent.py) 中读取授权候选，调用[已有归约器](runtime/reducers.py)检查完整贡献身份和载荷；同值重复由宿主比较接受数后拒绝，异值冲突由归约器拒绝。异常使候选失效。重开和分叉后各自继承既有记录，检查通过的旧候选在其他提交推进修订后仍不能发布。反例：直接调用 `publish` 而不调用 `project`，相同票号可追加两次。`project` 是可选投影，不是不可绕过的写约束；该反例使用受信本机 API，不代表远程玩家拥有此权限。

**结论。** 现有算子配合受信宿主足以完成有界实验，尚未证明仅靠声明可维护任意动态来源。下一步优先在正式写入边界验证：以真实发生实例、接收者代次和通道确定稳定凭据，在实际接收后、发布前强制核对；自动和手工路径须能解析到同一贡献身份。区分无受众客观来源关联与已投递凭据。日志可裁剪时还需要证明去重依据能独立保留。当前实验没有改变普通故事的提交行为。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_conditional_reduction tests.compiler.test_reception_rules`。

## 19. 长期运行：历史规模是否决定每次计算量

见[长期运行审计与万条输入对照](LONG_HORIZON.md)。重点区分历史证据、独立保留的主体状态和可丢弃的查询目录。现有归约和降级算子可复用；巩固不会增加追加序号，仅凭日志长度复用排序上界会漏掉旧经历。实验使用测试目录，未改变普通故事的查询预算或存档格式。

后续 [L3 工程设计](INFORMATION_LIFECYCLE.md)约定情景降级、独立关系和未完成事项的生命周期，规定哪些变化属于领域规则、哪些查询加速必须保持等价。

## 20. L4–L6 复核：一次接收，多个局部结果

**基线 `6219a33` 加本次未提交的 L4–L6 试用实现。** 仅审计，不改运行时。结论：已有接收、计算和事务能力足以支撑试用，不需要再建记忆引擎。当前普通故事的局部状态仍主要由专用代码更新，不等同于已接通通用作用域程序。建议在默认启用、迁移旧档或新增领域之前先修正 A、B，并明确 C 的调用边界。

### 20.1 发现与复现

以下使用 `seed=19`、[事项夹具](test_local_matters.py)与独立临时 `/6` 档。不是对玩家或 HTTP 接口权限的推断。

**A · 高：指定物品按回合结束时的状态绑定。** [回合顺序](../native/src/turn.rs)先 `dispatch` 再 `apply_edits`；[事项确认](../native/src/journal/matters.rs)却用最终 `state.items` 和 `generations` 获取标的，发言的角色绑定不包含该物品。向 `tursom` 定向说「还你蓝色笔记本。」，宿主关联 `evidence(item='new_book')`。父节点没有 `new_book`，只提交发言会拒绝；同轮另加 `changes.items.new_book={name:'蓝色笔记本'}` 则成功绑定第 1 代并产生待接收提示。已有物品直接改名的对照被身份校验拒绝，不属于同一缺陷。

当前契约是指定实例的交付。应在[动作采样](rewriting.py)时为受信标注固定标的存在性、代次和可用标签，缺少见证时拒绝整批。若允许「将来再找一本」，应单独定义按描述匹配的条件，不得把句子里的名称偷偷升级成事后对象身份。验收要同时覆盖同轮后建、同名替代、先有标的和失败后零发布。

**B · 高，升级风险：策略相容性只在部分读取时检查。** [宿主开档和提交](native_story.py)保存策略但 `_begin` 主要核对格式；[读取](domains/retained.py)比较当前 `policy()` 与私有策略。临时档建好后，仅用测试替身将 `policy()['gists']` 改为 0 模拟版本漂移，`Story.play` 仍从节点 0 发布到 1，随后 `view.cognition('tursom')` 报「分层试用策略与当前引擎不符」。不是现有匹配发行物必然报错。另有 `1440`、30 日段、36 段窗口、3 日阈值和模板未全部包含在策略对象中；仅比较这个对象也不足以识别所有语义变化。

把计算、失效边界、投影和允许用途绑定到一致的版本。读、预演、普通提交和局部输入共用相容性判断；能运行旧版就使用该版本，否则在执行规则和发布前拒绝。请求重放仍按原节点授权取原回执。不要把本机新默认当作历史策略。

**C · 中：底层主行与角色允许读取的表示仍可混用。** 同一条确认在第 248 天经 [View.memories](blocks.py) 只剩「听人提过北极熊。」；将同一主行显式送入 [WorldGraph.memories(scope=…)](worldgraph.py) 却得到带 `8731` 的完整引语。后者只按主体名与旧强度投影，不知道代次、容量和不可逆上限。检查到的正式 `scene`、`context`、`graph memories` 走前者；没有证明玩家可经这些入口读取原话。风险在后续接入图规则、任务和导出时误用低层接口。

让角色消费者只接收限域且已经裁剪的投影；原始证据接口明确限定为受信审计。验收需用两个仅在已失效原文上不同的输入，对比提示、排名、任务和后续动作。第 248 天 12 条发言的实测还显示：一次 `cognition('tursom', 5)` 触发 4 次 `retained_projection`，并批读 12 个观察主行键，最终输出全是梗概。可以先在单次请求内复用一次限域结果，再验证梗概是否可以脱离主行求值。

**D · 中，结构耦合：权威状态的形成依赖目录维护。** [发布](../native/src/world.rs)在 `Journal.apply` 后调用 [recall::refresh](../native/src/recall.rs)，后者通过主行差异触发 `layers::reduce`。目前同事务能保证同步；但将来跳过目录刷新可能同时跳过频率与容量结算。`before.get(path)` 是否存在也是从物理输入推断首次接收的依据。相比之下，事项已经消费日志返回的 `Accepted`。目录重建不得产生新印象或再次消耗容量。此项是代码推断，未观察到当前路径重复计数。

### 20.2 当前执行与职责

```text
Story.play → WorldStore.begin → native_simulation.settle → WorldGraph.commit
  → Plan._observe 在动作点采样 → Native 校验 → Journal.apply 首次接收
  → play.matters 才按 Accepted 核对受信标注 → recall::refresh 内更新保留状态和页摘要
  → 同一事务复核分支、写差分、发布回执
读：固定节点 → 本人代次 → 允许表示、当前线索、事项有效性 → 排序与展示
```

| 职责 | 已复用或适合共享 | 不能混在一起的语义 |
|---|---|---|
| 发生与接收 | [动作见证](rewriting.py)、[日志](../native/src/journal.rs)、[贡献判重](../native/src/contributions.rs) | 发生不等于接收；已接收不等于获准建立义务。显式巩固也不是一次新投递 |
| 时间和竞争 | [保留 VM](../native/src/cognition/experience.rs)、[度量断点](runtime/metrics.py)、[生命周期](runtime/lifecycle.py) 的参考契约 | VM 已复用；`loss` 是特定阶梯公式的逆，不能对任意 AST 套用。日段、频率阈值、细节竞争与能否转述属于领域策略 |
| 表示与排名 | [Collapse](runtime/transforms.py) 可裁已有表示，[通用归约](runtime/reducers.py) 可处理完整集合，[页上界](runtime/recall.py) 负责少读 | `Collapse` 不理解台词。通用 `top_k` 按分数、优先级和特征等价类归约；情境召回按线索优先、强度、发生顺序选独立记录。不能直接替换 |
| 后续反应 | [绑定程序](native_scopes.py)已有受信采样、`prepare_turn`、授权及同事务暂存 | 普通故事的 `retained/1`、`matters/1` 不会自动进入 `scope/program/`。显示两条提醒不等于完整的动作选择器，`due` 也不等于违约 |
| 存储与版本 | [局部工作集](../native/src/journal/local.rs)、不可变根、分支 CAS、回执 | `/4` 目录可重建；`/5` 精度上限和日计数、`/6` 事项是事实。存储协议、领域装配和投影版本不宜长期绑定成一个递增编号 |

### 20.3 建议的最小调整

1. 先按 A–C 补负向验收。让写端锁定见证和策略，读端只暴露按用途裁剪的值。保留 `due`、`expired` 的惰性语义：实测到失效时主记录仍是 `open`，提示消失且决定被拒。只有消费方把原始状态当有效状态时才会错；不要为展示强制全档逐分钟落盘。
2. 在已有 `Journal` 返回值上区分首次接受和已验证的原地巩固，保留动作顺序、域及代次、本地引用和生效时点。保留归约与事项归约各负责自己的输出，完成后才维护索引。继续使用同一候选和发布屏障，不新增总线、事务或全局可写图。
3. 用「人物跨日听闻」与「仪表跨日超限」两种真实接收做同算子对照，验证分组窗口、失效、重投及撤回。只有两者的约束和结果真的一致，才提取共享实现。把人物代理、词表、交付角色、方向、语义确认与核对措辞留在领域里。
4. 用未进入展示前两名的有效事项触发一次只读行为候选计算；对照争议、刚失效、无权和重放。证明后续程序能安全读取完整授权状态，再讨论自动行为。不要从主持提示反解析图事实。

本次另跑 45 项相关测试通过；上述对照是独立临时档探针，不是已有测试已覆盖这些问题。复跑现有测试：

```sh
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -q test_local_matters test_layered_recall test_recall_pages test_local_publish tests.compiler.test_conditional_reduction tests.compiler.test_frame_contributions tests.compiler.test_scope_feedback
```

## 21. 接收归约与目录维护分离

§20 是修复前的审计记录。本轮仍使用 `/4` 至 `/6` 的原事务与请求回执，未迁移既有节点。当前普通提交顺序如下：

```text
固定父节点 → 核对策略 → 动作执行处采样 → 验证受管写入并识别巩固
  → Journal.apply 返回本轮首次接受的局部引用（按发生序号、主体）
  → layers.publish 消费巩固和首次接收 → 事项归约核对首次接收与动作见证
  → recall::refresh 只计算目录 → 统一差分、复核、发布
```

| 问题 | 处理与验收 |
|---|---|
| A 发生点 | [MatterWitnesses](domains/retained.py) 用已有 `Recorder.capture` 在指定动作处采集物品名称、代次和分钟。[Native](../native/src/journal/matters.rs) 核对见证、实际回执和后态。缺失见证、同轮事后创建均拒绝，前一轮已存在的物品通过。限受信宿主，不向玩家开放见证写入。 |
| B 版本 | [Native 开档和候选入口](../native/src/world.rs) 核对冻结的 `retention/1` 规范 JSON 摘要，局部头也读取该策略。[宿主](native_story.py) 和 [View](blocks.py) 核对当前实现。漂移时在规则执行前拒绝，既有请求仍按原授权回放。此摘要只覆盖已入档字段；窗口、阈值和模板仍由 `/5`、`/6` 代码契约锁定，改变其语义须另行版本化。 |
| C 读取 | 角色统一经 `View.memories`、`View.cognition`。旧 `WorldGraph.memories(scope=原始行)` 更名为明确的受信 `audit_accounts`，不作角色投影。每次认知查询复用一次本域本刻的保留投影。新梗概保留必要的角色类别和本地视觉代理，旧槽缺字段时走原行裁剪。第 248 天 12 句对照：预测 4 → 1 次，读取观察主行键 12 → 0，最近及相关仍只输出梗概。 |
| D 权威状态 | [日志层](../native/src/journal/layers.rs) 接收区分首次接收和巩固的输入。初始记录在独立的初始化阶段处理；[目录重算](../native/src/recall.rs) 不接收世界时钟，不调用保留归约。重建测试核对除目录外的数据不变，同轮巩固与新发言仅计一次新贡献。 |

**跨域对照。** [BucketWindow](../native/src/window.rs) 只负责按组、逻辑刻计数和整段移出。人物用实际听清且可辨认的发言；仪表在测试里用超阈值读数，先经现有贡献判重，再用同一个窗口。覆盖同日重复、重投、冲突、迟到、过期、溢出和测试性冲销。仪表和撤回目前为算子验证，没有接入故事写入口。

**后续行为。** `/6` 的受信只读 `View.delivery_candidates(who)` 与提醒共享[完整局部选择](domains/retained.py)，核对当前可见特征、接收方代次、物品代次和持有关系。前两条是待接收、第三条是待交付的对照中，第三条未展示但成为候选；争议、失效、对方离场均不入选。只输出考虑交付的提示，不自动发动作，不产生履约证据，不代表已装配 NPC 决策程序。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -q test_layered_recall test_local_matters test_local_publish test_recall_pages test_action_projection tests.compiler.test_experience`；`cargo test --manifest-path native/Cargo.toml --locked -p meanwhile-native`。两组万句脚本见 [L6 试用记录](INFORMATION_LIFECYCLE.md)。

## 22. 行为候选：从完整局部输入到只读竞争

**试用结论**：资格、评分、同分竞争和依据投影可以共享；输入的授权、接收去重、时效、世界引用解析及动作可执行性仍由领域负责。没有新增存档格式、执行队列、HTTP 写入口或自动行动。这里的一个名额表示考虑一项建议，不分配行动时间或实际物品。

1. 受信领域从同一节点、本人的完整有效集合取数，不读取展示列表。将私有引用、代次、许可等条件在域内核验完，仅传允许用于决策的局部标量与文本。来源不完整时拒绝整次求值；原始证据去重必须已由上游完成。
2. [CandidatePlan](compiler/candidates.py) 绑定输入槽和规则：`when` 为布尔条件，`score` 为整数表达式，`priority` 是同分优先级，`emit` 是建议所需字段，`basis` 是可展示依据。复用 v8 表达式解析、类型和数值范围验证。文本只能投影，不能用作表达式；声明来自受信 Python 装配，不是玩家、模型或世界书提供的程序。
3. [select](runtime/candidates.py) 验证完整输入，以现有寄存器 VM 求值，所有种类在一次 `reduce_values('top_k')` 中竞争。依次按分数降序、优先级降序、许可元组规范字节序升序排列。许可元组是行为种类及按声明顺序排列的输出和依据。不可区分的入选项保留 `count`，不返回可反查的获胜记录。`complete=true` 表示已完整计算；`truncated=true` 表示仍有合格项未入选。缺字段、额外字段、错误类型、超预算或不完整输入拒绝，不能视为空集。

**人物对照。** `/6` 的受信 `View.behavior_candidates(who, limit=1)` 要求当前原生节点。[领域适配](domains/retained.py) 核验对方可见特征、实例代次及物品代次，并采样本人是否持有物品。已失效或没有对应现场特征不参与。`consider_delivery` 要求是交付方、持有且无争议；`consider_clarification` 要求有争议。试用配置按到期与否计 1/0 分，同分核对争议优先。仅返回获准的物品名、特征与依据，不暴露分支、身份、来源序号或事项键。原 `delivery_candidates` 仍按完整来源顺序返回全部交付建议，共用同一资格声明。

**仪表对照。** [测试夹具](tests/compiler/test_candidates.py) 使用已退出明细的仪表日汇总。峰值 14、总量 24 时，超过各自阈值 10、20 的幅度同为 4，峰值检查按优先级获选；新增读数 3 后总量检查获选。另一路撤回峰值且没有直方图，`available=false` 使峰值规则失效并建议重新采样。输入换序不影响竞争；不同读数的回执键不进入规则。

**边界**：仅支持同一许可输入类型、一个窗口、等成本名额，每批至多 32 个字段、32 条规则、4,096 次帧与规则组合，另受规范 JSON 限制。不同领域各自竞争，不能把不同单位分数直接混排。执行时仍需重新验权、消歧和核验最新状态。候选只读，不是命令，也不表明角色决定执行。

复跑：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v tests.compiler.test_candidates test_local_matters`。
