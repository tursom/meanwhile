# 创世授权：意识化身与原生能力

以下操作只用于已授权的创世管理草稿，不是普通回合的 `changes` 或 `actions`。同一草稿按顺序处理，整批成功只追加一个零分钟管理节点。失败时丢弃工作副本。

例如在旧城区初遇起点，让行李箱拥有独立意识，通过安娜的直接授权观察现场，再把控制权交给这份意识：

```json
{
  "intent": "让旅箱通过一个直接授权站点感知现场",
  "operations": [
    {"op": "embody", "target": "item:suitcase", "id": "echo", "name": "旅箱"},
    {"op": "capability", "target": "character:echo", "add": ["perception.Network"], "sources": ["anna"]},
    {"op": "control", "target": "character:echo"}
  ]
}
```

结果是 `author.avatars.echo = "item:suitcase"`、`controlled_id = "echo"`。行李箱仍归原持有人，化身没有物理位置，`world.location` 为 `null`。它能接收安娜所在房间的现场信息，不能读取她的资金、记忆、背包或其他授权，也不能凭此取物。

## `embody`：建立绑定

- `target`（也可写 `ref`）是原实体的完整引用。通过 `authoring.exists(state, ref)` 校验，支持 `world`、场景、物品、原生人物、图实体、设施、配角、背景细节等。已有可控人物可以直接用 `control`。
- `id` 是新人物实例 ID，须符合 `[a-z][a-z0-9_-]{0,47}`，不能为 `external` 或与现有人物冲突。`name` 默认取 `id`。`control` 默认 `false`，显式 `true` 可立即接管。
- 每个原实体只能绑定一个化身，禁止自绑和化身链。新人物是独立的 `core.Entity`，没有原生能力、组件、原实体档案、私有状态或权限。绑定不替换实体，不跟随其位置，不把后续写入转发给它。
- 绑定保护原实体免遭闲置回收。主动删除、状态到期、访客离场或实例换代时，绑定变为 `null`；已创建的独立意识保留自己的身份、能力和控制权，不会随同名实例的重建自动重新绑定。

## `capability`：增减能力与调整感知

`target`（也可写 `who`）接受 `character:实例ID` 或实例 ID。`add`、`remove` 是能力限定名列表，可一起提交，省略表示空列表。保留能力的值不变，新字段按当前人物自己的档案和能力契约初始化，不修改共享原型、标准库清单或其他人物。

```json
{"op":"capability", "target":"character:echo", "add":["spatial.Located", "perception.Local"], "scene":"street"}
```

- 依赖按变更后的完整集合检查，不自动补齐。例如 `perception.Local` 依赖 `spatial.Located`，`anatomy.Hands` 依赖 `inventory.Carrier`。未知、未启用、重复或同增同减的能力都会报错。
- 仅在新增 `spatial.Located` 时必须给出已有场景 ID `scene`。位置不自动授予感官；已有位置不能用此字段改写，移动仍走 `routes`。
- `sources`（也可写 `observation_sources`）整体替换 `perception.Network` 的直接授权列表，填人物实例 ID。来源必须有有效位置和本地感知，不能重复或指向自己。省略保留现值，新挂载默认为空。可单独用 `{"op":"capability","who":"echo","sources":[]}` 撤销授权，再卸载网络能力。若要撤销某站点的本地感知，先移除所有观察者对它的授权。
- 卸载不会代为清空余额、知识、手持、授权等非初始字段。移除位置本身允许清除场景，但须先处理锚点、朝向、覆盖物、注视、持物和相关待执行动作。卸载社交能力前须先处理人物关系。无实际变化、未声明字段及不满足契约的操作会报错。

## `control`：切换控制

目标格式同 `capability`。必须是已登记且当前未受控的人物。切换只更新唯一的 `controlled_id`，按新受控者的物理位置同步 `world.location`，取消其尚未执行的 `pose` 任务。其他任务、物品和记忆不转移，游戏时间不变。

## 引擎接线

1. 管理入口负责鉴权、预演、版本检查和完整快照副本。初始化 `author.avatars` 后，将 `op` 属于 `author_actors.OPS` 的操作逐条交给 `author_actors.apply(state, op)`。它原地更新副本，不追加节点。
2. 整批由管理入口调用一次 `management_step`，通过 `normalize` 做最终校验。`state._validated` 的预期人物集合包含 `author.avatars.keys()`；存在创世数据时，在完整快照上经 `authoring.validate` 调用 `author_actors.validate(state)`，不可仅对局部感知切片检查绑定。
3. 测试（工作区根目录）：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest -v test_author_actors`。
