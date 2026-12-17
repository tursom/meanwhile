# Meanwhile v2 修复复审

复审版本为 `5200303`，包含 `f1988d3` 的限权写入修复。对照 `c68f2c3` 与[首次审计的九组问题](implementation_audit.md)。本轮只使用临时工作区、合成蓝图和测试数据。行号对应 `5200303`。

**验收意见**　原 P0 已修复。按原报告的复现条件，1、2、3、4、5、6、7、9 均通过，8 仍可复现。扩展到正式同步、普通写入和跨版本重开后，又发现三项 P1。建议暂缓全量签收。原修复记录可以保留，但应限定到已验证的路径。

## 后续修复与复验

下表记录三项 P1 的后续修复。本文其余部分保留 `5200303` 的复审结论。P2 跨授权版本重试和原第 8 项 R7 错页仍需单独处理。

| P1 | 修复及验证 |
|---|---|
| KM 临时证据 | [受信任务](../../meanwhile/server/jobs.py)接收临时批次，核对来源锁、授权范围和预算。[真实服务测试](../../meanwhile/server/tests/test_import.py)覆盖复验关单、较新失败、等长证据篡改、重放和普通凭据拒绝。 |
| 批量写入配额 | [SQLite 提交前检查](../../native/v2/crates/store/src/backends/sqlite.rs)计入主库、WAL 和共享内存文件。[宿主回归](../../meanwhile/server/tests/test_quota.py)覆盖普通提交、续算和受信同步，核对拒绝后的分支头、重开、回执及 SSE。 |
| 旧工作区重开 | [离线检查与副本迁移](index_migration.md)定位三类不兼容声明，按显式方案重建索引并核验历史。保留新建时的严格检查。[跨版本测试](../../tools/test_v2_index_upgrade.py)使用旧版宿主生成的合成样本。 |

## 一、扩展复验发现

### P1 · 受信任务不能提交 KM 复验需要的临时证据

使用临时真实服务，通过 `app.state.jobs.import_workspace` 导入 `km.check` 依赖闭包、构建、复验条件、风险项及 `Affects` 边。通过 `jobs.sync` 同批执行 `km.release.Activate` 和 `km.collab.RegisterImpact`，成功到达修订 2。随后构造一份有效的 `km.check.Correlation`，使用临时节点 `sample` 作为 `km.check.Verify` 的参数。

| 调用 | 结果 |
|---|---|
| 构造 `SyncBatch` 并提供 `overlays` | DTO 拒绝该字段，错误为 `extra_forbidden` |
| 仅传 `commands`，其中保留临时节点引用 | `jobs.sync` 返回 `NOT_FOUND`，仍为修订 2 |
| 对照组使用同一工作区、同一同步主体及完整 `CommandBatch` 进行只读预演 | 带上述 `overlays` 的预演通过，未提交 |

[SyncBatch 与 TrustedJobs.sync](../../meanwhile/server/jobs.py#L24) 只传命令。[Correlation](../../packs/km/check/blueprint.yaml#L90) 是临时组件，[Verify](../../packs/km/check/blueprint.yaml#L258) 要求 `system_sync`。普通 HTTP 调用无法提供该权限。原报告第 4 项要求的 old-town、chime 和 Git 三个场景已经跑通，第 9 项的关单规则也在 Rust 测试中生效，但受信同步流程无法生成它依赖的复验结果。

**复验条件**　允许受信适配器传入经来源、权限和预算核验的临时批次，将证据内容纳入幂等校验。用正式任务入口跑完 `Activate → RegisterImpact → Verify → Recover`，同时覆盖较新失败阻止旧通过关单。保留普通客户端的现有权限边界。

### P1 · 普通批量提交仍能超过宿主配额

[创建时的暂存核算](../../meanwhile/apps/core/local.py#L178) 已覆盖创建、复制和恢复，超额删除也已放行。普通 `/apply` 仍依赖[请求大小估算](../../meanwhile/server/host.py#L60)和[写入前检查](../../meanwhile/apps/core/local.py#L90)。

在独立临时 SQLite 工作区中创建 `std.time_stepped` 时钟和 N 个裸节点，完成初始化后把限额设为当前 `usage()` 加上宿主对该次请求的预留值。以修订 2 单批提交 N 条 `Schedule`，每个节点对应一个不同的到期时间。三组均返回 200，修订推进到 3。表内单位为字节，正差值表示超出限额。

| N | 预留 | 写后实际增长 | 写后超额 | 关闭数据库后超额 | 重开后超额 |
|---:|---:|---:|---:|---:|---:|
| 100 | 92,676 | 78,280 | 未超额 | 未超额 | 未超额 |
| 500 | 201,076 | 304,880 | 103,804 | 28,124 | 60,892 |
| 1,500 | 473,077 | 1,128,880 | 655,803 | 567,179 | 599,947 |

500 和 1,500 两组关闭数据库后仍超额。实际字节数受 SQLite 和平台影响。

**复验条件**　将实际增长限制放在可回滚的写入边界内，或在写前使用可验证的保守上界。覆盖普通提交、续算和后台同步。拒绝时检查修订、回执和 SSE 均未发布，避免在提交后才返回失败。

### P1 · 新编译限制会阻止部分旧版 v2 工作区重开

分别构建 `c68f2c3` 和 `5200303` 原生扩展，并使用各自的 Python 宿主。旧版建立三个合成工作区，关闭后交给新版 `LocalWorkspaces` 读取。

| 锁定文档 | 新版 `describe` |
|---|---|
| 旧版 `std.time_stepped` | 成功，`main=1` |
| 旧版 `km.check` | 成功，`main=1`，仍锁定旧蓝图 |
| 自定义 `lab.idx`，索引目标 `Data`，过滤条件 `not has(node, Off)` | 列表可见，打开时报 `COMPILE_ERROR` |

同一资源库保留 `lab.idx` 时，新增无关的有效包 `lab.ok` 也报相同错误。原因是[新版编译器](../../native/v2/crates/compiler/src/passes/lower.rs#L207)拒绝跨组件过滤，[重开时](../../meanwhile/apps/core/local.py#L129)重新编译锁定文档，[资源库编辑](../../meanwhile/apps/core/library.py#L50)校验全部包。修改资源库不会自动改变已锁定的工作区。此次未发现工作区文件损坏。

**复验条件**　保留新建时的拒绝规则，升级前提供兼容性检查和受控迁移路径，能定位受影响的包及工作区，迁移时重建索引并验证原有历史。升级前还应检查跨类型同名索引和读取引用字段的过滤器，本次跨版本动态验证覆盖了跨组件过滤一种情况。

### P2 · 同步重放受账号授权版本变化影响

同一 `km.git.ImportCommit` 同步任务首次提交到修订 2，原稿立即重试得到 `replayed=true`。撤销同一账号另一个 `collab` 令牌后，再用相同来源锁、事件 ID、分支、预期修订和命令重试，得到 `IDEMPOTENCY_CONFLICT`，修订仍为 2。没有发生重复写入。

[同步任务](../../meanwhile/server/jobs.py#L94)使用稳定事件键，新的 `auth_epoch` 又被纳入[请求摘要](../../native/v2/crates/runtime/src/pipeline/changes.rs#L26)。建议明确跨授权版本的重试语义，提供重新验权后核对原事件是否已提交的途径，避免直接重放旧授权结果。

## 二、原问题逐项复验

| 原编号 | 结论 | 证据和适用范围 |
|---|---|---|
| 1 限权写入丢失引用 | 通过 | 三后端单独验证 `[隐藏, 可见, 隐藏, 可见, 隐藏]`，只把 `n` 从 1 改为 42。全权回读原顺序 5 个引用均在，限权只见 2 个。SQLite、BlobDB 关闭重开后相同。 |
| 2 依赖顺序和预演 | 通过 | 真实 HTTP 中先挂 `ZBase` 再挂 `AChild`，预演和提交均 200。缺失依赖时两者均 422，修订不动。三后端覆盖两种名称排序。 |
| 3 索引 | 新建通过 | 跨组件过滤及同包跨类型重名在编译期拒绝，分析器对写入和查询生效。旧文档兼容性见上文。 |
| 4 正式初始化 | 原场景通过 | [真实服务测试](../../meanwhile/server/tests/test_import.py)覆盖 old-town 绑定、门与听者、chime 桥接和 Git 父边。临时证据同步仍缺失。 |
| 5 跨分支删除 | 通过 | 原 `main=2` 不变，`side` 推进到 4。旧 `delete_token` 得到 `409 VERSION_CONFLICT`，两个分支均保留。浏览器另覆盖新增分支。 |
| 6 配额 | 原场景通过 | 覆盖超额创建、复制、恢复和已确认删除。普通批量写入仍有缺口。 |
| 7 挂起与事件 | 通过 | 创世遇屏障明确以 422 终止，不签发审批或续算句柄。普通错误回复可更正，多轮协作续算保留原 SSE 主题。 |
| 8 R7 错页 | 未修复 | [现有用例](../../tests/packs/km/tests/scenarios/trace.rs#L205)仍把 `R7/p2` 中的 R8 数据判为空集。[rows](../../tests/packs/km/tests/s5.rs#L163)要求 `complete=true`。缺少正确续页的情况仍无法和真实空集区分。 |
| 9 旧通过关单 | 新蓝图规则通过 | [风险回归](../../tests/packs/km/tests/scenarios/risk.rs#L200)覆盖更新失败、同时间并列、同批反证、迟到事件和跨轮次。旧工作区没有自动升级蓝图。 |

## 三、验证范围

Linux 下重建原生扩展，Rust 工作区 278 项，RPG 默认 15 项、关闭默认特性 12 项，KM 26 项。Python 含 Registry 浏览器测试共 523 项和 419 个子测试。Go 全包、5 条导入约束、代码生成鲜度、工坊冒烟、Web 构建及 15 项单测、真实服务 6 项 Playwright 均通过。跨版本构建共用目标目录时出现旧版构建缓存混用，清理相关开发构建缓存后重建新版，又通过 Rust 工作区、RPG、KM 和 13 项宿主专项测试。没有更改业务代码或已有工作区。

按[存储基准说明](../../native/v2/crates/store/examples/README.md)在 ext4 上复测新版各三轮，每轮随机读 1,000 次。四组进程写入字节与首次审计的 v2 数值相同。`turn` 的 SQLite、BlobDB 历史点读 P50 中位数分别为 16.23、7.56 µs，`large` 分别为 127.15、107.25 µs。没有单独测量冷缓存下邻接和索引读取的整域加载成本，[相关代码](../../native/v2/crates/store/src/backends/snapshot.rs#L87)仍在。

38 个 HTTP 操作中仍有 24 个成功 JSON 响应的 schema 为 `{}`。本轮未重跑 Windows、macOS、PostgreSQL、在线模型或全部退役用例的等价性验证。
