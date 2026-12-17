# 标准库：按世界或故事选用领域数据

[渐进式建模](PROGRESSIVE_MODELING.md)已支持五种 `modeling` 预设、衣着简写、局部细化和换鞋动作。它与下列模块选择分开，不授予能力。

`stdlib` 决定本档**可用的定义**。原型的 `capabilities` 决定人物有哪些原生字段，`components` 决定哪个主体实际有哪组附加值。例如启用 `economy` 可以给展品挂标价，不会给任何人开户；`economy.Wallet` 才提供 `cash`，支付仍走 `payments`。

## 配置与挂载

在 `worlds/<世界>/world.yaml` 或 `stories/<故事>.yaml` 顶层选模块。故事显式给出的列表替换世界列表，不做追加。两处均未指定时用[默认列表](stdlib/__init__.py)；`stdlib: []` 只保留基础定义，不选择可选模块。不要把标准库名写进 `type_packages`，也不要列出 `core` 或 `std`。

```yaml
# 世界片段：默认启用性/亲密内容模块；body、excretion、环境、组织、成长和生产按需加入。
stdlib: [anatomy, biology, cognition, devices, economy, equipment, exposure, fluids, inventory,
         intimacy, perception, physiology, play, psychology, reproduction, sexuality, social,
         spatial, body, environment, excretion, organization, progression, production]
```

模块名不能重复。`anatomy` 需要同时列出 `inventory`，`perception` 需要同时列出 `spatial`。选用已有原型或类型包时也要覆盖其依赖。默认清单已包含 `devices`、`exposure`、`fluids`、`intimacy`、`physiology`、`play`、`reproduction`、`sexuality` 等性/亲密内容模块；`body`、`environment`、`excretion`、`organization`、`progression`、`production` 按需选用。旧存档的 `definitions.stdlib` 保持原固定清单，不会自动追加新默认模块，需要时手动导入或迁移。除下文十八个领域外，`anatomy`（手、姿势和表情）、`biology`（身体）、`psychology`（心理）、`social`（关系与亲密状态）、`spatial`（地图、位置和路线）的原生字段见[类型与组件](TYPES.md#实体原型)。选模块与把所需能力授予具体实例是两个步骤。

```yaml
# 故事片段：独立的最小工坊示例。假设已在 cast 声明 apprentice，使用 core.Entity。
stdlib: [economy, progression, production]
starts:
  开工:
    components:
      character:apprentice:
        progression.Advancement: {level: 1, xp: 0}
        economy.Bargaining: {side: buy, limit: 40}
      world:
        production.JobBoard: {phase: running, completion: 25}
```

此处看板挂在 `world`，所有观察者都能看到。只让在场者看见时，启用 `spatial`，改挂在已有 `scene:工坊ID` 上。首次挂载要提供组件的所有字段，后续可部分更新。以下是回合顶层片段，不放在 `changes` 里：

```yaml
components:
  character:apprentice:
    progression.Advancement: {xp: {increase: 10}}
    economy.Bargaining: null
  world:
    production.JobBoard: {completion: 50}
```

这里 `null` 移除整个议价组件，不表示某个必填值未知。只需要单条属性时，也可在支持扩展的主体上复用，例如物品的 `extensions: {sticker: {property: economy.price, value: 40}}`。不要再写类型、可见性或标签，也不必为同一事实同时挂组件和扩展。用 `client/story types describe economy.PriceTag`、`client/story types usages economy.price` 核对本档定义。

## 读表与类型限制

下面按命名空间列出[十八个数据包](stdlib/)。数据定义位于各自的同名文件，如 [inventory.py](stdlib/inventory.py)；可执行的标准动作集中在 [behavior.py](stdlib/behavior.py)，由模块通过 `StandardModule(actions=...)` 声明。需要声明式约束或变换时，模块也可在 `StandardModule(rewrites=...)` 中提供带自身命名空间的 `constraints`、`transforms` 等条目。表内省略当前模块前缀，例如 `inventory.Package` 的 `mass` 绑定 `inventory.mass`，值类型是 `inventory.Kilograms`。组件实例只写 `mass` 的值。每行的受众适用于整行字段。

| 受众 | 对玩家视角的含义 |
|---|---|
| `observable` | 主体在观察范围内才呈现。应只写确实可见的信息，如挂牌价、外观或看板。 |
| `self` | 组件可挂人物、物品或组合部件；仅本人、物品持有人或部件归属者可读。物品换手后可见者会变，个人判断应挂人物。 |
| `endpoints` | 只挂关系或图边，仅允许两端查看，还要满足关系或边本身的可见条件。 |
| `hidden` | 后台资料，不进入观察者面板；不是加密或访问控制。 |

整数不接受布尔值、浮点数或数字字符串。百分数均为 **0 到 100 的整数**，不带 `%`。表中「只设」指允许替换值，不接受 `increase`、`decrease`；枚举、文本和十进制也只能替换。其他整数、百分数和耐久当前值支持正整数增减，手动更新越界会报错。`core.Text` 要求非空白、最多 256 字符。枚举区分大小写。

十进制写成带引号的字符串，如 `"0.125"`、`"2"`，不用指数、前导零或单位后缀。组件数据本身不会自行换算、传播、触发规则或检查字段间的业务约定；需要显式行为时调用所属模块声明的动作或声明式变换。声明了 `StandardModule(time=...)` 的模块会在普通回合按实际经过分钟自动结算，例如下文的 `physiology`；管理操作、读档和零分钟设定调整不会回放历史时间。外层仍负责授权、同意边界和整轮校验。

### economy · 报价与议价

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `PriceTag` | `price: QuoteAmount` 非负整数，只设，按世界约定的计价单位；`pricing: Pricing` 为 `fixed` 一口价、`negotiable` 可议、`auction` 拍卖起价 | `observable` |
| `Promotion` | `discount: Discount` 减去的百分数，只设；20 表示减价 20%，不是两折 | `observable` |
| `Bargaining` | `side: TradeSide` 为 `buy` 或 `sell`；`limit: QuoteAmount` 分别表示买方最高出价或卖方最低接受价 | `self` |

标价、促销和底线相互独立，不自动产生折后价、成交或余额变更。

### inventory · 包装与批量

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Package` | `mass: Kilograms` 包装标示毛重（kg）；`volume: Litres` 包装外部占用体积（L） | `observable` |
| `Container` | `load_limit: Kilograms` 额定载重；`capacity: Litres` 标称内部容积。两种度量均非负，最多三位小数 | `observable` |
| `Lot` | `quantity: Quantity` 同一批物品的件数，整数 ≥ 1；耗尽时移除该记录 | `self` |
| `Seal` | `seal: SealState` 为 `intact` 完好、`broken` 已破、`resealed` 重封 | `observable` |

批量用于无需分别追踪的同类物品。独立物品的持有仍看 `inventory`，容器嵌套看物品 `location`。标称容量不限制取放，封签不等于锁。

### equipment · 穿戴规格与损耗

设计提案（尚未实现）：[衣物标准库与基础衣橱](CLOTHING.md)定义穿戴和观察机制；[基础清单](CLOTHING_CATALOG.md)列出 220 款和 16 套搭配，其中 40 款鞋靴可选用[鞋履模块](FOOTWEAR.md)；可选[成人亲密衣橱](INTIMATE_WARDROBE.md)另含 80 款和 27 套搭配。

成人故事可独立启用[穿搭吸引](CLOTHING.md#穿搭吸引)（提案）：按观察者所见和个人偏好结算针对特定对象的短时欲望，不要求加载成人亲密衣橱。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Cut` | `slot: Slot` 适穿部位 `head/torso/legs/feet/hands/back/accessory`；`layer: Layer` 设计层 `inner/middle/outer` | `observable` |
| `Exterior` | `wear: Wear` 外观 `pristine` 如新、`scuffed` 擦花、`worn` 磨旧、`damaged` 破损 | `observable` |
| `Condition` | `durability: Durability` 耐久资源，如 `{current: 6, capacity: 10}`。容量为正整数，当前值是 0 到容量之间的整数 | `self` |

`Durability` 的类型默认容量为 100，实例仍须写两个值，可自定容量。规格不表示已穿上，外观不推导耐久；`outfit`、`hands` 仍由原生能力维护。

### cognition · 主观判断

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Appraisal` | `basis: Evidence` 依据为 `direct` 亲历、`reported` 转述、`inferred` 推断、`assumed` 假定；`confidence: Confidence` 主观确信百分数 | `self` |
| `Recall` | `cue: core.Text` 唤起回忆的线索；`clarity: RecallQuality` 为 `fragmentary` 碎片、`partial` 部分、`clear` 清晰 | `self` |
| `Workload` | `load: MentalLoad` 当前认知负荷百分数，越高越繁忙 | `self` |

以人物当前正在评估或回忆的事项为准。确信不等于真实，清晰不等于准确。不新增 `knowledge`、`intentions`、`skills` 或事件记忆。

### perception · 采样与校准

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Reading` | `channel: Channel` 为 `sight/sound/smell/taste/touch/signal`；`quality: SignalQuality` 为 `faint` 微弱、`noisy` 有干扰、`clear` 清晰 | `self` |
| `Telemetry` | `latency: LatencyMs` 报告延迟，非负整数毫秒，只设 | `self` |
| `Calibration` | `false_alarm` 无目标时误报、`miss` 有目标时漏报，均为 `ErrorRate` 百分数，只设。分母不同，无需相加为 100 | `hidden` |

这些信息既不产生观测，也不授权读取其他实例。现场范围仍取决于 `perception.Local`、`perception.Network` 和直接授权的 `observation_sources`。

### environment · 局地环境

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Wind` | `origin: CompassPoint` 风从 `N/NE/E/SE/S/SW/W/NW` 吹来；`speed: WindSpeed` 非负十进制 m/s，最多一位小数 | `observable` |
| `Visibility` | `distance: VisibilityMetres` 目视能见距离，非负整数米，只设 | `observable` |
| `Ground` | `surface: SurfaceState` 地表为 `dry/damp/wet/muddy/icy/snowy` | `observable` |

风向不明时可单独复用 `environment.speed`。能见度不会开放跨场景视野，风速不改变声味传播。场景原有的温湿度、光照、声音和气味仍填 `scenes.<ID>.environment`。

### organization · 组织与成员

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Badge` | `unit: core.Text` 挂牌部门；`title: core.Text` 挂牌职衔，仅代表展示内容 | `observable` |
| `Membership` | `status: MemberStatus` 为 `candidate` 候选、`active` 在籍、`suspended` 暂停、`former` 离籍；`tenure: TenureDays` 累计在籍天数，非负整数 | `endpoints` |
| `Staffing` | `headcount: Headcount` 实际人数，非负整数 | `hidden` |

例如在已存在的 `relationship:apprentice->guild` 上挂 `organization.Membership`。原生关系需要 `social` 和两端的 `social.Relations`。也可用已有图边。挂牌不赋予成员资格、权限或实际职务。

### progression · 成长与练习

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Advancement` | `level: Level` 等级，整数 ≥ 1；`xp: Experience` 累计经验，非负整数 | `self` |
| `Practice` | `discipline: core.Text` 当前练习项目；`mastery: Mastery` 熟练百分数 | `self` |
| `Milestone` | `goal: core.Text` 当前里程碑；`stage: MilestoneState` 为 `locked` 未解锁、`available` 可开始、`active` 进行中、`achieved` 已达成 | `self` |

不设经验曲线；增长经验不会自动升级、学会技能或解锁目标。

### production · 工序与质检

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Specification` | `batch_size: BatchSize` 计划每批产量（件）；`cycle: CycleMinutes` 每批标准工时（分钟）。均为正整数，只设 | `hidden` |
| `JobBoard` | `phase: Phase` 看板状态 `queued/running/paused/finished/cancelled`；`completion: Completion` 公示完成百分数 | `observable` |
| `Inspection` | `verdict: Verdict` 内部结论为 `pending` 待检、`pass` 合格、`rework` 返工、`reject` 不合格 | `hidden` |

看板可以落后于实况。达到 100 不会自动完工、消耗原料、生成物品或通过质检。

### sexuality · 性反应与私密部位

所有字段受众均为 `self`，只对人物本人展示，叙述者可在完整快照中核对；需要让旁人看见的脸红、喘息或姿态写进 `pose`、`pose_brief` 或 `expression`，不要把私密状态改成公开扩展或绕过观察者过滤。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Arousal` | `arousal` 性唤起、`pleasure` 快感、`overstimulation` 过度刺激，均为 `std.Percentage`（0–100），可增减 | `self` |
| `Climax` | `phase: SexualPhase` 为 `calm` 平静、`aroused` 兴奋、`edging` 临界、`climax` 高潮、`afterglow` 余韵；`orgasms: ClimaxCount` 累计高潮次数，非负整数，可增减 | `self` |
| `Erection` | `state: ErectionState` 为 `flaccid` 疲软、`partial` 半硬、`erect` 勃起、`throbbing` 搏动；`sensitivity` 当前敏感度百分数 | `self` |
| `Vulva` | `lubrication: Lubrication` 为 `dry` 干燥、`damp` 微湿、`wet` 湿润、`slick` 湿滑；`engorgement` 充血程度百分数；`sensitivity` 当前敏感度百分数 | `self` |
| `Anus` | `tightness: Tightness` 为 `tense` 紧绷、`relaxed` 放松、`supple` 柔软、`open` 张开；`sensitivity` 当前敏感度百分数 | `self` |
| `Chest` | `engorgement` 充血程度百分数；`sensitivity` 当前敏感度百分数 | `self` |
| `ArousalSigns` | `flush` 潮红、`sweat` 出汗、`trembling` 颤抖、`vocalization` 发声程度，均为百分数 | `self` |
| `Dilation` | `current` 当前口径（mm）、`trained` 已训练上限（mm）、`elasticity` 弹性百分数、`strain` 张力/疲劳百分数 | `self` |
| `Insertion` | 挂在接受侧 `body.Part` 或带 `devices.Receptacle` 的物品上；`object: core.Text` 为 `item:<物品>` 或 `node:<身体部位>`（不接受人物引用）；`depth` 深度（mm）、`girth` 围度（mm）；`state: InsertionState` 为 `partial` 部分、`inserted` 已插入、`retained` 留置 | `self` |
| `Penis` | `girth` 围度（mm）、`engorgement` 充血百分数；`urethral_opening: UrethralOpening` 为 `closed` 闭合、`slightly_open` 微张、`stretched` 被撑开 | `self` |
| `Scrotum` | `length` 下垂长度（mm）、`tension` 张力百分数、`strain` 疲劳百分数、`load` 当前负重（g） | `self` |
| `Recovery` | `fatigue` 疲劳、`soreness` 酸痛百分数、`cooldown` 冷却分钟 | `self` |
| `Clitoris` | `engorgement` 充血百分数、`sensitivity` 敏感度百分数 | `self` |
| `Mouth` | `lubrication: Lubrication` 湿润度；`sensitivity` 敏感度百分数 | `self` |
| `Stimulation` | `intensity` 局部刺激强度百分数；由 `sexuality.SetStimulation` 写入，可触发行配置的 `fluids.Secretion` 反射爆发 | `self` |

按角色实际身体结构挂载相应部位组件，不必为不存在的部位挂载。首次挂载要填齐该组件全部字段，例如 `sexuality.Arousal: {arousal: 30, pleasure: 20, overstimulation: 0}`；后续可只写变化项，如 `arousal: {increase: 10}`。组件只在回合中由叙述者按本线事件更新，不自动升温、衰减或触发高潮；场景结束后可卸载临时组件，或继续保留在该线状态中。

### body · 身体配置、部位语义与缺失声明

扩展提案（尚未实现）：[人体建模](BODY_MODEL.md)定义可选的人体模板、全身测量、局部状态及衣物和鞋履共用的试穿判定。下表仅列现有契约。

按需启用的身体模型，不要求人物具有同一套器官，也不把身份认同、身体部位和生殖功能互相推导。`Profile` 挂在人物上、字段均为 `self`；实际部位使用带 `role: part` 的 `body.Part` 节点，通过故事声明的组合槽位挂接。没有部位节点不自动代表缺失，明确缺失或未确定用 `body.PartStatus` 节点和 `body.Declares` 边记录。

| 组件/节点/边 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Profile`（组件） | `template` 身体模板；`configuration: BodyConfiguration` 为 `unspecified/template/custom`；`summary` 配置摘要；`modifications` 改造、假体或医疗自述；`notes` 备注 | `self` |
| `Part`（节点，`role: part`） | `kind` 部位种类；`label` 名称；`presence: PartPresence` 为 `present/absent/unknown/prosthetic/fantasy`；通用语义标记 `penetrative`、`receptive`、`lubricating`、`gestational`、`erogenous`；`note` 备注 | 图谱属性；`note` 为 `self`，其余 `observable` |
| `PartStatus`（节点） | 声明条目的 `kind`/`label`/`presence`/`note`，用于明确缺失、未确定或不实体化的配置 | `hidden` |
| `Declares`（边） | `core.Character → body.PartStatus`，同一人物可挂多条声明，不授予组合归属 | 端点 |

通用角色布尔标记让触手、义体、异种器官等自定义类型也能参与同一套语义匹配；具体尺寸、扩张、敏感度与插入状态仍由 `sexuality` 等模块组件挂在部位节点上。节点属性是存在性与语义，组件是可变状态。不要把 `body.Part` 当作默认人类解剖表，也不要在没有挂接槽位时把空槽解释为“确认没有”。启用模块不会自动创建部位、模板或声明，具体槽位由世界/故事原型声明并接受 `body.Part`。

### intimacy · 同意、边界与事后照护

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Consent` | `state: ConsentState` 为 `negotiating/willing/conditional/unsure/paused/withdrawn`；`scope` 同意范围/条件；`note` 补充说明 | `self` |
| `Boundaries` | `safeword` 安全词、`hard_limits` 硬界限、`soft_limits` 软界限、`aftercare_note` 照护备注，均为文本 | `self` |
| `Aftercare` | `level: AftercareLevel` 为 `none/light/standard/intensive`；`state: AftercareState` 为 `pending/in_progress/complete`；`notes` 照护内容 | `self` |
| `PowerExchange` | `dynamic: PowerDynamic` 为 `dom_sub/master_slave/owner_pet/brat_tamer/primal/other`；`protocol: ProtocolLevel` 为 `light/standard/strict`；`state: PowerState` 为 `negotiating/active/paused/ended` | `endpoints` |
| `Subspace` | `depth` 顺从空间深度百分数；`drop_risk` 事后低落风险百分数 | `self` |
| `RelationshipStructure` | `structure: RelationshipForm` 为 `monogamy/polyamory/open/swinging/group/ownership/other`；`exclusivity` 为 `exclusive/limited/open`；`state` 为 `negotiating/active/paused/ended`；`agreement` 关系约定 | `endpoints` |
| `RiskAgreement` | `risk_level` 为 `low/moderate/high/extreme`；`scope` 范围；`consent` 为 `pending/confirmed/revoked`；`safe_limit`、`stop_signal`、`recovery_plan` 安全与恢复约定；`state` 为 `draft/active/paused/ended` | `endpoints` |
| `PartUsage` | `uses: PartUseCount` 部位完成使用的累计次数；只增不清零，由领域动作写入 | `self` |

### devices · 设备、玩具与束缚物

适合挂在物品上；种类、材质和尺寸为公开外观，使用状态、安全阈值与钥匙引用默认仅持有人/叙述者可见。枚举已覆盖悬吊/分腿/枷锁/包裹等束缚、遥控/充气/吸吮/灌肠/前列腺按摩/机械与穿戴式玩具，以及橡胶/塑料材质。锁定、插入和实际效果仍由故事或领域变换检查。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Restraint` | `kind: RestraintKind` 束缚种类；`state: RestraintState` 为 `stored/applied/removed`；`material: Material` 材质 | 种类/材质 `observable`，状态 `self` |
| `Insertable` | `kind: InsertableKind` 插入物种属；`material` 材质；`girth` 围度（mm）、`length` 长度（mm）；`vibration: VibrationMode` 为 `none/low/medium/high`；`status: DeviceStatus` | 物理属性 `observable`，状态 `self` |
| `Chastity` | `state: ChastityState` 为 `unlocked/locked`；`key_item: core.ItemRef` 钥匙物品；`keyholder: core.CharacterRef` 钥匙持有人 | 锁闭状态 `observable`，钥匙引用 `self` |
| `Weight` | `kind: WeightKind` 为 `scrotal/clitoral/nipple/body/other`；`mass` 质量（g）；`status: DeviceStatus` | 种类/质量 `observable`，状态 `self` |
| `ImpactTool` | `kind: ToolKind` 冲击工具种类；`material` 材质；`length` 长度（mm） | `observable` |
| `ThermalTool` | `kind: ThermalKind` 为 `wax/ice/heat/cold/other`；`temperature` 温度（°C） | `observable` |
| `DeviceControl` | `power: PowerSource` 为 `none/manual/battery/mains/other`；`intensity`/`max_intensity` 强度与安全上限百分数；`mode: DeviceMode` 为 `off/manual/continuous/pulsed/remote`；`state: DeviceStatus` | `self` |
| `DeviceSafety` | `safe_limit` 安全上限百分数；`max_duration` 最长持续时间（分钟）；`stop_condition` 终止条件；`state: SafetyState` 为 `ready/active/stopped` | `self` |
| `DeviceHygiene` | `state: HygieneState` 为 `clean/used/soiled/needs_cleaning`；`uses_since_clean` 未清洁使用次数；`note` 清洁备注 | `self` |
| `SensationTool` | `kind: SensationKind` 为 `impact/temperature/electrical/edge/needle/blood/breath/other`；`material`；`intensity`/`max_intensity`；`state` | 种类/材质 `observable`，强度/状态 `self` |
| `Catheter` | `kind: CatheterType` 为 `straight/indwelling/other`；`size` 口径（mm）；`balloon_volume` 球囊容量（ml）；`drainage` 为 `none/open/closed`；`state` 为 `stored/inserted/removed` | 种类/口径 `observable`，其余 `self` |
| `Receptacle` | 挂在容纳物物品上的接受腔：`kind: ReceptacleKind` 为 `mouth/vaginal/anal/neutral/other`、`material` 材质、`depth` 最大容纳深度（mm，0 表示未声明上限）、`girth` 最大容纳围度（mm，0 表示未声明上限） | 外观与上限 `observable` |
| `ToyAttachment` | 挂在身体部位或穿戴者上的挂载记录：`device: core.ItemRef` 玩具、`end` 为 `a/b`、`mode` 为 `inserted/coupled/worn` | `self` |
| `Coupling` | `ends` 端数（1–2）、`state` 为 `unlocked/locked`、`span` 内端面间距（mm）、`flexibility` 为 `rigid/flexible`、`max_extension`（mm）、`through` 贯通通道、`channel_state` 为 `open/blocked`、`pressure`/`max_pressure` 百分数、每端口径/长度范围 `a_min_girth/a_max_girth/a_length/b_min_girth/b_max_girth/b_length`、`key_item`/`keyholder` 钥匙引用 | 外观/锁闭状态 `observable`，通道、压力与钥匙 `self` |

玩具可先由动作 `devices.MaterializeToy` 物化为 `item:<id>` 并挂载上述组件，再在同一回合内调用 `devices.ApplyInsertable` / `devices.LockChastity` / `devices.InsertToy` 等动作；`InsertToy` 和 `sexuality.Insert` 的接受侧可为 `body.Part` 节点（`InsertToy` 要求 `receptive=true`），或挂载 `devices.Receptacle` 的容纳物物品（如飞机杯）。

### fluids · 体液、分泌物与储备

数量是游戏数据，实际转移与守恒由图账本或变换处理；不要把本模块的 `volume` 当作全局守恒余额。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `FluidBatch` | `substance: Substance` 物质种类；`volume` 数量（ml）；`condition: FluidCondition` 为 `fresh/drying/dried/absorbed/cleaned` | `self` |
| `FluidDeposit` | 与 `FluidBatch` 相同的 `substance/volume/condition`，用于身体表面、衣物或场景残留 | `self` |
| `FluidReservoir` | `substance` 物质种类；`stored_volume: std.Resource` 当前储量与容量（ml） | `self` |
| `Leakage` | `substance` 物质种类；`rate` 漏出速度（ml/分钟） | `self` |
| `FluidQuality` | `age` 留存分钟；`temperature` 温度（°C）；`viscosity` 为 `thin/medium/thick`；`contamination` 污染百分数；`visibility` 为 `hidden/faint/visible` | `self` |
| `FluidProduction` | `substance`；`rate` 产生速率（ml/分钟）；`cooldown` 冷却分钟；`trigger` 触发条件 | `self` |
| `Cleanup` | `state: CleanupState` 为 `not_needed/pending/in_progress/complete`；`method` 清理方式；`notes` 备注 | `self` |
| `Enema` | `solution` 灌肠液；`volume` 量（ml）；`temperature`（°C）；`retention_minutes` 保留分钟；`state: EnemaState` 为 `prepared/administered/retained/expelled` | `self` |
| `Secretion` | `substance` 物质；`baseline_rate`/`response`/`max_rate` 为 0.01 ml/分钟速率（`max_rate=0` 不限）；`threshold` 触发阈值百分数；`burst` 基础爆发量、`burst_response` 每 100% 刺激增量、`max_bolus` 单次上限（ml，0 不限）；`cooldown_minutes`/`cooldown_remaining` 反射冷却与剩余；`progress` 0–99 积分余数；`outlet` 出口引用或 `self` 表示自身储留 | `self` |

另为 16 种物质各提供一个独立账户组件（`fluids.SemenAccount`、`PrecumAccount`、`VaginalFluidAccount`、`SquirtingFluidAccount`、`SalivaAccount`、`UrineAccount`、`SweatAccount`、`TearsAccount`、`BreastMilkAccount`、`BloodAccount`、`MucusAccount`、`IntestinalFluidAccount`、`LubricantAccount`、`WaxAccount`、`OilAccount`、`OtherFluidAccount`）。每个账户字段相同：`current` 当前存量、`capacity` 容量（0 表示不限）、`produced`、`received`、`emitted`、`leaked`、`transferred_out`、`removed` 累计流量，单位均为 ml；全部字段为 `hidden`。账户按 `(持有者, 物质)` 分开挂载，同一持有者可同时拥有多种物质账户；累计字段只增，现行量由单一记账动作维护，溢出计入 `leaked`。

### excretion · 固态排泄与残留（可选）

按需启用。粪便等固态物使用克（g）与独立累计字段，不进入 `fluids.*Account`，也不与灌肠液体积混算。`Bowel` 挂在肠道部位节点，默认按普通回合经过分钟推进；`Stool`/`Residue` 可挂在物品、场景或部位上表示可互动的世界残留。全部数值为虚构游戏数据。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Bowel` | `current` 当前积存量（g）、`capacity` 容量（g）、`fill_amount` 每周期产生量、`cycle_minutes` 周期（≥1）、`progress_minutes` 周期进度、`urgency` 便意百分数、`consistency` 为 `hard/formed/soft/loose`、`overflowing` 满溢、`produced`/`expelled`/`leaked` 累计产生/排出/漏出量（g） | `self` |
| `Stool` | 固态残留：`kind` 为 `feces/other`、`amount` 数量（g，隐藏）、`consistency`、`condition` 为 `fresh/dry/contaminated/cleaned`、`notes` 说明 | 数量 `hidden`，其余 `observable` |
| `Residue` | 与 `Stool` 字段相同，用于表面/衣物等污物残留 | 同上 |

时间结算按 `divmod(progress_minutes + 实际分钟, cycle_minutes)` 累积产生量，超过容量截断并把超出量计入 `leaked`，同时同步 `urgency`/`overflowing`。显式动作提供 `FillBowel`、`Defecate`/`Expel`、`LeakBowel`、`TransferStool`、`CleanResidue`，排便与漏出在目标实体建立或增加 `Stool` 残留。

### physiology · 周期储备、膀胱与满溢

默认启用的虚构生理数值模块。组件自身保存周期配置、跨回合余数、容量资源与满溢标记；普通回合按实际经过分钟自动推进，余数跨回合保留，预览、分支和撤销使用同一结算结果。管理操作、读档和零分钟设定调整不补写历史。数值仅为游戏数据，不构成现实医学判断。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Reservoir` | `content: FluidKind` 为 `semen/urine/breast_milk/saliva/other`；`volume: std.Resource` 当前储量与容量（ml）；`fill_amount` 每周期产生量（ml，0 表示暂停）；`fill_minutes` 周期分钟（≥1）；`progress_minutes` 当前周期已过分钟（自动维护）；`overflowing` 是否满溢 | `self` |
| `Bladder` | `volume: std.Resource` 膀胱总储量与容量（ml）；`urine_amount` 每周期产生尿量（ml）；`cycle_minutes` 蓄尿周期分钟（≥1）；`progress_minutes` 当前周期进度（自动维护）；`other_volume` 非尿液灌入量（ml，计入总容量）；`other_content` 非尿液内容物描述（如奶茶，无则填 `无`）；`overflowing` 是否满溢漏液 | `self` |

每个周期按 `divmod(progress_minutes + 实际分钟, 周期)` 补入 `次数 × 单次产量`，达到容量后截断并把 `overflowing` 设为真；储量降到容量以下后下一次结算自动清除满溢。`Bladder` 的时间结算只增加尿液总量，非尿液量保持在 `other_volume` 并计入同一总容量；用 `physiology.FillBladder` 灌入其他液体，用 `physiology.DrainBladder` 排尿或排空（排空后 `other_content` 回到 `无`）。`Reservoir` 用 `physiology.FillReservoir` / `physiology.DrainReservoir` 填写或释放储量；动作同样按容量截断并维护满溢标记。

`reproduction.FillMilk` / `DrainMilk` 用于显式补充或排出 `Lactation.milk`，并同步 `fluids.BreastMilkAccount` 的累计接收/排出量。

### exposure · 覆盖与可见表现

只保存可从外部观察的表现，供视图和观察者投影使用；不要用这些字段代替底层私密状态。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Coverage` | `slot: GarmentSlot` 覆盖部位；`state: CoverageState` 为 `worn/removed/displaced/soaked`；`wetness` 潮湿百分数 | `observable` |
| `VisibleState` | `bulge` 可见鼓起、`outline` 可见轮廓、`wet_patch` 可见湿痕、`visible_device` 装置可见，均为 `VisibilityLevel`（`none/slight/obvious`） | `observable` |
| `ExposureContext` | `publicness` 为 `private/semi_public/public/performance`；`lighting` 为 `dark/dim/bright`；`crowd` 现场人数 | 公开程度/光线/人数 `observable`；`recording` 记录设备与 `privacy_expectation` 隐私预期 `hidden` |
| `WitnessKnowledge` | `source: NoticeSource` 为 `seen/heard/felt/told/inferred/recording/other`；`confidence` 确信度百分数；`about` 目击/得知内容；`note` 备注 | `self` |
| `PublicPerformance` | `role` 为 `performer/watcher/participant`；`audience` 观众人数；`recording` 记录方式；`state` 为 `planned/active/ended`；`consent_note` 同意备注 | `self` |

### reproduction · 周期、妊娠与泌乳

可选领域，数值仅为虚构游戏设定，不构成现实医学判断；是否启用及恢复/概率规则由世界声明。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `Cycle` | `phase: CyclePhase` 为 `follicular/ovulation/luteal/menstruation`；`fertility` 受孕概率百分数；`contraception: Contraception` 为 `none/barrier/hormonal/permanent/other` | `self` |
| `Pregnancy` | `state: PregnancyState` 为 `not_pregnant/possible/pregnant/postpartum`；`stage` 孕期进度百分数；`due_in` 预计天数 | `self` |
| `Lactation` | `state: LactationState` 为 `none/producing`；`milk: std.Resource` 母乳储量（ml） | `self` |
| `Postpartum` | `state: PostpartumState` 为 `recovering/stable/complications`；`recovery` 恢复百分数；`bleeding` 为 `none/light/heavy`；`care` 照护安排；`recovery_days` 剩余天数 | `self` |
| `ReproductionPlan` | `goal: ReproductionGoal` 为 `avoid/possible/achieve`；`risk_acceptance` 为 `none/low/medium/high`；`contraception`；`medical_care` 医疗/照护安排；`notes` 备注 | `self` |

### play · 玩法控制与高风险配置

默认启用的 P1/P2 玩法状态。所有组件字段默认 `self`，`GroupScene` 挂在场景时使用 `hidden`。

| 组件 | 字段、类型和意义 | 受众 |
|---|---|---|
| `ClimaxControl` | `release_plan: ReleasePlan` 为 `none/allowed/denied/edging_only/scheduled/other`；`last_kind: ClimaxKind`；`edge_count`、`denied_count`、`ruined_count`、`forced_count` | `self` |
| `Ejaculation` | `last_volume`、`requested_volume`、`actual_volume`（ml）；`force: EjaculationForce` 为 `none/weak/normal/strong`；`state` 为 `idle/ready/ejaculating/spent` | `self` |
| `Training` | `kind: TrainingKind` 为 `dilation/endurance/chastity/ejaculation_control/lactation/other`；`sessions` 次数；`progress` 进度、`strain` 张力/疲劳；`cooldown` 冷却分钟 | `self` |
| `Sensation` | `intensity` 强度、`pain` 疼痛、`comfort` 舒适度百分数；`location` 部位；`state: SensationState` | `self` |
| `BodyMark` | `kind: MarkKind` 为 `tattoo/piercing/body_writing/bruise/bite/scratch/brand/other`；`location`；`permanence` 为 `temporary/semi_permanent/permanent`；`state` 为 `fresh/healing/healed/faded`；`description` | `self` |
| `ImpactRecord` | `intensity`、`count`、`location`、`pain`、`comfort`；`mark_state: ImpactMark` 为 `none/redness/bruise/welt/broken_skin/healing` | `self` |
| `ThermalRecord` | `kind: ThermalKind` 为 `wax/ice/heat/cold/other`；`temperature` °C；`duration` 分钟；`comfort`；`mark_state` | `self` |
| `ElectricalPlay` | `intensity` 强度与 `safe_limit` 安全上限百分数；`electrode_places` 电极位置；`state` 为 `idle/active/paused/ended` | `self` |
| `EdgePlay` | `kind: RiskKind` 为 `suspension/sensory_deprivation/breath_control/knife/needle/blood/electro/hypnosis/deep_insertion/fisting/enema/other`；`state` 为 `declared/active/paused/ended/declined`；`scope`、`safe_limit`、`stop_signal`、`check_in`、`recovery_plan`、`notes` | `self` |
| `SensoryDeprivation` | `sight/sound/touch/speech: SenseLevel` 为 `open/reduced/blocked`；`mobility` 为 `free/limited/restrained`；`state` 为 `off/active/ended`；`safe_signal`、`duration` | `self` |
| `Suspension` | `configuration` 为 `standing/horizontal/inverted/partial/full/other`；`points` 悬吊点、`load` 负载 g、`tension` 张力百分数、`duration` 分钟；`state` 为 `planned/active/released/emergency`；`release_plan`、`safe_signal` | `self` |
| `Hypnosis` | `depth` 深度、`suggestibility` 暗示感受度百分数；`anchor`；`exit_signal`；`state` 为 `negotiating/trance/paused/emerged/ended`；`post_state` 为 `calm/confused/drop/needs_aftercare`；`notes` | `self` |
| `Roleplay` | `kind: RoleplayKind`；`state: RoleplayState`；`in_role_limits` 戏内界限；`real_withdrawal_signal` 真实撤回信号；`consent_note` 同意与复盘备注 | `self` |
| `GroupScene` | `kind: GroupKind` 为 `group/swinging/polyamory/public_performance/other`；`state` 为 `planned/active/ended`；`audience`、`recording`、`consent_note` | `hidden` |

## SDK 复用示例

标准库通过 `Module.compile()` 在内存中产生 `story.types/1`，无需额外的 JSON 文件。自建包要用自己的命名空间，显式声明所用标准模块的精确版本。以下示例复用工况属性的标签与受众，另用同一个完成度类型定义不公开的内部进度。用 `PYTHONPATH=engine engine/.venv/bin/python -B` 执行：

```python
from type_modules import builtin_definitions
from type_system.registry import Package, TypeRegistry
from type_system.sdk import Module

m = Module('workshop', '1.0.0', requires={'production': '1.0.0'})
progress = m.property('progress', 'production.Completion', '内部进度', audience='hidden')
m.component('Order', phase='production.phase', progress=progress)

registry = TypeRegistry(builtin_definitions(stdlib=('production',)))
data = registry.install([Package.model_validate(m.compile())])
assert data['components']['workshop.Order']['properties'] == {
    'phase': 'production.phase', 'progress': 'workshop.progress',
}
```

这个例子只操作内存注册表，不改存档。将自建包用于故事的流程见[加载一个包](TYPES.md#加载一个包)。验证标准数据和可见性：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v test_stdlib_extras`。

## 维护标准库

1. 在 [stdlib/__init__.py](stdlib/__init__.py) 的 `MODULES` 白名单登记模块名；只有需要默认加载的模块才加入 `DEFAULT`。模块名决定文件名、包名和命名空间，版本统一取 `stdlib.VERSION`。
2. 每个领域只在自己的文件中导出一个 [StandardModule](stdlib/declarations.py) 实例 `MODULE`。仅声明组件时参考 [production.py](stdlib/production.py)：`build(m)` 接收已经构造好的 SDK 模块，调用 `m.define`、`m.property`、`m.component` 即可。构建器不需要返回值。模块可通过 `actions` 声明限定名属于自身命名空间的 `(state, roles, params) -> edits` 动作，通过 `rewrites` 声明自身的 `constraints` / `transforms` 等条目；`stdlib.actions()` 和 `stdlib.rewrites()` 会校验命名空间并在装配时合并。
3. 原生能力通过 `Capability` 声明 `{字段: (类型表达式, 初值)}`。`requires` 写前置能力 ID，如 [anatomy.Hands](stdlib/anatomy.py) 要求 `inventory.Carrier`。装配时检查模块依赖，创建实例时再检查能力依赖。空字段表表示只授予资格，如 `social.Relations`。
4. 从卡片复制初值时，用 `initializers` 指定“目标字段路径 → 卡片来源路径”，如 [biology.py](stdlib/biology.py) 的 `body.height → appearance.height_cm`。目标必须属于本能力，中间对象由初值提供；缺失的来源值按未知处理。只在创建实例时复制，不会在读档或回合更新时重新套用。
5. `actor_properties` 绑定角色属性，`joins` 声明派生文本，`readonly` 禁止直接修改指定字段。`overrides` 只允许填充核心预留的空集合或空值槽，不能覆盖普通字段。以上原生接口只供受信任的标准库使用，外部包仍通过 [SDK](PACKAGE_STRUCTS.md) 声明。

[std.py](stdlib/std.py) 的 `bounded()` 默认只允许赋值，`meter()` 另允许增减；`resource()` 声明容量资源。`optional_fields()` 和 `bindings()` 要求属性短名唯一；有重名时给 `struct(properties=...)` 传显式别名映射。解析 `Optional`、`List`、`Map` 请用 [类型表达式工具](type_system/expressions.py)，不要按固定字符位置截取。
