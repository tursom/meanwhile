# Meanwhile · v1 历史资料

本目录保存 v1 时代的设计、案例和使用说明。文中命令、路径和代码链接对应切换前的源码（提交 `c4b73f9`），部分路径在当前版本中已移除。运行、开发和数据隔离请参阅[当前说明](../../README.md)。

> **Every world has a life beyond your story.**
>
> 每个世界，都有你故事之外的生活。

It was supposed to be a tavern.

它本来应该只是个酒馆。

---

**Meanwhile** is a world simulation engine built on a general-purpose graph computation runtime. AI agents use it to tell interactive stories in persistent worlds with branching timelines.

**Meanwhile 是一个以通用图计算为核心的世界模拟引擎。** 世界里的实体和关系构成图，图程序定义变化如何传播、状态如何随时间演化。AI Agent 根据各个角色能感知到的事实，和你一起讲故事。

你正在圣彼得堡的街道上买东西。

与此同时，安娜正在家里准备晚饭。

与此同时，咖啡馆的店主正在考虑更换菜单。

与此同时，另一个时间线里的你们甚至还没有相遇。

**世界不会因为叙事镜头的移开而停止存在。** 在 **Meanwhile** 里，你不需要手写复杂的提示词或手工维护状态栏——直接用你习惯的 AI Coding Agent 打开这个仓库，用自然语言就能开启并掌控整个世界。

## Meanwhile v2 工作台

从仓库根目录启动，使用 Python 3.13+ 虚拟环境、Rust、C++ 工具链、libclang、Go、Node.js 24+ 和 `zstd`。v2 使用独立的工作区。已有故事档仍按下文的 v1 流程打开。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]' -r meanwhile/server/requirements.txt 'maturin>=1.9,<2'
maturin develop --locked -m native/v2/crates/py/Cargo.toml
npm --prefix web ci
python3 tools/codegen.py --check
npm --prefix web run build
go -C client build -o story .
python3 -m web.serve
```

打开 <http://127.0.0.1:8766>，使用账号 `local` 和启动时输入的密码登录。这个启动器只供受信本机使用，每次启动重新指定密码，默认数据目录为 `~/.meanwhile-studio/`。同一目录只运行一个服务进程。多人部署见 [v2 宿主说明](meanwhile/server/README.md)。

在「工作区」新建 `demo`，勾选 `std.time_stepped`，作用域填 `main`，初始节点填 `clock,task`。进入工作台，选 `Initialize`，时钟节点填 `clock`，预演、核对并确认应用。随后可用 `Clock` 查询时间，或在「蓝图图谱」中检查字段和依赖。

在「个人令牌」签发 `game` 令牌并通过安全配置提供 `STORY_TOKEN`。`apply`、`query`、`resume` 接受文件或标准输入的单个 JSON 对象，凭据只从环境读取。下例读取刚创建的时钟。

```sh
export STORY_URL=http://127.0.0.1:8766
client/story --workspace demo --branch main --json query - <<'JSON'
{"query":"std.time_stepped.Clock","params":{"clock":{"t":"ref","v":{"origin":"persistent","scope":"main","id":{"kind":"node","id":"clock"}}}}}
JSON
```

`client/story apply --help` 和 `client/story query --help` 显示构建时的操作表。实际可用的操作取决于工作区锁定的蓝图。提交时保留 `expected_rev` 和 `batch.request_id`，挂起后沿用同一服务、工作区、凭据及返回的 `continuation`。不要将 v1 版号或存档路径传给 v2。

开发时，修改 HTTP 接口、协议或蓝图后运行 `python3 tools/codegen.py --write`，再用 `--check` 验证生成物。Web 单测用 `npm --prefix web test`。首次运行浏览器测试可用 `npm --prefix web exec -- playwright install chromium --only-shell`，或通过 `CHROMIUM_PATH` 指定本机浏览器。运行 `npm --prefix web run e2e` 会构建前端并在独立临时服务上测试，不连接已有部署。

目前旧版评测、Registry 资源目录对照测试和客户端兼容协议仍使用 v1 文件。移除这些依赖并在不含旧目录的副本中完成回归后，才能退役旧入口。

## 如何开始游玩（v1 故事档）

### 1. 打开项目（推荐同时启动管理台）

**账号版从新的私有目录开始，不会读取旧版仓库里的存档。** 默认 `single` 信任本机，自动登录本机管理员。多人或不互信的 Agent 请先按[部署说明](story_server/README.md#初始化与切换)初始化 `multi`，再启动服务。

用支持终端与文件读写的 AI Agent 打开本仓库目录即可开始游玩（Agent 会自动读取 [AGENTS.md](AGENTS.md) 与 [engine/README.md](engine/README.md) 了解引擎规则）。

完成[安装与构建](#安装与构建首次使用)后，从项目根目录启动常驻服务。Linux：

```sh
./admin/start.sh
```

Windows（PowerShell 5.1 或 7）：

```powershell
.\admin\start.ps1
```

- 启动后可访问 Web 管理台 `http://127.0.0.1:8765/`，浏览和编辑资源包、管理存档和分支。在[世界工作台](story_server/STUDIO.md)里可以手动主持、观察世界、预演回合、确认创世操作或使用可选 AI 助手。
- 未启动常驻服务时，Agent 也会自动走离线模式。

### 2. 直接用自然语言指挥 Agent

你不需要手敲引擎命令，直接告诉 Agent 你想做什么即可：

| 你想做什么 | 直接这样对 Agent 说 |
|---|---|
| **看看能玩什么** | 「看看有哪些故事」「看看有哪些存档」 |
| **扮演城市意识** | 「默认新开潮汐初醒，叫回声湾」：通过旧码头和车站两个观测站感知世界。 |
| **开一局新故事** | 「新开林间药铺，叫雾松」「从春节开一局叫白夜」（Agent 会自动向你收集创角问卷；想省事可以说「默认开局」） |
| **单人悬疑短篇** | 「新开《劳驾，开一下门》」（`automatic-door`）。雨夜，23:40 开往山顶天文台的末班车。事故之后，有个人失踪了。 |
| **继续旧存档** | 「读档主线并继续」「看看主线第 3 步发生了什么」 |
| **推进当前回合** | 直接输入你的动作和台词，例如「我拍掉大衣上的雪，走过去问她是不是房东」 |
| **控制正文篇幅** | 「以后每轮写 800 到 1200 字」「这轮写长篇」「这次会话每轮约 600 字」「恢复自动篇幅」 |
| **查看在场与感知** | 「看看谁在场」「我能看见什么？」「安娜在那边能听见什么？」 |
| **切换控制人物** | 「接管安娜」（之后你改为扮演安娜，原人物交由叙述者扮演） |
| **分支、标签与回退** | 「标记第一次约会」「从这里开分支叫留在家」「从第 3 步开分支叫重逢」「撤销上一步」 |
| **切分支与另存** | 「切回 main 分支」「另存为出门前」「对比第 7 步和第 8 步」 |
| **跨世界串门** | 「把主线里的安娜请到雾松来串门」「让访客离场」 |
| **设定与存档维护** | 「看看有哪些人物资源」「把安娜导出成酒馆卡」「归档闲置存档」 |

> [!TIP]
> 在游玩过程中，你只负责决定**当前受控人物**的行动、台词与意愿；查档、开分支、讨论设定时，Agent 只会操作存档而不会擅自推进剧情。

## 创意工坊

账号版的「创意工坊」默认关闭，开启后可预览本地包、使用已缓存的便携组合、切换和移除组合。个人工坊不使用服务器的上游凭据，也不开放发布或节点取件。资源服务器独立运行，不需要游戏存档或 AI 密钥。

- [本机配置、临时双服务演示与使用说明](workshop/README.md)
- [部署独立资源服务器与网站](registry/README.md)
- [账号注册与 OIDC 登录](registry/ACCOUNTS.md) · [作者主页、社区互动与订阅](registry/COMMUNITY.md)

## 内容包与存档

**个人创作**：管理台 → 资源库可建包，私有包在 `STORY_DATA_DIR/users/<user_id>/player_content/`。请备份部署数据根。清单采用 [meanwhile.package/2](engine/RESOURCE_FORMAT.md)，包和资源分别有永久 UUID 和独立版本。开启 `export` 后可[从存档提取角色与场景](engine/SAVE_EXPORT.md)。独立工坊工具另见[离线签名与密钥恢复](workshop/KEYS.md)、[私网分块传输](workshop/SWARM.md)和[站点治理](registry/POLICY_IR.md)。

**内置资源**：`content/<package>/package.yaml` 随引擎维护，可以提交 Git。开档时，存档锁定故事、世界及其依赖包的内容。之后修改清单会影响新开局，不会改写已有存档或其分支。

仅在可信本机 `single` 模式下，可在项目根目录用 Python CLI 只读查询（Windows 将 `python3` 换成 `& '.\admin\.venv\Scripts\python.exe' -X utf8`，仅安装 CLI 见[引擎说明](engine/README.md#windows-离线-cli)）：

```sh
python3 engine/story.py resources saint_petersburg  # 展开这个包及其依赖；不传包名查全部
python3 engine/story.py stories                    # 查故事短名和起点
python3 engine/story.py card shared.anna           # 查人物资源
python3 engine/story.py form --story old-town --start 初遇 --player shared.tursom
```

`old-town` 仍是旧城区的故事短名。`shared.anna` 是人物资源 ID，在旧城区叫 `anna`，在林间药铺叫 `keeper`。接管和回合操作用 `cast` 查到的**本线实例 ID**。新版仅使用当前账号的 [Native 存档](engine/TIMELINE.md)，不提供旧版数据导入。

**正交世界**：新故事「隔岸钟声」的短名是 `chime`。见[演化域运行时](engine/EVOLUTION.md)、[图程序](engine/EVOLUTION_PROGRAM.md)、[竞争与持续动作](engine/EVOLUTION_JOBS.md)及[演化程序升级](engine/EVOLUTION_UPGRADE.md)。存档格式升级不会替换旧故事锁定的世界法则。

## 引擎能做什么

**换一套世界法则，不用换引擎。** 图计算内核提供传播、筛选、聚合和结构变换等通用操作。世界作者可以用这些操作定义一扇门如何隔音，甚至决定两个世界是否共用时间。

- **一句话能传多远？** 在[发言示例](engine/domains/speech.py)里，先说「我叫安娜」再关门，门外的人能听清原话；先关门再说，门外的人只能听见人声。两次回合结束时门都关着，计算用的是发言那一刻的通路。听清原话的阈值由示例定义。
- **梦里过了五刻，现实过去多久？** 在[《隔岸钟声》](engine/EVOLUTION.md)里，你可以花五刻走到梦中的钟楼，现实的时钟一分也没走。梦境和现实各有自己的图和时钟，只有经由故事声明的通道，消息才能跨界传递。

**想写自己的故事？** 直接把设想讲给 Agent 听。比如：

> 我想写一家只在梦里营业的酒馆。客人在里面待多久，醒来都还是入睡的那一分钟。只有一件事能惊动现实：酒馆打烊时，客人床头的闹钟会响。请参考《隔岸钟声》做个新故事，试试客人提前离店和留下等打烊这两种情况。

你来决定提前离店的客人还会不会被闹钟叫醒。查[图程序协议](engine/EVOLUTION_PROGRAM.md)、编写规则、验证两种结局，这些可以交给 Agent。

**实现说明**：发言示例用到的高级作用域程序需要宿主[显式装配](engine/runtime/GUIDE.md)，普通故事不会自动把正文对白当作发言动作。

### 世界与叙事工具

- **时间线与分支（CAS 存储）** 每个存档对应一个 `saves/<档名>.sqlite` 文件或 `saves/<档名>.blobdb` 目录，支持任意节点分叉（`fork`）、标签（`tag`）、撤销（`undo`）、差异对比（`diff`）、独立导出（`copy`）与 Zstd 冷归档（`archive` / `restore`）。详见[存储后端与构建配置](native/LSM.md)。
- **类型注册表与按需增量**：[模块化类型与组件](engine/TYPES.md)随时间线固定，使用 Pydantic v2 校验回合提交与快照状态；支持 `full` / `turn` / `delta` 增量上下文读取及 `control` 受控人物切换。
- **故事自定义回合视图**：[TurnView](engine/VIEWS.md) 组合场景、正文、对白、交易记录与人物状态。可以在故事资源中声明视图，也能用 Python SDK 编译可复用视图包。
- **空间、物品与感官隔离**：支持场景连通图、门锁状态、声音与气味跨房间衰减传播、人物独立感知（`scene --as`）与按需定时结算（`schedule`）。
- **世界图与生命周期**：以图结构管理跨实体关系、共享事件、主观记忆视角（`graph memories`）及临场扩展/临时实体的自动回收。
- **Rules IR v2 与场外模拟**：支持编译为 JSON IR 的确定性规则包（附 Python SDK）以及分支隔离的宏观场、因果事件、人物信念与用户 Agent 导演推演。
- **多世界与跨档串门**：同一人物资源可通过世界覆盖（`overrides`）与故事开局规则在不同世界实例化，并支持从其他存档只读邀请访客（`visit` / `depart`）及导出 SillyTavern Character Card V2。
- **常驻服务、Go 客户端与 Web 管理台**：FastAPI 统一服务托管游戏 v1 API、幂等回合提交、SSE 事件推送与 React 管理界面；纯标准库 Go 客户端（`client/story`）适合 Agent 低开销调用。

## 安装与构建（首次使用）

### 环境要求

- **Python 3.14+**（需内置 `compression.zstd`，用于 Zstd 冷归档）
- **Rust stable + Cargo**（从源码构建 [Native 扩展](native/README.md) 时需要；已有对应平台的 wheel 可直接安装）
- **Go 1.22+**（用于构建 `client/story`）
- **Node.js & npm**（用于构建 `admin/frontend` 管理台前端）

### Windows 初始化

本机 CLI、管理服务和 Go 客户端使用 Windows 原生工具，服务通过回环 TCP 通信。只有**自建**[创意工坊 Registry](registry/README.md#windows-docker-desktop) 才需要 Docker Desktop 的 Linux 容器。只用 CLI 可跳过前端和 Go，见[独立安装](engine/README.md#windows-离线-cli)。

在 Windows PowerShell 5.1 或 PowerShell 7 中逐步执行，先换成实际项目路径。没有 `py` 启动器时用 `& '实际路径\python.exe'` 指向已安装的 Python 3.14，代替 `py -3.14`。不要与 Linux/WSL 共用 `.venv`、`node_modules` 或可执行文件。

含中文的命令可以直接粘贴到终端；若另存为 `.ps1` 供 PowerShell 5.1 执行，请用 UTF-8 **带 BOM**。传给程序的 JSON 和资源清单则使用 UTF-8 **无 BOM**。

```powershell
Set-Location -LiteralPath 'C:\My Projects\Meanwhile'
py -3.14 -X utf8 -m venv .\admin\.venv
& '.\admin\.venv\Scripts\python.exe' -X utf8 -m pip install .\native -r .\admin\requirements.txt
& '.\admin\.venv\Scripts\python.exe' -X utf8 -B .\engine\story.py stories

npm.cmd --prefix .\admin\frontend ci
npm.cmd --prefix .\admin\frontend run build
go -C .\client build -trimpath -o story.exe .
.\admin\start.ps1
```

在第二个 PowerShell 窗口进入项目根目录，运行 `.\client\story.exe --url http://127.0.0.1:8765 --json list`。未建档也能列档。访问 <http://127.0.0.1:8765/>；在服务窗口按 Ctrl+C 停止。脚本只使用已有虚拟环境，无需激活，不安装依赖或改写配置。执行策略限制脚本时，可用[直接启动命令](story_server/README.md#windows-启动与验证)。

### Linux 初始化

在项目根目录执行：

```sh
# 1. 创建 Python 环境并安装常驻服务与引擎依赖
python3 -m venv --copies admin/.venv
admin/.venv/bin/python -m pip install ./native -r admin/requirements.txt

# 2. 构建 Web 管理台前端
npm --prefix admin/frontend ci
npm --prefix admin/frontend run build

# 3. 构建 Go 客户端
CGO_ENABLED=0 go -C client build -trimpath -ldflags='-s -w' -o story .
```

需要单独的引擎测试环境时，可按 [engine/README.md](engine/README.md) 在 `engine/.venv` 安装 `./native` 和 `engine/requirements-test.txt`。

## 目录结构

```text
.
├── engine/         # 核心引擎、Python CLI (story.py)、类型契约与详细文档
├── native/         # Rust 寄存器 VM、图计算、新版存储与 Python 绑定
├── story_server/   # 常驻 HTTP 服务 (FastAPI)，提供游戏与管理台 API
├── client/         # 零第三方依赖 Go CLI 客户端 (client/story)
├── admin/          # Web 管理台后端及 React + Vite 前端 (admin/frontend)
├── content/        # 引擎内置包，纳入版本控制
│   ├── narrative/  # 故事、世界、人物、地图、世界书等资源类型
│   ├── shared/     # shared.anna、shared.tursom 等人物资源
│   └── …           # saint_petersburg、fantasy、tide、life、demo 等包
├── examples/       # Rules SDK 示例脚本与测试向量
└── workshop/       # 工坊组合与信任管理；个人数据在仓库外的 STORY_DATA_DIR
```

## 测试

```sh
# Go 客户端测试
go -C client test ./...

# HTTP 服务集成测试
admin/.venv/bin/python -B -m unittest story_server.test_http

# 管理台测试
admin/.venv/bin/python -B -m unittest discover -s admin

# 核心引擎单元测试
engine/.venv/bin/python -B -m unittest discover -s engine
```

## 延伸文档

- [引擎使用与回合协议](engine/README.md)
- [资源清单、类型与引用](engine/RESOURCE_FORMAT.md)
- [资源装配与运行时](engine/RESOURCE_RUNTIME.md)
- [Go 客户端说明](client/README.md)
- [Story Engine Server v1 接口与部署](story_server/README.md)
- [世界图与按需实体化](engine/GRAPH.md)
- [从领域需求到通用架构：标准设计流程与工作表](engine/DOMAIN_DESIGN.md)
- [按需构建世界：Agent 协作、现实世界预设与旧档升级](engine/WORLD_BUILDING.md)
- [认知参考规格：红石七号，三年后（设计草案）](engine/COGNITION.md)
- [作用域图、授权边界与结构变换（设计规格）](engine/SCOPED_GRAPH.md)
- [图传播、有界竞争、演化度量与惰性求值（设计规格）](engine/GRAPH_COMPUTATION.md)
- [Agent 运行时、分级调度与隔离推演（设计规格）](engine/AGENT_RUNTIME.md)
- [v8-draft 声明式编译器与运行时 IR 契约（原型草案）](engine/V8_DRAFT.md)
- [v8 运行指南：持久作用域、认知、语义任务与原生时间线](engine/runtime/GUIDE.md)
- [场外模拟与导演交互](engine/SIMULATION.md)
- [Story Rules v2 与 Python SDK](engine/RULESETS.md)
- [时间线与分块存储](engine/TIMELINE.md)
- [Native 构建、本地故事试跑与存档验证](native/README.md)
- [Rust 世界内核：图计算、事务与持久化（设计提案）](engine/NATIVE_ENGINE.md)
- [存档设计：版本化图、类型化数据块与叙事存储（设计提案）](engine/SAVE_STORAGE.md)
- [存档冷归档](engine/ARCHIVE.md)与[停服迁移、备份和恢复](native/BLOB_MIGRATION.md)

## 许可证

本项目基于 [MIT License](LICENSE) 开源。

---

### 与此同时，在一家图灵完备的酒馆里

「老板，几点打烊？」

「等最后那桌走了。」

「那您得先证明他们会走。」

老板刚拿出纸笔，最后那桌就有人举起了酒杯。

「您要是证明我们会走，我们就一直喝下去。」

「您要是证明我们不会走，我们就立刻结账走人。」

第二天，酒馆门口多了一块牌子：

> **本店实行预付费制，严禁客人访问自身的判定结果。**
