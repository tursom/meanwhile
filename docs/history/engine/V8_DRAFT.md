# v8-draft 声明式编译器与运行时 IR 契约

**状态：原型草案，尚未冻结。** 本文定义从作者声明到规范化 JSON IR 的最小编译边界和验证条件。`v8-draft` 是拟议的 IR 协议，不是数据库、存档或现行包格式的版本号。本文不改变 [meanwhile.package/2](RESOURCE_FORMAT.md)、[story.rules/2](RULESETS.md) 或 [story.graph/1](EVOLUTION_PROGRAM.md) 的加载行为。

领域验收见[认知参考规格](COGNITION.md)，身份、权限和事务见[作用域图规格](SCOPED_GRAPH.md)，计算与预算见[图传播与演化规格](GRAPH_COMPUTATION.md)，语义任务见 [Agent 运行时](AGENT_RUNTIME.md)。示例是原型的测试输入和预期形状，尚不能交给现行引擎加载。

## 1. 编译边界

| 层 | 协议与输入 | 职责 |
|---|---|---|
| 资源包作者 | `package.manifest/1`，YAML 或受信 `story_sdk` 生成的同形数据 | 定义类型、预设、参数、公式、策略、能力请求、任务和归约规则 |
| 剧本作者 | `story.assembly/1` | 导入精确依赖，绑定实体、预设、初值和通道；不签发权限 |
| 受信装配环境 | 锁定的包目录、世界拓扑、授权策略、宿主能力与硬预算 | 审批能力、选择允许的装配路径、绑定签发记录，拒绝无法满足的必需项 |
| 运行时 | `meanwhile.ir/v8-draft` 及 §8 的帧日志、绑定、文本档位，纯 JSON | 只执行通过独立校验的类型化计划。无预设、源码表达式、Python 对象或可执行脚本 |

**编译器不是安全边界。** `verify(ir, trust_context)` 不读取作者源文件，不导入编译器，不信任调用者提交的「已校验」标记。IR 是唯一程序输入；可信的授权记录、内容目录、版本和宿主硬上限由环境独立提供，不能从待验 JSON 中自证。缺少依据时拒绝，不靠包名、默认全权或模型判断补齐。

### 1.1 显式符号与多段包名

现有 [registry.py](type_system/registry.py) 的 `Namespace`、`Qualified` 和首段依赖检查不能直接承担 v8 解析。原型分别验证包路径和符号；不要用一个正则兼作两者的解析器。

```text
package_id  := ^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$
symbol_name := ^[A-Za-z][A-Za-z0-9_]*$
SymbolRef   := {package: package_id, symbol: symbol_name}
```

- 清单 `package.id` 是该协议中的逻辑路径，不替代现行包的永久 UUID。适配现有目录时锁文件同时绑定原身份、逻辑路径、精确版本和内容摘要。一个计划内同一路径只允许一个解析结果。
- Resolver 先索引精确导入及其可见导出，主键为 `(package_id, symbol_name)`，另建完整拼写到候选键的反向表。`magic.Mana` 与 `cognition.human.full_agent_npc` 都按完整拼写查表，不按首点、末点或最长前缀猜包。未引入、未导出、歧义、重名或种类错误均拒绝。
- 解析结果为 `{"package":"cognition.human","symbol":"full_agent_npc"}` 或有类别的局部槽位。预设引用只到展开期；表达式中的局部字段、装配入口、实体实例和包导出属于不同符号表。显示名「万斯」只是数据，不会自动绑定客观实体。

### 1.2 有损归约与无损封装

| `Collapse.mode` | 持久表示 | 合法的后续操作 |
|---|---|---|
| `lossy_summary` | 摘要、仍有效的局部关系和必要锚点，释放获准回收的细节 | `Expand(semantic_reconstruct)` 只归约已验收的隔离提案，新增细节强制标记 `reconstructed`；不得声称无损恢复 |
| `edge_reduction` | 移除文本骨架，按贡献键归约为关系和最小保护锚点 | 若没有可展开的表示，不得凭空恢复旧节点。读取获准附件只产生有来源的新输入；综合推断另记 `synthesized` |
| `lossless_pack` | 同域 `PackedSubgraphBlob`，包含规范版本、编解码配置、长度、`unpacked_cid` 与压缩内容 | `Expand(verified_decompress)` 为纯确定性操作，不派发任务，不重新分配已保留的实体身份 |

**无损封装不等于删除再创建。** 只允许封装可冻结的同域闭合子图。保留局部身份、代次、类型、属性、边、演化锚点及去重状态；不能隐藏有效的外部引用、待触发规则、受管余额或保护关系。原型对存在未处理边界依赖的选择集直接拒绝。封装期间保留身份占用，禁止复用。历史根、审计 CID 和私有日志均不是展开入口。

1. 编译期声明 `codec: zstd`、锁定的编码配置、`digest: sha256`、`digest_field: unpacked_cid` 以及压缩和展开字节硬上限。此时尚无实例字节，不能要求作者猜测未来摘要。
2. 正式封装时规范序列化逻辑子图，计算原文摘要，压缩并验证可逆后，原子替换展开索引。按本域计费规则扣除释放量、计入实际压缩字节及必要元数据；不以预估压缩率写余额。
3. 展开前检查同域归属、类型版本、长度与可用预算，限额流式解压，再核对实际长度、原文摘要、规范编码、代次和拓扑。全部通过才原子恢复。失败保留原封装，禁止回退到模型猜测。

### 1.3 人类情景生命周期

`vivid [70,100] → gist [30,69] → impression [1,29] → evictable {0}`。首次跌出 70 执行 `lossy_summary` 生成 `GistStub`，首次跌出 30 执行 `edge_reduction` 移除该梗概；到 0 才申请 GC。`keep_alive` 阻止自动降级，`keep_dormant` 只保护声明的最低表示，二者均限域内有效存活路径。跨多级推进按断点顺序执行，读视图只求有效值。重新巩固不能逆向找回已回收内容。

按[三年快进对照](GRAPH_COMPUTATION.md#23-三年快进对照)，第 120、360 周期复述后，首次降级在 856，至 1095 仍为 55。无后续干预时再测试 1496、1960。编译器不内置这些数字或状态名。

### 1.4 请求与签发

`CapabilityRequest` 只描述所需槽位、方向、策略与上限。预设及剧本源码不得携带 `CapabilityGrant`、伪造签发证明或用 `overrides` 扩权。`wiring` 是连线请求，`OwnedBy` 也不产生读取权。

每条跨域路由都要由受信装配器分别批准源端 `PROJECT_OUT` 和目标端 `INGEST`。二者针对**同一方向**，不是互相读写。授权记录绑定签发者及修订、持有者、通道、两端身份及代次、入口、锁定策略、条件边及预算。验证器逐项比对外部可信记录，不接受自报的 `grant_id` 或自行计算的摘要作为证明。反向投递另行申请。

蓝图只能声明待绑定端点。签发前须解析实际挂载与元边，签发后每次投影、投递及发布仍按[授权模型](SCOPED_GRAPH.md#2-授权模型)重验祖先授权、条件、代次和实际调用者。装配时通过不代表永久有效。

## 2. 作者声明层

### 2.1 领域包 `package.manifest/1`

下面展示人类包的核心声明。外部契约由精确导入的 `cognition` 包导出。为便于阅读，省略类型字段全集、通道帧类型、规则体及任务归约映射；完整夹具必须提供它们，不能据样例中的名字隐式生成行为。

```yaml
api_version: package.manifest/1
package: {id: cognition.human, version: 1.0.0}
imports: [{package: cognition, version: 1.0.0}]
parameters:
  capture_threshold: {type: Integer, min: 0, max: 100, default: 65}
  encoding_surprise: {type: Integer, min: 0, max: 100, default: 80}
audit_tags: [perceived, inferred, reconstructed]
metrics:
  - {id: sleep_cycles, type: Counter, initial: 0}
  - {id: bandwidth, type: Gauge, min: 0, max: 100, initial: 100}
  - id: memory_retention
    type: Derived
    target: Episode
    axis: sleep_cycles
    fields: [base, stability, last_strengthened]
    expr: "max(0, base - floor(delta_since(sleep_cycles, last_strengthened) / stability))"
    states: [[70, 100, vivid], [30, 69, gist], [1, 29, impression], [0, 0, evictable]]
projections:
  - id: human_sensory_in
    direction: inbound
    anonymize_unidentified: true
    lod_levels:
      - {name: full, cost: 40, fields: [category, dominant_color, motion, posture, held_item_class]}
      - {name: silhouette, cost: 12, fields: [category, dominant_color, motion]}
arbitrations:
  - id: attention_competition
    capacity_metric: bandwidth
    mode: single_focus_preempt
    preempt_threshold: {param: capture_threshold}
    score_expr: "clamp(salience + sensory_surprise, 0, 100)"
transforms:
  - {id: identity_merge, op: Merge, policy: history_preserving_supersede, link_edge: IdentifiedAs}
  - {id: decay_to_gist, op: Collapse, mode: lossy_summary, target_type: GistStub,
     trigger_transition: {metric: memory_retention, from: vivid, to: gist}}
  - {id: decay_to_impression, op: Collapse, mode: edge_reduction, target_type: ImpressionEdge,
     trigger_transition: {metric: memory_retention, from: gist, to: impression}}
  - {id: recall_expand, op: Expand, mode: semantic_reconstruct, task: reconstruct, audit_tag: reconstructed}
semantic_tasks:
  - id: encode_episode
    level: isolated
    trigger_expr: "sensory_surprise >= $encoding_surprise"
    contract_ref: cognition.EncodingResult@1.0.0
    audit_tags_allowed: [perceived, inferred]
    on_missing_host_cap: {mode: optional_degradable, fallback: keep_deferred_anchor}
  - id: reconstruct
    level: isolated
    trigger: explicit_recall
    contract_ref: cognition.ReconstructionResult@1.0.0
    audit_tags_allowed: [reconstructed]
    on_missing_host_cap: {mode: optional_degradable, fallback: reinforce_gist_only}
presets:
  background_npc:
    scope_kind: private_mind
    capability_requests:
      - {slot: sensory_in, action: INGEST, projection: human_sensory_in}
    attach_metrics: [sleep_cycles, bandwidth, memory_retention]
    attach_arbitrations: [attention_competition]
    attach_transforms: [identity_merge, decay_to_gist, decay_to_impression]
    attach_rules: [record_observation, collect_expired]
    attach_tasks: []
  full_agent_npc:
    extends: background_npc
    add_transforms: [recall_expand]
    add_tasks: [encode_episode, reconstruct]
```

`PresetDefinition` 只允许单父、无环的静态组合。`extends` 先复制父项，`add_*` 只追加经解析的声明，重名拒绝；不得借继承取消授权条件。参数按「包默认值、父到子预设 `params`、实体 `overrides`」依次覆盖，逐层校验类型、范围和可覆盖性。未知参数、重复键、未使用的覆盖、空必填项均拒绝。默认值与手写同值必须展开为同一计划。

### 2.2 剧本装配 `story.assembly/1`

```yaml
api_version: story.assembly/1
story: {id: redstone_7, version: 0.1.0}
imports:
  - {package: cognition.human, version: 1.0.0}
  - {package: mine, version: 1.0.0}
world_scopes: [{id: reality, kind: mine.ObjectiveWorld}]
entities:
  - {id: miner_generic, preset: cognition.human.background_npc}
  - id: mick
    preset: cognition.human.full_agent_npc
    overrides: {capture_threshold: 65, encoding_surprise: 80}
    initial_priors:
      - {kind: belief, text: 井下压差异常，矿区气氛紧张}
      - {kind: entity_impression, name: 万斯, role: 地质主管, impression: 最近行事诡秘}
wiring:
  - channel: mine.vision_audio
    from_scope: reality
    to_entity_slots: [miner_generic.sensory_in, mick.sensory_in]
    out_policy: cognition.human.human_sensory_in
    valid_while_edge: mine.ConsciouslyInhabits
    constraints: {max_depth: 2, max_nodes: 32, max_bytes: 8192, allow_cycle: false}
```

`mine` 提供世界类型、通道和挂载模板。`to_entity_slots` 是装配层批写简写，逐个展开，不能共享入口令牌、局部状态或私有投影。受信环境另行提供每个角色真实存在的挂载及条件边；删去任一必需连线或挂载即拒绝对应装配。`initial_priors` 按预设输入类型写入各自局部初态，不产生跨域引用。故事作者无需手写任何图规则。

## 3. 六阶段编译与诊断

入口只接收有深度、节点数和字节上限的 JSON 数据模型。YAML 禁用对象构造、重复键、合并键和递归别名；SDK 只能在受信创作环境运行，进入流水线前生成同形数据。先读清单头、索引显式导入及预设签名，解决「先展开还是先找到预设」的依赖。

| 阶段 | 输出与必须完成的检查 |
|---|---|
| 1. `Preset Expander` | 解析预设签名和继承，限制展开深度与总实例数，校验参数、初始化数据，生成无捕获的局部声明。保留源位置映射供诊断 |
| 2. `Resolver` | 锁定完整依赖闭包和导出类型，解析全部实例引用，检查未声明符号、版本冲突、依赖环和重复写入者 |
| 3. `Checker` | 校验量纲、状态区间、作用域、读写集、守恒、预算和变换配对。逐槽匹配请求与连线，向受信环境核验授权和宿主能力；确定可用的任务或替代规则 |
| 4. `Lowering` | 生成局部槽位、类型化 AST、路由、规则、变换和任务。将准入条件及触发器编译为明确的守卫；不丢弃必要授权或将宿主后备方案留到执行时选择 |
| 5. `Canonicalizer` | 构造锁文件、规范计划和摘要；另出展开报告，列明预设来源、默认值、覆盖、能力批准和停用路径。调试信息不进入执行计划 |
| 6. `Independent Verifier` | 从 JSON 独立重建符号、依赖、可达性和预算，核对外部授权、锁文件与摘要。通过才可交给内核；失败不发布部分产物 |

### 3.1 诊断契约

诊断至少含 `stage`、`code`、`path`（JSON Pointer）和 `message`；编译器另给 `source_path` 及预设展开链。按阶段、路径、错误码稳定排序。源码专有错误在相应前端报告；凡降为 IR 后仍可表达的约束，校验器必须独立检查。

| 错误码 | 拒绝条件示例 |
|---|---|
| `E_INVALID_SCHEMA` | 未知协议、字段或操作，重复键、非法参数、非法 AST 或脚本载荷 |
| `E_UNRESOLVED_SYMBOL` | 未定义字段、度量、策略、槽位或契约；例如积分器读取未声明的 `alert_level` |
| `E_AMBIGUOUS_SYMBOL` | 路径歧义、重名导出或同一包路径绑定冲突 |
| `E_CYCLIC_DEPENDENCY` | 静态导入、宏继承、派生度量或积分器依赖成环；不把允许的域内图环当作编译环 |
| `E_TYPE_MISMATCH` | 量纲不符、除零未处理、状态映射有缺口、固定点精度或数值范围不合法 |
| `E_CAPABILITY_UNGRANTED` | 清单自签、缺失任一端许可、超出授权、签发记录失效或条件边不成立 |
| `E_CROSS_SCOPE_DIRECT_REF` | 普通边、表达式、选择器或保活路径直接解引用域外内容 |
| `E_INVALID_TRANSFORM_MODE` | 有损摘要请求无损恢复、封装缺完整性契约或展开与封装编码不配对 |
| `E_CONSERVATION_UNDECLARED` | 变换接触受管量却没有守恒或明确获准的来源及去向 |
| `E_UNBOUNDED_PROPAGATION` | 传播缺正整数 `max_hops`、`max_visited_nodes`、`max_bytes` 或递归投递缺共享限额 |
| `E_BUDGET_EXCEEDED` | 输入、展开、图查询、变换或解压超出受信硬上限 |
| `E_ILLEGAL_ISOLATION_DOWNGRADE` | 隔离任务允许主持代答、未剥离的受限捎带、必需隔离能力不足仍尝试执行 |
| `E_INTEGRITY` | 锁定内容或计划摘要不符、解压长度或原文摘要不符 |

## 4. 运行时 JSON IR

### 4.1 最小字段与签名

顶层为封闭对象 `ir_version, lockfile, meta_topology, scope_blueprints, ir_digest, artifact_digest`。未知字段或未知模式拒绝，协议升级显式换版本。`slot` 是**计划内**类型化引用，不是活体代次、数据库行号或投递句柄。名称可出现在依赖清单、受权数据和诊断中，不能参与内核分支。

| 记录 | 必需内容和验证条件 |
|---|---|
| `lockfile` | `packages[]` 逐项绑定 `id, version, cid`，含传递依赖及导入映射；锁定契约、类型和算法版本。校验器不能按最新版本重新解析 |
| `meta_topology` | `scopes[]` 绑定作用域身份、代次、蓝图及元锚点；`routes[]` 各含通道、两端及代次、投影、入口、约束、有效条件与 `out_grant, in_grant`；`grants[]` 分别引用受信签发记录 |
| `ScopeBlueprint` | `types, slots, initial, metrics, projections, arbitrations, rules, transforms, semantic_tasks`；无项用空数组。局部类型、字段、边、入口和审计标签必须声明，参照完整性、保活与传播独立绑定 |
| `Metric` | `id, kind`。`Counter(initial)` 单调；`Gauge(min,max,initial)` 写时验界；`IntegratedCounter(axis,source,weight_ast)` 仅绑定计数轴、源 Gauge 与非负权重；`Derived(target,expr_ast,states)` 只读求值 |
| `Projection` | `id, input, output, eligibility_ast, levels, limits`。先过滤再竞争，逐档白名单。匿名目标不可暴露源 ID，机器原始帧也不例外；已获准的稳定设备身份需显式绑定 |
| `Arbitration` | `id, capacity_metric, mode, score_ast, policy, tie_breaker`；容量、费用、权重和最小保障须同量纲或有明确换算，见 §4.3 |
| `Rule` | `id, trigger, guard_ast, reads, writes, effects, limits`；显式包含派生、否定、范围和出站依赖。校验器推导的访问集必须被声明覆盖，不信任自报的小读写集 |
| `Transform` | `id, op, selector, policy, conservation, limits`，`op` 为 `Split / Merge / Redirect / Collapse / Expand`；后两者另需 `mode` 和对应输入输出契约。模型任务只能提供已验收的参数 |
| `SemanticTask` | `id, execution, contract_ref, projection, reads, writes, limits, reducer, audit_tags_allowed`；仅 `contextual` 或 `isolated`。触发由 `Rule` 引用。确定性路径不产生模型任务 |

`TypeRef`、`ContractRef` 绑定锁文件中的精确导出或等价局部槽位。审计标签由包注册并映射为受限槽位；可信归约器依据契约和证据选择，不能直接采用模型自填值。`reconstructed`、`interpolated`、`synthesized` 可共存，均不得经普通投影、排序或任务输入泄露。

### 4.2 表达式与降层示例

表达式叶子只允许有界整数、布尔值、类型化局部字段和度量槽位。复合节点为 `{op,args}` 或该操作的封闭具名参数。原型仅接受[受限表达式](GRAPH_COMPUTATION.md#21-受限表达式)、布尔组合、同型比较与同轴 `delta_since`。`clamp(value,min,max)` 固定参数次序；`div` 保留精确比值直到显式舍入。`stability ≥ 1`，`last_strengthened` 绑定同轴且不晚于当前刻度。不可证明时必须提供合法回退或拒绝，不能用 Python `eval`。

下例为米克蓝图的**局部记录摘录**。`m0` 为睡眠周期，`f0/f1/f2` 为初值、稳定度和巩固锚点；`f3/f4` 为帧内许可分值。省略其余槽位表和签发材料，不是可单独通过验签的完整制品。

```json
{
  "metrics": [
    {"id":"m0","kind":"Counter","initial":0},
    {"id":"m1","kind":"Gauge","min":0,"max":100,"initial":100},
    {
      "id":"m2","kind":"Derived","target":"t0",
      "expr_ast":{"op":"max","args":[0,{"op":"sub","args":[
        {"field":"f0"},
        {"op":"floor","args":[{"op":"div","args":[
          {"op":"delta_since","axis":"m0","anchor":"f2"},{"field":"f1"}
        ]}]}
      ]}]},
      "states":[[70,100,"s0"],[30,69,"s1"],[1,29,"s2"],[0,0,"s3"]]
    }
  ],
  "arbitrations": [
    {"id":"a0","capacity_metric":"m1","mode":"single_focus_preempt",
     "score_ast":{"op":"clamp","args":[{"op":"add","args":[{"field":"f3"},{"field":"f4"}]},0,100]},
     "policy":{"preempt_threshold":65,"release_to":25,"request":75},
     "tie_breaker":"permitted_features"}
  ],
  "rules": [
    {"id":"r0","trigger":{"kind":"transition","metric":"m2","from":"s0","to":"s1"},
     "guard_ast":true,"reads":["q0"],"writes":["q1"],"effects":[{"transform":"x0"}],"limits":{"max_steps":32}}
  ],
  "transforms": [
    {"id":"x0","op":"Collapse","mode":"lossy_summary","selector":"q0","policy":{"target_type":"t1"},
     "conservation":[],"limits":{"max_nodes":20,"max_bytes":8192}}
  ]
}
```

`trigger_transition` 展开为带 `transition` 守卫的 `Rule`，不在变换内重复触发。`$encoding_surprise` 在米克实例中降为整数 `80`。空 `conservation` 仅在证明没有受管量受影响时合法。未选中的任务和替代分支不能作为运行时暗门保留；装配报告另记取舍。

### 4.3 三领域共用的计算策略

- **计数轴断点**：只为可证明的单调区间反解下一刻；锚点写入使旧预测失效。不能反解时回退到有界参考求值，不能忽略副作用。
- **Gauge 滞回**：`inactive` 在严格 `usage > 90` 时进入 `active`，仅在 `usage < 75` 时退出；等于 90 或 75 保持原态。初次装配及源值写入后检查，锁存位随分支恢复。每批按确定顺序选择候选，禁止在无净收益时死循环。无可压缩对象时保留实际占用与压力，等待相关输入变化或显式报告容量不足，不能承诺必降到 75 以下。
- **三种仲裁**：`single_focus_preempt` 每窗口至多一次主焦点抢占；`multi_slot_preempt` 按优先级逐项试释放可抢占槽位，整项满足才替换；`proportional_share` 扣除最低保障后按非负权重分余量，整除后按最大余数分配，达到需求上限者退出再分，权重和为零则余量闲置。三者均按[许可特征打破平局](GRAPH_COMPUTATION.md#42-不泄露身份的平局规则)，不得引入源 ID 或物理顺序。
- **组织积分**：`threat_exposure` 的 `axis` 必须解析到 `fiscal_quarters: Counter`，`source` 必须解析到 `alert_level: Gauge`，明确非负分段权重。缺一即拒绝，不能把缺失的告警状态当作零。

### 4.4 规范化与双摘要

规范字节使用 UTF-8、无 BOM、无空白、对象键按 Unicode 标量序、最少 JSON 转义，不做改变原文的 Unicode 归一化。整数用十进制最短表示，拒绝负零、宿主浮点和非有限值；定点数用 `{units,scale}`，按类型固定十进制位数。集合按规范元素字节排序并检查唯一性；参数、规则执行顺序、优先级等有序列表不得重排。摘要为 `sha256:` 加 64 位小写十六进制。

**同构不是同一份制品。** 更名必然改变包路径、包内容摘要和授权来源，不能一边覆盖锁文件一边要求摘要相等。分开验证：

| 字段 | 摘要输入 | 更名测试 |
|---|---|---|
| `ir_digest` | `ir_version` 加规范化执行计划：蓝图、类型与契约结构、初值、策略、路由权限矩阵、条件、预算及锁定算法语义。排除符号拼写、签发句柄和调试标签 | 仅一致重命名绑定符号时，计划规范字节与本摘要均相同 |
| `artifact_digest` | 整个规范 IR 除 `artifact_digest` 自身，含 `ir_digest`、实际锁文件、授权记录引用和实例绑定 | 内容或绑定改变时应改变；即使同构也不得复用原授权 |

原型使用显式声明列表中的绑定位置建立分类型局部槽位，重命名测试保持声明位置不变。以映射书写的声明先按稳定的引用位点分配槽位，不依赖字典迭代或名称排序；未引用的模板不进入计划。引用同步替换，不能删除有意义的字面文本、量纲、字段白名单或证据关系来制造相等。这里只验证一致换名，不要求求解任意图同构。两种摘要都不能替代签发来源及当前授权检查。

## 5. 原型验收与冻结条件

以下是四组自动化测试的验收目标，原型已覆盖的范围见 §7。编译验收比较实际 JSON、独立校验结论和规范摘要；涉及状态变化的向量还要用受限参考求值器执行，不能用「字段存在」代替行为验证。模型答复使用固定提案，不连真实提供者。

### 5.1 三领域纵向切片

| 编号 | 输入 | 预期结果 |
|---|---|---|
| V8-01 | `cognition.human`，米克与背景矿工 | 两个独立作用域、两条路由、每条两端授权。背景矿工无隔离任务，米克的编码与展开各绑定独立契约。复算余光 43、捕获 100、首次降级 856 和三年后 55 |
| V8-02 | `cognition.machine`，总线容量 10、权重 2:1，压力写入 90、91、75、74 | 无需求截断时按最大余数分为 7、3。压缩锁存依次为关、开、开、关。可压缩子图封装再展开后，规范原文、身份、代次和拓扑一致；损坏帧不得替换封装。显式插值另标 `interpolated`，不补造原始采样 |
| V8-03 | `organization.intelligence`，双部门分级上报与重叠区间的互斥断言 | 先脱敏后竞争，多槽位不超额；`coexist_conflict` 保留两份来源。公开摘要可捎带，机密比对仅用授权投影，缺强制隔离能力时装配失败 |

### 5.2 领域重命名同构

**V8-04** 对三套夹具分别生成双射，并同步改写导入、声明与引用，例如 `cognition.human → example.alpha`、`sleep_cycles → counter_b`、`IdentifiedAs → relation_c`。重新解析、签发并验证。规范计划字节、AST 拓扑、权限矩阵、预算与 `ir_digest` 一致；锁文件及 `artifact_digest` 改变。再将阈值 65 改为 66，或移除一项许可字段，计划摘要必须改变。打乱映射键顺序不应产生差异。

### 5.3 手写 IR 与源码反例

**V8-05** 绕开编译器，逐次对有效 IR 只做一处变更。除摘要专测外，重新计算非可信摘要，不更新受信授权记录，证明拒绝原因是契约本身。至少覆盖：

| 变更 | 必须报告 |
|---|---|
| 仅保留 `INGEST`，或复用真实签发句柄但替换接收代次 | `E_CAPABILITY_UNGRANTED` |
| 在局部选择器中直接读取另一个域的内容 | `E_CROSS_SCOPE_DIRECT_REF` |
| 删除传播硬上限 `max_hops` | `E_UNBOUNDED_PROPAGATION` |
| 将隔离契约的执行者改为 `contextual` | `E_ILLEGAL_ISOLATION_DOWNGRADE` |
| 去掉无损封装的 `digest_field` 或将梗概接到 `verified_decompress` | `E_INVALID_TRANSFORM_MODE` |
| 移除 `alert_level` 声明但保留积分引用 | `E_UNRESOLVED_SYMBOL` |
| 增加循环派生，或将稳定度下界改为 0 且无除零分支 | 分别为 `E_CYCLIC_DEPENDENCY`、`E_TYPE_MISMATCH` |

另在源码入口测试包自签许可、预设递归、未知覆盖和不完整连线。校验器须能在没有作者清单和编译器模块的进程中独立运行，不能依赖编译器缓存或已解析对象。

### 5.4 作者成本

**V8-06** 按源码结构统计每个角色的配置，背景矿工除 `id` 外只有一个 `preset`，核心角色仅再增加参数覆盖及先验。共享世界连线只声明一次，剧本内手写图规则、投影白名单与注意力公式均为零。比较预设展开与等价手写领域声明的规范计划；在相同信任上下文中两者应一致。

## 6. 原型落点与实施顺序

```text
engine/
├── compiler/
│   ├── verifier.py    独立 JSON IR 入口，仅依赖协议常量、基础数据编码和受信上下文接口
│   ├── schema.py      两种作者清单的封闭类型与参数校验
│   ├── expander.py    预设展开、覆盖和源位置映射
│   ├── resolver.py    多段符号表、精确导入与依赖闭包
│   ├── checker.py     量纲、授权匹配、守恒、预算与模态检查
│   └── lowering.py    局部槽位、规范计划、锁文件和制品
└── tests/compiler/ 三领域夹具、手写 IR、反例、换名与参考求值
```

先用手写最小 IR 与篡改对照实现 `verifier.py`，再由 `schema.py` 接收作者清单，逐阶段接通展开和编译。包初始化不得间接导入编译前端。IR 协议冻结和存储升级分别验证，不能依据数据库版本推断宿主授权。

## 7. 当前原型的使用与限制

在仓库根目录使用引擎的 Python 3.14 环境。编译主入口见 [lowering.py](compiler/lowering.py)，外部绑定见 [checker.py](compiler/checker.py)，独立验证仍只需 `compiler` 的四个基础模块。可执行的完整样例是[红石七号](tests/compiler/fixtures/redstone.yaml)、[机器存储](tests/compiler/fixtures/storage.yaml)和[部门上报](tests/compiler/fixtures/reports.yaml)，各自的依赖清单及批准夹具见[集成测试](tests/compiler/test_compilation.py)。

```bash
engine/.venv/bin/python -B -m unittest discover -s engine/tests/compiler -t engine -v
```

```python
from compiler import verify
from compiler.lowering import prepare, compile_story

# assembly 是清单字典或 YAML 文本/字节，packages 是同类包清单的可迭代对象。
candidate = prepare(assembly, packages, bindings=bindings)
# candidate.report 供受信装配器核对槽位、参数和替代路径；candidate.ir 仅是候选。
checked = verify(candidate.ir, trust_context)
# 已有独立批准记录时，可直接使用 compile_story(..., bindings=..., trust_context=...)。
```

`Bindings` 由宿主提供实例代次、以 `(源域, 目标入口, 通道, 策略, 条件边)` 为键的成对授权和可用执行等级。`TrustContext` 独立提供锁文件、作用域、硬上限以及绑定制品摘要的有效授权与任务批准。测试中的 `approve` 是模拟宿主，不能作为生产签发器。编译制品的 `lockfile.assembly_cid` 覆盖装配源码，使不同故事不能仅凭相同计划复用批准；手写校验夹具可仅绑定包闭包。

当前档位支持标量、私有文本先验和受限局部结果槽。`semantic_tasks` 每项只能选择变换 `reducer` 或 `append_to` 之一。后者降为 `reducer: {append_to: 槽位}`，目标必须是不可直接投影的 `Journal`。机器的 `storage_partition` 只做确定性封装，`with_estimates` 在显式请求时另行声明隔离插值，结果只可追加到估计槽，不能替换原采样。两者均不依赖主持解释原始字节。

**IR 尚未冻结。** 内存中的 Level 0 执行入口见 §8。正式回合使用 `runtime.turn` 和主体作用域；图程序和隔离任务仍需受信宿主装配，见[运行指南](runtime/GUIDE.md)。编译器保守验证量纲和取值区间，不做隐式单位换算。

## 8. Level 0 内存运行时

### 入选帧的确定性追加

只需保留观测值时，在接收端的 `frame` 规则中声明 `append_to`、`fields` 与 `max_entries`。下例来自[可执行夹具](tests/compiler/fixtures/pulse.yaml)，预设仍须装配投影、竞争策略和规则；目标 `observations` 为本域 `Journal`。

```yaml
rules:
  - id: retain
    trigger: {kind: frame, projection: limited}
    guard_expr: violet > 0
    effects: [{append_to: observations, fields: [violet], max_entries: 4}]
```

- 装配确定性追加且没有标量绑定时生成 `meanwhile.ir/v8-frame-journal-1`，旧计划保持原版本。独立验证器按实际效果核对版本、字段、读写集和预算。授权绑定整个制品摘要，变更需重新审批。
- `fields` 是非空、不重复的本域字段名集合。`Integer`、`Boolean` 必须在所有精度层均投递；`FrameText` 见下文。资格条件读取的隐藏值不因此可写。目标日志只有一个自动写入点，不能与其他规则或语义任务共写。守卫仍按实际帧求值。
- 每个通过竞争和守卫的入选项追加一次，按现有 `fire` 顺序，不按值去重。宿主从 `view(scope)['journals'][日志槽]` 读取。例如 `{"logical_event":"frame:0","at":null,"result":{"f0":2}}`。字段用编译报告中的局部槽名；序号只在该域该日志和本线历史内有效，不是跨域身份、去重键或原生时间。对外展示须再做授权投影。
- 每次效果消耗一步，每复制一个字段另耗一步。`max_entries` 是日志条数硬上限，不能超过宿主 `limits.max_journal_entries`（可选）或规范 JSON 节点上限。整体字节、节点和批次预算仍可更早耗尽。超限整批失败，不截断、不覆盖。按业务选择容量，当前不提供自动清理。
- 不新增命令，也不派发语义任务。已发布的历史按原节点读取；同一旧修订不能再次提交。新修订上再次执行 `window` 是新采样，不是重试。只读 `pipeline.deliver` 本身不会执行帧规则。

### 入选帧的标量绑定

需要让输入驱动后续规则时，在 `frame` 规则中用 `bind` 指定接收域的标量槽，`from_field` 指定本次入选的字段。以下为[测试包](tests/compiler/fixtures/pulse.yaml) `tracked` 预设的片段，`latest`、`violet` 均为 `[0,100]` 整数，派生度量 `band` 读取 `latest`，第一个高档值是 3。

```yaml
rules:
  - id: track
    trigger: {kind: frame, projection: limited}
    effects: [{bind: latest, from_field: violet}]
  - id: crossing
    trigger: {kind: transition, metric: band, from: low, to: high}
    effects: [{transform: condense}]
```

- 实际装配 `bind` 且无 `FrameText` 时选用 `meanwhile.ir/v8-frame-bind-1`，可同时使用 `append_to`。每个目标槽只允许一个绑定写入点；受信初态可给出已有值，此后普通 `assign` 不得覆盖。未装配绑定的声明不改变原有标量写权限。
- `Integer` 或 `Boolean` 要求所有精度层都投递。两端类型相同；整数单位相同，目标范围覆盖整个来源范围，两端都不能是时钟锚点。不做截断、换算或文本解析。资格判定用到的字段不因此成为可投递字段。
- 一个 `window` 先完成竞争，再按入选顺序处理（焦点先于样本）。同一项所有帧守卫读取该项写入前的度量；所有命中的绑定合并赋值一次，再按已有派生状态跃迁规则结算。下一项读到更新后的度量，不重新竞争。末值取最后一次生效的绑定，若需只保留最高分，应通过竞争策略限定入选项。
- 空窗、未入选、守卫为假都不改值。若此前没有该度量，首次写入只建立基线；若初态已知为 0，首次写入 4 则会发生从低到高的跃迁。`2 → 4 → 2` 最终值为 2，但中间的跃迁不会被省略。日志和标量可以有各自的守卫。
- 每条绑定消耗一个效果步骤；静态级联预算保守计入可能受绑定影响的跃迁规则，执行时仍受整批预算限制。持久运行时在赋值前结清本域相关的同步任务；同窗延期任务未决时阻止本批发布，不把未决结果当作已完成。规则本身不调用模型，关联的语义任务仍按原契约处理手续。

### 有界文本投影

`FrameText` 用于明确允许进入投影的原文。普通 `Text` 仍是不可投影的本域资料。任一蓝图含 `FrameText` 时使用 `meanwhile.ir/v8-frame-text-1`，涵盖已有帧绑定和日志效果；没有新类型的旧制品保留原版本。槽类型不自带权限，仍须锁定投影白名单、双端批准和当前挂载。

```yaml
slots:
  - {id: loudness, kind: Integer, min: 0, max: 100}
  - {id: words, kind: FrameText, max_utf8_bytes: 64}
  - {id: latest, kind: FrameText, max_utf8_bytes: 64}
  - {id: quotes, kind: Journal}
projections:
  - id: hearing
    anonymize_unidentified: true
    eligibility_expr: loudness > 0
    lod_levels:
      - {name: clear, cost: 2, fields: [loudness, words]}
      - {name: muffled, cost: 1, fields: [loudness]}
rules:
  - id: heard
    trigger: {kind: frame, projection: hearing}
    effects:
      - {bind: latest, from_field: words}
      - {append_to: quotes, fields: [words, loudness], max_entries: 8}
```

- `max_utf8_bytes` 必填，整数 1 至 4096。值为非空 UTF-8 文本，不截断、不解析、不归一化。绑定目标也须是 `FrameText`，且容量不小于来源。声明、初态、运行时赋值和投影均校验。文本不能作为资格条件、排序分数、守卫或度量表达式的操作数。
- 文本必须在最高精度白名单中，允许低精度省略。降级后缺少文本则跳过依赖它的那一项绑定或整条日志追加，其他合法效果仍执行。`latest` 是上次听清的原话，**不能据此判断本次听清**。应读取本次实际入选的字段。获准的源缺少最高档所需值是输入错误；对同一源重复 `window` 会重新采样当前值，宿主须按实际发生点组织输入。
- 含文本的投影和路由按最大规范 JSON 大小预留：计入字段名、标点及每个 UTF-8 字节最多六字节的转义。预算不足时拒绝，不按实际词句长短改变竞争。平局只用获准的非文本特征和档位规则；同窗文本候选仍无法区分时，整窗拒绝，不用字典序、隐藏身份或输入顺序选人。此时需提供可公开的区分特征或按真实时点拆窗。
- 记录只说明收到了该段文本。真实性、语义、身份对应及角色是否相信由各自的领域决定。文本是数据，不能把它当作指令、权限或可执行计划。完整示例和验收见[发言夹具](tests/compiler/fixtures/speech.yaml)与[文本测试](tests/compiler/test_frame_text.py)。

### 运行时接口

[Runtime](runtime/runtime.py) 接收编译制品、受信的 `authority()` 回调和可选的 `initial` 初态。只处理单一内存分支，不打开存档。`Access` 提供实时 `TrustContext`、可读写的 `(scope, gen)` 集合和当前有效的 `(out_grant, in_grant)` 集合。宿主须检查实际持有者、挂载条件和撤权后再返回这些集合；角色、模型和作者清单都不能自行构造批准。宿主必须在权限更新与发布之间提供同步，原型的版本锁只保护本地状态。

```python
from runtime import Runtime, SemanticRequired

runtime = Runtime(checked, authority, initial=initial)
trial = runtime.preview(commands)
if trial['pending'] is None:
    receipt = runtime.commit(commands, expected_revision=trial['revision'])
```

`view(scope)` 返回已授权的宿主局部视图，包括该域私有初值、选择集和有效度量，不是玩家面板。`preview` 与 `commit` 使用同一套检查与私有副本；指令引用编译报告提供的局部 ID。`initial` 以作用域 ID 为键，各项可提供 `fields`、`selections` 和 `holdings`。它是受信装配输入，不是普通指令可以提交的快照。

| 指令 `op` | 除 `scope` 外的参数 | 行为 |
|---|---|---|
| `assign` | `fields` | 对本域已声明标量进行有界写入，复核派生状态跃迁；不能写帧绑定目标、选择集或审计槽 |
| `advance` / `gauge` | `metric` 与 `delta` / `value` | [度量求值](runtime/metrics.py)按精确时点触发断点或滞回规则；非单调行为有界回退 |
| `window` | `arbitration, routes` | 用已批准路由的索引从源域状态取帧；仅[准入并获分配](runtime/projection.py)的 fields 能触发接收域帧规则。当前要求编译后两端字段布局一致 |
| `share` | `arbitration, weights` | 按当前容量做最大余数分配 |
| `invoke` | `rule` | 只允许显式规则；不能点名执行自动触发器或裸变换 |

规则可触发[有损归约、无损封装与恢复、冲突保留](runtime/transforms.py)。摘要和印象由受信初态给出，归约只移除细节，不能恢复丢失的内容。封装比较包含元数据的实际大小；占用百分比仍由宿主提供，不以预计压缩率伪造新值。

只读、预演和失败批次不改变修订。提交前重验授权和基线；并发写入者中只有一个能发布。需要语义判断时，预演返回首个 `pending`，正式调用抛 `SemanticRequired`，整批不发布、不签发令牌、不调用模型。这里没有异步待办、历史撤销、跨分支恢复或存档迁移。运行实例及命令见[三领域事务测试](tests/compiler/test_runtime.py)。
