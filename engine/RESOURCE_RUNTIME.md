# 资源包与回合

协议及管理台编辑约定见 [RESOURCE_FORMAT.md](RESOURCE_FORMAT.md)。本地模式从 `content/` 和 `player_content/` 加载[内置包与玩家包](LOCAL_PACKAGES.md)。`python3 engine/story.py resources harbor` 只读校验、展开并打印雾港包和直接、间接依赖；不传包名则检查整库。输出可能包含隐藏资料。

## 组合与冻结

组合模式用 `with setting.use_manifests(manifests):` 包住故事列表、问卷、选角选项、预演或建档调用。`manifests` 是按包 ID 索引的完整清单字典，包含全部依赖。进入时复制并校验组合，缺包不回读本地目录或外层组合。无故事的组合可以通过校验，故事列表为空。跨请求由调用方核对同一锁并重新进入上下文，不跨上下文复用故事配置。退出（包括异常）恢复原上下文，不清除或填充本地资源缓存。

`setting.library()` 提供组合内的只读候选目录。`setting.content(config)` 为开局单独装配故事、世界和显式追加包的依赖闭包；单独选用外部人物卡只冻结适配后的档案，不启用其来源包的玩法。读档和续玩不需要重新进入组合。

`narrative` 包定义人物、地图、世界书条目、世界、故事、展示库。`narrative.Story` 的 `slug` 是开档命令使用的故事名，`world` 是资源引用，`cast` 的键是档内实例 ID，值是人物资源 ID。`narrative.World` 的 `layout` 引用地图，`lore` 引用世界书条目。编辑时按引用找到实际资源，不要改已创建的档案。

例如 [雾港包](../content/harbor/package.yaml) 的 `harbor.Story` 声明 `reporter: harbor.Reporter`。`harbor.Photographer` 继承 `harbor.Reporter`，两者都能用于创角或 NPC。自定义人物类型用 `identity` 及 [人物档案契约](profiles.py) 允许的字段；`id` 与 `schema_version` 在实例化时提供。`python3 engine/story.py form --story harbor` 列出可选择的模板和由组件类型推导的问卷。`card harbor.Reporter` 查看静态档案，`cast` 查看实例。

依赖包随故事装配。`core.TypePackage` 的 `data` 是 `story.types/1`；`core.Archetype` 直接用资源 ID 注册原型；`core.RuleSet` 的 `data` 是 `story.rules/2`；`narrative.Views` 使用 `story.views/1`。第三方包不能导入运行时代码、修改快照布局或通过字段访问未授予的能力。可以在引擎支持的原语内声明新玩法；新的原生能力、运算或控件仍需要引擎支持。

开档时将展开后的资源定义、摘要和世界书固定至 `resources/catalog` 冷块。`resources.bindings` 固定开场人物装配结果；动态数值仍在原生属性或组件，不再复制第二份。`resources.events` 只记录当前回合的事件，旧事件随历史节点读取。游戏中改外部包只影响未来开局。运行时的标准库契约仍由受信任引擎提供。

## 行为原语

下例可以放入 `content/weather/package.yaml` 并在有 `biology.Body` 的故事包中声明 `requires: {weather: 1.0.0}` 和 `dependency_ids: {weather: 1c0019ff-18e2-430f-84e4-bb4b036ba9b0}`（保留原有依赖）。

```yaml
format: meanwhile.package/2
package_id: 1c0019ff-18e2-430f-84e4-bb4b036ba9b0
id: weather
version: 1.0.0
resources:
  - id: weather.Comfort
    resource_id: 4f386107-ab10-4e39-938b-8ecbbbbdc1cb
    resource_version: 1.0.0
    type: core.System
    data:
      capability: biology.Body
      fields: {warmth: body.thermal_comfort}
      defaults: {warmth: 80}
  - id: weather.Cooling
    resource_id: d0d75844-b866-4d7f-98cb-d4980c4b7880
    resource_version: 1.0.0
    type: core.Rule
    data:
      system: weather.Comfort
      every: 30
      effects: [{field: warmth, op: add, value: -2}]
  - id: weather.Chill
    resource_id: 1ed89edc-b8a4-422a-a04d-62afaf913ca6
    resource_version: 1.0.0
    type: core.Rule
    data:
      system: weather.Comfort
      event: core.Changed
      when: [{field: warmth, op: crosses_below, value: 30}]
      effects: [{emit: weather.Cold}]
  - id: weather.Rest
    resource_id: 24218c50-65be-41c2-b886-c89c22efa346
    resource_version: 1.0.0
    type: core.Action
    data:
      system: weather.Comfort
      effects: [{field: warmth, op: add, value: 10}]
```

- `core.System` 的可选选择器 `capability` 和 `archetype` 同时满足才装配。`components` 是组件初值，起点、原型及创角值优先；`defaults` 仅填缺失的数值。`fields` 的别名绑定已授权的数值属性，例如 `body.satiety`、`components.investigation.Sheet.spot`。资源值取当前量，容量不变。
- `core.Rule` 在 `every`（正整数分钟）或 `event` 中选择一个触发器。`core.Created` 在开局触发，`core.Changed` 在该运行时写入实际变化时触发。`when` 中所有条件都必须成立，支持 `lt/le/eq/ne/ge/gt`；`crosses_below/above` 只用于 `core.Changed`，分别是从不小于到小于、从不大于到大于。条件和效果中的值可以是整数或本系统字段别名。
- `effects` 按顺序执行：`set` 必须合法，`add` 按边界截断，`emit` 发本包事件，`{sides: 100, target: spot, success: investigation.Found, failure: investigation.Missed}` 做一次不大于目标值即成功的检定。随机数取决于存档种子、检定序号、人物和规则 ID。事件队列按人物处理，单回合最多 512 条对外事件，超预算整步拒绝。
- 已注册的标准时钟优先结算其实际写入的属性。包内周期规则按累计游戏分钟的整数倍触发，按时间、资源 ID、人物 ID 排序。每个周期或动作完成后处理衍生事件。所有剩余时钟均已停止变化时可跳过空转。生效的改动不能再由同回合手动重复提交。
- 回合末尾用 `invoke` 请求最多 32 个动作。例：`{"input":"观察","narration":"窗外起了雾。","minutes":60,"invoke":[{"actor":"reporter","action":"investigation.Spot"}]}`。先用 `graph preview --brief` 检查 `resource_events` 与 `rule_effects`，再按版本提交同稿。条件不满足、未绑定动作或循环超限都会拒绝整个回合。输出是叙述者资料，不自动授予人物知识。

## 示例范围

[生活包](../content/life/package.yaml) 演示饱食度、水分、困倦、蓄积、饮水、进餐和如厕；数值是虚构的游戏抽象。需求事件只提示，不代玩家行动，也不自动消费库存或检查设施。[调查包](../content/investigation/package.yaml) 演示百分骰、理智变化与侦查，不是完整 CoC 七版规则。包外的普通回合、创世操作和权限规定仍按 [README](README.md) 执行。

## 迁移

当前格式为 SQLite 11、快照 v14。由 SQLite 10、快照 v13 升级时使用[专用迁移工具](TIMELINE.md)，已启用的图程序更换版本见[规则升级](EVOLUTION_UPGRADE.md)。`tools/convert_content.py` 和 `tools/migrate_resources.py` 是历史工具，不能用于当前格式。禁止用修改版本号代替转换。正常开档读档不加载转换工具。
