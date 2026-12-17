# Meanwhile v2 实施效果审计

审计基线为 `master` 的 `c68f2c3`。按[实施计划](implementation_plan.md)核对 WP-00 至 WP-16，接口冲突按[冻结契约](v2_frozen_contracts.md)判断。以下路径相对仓库根目录，Rust 的 crate 短路径相对 `native/v2/crates/`。行号对应被审计提交。所有动态验证使用临时目录和合成数据。

**基线验收建议为暂缓全量签收。** 基线 Linux 自动化门禁全部通过，两个领域的 Rust 场景也能运行。额外验证发现限权写入会删除未编辑的引用，预演和提交可给出相反结果，工作区删除可能覆盖未确认的分支变化。正式宿主还缺少部分双域场景依赖的可信初始化和同步流程。

## P1 修复复验

下文保留 `c68f2c3` 的原始复现和验收条件。七项 P1 的修复与回归入口如下。问题 8 及其他独立的 P2、性能和平台覆盖项仍按原审计单独跟踪。

| 问题 | 修复行为 | 回归入口 |
|---|---|---|
| 2 | 预演和提交共用补丁校验，按同一实体最终保留的组件集检查依赖。 | `native/v2/crates/runtime/tests/slice/dependencies.rs` |
| 3 | 编译时拒绝跨组件、引用可见性相关的过滤以及同包两类索引重名。写入、查询及降级检索使用同一分析器配置。 | `native/v2/crates/compiler/tests/validation.rs`、`native/v2/crates/runtime/tests/slice/indexes.rs` |
| 4 | [宿主受信任务](../../meanwhile/server/README.md#受信导入和同步)锁定来源和初始图，重开核验绑定代次，独立执行系统同步。游戏和协作权限保持不变。 | `meanwhile/server/tests/test_import.py` |
| 5 | 删除须携带同次 `show` 的 `delete_token`、目标分支的 `expected_rev` 和明确确认。实例或分支头变化使凭据失效。 | `tests/test_cutover.py`、`web/e2e/studio.spec.ts` |
| 6 | 创建、复制和恢复在发布前计入暂存目录和 SQLite 打开开销。超额仍允许经核验的工作区删除。 | `meanwhile/server/tests/test_quota.py` |
| 7 | 创世遇到屏障时终止且释放句柄，不签发审批。普通续算可更正无效回复，最终事件保留原路由主题。 | `meanwhile/server/tests/test_continuations.py` |
| 9 | 每个影响范围按轮次和观测时间同步记录最新复验。仅唯一最新通过证据可恢复，时间并列时等待后续证据。 | `tests/packs/km/tests/scenarios/risk.rs` |

复验使用临时工作区和合成数据。已有工作区仍使用锁定的蓝图，未自动升级 KM 规则或重建历史全文索引。旧索引中的禁用词项不再参与召回，文档长度统计随相应记录重建而更新。

## 一、优先修复的数据正确性问题

### 1. P0 · 限权写入会删除未编辑的引用（WP-07、08）

**三后端复现。** 用全权令牌在 `s/a` 上创建组件，内容为 `n=1`、`links=[hidden/b]`，其中 `links` 的类型为 `list(ref(node))`。改用仅有 `s` 读写权的令牌执行 `set_field n=42`。用原全权令牌复查，Memory、SQLite、BlobDB 都返回 `n=42, links=[]`。两个磁盘后端关闭重开后结果相同。去掉全部索引再做对照，三个后端的修订 2 都保留原始引用。修订 3 中，全权写入保留引用，限权写入丢失引用。该复现使用原生绑定的限权令牌，默认 HTTP 宿主给同一所有者的所有作用域授予相同权限。

`native/v2/crates/runtime/src/view.rs:264–305,331–350` 从读取结果中剔除不可见引用。`runtime/src/pipeline/changes.rs:115–150,199–206` 在裁剪后的副本上合并字段，再通过 `SetComponent` 替换整个组件。读时裁剪产生的空列表因此进入持久状态。

**验收条件**　写入只合并显式变更的字段，未编辑字段保留原始值。三后端都要覆盖全权创建、限权修改、全权回读，以及不可见引用与可见引用交错的列表。不得将未裁剪值暴露给表达式或回执。

### 2. P1 · 合法的依赖顺序在提交时被打乱，预演未发现（WP-03、07、08、13）

**真实 HTTP 复现。** 定义两个空字段节点组件 `ZBase` 和 `AChild`，后者声明 `requires: [ZBase]`。同一动作依次向空节点挂 `ZBase`、`AChild`。在修订 1 以同稿调用 `/story/turns/verify` 得到 `200 committed`，随后 `/story/turns` 返回 `422 SCHEMA_INVALID` 和 `missing required component`。分支仍为修订 1。

`native/v2/crates/compiler/src/passes/schema.rs:145–176` 按组件名称遍历分配 ID。`runtime/src/pipeline/changes.rs:197–206,268–289` 按 ID 输出补丁，预演跳过存储校验。`store/src/graph.rs:295–297,320–331` 逐个组件检查依赖，于是 `AChild` 先于 `ZBase` 被检查。

**验收条件**　以同一实体的最终组件集校验依赖，预演和提交共享无副作用校验。将两个组件互换字典序后结果应相同，真正缺少依赖的草稿应在预演时失败。

### 3. P1 · 已编译的索引可返回错误的完整结果（WP-03、05、07、08）

| 已复验场景 | 观察结果 | 代码依据 |
|---|---|---|
| HTTP 创建 `target: Data`、`where: 'not has(node, Off)'` 的有序索引。先写 `Data`，再仅挂 `Off` | 查询仍返回 `off=true` 的行，且 `complete=true`。用原值重写 `Data` 后才消失 | `native/v2/crates/runtime/src/pipeline/changes.rs:227–234` 只在目标组件变更时重算。`pipeline/steps.rs:116–130` 的事务内调度同样只看目标组件 |
| 同一个包声明同名有序索引与全文索引，目标都是 `Data`，写入一条符合条件的记录 | 三后端均编译和提交成功。有序查询 0 行，文本查询 1 行 | `native/v2/crates/store/src/graph.rs:231–244` 以名字选索引，`store/src/indexes.rs:87–114` 按实体替换旧行 |
| 仅启用 `analyzers: [token_bm25]`，索引 `alphabet`，查询 `alphabex` | 仍通过 trigram 召回。此项为 P2 配置问题 | `native/v2/crates/runtime/src/pipeline/changes.rs:235–258`、`index/src/search.rs:136` 均直接调用 `index/src/analyze.rs:17–69` 的固定分词流程 |

**验收条件**　让编译器记录过滤依赖并在变化时更新索引，或明确拒绝暂不支持的过滤表达式。两类索引按种类隔离或在编译时拒绝重名。建索引和查询应遵守同一分析器配置。以上跨组件条件来自扩展蓝图，仓库现有四个带过滤条件的有序索引均只读自身字段。

## 二、正式宿主与场景验收的差距

### 4. P1 · 通过 Rust 测试的初始图无法通过标准工作区入口建立（WP-10 至 14、16）

- `tests/packs/rpg/vectors.rs:220–233` 和 `tests/packs/km/tests/s5.rs:226–251` 用底层存储补齐关系边。`tests/packs/rpg/scenarios.rs:130–145` 直接用 `PutAudit` 写认知绑定。`tests/packs/rpg/README.md:17–21` 和 `tests/packs/km/README.md:23–25` 说明了这些受信端职责。
- `meanwhile/apps/core/local.py:39–43,163–175` 创建时只传文档与裸节点。`native/v2/crates/py/src/lib.rs:130–158` 可以接收桥定义，但宿主未传，且没有初始边参数。`runtime/src/pipeline/changes.rs:112–115` 要求补丁目标已经存在。真实服务创建时提交 `initial_edges` 或 `bridges` 均得到 422。创建一个叫 `door` 的节点后，用同名边执行 `std.spatial.Close` 返回 404。
- `packs/std/cognition/blueprint.yaml:3–15` 声明了 `EpistemicBindingTable`。编译器检查字段并记录源码位置，测试自行写绑定。未找到正式宿主负责绑定创建和代次复验的路径。S1、S2 对感知和屏障的断言不能证明这部分已接通。
- 生成表中 135 个蓝图动作有 25 个要求 `system_sync`，其中 18 个属于 KM。`meanwhile/server/routers/execution.py:45–54` 与 `meanwhile/cli/main.py:51–66` 均未接入该类可信执行主体。有效 `km.git.ImportCommit` 请求走 `/collab/changes` 得到 401，符合当前权限设计。缺口是未提供可信同步任务，不能靠提升普通用户权限处理。

**验收条件**　用受信任的导入或初始化流程构建场景并锁定来源。通过正式宿主从空目录跑通 old-town 的门与听者、chime 双时钟桥接和 KM 父提交解析。测试准备阶段不直接调用 `WorldStore::commit`，普通游戏和协作令牌仍不得执行系统同步。

### 5. P1 · 工作区删除只校验一个分支（WP-13、14）

**真实 HTTP 复现。** 客户端读取 `main=1, side=2`，另一写入将 `side` 推进到 3。以原 `main` 的 `expected_rev=1, confirm=true` 删除，服务返回 200，工作区列表变空。测试只删除了此次创建的临时工作区。

`meanwhile/server/routers/workspaces.py:18–19,57–60` 接收分支版本。`meanwhile/apps/core/local.py:177–184` 校验该分支后移除整个目录。写锁无法识别在获取锁之前已完成的其他分支写入。

**验收条件**　删除前校验绑定工作区实例及所有分支头的版本凭据。任一分支自确认以来发生变化都应冲突，原工作区仍可读取。

### 6. P1 · 配额估算不足，超额后也无法删除（WP-14）

**真实 HTTP 复现。** 复用 `meanwhile/server/tests/test_http.py` 的 `CREATE`，节点替换为 `n0` 至 `n1999`。将限额设为当前用量加宿主估算值。该轮预留 109,306 字节，按宿主 `usage()` 计算实际增加 123,052 字节。创建返回 200，超出 13,746 字节。随后已确认删除返回 429。具体差额随节点名称和存储环境变化。

`meanwhile/server/host.py:59–68` 按固定开销、请求和蓝图长度估算。`meanwhile/apps/core/local.py:84–91,147–158` 在执行前检查一次，发布暂存目录前没有按实际大小复核，删除也会申请额外空间。

**验收条件**　创建、复制和恢复发布前核算实际占用。超额写入不得发布。确保释放空间的操作在账户超额时仍可完成，并保留身份及版本检查。

### 7. P1 · 创世预演挂起后返回的句柄不可用（WP-08、13、14、16）

**真实 HTTP 复现。** 初始化 `std.time_stepped`，在时间 3 安排事项，用创世预演执行 `Advance(delta=8)`。得到 `preview.status=suspended`、`approval=null`。使用同一创世凭据和实际 `task_id` 回复，`/resume` 返回 `409 INVALID_CONTINUATION`，详情为 `unknown continuation`。

`meanwhile/server/routers/execution.py:57–61,73–76,120–139` 对创世预演直接返回，绕过 `remember()`。`web/src/studio/workbenchValues.ts` 的 `readPreview` 也移除了该句柄。`client/README.md:56` 仍说明可用 `author-resume`。不为未完成的预演签发审批是正确行为。

同一续算流程另有两项 P2 问题。普通屏障先回复空字典，再发正确回复，两次均为 409。`native/v2/crates/runtime/src/lib.rs:141–177` 在校验回复内容前消费句柄，宿主只在成功时删除 `pending`。协作评审挂起再提交时，真实 SSE 收到 `workspace.commit`，没有保留原来的 `collab.reviews` 主题。`meanwhile/server/routers/execution.py:57–61,167–171,198–206` 未保存原路由主题。

**验收条件**　明确创世预演跨屏障的审批语义，在完整预演、绑定全部回复和人工确认前禁止正式写入。若预演不能续算，应释放内核状态并返回清晰的终止结果。错误回复的可重试性、句柄清理和最终事件主题要在宿主与内核保持一致。

### 8. P2 · KM 续页错配被计为完整空集（WP-12）

现有通过用例 `tests/packs/km/tests/scenarios/trace.rs:205–210` 在 `R7/p2` 里放入 `Exchange.request=R8`，断言 `Adopted` 返回空列表。`tests/packs/km/tests/s5.rs:163–174` 的 `rows()` 同时强制 `complete=true`、`degraded=None`。`packs/km/check/blueprint.yaml:385–426` 会排除不匹配的记录，但这不能证明 R7 续页已取得。对照[历史场景 S-45](../history/engine/API_COLLABORATION.md#L345)，此时无法确定响应来源。

**验收条件**　由可信适配器核对证据身份和版本，错页明确拒绝或标记不完整。加入同一证据、正确版本且确实没有采用记录的对照用例。

### 9. P1 · KM 已有更新的失败证据，旧通过记录仍能关单（WP-12）

**额外 Rust 用例复现。** 在临时副本中复用 `tests/packs/km/tests/scenarios/risk.rs` 的 `risk(1)`、`verify` 和 `recover`。时间 6 将 A 标为 `open`，时间 8 对同一前端、页面、部署、约定和断言复验通过，时间 9 再次复验失败。查询 `km.check.Results` 确认记录顺序是 `[pass, fail]`。未额外调用 `Escalate`，在接收时间 20 以时间 8 的通过记录和 `oldTrafficEnded=true` 执行 `Recover`。事项从 `open, active=true` 变为 `recovered, active=false`，保持活动的断言失败。

`packs/km/check/blueprint.yaml:243–291` 的 `Verify` 写入独立结果，`Recover` 比较所选结果与 `Impact.observedAt`，没有核对该范围是否已存在更新的反证。原用例 `tests/packs/km/tests/scenarios/risk.rs:219–239` 覆盖先失败后通过。反向顺序暴露了[恢复条件](../history/engine/API_COLLABORATION.md#L206)的缺口。这里验证的是蓝图动作组合，没有假定外部同步器必然漏发升级动作。

**验收条件**　关单时在同一事务核对本轮同范围的最新有效证据。有更新失败或先后无法确认时拒绝自动恢复。覆盖先通过后失败、先失败后通过、其他范围失败、迟到旧失败及重复投递。

### 补充边界 · 同一作用域的标签隔离（WP-08、12）

在两个合成内存库中保持修订和可见 A 的状态相同，仅将同一作用域内 `audience=hidden` 的 Z 从 `open` 换成 `recovered`。用仅允许 `audience=local` 的令牌查询 `km.collab.LocalProgress`，两次的 `data`、`complete` 和 `revision` 均相同，`view_version` 不同。`native/v2/crates/runtime/src/view.rs:77–89` 按可读作用域整根哈希，符合[冻结契约第 940 行](v2_frozen_contracts.md#L940)。这项结果标记为隔离粒度限制，不计入无权作用域的属性测试失败。对标签受限的调用方，不宜直接用该哈希判断其可见内容是否变化。

## 三、契约、覆盖和性能边界

| 工作包 | 核验结果和边界 |
|---|---|
| WP-00 | 5 条导入约束通过。共享 `release_digest` 位于 `meanwhile/contracts/packaging.py:45`。旧入口已从 Git 跟踪树移除，按切换后的命令验收。导入约束通过仅证明已声明规则成立。 |
| WP-01、02、03 | 模型、AST、编译器的正常与负面测试通过。冻结契约第 135 行对字符串新类型使用内部标签，实际 `model/src/lib.rs:31–36` 增加 `content = "id"`。当前格式可以表达字符串载荷，建议同步书面契约和跨语言样例。计划与冻结契约在 `Ephemeral.id` 上有分歧，代码遵循冻结版 `EntityId`。 |
| WP-04、06 | VM、精确数值、预算、抽签及五算子测试通过。按冻结的 `GraphView::edges` 评估，不将任务卡中分写的入边、出边方法计为缺漏。 |
| WP-05、07、08、09 | 三后端契约、故障注入、双域场景及授权属性测试通过。额外复现见问题 1 至 3。局部读取性能的覆盖范围见下表。 |
| WP-10 | 当前环境已安装扩展。源码有 6 个 `#[pyfunction]`，计算经 `py.detach`，未发现 `py.import`。使用该扩展完成三后端额外验证。未在全新环境重装扩展。 |
| WP-11、12 | Rust 蓝图场景和换包测试通过。正式宿主接线及 R7 完整性见问题 4、8。历史空间规则要求解锁下一回合才能开门，`packs/rpg/spatial/vectors.yaml:22–24` 允许同批解锁开门。应明确此行为是否有意调整，详见[旧规则](../history/engine/SPATIAL_ACTIONS.md#L25)。 |
| WP-13、14 | CLI 主文件 147 行。真实服务、并发实例、路由审计、Registry 和工坊测试通过。写入与续算缺口见问题 4 至 7。 |
| WP-15、16 | OpenAPI、协议生成与鲜度校验通过，Go 使用生成路径。38 个 HTTP 操作中，排除 SSE 后有 24 个成功 JSON 响应的 schema 为 `{}`。`web/src/resources.ts:4–55` 手工解析工作区、资源库等字段。此类字段变化未必引起 `codegen --check` 失败。建议为这些路由补充返回 DTO。五个指定组件均小于 350 行。 |

**实际运行的门禁。** Linux，Rust 工作区 249 项，RPG 默认 15 项、关闭默认特性 12 项，KM 22 项。Python 启用 Registry 浏览器测试后 512 项、419 个子测试通过。Go 全包、`lint-imports`、`tools/codegen.py --check`、工坊冒烟、Web 构建、14 项单测及真实服务 5 项 Playwright 测试通过。首次运行发现 Python 缺 Playwright、浏览器默认路径与本机缓存不同。将 Playwright 1.66.0 安装到临时目录并指定本机 Chromium 后重跑通过。未验证 Windows、macOS、PostgreSQL 或在线付费模型。

**Golden 证据。** 用 Git 对照 `c4b73f9` 和 `c68f2c3`，原 `story_server/evaluation/` 下的 16 份金标、签核、量表及场景资料迁移后内容一致。当前测试覆盖离线评测和合成故事，没有逐项证明旧引擎退役用例全部行为等价。

### 同机磁盘复测

依照[存储基准说明](../../native/v2/crates/store/examples/README.md)，在同一 ext4 文件系统上分别运行旧版和 v2，各 3 轮、每组重开后随机读 1,000 次。表内为三轮中位数，先列旧版，再列 v2。旧脚本和引擎源码取自 `ddba898`，既有旧扩展的 SHA-256 与基准说明一致，未独立核定其构建提交。旧版包含 Python 调用成本，v2 直接计 Rust 存储调用。

| 负载 | 后端 | 进程写入字节 | 历史点读 P50（µs） | 重开（ms） |
|---|---|---:|---:|---:|
| turn | SQLite | 253435904 → 156229632 | 29.51 → 26.72 | 0.20 → 4.21 |
| turn | BlobDB | 20168704 → 18735104 | 27.64 → 8.20 | 4.32 → 7.97 |
| large | SQLite | 167751680 → 131227648 | 367.01 → 150.69 | 0.20 → 1.81 |
| large | BlobDB | 84414464 → 71671808 | 389.98 → 113.57 | 4.25 → 7.41 |

四组写入量与历史点读中位数都下降，四组重开都变慢。该基准读取节点。静态检查发现 `native/v2/crates/store/src/backends/snapshot.rs:41–57,87–107` 的邻接、索引、收件箱读取会调用 `scope()`。`store/src/graph.rs:111–118,586–597` 和 `store/src/backends/mod.rs:99–120` 在冷缓存下递归解析整个作用域。尚未测量该路径的读放大倍数，建议补充固定命中一条记录、逐步放大无关数据量的冷读基准，记录实际读取块数。

## 四、建议的复验顺序

1. 先把问题 1 至 3 固化为三后端回归，保护未编辑数据并确保预演、提交及索引结果一致。
2. 用真实临时服务回归跨分支删除、配额边界、创世预演及协作续算。校验失败时同时检查工作区版本、回执与 SSE。
3. 阻止旧通过记录覆盖更新失败证据。从空目录使用正式宿主完成双域初始化、系统同步和错页处理，再对照旧场景确认保留或变更的行为。补齐管理响应契约及冷缓存读取证据后重新评估全量签收。
