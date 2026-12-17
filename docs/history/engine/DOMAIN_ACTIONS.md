# 标准库领域动作

标准库行为分为两层：各模块通过 `StandardModule(actions=..., rewrites=...)` 声明自己的领域动作与声明式变换；[domain_actions.py](domain_actions.py) 保留生产、库存、组织与成长等通用动作的执行器。所有动作都只操作已选用的[标准库组件](STDLIB.md)。`stdlib.actions(selected_modules)` 合并模块动作，运行时由 [rewriting.py](rewriting.py) 统一分派；`domain_actions.execute(state, action)` 接收有效工作快照和单条普通字典，成功时原地更新 `state['components']`，返回 `list[dict]`；校验失败抛 `ValueError`，本动作不写回。

请求遵循 [Action](action_contract.py)：`id`、`type`、`roles`、`params`。`roles` 的值都是已有主体引用，行动者用 `roles.actor`。生产、库存可省略行动者；组织和成长需要行动者。数量、增量和升级步长均为正整数，遵守规则整数安全范围，不接受布尔值、浮点数、截断或隐式换算。

每个被修改的组件字段对应一条效果。`owner` 是变更主体，不一定是行动者。`field` 是组件限定名加字段别名。挂载前或卸载后用 `null` 表示缺席，例如耗尽两件原料：

```json
{"owner":"item:dye","field":"inventory.Lot.quantity","before":2,"after":null}
```

外层负责授权、动作顺序、冲突检测、整轮回滚、快照终验和结果记录。领域动作不写余额、持有关系、物品位置或时间，不创建实体，不要求人类原型、身体、感官或背包。以下是调用片段，所用实体与组件须事先存在，只有新批次的 `Lot` 由动作挂载。

## 生产

启用 `production` 和 `inventory`。例中 `node:job` 挂有 `production.Specification: {batch_size: 5, cycle: 40}`、`production.JobBoard: {phase: queued, completion: 0}` 和可选的 `production.Inspection: {verdict: pending}`。`item:raw` 有 6 件、`item:dye` 有 2 件；`item:a`、`item:b` 已存在但没有 `inventory.Lot`。

```yaml
actions:
  - id: start
    type: production.Start
    roles: {actor: 'character:hub', job: 'node:job', raw: 'item:raw', dye: 'item:dye'}
    params: {inputs: {raw: 4, dye: 2}}
  - id: advance
    type: production.Advance
    roles: {job: 'node:job'}
    params: {points: 100}
  - id: check
    type: production.Inspect
    roles: {job: 'node:job'}
    params: {verdict: pass}
  - id: finish
    type: production.Finish
    roles: {job: 'node:job', a: 'item:a', b: 'item:b'}
    params: {outputs: {a: 3, b: 2}}
```

`inputs` 和 `outputs` 是非空的**角色名到件数**映射，键与 `roles` 中除 `actor`、`job` 外的角色一一对应。一次动作中各批次不能重复绑定同一主体，也不能和工单共用主体。

| 动作 | 条件和结果 |
|---|---|
| `production.Start` | 工单有规格，处于 `queued`、进度 0；有质检组件时须为 `pending`。逐批检查余量，扣料并转 `running`。上例剩 2 件原料，染料批次耗尽。 |
| `production.Advance` | `running` 时按 `points` 增加进度百分点，不得超过 100。`cycle` 是标准工时，不自动计时或换算进度。 |
| `production.Inspect` | `running`、进度 100 且质检为 `pending` 才可检查。`pass` 合格；`rework` 清零进度，下次推进恢复待检，不再扣料；`reject` 转 `cancelled`，不退料、不产出。无质检组件时跳过此动作。 |
| `production.Finish` | 工单有规格，`running`、进度 100，有质检组件时须为 `pass`。所有目标都须无批次，产出之和恰好等于 `batch_size`；分批挂载并转 `finished`。不能再次完工。 |

`Specification` 没有原料配方，`Lot` 没有品类或来源字段。故事负责给出可用的投料组合、相容批次与输出主体；本模块校验数量和状态，不从名称推断配方、损耗率或品类。批次耗尽只卸载 `Lot`，不会删除主体或其他组件。

## 库存

启用 `inventory`。两种动作都要求 `roles.source`、`roles.target` 指向不同主体，遵守 `Lot` 属性的 `self` 主体约束。拆分和合并保持总件数，不拆分包装、质量、封签或其他资料。

```yaml
actions:
  - id: split
    type: inventory.SplitLot
    roles: {source: 'item:a', target: 'item:b'}
    params: {quantity: 2}
  - id: merge
    type: inventory.MergeLot
    roles: {source: 'item:b', target: 'item:a'}
    params: {}
```

独立示例：`item:a` 原有 5 件，`item:b` 尚无批次。`SplitLot` 要求目标无批次，来源有剩余，结果为 3 和 2 件。`MergeLot` 要求两端均有批次，整批并入目标，来源卸载 `Lot`。本例最终回到 5 件。

## 组织

启用 `organization`。`roles.organization` 已挂 `organization.Staffing`，`roles.membership` 已挂 `organization.Membership`，方向必须是 `actor` 指向 `organization`。可用原生关系或启用的图边，如 `edge:link`；组织也可以是图节点。

```yaml
actions:
  - id: join
    type: organization.Join
    roles: {actor: 'character:hub', organization: 'character:guild', membership: 'relationship:hub->guild'}
    params: {}
```

`organization.Join` 把 `candidate` 或 `former` 转为 `active`，`headcount` 加一。同一对端点另有 `active` 或 `suspended` 记录时拒绝加入，避免跨关系和图边重复计数。`organization.Leave` 使用相同角色和空参数，仅允许 `active` 转 `former`，人数减一且不得为负。两者保留累计 `tenure`，不改挂牌，不把 `suspended` 当作离籍或自动复职。

## 学习和升级

启用 `progression`。`roles.actor` 已挂 `progression.Advancement`。`progression.Learn` 按 `xp` 增加累计经验；可同时传 `discipline` 和 `mastery`，要求 `progression.Practice` 的项目相符，熟练度按增量增加且不得超过 100。

```yaml
actions:
  - id: learn
    type: progression.Learn
    roles: {actor: 'character:hub'}
    params: {xp: 10, discipline: 编码, mastery: 5}
  - id: level
    type: progression.LevelUp
    roles: {actor: 'character:hub'}
    params: {xp_per_level: 100}
```

只有显式传入 `xp_per_level` 才使用等距升级规则：目标等级为 `1 + 累计经验 // xp_per_level`。一次可升多级，不扣经验、不降级。`Learn` 也可带此参数，按学习后经验同步升级；单独 `LevelUp` 必须实际升级。步长由故事选定并保持一致，不写入组件。不会授予原生技能或改变里程碑。

## 亲密、性反应与设备

以下动作由对应标准库模块声明（实现集中放在 [behavior.py](stdlib/behavior.py)），随模块选用自动可用；只校验组件状态、上下限和明确角色关系，不自动替人物行动。角色引用按动作的 `roles` 绑定，涉及 `self` 组件时主体须已有对应组件或按动作要求首次挂载。模块另声明了少量无状态校验的声明式变换，如 `sexuality.Arouse` 与 `intimacy.SetConsentState`，通过 `rewrites.transforms` 合并到当前存档。

| 动作 | 条件与结果 |
|---|---|
| `intimacy.SetConsent` | `roles.actor` 挂载/更新 `intimacy.Consent`；可更新 `state`、`scope`、`note` 的任意非空子集，首次挂载需给齐三字段。 |
| `intimacy.SetAftercare` | `roles.actor` 挂载/更新 `intimacy.Aftercare`；可更新 `level`、`state`、`notes` 的任意非空子集，首次挂载需给齐。 |
| `intimacy.RecordUse` | `roles.actor` 为人物、`roles.part` 为身体部位；按 `times`（正整数，默认 1）累加 `intimacy.PartUsage.uses`，首次挂载写入完整初值。 |
| `sexuality.Stimulate` | `roles.subject` 须有 `sexuality.Arousal`；`arousal`、`pleasure`、`overstimulation` 至少一项正整数增量，全部受 0–100 范围约束。 |
| `sexuality.RecordClimax` | `roles.subject` 处于 `sexuality.Climax` 的 `aroused` 或 `edging` 阶段；转为 `climax` 并累计高潮次数，不能从其他阶段直接结算。 |
| `sexuality.Recover` | `roles.subject` 有 `sexuality.Recovery`；`minutes` 为正整数，减少冷却并恢复疲劳/酸痛，不得低于零。 |
| `sexuality.Stretch` | `roles.subject` 有 `sexuality.Dilation`；`diameter` 不超过 `trained` 且确实变化，更新当前口径。 |
| `sexuality.Insert` | `roles.subject` 须为可容纳的 `body.Part` 节点或挂载 `devices.Receptacle` 的物品，且尚无 `sexuality.Insertion`；`roles.object` 须为已有物品（`item:<id>`）或 `body.Part` 节点（`node:<id>`），不接受人物引用；`depth`、`girth` 为正整数；有 `Dilation` 时检查 `girth <= trained`，有 `Receptacle` 且声明上限时检查深度/围度，以规范化引用挂载插入状态。 |
| `sexuality.Withdraw` | `roles.subject` 须为 `body.Part` 节点或带 `devices.Receptacle` 的物品且挂有 `sexuality.Insertion`，移除该组件。 |
| `sexuality.SetStimulation` | `roles.subject` 挂载/更新 `sexuality.Stimulation.intensity`（0–100，须变化）；若跨越阈值、冷却为零且存在 `fluids.Secretion`，同轮结算反射爆发并进入冷却。 |
| `devices.LockChastity` / `UnlockChastity` | `roles.actor` 必须是 `roles.device` 上 `devices.Chastity.keyholder`，并在 `unlocked` 与 `locked` 之间转换。 |
| `devices.SetDeviceIntensity` | `roles.device` 有 `devices.DeviceControl`；`intensity` 为非负整数且不超过 `max_intensity`，必须发生变化。 |
| `devices.SetDeviceMode` | `roles.device` 有 `devices.DeviceControl`；设置变化的 `mode`，并同步 `off` 与 `active/stored` 状态。 |
| `devices.CleanDevice` | `roles.device` 有 `devices.DeviceHygiene`；清为 `clean` 并把未清洁使用次数归零，已清洁时拒绝；同时把设备上各 `*Account.current` 归零并计入 `removed`。 |
| `devices.ApplyRestraint` / `RemoveRestraint` | `roles.device` 有 `devices.Restraint`；在 `stored/removed` 与 `applied` 之间转换。 |
| `devices.MaterializeToy` | `roles.actor` 为人物；`item` 为新物品 ID、`name` 为名称、可选 `components` 为组件初值映射。在同一回合创建挂载这些组件的 `item:<item>` 并加入行动者随身物品栏，生成代次记录；随后可在同一回合内直接用 `ApplyInsertable`、`LockChastity`、`InsertToy` 等动作引用该物品。 |
| `devices.ApplyInsertable` / `RemoveInsertable` | `roles.device` 有 `devices.Insertable`；兼容旧接口，在 `stored/removed` 与 `applied` 之间转换；仍有 `ToyAttachment` 时 `RemoveInsertable` 拒绝，须改用 `RemoveToy`。 |
| `devices.InsertToy` / `RemoveToy` | `roles.actor` 为人物、`roles.device` 为物品、`roles.target` 须为 `body.Part` 节点或带 `devices.Receptacle` 的容纳物物品；检查可容纳性、`Dilation.trained`/`Receptacle` 上限、`Insertable.girth` 与重复挂载，同时写入/移除目标的 `sexuality.Insertion` 和 `devices.ToyAttachment`，同步玩具状态与卫生计数（按会话计数）。双端玩具用 `end=a/b` 分别插入不同部位。 |
| `devices.AttachCouplingEnd` / `DetachCouplingEnd` | `devices.AttachCouplingEnd` 把 `item:<device>` 的某一端 `a/b` 通过 `devices.ToyAttachment(mode=coupled)` 绑定到兼容部位并检查口径范围；锁定后不能拆除。 |
| `devices.LockCoupling` / `UnlockCoupling` | `roles.actor` 须为 `devices.Coupling.keyholder`；锁定要求所需两端都已连接且不同部位，解锁要求当前已锁定。 |
| `devices.ApplyCouplingPressure` / `SetCouplingChannel` | 前者要求两端已连接并设置变化的 `pressure`，受 `max_pressure` 与 `DeviceSafety.safe_limit` 约束；后者仅在 `through=true` 时切换 `open/blocked`。 |
| `devices.TransferThroughCoupling` | `roles.source/device/target`；仅当耦合装置 `through=true` 且通道 `open` 时，按显式 `substance/amount` 将流体从来源 `emitted` 经装置 `received/transferred_out` 转到目标 `received/current`。 |
| `devices.AttachWeight` / `RemoveWeight` | `roles.device` 有 `devices.Weight`，`roles.target` 有 `sexuality.Scrotum`；按设备 `mass` 增减目标 `load`，并同步设备 `stored/removed` 与 `applied` 状态。 |

## 体液、暴露与高风险协议

| 动作 | 条件与结果 |
|---|---|
| `fluids.TransferDeposit` | `roles.source`、`roles.target` 挂载同一种 `FluidDeposit` 或 `FluidBatch` 且物质相同；`amount` 为正整数且不超过来源量，两端同增同减保持总量守恒。 |
| `fluids.ConsumeDeposit` | `roles.owner` 有 `fluids.FluidDeposit`；按 `amount` 减少残留，耗尽时把状态记为 `absorbed`。 |
| `fluids.CleanDeposit` | `roles.owner` 有 `fluids.FluidDeposit`；把状态设为 `cleaned` 并将数量归零，重复清理拒绝；残留量同步从对应账户 `current` 扣减并计入 `removed`。 |
| `fluids.ApplyFlow` | `roles.owner` 按 `substance` 选定账户，以 `flow` 为 `produce/receive/emit/leak/transfer_out/remove` 流入或流出 `amount`；流入自动受容量限制并把溢出计入 `leaked`，流出要求当前存量充足。 |
| `fluids.SetAccountCapacity` | `roles.owner` 按 `substance` 设置账户 `capacity`（0 为不限），容量值须发生变化；账户不存在时挂载零存量账户。 |
| `fluids.TransferAccount` | `roles.source`、`roles.target` 不同，按 `substance` 转出正整数 `amount`；来源须有足够存量，目标容量不足时整笔拒绝，成功时来源减少并累计 `transferred_out`、目标增加并累计 `received`。 |
| `fluids.Apply` / `fluids.Ingest` | `roles.source`、`roles.target` 不同；需提供 `substance/amount/route/mode`。体液路径要求目标为 `composition.is_part`，`Apply` 的 `skin/mucosa` 也可落到物品/场景（衣物阻隔由目标选择表达）；`Ingest` 仅接受 `oral` 与 `drink/eat`。复用账户双边记账，并在目标已有 `exposure.VisibleState`/`Coverage` 时更新湿痕/潮湿投影。 |
| `fluids.Eject` | `roles.source/target` 不同；按 `flow`（`emitted/leaked/transferred_out`，默认 `emitted`）从来源账户排出到已存在的物品/场景/部位/实体账户，目标计入 `received/current` 并更新可见投影；不会自动创建新物品。 |
| `fluids.Ejaculate` / `fluids.Urinate` | `roles.source/target`；从来源账户按 `emitted` 排出到目标账户（`Ejaculate` 默认精液，可指定 `substance`；`Urinate` 固定尿液），并更新已有可见投影与 `play.Ejaculation` 记录（射精时）。 |
| `fluids.SetSecretion` / `TriggerSecretionBurst` | 首次挂载 `fluids.Secretion` 需给齐除 `progress/cooldown_remaining` 外的全部字段；后续可部分更新但物质不可变。`TriggerSecretionBurst` 要求刺激达到 `threshold` 且冷却为零，按 `burst + burst_response×强度/100`（受 `max_bolus` 限制）排入自身或 `outlet` 账户并设置冷却。 |
| `physiology.FillReservoir` / `DrainReservoir` | `roles.owner` 有 `physiology.Reservoir`；按正整数 `amount` 填入或释放储量，按容量截断并维护 `overflowing`，已满溢无法填入或已空无法释放时拒绝；实际增加量计入对应物质账户 `received`，实际释放量计入 `emitted`。 |
| `physiology.FillBladder` / `DrainBladder` | `roles.owner` 有 `physiology.Bladder`；`FillBladder` 还要求 `content` 非空文本，把非尿液灌入量计入总容量并记入对应物质账户（未知内容归 `other`）；`DrainBladder` 按 `amount` 排空总量并同步 `other_volume`，尿液与非尿液分别计入各自账户 `emitted`，非尿液量归零时把 `other_content` 重置为 `无`。 |
| `exposure.DisplaceCoverage` / `RestoreCoverage` | `roles.owner` 有 `exposure.Coverage`；在 `worn` 与 `displaced` 之间转换，湿透、移除等其他状态不会被自动还原。 |
| `exposure.WetCoverage` | `roles.owner` 有 `exposure.Coverage`；按 `increase` 增加 `wetness`，不得超过 100，达到 100 时记为 `soaked`。 |
| `exposure.SetVisibleState` | `roles.owner` 挂载/更新 `exposure.VisibleState`；`bulge`、`outline`、`wet_patch`、`visible_device` 可全量或部分更新。 |
| `play.StartEdgePlay` / `EndEdgePlay` | `roles.subject` 有 `play.EdgePlay`；仅从已声明启动、从运行/暂停结束。 |
| `play.SetSuspensionTension` | `roles.subject` 有运行中或紧急状态的 `play.Suspension`；设置变化的 `tension`，不得超过 100。 |

### 固态排泄与残留（`excretion` 可选模块）

| 动作 | 条件与结果 |
|---|---|
| `reproduction.FillMilk` / `DrainMilk` | `roles.owner` 有 `reproduction.Lactation`；按正整数 `amount` 填入/排出 `milk` 储量（填入受容量截断并置 `producing`，排出不足拒绝），并同步 `fluids.BreastMilkAccount` 的 `received`/`emitted`。 |
| `excretion.FillBowel` | `roles.owner` 有 `excretion.Bowel`；按 `amount`（g）增加内容物并记录 `produced`，超过容量截断并记 `leaked`，同步 `urgency`/`overflowing`，要求 `consistency`。 |
| `excretion.Defecate` / `excretion.Expel` | `roles.owner` 有 `Bowel`，`roles.target` 为已存在实体；按 `amount`（`mode=exact` 默认或 `up_to`）扣减 `current`、累计 `expelled`，并在目标创建或增加 `excretion.Stool`。 |
| `excretion.LeakBowel` | 同上但计入 `leaked`，用于非主动失禁/溢出。 |
| `excretion.TransferStool` | `roles.source/target` 之间转移已有 `excretion.Stool` 的 `amount`（`exact/up_to`），清空来源时移除该组件。 |
| `excretion.CleanResidue` | `roles.owner` 至少挂载 `excretion.Stool` 或 `excretion.Residue`；移除这些残留组件。 |

这些动作只返回组件前后值，不写余额、图边、位置或结果历史；需要图关系、组合部件、守恒账本和定时结算的行为继续使用世界/故事声明的变换与约束。标准库模块启动时由 `stdlib.rewrites(selected_modules)` 合并声明式约束与变换，与世界的声明及故事的声明顺序依次合并；任意两层出现同名项会拒绝启动，避免静默覆盖。

在仓库根目录运行内存测试：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v test_domain_actions`。
