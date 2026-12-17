# 空间与物品原生动作

`spatial_actions.actions` 是支持的限定动作名集合。`spatial_actions.execute(state, action)` 接收已授权的普通字典，校验并原地执行**一项**动作，返回 `list[dict]`。角色引用绑定当前档实例，不能用人物卡、感知来源或物品名称代替。调用方负责授权、整轮隔离、顺序执行、记录结果和失败回滚。见 [GRAPH_REWRITES.md](GRAPH_REWRITES.md)。

例：两人同在卧室，安娜把手里的物品交给另一人，接收者再带它进入厨房。

```json
{
  "actions": [
    {"id":"give", "type":"inventory.Give",
     "roles":{"actor":"character:anna", "recipient":"character:tursom", "item":"item:polar_bear_doll"}, "params":{}},
    {"id":"walk", "type":"spatial.Move",
     "roles":{"actor":"character:tursom"}, "params":{"route":["living_room","kitchen"]}}
  ]
}
```

## 请求

每项均有 `id`、`type`、`roles.actor`。下表只列额外角色；`item` 使用 `item:实例ID`，`recipient` 使用 `character:实例ID`。`params` 内的路线、通道和摆放位置沿用原生 ID，**不加前缀**。不接受表外参数或角色。

| type | 额外角色 | params 示例 | 语义 |
| --- | --- | --- | --- |
| `spatial.Move` | 无 | `{"route":["living_room","kitchen"]}` | 非空逐段路线，不含起点；每段必须有打开的通道。更新位置、视线、姿态和派生地点。 |
| `spatial.SetDoor` | 无 | `{"passage":"bedroom_door","door":"closed"}` | 行动者必须在通道一端。门状态为 `open`、`closed` 或 `locked`，锁门先解锁到 `closed`，下一回合才能打开。 |
| `inventory.PickUp` | `item` | `{}` | 拾起同场、未被直接持有的物品，清空原位置。不能从他人随身容器中直接取物。 |
| `inventory.Drop` | `item` | `{}` 或 `{"location":{"target":"bag","relation":"inside"}}` | 放下本人持有的物品，默认落在当前房间，或给出完整 `spatial.Placement`。 |
| `inventory.Give` | `item`、`recipient` | `{}` | 双方须在同一实际房间并有物品栏。原持有人松手，接收者取得同一实例，不自动占手。 |
| `inventory.Hold` | `item` | `{"hand":"left"}` | 空手拿起自己物品栏中的物品；不能重复占两只手。 |
| `inventory.Release` | `item` | `{"hand":"right"}` | 指定手必须正拿着该物品；松手后仍在物品栏。 |
| `equipment.Wear` | `item` 或无 | `{"slot":"coat"}` 或 `{"slot":"coat","text":"灰色外套"}` | 带 `item` 时使用本人持有物品的名称，否则必须提供文字。只更新指定部位的描述。 |
| `equipment.TakeOff` | 无 | `{"slot":"coat"}` | 移除已有部位的描述，不创建或转移物品。 |

`inventory` 是直接持有的唯一事实，`hands` 只能是其子集。`outfit` 是文字映射，不是物品引用；同名物品不会互换身份，转交也不会按名称改衣着。物品位置只取自持有人或 `items.<id>.location`，容器内容物跟随外层位置。无位置的两个实体不能因位置同为 `null` 而交接。缺少能力时不补字段。

## 结算与接入

1. 在自动结算后的完整工作副本上执行队列。每项只访问执行时已有的实例。动作把意图转成原生字段编辑，经 `scenes.apply_native` 与旧入口共用门、路线、持有、手位、容器及房间检查；验证失败不发布该动作的任何写入。引擎仍需在整轮失败时丢弃工作副本。
2. 每项效果只含实际改变的字段，例如 `{"owner":"character:anna","field":"inventory","before":["polar_bear_doll"],"after":[]}`。前后值为独立快照，场景 `last_updated` 是结算时间戳，不作剧情效果。由调用方写入当轮 `turn.outcomes`；不新增图边、物品副本或第二份持有记录。
3. **队列完成后、`patch` 之前**，对有动作的回合取 `baseline = deepcopy(state)`，只用作 `scenes.finish(baseline, state, changes)` 的前态。无动作沿用 `previous`。否则例中的交接会被按旧持有人重新计算，误报跨房间取物。生命周期、历史差异等仍使用原步前快照。
4. 旧入口仍先应用门状态、再走 `routes`、最后批量结算取放，允许在旧入口同轮探索新增场景和物品。已有物品不能改名替换身份。可以在交接动作后用旧 `routes` 移动接收者，但不能手写覆盖动作写入、修改动作途经的门或通过另一人物的物品栏再次转移同一件物品。跨动作解锁间隔由 `finish` 核对本轮结果；单独调用 `execute` 不代表完成整轮校验。
5. `execute` 不走时，不运行或登记场景任务。`finish` 只调用一次。普通无空间回合无需构造地图或动作。

专项测试（在 `engine/` 目录运行）：`.venv/bin/python -B -m unittest -v test_spatial_actions`。
