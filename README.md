# Meanwhile · 与此同时

> 每个世界，都有你故事之外的生活。

Meanwhile 用同一套图运行时主持文字角色扮演，也能记录团队知识和 API 协作。蓝图声明组件、操作和视图，Rust 编译并执行，Python 宿主管理身份与工作区，浏览器和 Go 客户端使用生成的 HTTP 契约。

**当前版本为 v2**。新工作区使用独立数据目录。已有 v1 存档、账号、工坊锁和工作区修订不能直接传给 v2。升级前保留原服务的备份和配套版本。本文的安装、启动和测试均不需要旧引擎。历史协议资料保存在 [docs/history](docs/history/README.md)。

在线服务、本机工作台和离线 CLI 默认用 **BlobDB** 新建工作区。已有 v2 SQLite 工作区保持原格式，不自动迁移。升级时请同时更新 Python 宿主并重新构建 `meanwhile_v2` 扩展。后端选择、备份和磁盘配额见[宿主说明](meanwhile/server/README.md#存档后端)。

**全文检索**使用内嵌的 Tantivy 和 Jieba，无需独立搜索服务。`text_search` 只对本次授权快照中的可见文档建内存索引。旧版全文倒排记录与新文档格式不兼容，有序索引也共用此次变更的存储结构。本次不提供原地迁移。包含旧索引的工作区请保留旧服务与备份，使用新工作区重新导入源数据。

**从早期 v2 升级**时，请先停服备份，再按[索引兼容性检查与副本迁移](docs/v2/index_migration.md)检查资源库、锁定蓝图及全部分支。存储格式已升级到 `config/3`，即使蓝图未变，`config/2` 库和归档也需要[离线重建邻接](docs/v2/graph_adjacency_migration.md)。请先在新目录完成验证，再切换服务。

## 本机启动

在仓库根目录准备 Python 3.13+、Rust、C++ 工具链、libclang、Go、Node.js 24+、npm 和 `zstd`。以下命令使用 Linux/macOS shell。Windows 可用 `py -m venv .venv` 后在 PowerShell 执行 `.\.venv\Scripts\Activate.ps1`，构建 Go 时输出 `story.exe`。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[host,test]' 'maturin>=1.9,<2'
maturin develop --locked -m native/v2/crates/py/Cargo.toml
npm --prefix web ci
npm --prefix web run build
go -C client build -trimpath -o story .
python -m web.serve
```

打开 <http://127.0.0.1:8766>，使用账号 `local` 和启动时输入的密码登录。这个启动器只供受信本机使用，密码由每次启动时指定，默认数据目录为 `~/.meanwhile-studio/`。同一目录只运行一个服务进程。多人部署、安全配置和单独启动 API 见 [宿主说明](meanwhile/server/README.md)。

## 第一次使用

1. 在「工作区」新建 `demo`，勾选 `std.time_stepped`，保持作用域 `main`，初始节点填 `clock,task`。服务端会解析依赖并锁定这次使用的蓝图。
2. 进入工作台选 `Initialize`，时钟节点填 `clock`，初始时间填 `0`。点击「创世预演」，核对目标、参数和服务端结果后勾选确认并应用。
3. 用 `Schedule` 给事项 `task` 安排触发时间 `3`，再用 `Advance` 推进 `5`。到达检查点后核对屏障任务，提交回复并续算。选择 `Clock` 查询应看到时间 `5`。
4. 「蓝图图谱」展示本工作区实际编译的组件、依赖与操作参数。「资源库」管理个人蓝图。修改资源库不会更换已有工作区锁定的版本。

### HTTP 客户端

在「个人令牌」签发所需用途的令牌，通过安全配置提供给 CLI。普通执行使用 `STORY_TOKEN`，管理使用 `STORY_MANAGE_TOKEN`，创世使用 `STORY_AUTHOR_TOKEN`，协作使用 `STORY_COLLAB_TOKEN`。以下示例读取刚创建的工作区，不推进时间。

```sh
export STORY_URL=http://127.0.0.1:8766
client/story --json list
client/story --workspace demo --json studio
client/story --workspace demo --branch main --json query - <<'JSON'
{"query":"std.time_stepped.Clock","params":{"clock":{"t":"ref","v":{"origin":"persistent","scope":"main","id":{"kind":"node","id":"clock"}}}}}
JSON
```

`client/story --help` 显示命令。接受请求体的命令读取单个 JSON 文件或标准输入。提交时保留 `expected_rev` 和 `batch.request_id`。挂起后沿用同一服务、工作区、凭据和返回的 `continuation`。[客户端说明](client/README.md)包含请求示例、预演和恢复步骤。

### 离线与蓝图开发

`python -m meanwhile.cli --help` 或安装后的 `meanwhile --help` 列出离线操作。离线目录默认为 `~/.meanwhile`。交互续算用 `--follow` 保持同一进程。蓝图用 `meanwhile.blueprint/2` YAML 或 [Python SDK](native/v2/crates/py/README.md) 编写。`packs/std` 提供基础能力，`packs/rpg`、`packs/km` 提供各领域蓝图。可运行场景见 [RPG 向量](tests/packs/rpg/README.md) 和 [KM 场景](tests/packs/km/tests/s5.rs)。

## 开发与验证

修改接口、共享协议或蓝图后，在已安装 `meanwhile_v2` 且执行过 `npm --prefix web ci` 的环境运行 `python3 tools/codegen.py --write`。提交 `schema/`、`client/internal/gen/` 和 `web/src/gen/` 下的对应变更。完整 Python 套件还需要 Registry 测试依赖。

```sh
python -m pip install -r registry/requirements-test.txt
python3 tools/codegen.py --check
lint-imports
go -C client test ./...
python -m pytest -q
export CARGO_TARGET_DIR="$PWD/native/v2/target"
(cd native/v2 && cargo test --workspace --locked)
cargo test --locked --manifest-path tests/packs/rpg/Cargo.toml
cargo test --locked --manifest-path tests/packs/rpg/Cargo.toml --no-default-features
cargo test --locked --manifest-path tests/packs/km/Cargo.toml
npm --prefix web test
npm --prefix web exec -- playwright install chromium --only-shell
npm --prefix web run e2e
```

浏览器测试也可用 `CHROMIUM_PATH` 指向本机 Chromium。测试在独立临时目录中启动真实服务。要运行 CI 中的两项 Registry 浏览器测试，先安装 `playwright==1.66.0` 和上述 Chromium，再执行 `REGISTRY_TEST_BROWSER=1 python -m pytest -q`。`python -m tools.workshop_smoke` 另行验证签名、发布、安装、组合锁和导入后的蓝图查询。性能复现见 [WorldStore 基准](native/v2/crates/store/examples/README.md)。

- [架构和协议](docs/v2/README.md)
- [工坊](workshop/README.md) 与 [资源站](registry/README.md)
- [评测设计](evaluation/DESIGN.md)
