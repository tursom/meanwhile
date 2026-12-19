# Meanwhile v2 宿主

使用 Python 3.13 或更高版本的独立虚拟环境。安装 `meanwhile-server` 发行版后用 `meanwhile serve` 启动本机工作台，或用 `meanwhile serve --api-only` 启动同样需要密码的 API。两者默认监听 `127.0.0.1:8766`，使用 `~/.meanwhile-studio/`。归档和恢复已内置 zstd。以下为仓库根目录的源码开发和裸应用工厂示例：

```sh
python -m pip install -e '.[test]' ./native/v2/crates/py ./native/v2/crates/compiler
python -m uvicorn meanwhile.server:create_app --factory --host 127.0.0.1
```

`create_app()` 默认从安装包（源码开发时为仓库 `packs/`）读取蓝图，可用 `packs=Path(...)` 或启动器 `--packs` 显式替换。裸工厂默认数据目录是 `~/.meanwhile-server/`，仅在受信任的单用户机器上使用默认配置。未配置用户时，回环地址上的本机请求可向 `/api/v2/auth/login` 提交 `{}` 取得本机会话。多人部署应通过应用工厂传入专用 `root`、`mode='multi'` 和从安全配置读取的 `users` 登录名与密码映射，并在前端提供 TLS。服务端只保存密码和令牌的摘要。用户目录彼此隔离。不要让多个服务进程共用同一目录，续算句柄、模型调用计量和事件订阅均在进程内维护。

非浏览器客户端用登录返回的 `token` 作为 Bearer 凭据。Studio 登录时显式发送 `X-Meanwhile-Studio: login`（HTTPS 使用 `login-secure`），响应只通过 `HttpOnly; SameSite=Strict; Path=/api/v2/` 会话 Cookie 交付令牌。后续请求用该头传公开会话 ID，选择同一浏览器中当前标签页的 Cookie；只带 Cookie 不认证，不与 Bearer 混用。反向代理须保留此头、匹配的 `mw_session_<id>` Cookie 和 `Set-Cookie`，在外层校验同源并使用 TLS，不记录认证头、请求体或 Cookie。标签页只在 `sessionStorage` 保存会话 ID、登录名和账号标识，刷新时经 `/api/v2/me` 重新核验，不恢复草稿、审批或续算句柄。

`GET /api/v2/me/tokens` 返回版本号，创建和撤销令牌都要传 `expected_rev`。工作区管理使用 `manage`，一般执行使用 `game`，创世操作使用 `author`，协作使用 `collab`。HTTP 请求体不能指定 `AuthorityToken`、本地数据库 URI 或归档路径。OpenAPI 位于 `/openapi.json`。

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

## 工作台配置

使用 `manage` 凭据调用 `GET /api/v2/workspaces/{id}/studio-config?branch=main&at=1`。`at` 省略时取目标分支头。`source` 为 `custom`（工作区完整覆写）、`composed`（按目标修订的锁定包选取 `studio.yaml`）、`fallback`（使用内置工作台）。`configs` 给出源配置列表，由客户端解析局部名和跨包引用。历史修订只决定匹配的包集合，不提供过去的布局快照。

保存前读取目标分支头配置，向相同路径 `PUT` 发送 `branch`、原 `lock_id` 作为 `expected_lock_id`、原 `config_revision` 作为 `expected_config_revision` 和单份完整 `config`。将 `config` 设为 `null` 可恢复预设。配置由整个工作区共享，不写入世界图、不推进世界修订。版本冲突需重读并人工合并，不能用新版本号直接覆盖。订阅方收到 `workspace.studio` 时应刷新同一工作区所有已打开分支的配置。

浏览器的窗口位置与打开的页面不属于共享配置。没有 `instance_id` 的旧工作区仍可使用工作台，但不会跨刷新恢复实体绑定。参见 [Studio 配置契约](../../docs/v2/studio_workbench_design.md)。

## 存档蓝图管理

新建工作区和受信导入使用 `config/4`。清单记录创世版本，当前规则取自所选修订。`GET /api/v2/workspaces/{id}/blueprints?branch=main` 返回修订、`lock_id`、已安装包和根包。旧 `config/3` 及受信导入的工作区在普通管理页显示 `supported=false`。旧库要先[离线转换副本](../../docs/v2/blueprint_conversion.md)。原始 `StoreOptions` 不提供 `roots` 时仍使用单锁格式，空列表表示启用修订锁的空世界。

1. 从 `/blueprints/updates` 选择版本和摘要。资源库按整数版本保留候选，同版本内容变更需要 `replace_same_version`。删除资源库条目会撤下该包所有库内候选，已提交的存档锁仍可离线运行。新依赖优先使用存档内满足精确版本要求的文档。需要更新已锁依赖时，将它们一起列入 `changes`。
2. 用 `manage` 向 `/blueprints/resolve` 提交 `draft`。只对 `resolved` 结果继续，保留 `selection`。用 `author` 向 `/blueprints/preview` 传同稿和选择凭据。两种令牌必须属于同一账号，浏览器可用同一登录会话。`ready` 结果给出实际扫描、实例和索引变化以及 `approval`。选择凭据最长有效 15 分钟，审批不超过选择的到期时间。
3. 明确确认后向 `/blueprints/apply` 传原稿、两项凭据及 `confirm=true`。使用真实回执中的修订号。出现超时或 `written=true/null` 时用相同请求重试，不换请求 ID。版本、候选、授权或参数改变后重新核对。详见 [CLI 示例](../../client/README.md#查看和变更存档蓝图)。
4. 时间线和 `/blueprints/history` 均沿祖先链分页。历史查询及 `/studio` 显式传 `branch` 和 `at`。直接撤销遇到 `blueprint_approval_required` 时，使用 `changes=[{"op":"undo_blueprint"}]` 重新走选择、预演与确认。恢复时沿用旧数据和旧程序，外部已收消息不会被撤回。

添加或升级后，带临时组件的查询和执行须在顶层附上 `expected_lock_id`，并从相同修订的 `/studio` 获取数字组件 ID。普通查询和动作无需新增参数。挂起写入遇到分支前进会失效，挂起查询按原修订续算。资源库更新不影响既有存档。管理端读取 `GET /workspaces/{id}` 的 `packs` 对应 `main`，其他分支请看 `branch_locks` 和目标分支的 `/blueprints`。

### 编写升级和安装规则

蓝图可声明[无损字段迁移](../../docs/v2/blueprint_evolution.md#声明式迁移)和[安装初始化](../../docs/v2/blueprint_evolution.md#安装初始化)。转换表达式用 `old` 读取源字段、`params` 读取已核实参数，断言用 `new`。同版本迁移必须声明精确的 `from_doc_id`，取当前已安装包的 `digest`。多阶段迁移需要资源库保留中间版本，`paths` 可按包指定迁移 ID 列表。每次最多 16 个阶段。旧实例缺少新必填字段时必须有合法默认值或迁移规则。类型、范围、引用或断言失败会使整批失败。

安装默认 `rules_only`。只有包提供 `installation` 时才可选 `matching` 或 `selected`，手选传入 `scope`、`kind`、`id` 和 `generation`。已有组件不会被覆盖。当前不支持有损删除、改变挂载目标或边索引标记、迁移中创建实体、访问网络、交互屏障和任意脚本。新增包可以声明受保护动作，安装本身不会授予执行权或建立私有绑定。更改已有受保护动作会被阻断。

### 工坊与受信导入

部署方在进程内核对工坊组合归属后，通过 [workshop.blueprints](../../workshop/blueprints.py) 的 `inspect_profile` 预览已安装的组合锁、发行摘要和信任状态。核对后用 `stage_profile` 把完整 `core.Blueprint` 集合原子导入个人资源库。此步骤不改变存档。安装与升级仍走上述确认流程。完整验证示例见 [workshop_smoke](../../tools/workshop_smoke.py)。

已导入的工作区只允许受信适配器在核实上游版本后调用 `app.state.jobs.preview_blueprints(session, key, source_lock, draft)`。`session` 由宿主认证，必须是目标账号的有效会话。核对报告并确认后调用 `apply_blueprints(session, ImportedBlueprintChange(id=..., source_lock=..., body=...))`。`body` 使用相同的 `BlueprintApply` 类型。受信审批与普通接口隔离。桥、特权绑定、同步权限不能通过该入口重写。变更后同步器须按新锁重新读取组件编号，在 `SyncBatch` 中传 `expected_lock_id` 和原 `source_lock`。见[真实服务测试](tests/test_blueprint_history.py)。

## 存档后端

新建、受信导入、复制和恢复工作区默认使用 **BlobDB**。服务器可用 `create_app(store_backend='sqlite')`，离线命令可用 `python -m meanwhile.cli --backend sqlite create demo '{"packs":[]}'`，只影响新目标。HTTP 请求不能选择存储后端或路径。

宿主按 `manifest.json` 的 `storage.backend` 打开现有工作区。`blobdb` 对应 `store/` 目录，`sqlite` 对应 `store` 文件。没有 `storage` 的旧版 v2 清单按 SQLite 打开。清单与存储不符时拒绝打开，不尝试改写或重建。升级时须同步更新原生扩展，旧版宿主不能打开 BlobDB 工作区。

需要保留全部分支并换后端时，可先归档，再以新的工作区名恢复。原工作区不变，新实例有独立审批密钥。整目录备份前应关闭宿主，保留完整工作区目录，不要只复制 `.blob` 文件。Linux 离线导出工具 `tools/convert_world_store.py` 接受已关闭的工作区 `store` 文件或目录作为来源，使用 `--options` 指定对应清单。单库导出不包含审批密钥或账号资料。

## 工作区自动休眠

在线宿主默认跨账号保留最多 **16 个空闲工作区**。超过数量时先关闭最久未使用的句柄，空闲 **300 秒** 后即使没有新请求也会关闭。可通过 `create_app(max_idle_workspaces=16, workspace_idle_seconds=300)` 调整，任一值设为 `0` 即在工作区空闲时关闭。运行中的请求和受信任务、等待续算的工作区不计入空闲数。未完成的续算可以使打开数量超过上限。

休眠不改变修订、分支、归档和工作区密钥，下次访问自动重开。离线 CLI 不启动休眠线程。持久化后端重开时仍逐条校验历史根节点，常驻索引只保留修订号、父修订、撤销目标和摘要，另保留初始根和一个近期根。读取较早修订时按需加载并校验，已交给调用方的快照独立持有其数据。无需迁移存档。历史很长时应考虑重开耗时再降低休眠阈值。

## 持久化读缓存

| 用途 | 进程内预算 | 范围 |
| --- | ---: | --- |
| 解码后的快照读块 | 128 MiB | 所有 BlobDB 句柄共享容量，按句柄隔离内容 |
| RocksDB 块缓存 | 64 MiB | 所有 BlobDB 库共享 |
| RocksDB 写缓冲管理器 | 48 MiB | 所有 BlobDB 库共享的刷盘目标，不强制阻塞写入 |
| 写入去重缓存 | 16 MiB | BlobDB 和 SQLite 共用，只留存不引用子页的块 |

每个 `PersistentBackend` 默认最多保留 **64 MiB** 解码读块，克隆和快照共用同一份额度。可在启动前设置 `MEANWHILE_READ_CACHE_MIB`（非负整数，`0` 关闭该层留存）。打开时读取，非法值或换算溢出会使打开失败。BlobDB 单句柄上限不超过共享读池，SQLite 读缓存仍独立计费。

共享池满时优先从最近最少使用的句柄逐出旧页，句柄内部按 LRU 淘汰。读写缓存按解码内容和元数据估算字节数，超大块直接旁路。预算按需使用，不是进程 RSS 硬上限。正在使用的快照和批次、修订索引、数据库后台工作、分配器保留的内存等不在此限。关闭句柄后 RSS 不一定立即下降。

## 写入配额

`disk_quota`（离线 `--quota`）以字节为单位，同一账号下的所有工作区及归档共享，默认 1 GiB。创建、复制和恢复在暂存目录重开后核算，归档在发布前检查压缩文件大小。普通提交、屏障续算、创世应用和受信同步先做请求预留，再按当前可用额度检查实际写入批次。

- **BlobDB**：在现有文件大小之外，为 WAL 刷盘和后台合并再预留两份 WAL 和一份 SST 的空间，并为引擎元数据留余量。已分离的 `.blob` 文件只计一次。原生层在同步写入前核算整批编码数据、分片和键开销，接近限额时提前刷盘以释放 WAL 预留。因此实际文件合计小于限额时也可能拒绝写入。预留用于控制提交，不是文件系统硬限额；暂存文件和 RocksDB 后台维护仍需要磁盘余量。
- **SQLite**：在事务内核验数据库、WAL 和共享内存文件的占用上界。接近限额时会把脏页写入尚未提交的 WAL 后再核算。自动检查点可能让数据库和 WAL 同时增长，因此实际可提交的批次大小会受当前 WAL 状态影响。

超额会返回 `BUDGET_EXCEEDED` 和 `written=false`，修订、回执和 SSE 均不发布。释放空间后可用原请求 ID 和原稿重试。续算若已进入执行阶段并返回 `retryable=false`，需从最初的批次重新发起，再回答新屏障。

## 受信导入和同步

部署方在服务进程内调用 `app.state.jobs`，由受信适配器核实目标账号和来源。`uid` 对应 `/api/v2/me` 的 `principal`。不要把该入口转发给 HTTP 客户端，也不要直接执行用户资源库里的导入指令。普通创建请求仍只能选择蓝图和裸节点，游戏、协作和创世凭据均不授予 `system_sync`。

1. 调用 `import_workspace(uid, ImportWorkspace(id=..., source=..., options=...))`。`source` 标明来源及版本，`StoreOptions` 提供完整的受信蓝图和初始图。节点、边、桥和特权绑定的格式见[原生绑定说明](../../native/v2/crates/py/README.md)。适配器给 `initial_bindings` 指定行名，宿主用声明的槽、作用域和所有者限定行名，自动生成 `binding_keys`。导入会在暂存目录核验整图、绑定代次和打开后的实际占用，失败不发布工作区。
2. 保存导入回执中的 `source.digest` 和 `source_lock`。前者覆盖完整导入配置，后者绑定来源、工作区名和实例密钥。复制、恢复、同名重建后，原同步任务不能操作新实例。
3. 调用 `sync(uid, SyncBatch(id=..., source_lock=..., branch='main', expected_rev=..., event_id=..., commands=...))`。只接受锁定蓝图中要求 `system_sync` 的动作，授予范围限于命令作用域。适配器负责核验上游事实，例如仓库、完整 OID 和父提交位置，或桥接投递的来源和允许字段。遇到交互屏障会终止任务并释放句柄。

### 同步新增的调用点与检查记录

锁定的蓝图包含下列动作时，适配器可以在导入后按需创建实体。先核实来源，为每个节点和边分配稳定 ID，按顺序放入同一个 `SyncBatch`。

1. `km.api.RegisterReader` 接收 `callId`、`linkId`、`application`、`revision`、`site` 和已有字段修订 `definition`，创建一个调用点及其首条 `Reads` 边。
2. `km.check.CreateRecord(recordId)` 创建空记录节点。后续 `Require`、`Compare`、`Verify` 或 `Recover` 用该 ID 的节点引用填入对应参数。不要为已经存在的记录重复创建节点。
3. 任一命令失败会回滚整个批次。原事件重放沿用原 ID 和原稿。两个新增动作均要求 `system_sync`，客户端无法直接提交存储补丁。

参见[金额案例的真实服务测试](tests/test_import.py)和[蓝图结构操作](../../native/v2/crates/py/README.md#在动作中创建和删除实体)。

### 同步临时证据

需要复验时，适配器先核实证据来自本次导入对应的上游，检查读取权限并脱敏，再将 `overlays=[EphemeralBatch(...)]` 与 `commands` 放入同一个 `SyncBatch`。`source_lock` 用于核验工作区实例和导入来源，上游事实的真实性仍由适配器负责。每个批次的 `authority_scope`、锚边的持久端点和组件字段中的持久引用均限于本任务命令已获授权的作用域。越界时整批返回 `UNAUTHORIZED`。

例如 `km.check.Verify` 的 `sample` 参数可引用 `origin='ephemeral'`、`overlay=9`、节点 ID 为 `sample` 的临时节点。对应批次设置 `overlay_id=9`，节点的 `components` 用锁定工作区 `/studio` 返回的 `schemas['km.check.Correlation']['id']` 整数作键，值为带齐字段的 `map`。运行时校验临时组件和图结构。临时图仅在该批执行期间可读，后续 `km.check.Recover` 引用 `Verify` 写入的持久结果节点。较新的失败会阻止用旧通过结果关单。

`budget` 默认为协议的 `BudgetLimit()`，适配器可调低各项上限。宿主从 `max_bytes` 中扣除非空 `overlays` 列表的规范 JSON 字节数，运行时按剩余字节预算执行，并将临时节点计入 `max_nodes`。上调上限或超出预算均返回 `BUDGET_EXCEEDED`。

同一来源锁和 `event_id` 确定幂等键。重试时保留原分支、预期修订、命令、证据和预算。在授权版本不变时，原稿重试返回 `replayed=true`，同一事件已提交后仅改证据内容也会触发 `IDEMPOTENCY_CONFLICT`。

完整调用示例见 [old-town、chime、Git 和 KM 复验的真实服务测试](tests/test_import.py)。

## 测试与评测

`meanwhile.server.testing.ephemeral_server()` 使用独立临时目录、凭据和回环端口。`RunningServer.call` 支持 `session`、`game`、`manage`、`author`、`collab` 凭据。`tools/test_evaluation_v2.py` 临时构建 Go 客户端并连接真实 v2 服务。`meanwhile.server.testing_story.story_fixture()` 为原有评测场景启动隔离的 v2 服务。运行引导工具请使用 `python -m tools.guidance_cli` 或 `python -m tools.guidance_blind`。

```sh
lint-imports
python -m pytest tests/apps meanwhile/server/tests tools/test_evaluation_v2.py
python -m pytest evaluation tools/test_guidance_*.py tools/test_evaluation_pi.py tools/test_transfer_batch.py
python -m pytest registry/tests tools/test_registry_v2.py
```

Registry 的 `worker.py` 由隔离解释器启动，部署时必须在同一个 Python 环境安装根项目和 `meanwhile_v2`。封装完整蓝图时使用单个 `core.Blueprint` 资源，将蓝图放入 `data`。包标识和依赖必须匹配清单，蓝图版本取 SemVer 主版本，清单仍校验完整版本、UUID 和依赖原文摘要。
