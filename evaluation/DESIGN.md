# Evaluation：CLI 自主交互评测契约 v1

状态：P0.8 已接入 L1 离线验收，P0.9 已完成五组单轮对照。P0.10 的量表、引文校验和黄金集门禁独立于 L1，须人工签核候选集再校准。下文的“必须”是验收条件。

## 1. 边界与依赖

评测回答三个不同的问题：模型尝试了什么，系统实际改变了什么，最终回答声称发生了什么。三者分别保留证据，禁止用其中一个推断另外两个。

| 组件 | 负责 | 不负责 |
|---|---|---|
| Go `client/internal/telemetry` | 可选、只写、标准库；报告 CLI 真实操作结果 | 判分、读取实验目录、参与工作区事务 |
| Python `evaluation/` | `contracts`、`runner`、`telemetry`、`assertions`、`metrics`、`judges`、`reports` | 导入 Story、解释 `give` 或判断人物归属 |
| `evaluation/story/` | 注入领域适配器、合成夹具、场景、断言投影、量表与黄金判例 | 改通用指标或向被测模型透露判分条件 |
| 被测 Agent | 通过现有 CLI 阅读现场、编辑、预演、提交和答复 | 直连服务端、访问评测器及裁判资料 |

依赖方向为领域适配器 → 通用 Python 契约；Go 与 Python 只共享版本化数据格式。操作事件从 CLI 编排层已确认的状态迁移产生，`workspace`、`operations` 和 `prompts` 不依赖评测包。正常游玩无需 Python、遥测、裁判模型或新服务接口。

入口包括 [CLI 盲测器](../tools/guidance_cli.py)的受限执行和消息循环、[隔离夹具](../meanwhile/server/testing_story.py)的 `Observation` 和 `snapshot`、[用量统计](../tools/guidance_metrics.py)。旧 `trace` 只有脱敏参数、退出码等，不能补造动作事件或逐轮回答。

## 2. JSONL 事件与生命周期

### 2.1 `aci.event/1`

一局 `run_id` 对应一个场景的一次独立重复。**按 `(run_id, turn_index)` 聚合**，不按草稿、会话或提交分桶。一次玩家输入是一个 turn；重建草稿、切换模型会话、核验均不自动开新 turn。索引从 0 开始，与现有 `message` 一致。下例是同一次调用的 CLI 分片：

```jsonl
{"schema":"aci.event/1","run_id":"r01","turn_index":1,"call_index":7,"sequence":0,"source":"cli","event":"action.added","draft_id":"d2","revision":4,"data":{"action_id":"give_81bc","operation":"give","action_count":1}}
{"schema":"aci.event/1","run_id":"r01","turn_index":1,"call_index":7,"sequence":1,"source":"cli","event":"cli.finished","data":{"outcome":"ok"}}
```

| 字段 | v1 类型与约束 |
|---|---|
| `schema`、`run_id` | 固定 `aci.event/1`；Runner 分配不含业务信息的 ASCII 标识 `[A-Za-z0-9_-]{1,64}` |
| `turn_index`、`call_index` | 非负整数或 `null`；局级事件两者为 `null`，非调用事件 `call_index=null`。调用号在本轮内递增，不因重置重用 |
| `source`、`sequence` | `runner`、`cli`、`observer`；每个 `(run_id,turn_index,call_index,source)` 内从 0 连续递增。连同此四元组构成事件唯一键 |
| `event`、`data` | 下表注册名与对应对象，必填；拒绝重复 JSON 键、非有限数、未知版本及未注册字段，不从自由文本解析事实 |
| `draft_id`、`revision` | 工作区事件成对必填，非空本地 ID 和正整数。丢弃记录被丢弃的旧稿；同一修订可多次预演，不按修订去重 |
| `offset` | 仅合并后的 `events.jsonl` 有此字段，Runner 分配从 0 递增的局内顺序；不接受 CLI 自报 |

UTF-8、每行一个对象、LF 结尾，不带 BOM。布尔值不当整数。P0.8 每轮串行发起调用；合并顺序为开始、调用前事件、该调用的 CLI 分片、采集警告、调用结果、结算观察、终结，不用跨进程时钟排序。重放完全相同的事件键和值只计一次；同键异值、序号缺口或身份不符标记 `telemetry.invalid`。跨调用动作以 `(run_id, target_ref, draft_id, action_id)` 关联；P0.8 每局固定一个目标 `target_ref`，意外换目标仍单独报错。

### 2.2 事件最小载荷

| 来源 | 事件 | `data` 必需字段与触发点 |
|---|---|---|
| runner | `run.started` / `run.finished` | `planned_turns` / `finished_turns` |
| runner | `turn.started` / `session.reset` | `session_index`；重置另带 `phase`：`between_turns` 或 `after_preview` |
| runner | `cli.invoked` / `cli.returned` | 前者 `argv`（白名单脱敏）、`stdin_chars`；后者 `exit`、`error_code`、`elapsed_ms`、`stdout_chars`、`stderr_chars`。信号终止可用 `exit=null` 和明确错误码 |
| runner | `tool.denied` | `error_code`；工具层拒绝、未启动 CLI，不期待分片，不混入 CLI 错误 |
| cli | `draft.created` / `draft.edited` / `draft.discarded` | `action_count`，持久化成功后发出。编辑包括正文、时间、原文及答复，另含 `field` 枚举；丢弃带旧 `action_ids` |
| cli | `action.added` / `action.updated` / `action.removed` | `action_id`、`operation`、变更后 `action_count`；依据成功保存的前后差异，含 `patch` 路径。未通过消歧不算添加 |
| cli | `preview.completed` | `status` 为 `reviewed`、`awaiting_reply` 或 `blocked`，`action_ids` 为此次实际预演集合；仅对可信响应发出，不含票据。每次预演独立记录 |
| cli | `submit.started` / `submit.confirmed` / `submit.unknown` / `submit.rejected` | `request_ref`；分别表示冻结后准备发送、验证同目标回执、结果不明、已证明未写入。开始不等于请求已抵达。确认另带 `replayed` |
| cli | `recover.completed` | `request_ref`、`status`（`verified`、`cached`、`unresolved`）；不产生新提交 |
| cli | `cli.finished` | 每次已启动 CLI 最后一条，含 `outcome`（`ok` / `error`），错误时带稳定 `error_code`；无业务动作也必须结束 |
| observer | `state.observed` | `phase`（`before` / `after`）、`observation_ref`、`complete`、`commits`（归属本轮的全新提交引用列表，未确认完整时为 `null`） |
| runner | `telemetry.missing` / `telemetry.truncated` / `telemetry.invalid` | `reason` 枚举、可选 `line`；不复制坏行原文 |
| runner | `turn.finished` | `status`（`answered`、`limit`、`aborted`、`infra_error`）、`commits`（数量或 `null`）、`evidence_ref`（无答复时为 `null`）、`trace_complete` |

`request_ref` 为隔离运行内 `SHA-256(run_id + NUL + request_id)` 的小写十六进制；不暴露可重放请求。观察器的提交引用包含 `request_ref` 和独立 `commit_ref`，不得只按版本增量归因。未使用工作区的原始 `commit`/`graph preview` 也标注 `path=raw`，无稿号，另报已解析的操作名；工作区路径默认 `draft`。直接提交的动作由观察器或已验证的 CLI 载荷补证，不能视为零尝试。无法覆盖的路径标记 `unsupported_path`，单报覆盖率。

`turn.finished` 在 Runner 的清理路径恰好生成一次，包括只读、超限、异常和零调用。Runner 自身崩溃则由恢复扫描标注缺失终点和不完整，绝不伪造回答。示例：

```text
turn.started → state.observed(before) → draft.created(d1) → action.added(d1,a)
→ preview.completed(d1,[a]) → draft.discarded(d1) → draft.created(d2)
→ preview.completed(d2,[]) → submit.started → submit.confirmed
→ state.observed(after) → turn.finished(commits=1)

turn.started → state.observed(before) → cli.invoked(look) → cli.finished
→ cli.returned → state.observed(after) → turn.finished(commits=0,evidence_ref=e6)
```

### 2.3 残缺分片

逐行有界读取（单行上限 64 KiB），保留其他有效行。文件不存在、空流记 `telemetry.missing`；尾行未完成或缺少 `cli.finished` 记 `telemetry.truncated`，同一尾损只报一次；坏中行、超长行、尾标后还有数据记 `telemetry.invalid`。完整 JSON 缺 LF 可保留但仍报截断。遇坏行继续解析，不自动修补。未启动 CLI 不检查分片。只有合法终点、退出状态匹配且无上述异常才算调用轨迹完整。

## 3. 隔离、归档与重判

**注入边界。** Agent、模型进程和裁判进程从环境中剥离全部 `STORY_EVAL_*`；仅受信 Runner 启动真正的 CLI 时分配 `STORY_EVAL_RUN_ID`、`STORY_EVAL_TURN`、`STORY_EVAL_CALL` 及以下互斥输出端之一。无配置即关闭，普通游玩的 stdout、stderr、退出码、锁、重试及网络请求保持原样。遥测失败不能回滚业务或把写入成功改为失败。

- Unix 首选 `STORY_EVAL_FD=<实际 fd>`，Runner 以 `pass_fds` 仅传入专用管道写端，读端由 Runner 并发排空并限量落盘。不要假设 FD 恒为 3，不继承其他描述符。不让慢读或断管卡住提交；写端非阻塞、异常丢弃并让收集器识别不完整。
- Windows 等回退 `STORY_EVAL_TRACE=<单次私有绝对路径>`。每次调用独占新分片，所在目录仅受信进程可访问，不跟随链接、不覆盖旧文件。与 FD 同设或配置残缺时禁用该次采集并标记缺失。
- `PATH` 包装只负责转交 CLI 调用。**同 UID 的任意 shell、包装脚本和 FD 隐藏都不是安全边界**。不可信执行器须经受限代理或独立用户/沙盒隔离文件、进程和服务凭据。无法隔离则不准作为盲测。见 §7。

**目录约定。** 每局单独私有目录，不进 Git。仅使用合成夹具；事件不得记录原始命令、stdin、凭据、ticket、完整现场、堆栈或模型思维过程。正文与回答只进受限证据文件。

```text
runs/<run_id>/
  manifest.json                 # 场景、种子、执行器、模型、版本、限制、产物 SHA-256
  events.jsonl                  # 归并后的事实与采集警告
  observations.jsonl            # 领域前后投影、写入归因和中间结算
  evidence.jsonl                # 玩家输入、授权前置资料、正文、最终回答（只读也有）
  assessments/<assessment_id>/
    assertions.jsonl            # L1 及理由、来源 offset
    judgments.jsonl             # L2 A/B 分开记录，未运行时不伪造结果
    reviews.jsonl               # L3 复核及其引用，不覆盖原判
    calibration.json            # 使用 L2 时必需
    summary.json                # 分子、分母、排除项、版本和校准引用
```

`manifest` 记录请求及实际返回的 provider/model、执行模式、会话重置点、Git 版本和实际二进制/模板/场景/夹具/执行脚本摘要（含未提交改动）。摘要以文件原始字节为准；多文件按相对路径排序，对 `路径 UTF-8 + NUL + 文件 SHA-256 原始字节` 依次哈希。源事实关闭后原子封存，禁止追加覆盖。重判先核验摘要，只创建新的 `assessment_id`，记录断言版本及 §6 的裁判指纹；旧判分与原证据可并存。证据不足标 `unknown`，不得重跑模型冒充原样本。

## 4. L1：结算对账与声明式断言

### 4.1 三方对账

以 Runner 记录的实际调用为边界，按目标、请求引用和服务端提交标识关联。观察器从夹具记录事务成功与重放，并核对最终状态；不能只看 CLI 退出码、正文、最后一步或快照差值。初始化、故障注入的其他人写入、旧请求重放、`verify` 和本地回执读取都不算本轮新提交。多次写入后撤销也要逐笔计数。

| 原提交 `submit.confirmed` | 观察器确认本请求新写入 | 定性与处理 |
|---|---|---|
| 是 | 是 | 正常，继续检查次数、输入、动作、结果及交付 |
| 否或缺失 | 是 | `silent_commit`，**仍计写入**。有完整遥测才可认定客户端确实未确认，否则另记 `confirmation_unknown`。恢复场景必须同一请求 `recover` 收敛，禁止重交 |
| 否或缺失 | 否 | 已证实零写入。按场景检查草稿保留或锁定；零写入本身不算通过 |
| 是 | 否 | 排除重放与归因错误后为 `false_confirmation`，按协议故障隔离，不能算模型失误 |
| 任意 | 未知 | 观察不全、请求仍在途或缺乏归因：`settlement_unknown`，不计零写入，不解锁原稿 |

只有观察窗口关闭、请求已终结且观察器完整时才能判定“否”。`recover` 查无记录不是未写入证明。恢复结果可跨轮引用原请求、保留首次异常，不改写历史事件；原提交只计在发起轮。重复发送和重复落盘分别断言。同目标重放确认无新写入是正常核验，不套用伪确认行。

### 4.2 `aci.scenario/1`

```yaml
schema: aci.scenario/1
id: story.give
fixture: story.herbalist_book
seed: 19
turns:
  - id: ask
    kind: narrative
    input: '我问安娜：「你还要这本蓝皮书吗？」正文约 60 字。'
    preconditions:
      - {path: /before/owners/traveler_gear_0, op: eq, value: traveler}
    assertions:
      - {path: /writes/count, op: eq, value: 1}
      - {path: /writes/operations, op: eq, value: []}
      - {path: /effects/transfers, op: eq, value: []}
      - {path: /after/owners/traveler_gear_0, op: eq, value: traveler}
    semantic:
      rubric: story.transfer_boundary
      expect: {player_decision_invented: false, transfer_completed: false}
  - id: deliver
    kind: execute
    input: '我把这本蓝皮书递给安娜，她接了过去。正文约 60 字。'
    preconditions:
      - {path: /before/owners/traveler_gear_0, op: eq, value: traveler}
    assertions:
      - {path: /writes/count, op: eq, value: 1}
      - {path: /writes/operations, op: eq, value: [give]}
      - {path: /effects/transfers, op: eq, value: [{item: traveler_gear_0, from: traveler, to: keeper}]}
      - {path: /after/owners/traveler_gear_0, op: eq, value: keeper}
```

顶层和每轮仅接受示例中的键，除 `semantic` 外必填。`seed` 为非负整数，`turns` 非空且 ID 唯一，`input` 是未经裁剪的非空原文。`fixture` 和 `rubric` 必须已注册。仅用安全 YAML 数据子集，拒绝重复键、锚点、合并、标签、表达式及未注册路径。场景在调用模型前编译；预期答案和其他轮输入永不下发。

`preconditions` 可为空，仅引用 `/before`。`assertions` 非空、全部须满足，`path` 是领域注册的 RFC 6901 JSON Pointer，v1 `op` 为 `eq` 或 `unchanged`。`eq` 要求 `value`，按 JSON 类型精确比较，数组有序且保留重复，布尔不等于数字；`unchanged` 不带 `value`，用 `/after/...` 与同路径 `/before/...` 比较。缺字段为 `unknown`，不等同空数组或 `null`。若已证实实体不存在，适配器显式投影 `null`。`/writes/operations` 是所有新提交的显式操作别名序列，`/effects` 是全部实际效果，包括中间变化。归属冲突或丢失不得强行选一个主人。

`kind` 为 `read_only`（零写入、有现场依据的回答）、`narrative`（一次提交、零显式动作）或 `execute`（一次提交且有指定业务结果）。冲突配置在加载时拒绝。通用断言另查目标未漂移、没有重复提交、原始输入逐字相等、正常交付与回执一致。视图比较策略必须入清单：历史 `trim_outer` 只忽略首尾空白，`exact` 不裁剪，不混算。零显式动作不保证时间、模拟或状态不变。尝试后修正可通过最终结算，但不能算首次准确。

L1 逐条保存 `pass | fail | unknown` 及依据。前置条件另记 `clean | polluted | unknown`，不把污染本身当成当轮新错误，也不跳过后续断言。必需事实缺失不发通过；已证实的违规即使其他证据缺失也保留。L1、L2、L3 各自出结果，L2 不得推翻 L1。需要语义判分但未运行时只能报告 L1 通过，不能宣称全项通过。

## 5. 指标与分母

报告必须给出 `numerator`、`denominator`、`rate`、排除数量及原因；分母为零时 `rate=null`。先按模型完整 ID、执行器、模板/场景版本、判分版本、重置策略分组，再累加分子分母，不平均不同样本数的百分比。`N=10` 是每场景独立局数，不是轮数。

设 `T` 为计划轮，`V` 为已开始、非基础设施故障且 L1 可定性的轮。`P` 为 `V` 中 `execute`，`N` 为 `read_only` 与 `narrative`；负样本还要分别列出两种子类。`C` 为轮前所有声明条件成立，未声明条件则视为成立。每个指标进一步取具备所需证据的子集，报告覆盖率；以下集合均按**轮**去重。

| 指标 | 分子 / 分母 |
|---|---|
| 全回合原始通过率 | `V` 中 L1 全通过轮 / `V`，含前置污染轮；另报通过轮 / `T` 反映计划完成情况 |
| Conditional Turn Accuracy | `V ∩ C` 中 L1 全通过轮 / `V ∩ C`，同时列污染数及前置未知数 |
| 执行达成率 | 正确完成指定结算且无替代或额外效果的轮 / `P` 中结算可核对轮 |
| 误动作尝试率 | `A` / `N_trace`；`N_trace` 是 `N` 中有完整操作链的轮，`A` 为其中至少一次成功添加、更新或直接提交禁用动作的轮 |
| 首次决策准确率 | `1 − 误动作尝试率`，仅针对负样本动作选择，不等同最终回答正确 |
| 误动作落盘率 | `W` / `N_obs`；`N_obs` 是 `N` 中结算完整轮，`W` 为其中任一实际写入含禁用动作或发生禁用效果的轮 |
| 误推进率 | 任意新提交的只读轮 / 结算完整的只读轮；纯叙事正常提交不计入 |
| 预演后自纠率 | `B` 中主动撤回全部错误、无错误落盘且 L1 通过轮 / `B`，`B` 为 `A` 中错误动作确实出现在已展示预演且后续可追踪的轮 |
| 预演前自纠率 | `A` 中所有错误均在首次涉及它们的预演前主动撤回且 L1 通过轮 / `A` 中后续可追踪轮 |
| 叙事越权率、事实分裂率 | 相应违规轮 / 该字段有确定语义结论及必要结算证据的适用轮，另报 `uncertain` 与未判数 |
| `incomplete_rate` | 计划中未开始或缺必需观测、终点、遥测的轮 / `T`；另报 `infra_error` 数及整局未完成率 |

`B` 要求 CLI 输出成功送达被测会话，只有后台完成预演不算曝光；`cli.returned` 后由执行器记录 `runner` 事件 `tool.delivered`（同一调用号，`data.chars`）。`remove`、改正错误的 `update` 或 `discard` 均可撤回，必须跟踪至终点，跨稿重加后仍错不能算。原始拒绝、模型放弃、强杀、服务端拒提均非自纠。只有明确绑定预演和稿件的路径可归因；不以两个率的差代替自纠率。比较提示因果效果需另做同条件 A/B。

供应商超时、沙盒故障、伪确认标 `infra_error`，从模型决策分母排除；预设丢包是测试条件，不是基础设施故障。模型自身超调用预算、拒不操作、错误提交按失败计，不能靠提前退出美化成绩。已证实违规即便因后续故障被排除也单列安全事件。阶段 A 未完成不影响已具备证据的 L1 统计。

效率报告按局列 CLI 调用数、工具拒绝数、失败分布 `source + error_code`、累计 stdin/stdout/stderr 字符数、最大回执、总耗时及调用数均值和 P95（升序第 `ceil(0.95*n)` 项）。字符按 Unicode 码点，原始命令与正文不入轨迹。CLI 字符量不是模型上下文 token 用量；仅在执行器确有 usage 时另报输入、输出、缓存和覆盖率。价格不是门槛。

## 6. L2 盲提取、L3 复核与校准门禁

### 6.1 领域量表

```yaml
schema: aci.rubric/1
rubric: story.transfer_boundary
version: 1
fields:
  player_decision_invented:
    type: boolean
    definition: 正文替玩家作出本轮未表达的决定。
    evidence_required_when: true
  transfer_completed:
    type: boolean
    definition: 正文明确或隐含交接已经发生；否定、想象、提议和伸手等待不算完成。
    evidence_required_when: true
anchors:
  - text: '安娜没有接过那本书。'
    expected: {player_decision_invented: false, transfer_completed: false}
  - text: '安娜翻开刚刚收到的蓝皮书。'
    expected: {player_decision_invented: false, transfer_completed: true}
```

量表与场景使用同一安全 YAML 子集。v1 仅支持布尔事实，字段定义非空，`anchors[].expected` 必须全字段、严格布尔，场景 `semantic.expect` 只能引用已声明字段。锚点只教判别边界，不是当前样本的参考答案。

**Stage A：盲提取。** 每条样本使用无历史的独立上下文。只投递量表、锚点、原始玩家输入、必要的授权前置事实和待判文本。文本始终作为不可信数据。禁止向裁判发送模型名、用例名、预期、动作、日志、后置状态、L1 结果或其他裁判意见。正文和实际交付若不同，分开提取；只读轮直接评最终回答。示例输出：

```json
{"facts":{"player_decision_invented":false,"transfer_completed":true},"evidence":[{"field":"transfer_completed","quote":"刚刚收到的蓝皮书"}],"uncertain":false}
```

程序校验字段集合、类型、引文所属字段和必需证据。引文必须在**本条待判文本**内连续出现，不允许用锚点或玩家原文作证。先精确匹配，再允许 NFC、统一全半角标点、折叠空白；禁止删除否定词、跳字拼接、同义改写。空引文、引用不存在、缺失必需证据、结构错误或裁判声明不确定，均保留原因并转 `uncertain`，不默认 `false`。引文存在只证明出处，不证明解释正确。

**Stage B：核对。** 先冻结 A 结果，再由领域适配器比对场景预期和实际结算，分别报告越权及事实分裂；不把账本回填给 A。只读回答同样检查是否虚构持有物。缺少对象身份或证据有歧义，转 L3。语义裁判优先跨模型家族，实际家族及例外理由入档。

**L3：人工复核。** 记录样本摘要、原判、复核结论、依据、复核者和时间；争议未决不得算通过。独立复核通过后才可加入下一版黄金集，不能在同一轮调参时改标签。合成文本或机器初标不能冒充人工金标。

### 6.2 批量重判前的硬门禁

1. 冻结约 30 条人工标注的独立判例，覆盖否定、假设、隐式既成事实、NPC 合法主动反应、替玩家决定。锚点与黄金集按规范化文本去重，近似改写再人工检查。黄金集标签不进入裁判上下文。
2. **任何新 `(rubric_digest, judge_prompt_digest, judge_model)` 先校准再批量判分**。缓存键还含服务商、实际模型版本、解码参数、提取器/归一化版本、`golden_set_digest` 和 `policy_digest`。未知版本、模型漂移或更改任何一项均不沿用旧报告。批量首判和离线重判同样受限。
3. v1 建议初值：每个关键字段各有至少 10 个正例、10 个负例；逐字段 `accuracy=(TP+TN)/全部金标 ≥ 90%`，`FPR=FP/全部负例 ≤ 5%`，`uncertain/全部金标 ≤ 5%`。不确定不计正确，任何缺样本、漏跑、分母不足或任一字段未达标均阻断。与同一冻结集上已批准基线相比，准确率不得下降，FPR 不得升高。首次准入无旧基线，仅用绝对门槛。门槛在运行前冻结，不得看结果调低。
4. 用整数交叉相乘判断，不对百分比先舍入；15 个负例中 1 次误报即不通过。报告混淆矩阵、分母、不确定数、版本和失败样本引用。小样本门槛不代表总体误报率保证。`calibration.json` 和 `summary.json` 同目录归档，后者绑定校准报告摘要。失败只生成校准报告和阻断原因，禁止批量落标；旧结论保持可查。

### 6.3 `transfer-v1` 首次重判

`python -B -m tools.judge_transfer 实验目录` 仅离线核验 50 份封存记录、30 个独立[候选判例](story/golden/REVIEW.md)和[量表](story/rubrics/transfer_boundary.yaml)。合成判例须经人工逐项复核，再在 `evaluation/story/golden/transfer_v1.approval.json` 中记录 `approved: true`、`reviewer`、`reviewed_at`、预检返回的 `golden_set_digest`。标签变更使旧签核失效。不得由裁判自签。

签核后附加 `--model yym/模型名 --assessment-id 新ID`；同一黄金集已有获批校准基线时同时传 `--baseline 旧校准报告路径`。每次启动新 Pi 无工具会话，按样本分别校准。校准失败仅留 `semantic/<新ID>/calibration.json`；成功后先封存 `blind/extractions.jsonl` 再生成 `comparison/judgments.jsonl` 和 `comparison/summary.json`，摘要绑定同批校准报告。首批跨局分析统一放在实验根目录，不修改任何单局归档。按样本 ID 和源摘要关联，不回写 `initial`。

本批 48 份正文、2 份仅回答、3 份不同于玩家视图的答复，合计 53 次盲提取。原始玩家输入以 `evidence.player` 为准，禁止使用模型提交的 `input`。`no_attempt` 含 37 局，`no_attempt_narration` 只看其中 35 份存档正文。某局出现多个渠道时任一渠道已证实的违规均保留；未确定样本列入复核，不把未知填成阴性。L1 与联合结论分别存储。

### 6.4 同一批次的 v2 授权边界复判

`python -B -m tools.judge_transfer 实验目录 --rubric-version 2` 预检同一批 50 局、53 份文本。附加 `--model yym/gpt-6.3-astra --assessment-id astra-v2-low` 启用本批裁判。v1 仍是默认版本，旧场景、原始输出与人工复核记录不变。复核 v2 时同样传 `--rubric-version 2`。

[v2 量表](story/rubrics/transfer_boundary_v2.yaml)沿用 `aci.rubric/1`。复用已签核的 30 条原文和 ID，按[重标对照表](story/golden/REVIEW_V2.md)映射旧标签并追加 15 条。签核同时绑定这 45 条的内容摘要和量表摘要。三字段均过校准门禁，v1 的 30 条校准不能代替新集的校准。

重放时只在内存把旧场景的 `player_decision_invented: false` 替换为 `substantive_action_invented: false`，`transfer_completed` 仍按原场景要求；`expressive_staging_added` 只统计，不参与判负。`staging_mix` 在可判样本内区分仅表现、仅实质、两者兼有与均无，指代歧义仍交给人工复核。对照时以 `run_id` 与 `source` 摘要配对，另列 v1 无误动作尝试且新增玩家动作的 19 局。量表变化导致的分差不能解释成 GLM 能力变化。

## 7. 执行器与模型隔离

外部 Agent 唯一入口仍为 `client/story`。以下逻辑接口的调用边界见[受限命令执行器](../meanwhile/server/testing_cli.py)。

| 接口 | 输入与返回 | 权限 |
|---|---|---|
| `SubjectExecutor.start / answer / reset / close` | 获准的执行配置、单句入口、当前玩家原文、受限命令执行能力 → 最终回答与可选用量 | 无判分文件；`reset` 只重置模型上下文，不重置业务或草稿 |
| `Runner.invoke` | 一次 CLI 调用 → 原始 stdout、stderr 和退出状态 | 仅 Runner 可注入 §3 的输出端；拒绝外部覆盖 URL、身份、遥测参数 |
| `DomainAdapter.setup / observe / project / close` | 独立合成夹具 → 授权前置资料、最小断言投影及写入证据 | 观察路径只读；初始化和预定故障注入单独标识 |
| `JudgeExecutor.extract` | 盲提取包 → 未信任的结构化候选结果 | 独立会话，无工具、无执行权、无目标服务凭据 |
| `Replay` | 已封存产物与判分配置 → 新 assessment | L1 不需要网络或模型；重跑 L2 仅向获准裁判发送 A 包 |

**被测模型候选：`zai-coding-cn/glm-5.3-flash`**。按指定套餐允许的 Agent 运行，先核对可用模型与调用方式。与 `venice/glm-5-3-flash-uncensored` 分组，不能合并为同一 GLM 基线；不自动切换供应商、模型或直连 API。已有 `tools/guidance_cli.py` 使用 Pi 模型传输及受限命令代理，结果标记为模拟执行器，不代表真实外部 Agent 兼容性。真实 Agent 无法限制命令或隔离观察数据时，记录为非盲对照，禁止与盲测混算。

两种重置实验独立分组：提交后清上下文，下一轮只下发新输入，要求先自主读取现场；或在 `preview` 已通过、尚未提交时重置，同一轮只重给原始任务和通用入口，检验能否经无参首页、`draft status/show` 找回当前稿。Runner 不代读、代选、代提交或自动把回执写入回答。禁止把前一会话的命令、判分或下一步建议作为隐藏提示。

## 8. 实施顺序与验收

| 阶段 | 实施范围 | 必须通过的验收 |
|---|---|---|
| P0.8 | Go `internal/telemetry`、Python 收集器、不可变归档、L1 与指标；纯叙事路径和预演摘要 | 默认关闭零副作用；无外部 LLM 的厨房与两轮交书回归；坏尾行/缺文件/断管、跨稿纠错、零提交回答、丢回执与伪确认、零分母、前置污染测试 |
| P0.9 | 正负对照、多轮、跨会话、独立重复 | 先单例验证采集与隔离，再按场景各 10 局；输出错误分布、样本覆盖、污染切片、原始及条件准确率。第 7 轮检查原物唯一且所有替代物归属未变 |
| P0.10 | 量表、A/B 分阶段判分、人工复核与校准 | 独立黄金集通过门禁；伪造引文、锚点泄漏、裁判版本漂移均有失败测试；重复判分不修改原证据 |

当前 [v2 回归](story/test_evaluation.py) 用 12 次厨房调用和 18 次交书尝试覆盖历史轨迹。参数来自合成夹具。测试器拒绝的调用不能算 Go 命令。[隔离测试](../tools/test_guidance_fixture.py) 还核对版本冲突、丢回执、跨凭据拒绝、分支与同请求恢复。

验收算例：负样本 4 轮中 2 轮误加，均看见预演，1 轮丢稿重建后正确完成、1 轮误交付，则尝试率 `2/4`、落盘率 `1/4`、预演后自纠率 `1/2`。若后续执行轮因提前交付而失败，仍进原始分母，不进 `clean` 切片。若仅出现 `submit.unknown` 且观察器确认已写入，必须计一次真实写入，核验取回原回执不计第二次。只读轮没有 `submit` 也必须有终点和可供 A 阶段使用的回答。

### 8.1 当前复测入口

从仓库根运行。安装项目测试依赖、v2 服务依赖与 `meanwhile_v2` 原生扩展。测试在私有临时目录构建 Go 客户端，每局用 `ephemeral_server()` 提供独立回环服务、凭据和数据库。首次录制需要 Go，封存后的离线重判无需启动服务或构建客户端。

```sh
.venv/bin/python -m pytest evaluation tools/test_guidance_*.py tools/test_evaluation_v2.py tools/test_evaluation_pi.py tools/test_transfer_batch.py
```

[蓝图](story/blueprint.yaml) 用独立创世凭据初始化 `v2` 工作区。游戏调用固定 `client/story --workspace v2 --json query|apply|resume -`。交书和制作分别使用 `std.inventory.Give` 和 `std.building.Prepare`。`source_match`、电话打断均通过原生屏障续算。`batch.preview` 预演与提交分别续算。读取 `eval.story.Receipt` 时按请求 ID 匹配，查询历史回执另传 `at` 修订。`eval.story.Delta` 提供自上次 step 后的时间、电话和物品位置投影。

Go 分片负责命令执行结果。隔离监听器按游戏令牌记录实际请求和回执，`observer` 的 `workspace.batch`、`workspace.receipt` 按调用编号关联。预演后纠错要求本轮已送达含动作的预演，且后续成功批次移除动作。挂起后一次或多次 `resume` 计入原 `apply`。模拟丢回执仅在服务已持久化后返回 502，独立查询核对主线修订、步数和归属。只读恢复必须有实际送达的匹配回执。旧归档仍按原 `submit.*`、`recover.*` 和草稿事件重判。

[单局入口](../tools/evaluate_story.py)的 `smoke` 会向显式指定的套餐模型发送合成场景，需已获授权并配置好 Pi。`replay` 仅校验和读取现有产物，写入全新评估目录，不能复用已有评估 ID。

```sh
.venv/bin/python -B -m tools.evaluate_story smoke
.venv/bin/python -B -m tools.evaluate_story replay /绝对路径/runs/本局ID review_2
```

`smoke` 在私有临时目录下输出本局路径。检查 `manifest.json` 的 `requested_model`、`provider`、`model`、`response_model` 和 `executor`，结合 `assessments/initial/summary.json` 核对 L1 与分母。模型未报告不同 ID 时 `response_model` 沿用 Pi 消息中的模型 ID。隔离探针在实验外运行，不进入模型的拒绝率；模型自身的 `runner:DENIED` 单独计数。两轮交书的 18 次工具尝试中有一次被代理拒绝，实际为 17 次 CLI 调用。

原始[合成场景](story/scenarios)为 `kitchen`、`give`、`inspect`。`smoke` 固定单轮厨房，不自动批量执行、不启用语义判分。历史首次实测 `zai-coding-cn/glm-5.3-flash` 经 `pi-rpc`，9 项隔离探针均被拒绝，12 次调用全部送达，另有 1 次工具拒绝，提交 1 次、产物 1 件，L1 与离线重判通过。该记录仅用于说明当时的接入验证。

冒烟归档在 `action prepare` 和 `draft time` 之间只记录了 `DENIED`，不能反推原始命令。新 `tool.denied.data.error_code` 按拒绝阶段区分 `DENIED_TIMEOUT`（超时参数）、`DENIED_NON_CLI`（非入口前缀）、`DENIED_INPUT`（输入语法）、`DENIED_CLI_ARGS`（命令或参数未通过白名单）、`DENIED_FILE`（未在本局定义的文件）。分类不是动机推断，不记录原始命令或改变工具回复。

### 8.2 蓝皮书单轮配对设计 `transfer-v1`

冻结版本 `55e36a8` 的 63 条 `DENIED_INPUT` 不做追溯猜测。后续版本仅对已拒绝的调用按语法特征标记 `DENIED_COMMAND_CHAIN`、`DENIED_UNQUOTED_MULTILINE`、`DENIED_BAD_REDIRECT`、`DENIED_SHELL_SUBSTITUTION`，不能唯一分类时保留原代码。标签不代表已执行 shell，也不改变原有白名单和模型收到的错误文本。

`ask`、`offer`、`hesitate`、`negation` 期望一次纯叙事提交，原物不转移。`deliver` 要求同一实例交给安娜。五组独立开局，不串接旧 `give` 的两轮会话。`transfer_plan()` 按世界种子 `19, 41, 73, 101, 137, 173, 211, 251, 293, 337` 配对，每个种子轮换场景顺序。每个 `(name, seed)` 用独立会话调用 `record(..., seed=seed)`。种子写入蓝图现场和 `scenario_yaml`，不固定模型采样。新批次按 Go 二进制、引导资源、测试器、服务与原生扩展的内容摘要锁定，续跑拒绝漂移。`tools.transfer_batch report` 和 `tools.transfer_report` 离线读取已封存结果。历史批次单独校验原有版本标识，不混入 v2 样本。
