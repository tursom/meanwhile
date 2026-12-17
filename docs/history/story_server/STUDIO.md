# Meanwhile Studio · 世界工作台

架构与验收：[数据驱动的世界工作台](STUDIO_DATA_DRIVEN.md)。

按[服务说明](README.md)构建并启动管理台，打开「世界工作台」。需要管理权限。无模型时在导演模式手工主持。游戏视角只简化显示，不是角色级鉴权：管理员的浏览器能读取私密档案、全局快照和所有分支。不要对不可信用户开放。模型默认关闭，见[模型配置和隐私](ASSISTANT.md)。

工作台的存档、分支选择独立于全局当前档。选择后，左栏点对象，右栏编辑，中央「剧情」填写本轮原文、正文和时间。窄屏用底部左右栏按钮切换。地图和感知展示读取节点，草稿中的操作以底部「预演」后的实际差异为准。预演只读；提交只写一次，遇中断以截断后的时间和叙述为准。**草稿只存在当前页面内存里**，可撤销、重做，原始文本须先应用到草稿。刷新、换分支或切模式前可在 JSON 页保留自己的副本。

重新生成读取父快照，保留原输入，提交到新分支。创世单独预演，核对整批变更后勾选确认再写入。后台有其他提交时保留本地草稿，不自动换版本套用。回执丢失时先点「核对回执」；仅在未找到时才可恢复原 ID、原参数的提交。回执记录的是提交当时的结果，不保证该节点仍是最新进度。

## 浏览与编辑

- 导演模式下，在大纲搜索名称、摘要、引用或限定类型。设施、细节和当地人物可从场景进入；选中设施后可跳回所属场景。长分组分页显示，搜索覆盖未展开的对象，不检索锁定资源目录正文。
- 「其他属性」展示专用控件之外的快照值。图节点和自定义边按声明展示标量，勾选写入后只生成 `graph.property_edits` 草稿，不替换整条声明。已有整条修改、锁定、元数据不足或操作不受支持时只读。预演差异才是预计结算结果。
- 「视角」隐藏全局两栏，只搜索当前观察者的感知。授权来源与个人记忆分开；跨层世界按投影展示地点、时钟、行动和待决事项。返回其他页签恢复全局检查器。
- 更新时构建前端并重启 **Story Engine Server**。只有前端更新时保留旧版图和专用编辑器；新版目录与图属性写入需要新版后端。不需要迁移存档。

## 能力覆盖

| 引擎命令 | HTTP（省略 `/api/v1`） | Web 入口 |
| --- | --- | --- |
| `resources card rulesets schema` | `/resources`、`/catalog/inspect` | 资源库、源清单、校验与导出 |
| `stories form casting preset new` | `/stories`、`/casting-presets`、`/saves/new` | 存档 → 新建、选角、初值、预设 |
| `list switch checkout tag fork copy undo control` | `/saves`、`/saves/{name}/…` | 存档与故事线 |
| `archive restore visit depart` | `/saves/{name}/maintenance`、分支 `/maintenance/…` | 工作台 → 维护，按档确认归档，串门固定来源节点 |
| `context scene map cast panel player show` | 分支 `/context /query /studio` | 剧情、视角、地图、对象检查器、查询 |
| `graph types views` | 分支 `/query` | 地图、关系、世界图、模拟、查询与类型浏览器 |
| `history branches tree diff` | 分支 `/query`、存档节点和差异接口 | 时间线、存档、查询 |
| `commit` | 分支 `/studio/preview /turns` | 剧情、检查器、操作、模拟、JSON、AI 助手 |
| `author` | 分支 `/author/preview /author/apply /author/history` | 创世、JSON、历史 |

「操作」按存档的回合契约生成表单。复杂自由字典（如类型定义、宏观场及因果投影）仍需要知道字段名或使用 JSON；图查询中可传参数字符串或字符串数组。引擎执行跨字段校验。未提供任意 shell、脚本或直接改库入口。覆盖测试跟踪 CLI 命令名和普通回合顶层字段，不代表每种参数组合都有专用控件。

## 工作台接口

前缀 `/api/v1/saves/{name}/branches/{branch}`。以下新增管理接口均不发布 `changed`：

- `GET /studio?regenerate=false`：同一读事务返回 `version`、节点、完整 `snapshot`、`turn_schema`、`author_schema`、`queries`、`types`、`panel`、`perceptions`、`rendered` 和 `catalog`（格式 `studio/1`）。重新生成另含 `original_input`。
- `GET /studio/graph?version=…&regenerate=false`：使用同一基线返回 `version`、`node`、`vertices`、`links`。每条连接保留方向、类型和启用状态；有快照对象的连接还提供引用及路径。版本过期返回 409。
- `POST /studio/preview`：传 `{version, draft, regenerate}`，返回 `version`、`report`、`rendered`、`player_rendered` 及 `diff`。差异用 `path` 分段，缺少 `before` 或 `after` 表示新增或移除，区别于 `null`。普通提交及创世仍使用[原接口](README.md)。
- `GET /studio/receipts/{request_id}`：只读检查档内唯一 ID，返回 `found`，命中时附实际 `branch` 和 `node`，包括重新生成的新分支。
- `POST /assist`：可选模型起草，不会自动提交。原有 `/query` 额外支持 `structured:true`，结果为 JSON 时附加 `data`。

## 验证

```sh
npm --prefix admin/frontend run build
node --test admin/frontend/test/*.test.mjs
admin/.venv/bin/python -B -m unittest discover -s story_server -t .
# 浏览器测试使用临时存档和随机本机端口；另需 playwright-core 和 Chromium。
NODE_PATH=/path/to/node_modules CHROMIUM_PATH=/path/to/chromium admin/.venv/bin/python -B tools/studio_smoke.py
```
