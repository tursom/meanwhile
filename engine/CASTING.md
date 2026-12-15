# 开局选角与跑团预设

新开局时打开管理台的选角区，或直接说「让安娜替换托管老师，白栀当美术老师，十分钟后来活动室」。选角仅在建档时生效。已有存档不会随预设、原角色卡或别的存档变动。要邀请一个**已经在另一条故事线中生活过**的人，请使用 [串门](README.md#世界故事与串门)。

## 预设与预览

本机管理接口见 [Story Server](../story_server/README.md)。离线示例从工作区根目录执行；前两条只读，后四条依次保存、查询、建档和删除预设：

```sh
python3 engine/story.py casting options --story daycare --start 第一次报到
python3 engine/story.py casting preview --story daycare --casting examples/party.json --seed 42
python3 engine/story.py preset save 巷口搭档 --casting examples/party.json
python3 engine/story.py preset list
python3 engine/story.py new 雾松小队 --story herbalist --preset 巷口搭档 --seed 42
python3 engine/story.py preset delete 巷口搭档
```

`preset save` 默认拒绝重名，只有明确覆盖时加 `--overwrite`。预设保存在 `saves/casting-presets.json`，只存选角配置，不存玩家答案、种子或动态状态。`--casting 文件` 与 `--preset 名` 二选一。`--casting -` 可读标准输入，但不能和 `--answers -` 同时用。预览应与建档使用同一故事、起点、创角卡、答案和选角配置；复用返回的 `seed` 固定随机候选。资源或预设有修改时重新预览。

[巷口搭档](../examples/party.json)只追加人物，省略地点，关系用 `relation` 指向同伴，因此可以直接用在托管班与林间药铺。包含原故事实例或房间 ID 的预设，换世界时应先重新选位；引擎不会静默删去不适配的人。载入后可改成本次的配置，不必覆盖原预设。

## 配置

```json
{
  "replace": {"teacher": {"card": "shared.anna", "adaptation": "role"}},
  "remove": ["doudou"],
  "add": {
    "art": {"card": "residents.baizhi", "adaptation": "custom", "occupation": "美术老师", "scene": "club", "arrival": "delayed", "after": 10},
    "friend": {"pool": ["residents.ali", "residents.zhiyu"], "relation": "同班同学", "arrival": "trigger", "trigger": "活动室开始画画"}
  },
  "relationships": {"teacher->art": "同事"}
}
```

- `replace` 保留原始实例 ID、原型、起点状态和剧情关系。`add` 新建独立实例，ID 用小写字母开头的英文、数字、下划线和短横线，最多 48 位。不能用 `external`，不能移除创角位。
- `card` 和 `pool` 二选一。每个池独立按种子和实例 ID 抽取一人，跨池可重复。同一张卡可以分饰不同角色，状态独立。卡先应用目标世界覆盖；不加载来源故事的系统、财产、关系或场景。未装配的原型不能凭空启用。
- `original`（追加默认）保留本来身份，去掉别的开场、示例和记忆。`role`（替换默认）保留来源卡的姓名、年龄和个性，借用目标岗位的职业、背景、语言和本起点回忆。`custom` 用身份适配为底稿，可指定 `name`、`occupation`、`supplement`。没有原岗位的新增角色可由 Agent 拟定本地职业和经历，确认后再建档。没有后台模型调用。预览不展示私密档案。
- `scene` 用目标地图 ID，省略时沿用原位置或起点。`relation` 表示创角人物对该 NPC 的关系称谓。`relationships` 是实例 ID 间的单向称谓，反方向需另写。不预设感情数值。
- `arrival` 默认 `immediate`。追加的有位置人物还可以 `delayed`（`after` 为从开局起算的正整数分钟）、`trigger`（`trigger` 为剧情条件）、`natural`（由叙述者安排初遇）。候场者不参与感知、行动、关系和时间结算，不能接管。待双方在场后启用关系，不要求同处一室。

## 加载资源包

`casting options` 的 `packages` 列出本机包、版本、直接依赖和故事自带项。用 `{"packages":["magic_ui","demo"]}` 选包；也可在 `new` 或 `casting preview` 后重复 `--package`，和预设合并。例如：

```sh
python3 engine/story.py casting preview --story daycare --package magic_ui --package demo
```

依赖由引擎递归加载，预览 `packages` 显示实际装配版本。指定包的类型、视图、规则、动作和资源投影按各自条件生效。只注册组件不等于给每个人挂载它；可用 `initial.components` 设初值。加载另一个故事包不会自动换地图、混入对方世界书或改变玩家。选定的目录随新档锁定。类型、版本或能力不兼容时先修正搭配。

## 任意角色开局

`casting.control` 选一个实例作为本次玩家，可以是故事原有人物或追加队友。它会随预设保存，建档时显式传入的顶层 `control` 优先。被选中的候场人物直接出场。创角问卷仍用于故事的 `initial_control`，不会拿孩子的问卷改老师。示例：

```json
{"control":"teacher","replace":{"teacher":{"card":"shared.anna"}}}
```

要用全库卡替换创角位，用 `{"replace":{"child":{"card":"residents.ali"}}}`。此时原位默认保留新卡身份，问卷可选题留空就不覆盖姓名、年龄等资料。原有 `player` 参数仍是故事依赖内的问卷模板，不能同时指定两个来源。要保留原班人马、自己扮演新人物，用 `{"add":{"guest":{"card":"residents.ali"}},"control":"guest"}`。

## 编辑开局数据

管理台中先选好阵容，再主动加载「开局数据」。离线预览可加 `--inspect`，管理预览请求可传 `"inspect":true`。只向有管理权限的用户展示，结果可能包含私密档案。`casting.initial` 在问卷、选角、世界默认值之后生效，且只影响这一次开局。预设只保存明确提交的改动。

```json
{
  "control": "teacher",
  "initial": {
    "characters": {"teacher": {"profile": {"identity": {"name": "林老师"}}, "body": {"stamina": {"current": 90}}}},
    "scenes": {"yard": {"name": "后院"}},
    "passages": {"back": {"a": "club", "b": "yard", "door": "open"}},
    "items": {"ball": {"name": "皮球", "location": {"scene": "yard", "relation": "at"}}},
    "relationships": {"teacher->child": {"trust": 50}},
    "world": {"weather": "小雨"},
    "memory": {"next": "有人在签到台前等你。"}
  }
}
```

可编辑 `characters`、`items`、`scenes`、`passages`、`relationships`、`components`、`graph`、`world`、`memory`。对象逐键合并，数组整体替换，`null` 是真实空值，`{"$delete":true}` 删除该键。人物增删和换卡用选角。位置根据控制对象派生，资源目录、能力原型、系统标识、历史与创世权限不属于初值。所有改动均需通过完整快照校验。按本档能力填写字段，物品不能既在背包又落在场景里；删房间要同步处理通道和人物位置。更改场景或人物身世时也要核对开场记忆，避免文字与实际状态冲突。

## 叙述与创作

`context` 的 `resources.waiting` 为叙述者资料。定时人物在到达或跨过约定分钟的回合末自动出场；希望在准确时间互动时把回合拆到该分钟。对自然或剧情触发型人物，叙述者核对条件后在普通回合顶层加入 `"arrivals":["friend"]`，不执行条件文字。先预演确认实际时间和位置，出场后下一回合才可移动、交易或修改其状态。一次出场不代表全世界都认识了此人。

剧情作者在 `narrative.Story` 的 `data.cast_rules` 中按原实例配置约束，如 `teacher: {min_age: 18}`、`doudou: {optional: true, min_age: 6, max_age: 12}`。未声明默认为必需。年龄有要求时不接受年龄未知的替代 NPC 卡，玩家本人选定的位置只提醒。移除会从起点删除本人和关联关系，其他强引用冲突会使开局失败。

在起点的记忆、动作、人物本起点回忆和世界书正文、关键词中用 `{{teacher.name}}` 引用本档姓名。只展开一层，不解释任意表达式。必需文本不要直接引用可移除人物。老故事写死的名字、惯用语和特定事件不会被自动猜测改写，选角时请核对。
