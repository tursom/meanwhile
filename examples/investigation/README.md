# 克系调查团 · v2 选团与开局

**给玩家只发所选的「简报」**。每团一名受控调查员，主持人操作工作台，扮演其余人物。「主持人本」、蓝图、看板与回执会透露谜底。以下 40 项按玩法来源排列，都是独立原创故事，不是所列商业模组的原文、译本或官方改编。另有此前的《雾港来信》《井下无风》。

## 先开哪一团？

- 想试一个能亲手验证的空间怪谈，选 [36 四楼不存在](fourthfloor/players.md)。
- 喜欢扮演、辨认身份和彼此矛盾的证词，选 [35 白塔疗养院](whitetower/players.md)。
- 想在追逐中兼顾其他人，选 [33 雨停之前](downpour/players.md)。
- 想先跑一晚再决定是否连载，选 [18–24 的四章战役](#四章战役)。每部都有可结算的阶段结果。

## 开局

按[仓库说明](../../README.md#从源码启动)使用配套的 v2 引擎和编译器。每团新建一个工作区，分支与作用域都用 `main`。表中只需选**一个** `story.*` 根包，宿主自动带入 [rules.investigation](../../packs/rules/investigation/blueprint.mw)。不要导入旧包或旧存档。

**01–40 统一入口**：初始节点只填 `investigator`。打开「世界工作台」，点「开局」，核对调查员节点和姓名；创世预演后由人确认并应用。初始侦查 55、理智 60，其他资源与限制见各团主持人本。先读本团的开场，等玩家回应，别把工具栏上的选项当成玩家已经做出的决定。

| 此前的团 | 给玩家 | 给主持人 | 根包 | 初始节点 / 首次操作 |
|---|---|---|---|---|
| 雾港来信 | [晨报委托](harbor/players.md) | [港口照相馆](harbor/README.md) | `story.harbor` | `reporter` / 晨报开局 |
| 井下无风 | [出发简报](pilbara/players.md) | [红石 7 号](pilbara/README.md) | `story.pilbara` | `investigator` / 报到 · 选开场 |

## 经典调查与生存

| 编号 | 剧本与材料 | 侧重点 | 玩法参考 | 根包 |
|---|---|---|---|---|
| 01 | 墙里落雨 · [简报](wetwall/players.md) / [主持人本](wetwall/README.md) | 老宅、房契与墙内雨声 | The Haunting | `story.wetwall` |
| 02 | 守灰人的遗嘱 · [简报](ashvow/players.md) / [主持人本](ashvow/README.md) | 临终委托与仪式还原 | Edge of Darkness | `story.ashvow` |
| 03 | 雾线以北 · [简报](fogline/players.md) / [主持人本](fogline/README.md) | 索道追猎与无线电救援 | Dead Light | `story.fogline` |
| 04 | 盐钟岛 · [简报](saltbell/players.md) / [主持人本](saltbell/README.md) | 潮差、礁道与求救 | The Lightless Beacon | `story.saltbell` |
| 05 | 梨园休养所 · [简报](orchard/players.md) / [主持人本](orchard/README.md) | 果树嫁接与探访记录 | The Sanatorium | `story.orchard` |
| 06 | 玻璃拍卖行 · [简报](bidglass/players.md) / [主持人本](bidglass/README.md) | 古物竞价与秘密交易 | The Auction | `story.bidglass` |
| 07 | 借书人不在册 · [简报](marginalia/players.md) / [主持人本](marginalia/README.md) | 私人藏书与失踪者的意愿 | Paper Chase | `story.marginalia` |
| 08 | 窑火镇 · [简报](kiln/players.md) / [主持人本](kiln/README.md) | 小镇沙盒与派系利益 | Blackwater Creek | `story.kiln` |
| 09 | 冷舱值班表 · [简报](driftice/players.md) / [主持人本](driftice/README.md) | 漂流船、密闭搜救与温度 | The Derelict | `story.driftice` |

## 日式悬疑与身份题材

| 编号 | 剧本与材料 | 侧重点 | 玩法参考 | 根包 |
|---|---|---|---|---|
| 10 | 杯底月食 · [简报](teacup/players.md) / [主持人本](teacup/README.md) | 限时密室与器物实验 | 毒汤 | `story.teacup` |
| 11 | 白夜客栈 · [简报](snowed/players.md) / [主持人本](snowed/README.md) | 封山旅舍与同行者猜疑 | 雪山密室 | `story.snowed` |
| 12 | 多出来的绳结 · [简报](ropeway/players.md) / [主持人本](ropeway/README.md) | 高山探路与结组次序 | 疯狂山脉 | `story.ropeway` |
| 13 | 昨日的指纹 · [简报](reflection/players.md) / [主持人本](reflection/README.md) | 同一性与记忆连续性 | 沼泽人思想实验 | `story.reflection` |
| 14 | 无声的返场 · [简报](downbeat/players.md) / [主持人本](downbeat/README.md) | 乐队秘密与多轨录音 | 谁杀死了摇滚乐 | `story.downbeat` |
| 15 | 合租条款 · [简报](lease/players.md) / [主持人本](lease/README.md) | 同住者的承诺与私人空间 | 同居人 | `story.lease` |
| 16 | 紫丁香案卷 · [简报](lilac/players.md) / [主持人本](lilac/README.md) | 刑警团队与旧案异议 | 庭師は何を口遊む | `story.lilac` |
| 17 | 请留一个空位 · [简报](placecard/players.md) / [主持人本](placecard/README.md) | 席位、邀约与信息差 | 规则密室题材 | `story.placecard` |

## 四章战役

每部都以四个可实际游玩的章节构成一场紧凑的原创战役。章节间保留同一工作区和分支，下一次读工作台上的进度再续场，不要重复开局。先前的调查结果和承诺会影响后续选择。

| 编号 | 剧本与材料 | 侧重点 | 玩法参考 | 根包 |
|---|---|---|---|---|
| 18 | 逆行子午线 · [简报](meridian/players.md) / [主持人本](meridian/README.md) | 跨洲组织与情报去向 | Masks of Nyarlathotep | `story.meridian` |
| 19 | 车票背面的国境 · [简报](timetable/players.md) / [主持人本](timetable/README.md) | 跨国列车与沿途通关 | Horror on the Orient Express | `story.timetable` |
| 20 | 冰盖下的潮汐 · [简报](blueice/players.md) / [主持人本](blueice/README.md) | 极地远征与补给 | Beyond the Mountains of Madness | `story.blueice` |
| 21 | 无门档案馆 · [简报](archive/players.md) / [主持人本](archive/README.md) | 秘密结社与内部权限 | Shadows of Yog-Sothoth | `story.archive` |
| 22 | 极光收报人 · [简报](aurora/players.md) / [主持人本](aurora/README.md) | 多方预警与灾变时限 | The Fungi from Yuggoth | `story.aurora` |
| 23 | 天空的第二枚邮戳 · [简报](airmail/players.md) / [主持人本](airmail/README.md) | 航空冒险与阵营变化 | The Two-Headed Serpent | `story.airmail` |
| 24 | 尚未出生的证人 · [简报](heirloom/players.md) / [主持人本](heirloom/README.md) | 两代调查与遗留因果 | Eternal Lies | `story.heirloom` |

## 现代异常调查

| 编号 | 剧本与材料 | 侧重点 | 玩法参考 | 根包 |
|---|---|---|---|---|
| 25 | 失物交割单 · [简报](effects/players.md) / [主持人本](effects/README.md) | 遗物清点与交接责任 | Last Things Last | `story.effects` |
| 26 | 消去第九行 · [简报](chalk/players.md) / [主持人本](chalk/README.md) | 异常算式与案件现场 | The Last Equation | `story.chalk` |
| 27 | 墙里的磁带 · [简报](magnetic/players.md) / [主持人本](magnetic/README.md) | 宅邸声场与录音重建 | Music from a Darkened Room | `story.magnetic` |
| 28 | 双盲星图 · [简报](parallax/players.md) / [主持人本](parallax/README.md) | 观测设施与盲测协议 | Observer Effect | `story.parallax` |
| 29 | 候诊室的昨天 · [简报](clinic/players.md) / [主持人本](clinic/README.md) | 求助顺序与公共通报 | Sick Again | `story.clinic` |
| 30 | 失焦城 · [简报](falsecity/players.md) / [主持人本](falsecity/README.md) | 寻人与城市现实偏移 | Impossible Landscapes | `story.falsecity` |
| 31 | 两层之间的戏院 · [简报](mezzanine/players.md) / [主持人本](mezzanine/README.md) | 幕间出现的建筑空间 | The Night Floors | `story.mezzanine` |
| 32 | 连线小镇 · [简报](callbox/players.md) / [主持人本](callbox/README.md) | 小镇话务与异常联络 | Convergence | `story.callbox` |

## 八个原创设想

| 编号 | 剧本与材料 | 入场悬念 | 根包 |
|---|---|---|---|
| 33 | 雨停之前 · [简报](downpour/players.md) / [主持人本](downpour/README.md) | 暴雨封路，服务区监控里的车多出一名乘客。 | `story.downpour` |
| 34 | 第七码头 · [简报](pierseven/players.md) / [主持人本](pierseven/README.md) | 潮水快封住码头，灯号从哪边来？ | `story.pierseven` |
| 35 | 白塔疗养院 · [简报](whitetower/players.md) / [主持人本](whitetower/README.md) | 值班人数分毫不差，可每个人都说自己是医生。 | `story.whitetower` |
| 36 | 四楼不存在 · [简报](fourthfloor/players.md) / [主持人本](fourthfloor/README.md) | 三层公寓寄来 402 室的催缴单，签名是你的。 | `story.fourthfloor` |
| 37 | 最后一班卧铺车 · [简报](sleeper/players.md) / [主持人本](sleeper/README.md) | 熄灯后的卧铺车厢，乘客和铺位还能一一对应吗？ | `story.sleeper` |
| 38 | 零号观测室 · [简报](zero/players.md) / [主持人本](zero/README.md) | 两条互相矛盾的实验记录，哪一条会留下？ | `story.zero` |
| 39 | 雪线以上 · [简报](snowline/players.md) / [主持人本](snowline/README.md) | 高处氧气有限，继续走和折返分别要付什么代价？ | `story.snowline` |
| 40 | 没有出生记录的人 · [简报](birthmark/players.md) / [主持人本](birthmark/README.md) | 档案里找不到的人，为什么每个人都记得？ | `story.birthmark` |

## 一次检定怎么处理

1. 先听玩家想做什么、用什么办法。若结果明确，直接描述。需要检定时，先交代风险和失败后仍可做的事；不要让一次失败堵死唯一线索。
2. 选实际行动，核对调查员、检定项目和缘由。单号用未占用的节点名（如 `check01`），**不填点数**。动作使用 `let roll = random(1, 100)`，点数不高于当时目标即成功。具体代价由各团决定，不是引擎写死的规则。
3. 看回执和 `rules.investigation.CheckHistory`。目标取检定前的数值，扣理智最低扣到零，原单与后果同时提交。不要用检定宣布人物在想什么。现场有谁、谁听见、是否转告，按各自经历处理。
4. 查询旧单不再抽取。若通过客户端验稿、提交或重试，保留同一草稿、修订和 `batch.request_id`。换请求 ID 会开启另一条随机序列；不要反复预演挑结果。单号标识世界里的记录，不能替代事务请求 ID。

[事务随机数](../../docs/v2/meanwhile_language.md#事务随机数)也能用于等待时间、事件概率等。这里用简化百分制，不是完整规则书。引擎只结算声明过的条件与后果；线索的意义、人物的承诺和终局抉择仍在桌上决定。
