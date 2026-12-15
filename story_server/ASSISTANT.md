# Meanwhile Studio 可选 AI 助手

助手只给出普通回合候选稿或检查意见。**不提交回合，不切档，不建分支，不执行创世操作。** 未配置时仍可在 Studio 手工录入、预演。配置模型不会主动发送数据，只有点击发送才会请求。

## 服务端配置

仅在启动 Story Engine Server 的进程中设置以下变量，不要放进前端的 `VITE_*` 或请求体。默认关闭。示例为本机无鉴权的 OpenAI 兼容服务：

```sh
export STORY_ASSISTANT_BASE_URL=http://127.0.0.1:8080/v1
export STORY_ASSISTANT_MODEL=local-model
```

- `STORY_ASSISTANT_BASE_URL`：必填，API 根地址（含所需的 `/v1`），会追加 `/chat/completions`。只允许 HTTPS，`127.0.0.1`、`localhost`、`[::1]` 也可用 HTTP。不在地址中放用户名、密码、查询参数、片段或密钥。
- `STORY_ASSISTANT_MODEL`：必填，上游的模型 ID。需要支持非流式 Chat Completions，能按提示在 `choices[0].message.content` 中返回单个 JSON 对象。
- `STORY_ASSISTANT_API_KEY`：可选，由服务器的密钥管理机制注入。仅用作上游 Bearer 认证；留空不附认证头。不回退到 `OPENAI_API_KEY`、其他平台配置或浏览器令牌。不会把服务配置交给前端。

请使用可信模型，并限制谁能使用 Studio。模型方能看到**本次要求、完整草稿（含玩家原文）、本分支的 full 局部 context**（可能含私密人物档案、世界书、感知、近期剧情、记忆及状态），以及相关导演任务、中断原因、检查结论等。不会上传数据库、整份快照或 HTTP 请求头。服务端去掉 context 的版本行及游标，拦截常见凭据格式和模型密钥，但不能识别所有秘密；不要在档案或草稿中填写真实凭据。上游留存与收费由部署者确认。玩家视角只隐藏界面中的幕后内容，不是数据访问控制，浏览器仍会收到候选稿。

上游请求不使用代理、重定向、Cookie 或工具，不执行模型建议的命令，不自动重试。每次连接及套接字操作超时 60 秒；单次模型输入数据与 HTTP 响应各限 512 KiB，草稿输入与模型 JSON 结果各限 128 KiB。停止等待会丢弃迟到的结果，已发出的模型请求仍可能完成并计费。

## 接口

将 `story_server.assistant.router` 挂到 `/api/v1`，沿用 Studio 管理接口鉴权，并从写入变更通知中排除 `/assist`。请求 `POST /api/v1/saves/{name}/branches/{branch}/assist`，例如：

```json
{
  "version": "0123456789abcdef",
  "regenerate": false,
  "mode": "partial",
  "field": "narration",
  "instruction": "保留停顿，别替我回答。",
  "draft": {"input": "我望向门口。", "minutes": 1}
}
```

`version` 取同档同分支、相同 `regenerate` 模式的 Studio 或 context 版本。重新生成时必须传原始 `draft.input`，使用父节点上下文。`instruction` 最多 4096 字，不替换玩家输入。只接受已定义的请求字段，不能传模型地址、密钥或工具。返回保留相同的 `version`。

| mode | 输出及约束 |
| --- | --- |
| `full`（默认） | `{version, draft}`，完整主持，原文固定，模型拟定分钟数、正文和必要操作。可只提供 `draft.input`。 |
| `partial` | `{version, draft}`，替换指定的完整顶层字段，其他字段保留，按需另补缺少的导演答复。`field` 可选 `narration`（默认）、`changes`、`payments`、`routes`、`schedule`、`graph`。沿用草稿分钟数，未填按 0 预演；校验临时正文不会写回。 |
| `check` | `{version, report}`，引擎预演结论和模型一致性意见。可以检查未完成的草稿，不返回修改稿。 |

每次先按路径读取完整 context 并校验版本。出现导演提示时完整主持先请求一次模型估算时长，再按原文、分钟和版本只读获取 [导演任务](../engine/SIMULATION.md#用户-agent-推演)。生成请求必须逐项返回 `simulation.director_replies`（没有事件明确填 `null`），任务不符、未答或被丢弃时不交付候选。完整主持遇中断只保留中断原因、原文、目标分钟及必要的答复，实际结算由引擎截到断点。最终用同分支 `graph preview --brief` 校验并核对版本；检查模式在模型返回后重查版本。模型等待期间不持有引擎锁。预演不能替代人的审阅，尤其要核对角色可见范围、交易和实际时间。

未配置或配置无效返回 `503`，版本冲突 `409`，数据不合法 `400/422`，超限 `413`，模型异常 `502/504`。不会把上游错误正文、引擎私有校验详情或认证头返回给客户端。失败后草稿不变，不会自动重试或转调其他入口。

## 前端与测试

`admin/frontend/src/studio/Assistant.tsx` 导出 `Assistant`，`base` 如 `/saves/demo/branches/main`，由 `../api` 的 `request` 加 `/api/v1`。编辑者查看候选后点“采用草稿”才调用 `onDraft`；`player` 模式仅用 `full`，直接交给 `onDraft`，不展示草稿、检查意见或原始错误。外层负责预演和独立确认提交。换分支、版本、重新生成模式、视角或草稿时，旧结果失效。

在仓库根目录运行 `admin/.venv/bin/python -B -m unittest -v story_server.test_assistant`。测试使用临时 SQLite 档、进程内 ASGI 请求和模拟 HTTP 连接，不需要真实模型或现有存档。
