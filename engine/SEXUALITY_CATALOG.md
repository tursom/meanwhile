# 性/亲密标准库素材目录

状态：收集与建模目录。P0/P1/P2 的数据组件已落地到 `sexuality`、`intimacy`、`devices`、`fluids`、`exposure`、`reproduction`、`play` 模块；`body` 模块提供身体配置、通用部位语义与明确缺失声明；标准库领域动作已补充同意/照护、性反应、插入扩张、设备状态与清洁、体液转移、覆盖/可见表现和高风险协议转换。

## 使用原则

- 只覆盖设定中**已成年、知情同意、可随时撤回**的角色和互动；不收集未成年人、真实人物、真实非自愿或现实伤害内容。
- CNC、羞辱、暴露、高风险玩法等必须保留明确的同意、界限、安全词、终止和事后照护字段；角色扮演中的拒绝与真实边界要分开。
- 引擎只保存事实、关系和可验证结果，不自动替受控角色行动，也不把客观事实自动变成所有人物的知识。
- 标准库优先提供**可组合的通用原语**，不要为每一种癖好写一个内核专用类型。癖好通常是身体部位、设备、关系、约束和变换的组合。
- 性内容模块默认启用；身体模型 `body` 等按需启用。旧存档保留原先固定的模块清单，需要时手动导入。成年人、同意、隐私与高风险约束仍随模块固定进存档声明。
- 数值均为虚构游戏数据，不宣称现实医学或安全换算。

## 1. 解剖实体

每个部位优先建成 `Entity` 节点，通过 `HasPart` 与人物相连；不是每个人物都具备全部部位。可选 `body` 模块提供通用 `body.Part` 部件节点、`body.Profile` 配置和 `body.PartStatus` 明确缺失/未定声明。
每个部位可声明 `presence`、尺寸/容量、当前状态、敏感度、覆盖与可见性。

### 头面、口腔与呼吸

| key | 说明 | 常见状态/关系 |
|---|---|---|
| `face` | 脸、面部 | 潮红、泪痕、表情、可见状态 |
| `eyes` | 眼睛 | 注视、眼泪、眼神、可见性 |
| `ears` / `earlobe` | 耳、耳垂 | 敏感、触碰、饰物 |
| `hair` / `scalp` | 头发、头皮 | 抓握、气味、凌乱、拉扯 |
| `lips` | 嘴唇 | 触碰、亲吻、咬、口红/痕迹 |
| `mouth` | 口腔 | 容纳、亲吻、口交、液体、舌头 |
| `tongue` | 舌 | 舔、触碰、伸出、敏感 |
| `teeth` | 牙齿 | 咬、轻压、痕迹 |
| `throat` | 咽喉 | 口交、吞咽、容量、刺激、呼吸 |
| `neck` / `nape` | 颈部、后颈 | 亲吻、吮吸、项圈、束缚 |
| `vocal` | 声音/发声 | 喘息、呻吟、音量、语言能力 |

### 躯干、皮肤与四肢

| key | 说明 |
|---|---|
| `skin` | 全身皮肤、触觉、温度、痕迹、出汗 |
| `shoulders` | 肩部 |
| `armpits` | 腋下 |
| `arms` / `wrists` | 手臂、手腕（束缚、脉搏、痕迹） |
| `hands` / `fingers` / `nails` | 手、手指、指甲（触碰、抓握、插入、手交） |
| `chest` | 胸部（可包含乳房/胸肌配置） |
| `breasts` | 乳房 |
| `nipples` / `areolae` | 乳头、乳晕（敏感、充血、夹持、泌乳） |
| `abdomen` / `navel` | 腹部、肚脐（姿势、痕迹、可见鼓起） |
| `waist` | 腰部（围度、束带、束腰） |
| `back` / `spine` | 背部、脊背（抓痕、姿势、鞭痕） |
| `hips` | 髋部 |
| `buttocks` | 臀部（拍打、痕迹、插入角度） |
| `thighs` | 大腿（夹紧、痕迹、绑带） |
| `knees` | 膝盖（跪姿、摩擦） |
| `legs` | 腿（位置、束缚） |
| `feet` / `toes` / `soles` | 脚、脚趾、脚底（恋足、袜子/鞋） |
| `perineum` | 会阴（按压、摩擦、扩张、可见状态） |

### 生殖、泌尿道与排泄

| key | 说明 |
|---|---|
| `pelvis` | 骨盆区域 |
| `mons_pubis` | 耻骨区 |
| `vulva` | 外阴整体 |
| `labia_majora` / `labia_minora` | 大阴唇、小阴唇 |
| `clitoris` / `clitoral_hood` | 阴蒂、阴蒂包皮（敏感、充血、刺激） |
| `urethral_meatus` | 尿道外口 |
| `vagina` / `vaginal_canal` | 阴道、阴道腔（润滑、扩张、深度、容纳） |
| `cervix` | 子宫颈（触碰、深度、状态） |
| `uterus` | 子宫（妊娠/周期等可选） |
| `ovaries` / `fallopian_tubes` | 卵巢、输卵管（生育相关可选） |
| `penis` | 阴茎整体（勃起、围度、充血、可见性） |
| `glans` / `corona` / `frenulum` | 龟头、冠状沟、系带 |
| `shaft` | 阴茎体 |
| `foreskin` | 包皮（覆盖、后退、敏感） |
| `urethra` | 尿道（口径、插入、刺激、扩张、排尿） |
| `scrotum` | 阴囊（下垂、张力、负重、收缩） |
| `testes` | 睾丸（精液储备、敏感、状态） |
| `epididymis` | 附睾（可选） |
| `vas_deferens` | 输精管（可选） |
| `prostate` | 前列腺（刺激、精液、按摩） |
| `seminal_vesicles` | 精囊（可选） |
| `cowper_gland` | 尿道球腺（可选，前列腺液） |
| `anus` / `anal_verge` | 肛门、肛缘（紧度、扩张、润滑、刺激） |
| `rectum` | 直肠（深度、容纳、温度、插入） |
| `bladder` | 膀胱（尿量、排尿控制） |
| `bowel` | 肠道（排泄、灌肠等可选） |

### 可选/幻想身体结构

`tail`、`horns`、`wings`、`fangs`、`tentacles`、`ovipositor`、`knot`、机械义体、额外乳房/生殖器等应通过自定义 `anatomy.*` 类型或世界包扩展，不放进所有人物的默认解剖表。

### 部位属性族

- 尺寸：长度、围度、深度、口径、容量、厚度；
- 状态：`calm/tight/relaxed/open/stretched`、`flaccid/partial/erect`、`dry/damp/wet/slick`；
- 感觉：敏感度、刺激度、快感、疼痛、舒适度、过度刺激；
- 组织：充血程度、润滑程度、弹性、已训练上限、当前扩张、疲劳、红肿、恢复度；
- 容纳：插入物引用、深度、方向、尺寸、振动/压力/温度；
- 表面：覆盖、暴露、湿痕、可见鼓起/轮廓、痕迹、气味；
- 修饰：体毛、穿孔、纹身、身体书写、临时标记；
- 清洁：洁净度、污染、残留物、需要清洗/吸收。

## 2. 体液、物质与储备

统一使用 `FluidBatch`/`Substance` 类实体或批次节点，数量放在 `Contains`/`Coats`/`Soaks` 关系的属性上，使用独立量纲、最小单位整数。

| substance key | 说明 | 常见来源/去向 |
|---|---|---|
| `semen` | 精液 | 睾丸/精液储备、前列腺液、射精到身体部位/衣物/容器 |
| `precum` | 射精前液 | 尿道球腺/尿道口 |
| `vaginal_fluid` | 阴道润滑/分泌物 | 阴道、外阴、衣物、身体表面 |
| `squirting_fluid` | 潮吹液体（世界自定义） | 尿道/膀胱相关状态 |
| `saliva` | 唾液 | 口腔、亲吻、舔、吐、身体表面 |
| `urine` | 尿液 | 膀胱、排尿、衣物、环境；可组合 watersports |
| `sweat` | 汗 | 皮肤、衣物、气味 |
| `tears` | 眼泪 | 眼部、脸颊、情绪反应 |
| `breast_milk` | 母乳/泌乳 | 乳房、乳头、容器；需成年人与世界设定 |
| `blood` | 血液 | 伤口、痕迹、高风险玩法；需严格界限 |
| `mucus` | 黏液 | 呼吸道/生殖道（可选） |
| `lubricant` | 外用品 | 物品、身体、容器，与体液分开库存 |
| `wax` / `oil` | 外用品/蜡 | 皮肤、衣物、道具；温度与清理 |

通用字段：`amount`、`capacity`、`production_rate`、`source`、`freshness`、`temperature`、`viscosity`、`contamination`、`visibility`、`state`（`fresh/drying/absorbed/cleaned`）。
通用关系：`Contains`（容器/部位/批次）、`Coats`（表面覆盖）、`Soaks`（渗入衣料）、`ProducedBy`、`TransferredTo`、`AbsorbedBy`、`CleanedBy`、`LostTo`。
生产/恢复必须是显式变换或来源账户，不能靠直接赋值凭空生成；用量以守恒转移为准。

## 3. 生理反应、高潮与恢复

### 性唤起与身体反应

| key | 类型/含义 |
|---|---|
| `arousal` | 性唤起（百分比） |
| `desire` | 欲望/想要的程度 |
| `pleasure` | 快感 |
| `overstimulation` | 过度刺激 / 过载 |
| `sensitivity` | 当前敏感度 |
| `engorgement` | 充血程度 |
| `lubrication` | 润滑/湿润程度 |
| `tension` | 紧张/身体张力 |
| `fatigue` | 疲劳 |
| `pain` / `comfort` | 疼痛与舒适（分开记录，不用单一“痛苦值”混用） |
| `flush` / `sweat` / `breath` | 潮红、出汗、呼吸/心跳的快照 |
| `vocalization` | 发声强度、语言能力、喘息等 |
| `trembling` | 颤抖/肌肉反应 |
| `shame` / `embarrassment` / `vigilance` | 羞耻、尴尬、警觉等主观状态 |
| `subspace` / `afterglow` | 顺从空间/余韵（世界自定义，需事后照护） |

### 高潮、射精与不应期

- `phase`：`calm/aroused/edging/climax/afterglow`；
- `orgasm_count`、`orgasm_type`：普通、强制、连续、干性、延迟、毁掉的高潮等；
- `refractory` / `cooldown`：不应期/冷却，随游戏时间恢复；
- `ejaculation_volume`、`ejaculation_force`、`actual_amount` vs `requested_amount`；
- 精液储备、产生速率、单次上限、可用量不足时的 `exact` 失败或 `up_to` 部分结果；
- 高潮后敏感度、疲劳、情绪和事后照护状态；
- 不应期、恢复和“多次之后射不出来”通过储备约束、冷却和时间变换表达，不硬编码具体次数。

###  orifice / 扩张 / 插入状态

- 当前口径/扩张度、已训练上限、弹性、单次最大变化；
- 插入物尺寸、深度、方向、保留方式、振动/温度/压力；
- 润滑、刺激、疼痛、红肿、疲劳、清洁；
- 插入变换检查尺寸、弹性、训练上限、润滑和安全约束；失败/部分完成如实记录。
- 尿道、阴道、肛门、口腔/咽喉等使用同一 `Orifice`/`Insertion` 抽象，初始参数和规则按部位配置。

## 4. 衣物、设备与道具

设备优先做成 `Device`/`Item` 实体，通过 `Wears`、`Holds`、`Inserts`、`Binds`、`AttachedTo`、`Covers` 等关系连接人物或身体部位。

### 束缚与限制

`rope`、`cuffs`、`chains`、`collar`、`leash`、`harness`、`spreader_bar`、`stocks`、`suspension`、`cage`、`bondage_table`、`wall_restraints`、`mittens`、`hood`、`blindfold`、`gag`（ball/ring/tape/bit/inflatable）、`muzzle`、`chastity_cage`、`chastity_belt`、`lock`、`key`、`clamps`、`weights`（含阴囊坠）、`spreader`、`encasement`。

### 插入、刺激与训练

`dildo`、`plug`、`beads`、`vibrator`、`remote_toy`、`suction_device`、`inflatable_toy`、`sounding_rod`、`catheter`、`speculum`、`dilator`、`enema_nozzle`、`strapon`、`pegging_harness`、`prostate_massager`、`sex_machine`。

### 冲击、温度与感官

`hand`、`paddle`、`crop`、`flogger`、`cane`、`whip`、`belt`、`tickler`、`wax`、`ice`、`heat`、`cold`、`electro_device`、`massage_oil`、`lubricant`、`condom`、`dental_dam`、`glove`、`mask`。

### 衣物、材质与场景道具

`lingerie`、`stockings`、`heels`、`latex`、`leather`、`rubber`、`uniform`、`mask`、`gloves`、`wet_clothes`、`mirror`、`camera`、`recording_device`、`bed`、`chair`、`table`、`cage`、`shower`、`bath`、`furniture`。

设备通用属性：尺寸/形状、材质、电源/强度、模式、覆盖/暴露范围、锁闭/钥匙、所有者/控制者、位置、清洁度、耐久、温度、最大安全强度。
通用约束：槽位唯一、适配部位、锁定后不可直接移除、容量/强度上限、钥匙/授权校验、清洁/维护和生命周期。

## 5. 玩法与性癖分类

> 这里列出的是建模素材和组合方向，不是现实行为指导。多数癖好由通用原语组合而成，不应各自成为一个核心字段。

### A. 亲密与基础性行为

亲吻、深吻、拥抱、按摩、爱抚、全身崇拜、口交（舔阴/口交/深喉）、手交/指交、阴道性交、肛交、摩擦、腿交、相互自慰、玩具刺激、浴室/淋浴、事后温存、前戏、挑逗。

核心：`Touch/Stimulate/Oral/Penetrate/Insert` 变换 + 身体部位敏感度、润滑、 arousal、pleasure、consent。

### B. 权力交换与规则

Dom/sub、主人/奴隶、主人/宠物、项圈与牵引、服侍、姿态与跪姿、规则/任务、奖励/惩罚、服从训练、骄傲/羞辱、贬低、物化、玩偶化、Brat/Tamer、Primal、审讯、恐惧游戏、CNC 角色扮演。

核心：`PowerExchange`/`Protocol` 关系、角色权限、任务/规则、同意与安全词、惩罚/奖励变换。角色扮演中的“不”必须和真实撤回同意分开记录。

### C. 高潮控制与贞操

边缘控制（edging）、高潮拒绝、毁掉高潮、强制高潮、连续高潮、过度刺激、乳交/榨精、前列腺按摩、贞操锁/贞操带、钥匙持有人、锁定时间、释放计划、射精量/次数控制。

核心：`Climax`、`Refractory`、`Keyholder`、`Locked`、`ChastityDevice`、储备与恢复、约束勃起/释放。

### D. 束缚、限制与感官剥夺

绳缚、手铐/脚镣、锁链、项圈/牵引、全身束带、吊缚/悬吊、分腿器、枷锁、拘束椅、木乃伊/包裹、笼子、口塞、眼罩、头罩、手套/连指手套、感官剥夺、姿势限制、困境束缚、家具拘束。

核心：`Binds`/`Restraint` 关系、槽位、姿态、绳索张力、限时、血液循环/安全阈值、解锁/释放变换。

### E. 冲击、疼痛与温度

打屁股、掌掴、鞭打、拍板、藤条、皮带、抓挠、咬、掐、挠痒、蜡、冰、冷热、电刺激、刀具/刀刃游戏、针、血液游戏、窒息/呼吸控制（高风险，默认不启用）。

核心：`Impact`/`Temperature`/`Sensation` 变换、强度/次数/部位、疼痛/舒适/伤痕/恢复、明确安全上限与终止条件。高风险项目必须有专门约束和事后照护。

### F. 插入、扩张与身体开发

阴道插入、肛交、口交/深喉、玩具插入、尿道扩音/扩张、扩肛、阴道扩张、窥器、导尿管、灌肠、拳交、大尺寸插入、深度插入/腹部隆起、前后同时插入、双头玩具、穿戴式假阳具、肛塞、子宫/宫颈刺激（可选）。

核心：`Orifice`、`Insertion`、`Stretch`、`Capacity`、`TrainedLimit`、`Depth`、`ObjectSize`、`Lubrication`、`Strain`；每次变换记录实际入径和扩张前后值。

### G. 体液、漏出、标记与清洁

射精（颜射、口内、体内、身体表面、衣物）、精液吞咽/分享、前液、阴道分泌物/潮吹、唾液/吐、尿液/ watersports、泌乳、汗液/气味、眼泪、血液；漏出、湿痕、浸透、清理、吸收。

核心：`FluidBatch`、`Contains`/`Coats`/`Soaks`、`Leak`/`Ejaculate`/`Transfer`/`Clean` 变换、量纲与守恒、可见湿痕/鼓起/轮廓、隐私与观察者投影。

### H. 暴露、窥视与公开场景

公共场合亲昵、暴露/展示、衣物移开或湿透、贞操锁/阴囊坠/玩具轮廓可见、镜子、拍摄/录像、观众、窥视、匿名、公开任务、多人观看、伴侣分享、绿帽/绿帽癖（cuckold/cuckquean）。

核心：`Coverage`/`Exposure` 关系、`Visibility` 投影、场景公共性、观察者视线/光线/距离、`Witnesses`/`Notices` 与人物主观知识、羞耻/警觉/兴奋反应、离开或遮掩后的可见性撤销。

### I. 恋物、材质与身体特征

内衣/丝袜/高跟鞋、乳胶/皮革/橡胶、制服、手套/面具、脚/鞋、手/指甲、头发、腋下/汗味、体味、声音/语气、烟雾/吸烟、纹身/穿孔、体毛/剃毛、身体书写、湿润衣物、镜子、家具、气味标记。

核心：`Garment`/`Material`/`Coverage`、感官通道（视觉/触觉/嗅觉/听觉）、气味/纹理/温度属性、恋物偏好与人物边界。

### J. 角色扮演与幻想情境

老板/下属、教师/学生（全部为成年人）、医生/病人、皇家/侍从、警察/嫌疑人等权威角色扮演、婚姻/婚外情、嫉妒/NTR、繁殖/怀孕、发情/ABO/信息素、超自然/怪物/吸血鬼、触手/异种身体结构、催眠/精神控制角色扮演、堕落/腐败、时间停止等虚构设定。

核心：角色身份/剧本、场景规则、关系称谓、世界设定扩展；不因剧情设定取消成年、同意和界限约束。

### K. 关系结构与情感动态

单偶、多边恋/开放关系、三人/多人、交换伴侣、共同伴侣、所有权/专属协议、主奴契约、嫉妒/占有欲、信任/背叛、恋爱/追求、争吵与和解、事后照护、subspace/drop、安抚与检查。

核心：关系边属性、承诺/契约、同意范围、边界、时间线和事后照护记录；不把爱意或身体反应自动等同于同意。

### L. 身体改造、训练与繁殖

扩张训练、耐受训练、贞操训练、射精控制训练、泌乳诱导、纹身/穿孔、身体书写、永久/半永久标记、怀孕/生育/繁殖、避孕与风险规则、产后/恢复。

核心：已训练上限、永久/临时属性区分、恢复时间、风险/概率约束、周期与医疗/照护事项；全部按成年人世界设定处理。

### M. 事后照护与恢复

清理、擦拭、清洗、沐浴、补水、休息、保暖、拥抱、安抚、检查伤痕、确认界限、复盘、安慰、送别、恢复期、subdrop/aftercare。

核心：`Aftercare` 关系/事件、疲劳/疼痛/情绪恢复、清洁变换、同意复盘、后续状态记录；不应只有发生性行为时才出现。

## 6. 通用原语映射

### Entity 类型

`Character`、`BodyPart`、`Orifice`、`ErogenousZone`、`FluidReservoir`、`FluidBatch`、`Device`、`Garment`、`Toy`、`Restraint`、`Scene`、`Event`、`Outcome`。

### Relation 类型

`HasPart`、`Contains`、`Coats`、`Soaks`、`Wears`、`Covers`、`Holds`、`Inserts`、`Binds`、`AttachedTo`、`Controls`、`Keyholder`、`ConsentsTo`、`Limits`、`Witnesses`、`Notices`、`LocatedIn`、`GazesAt`、`Owns`、`CaresFor`。

### Transform 动词

`Touch`、`Stimulate`、`Insert`、`Withdraw`、`Stretch`、`Ejaculate`、`TransferFluid`、`Leak`、`Soak`、`Clean`、`Lock`、`Unlock`、`Bind`、`Unbind`、`Dress`、`Undress`、`Expose`、`Conceal`、`SetVisibility`、`CheckSurroundings`、`Recover`、`RecordOutcome`。

### 约束族

- 成年与同意：`adult`、`consent`、`limits`、`safeword`；
- 结构：唯一槽位、单父、无环、类型适配、级联/保留；
- 数量：非负、容量、弹性/训练上限、最小单位整数、守恒；
- 设备：锁定/钥匙、强度上限、耐久、清洁；
- 身体：部位存在、扩张上限、刺激/疼痛/疲劳/恢复、不可凭空生成体液；
- 观察：场景范围、遮挡、光线、视线、可见表现、实际注意与主观知识；
- 时间：延时、冷却、不应期、锁定到期、恢复与事后照护；
- 高风险：必须显式启用、严格上限、即时终止、伤痕/恢复记录。

## 7. 可见性与知识投影

每个私密状态同时区分四层：

1. **真实状态**：身体/设备/体液的精确数值，默认 `self`/`hidden`；
2. **可见表现**：衣物外可见的鼓起、轮廓、湿痕、声音、气味、姿态等 `observable` 投影；
3. **实际目击**：谁在场景中真正注意到什么，记录为感知/目击事实；
4. **人物知识**：每个角色（包括安娜）自己知道谁看到了什么、确信程度和来源，允许不完整或错误。

状态栏可绑定可见表现；本人面板显示自身状态和主观知识；叙述者视图显示客观可见、实际目击和人物知识三者，便于表现信息差与反应。

## 8. 建议的标准库分层

- `anatomy`：身体部位、孔道、生殖/泌尿道、解剖关系和基础尺寸；
- `sexuality`：唤起、快感、高潮、不应期、扩张、插入、体液与性反应；
- `intimacy`：同意、界限、安全词、关系结构、事后照护；
- `equipment` / `devices`：衣物、束缚、玩具、锁具、坠重、温度/冲击设备；
- `bdsm` / `play`（可选包）：权力交换、协议、惩罚/奖励、感官与高风险玩法；
- `exposure` / `perception`：覆盖、暴露、可见表现、目击与知识；
- `reproduction`（可选包）：周期、怀孕、泌乳、避孕与恢复。

优先实现通用原语和组合约束；具体癖好作为领域包里的类型/关系/变换配方，不要把几百种玩法逐一塞进内核。

## 9. 实施优先级

### P0：内核与通用状态

成年/同意/界限、身体部位及 `HasPart`、孔道与插入、唤起/快感/高潮、体液批次与守恒转移、设备穿戴/锁定/钥匙、覆盖与暴露、可见表现与目击、基本事后清洁与恢复。

### P1：常见玩法组合

贞操锁与钥匙持有人、阴囊坠/负重、扩张训练与上下限、射精量与不应期、玩具与束缚、拍打/温度/感官刺激、高潮控制、公开暴露与目击知识、权力交换协议、事后照护。

### P2：进阶或高风险玩法

悬吊/困境束缚、感官剥夺、拳交/大尺寸插入、尿道扩音与导尿、灌肠、蜡/冰/电/刀/针/血液、呼吸控制、催眠/精神控制角色扮演、泌乳/繁殖、多人/交换/公开表演。高风险项默认关闭，并强制声明明确同意、安全阈值、终止条件和恢复记录。

## 10. 待确认的设计问题

- 默认身体模型：初版由可选 `body` 模块用 `Profile`、通用 `Part` 语义标记、`PartStatus` 与 `Declares` 表达；世界模板和具体组合槽位由世界/故事声明。
- 哪些解剖部位是通用核心，哪些由角色卡/世界包按需声明？
- 性内容模块默认启用；旧档固定原模块清单并手动导入，不自动扩充。
- 精确数值和外观描述如何分层，哪些状态允许进入公开状态栏？
- CNC、催眠、精神控制、暴露等剧情玩法如何保存“角色扮演内拒绝”和“真实撤回同意”的区别？
- 高风险玩法的约束、伤痕/恢复、终止机制是否需要单独的标准库子模块？
