# 统一资源协议

`resource_catalog.load()` 从项目根目录下的 `content/<包 ID>/package.yaml` 加载声明，返回可直接序列化的 JSON 字典。加载只读，不执行清单中的代码。任一被选中包或其依赖无效，整次调用抛出 `ValueError`，不返回残缺目录。

## 两个包的例子

`content/base/package.yaml` 定义一种笔记和一条可继承的笔记：

```yaml
id: base
version: 1.0.0
requires: {}
resources:
  - id: base.Note
    type: core.ResourceType
    metadata: {name: 笔记}
    data:
      fields:
        body: {type: text, label: 正文, required: true}
        keywords: {type: texts, default: []}
        rank: {type: integer, min: 0, max: 2, options: [0, 1, 2], default: 0}
        public: {type: boolean, default: false}
        style: {type: object}
        source: {type: ref, target: base.Note}
      projection: {text: body, keywords: keywords, priority: 10}
      editor:
        - {title: 内容, fields: [body, keywords, source]}
        - {title: 展示, fields: [rank, public, style]}
  - id: base.First
    type: base.Note
    data:
      body: 天亮时开门。
      style: {ink: black, size: 12}
```

`content/market/package.yaml` 使用它：

```yaml
id: market
version: 1.0.0
requires: {base: 1.0.0}
resources:
  - id: market.Sign
    type: base.Note
    extends: base.First
    metadata: {name: 开市告示, description: 贴在门口, tags: [市集]}
    data:
      keywords: [开市]
      source: base.First
      style: {ink: red}
```

在 `engine` 的 Python 导入环境中：

```python
from resource_catalog import load, referrers

catalog = load(['market'])
sign = catalog['resources']['market.Sign']
assert sign['data']['body'] == '天亮时开门。'
assert sign['data']['style'] == {'ink': 'red', 'size': 12}
assert sign['data']['public'] is False
assert catalog['references']['market.Sign'] == ['base.First', 'base.Note']
assert referrers(catalog, 'base.First') == ['market.Sign']
```

## 加载和预演

```python
load(names: list[str] | None = None, root: Path | None = None, *, overrides: dict | None = None) -> dict
```

- `root` 是包含各包目录的 **content 目录本身**。`None` 使用项目的 `content/`，与进程工作目录无关。
- `names=None` 枚举所有有清单的包和 `overrides` 中的新包；没有包时返回空目录。`names=[]` 不加载任何包。指定列表时只加载所选包及递归依赖，不校验无关清单。
- `load(root=root, overrides={'base': draft})` 用整份清单字典代替 `base` 文件，包括校验依赖它的其他已选包。不是局部补丁，不修改入参或磁盘。管理台写前应使用 `names=None`，以便发现其它包对待修改资源的引用。自行解析 YAML 时必须在转换为字典前拒绝重复键。
- 结果只有 `packages`、`resources`、`references` 三个字典。`packages[包ID]` 包含 `version`、`requires` 和 `digest`。`resources[资源ID]` 保留原资源外层字段，`data` 已完成继承和默认值填充。编辑时请用原始清单，避免把继承值固化成覆盖值。
- `digest` 是本包**原始声明**（展开继承及补默认值前）的 SHA-256 十六进制摘要。对 `json.dumps(manifest, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))` 的 UTF-8 字节计算。注释和键顺序不影响摘要，数组顺序有影响；核对整套内容时应比较所有包的摘要。

## 清单与继承

- 单文件、单文档 UTF-8 YAML。`resources` 为内联资源列表，不接受文件路径。目录名、清单 `id` 和预演包名须相同。包名匹配 `[a-z][a-z0-9_]*`，`core` 保留；拒绝路径穿越和根目录、包目录、清单文件上的符号链接。
- `version` 和 `requires` 中的版本均为精确的 `主.次.修订` 字符串，三段均为非负整数，除 `0` 外无前导零。无依赖可省略 `requires`，结果中为 `{}`。不支持范围、缺包、版本冲突或循环依赖。**跨包引用必须声明直接依赖**，同时加载或传递依赖不等于授权。
- 资源必填 `id`、`type`、`data`。资源 ID 是 `包ID.Name`，`Name` 和自定义字段名匹配 `[A-Za-z][A-Za-z0-9_]*`。ID 区分大小写且唯一。`metadata` 可选，只接受 `name`、`description` 两个字符串和字符串列表 `tags`，各项均可省略。
- `extends` 可指向一个同 `type` 的资源。先解析整个继承链，逐层递归合并 `data`：双方均为字典时合并键，其余值（包括列表）整体由子项替换。外层 `metadata` 不继承。可前向引用，禁止继承环；每个父资源本身也须合法。
- 所有对象的键必须是唯一字符串。仅接受 JSON 数据，拒绝非有限数值、YAML 合并键、别名和显式标签。按 PyYAML 安全加载器的标量规则解析，日期和 `on`、`off`、`yes`、`no` 等作字符串或键时请加引号。

## 类型和字段

`core.ResourceType` 声明的 `data` 必须有 `fields` 字典，可选 `projection` 和 `editor`。该资源的 ID 即实例的 `type`。声明、字段配置和实例均拒绝未声明的键。`core.System`、`core.Action`、`core.Rule`、`core.Archetype`、`core.TypePackage`、`core.RuleSet` 的 `data` 仅要求为 JSON 对象，领域结构和领域引用交给对应模块校验。

| 字段 `type` | 合法值 | 专属限制 |
| --- | --- | --- |
| `text` | 字符串 | |
| `integer` | 整数，不接受布尔或浮点数 | 可设整数 `min`、`max`，含端点 |
| `boolean` | 布尔值 | |
| `texts` | 字符串列表 | |
| `object` | JSON 对象 | 内部结构不展开为字段或引用 |
| `objects` | JSON 对象列表 | 例如台词示例 |
| `ref` | 已存在的资源 ID | 可设 `target` 为内建或自定义类型 ID，引用对象的 `type` 必须精确匹配 |
| `refs` | 从本地键到已存在资源 ID 的字典 | 可设 `target`，每个值都参与校验及反查，例如出场表 |

每个字段必填 `type`。可选 `label`（字符串）、`required`（布尔，默认否）、`default` 和 `options`（非空且去重的合法值列表，按整个字段值匹配）。声明时即校验选项和默认值，即使没有实例。实例先继承，再为缺失字段独立复制默认值，最后检查必填和类型；显式 `null` 不等同于缺失。

`projection.text` 必须指向 `text` 字段；可选 `keywords` 指向 `texts` 字段，`priority` 为整数。`editor` 是分组列表，每组有字符串 `title` 和非空字段名列表 `fields`，不能引用未知字段或重复排列同一字段。不要求列出全部字段。

## 引用与反查

`references[源资源ID]` 是直接目标 ID 的有序去重列表，无引用时为 `[]`。包括自定义 `type`、`extends`、自定义 `target`、`ref` 的默认值和备选值，以及实例完成继承与补默认后的 `ref` 值。内建类型名不是资源，不入表；不猜测普通字符串中的 ID，也不展开间接引用。普通 `ref` 允许互指。

`referrers(catalog, 目标ID)` 返回当前目录里直接引用目标的源资源 ID（排序、去重）。领域模块补充 `references` 后再反查，可以同时看见领域引用。
