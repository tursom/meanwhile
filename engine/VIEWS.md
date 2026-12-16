# TurnView：故事的回合视图

`views.turn` 就是玩家看到的整轮 Markdown。实际配置见[旧城区](../stories/old-town.yaml)和[林间药铺](../stories/herbalist.yaml)。在管理台「故事」编辑 `views` 或直接写故事 YAML。只展示正文时只留 `ui.Narration`。没有指定 `turn` 时先沿用世界配置，否则使用内置布局。

```yaml
views:
  widgets:
    story.Other:
      layout: ui.Lines
      children:
        - {widget: ui.Name}
        - {field: pose_brief, fallback: pose, label: false}
        - {field: outerwear, label: false, renderer: ui.Quote}
  turn:
    children:
      - {widget: ui.Narration, style: novel}
      - {widget: ui.Divider}
      - {widget: ui.SceneHeader, fields: [day, location]}
      - {field: cash, label: false, renderer: ui.Badge}
      - {field: body.stamina, renderer: ui.Progress, below: 30}
      - {widget: story.Other, repeat: visible_others}
      - {slot: effects}
      - {widget: ui.Effects, importance: [critical, high]}
```

## 配置

- `turn` 和命名控件都包含 `children`。`layout` 可选 `ui.Column`（默认空行）、`ui.Row`（同一行）、`ui.Lines`（换行）、`ui.Quote`。命名控件可嵌套，最多 16 层，静态展开不超过 256 项，拒绝循环。默认主体是节点受控者，不能嵌套重复或重复正文。
- 命名控件加 `repeat: visible_others` 后，遍历受控者通过本地感知和直接授权的 `sources` 看到的其他实体，按实例 ID 去重、排序。`ui.Name` 默认在远端实体名称后标注所在房间。无位置的受控者也能看到授权现场，但不能读取来源的私有属性或继承其其他授权。
- `ui.SceneHeader` 可加 `title` 和有序 `fields`：`day clock weekday occasion weather location`。缺值自动跳过。`ui.Name` 可用 `title: 你` 覆盖姓名。`ui.Divider` 在布局首尾自动省略。
- `field` 只能绑定人物已声明的属性或组件字段，例如 `cash`、`body.stamina`、`magic.Caster.mana`。`label` 可用布尔值或自定义名称。`below` 比较实际数值，不是比例。未挂载、未初始化和玩家不可见的值不输出。普通控件可用 `fallback` 指定同类型的备用属性，只能从已过滤的结果中取值；临场控件不支持回退。
- 示例中 `pose_brief` 缺失时按配置回退到 `pose`；换动作时可同时写两者，不提供新摘要则清除旧摘要。`outerwear` 是只取 `coat/home/top/bottom/shoes` 的派生属性，不会展示整张衣着表。不要在动作文字中重复衣着或写入隐藏信息。
- 默认按类型选择格式。可显式指定 `ui.Money`、`ui.Percentage`、`ui.Progress`、`ui.Text`、`ui.Badge`、`ui.Quote`。进度条需要有范围的整数或资源，容量取实例值。金额使用世界货币。`ui.Effects` 列出前面尚未绑定的可见属性，按重要性排序，默认最多 6 项（`limit` 可设 1 至 24），一般放在最后。`panel` 仍是独立的详细面板。
- 故事的 `story.*`、世界的 `world.*` 和包的 `包名.*` 分别声明。视图包使用精确版本 `requires` 与 `requires_types`，所有依赖均须选中。运行时只加载声明数据，不执行作者代码。修改布局或 `ui.Narration.style` 会影响历史回看；原请求的幂等回执不重新渲染。

## 写正文

纯叙事用字符串；需要不同排版或插入交易时用非空块数组。`ui.Narration` 必须恰好出现一次，`style` 选 `novel`、`dialogue` 或 `script`。例如：

```json
{
  "input": "我把房租付给安娜。",
  "minutes": 1,
  "narration": [
    {"type":"narrative.Paragraph","text":"安娜把纸币一张张数完。"},
    {"type":"narrative.Event","payment":0},
    {"type":"narrative.Dialogue","speaker":"anna","language":"ru","text":"Спасибо.","translation":"谢谢。"}
  ],
  "payments": [{"from":"tursom","to":"anna","amount":6000,"reason":"房租"}]
}
```

`payment` 是本轮 `payments` 的零基下标，限受控者参与的交易。引擎按实际收支保存每笔完成时的余额，禁止从草稿传 `payment_balances`。`Event` 目前只支持支付事件。场外模拟中断会舍弃未完成的草稿。

`Paragraph/Action/Sound/Heading` 传 `text`；`Thought/Message/Letter` 另可传 `speaker`；`Dialogue` 必须提供发言者实例 ID，`language`、`translation` 可选；`SceneBreak` 仅传 `type`。以上都带 `narrative.` 前缀。`views.blocks` 可声明额外文本块，如 `story.Letterhead: bold`，样式限 `quote/italic/bold/plain`。这些是作者写给玩家的正文，不会自动推断人物已知事实。正文篇幅和历史节选只看文字、译文，不算交易和控件。

自定义块的格式随正文保存。例如本轮使用 `{"type":"story.Letterhead","text":"来信"}`，结算后只读字段 `turn.narrative_blocks` 记录 `{"story.Letterhead":"bold"}`，不复制未使用的声明。草稿不能提供此字段。此后即使改成 `quote` 或删除该声明，回看本轮仍显示 `**来信**`。保存的契约必须与本轮使用的块名完全匹配；缺失、冗余或格式无效均拒绝读取，不能用布局回退掩盖存档损坏。

### 现场发言

`context` 出现【现场发言】时，普通回合可把共同语言的实际台词写在 `speech.Say` 中，正文只引用本轮动作 ID。例如新版 `old-town` 的「初遇」街道：

```json
{
  "input": "我停下来听她说。",
  "minutes": 1,
  "actions": [{"id":"hi","type":"speech.Say","roles":{"actor":"character:anna","room":"scene:street"},"params":{"words":"我叫安娜。"}}],
  "narration": [{"type":"narrative.Utterance","action":"hi","anonymous":true}]
}
```

`words` 为非空原话，最多 240 个字符。发言时人物必须位于指定房间。阻断发言时拒绝动作。台词只在 `speech.Say` 写一次，`Utterance` 不再填 `speaker` 或 `text`。受控者在发言当时与说话者同室、视线未受限且听清时，引用自动生成带该实例显示名的 `Dialogue`，沿用小说、剧本或引用式排版。本人发言保留「你说」。

显示名是给读者辨认台词用的，不写入听者的姓名知识。初遇尚未揭名、伪装等场景可像上例加 `anonymous:true` 隐去署名。跨室或视线受限时即使听清也只显示「有人说」；未听清不显示署名和原话，听不到则省略该块。可能完全听不到时另写一段可感知的正文。重复引用不重复登记。手写的 `Dialogue` 只负责展示，不能代替现场发言引用。

**交谈对象**：明确对某人说话时，`speech.Say` 的 `roles` 可加 `"addressee":"character:tursom"`。必须是发言当时同室的另一实例，可用 `expected_generations.addressee` 校验代次。它不是收件人名单，不改变声音传播、署名或其他人的经历权限。发言者当时能唯一辨认对方时，本人的原话可随重逢唤起。没有明确对象时只对同轮紧邻的应答使用线索：本人刚听清、看清上一位说话者，当前 `gaze` 又指向相同的可辨认特征。仅同室、仅注视、跨回合或中间执行了其他动作都不足以自动关联。多人交谈优先明确指定，不要从正文猜测。

**受限感知**：`play.SensoryDeprivation.sight` 为 `reduced` 或 `blocked` 时，角色视图不展示他人姿势、穿着、位置、房间可见物品和细节。本人状态与可接收的声音、气味独立保留。感知来源同时受观察者与来源本身的限制。`context` 的主持资料仍不是角色视图。

查看[个人经历](GRAPH.md)用 `graph memories` 或 `scene --as 实例ID`。`rendered` 是受控者看到的文字；原生 `actions`、`outcomes`、快照和主持接口仍含叙述者资料，不能把完整 API 对象直接交给角色。

**严格发言署名**：在 `Utterance` 上加 `"subjective":true`，或由故事声明 `recognition.attribution: subject`。只有听清、当时能在同室唯一辨认且本人已有称呼依据时才显示别名，否则写「有人说」。`anonymous:true` 始终优先隐名。称呼在发言时固定，不由本轮稍后的修改或回看时资料决定。这只约束发言引用，不隐藏主持资料或其他控件中的姓名。

启用 `visual/1` 时，称呼依据为听者身上一对 `audience: self` 的 `core.Text` 扩展：`address_mark_a` 为本人认得的可见特征，`address_name_a` 为本人使用的称呼；后缀 `a` 是任意本地配对标识。仅在剧情确有依据时登记。不同称呼冲突、缺少配对、特征不可见时不署名。台词文本不会自动建立称呼。

## 临场控件和视图包

游戏中可在声明 `local.*` 组件的同一回合新增 `view_widgets`，例如在 [TYPES.md](TYPES.md) 的电池示例中同时提交：

```json
{"view_widgets":{"local.Meter":{"slot":"effects","children":[
  {"field":"local.Battery.charge","renderer":"ui.Progress"}
]}}}
```

只能新增 `local.*` 名称，绑定受控者的注册组件字段，使用内置渲染器，插入 `turn` 根部预留的命名插槽。每节点最多 32 个临场控件，每个最多 8 个字段。卸载组件后字段不再显示；声明随节点存放在存档对象池，撤销、分支和复制各自还原。

[魔力视图包](../examples/magic_views.py) 使用 [Python SDK](view_sdk.py) 生成 [JSON IR](../views/magic_ui.ir.json)。在工程根目录运行 `PYTHONPATH=engine engine/.venv/bin/python examples/magic_views.py`。给故事加 `type_packages: [magic]` 和 `view_packages: [magic_ui]`，再在 `children` 中插入 `{widget: magic_ui.CasterStatus}`。角色挂载 `magic.Caster` 后显示自定义进度条。

## 校验与回看

开档严格校验整个布局。预演和提交时，新增临场控件必须能绑定到当前布局和节点类型，本轮使用的自定义块必须有当前声明。旧控件失效不会阻止读取快照或继续普通回合，也不会让新声明绕过校验。

回看时按节点保存的类型链接当前布局。若字段不再匹配、视图包缺失、依赖版本不符或旧控件的插槽消失，整轮改用内置基础布局，不挂载临场控件。`views list` 或 `views describe ui.Turn` 返回实际使用的布局，并在回退时附 `fallback: true` 和 `diagnostics`。诊断不插入正文。修复配置后重新回看即可，原存档的控件声明保持不变。

```sh
python3 engine/story.py schema views
python3 engine/story.py schema view-package
client/story views list
client/story views describe ui.Turn
client/story views --step 0 dependencies ui.Turn
client/story views usages ui.Narration
client/story graph preview --file turn.json
```

普通完整预演返回 `rendered`，`--brief` 省略排版。提交只执行一次，直接使用 `client/story --render commit 版本号 turn.json` 的结果，或从 `--json` 回执同时取 `rendered` 和 `version`。不要再附一次正文。`show` 回看本轮视图，`show --json` 为后台快照。所有查询均不推进剧情。
