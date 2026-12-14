# 世界图与规则

使用 `python3 engine/story.py graph [--slot 档名] [--node 编号 | --step 步数 | --tag 标签] 子命令`，省略定位参数时使用当前档分支头。所有 `graph` 子命令只读。

```sh
python3 engine/story.py graph neighbors character:anna
python3 engine/story.py graph --slot 主线 path scene:kitchen scene:bedroom --projection smell
python3 engine/story.py graph --step 0 memories tursom --limit 5
python3 engine/story.py graph effects
python3 engine/story.py graph preview < draft.json
python3 engine/story.py graph gc --dry-run --after 15
```

`neighbors` 默认 `--projection all`，包括关门和禁用的关系。`path` 默认 `movement`，返回可行路径、代价和剩余强度，不可达时 `path` 为空。`effects` 查询当前规则命中，`preview` 从标准输入读取完整回合，试算结算后的自定义图、命中及变更键 `dirty`。预演后仍须从 `context` 取版本并正常提交一次，不能把试算结果当回合请求。

## 事实与索引

人物、场景、物品、设施引用分别使用 `character:anna`、`scene:bedroom`、`item:suitcase`、`facility:bedroom:bed`。内置 `LocatedIn`、`Carries`、`Placed`、`PartOf`、`Passage`、`Gaze`、`Feelings` 由快照派生。移动仍通过 `routes`，物品通过背包或位置，交易通过 `payments`，不手工复制一份关系。`event:标识` 是共享事件，`node:标识` 是自定义实体。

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

`items`、`graph.nodes`、`graph.edges` 和各组 `extensions` 都支持独立的 `lifecycle`。用已有字段表达位置、持有等派生关系，不要额外建边。类型、规则、人物、场景和事件本身不回收。旧档缺省保留，不对无边实体一刀切。

| policy | 设置与语义 |
|---|---|
| `permanent` | 不计时。省略生命周期或设为 `null` 同样保留；物品可用 `{"lifecycle":null}` 晋升，图声明整条替换，更新时记得带上仍需保留的策略和强度。 |
| `temporary` | 从创建或更换策略的回合末起算。`turns` 和 `minutes` 至少一项，均为正整数，同时设置时先到为准。互动不延长。 |
| `idle` | 同样的期限，从上次实际互动起算。属性变化、取放、启用或更新连接等可刷新。仅查询、路径计算、加载、自动倒计时、重复描写不续期。 |
| `scoped` | 指定 `scope`，例如 `{"policy":"scoped","scope":"picnic"}`。叙述者在活动结束的回合顶层传 `"end_scopes":["picnic"]`，不因人物短暂离开自动结束。已结束但仍受保护的对象在保护解除后清理。 |

玩家或 NPC 确实关注、提及、参与事件但未更改状态时，叙述者用顶层 `"touch":["item:tea","node:gem","edge:link","ext:world:clue"]` 标记。扩展格式 `ext:所有者:扩展键`，所有者可为 `world`、`scene:房间`、`character:人物`、`intimacy:人物`、`item:物品`、`relationship:甲->乙`。未知引用拒绝提交。不解析正文推断互动。已有扩展允许单独提交 `{"lifecycle":新策略或null}` 替换期限。旧 `remaining_minutes` 保持原先步前结算，不能与 `lifecycle` 并用。

**保护与清理。** 过期边先解除（`action: detach`），过期扩展先移除。其余到期物品和节点进入候选集合。从非候选实体、持有物、来客携带清单、待执行温度任务、规则来源、存活的 `ItemRef` 等追踪依赖。嵌套 `inside` 双向保留，其他结构定位由子物品保留目标；`near` 目标消失时物品落在原房间。启用的自定义边设 `"strength":"strong"` 才沿 `source → target` 保留，默认 `weak`。任务、约定、伏笔的文本不会自动保护对象，需显式建强引用或晋升。无根的到期孤点和环一起回收，附带清除失去端点的边。

物品和自定义节点默认 `action: delete`。需保留物理痕迹用 `demote`；多实体共用同一段精简描述时用 `summarize`。两者都必须由叙述者提供 `detail`（目标房间、键、公开文本），不会自动生成摘要。位置或事实变化时同步调整目标。相同键和文本只写一次；键已被更新或容量不足时暂缓回收，先整理细节再提交。不得将私密信息降级为公开描述。

**时钟与预演。** `tracking` 由引擎维护，零分钟剧情也算一回合，管理节点不计；`scene --after` 只模拟分钟。跨过分钟期限时按有效连接分段计算 `adjust`，回合末应用显式变更及互动再回收。`graph gc --dry-run` 模拟下一次无操作剧情回合，`--after` 默认 0 分钟。`graph preview` 可用真实草稿核对。本轮报告 `gc.removed` 列出触发原因，`gc.protected` 标记 `reference` 或 `detail_conflict`；`stats` 为预演后的数量、上限和达到 80% 的容量预警。两者不写档。正式提交只改变当前分支的新快照，历史仍可回看、分支、撤销。

## 可预演示例

下例用于 `herbalist`，不向其他世界注入魔法。新规则从本步结束时生效。下一步经过 5 分钟，水晶 `energy` 由 15 增至 25；`keeper` 可感知共鸣，如何反应由叙述者或控制者决定。

```json
{
  "input": "我连上水晶。",
  "narration": "水晶亮了起来。",
  "minutes": 1,
  "graph": {
    "node_types": {"Crystal": {"fields": {"energy": "Percentage"}}},
    "nodes": {"gem": {"type": "Crystal", "properties": {"energy": 15}}},
    "edge_types": {
      "Charge": {"source": "Character", "target": "Crystal"},
      "Resonance": {"source": "Crystal", "target": "Character"}
    },
    "edges": {
      "link": {"type": "Charge", "source": "character:traveler", "target": "node:gem"},
      "echo": {"type": "Resonance", "source": "node:gem", "target": "character:keeper", "transmittance": 0.5}
    },
    "projections": {"mana": {"edges": ["Charge", "Resonance"], "min_intensity": 0.05}},
    "rules": {
      "charge": {"kind": "adjust", "projection": "mana", "source": "character:traveler", "target": "Crystal", "field": "energy", "per_minute": 2, "reach": 3},
      "echo": {"kind": "signal", "projection": "mana", "source": "character:traveler", "target": "Character", "message": "感到共鸣", "reach": 3}
    },
    "events": {"glow": {"summary": "水晶首次亮起", "participants": ["traveler"], "witnesses": ["keeper"], "perspectives": {"keeper": "以为是灯光的反射"}}}
  }
}
```

## 约束

- `graph` 与 `changes` 平级。按组、按 ID 整条替换，`null` 删除，不写则保留。一次提交可同时声明和引用，也可同时移除一组引用；最终不能悬空。访客离场前先处理其图引用。字段和容量见 `schema turn`、`schema snapshot`。
- 类型大写开头；自定义属性只允许 `Text`、`Integer`、`Percentage`、`Boolean`，逐字段严格匹配。边类型 `source` 和 `target` 写类型名，边实例填完整实体引用。默认禁止自环、同类型同向重复，可在边类型设 `allow_self`、`unique`。单边可设 `enabled`、正整数 `cost` 和 `[0,1]` 的 `transmittance`。
- 投影按边类型选择，`direction` 为 `forward`、`reverse` 或 `both`。`passage` 决定如何处理房门，默认 `movement`。`sound` 穿过关闭或上锁的门代价 2，其余通行代价 1。`smell` 和 `movement` 不穿关门。声音、气味默认每段透过率 0.8，关门声音 0.35；通道上可用 `sound_transmission`、`smell_transmission` 单独调整。移动不衰减。
- 路径透过率逐段相乘，低于 `min_intensity`（默认 0.05）立即剪枝。信号有正整数 `reach` 代价上限，环境感知还受源房间的 `noise_range`、`smell_range` 限制。同一规则每个目标只命中一次，跳过源点；优先最低代价，同代价取最强。`intensity` 是剩余比例，`strength` 是剩余代价预算加一。环路不会反复累加。稠密图或接近 1 的透过率仍可能触及许多节点。
- `signal` 只提供感知，`scene` 包含该人及所在场景接收到的信号。`adjust` 只改自定义节点的 `Percentage`，可达时按固定 `per_minute` 结算，所有增量相加后截断到 0 至 100。按步前连接和本轮时长结算，再应用显式声明。禁止脚本、动态求值、写入人物意愿或绕开资金、控制权及场景校验。
- `events` 每个事件一条 `summary`，只登记有意义的参与者和目击者，不自动扩散给同场所有人。人物 ID 不加前缀，两组互斥。由此派生 `Participated`、`Witnessed`。默认沿用客观摘要，`perspectives` 只给误解或掌握部分信息的人填写。`memories` 默认当前受控者，按登记顺序取末尾 10 条，可设 1 至 100。`context` 仅附当前受控者最近 5 条，不展开全部事件；全局摘要、原始快照和图查询仅供叙述者核对，不能直接当成人物知识。
