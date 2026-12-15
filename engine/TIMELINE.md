# 时间线、分块存储与按需模拟

一个存档一个 SQLite 文件。只在本档共享对象，不依赖来源数据库、其他档或外置对象目录。冷档外层压缩独立于库内分块，见 [ARCHIVE.md](ARCHIVE.md)。不要用旧进程操作新格式。

## 磁盘格式

- 运行时只支持 SQLite `PRAGMA user_version=11`（`timeline.DB_VERSION`）和 `schema_version=14` 的 CAS 快照。两个版本分别校验，任一不符即拒绝。普通读写不升级、不补表，也不把未分块的完整快照当成关键帧。仅 v13/10 可用下述离线工具迁移。
- `evolution` 是必需的热状态对象，未启用独立演化时为 `{}`。旧回合不补 `turn.advance`，不重放输入、触发规则或推进时钟。
- `generations` 固定本线各实例 ID 的最后代次，含已删除的 ID；不是实体存在性索引。回执保存实际角色代次，定时任务固定相关实例代次，按各节点的热帧和增量还原。
- `nodes(id,parent_id,step,snapshot)` 的第 0 步、每 20 步以及分叉点是关键帧。关键帧存热状态和 `$blocks` 根摘要。控制权、时间、当前回合、全局记忆等在热状态中。其他节点存热状态的差异。因此关键帧完整可寻址，但不会重复嵌入全部人物、场景和历史事件。
- 热帧必须有非空 CAS 根、类型注册表摘要 `$types`、模拟回合 `tracking.turn`、登记序号 `$serial` 和自定义图标记 `$custom`。定义和启用的规则包存入对象池；`$rulesets`、`$simulation` 分别标记已启用的规则包和场外模拟。读取定义时核对 `$types`。
- `$timeline: delta/1` 封套含 `parent`、`patch`、`result`、`sha256`。补丁中未出现的键保持，`[]` 删除，`[value]` 整体替换（包括 `[null]`），对象递归。列表整体替换。按父链最多读一个关键帧和 19 个增量。核对父链、步号、封套与最终热状态的 SHA-256，不重跑剧情、交易或规则。关键帧自身无独立签名；校验针对意外损坏，不是认证。
- `cas_objects` 是内容寻址对象池。`cas.py` 以 SHA-256 区分索引节点与值，使用可持久化有序树，按键的哈希确定优先级。改变少量键只新建必要路径，旧版本仍引用原根。索引只含键和摘要；值单独编码，大对象压缩有收益时用 Zstd。每次读取对象都校验内容。每个 Store 的读取缓存有上限，不跨回滚复用。
- `blocks.py` 分开存储静态档案、动态人物、物品、场景、通道、关系、访客、图声明和事件。`@who`、`@item`、`@door`、`@rel` 提供空间和关系查询。`@memory` 按人物和登记序号倒序取最近事件，再解析该人的主观覆盖。`@order` 保留事件登记顺序。`@due` 按绝对游戏分钟和登记次序稳定排序，支持同分钟多任务。
- `summaries` 必须为每个节点保存一条派生摘要，正文与输入各至多 256 字符。`list`、`history` 和管理端列表/节点树直接读取摘要，缺失时报错。管理端详情仍会完整读取当前头一次。历史节点多时，返回整棵树仍需遍历摘要。

## 离线迁移

[migrate_v14.py](../tools/migrate_v14.py) 默认只接受整批 v13 快照、SQLite 10 的独立存档。不要手改版本号。先停用所有读写端（包括常驻进程、管理台和外部 SQLite 连接），保持离线直到核验完成。使用新版工作区和 Python 3.14，文件系统要求同[冷归档](ARCHIVE.md)。预留整批原件副本、升级副本、独立备份，以及单档解压和事务日志空间。备份含完整私有数据，不要提交到仓库。

在仓库根目录用 Bash 逐步运行，**每步成功后再执行下一步**。以实际全部档名替换示例，不带路径或后缀。`--saves 目录` 可改用隔离副本，默认 `saves/`。备份目录必须在存档目录外，父目录存在，目标尚不存在。

```bash
slots=(甲 乙)
backup="$HOME/story-backup-v13-$(date +%Y%m%d-%H%M%S)"
migrate() { PYTHONPATH=engine engine/.venv/bin/python -B tools/migrate_v14.py "$@" "${slots[@]}"; }
migrate
migrate --apply --backup "$backup"
migrate --verify --backup "$backup"
```

Windows PowerShell 在仓库根目录设置 `$env:PYTHONPATH='engine'`，用 `& '.\admin\.venv\Scripts\python.exe' -X utf8 -B tools\migrate_v14.py` 代替上述 `migrate`，每次在末尾附上全部档名，例如 `'甲' '乙'`。备份目录用独立的新路径。

- 默认只在私有临时目录试迁移。三种模式都使用 `archive.locked` 的目录锁，核对完整清单，拒绝链接、同名双格式、旁文件、WAL 格式和错误的 `CURRENT`。`--apply` 另取热库 SQLite 独占事务，Windows 发布前按冷归档的流程切换到独占读写保护。旧冷档直接校验并解到临时库，发布仍为 `.sqlite.zst`。
- 按节点 ID 逐一检查父链、步数、旧增量封套和还原摘要，包括撤销后不在分支头祖先链上的节点。在数据库副本更新热关键帧的版本和 `evolution={}`，保留原增量补丁，重算 `result` 和 `sha256`。不重打包 CAS、不重装资源、不创建迁移节点或分支。这是存储升级，不是[规则升级](ORTHOGONAL_WORLDS.md#72-资源包升级与故障修复)。
- 每档用新运行时完整还原所有节点，核对拓扑、热状态、根、可达 CAS 对象、摘要、SQLite 完整性与外键。逐行比对整个对象池（含不可达对象）、身份、分支、修订号、标签和请求回执。`--apply` 全批通过后，先逐字节备份原格式文件和已有的 `CURRENT`，回读校验并同步，再按原文件名逐档原子替换。不会改写 `CURRENT`、旧 `.bak` 或其他非存档文件。
- `--verify` 将现档与升级前备份逐档对照，不发布。**恢复游戏之前执行**：新回合、切档、增删分支或改变归档状态都会使精确比对失败。核验通过后只启用新版进程并重读上下文；保留独立备份。
- 多档替换不是单个原子事务。发布出错会尝试恢复已替换的原件；强杀、断电或恢复失败可能留下混合版本和含明文的临时文件。遇错保持停机，先保全现场和日志，核对备份是否完整，不要盲目重试。回退时在隔离目录用升级前整批备份（包括原有 `CURRENT`）和旧版引擎核验后再整体恢复；若已有新写入，先单独保留，回退不会合并这些进度。

**好感度量表迁移**：将旧 `social.Affection` 从 ±150 改为 ±100 时，给上面的试迁、发布、核验三条 `migrate` 命令都加 `--affection`。此模式允许输入 v13/10 和 v14/11，输出 v14/11。按每个节点的实际关系值处理：小于 -100 或大于 100 的截到边界，其余不变。通过 CAS 新建类型与必要的关系记录，重算根和增量摘要，逐项比对所有可达记录；保留原始资源目录、历史操作及请求回执，不对旧文本做替换。仅格式升级的默认模式不转换旧量表。

临时库回归：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest test_migrate_v14 test_timeline test_archive`。

## 开档锁定的资源

开档时按[资源清单](RESOURCE_FORMAT.md)装配故事、世界及其依赖，快照的 `resources.catalog` 保存包版本、依赖和摘要（`packages`）、展开后的资源（`resources`）、引用（`references`）和本世界的世界书条目（`lore`）。后续修改 `content/<package>/package.yaml` 不会改变这些节点。故事和世界短名、人物实例 ID 仍用于本线寻址。

`blocks.py` 将目录单独存为 CAS 键 `resources/catalog`，值用单元素数组封装。热帧中 `resources.catalog` 为 `null` 占位，其余运行状态（`seed`、`serial`、`bindings`、`events`）随热帧和增量保存。局部窗口和完整读取都会按该节点的根还原目录；区块缺失或封装无效时报错，不从当前清单补齐。未变的目录由各节点共享，`fork` 沿用原根，`copy` 连同可达对象一起复制。

## 读取和结算

`timeline.reader(db,node)` 返回一个绑定当前事务和根的短期视图；`window` 加载受控者、创角实例、指定观察者、相应房间人物和物品，以及 8 步以内的环境与通道。邻域只取房间信息，不加载所有物品。`context` 预取最多 8 项待办和受控者最近 5 条事件。未出现在窗口中不表示已经消失。`graph memories` 使用个人索引。

`timeline.play` 在调用者的写事务中基于当前分支头执行。加载变更、路径、支付、任务涉及的必要实体；预演和结算还会载入有系统绑定的人物，以处理场外资源规则，无需为此扫描全部历史事件。资源动作请求记录在 `turn.invoke`，事件见 `resources.events`，详见[资源运行时](RESOURCE_RUNTIME.md)。在局部引用能闭合时，仍用 `WorldGraph.commit`、Pydantic 类型和相同的物理约束结算。按变更集合编码受影响实体，重算局部索引，发布新根、摘要和分支头。有人房间的时间由游戏时钟给出，离场时固化。没有冷记录变化的等待可完全复用原根。

`step` 按节点计数；`tracking.turn` 只计模拟回合（包括零分钟互动）；`world.elapsed_minutes` 只计经过的游戏分钟。管理节点只增加 `step`。`scene --after` 仅预演分钟，`graph preview` 预演完整回合，均不发布结果。

[属性期限](TYPES.md#属性期限)在内存中按所属记录和字段路径保存于 `tracking.expiry`，不加入全局回收的 `tracking.stamps`。冷记录把绝对期限放在自身的 `$expiry`，世界和组件随热帧保存。局部视图只还原载入对象的期限。读档和回合推进共用 `property_lifecycle.expire`，场外对象不必逐轮重写。即使值相同，续期也会将所属记录标记为变更。历史操作原文不会触发续期。

按时间跳到本步末尾，依次处理已到期任务，再应用显式变化和本步新任务。即便人物在远处也会按时结算。`scene --after` 不发布结果。暂不自动推演未定义的 NPC 行动。直接编辑图拓扑、跨区未闭合引用、带待办的跨区移动、全局生命周期回收、依赖原生图的传播规则等需要全量校验。自定义关系投影可带上显式端点局部运行，但仍读取该档的自定义图声明。`show --json`、`map`、`cast`、管理操作、一般图查询和 `diff` 等仍可能完整读取。完整还原比单块查询贵，尤其是小对象很多的档。

## 变换反向索引

`rewrite_index.indexes(完整快照)` 从已校验的 `graph.nodes`、`graph.edges` 和固定的 `rewrites.ledgers` 重建 `@rewrite/` 下的全部键值。它只派生数据，不读写数据库。除 `counts` 外，值都是原始实例 ID；属性、余额、生命周期仍只从事实块读取。引用作为单个路径段，先转义 `%` 再转义 `/`。

| `@rewrite/` 下的键 | 用途 |
|---|---|
| `nodes/类型/ID`、`edges/类型/ID` | 按类型枚举节点和关系 |
| `out/来源/类型/目标/ID`、`in/目标/类型/来源/ID` | 端点邻接和匹配，保留平行边和关闭的边 |
| `parent/部件`、`slot/父实体/槽位` | `composition.HasPart` 的父边和占槽边 |
| `balance/账本/账户/资产` | 非零受管存量边；缺边不代表已建账 |
| `counts` | 全图自定义节点数、边数，用于保守检查动作中间态上限 |

`pack` 首次建索引。`View.update` 对前后事实分别派生键值，删除失效键、替换换主的槽位，与事实一起交给一次 `Store.update`。局部结算仅对脏实例派生索引，数量按整个根的旧值加局部净变化计算。没有跨档缓存或旁表；历史回放、分叉和导出直接跟随同一个根。读查询不会修补或写回索引。

`timeline.reader(db,node).parts(parent_ref)` 供 `graph parts` 使用。它只取父实体、校验所需的祖先链和指定子树的节点与组合边，复用 `composition.parts` 返回相对路径和槽位信息，不扫描全图、房间、物品或事件。`window` 和 `View.preview` 还要考虑观察者：普通节点的公开属性不受距离限制，部件的可见性则仍由完整归属链和逐级暴露规则决定。

局部结算载入声明、动作角色、前置关系的所有候选、组合链与槽位、组件和定时任务依赖。删除部件时补齐入边及出边，防止漏掉外部强引用。账本保留全部开户对象和所有批次的余额边，以原校验器核对容量与守恒；`quantities` 和热帧 `generations`（含墓碑）都不裁剪。新增图实例还要向原根核对 ID。局部快照不保证包含所有场外图事实，不能直接作为完整快照写回。

`rewrites.constraints` 非空时窗口、预演和提交都用全图。变换与全局规则、结果投影写入、多次转移或转移混合级联删除、图容量临界、端点或引用不闭合等情形也回退。`View.commit` 此时返回 `None`，由 `timeline` 在同一事务对原根完整结算。完整调试预演和模拟管线仍可直接使用全图。

## 分支和一致性

`fork`、重新生成以及撤销后从已有父节点继续写，会把相关增量提升为热关键帧。分支继续共享原对象，写入不修改旧根。`undo` 不清理旧节点；无自动垃圾回收。`copy` 只复制目标节点、祖先和沿该路径可达的对象，保留原节点 ID，重新生成摘要。副本使用新身份和独立的 `main`，不继承分支修订号、其他分支、标签或请求回执。`archive` 包含整库。

`schema(db)` 一次建齐所有表和索引。`save_identity` 保存本档唯一标识；本机切换和回退由 `active.revision` 记录。显式分支使用 `branch_revisions`，尚未移动的分支修订号为 0，移动分支头时递增。服务端用 `turn_receipts` 保存请求 ID、摘要和结果，与回合一同提交。

新档 `schema` 后 `start`，写操作在同一目录锁及 `BEGIN IMMEDIATE` 内完成，异常应沿事务边界传出。`append` 适用于已经得到完整前后状态的管理操作，会完整校验。不要把局部窗口传给 `append`。`load`、`history`、`iter_nodes` 提供独立完整快照；`summary`、`recent`、`summaries` 仅供列表。只读访问不会写回。

## 基准样本

以下两组为历史测量值，不代表统一资源包启用后的读取量或耗时。当前资源目录还原和绑定人物加载可用 `PYTHONPATH=engine engine/.venv/bin/python -B -m unittest test_resource_storage` 检查。

CPython 3.14、内存 SQLite、初遇开局，向独立场景增加 N 件物品，另登记 N 条安娜的历史事件。每次查询使用新视图；每项计时 5 次取中位数。局部列包含 `window(context=True)` 和最多 5 条安娜的记忆，不含格式化、CLI 启动、网络、磁盘提交或冷档解压。等待列是连续 5 次调用 `play`，每次推进一分钟。

| N | 局部查询读取对象次数 | 局部读取 | 完整读取 | 等待结算 |
|---:|---:|---:|---:|---:|
| 0 | 107 | 1.09 ms | 0.82 ms | 1.59 ms |
| 100 | 168 | 1.33 ms | 4.42 ms | 1.62 ms |
| 1,000 | 190 | 1.52 ms | 37.72 ms | 1.80 ms |
| 5,000 | 224 | 1.52 ms | 213.72 ms | 2.04 ms |

用 `test_blocks.large_world(n)` 构造样本，`tree.schema(db)`、`tree.start(db, data)` 后，对 `tree.reader(db,0).window(context=True)`、同一视图的 `memories('anna',5)`、`tree.load(db,0)` 和 `tree.play(db,turn())` 计时。读取次数见 `reader.store.reads`。回归测试用 `PYTHONPATH=engine engine/.venv/bin/python -B -m unittest test_cas test_blocks test_timeline`；检查读取量、跨区任务、增量更新、分支隔离、完整还原及对象损坏，不以墙钟时间作为断言。

### 变换读取量

在 `test_rewrite_index.RewriteIndexTest` 的内存样本上调用 `background(N)`、`start()`，每组增加 N 个场外节点、N 条无关边和 N 件远处物品。每列从节点 0 新建视图，统计 `store.reads`，不计热帧读取或时间线追加。局部提交执行 `View.commit`，全量对照执行 `full → state.advance → update`，请求都是关闭投影后的 `apply-drops.json`。两者产生相同热帧和 CAS 根。

| N | `parts('character:anna')` | `window(context=True)` | 完整读取 | 局部提交 | 全量提交 |
|---:|---:|---:|---:|---:|---:|
| 0 | 31 | 149 | 108 | 118 | 112 |
| 100 | 42 | 207 | 523 | 198 | 566 |
| 600 | 55 | 240 | 2,532 | 241 | 2,585 |
| 1,500 | 55 | 242 | 6,132 | 232 | 6,177 |

小图的索引探测可能比顺序读更贵。此表只衡量 CAS 读取，不表示热帧代次表、全账本或大子树的处理成本恒定。专项测试：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest test_rewrite_index`，仅用私有内存库，覆盖只读查询、写入与重建一致、跨档和分支隔离、回放、复制及失败不发布。
