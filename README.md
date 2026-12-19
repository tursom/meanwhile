# Meanwhile · 与此同时

> 每个世界，都有你故事之外的生活。

Meanwhile 用同一套图运行时主持文字角色扮演，也能记录团队知识和 API 协作。蓝图声明组件、操作和视图，Rust 编译并执行，Python 宿主管理身份与工作区，浏览器和 Go 客户端使用生成的 HTTP 契约。

**当前版本为 v2**。新工作区使用独立数据目录。已有 v1 存档、账号、工坊锁和工作区修订不能直接传给 v2。升级前保留原服务的备份和配套版本。本文的安装、启动和测试均不需要旧引擎。历史协议资料保存在 [docs/history](docs/history/README.md)。

在线服务、本机工作台和离线 CLI 默认用 **BlobDB** 新建工作区。已有 v2 SQLite 工作区保持原格式，不自动迁移。升级时请同时更新 Python 宿主并重新构建 `meanwhile_v2` 扩展。后端选择、备份和磁盘配额见[宿主说明](meanwhile/server/README.md#存档后端)。

**全文检索**使用内嵌的 Tantivy 和 Jieba，无需独立搜索服务。`text_search` 只对本次授权快照中的可见文档建内存索引。旧版全文倒排记录和有序索引的物理布局与当前版本不同。不要用新服务直接打开含旧索引的工作区。

**蓝图摘要已切换到 [expr-ast/v1](docs/v2/component_ids.md)**。必须重建 `meanwhile_v2` 并使用配套客户端。仅改变表达式排版不会改变新编译摘要。此前按原始表达式文本计算的旧摘要不再接受；即使同为 `config/4` 也不能直接复用旧锁。请使用新工作区，历史存档保留配套版本。

**从早期 v2 升级**时，请先停服备份。`config/2`、旧编号或不兼容的蓝图声明先按[索引兼容性检查与副本迁移](docs/v2/index_migration.md)处理。已有 `config/3` 工作区请用[离线转换工具](docs/v2/blueprint_conversion.md)检查并生成 `config/4` 副本，旧索引将在核验后重建。新工作区默认采用 `config/4`。请在新目录完成验证后再切换服务。

## 安装发行版

PyPI 发行名为 **`meanwhile-server`**，不是 `meanwhile`（同名多线程库，不能混装）。[0.2.0](docs/release-notes.md) 是早期开发版本，存档格式和 API 仍可能变化。使用标准 CPython 3.13 或 3.14，在独立虚拟环境运行：

```sh
python -m pip install meanwhile-server
meanwhile serve
```

也可以用 `uv tool install meanwhile-server` 或直接 `uvx --from meanwhile-server meanwhile serve`。安装包包含配套的原生运行时、`mwc`、内置蓝图和 Studio。打开 <http://127.0.0.1:8766>，用 `local` 和启动时设置的密码登录。`meanwhile serve --api-only` 仅启动 API；`meanwhile serve --help` 查看目录和端口选项。`story` 是单独的 Go 客户端。支持平台、本地构建测试和 Trusted Publishing 见[发布说明](docs/releasing.md)。

## 从源码启动

在仓库根目录准备 Python 3.13+、Rust、C++ 工具链、libclang、Go、Node.js 24+ 和 npm。以下命令使用 Linux/macOS shell。Windows 可用 `py -m venv .venv` 后在 PowerShell 执行 `.\.venv\Scripts\Activate.ps1`，构建 Go 时输出 `story.exe`。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]' ./native/v2/crates/py ./native/v2/crates/compiler 'maturin>=1.9,<2'
npm --prefix web ci
npm --prefix web run build
go -C client build -trimpath -o story .
meanwhile serve
```

打开 <http://127.0.0.1:8766>，使用账号 `local` 和启动时输入的密码登录。这个启动器只供受信本机使用，密码由每次启动时指定，默认数据目录为 `~/.meanwhile-studio/`。同一目录只运行一个服务进程。多人部署、安全配置和单独启动 API 见 [宿主说明](meanwhile/server/README.md)。

## 第一次使用

1. 在「存档」中新建工作区 `demo`，勾选 `std.time_stepped`，保持作用域 `main`，初始节点填 `clock,task`。服务端会解析依赖并锁定这次使用的蓝图。
2. 点击顶栏「世界工作台」，核对工具栏的存档和分支。在中央「时钟总览」点「初始化时钟」，确认右侧执行器中的节点是 `clock`、初始时间为 `0`。点击「创世预演」，核对目标、参数和服务端结果后勾选确认并应用。
3. 点「安排定时事项」，给 `task` 安排触发时间 `3`，执行后点「推进时钟」推进 `5`。到达检查点后核对屏障任务，提交回复并续算。看板自动刷新为 `5 步`。
4. 用中央 `+` 打开「蓝图图谱」或「原始执行台」。图谱展示当前分支实际编译的组件、依赖和操作参数；原始执行台可手动选择操作或输入 JSON。返回管理后可进入「资源库」，修改资源库不会更换已锁定的版本。

工作台根据分支锁匹配包目录中的 `studio.yaml`，没有预设也可以直接使用原始执行台。可参考[时钟看板](packs/std/time_stepped/studio.yaml)和[角色多实例页](packs/rpg/inventory/studio.yaml)。右上角「自定义布局」保存的配置由工作区各分支共享，不提交世界修订；「重置窗口」只重置个人停靠偏好，不清除工作区配置。详见[设计与配置契约](docs/v2/studio_workbench_design.md)。

想跑文字短团，可选 `story.nightbus`《劳驾，开一下门》或 `story.signature`《第十三年的签名》。[《正交》v2 主持台说明](examples/orthogonal/v2.md)含开局节点和谜底。玩家只读[乘客联](packs/story/nightbus/players.md)或[裁议员简报](examples/orthogonal/players.md)。

[克系调查团选团与开局](examples/investigation/README.md)收录《雾港来信》《井下无风》和 40 个新团（含 7 部四章战役）。新建工作区时可按中文标题搜索新团，每桌选一个根包，初始节点填 `investigator`，进入世界工作台点「开局」。各团使用[事务随机数](docs/v2/meanwhile_language.md#事务随机数)结算检定，无需手填点数。升级源码时请同时重建 `mwc` 和 `meanwhile_v2`，旧版本不识别 `random` 语句。

### 给已有存档添加或升级蓝图

打开「存档」，选定工作区和分支，进入「蓝图管理」。点击「添加蓝图」或「检查更新」，勾选目标包和需要联动的依赖。核对预演中的规则、权限、旧数据和索引变化后再确认。安装与升级只在所选分支创建一次修订。可以先从历史修订分叉试用，或在蓝图管理中预演撤销上次变更。

例如，创建只含 `std.inventory` 的工作区，再安装 `std.clothing`。选择只装规则时，角色穿着不会被自动补录。更多用法见[客户端分步示例](client/README.md#查看和变更存档蓝图)、[迁移规则与限制](meanwhile/server/README.md#存档蓝图管理)和[设计文档](docs/v2/blueprint_evolution.md)。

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

`python -m meanwhile.cli --help` 或安装后的 `meanwhile --help` 列出离线操作。离线目录默认为 `~/.meanwhile`。交互续算用 `--follow` 保持同一进程。蓝图可以用 `.mw`、`meanwhile.blueprint/2` YAML 或 [Python SDK](native/v2/crates/py/README.md) 编写。`packs/std` 提供基础能力，`packs/rpg`、`packs/km` 提供各领域蓝图。可运行场景见 [RPG 向量](tests/packs/rpg/README.md) 和 [KM 场景](tests/packs/km/tests/s5.rs)。

#### 用 `.mw` 编写蓝图

仓库内置的 `packs/` 脚本统一用英文命名组件、事件、动作、视图、函数、字段和变量。剧情、玩家选项和注释可以用中文；操作名和参数名的中文显示写在 `studio.yaml` 的 `labels.ops` 和 `labels.params`，结果字段用 `viz` 的 `label`。这只是内置包的约定，不限制自编蓝图。

调查规则与剧本改用英文标识符后，新建工作区使用新名称（如 `rules.investigation.CheckHistory`）。旧工作区仍按原锁定版本调用，请以该工作区的 `studio` 输出为准，不要直接替换旧包。

在 VS Code 中可以安装 [Meanwhile Language Tools](editors/vscode/README.md)。用 VS Code 打开仓库根目录，进入 `packs/rpg/clothing/blueprint.mw`，在 `std.inventory::owns` 上按 F12 可跳到背包蓝图；运行 **Meanwhile: 检查当前蓝图** 会一起检查未保存的依赖。Linux x64 的 VSIX 内置 [Rust 语言服务器](tools/mw-lsp/README.md)，不要求另外安装 `mwc`。

**目录包**用 `pack.toml` 声明包名、版本和依赖，同目录所有 `.mw` 共用一个命名空间，不写 `pack` 或 `use`，也不需要主文件。参见[可运行的多文件示例](docs/v2/examples/survey)和[目录包规则](docs/v2/mw_package_design.md)：

```sh
mwc check docs/v2/examples/survey --dep packs/std/math/blueprint.mw
mwc export docs/v2/examples/survey/reading.mw  # 导出整个包
```

**独立文件**仍可在文件头声明一个包。参阅[语言说明](docs/v2/meanwhile_language.md)和[组件成员示例](tests/sdk/fixtures/battle.mw)。例如将以下内容保存为 `label.mw`：

```mw
pack demo.label @1
component Label on node { name: str }
```

```sh
mwc export label.mw > label.json
mwc check label.mw
mwc check docs/v2/examples/withdrawal.mw
mwc inspect docs/v2/examples/withdrawal.mw --field 提现单.状态
mwc diagram docs/v2/examples/withdrawal.mw --field 提现单.状态
```

[MW 0.2](docs/v2/meanwhile_language.md) 支持中文标识符、位置参数 `fn`、`match` 表达式、`let`、节点及边创建、单跳关系判断与逐边遍历。旧 `.mw` 源码见[迁移说明](docs/v2/meanwhile_domain_language.md#从-01-迁移源码)。`inspect` 输出指定枚举字段的 JSON 分析结果，`diagram` 输出 Mermaid 候选图；它们不执行动作，也不推断未声明的交互和外部服务时序。

`mwc` 是独立的 Rust 程序，不需要 Python、原生扩展或存档服务。`export` 输出可导入的 `meanwhile.blueprint/2` JSON；`check` 做语义检查，成功时默认静默，加 `--summary` 输出编译摘要。若 `item.mw` 声明了 `use demo.label @1`，可运行 `mwc check item.mw --dep label.mw`。用多个 `--dep` 显式提供全部直接和间接依赖，支持混用 `.mw`、YAML 和 JSON。`mwc syntax -` 可直接从标准输入检查未保存的文本。

**[数学标准库](docs/v2/meanwhile_language.md#数学标准库)**：`.mw` 支持有限双精度 `float`（如 `1.5e-3`）。声明 `use std.math @1` 后可调用 `std.math::isqrt(15)`、`std.math::sqrt(2.0)`、`std.math::hypot(x, y)` 等原生函数。整数显式用 `float(n)` 转换。示例见 [nightbus 的光讯与对表公式](packs/story/nightbus/blueprint.mw)。

Python SDK、宿主、离线 CLI 和 `tools/codegen.py` 使用同版本 `mwc`，先查找 Python 环境的脚本目录，再查 `PATH`。修改 Rust 后执行 `python -m pip install ./native/v2/crates/py ./native/v2/crates/compiler` 更新两者。`python -m meanwhile.sdk.mw label.mw --check` 等旧命令仍可使用。

服务端和离线 CLI 按路径排序读取 `packs/<分组>/<包目录>/`。有 `pack.toml` 时只收集直属 `.mw`，包括名为 `blueprint.mw` 的普通成员；无清单时只识别原有 `blueprint.mw` 或 `blueprint.yaml` 入口。`blueprint.yaml` 不能与清单或旧 MW 入口共存。

`std.*` 标准库的 12 个包以 `packs/std` 和 `packs/rpg` 中的 `blueprint.mw` 为唯一源码，`km.*` 可继续使用 YAML。可从[步进时钟](packs/std/time_stepped/blueprint.mw)、[背包](packs/rpg/inventory/blueprint.mw)和[声音传播](packs/rpg/speech/blueprint.mw)开始阅读。Rust 测试直接读取 `.mw`，不需要先生成 JSON；`vectors.yaml` 仍是行为测试数据。

## 开发与验证

修改接口、共享协议或蓝图后，在已安装 `meanwhile_v2` 且执行过 `npm --prefix web ci` 的环境运行 `python3 tools/codegen.py --write`。提交 `schema/`、`client/internal/gen/` 和 `web/src/gen/` 下的对应变更。完整 Python 套件还需要 Registry 测试依赖和 `zstd` 命令（离线转换工具与互操作测试使用，正常启动和归档不需要）。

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
