# Meanwhile v2 宿主

在仓库根目录使用 Python 3.13 或更高版本的虚拟环境。Linux 还需安装 `zstd` 命令以支持归档、恢复和整库复制。

```sh
python -m pip install -e '.[test]' -r meanwhile/server/requirements.txt 'maturin>=1.9,<2'
maturin develop -m native/v2/crates/py/Cargo.toml
python -m uvicorn meanwhile.server:create_app --factory --host 127.0.0.1
```

默认配置从当前工作目录的 `packs/` 读取蓝图，把用户数据放在 `~/.meanwhile-server/`。仅在受信任的单用户机器上使用默认配置。未配置用户时，回环地址上的本机请求可向 `/api/v2/auth/login` 提交 `{}` 取得本机会话。多人部署应通过应用工厂传入专用 `root`、`mode='multi'` 和从安全配置读取的 `users` 登录名与密码映射，并在前端提供 TLS。服务端只保存密码和令牌的摘要。用户目录彼此隔离。不要让多个服务进程共用同一目录，续算句柄、模型调用计量和事件订阅均在进程内维护。

用登录返回的 `token` 作为 Bearer 凭据。`GET /api/v2/me/tokens` 返回版本号，创建和撤销令牌都要传 `expected_rev`。工作区管理使用 `manage`，一般执行使用 `game`，创世操作使用 `author`，协作使用 `collab`。HTTP 请求体不能指定 `AuthorityToken`、本地数据库 URI 或归档路径。OpenAPI 位于 `/openapi.json`。

工作区创建时提供 `id`、根包名列表 `packs` 和按作用域分组的 `initial_nodes`。服务锁定完整依赖集。`GET /api/v2/stories` 中的短名对应模板包，表单列出编译器给出的操作参数和视图，选角预演在临时内存库执行。创世写入先预演，核对结果并确认后再提交原稿、`approval` 和 `confirm=true`。归档的 `name` 标识该工作区下的一份归档。恢复时 `archive` 选择归档，`name` 指定新工作区，原工作区保留。

创世审批只适用于完整执行且无需追加回复的草稿。创世预演或应用遇到屏障时返回 `422 GUARD_REJECTED`，`written=false`，释放本次状态，不提供审批或续算句柄。调整草稿后须重新预演并确认。

`apply`、`query`、`resume` 使用 `meanwhile.contracts.protocol` 中对应请求去除 `token` 后的字段。收到挂起结果后，同一凭据可提交 `continuation` 和 `payload`。回复不匹配时，`409 INVALID_CONTINUATION` 的 `error.context.retryable=true` 表示可用原句柄更正回复。收到下一轮任务后只用新句柄。最终提交沿用发起路由的事件主题。服务只在显式配置 `inference` 与 `inference_reasons` 后为匹配的剧情屏障调用模型。默认由调用方处理屏障。模型调用超限会保留待答任务。协作服务可注入 `search` 与 `overlay`，适配器缺失时向 Rust 返回 `unavailable`，由运行时标记查询完整性。

删除会移除整个工作区及其所有分支和归档。先通过 `GET /api/v2/workspaces/{id}` 或离线 `show` 核对全部 `branches`。确认后向同一路径发送 `DELETE` 或执行离线 `delete`，请求体携带 `branch`（默认 `main`）、该分支的 `expected_rev`、同次读取的 `delete_token` 和 `confirm=true`。同名重建、分支新增或任一分支头变化都会导致旧凭据返回 `VERSION_CONFLICT`，需重新读取和确认。

离线 CLI 使用独立目录 `~/.meanwhile`。`python -m meanwhile.cli --help` 列出命令。`--follow` 在同一进程中逐行读取续算答复。离线客户端退出后，之前的续算句柄失效。

```sh
python -m meanwhile.cli create demo '{"packs":["std.speech"],"initial_nodes":{"world":["speaker"]}}'
python -m meanwhile.cli studio demo
python -m meanwhile.cli timeline demo
```

## 受信导入和同步

部署方在服务进程内调用 `app.state.jobs`，由受信适配器核实目标账号和来源。`uid` 对应 `/api/v2/me` 的 `principal`。不要把该入口转发给 HTTP 客户端，也不要直接执行用户资源库里的导入指令。普通创建请求仍只能选择蓝图和裸节点，游戏、协作和创世凭据均不授予 `system_sync`。

1. 调用 `import_workspace(uid, ImportWorkspace(id=..., source=..., options=...))`。`source` 标明来源及版本，`StoreOptions` 提供完整的受信蓝图和初始图。节点、边、桥和特权绑定的格式见[原生绑定说明](../../native/v2/crates/py/README.md)。适配器给 `initial_bindings` 指定行名，宿主用声明的槽、作用域和所有者限定行名，自动生成 `binding_keys`。导入会在暂存目录核验整图、绑定代次和打开后的实际占用，失败不发布工作区。
2. 保存导入回执中的 `source.digest` 和 `source_lock`。前者覆盖完整导入配置，后者绑定来源、工作区名和实例密钥。复制、恢复、同名重建后，原同步任务不能操作新实例。
3. 调用 `sync(uid, SyncBatch(id=..., source_lock=..., branch='main', expected_rev=..., event_id=..., commands=...))`。只接受锁定蓝图中要求 `system_sync` 的动作，授予范围限于命令作用域。适配器负责核验上游事实，例如仓库、完整 OID 和父提交位置，或桥接投递的来源和允许字段。用稳定的来源事件 ID 做幂等键，重试时保留原稿、分支及原修订。遇到交互屏障会终止任务并释放句柄。

完整调用示例见 [old-town、chime 和 Git 的真实服务测试](tests/test_import.py)。

## 测试与评测

`meanwhile.server.testing.ephemeral_server()` 使用独立临时目录、凭据和回环端口。`RunningServer.call` 支持 `session`、`game`、`manage`、`author`、`collab` 凭据。`tools/test_evaluation_v2.py` 临时构建 Go 客户端并连接真实 v2 服务。`meanwhile.server.testing_story.story_fixture()` 为原有评测场景启动隔离的 v2 服务。运行引导工具请使用 `python -m tools.guidance_cli` 或 `python -m tools.guidance_blind`。

```sh
lint-imports
python -m pytest tests/apps meanwhile/server/tests tools/test_evaluation_v2.py
python -m pytest evaluation tools/test_guidance_*.py tools/test_evaluation_pi.py tools/test_transfer_batch.py
python -m pytest registry/tests tools/test_registry_v2.py
```

Registry 的 `worker.py` 由隔离解释器启动，部署时必须在同一个 Python 环境安装根项目和 `meanwhile_v2`。封装完整蓝图时使用单个 `core.Blueprint` 资源，将蓝图放入 `data`。包标识和依赖必须匹配清单，蓝图版本取 SemVer 主版本，清单仍校验完整版本、UUID 和依赖原文摘要。
