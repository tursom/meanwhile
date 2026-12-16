# 世界图与规则

使用 `python3 engine/story.py graph [--slot 档名] [--node 编号 | --step 步数 | --tag 标签] 子命令`，省略定位参数时使用当前档分支头。所有 `graph` 子命令只读。

```sh
python3 engine/story.py graph neighbors character:anna
python3 engine/story.py graph --slot 主线 path scene:kitchen scene:bedroom --projection smell
python3 engine/story.py graph --step 0 memories tursom --limit 5
python3 engine/story.py graph memories tursom --relevant --limit 5
python3 engine/story.py graph effects
python3 engine/story.py graph preview < draft.json
python3 engine/story.py graph gc --dry-run --after 15
```

`neighbors` 默认 `--projection all`，包括关门和禁用的关系。`path` 默认 `movement`，返回可行路径、代价和剩余强度，不可达时 `path` 为空。`effects` 查询当前规则命中，`preview` 从标准输入读取完整回合，试算结算后的自定义图、命中及变更键 `dirty`。预演后仍须从 `context` 取版本并正常提交一次，不能把试算结果当回合请求。

## 事实与索引

**类型引用必须带命名空间**，不推断或补齐短名。原生节点 `core.Character`、`core.Scene`、`core.Item`、`core.Facility`、`core.Event` 的实例引用分别为 `character:anna`、`scene:bedroom`、`item:suitcase`、`facility:bedroom:bed`、`event:glow`。自定义实体和边仍用 `node:gem`、`edge:link`。`neighbors` 的 `type` 和 `memories` 的 `role` 返回限定名。

内置关系 `core.LocatedIn`、`core.Carries`、`core.Placed`、`core.PartOf`、`core.Passage`、`core.Gaze`、`core.Feelings` 由快照派生。移动仍通过 `routes`，物品通过背包或位置，交易通过 `payments`，不手工复制一份关系。

Pydantic 校验的快照是唯一事实源。`WorldGraph.commit(turn)` 原子返回新图，失败不改原图。`dirty` 是变更实体路径的集合，不是持久化补丁。NetworkX 只存标识、类别和计算权重；每次创建新的快照索引，不把派生数据写入 SQLite。`graph` 声明只影响当前分支。新游戏也可用 `starts.<起点>.graph` 初始化。

## 按需实体化与回收

一句修辞只写正文。可见、值得记住但无需独立结算的背景写 `changes.scenes.street.details`，例如 `{"tea":"桌角有半杯凉掉的红茶"}`。每个房间最多 24 条，每条 1 至 160 字，键沿用场景 ID 格式。按键合并，值为 `null` 则删除。`scene` 仅展示观察者所在房间的细节。不要写隐藏线索、内心或指令。叙述者按剧情更新、合并或清除此类文本，不自动转成实体。

例如在 `street` 检查红茶时，在同一次提交中清除重复背景并建物品：

```json
{
  "input": "我看看那杯茶。",
  "narration": "半杯红茶已经凉透了。",
  "minutes": 1,
  "changes": {
    "scenes": {"street": {"details": {"tea": null}}},
    "items": {"tea": {"name": "半杯凉茶", "lifecycle": {
      "policy": "idle", "turns": 10, "minutes": 180, "action": "demote",
      "detail": {"scene": "street", "key": "tea", "text": "桌角有半杯凉掉的红茶"}
    }}}
  }
}
```

`items`、`graph.nodes`、`graph.edges` 和各组 `extensions` 都支持独立的 `lifecycle`。用已有字段表达位置、持有等派生关系，不要额外建边。类型、规则、人物、场景和事件本身不回收。无边实体也按各自的策略处理。

| policy | 设置与语义 |
|---|---|
| `permanent` | 不计时。省略生命周期或设为 `null` 同样保留；物品可用 `{"lifecycle":null}` 晋升，图声明整条替换，更新时记得带上仍需保留的策略和强度。 |
| `temporary` | 从创建或更换策略的回合末起算。`turns` 和 `minutes` 至少一项，均为正整数，同时设置时先到为准。互动不延长。 |
| `idle` | 同样的期限，从上次实际互动起算。属性变化、取放、启用或更新连接等可刷新。仅查询、路径计算、加载、自动倒计时、重复描写不续期。 |
| `scoped` | 指定 `scope`，例如 `{"policy":"scoped","scope":"picnic"}`。叙述者在活动结束的回合顶层传 `"end_scopes":["picnic"]`，不因人物短暂离开自动结束。已结束但仍受保护的对象在保护解除后清理。 |

玩家或 NPC 确实关注、提及、参与事件但未更改状态时，叙述者用顶层 `"touch":["item:tea","node:gem","edge:link","ext:world:clue"]` 标记。扩展格式 `ext:所有者:扩展键`，所有者可为 `world`、`scene:房间`、`character:人物`、`intimacy:人物`、`item:物品`、`relationship:甲->乙`。未知引用拒绝提交。不解析正文推断互动。已有扩展允许单独提交 `{"lifecycle":新策略或null}` 替换期限。旧 `remaining_minutes` 保持原先步前结算，不能与 `lifecycle` 并用。

**保护与清理。** 过期边先解除（`action: detach`），过期扩展先移除。其余到期物品和节点进入候选集合。从非候选实体、持有物、来客携带清单、待执行温度任务、规则来源、存活的 `core.ItemRef` 等追踪依赖。嵌套 `inside` 双向保留，其他结构定位由子物品保留目标；`near` 目标消失时物品落在原房间。启用的自定义边设 `"strength":"strong"` 才沿 `source → target` 保留，默认 `weak`。任务、约定、伏笔的文本不会自动保护对象，需显式建强引用或晋升。无根的到期孤点和环一起回收，附带清除失去端点的边。

物品和自定义节点默认 `action: delete`。需保留物理痕迹用 `demote`；多实体共用同一段精简描述时用 `summarize`。两者都必须由叙述者提供 `detail`（目标房间、键、公开文本），不会自动生成摘要。位置或事实变化时同步调整目标。相同键和文本只写一次；键已被更新或容量不足时暂缓回收，先整理细节再提交。不得将私密信息降级为公开描述。

**时钟与预演。** `tracking` 由引擎维护，零分钟剧情也算一回合，管理节点不计；`scene --after` 只模拟分钟。跨过分钟期限时按有效连接分段计算 `adjust`，回合末应用显式变更及互动再回收。`graph gc --dry-run` 模拟下一次无操作剧情回合，`--after` 默认 0 分钟。`graph preview` 可用真实草稿核对。本轮报告 `gc.removed` 列出触发原因，`gc.protected` 标记 `reference` 或 `detail_conflict`；`stats` 为预演后的数量、上限和达到 80% 的容量预警。两者不写档。正式提交只改变当前分支的新快照，历史仍可回看、分支、撤销。

## 可预演示例

下例用于 `herbalist`，不向其他世界注入魔法。新规则从本步结束时生效。下一步经过 5 分钟，若没有手动编辑，水晶 `energy` 由 15 增至 25，连接 `rate` 由 3 增至 8；`keeper` 可感知共鸣，如何反应由叙述者或控制者决定。

```json
{
  "input": "我连上水晶。",
  "narration": "水晶亮了起来。",
  "minutes": 1,
  "graph": {
    "node_types": {"graph.Crystal": {"fields": {"energy": {
      "type": "std.Percentage", "label": "能量", "audience": "observable", "importance": "normal"
    }}}},
    "nodes": {"gem": {"type": "graph.Crystal", "properties": {"energy": 15}}},
    "edge_types": {
      "graph.Charge": {"source": "core.Character", "target": "graph.Crystal", "fields": {
        "rate": {"type": "core.Integer", "label": "流速", "audience": "endpoints", "importance": "high", "unit": "点/分"}
      }},
      "graph.Resonance": {"source": "graph.Crystal", "target": "core.Character"}
    },
    "edges": {
      "link": {"type": "graph.Charge", "source": "character:traveler", "target": "node:gem", "properties": {"rate": 3}},
      "echo": {"type": "graph.Resonance", "source": "node:gem", "target": "character:keeper", "transmittance": 0.5}
    },
    "projections": {"mana": {"edges": ["graph.Charge", "graph.Resonance"], "min_intensity": 0.05}},
    "rules": {
      "charge": {"kind": "adjust", "projection": "mana", "source": "character:traveler", "target": "graph.Crystal", "field": "energy", "per_minute": 2, "reach": 3},
      "accelerate": {"kind": "adjust", "projection": "mana", "source": "character:traveler", "target": "graph.Charge", "field": "rate", "per_minute": 1, "reach": 3},
      "echo": {"kind": "signal", "projection": "mana", "source": "character:traveler", "target": "core.Character", "message": "感到共鸣", "reach": 3}
    },
    "events": {"glow": {"summary": "水晶首次亮起", "participants": ["traveler"], "witnesses": ["keeper"], "perspectives": {"keeper": "以为是灯光的反射"}}}
  }
}
```

## 属性声明与单属性编辑

`node_types`、`edge_types` 的 `fields` 每种类型最多 24 项。每个字段是一个对象，只接受以下键：

| 键 | 约束 |
|---|---|
| `type` | 使用 `core.Text`（含非空白字符，最多 256 字）、`core.Boolean`、`core.Integer`、`std.Percentage`（0 至 100 的整数）或其他已注册标量类型，如 `magic.Charge`、`core.Decimal`。布尔值不是整数，不转换数字字符串或浮点数。 |
| `label` | 必填，非空白短文本，最多 32 字。 |
| `audience` | 节点和边均可用 `hidden`、`public`、`observable`；边还可用 `source`、`target`、`endpoints`。均不允许 `self`。 |
| `importance` | `critical`、`high`、`normal`、`low` 或 `none`。 |
| `unit` | 可选，非空白短文本，最多 12 字。与 `label` 一样不含换行或制表符。 |

除 `unit` 外结构各键必填。展示元数据不改变计算，原始快照和叙述者图查询仍含实际值。每个实例的 `properties` 必须与声明逐字段匹配。

例如安装[示例类型包](../packages/magic.ir.json)后，可把上例 `energy` 的声明换成 `{"type":"magic.Charge","label":"能量","audience":"observable","importance":"normal"}`，范围为 0 至 500。图中保留限定名，范围和操作权限从当前快照的 `definitions` 解析。`core.Decimal` 用精确十进制字符串，枚举须预先定义选项。图属性不接受 `std.Resource` 等复合值；即使没有实例，也会检查类型引用。

`public` 是对所有观察者公开的图属性，`hidden` 不进入面板。`observable` 节点要求与观察者或其所在场景有直接启用的边，不作传递推断；同类边要求两个端点都在可见范围。`source`、`target`、`endpoints` 只允许相应人物端点看到。禁用边不展示。`graph properties node:gem` 和 `graph properties edge:link` 可查看完整属性记录，不受面板过滤。

接上例，下一轮只改两个属性，不重写端点、权重或生命周期：

```json
{
  "input": "我调快流速，把能量调到 42。",
  "narration": "水晶的读数停在 42。",
  "minutes": 5,
  "graph": {"property_edits": {
    "edge:link": {"rate": {"increase": 1}},
    "node:gem": {"energy": 42}
  }}
}
```

先结算步前规则，再应用 `property_edits`，所以 `rate` 为 8 + 1 = 9，`energy` 直接设为 42。`rate` 是普通属性，不会改变规则的 `per_minute`。

- 只能指定已有的 `node:ID`、`edge:ID` 和已有属性；每个对象至少写一项。不能同时在 `nodes` 或 `edges` 整条声明、替换或删除同一对象。不能借此写入 `enabled`、`cost` 等边配置或内置实体。
- 直接写值要求 `set` 权限，整条替换同类型实例也不能借机改写只读值。数值类型可按其权限写 `{"increase": 1}` 或 `{"decrease": 2}`，只能选一个，增减量为正整数。手动设置或增减越界、写 `null` 或引用未知属性都会拒绝整轮，即使对象本轮即将回收。
- 操作只记录在 `turn.graph`，图中只保存结果。实际变化按原对象计入 `dirty`，例如 `graph/edges/link`，并按原生命周期规则刷新 `idle`；启用边的变化也算端点互动。只写回原值不续期。

## 延时属性操作

在回合顶层用 `timers` 按 ID 登记一次性任务，不要求启用 `spatial`。以下片段假设对象和组件已存在，且没有其他规则在到期回合写入相同属性：

```json
{
  "timers": {
    "pulse": {"after": 5, "owner": "node:gem", "field": "energy", "op": "increase", "value": 2},
    "stop": {"after": 8, "owner": "edge:link", "field": "rate", "op": "set", "value": 0},
    "cost": {"after": 8, "owner": "character:traveler", "component": "magic.Caster", "field": "mana", "op": "decrease", "value": 1}
  }
}
```

- `owner` 不带 `component` 时只接受自定义节点或边；带 `component` 时按 `components` 的主体、组件限定名与属性别名寻址。可同轮创建目标并登记。不能写原生字段、边配置或任意路径。`set` 传完整值，`increase`、`decrease` 传正整数。登记时按当前值试算，到期按届时值执行，沿用属性权限、引用和范围校验，不截断。
- `after` 是从本轮实际结束时起算的正整数分钟。快照 `timers` 按 ID 保存绝对分钟 `due`，随分支热帧保存；`turn.timers` 只记录本轮请求，读历史不重放操作。每轮最多提交 128 项，每个节点最多保留 128 项。ID 沿用图实例键格式，待办 ID 不可覆盖。用 `{"timers":{"pulse":null}}` 取消，未知 ID 报错；取消早于同轮到期执行。
- `schedule` 和 `timers` 共用同一条时间顺序。按 `due` 从早到晚，在本轮动作和手动编辑之前结算；同分钟先按登记顺序处理场景任务，再按任务 ID 字典序处理 `timers`。不同分钟可先后写同一属性；同一分钟的直接赋值或增减不能重复写同一属性。若与图规则、规则包或本轮手动写入冲突（包括整条替换或删除目标），或执行时越界，整轮拒绝，旧待办仍在。成功写入参与属性期限刷新，按本轮终点计算。
- 待办不保护目标免于回收。提前删除目标、更换图实例类型或属性值类型、卸载组件、回收目标或移除待设置的引用对象，会清理对应待办，之后复用 ID 不会恢复。局部视图无法验证引用时退回完整校验。

房间任务仍用 `schedule` 和快照 `pending`。`facility`、`lighting`、`pose`、`temperature` 分别占用房间的 `facilities.设施ID`、`environment.lighting`、人物的 `pose`、物品的 `temperature`。到期回合不能手写同一字段（即便写相同值）、清空其父字段，或用 `routes` 隐式改写该人物的动作。修改其他设施或湿度等同级字段不冲突。人物和物品离场、切换控制时的取消规则见[场景与空间](README.md#场景与空间)。

### 延时变换

假定本档的 `rewrites.transforms` 已声明 `demo.Dim`（角色 `gem` 为 `graph.Crystal`，无需参数），且 `rewrites.scheduled` 包含 `demo.Dim`。可用同一个 `timers` 入口登记动作，不能与属性任务的字段混用：

```json
{
  "timers": {
    "fade": {"after": 5, "action": {"id": "dim", "type": "demo.Dim", "roles": {"gem": "node:gem"}, "params": {}}}
  }
}
```

- 只允许已获调度许可的声明变换，不能调用原生动作，不能指定 `actor`、人物角色或人物引用参数，不因人物当前未受控制而例外。登记、读档和执行时都校验权限、角色和参数。执行时才匹配前置条件、计算效果；失败整轮回滚。删除或换型的角色实例、失效的引用参数会使待办取消，不会转交同名新实例。
- 用 `{"timers":{"fade":null}}` 取消。执行成功后，`turn.outcomes` 用任务 ID 生成 `@timer/fade`，`at` 记录到期分钟而非跳跃终点。预演不消费原待办，读取历史只还原当时的结果。
- [模拟中断](SIMULATION.md)时只执行实际断点及以前到期的旧任务，保留后续待办；原目标时间提交的新任务和取消请求一并丢弃。

## 约束

- `graph` 与 `changes` 平级。除 `property_edits` 外按组、按 ID 整条替换，`null` 删除，不写则保留。一次提交可同时声明和引用，也可同时移除一组引用；最终不能悬空。访客离场前先处理其图引用。字段和容量见 `schema turn`、`schema snapshot`。
- 回合在 `graph.node_types`、`graph.edge_types` 直接声明或删除的键只允许 `graph.` 加大写字母开头的 1 至 48 位英文字母或数字。注册表提供的 `magic.Crystal`、`magic.Channel` 等可直接引用，不能通过 `graph` 重写或删除。`graph.Crystal` 与 `magic.Crystal` 是两个不同类型。
- 边类型的 `source`、`target`、实例的 `type`、投影的 `edges` 和规则的 `target` 写完整类型名。边实例的两个端点和规则的 `source` 写实体引用。投影名称仍是 `mana`、`sound` 等键。默认禁止自环、同类型同向重复，可在边类型设 `allow_self`、`unique`。单边可设 `enabled`、正整数 `cost` 和 `[0,1]` 的 `transmittance`。
- 投影按边类型选择，`direction` 为 `forward`、`reverse` 或 `both`。`passage` 决定如何处理房门，默认 `movement`。`sound` 穿过关闭或上锁的门代价 2，其余通行代价 1。`smell` 和 `movement` 不穿关门。声音、气味默认每段透过率 0.8，关门声音 0.35；通道上可用 `sound_transmission`、`smell_transmission` 单独调整。移动不衰减。
- 路径透过率逐段相乘，低于 `min_intensity`（默认 0.05）立即剪枝。信号有正整数 `reach` 代价上限，环境感知还受源房间的 `noise_range`、`smell_range` 限制。同一规则每个目标只命中一次，跳过源点；优先最低代价，同代价取最强。`intensity` 是剩余比例，`strength` 是剩余代价预算加一。环路不会反复累加。稠密图或接近 1 的透过率仍可能触及许多节点。
- `signal` 只以节点为目标，`scene` 包含该人及所在场景接收到的信号。`adjust.target` 写自定义节点或边的**类型名**，`field` 必须是支持增减（`additive`）的数值字段。按步前连接分段结算，命中时按固定 `per_minute`（−100 至 100 的非零整数）乘有效分钟数，不按强度缩放。同一属性的所有增量相加后按类型上下限截断一次，例如 `std.Percentage` 截断到 0 至 100。不要与[规则包](RULESETS.md)重复结算同一属性。禁止脚本、动态求值、写入人物意愿或绕开资金、控制权及场景校验。
- 边目标必须能按投影方向实际穿过，计入该边自身的代价和透过率后仍须满足 `cost <= reach`、`intensity >= min_intensity`。未选入投影、禁用或已到期的边不参与传播或命中。边不必属于到终点的最短路径；平行边分别计算，同一条边经双向、环路或多条路径命中时每条规则只算一次。`effects` 用 `edge:ID` 返回目标，规则来源仍是节点。
- `events` 每个事件一条 `summary`，只登记有意义的参与者和目击者，不自动扩散给同场所有人。人物 ID 不加前缀，两组互斥。登记即授权该人获得个人 `perspectives` 或没有覆盖时的 `summary`，因此有误解、秘密或信息不全时必须填个人视角。提交时分别写入主体作用域，角色关系为 `core.Participated` 或 `core.Witnessed`。移除客观事件、移除受众不抹掉既有经历；同名实例换代不继承。回退到事件前则该经历也不存在。
- `graph memories` 默认当前受控者，按登记顺序取末尾 10 条仍可召回的经历，可设 1 至 100。`--relevant` 返回含最近列表和相关投影的认知对象，`--limit` 只控制最近列表。`context` 附当前受控者最近 5 条及可用的相关投影；`scene --as` 只附指定观察者的投影。查询不巩固记忆。全局摘要、原始快照和图查询仅供叙述者核对，不能直接当成人物知识。
- 人物实际复述或主动回想时才随回合提交 `{"graph":{"recall":{"keeper":"glow"}}}`。每个主体每轮最多一条，必须是本人尚能召回且标识唯一的经历，不能与该事件的编辑并用。即使原事件已经回收，仍从主体自己的记录结算；预演不写回。
- 安装 `speech.LocalSpokenV1` 规则的故事（如新版 `old-town` 新档）会按[现场发言](VIEWS.md#现场发言)动作的实际执行顺序自动登记发言和听觉经历。规则面向具备 `perception.Local`、`cognition.Memory` 和实际位置的实例；使用 `sound` 代价上限 2，强度至少 50 才能听清，受听觉或发言限制时降级或阻断。不经观察来源转发，不自动确认身份或写 `knowledge`。`spoken_数字` 是本人专用标签，可随 `graph.recall` 引用；不要用 `graph.events` 重复登记。旧档沿用锁定规则，不补写历史。
- `context` 出现【动作经历】时，`recognition.actions` 中列出的 `inventory.Give` 会给直接交付双方记录各自经历，`spatial.SetDoor` 只给实际改变门状态的人记录。两者都要求有位置、`perception.Local` 和 `cognition.Memory`。动作失败、重复设置相同门状态、手动编辑字段或仅写正文不生成这些记录。`acted_数字` 与发言共用本人局部序号，实际回想仍用 `graph.recall`；正文 `Utterance` 只能引用发言。
- 如需同时保留客观事件，可在同一回合写 `"graph":{"events":{"gift_log":{"summary":"玩偶完成交付"}},"event_sources":{"gift_log":"give1"}}`，其中 `give1` 是本轮实际产生经历的动作 ID。关联事件必须为新事件且不带参与者或见证者；同一动作只可绑定一次。未关联的手工事件不会按文本自动去重，另有主观解释时须与动作事实区分。
- 关联随事件实例保存。以后可修正客观摘要，不得换绑、补参与者、见证者或个人视角。删除不撤销当事人经历；之后复用标签会创建独立事件。首次接受新自动经历把该历史线的私有清单升级到 `meanwhile.scopes/3`，需配套新版 Native 和宿主；预演不升级，旧历史不补绑。详见[来源保护](CONDITIONAL_REDUCTION.md#21-发生和客观事件)。
- 同一发生向同一主体代次重复投递相同内容时不重复记录、建立线索或巩固。内容冲突则整批拒绝。另一次实际执行即使动作 ID 和原话都相同，仍是新经历。重投只在受信宿主内部核对，没有新的回合字段。
- 新版 `old-town` 还声明了 `recognition.version: visual/1`。`recognition.marks` 按角色卡限定 ID 给新档人物设置可观察的 `core.Text` 扩展 `visual_mark`。听者可关联听清的发言者，说话者可关联明确指定或紧邻应答的[交谈对象](VIEWS.md#现场发言)。两者都要求本人当时同室、视线开放且特征无歧义。重逢时从本人当前可见标记精确匹配，跨房间、借用感知、改名和主持关键词不能代替该证据。遮挡或伪装时应同步隐藏或更改可见标记；不会从正文猜测外观变化。
- `recognition.surroundings:true` 时可用同室物品和所在场景的可观察 `visual_mark` 关联发言经历。`recognition.topics` 最多 64 个词，当前回合本人说过或听清的原话才能触发话题；主持关键词只能缩小受控者话题范围。现场线索按人物或物品、话题、地点的优先级检索，不从普通正文或全局历史推断。
- `context` 的 `relevant_memories` 和 `scene --as` 的 `cognition.relevant_memories` 最多三条，排除该入口最近列表中的经历。`relevant_complete:false` 表示计算未完成，不能推断角色已经遗忘。查询不会巩固或建立身份知识，`graph memories` 原时间顺序不变。旧档未启用此规则时不返回新字段，不用旧署名补建关联。详见[交付设计](COGNITION_DELIVERY.md)。
