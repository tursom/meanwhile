# Meanwhile Studio 可选 AI 助手

助手只给出普通回合候选稿或检查意见。**不提交回合，不切档，不建分支，不执行创世操作。** 未配置时仍可在 Studio 手工录入、预演。配置模型不会主动发送数据，只有点击发送才会请求。

已绑定 [Agent Runtime](ASSISTANT_RUNTIME.md) 的档走独立的[确认执行](#确认执行)流程。以下普通模型配置不会授予正式语义推理权限。

## 服务端配置

仅在启动 Story Engine Server 的进程中设置以下变量，不要放进前端的 `VITE_*` 或请求体。默认关闭。示例为本机无鉴权的 OpenAI 兼容服务：

```sh
export STORY_ASSISTANT_BASE_URL=http://127.0.0.1:8080/v1
export STORY_ASSISTANT_MODEL=local-model
```

- `STORY_ASSISTANT_BASE_URL`：必填，API 根地址（含所需的 `/v1`），会追加 `/chat/completions`。只允许 HTTPS，`127.0.0.1`、`localhost`、`[::1]` 也可用 HTTP。不在地址中放用户名、密码、查询参数、片段或密钥。
- `STORY_ASSISTANT_MODEL`：必填，上游的模型 ID。需要支持非流式 Chat Completions，能按提示在 `choices[0].message.content` 中返回单个 JSON 对象。
- `STORY_ASSISTANT_API_KEY`：可选，由服务器的密钥管理机制注入。仅用作上游 Bearer 认证；留空不附认证头。不回退到 `OPENAI_API_KEY`、其他平台配置或浏览器令牌。不会把服务配置交给前端。

请使用可信模型，并限制谁能使用 Studio。模型方能看到**本次要求、完整草稿（含玩家原文）、本分支的结构化局部资料**（可能含私密人物档案、世界书、感知、近期剧情、记忆及状态），以及动作目录、试算事实、相关导演任务、中断原因、检查结论等。不会上传数据库、整份快照、版本令牌、游标或 HTTP 请求头。服务端拦截常见凭据格式和模型密钥，但不能识别所有秘密；不要在档案或草稿中填写真实凭据。上游留存与收费由部署者确认。玩家视角只隐藏界面中的幕后内容，不是数据访问控制，浏览器仍会收到候选稿。

上游请求不使用代理、重定向、Cookie 或工具，不执行模型建议的命令，不自动重试。每次连接及套接字操作超时 60 秒；单次模型输入数据与 HTTP 响应各限 512 KiB，草稿输入与模型 JSON 结果各限 128 KiB。停止等待会丢弃迟到的结果，已发出的模型请求仍可能完成并计费。

## 接口

将 `story_server.assistant.router` 挂到 `/api/v1`，沿用 Studio 管理接口鉴权，并从写入变更通知中排除 `/assist`。请求 `POST /api/v1/saves/{name}/branches/{branch}/assist`，例如：

```json
{
  "version": "0123456789abcdef",
  "regenerate": false,
  "mode": "partial",
  "field": "narration",
  "instruction": "保留停顿，别替我回答。",
  "draft": {"input": "我望向门口。", "minutes": 1}
}
```

`version` 取同档同分支、相同 `regenerate` 模式的 Studio 或 context 版本。重新生成时必须传原始 `draft.input`，使用父节点上下文。`instruction` 最多 4096 字，不替换玩家输入。只接受已定义的请求字段，不能传模型地址、密钥或工具。返回保留相同的 `version`。

| mode | 输出及约束 |
| --- | --- |
| `full`（默认） | `{version, draft}`，完整主持，原文固定，模型拟定分钟数、正文和必要操作。可只提供 `draft.input`。 |
| `partial` | `{version, draft}`，替换指定的完整顶层字段，其他字段保留，按需另补缺少的导演答复。`field` 可选 `narration`（默认）、`changes`、`payments`、`routes`、`schedule`、`graph`。沿用草稿分钟数，未填按 0 预演；校验临时正文不会写回。 |
| `check` | `{version, report}`，引擎预演结论和模型一致性意见。可以检查未完成的草稿，不返回修改稿。 |

引擎生成 [DraftView 和 TrialView](../engine/draft_projection.py)。已填的时间和行动固定；按需一次规划缺失字段，先试算时间边界与行动，再写正文并复验。原生[导演任务](../engine/SIMULATION.md#用户-agent-推演)可提前补答或随正文回答，不得覆盖人工答复。中断时不执行终点操作。模型调用不持引擎锁，返回后重验版本。`building/1` 使用专用流程。预演不能替代人的审阅。

世界书 `narrative.Lore.data.stages` 可选，例如 `stages: [plan, review]` 只在普通助手规划和检查时投递该条，`narrate` 表示正文阶段。默认三个阶段都投递。仍须满足本档激活条件；此标签不控制 CLI 世界书可见性，不是权限边界。领域资料只放进数据通道，不会改变系统指令。

未配置或配置无效返回 `503`，版本冲突 `409`，数据不合法 `400/422`，超限 `413`，模型异常 `502/504`。不会把上游错误正文、引擎私有校验详情或认证头返回给客户端。失败后草稿不变，不会自动重试或转调其他入口。

## 确认执行

部署方通过 [TurnBinding.assemble](turn_binding.py) 显式装配，再用 `binding.start(db, state)` 在全新、已初始化表结构的存档里同时创建世界和图程序。返回的 `save_id` 用于 `story_server.turn_execution.install(save_id, binding)`；每次服务启动重新注册，同一进程 `install(save_id, None)` 停用。普通建档、旧档和导入档不会自动获得授权。仅在受信宿主代码中调用这些函数，不提供通过 HTTP 上传契约、部署证明或程序的入口。

```python
binding = TurnBinding.assemble(
    assembly, packages, bindings=mounts, authority=live_access, host=host,
    policies=reducers_by_ref, ref='my_policy@1', plan=plan,
    project=project, validate=validate, render=render,
)
```

`mounts` 是双端批准的 `compiler.checker.Bindings`；`live_access` 每次提供独立校验的 `Access`。`host` 是带部署证明的 `runtime.host.Host`。`policies` 用版本化契约名索引 `runtime.tasks.Contract`。`plan(controlled_id, intent, outcomes)` 只从已核验原生输入构造允许的命令；`project(read_scope)` 返回最小事实；`render(intent, facts)` 纯函数生成正文，设为 `None` 则必须恰有一个 L1 正文来源。`validate(intent, facts, narration)` 必须明确返回 `True`。适配函数和投影规则改变须更换 `ref` 并重新装配。参见[离线集成测试](test_turn_execution.py)，其中的测试审批、固定答复和能力证明不可用于生产。

1. Studio 读取 `catalog.operations.assistant.execution`。绑定档统一使用 `POST /assist`，传 `{version, execution:true, mode:"full", draft:{input, minutes, actions}}`。分钟默认 0，行动可省略。只返回 `requires_execution` 和规范化 `intent` 或 `blocked`；没有正文和私有任务数据。未注册宿主时不可退回普通助手。
2. 用户确认后，向同一分支 `POST /turn-executions` 发送 `{version, request_id, intent}`。需管理权限。正式推理可能计费；成功直接发布并返回回合回执，不能再提交一次。相同 ID 同请求复用成功回执。结果不明先查 `GET /studio/receipts/{request_id}`；恢复原请求可能再次产生模型费用。
3. 首版仅支持已恢复的热档、同步执行、单次准备和原生行动。原生导演缺答、中断、形态推进、世界构建和直接重新生成不走正式入口；重生成需先显式从父节点分叉。绑定档的普通 `turns` 和 CLI `commit` 不能跳过正式判断。

### 发生点取证（可选）

部署方在 `TurnBinding.assemble` 提供 `sample=...` 时，`plan` 的第三个参数改为有序的私有样本列表，其他参数不变。该模式参与绑定摘要；变更采样策略或端点仍须更换 `ref`。不提供时保持旧摘要和原 `outcomes` 接口。HTTP 请求不得携带采样器、样本或程序命令。

- `sample(point, kind, receipt)` 是部署方受信纯函数。它在私有候选图上同步执行，可能多次运行，也可能随后整批失败。不能访问外部服务、修改存档、调用模型或保留现场对象。结果为 `None` 时跳过，返回 JSON 对象时加入 `{kind, id, at, value}`。只有整个试算成功且没有未决原生事项时才会执行 `plan`。
- `action` 的 `receipt` 包含原始动作类型 `action` 和实际 `outcome`，同值重复调用仍有独立身份。`scene_task`、`timer` 在定时写入执行处提供目标、代次、任务和前后值；定时动作只作为 `action`。`environment` 提供显式场景环境编辑的逐字段前后差异，按场景和字段排序，以定时执行之后为基线。不把未变化的环境补丁、正文、历史或玩家原文当作新事实。
- [NativeFacts](../engine/native_facts.py) 提供当时的 `point.generation(ref)` 和 `point.sound(actor, listener)`。后者只查本地接收者的原生声音路径，不授予观察站转发、人物识别或语言理解。取证使用完整原生图，受试算记录器上限约束。样本不会加到 HTTP 回执；原生动作参数仍属于原有回执，不能把请求本身作为角色私密通道。
- 正式回合在同一基线核对试算、样本与命令，并在 `timeline.play` 后、`PreparedTurn.publish` 前复核实际回执和样本。发生漂移时世界、程序、请求回执一起回滚。未启用该功能时不额外取证。

例：[Hearing](../engine/domains/speech.py) 与[正式 HTTP 测试](test_spoken_turn.py) 对应一位指定发言者和一位本地听者。新档用 `say_transform()` 声明 `speech.Say`，动作要求 `actor` 位于 `room`，参数 `words` 只填一次。绑定 `sample=channel.sample, plan=channel.plan`，通道的域、槽和路由索引取自已批准的编译报告和制品。示例只接收含指定受控者发言的回合，专用 `bandwidth` 表示本次听辨精度，不可拿来覆盖其他程序持有的注意力预算。

## 前端与测试

`admin/frontend/src/studio/Assistant.tsx` 导出 `Assistant`，`base` 如 `/saves/demo/branches/main`，由 `../api` 的 `request` 加 `/api/v1`。编辑者查看候选后点“采用草稿”才调用 `onDraft`；`player` 模式仅用 `full`，直接交给 `onDraft`，不展示草稿、检查意见或原始错误。外层负责预演和独立确认提交。换分支、版本、重新生成模式、视角或草稿时，旧结果失效。

在仓库根目录运行 `admin/.venv/bin/python -B -m unittest -v story_server.test_assistant story_server.test_turn_execution`。测试使用临时 SQLite 档、本地请求和模拟提供者，不需要真实模型或现有存档。
