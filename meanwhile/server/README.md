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

`apply`、`query`、`resume` 使用 `meanwhile.contracts.protocol` 中对应请求去除 `token` 后的字段。收到挂起结果后，同一凭据可提交 `continuation` 和 `payload`。服务只在显式配置 `inference` 与 `inference_reasons` 后为匹配的剧情屏障调用模型。默认由调用方处理屏障。模型调用超限会保留待答任务。协作服务可注入 `search` 与 `overlay`，适配器缺失时向 Rust 返回 `unavailable`，由运行时标记查询完整性。

离线 CLI 使用独立目录 `~/.meanwhile`。`python -m meanwhile.cli --help` 列出命令。`--follow` 在同一进程中逐行读取续算答复。离线客户端退出后，之前的续算句柄失效。

```sh
python -m meanwhile.cli create demo '{"packs":["std.speech"],"initial_nodes":{"world":["speaker"]}}'
python -m meanwhile.cli studio demo
python -m meanwhile.cli timeline demo
```

## 测试与评测

`meanwhile.server.testing.ephemeral_server()` 使用独立临时目录、凭据和回环端口。`RunningServer.call` 支持 `session`、`game`、`manage`、`author`、`collab` 凭据。`tools/test_evaluation_v2.py` 临时构建 Go 客户端并连接真实 v2 服务。`meanwhile.server.testing_story.story_fixture()` 为原有评测场景启动隔离的 v2 服务。运行引导工具请使用 `python -m tools.guidance_cli` 或 `python -m tools.guidance_blind`。

```sh
lint-imports
python -m pytest tests/apps meanwhile/server/tests tools/test_evaluation_v2.py
python -m pytest evaluation tools/test_guidance_*.py tools/test_evaluation_pi.py tools/test_transfer_batch.py
python -m pytest registry/tests tools/test_registry_v2.py
```

Registry 的 `worker.py` 由隔离解释器启动，部署时必须在同一个 Python 环境安装根项目和 `meanwhile_v2`。封装完整蓝图时使用单个 `core.Blueprint` 资源，将蓝图放入 `data`。包标识和依赖必须匹配清单，蓝图版本取 SemVer 主版本，清单仍校验完整版本、UUID 和依赖原文摘要。
