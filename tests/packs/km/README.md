# WP-12 · S5 换包验收

在仓库根目录执行。独立 crate 的锁文件随测试保留，构建产物可复用 v2 的 target。

```sh
export CARGO_TARGET_DIR="$PWD/native/v2/target"
cargo test --locked --manifest-path tests/packs/km/Cargo.toml
cargo fmt --manifest-path tests/packs/km/Cargo.toml --check
cargo clippy --locked --manifest-path tests/packs/km/Cargo.toml --tests --no-deps -- -D warnings
```

`tests/s5.rs` 只包含 `std.time_wall` 和五个 KM 包的 YAML。`BlueprintDoc::from_yaml` 和 `PlanCache` 加载真实蓝图，`RuntimeEngine` 在 `MemoryBackend` 上执行事务、查询及续算。另测 Git 单包、`std.time_wall + km.api + km.collab` 三包。新增的 API 和协作读操作使用 `views`，与原有 5 个 `queries` 共用 `RuntimeEngine::query`，保留原三包的编译器测试。

| 文件（`tests/scenarios/`） | 验收场景 | 核对内容 |
| --- | --- | --- |
| `team.rs` | 团队 S-01～09 | 评审、开工提示、不适用、双时间、条款和用例屏障、回执、检索降级、授权计数 |
| `structure.rs` | P-01～04、06、07、14，API S-44、46 | 浅历史补齐、合并父序、字段沿革纠正、源码和收发证据、灰度、回滚、静态查询读取边界 |
| `trace.rs` | P-00、06、10、13，API S-45、46 | R7 两段续查、撤权、只读与预算、响应采用关系、实例与开关 |
| `checks.rs` | P-08、11～13，API S-47 | 应检分母、独立真值、不可比、重复失败、覆盖滞后、明细过期、双字段和延期 |
| `risk.rs` | P-00、05、07、09、15，API S-10、55～57 | 授权路径与分页、复验条件、局部恢复、全局归约、旧轮次与外部同步、交付重验 |

## 事实接入与调用约定

* `patch` 向已有实体挂载或更新组件。Rust 夹具通过 `WorldStore::commit` 预置事实。正式接入用[受信同步](../../../meanwhile/server/README.md#同步新增的调用点与检查记录)，可在同批用 `km.api.RegisterReader` 创建调用点和读取边，用 `km.check.CreateRecord` 为后续检查创建节点。按来源、事件 ID、修订分配唯一记录。重复提交沿用原批次（包括 `expected_rev`）和 `request_id`。同 ID 改内容会冲突。宿主核验来源、角色及操作人的真实身份。
* `km.git` 可单独装配。宿主按仓库、算法、完整 OID 去重并核实 Git 对象，按子提交和位置唯一分配 `ParentSlot`。`Commit.parents` 保留原有序 OID，已解析父边由 `ResolveParent` 入索引。`History` 含起点，`Boundary` 对照已解析数。测试使用构造的 Git 对象和部署事实，未接入真实仓库或 CI。
* 同一授权域中，`FieldRevision → Input → Evolution → Output → FieldRevision` 保存每次对应，`BelongsTo` 指向经核实的逻辑身份。`BindingCheck` 只检查直接绑定，`MappedBindingCheck` 要求查询时点有已确认的单位变更或改名路径。一次查询展开一代，多代以同一快照继续并去重。替代、拆分只扩展影响。空结果不能证明兼容。
* `Terms` 读取给定范围内已批准的条款。时间区间左闭右开，观察时间含端点。`Countdown` 和 `Remind` 使用排期时区内的整数日序号，由宿主转换。提醒 ID 按计划修订、范围、责任方和节点去重。`AssessRemoval` 按指定时点和支持清单生成建议，支持范围改变后使用新评估。审批、实际退出、旧流量终止由独立来源取证。
* `Require` 在结果之前登记义务。每个 `Covers` 关联一个唯一应检项，覆盖摘要按获准候选、范围和修订隔离。`Compare`、`Verify` 用于需要保留的比较或复验凭据。一般请求、重跑日志留在外部。`Correlation` 由受信适配器按同一交换的装载、采用、部署和开关证据构建。`Result` 只保留复验所需的稳定引用与脱敏值。
* 每个 `Impact` 表示一个复验范围。`Verify` 追加 `Result` 时，同事务按当前 `episode` 和观测时间维护 `LatestVerification`。迟到的较早记录只补历史。同一最新时刻出现不同记录时，须等待更晚的复验。`Recover` 只接受本轮唯一最新的通过记录，仍需满足原有恢复条件。已恢复范围收到与恢复同刻的新记录或更晚的失败时，`Verify` 拒绝整批写入。确认复发后先用 `Escalate` 重开，再登记失败。重复投递沿用原批次。
* `RegisterImpact` 登记初始联调范围。每个 `RiskItem` 在完整责任授权下按 `Affects` 边连接每个唯一 `Impact`。`Escalate`、`Recover`、`AcceptRisk` 与汇总同事务。`ArchiveLate` 只归档已判定不推翻当前结论的旧证据。不能确定先后或有反证时需重新核实。`NextCaller` 按调用方翻页，每位调用方用 `CallerIssues` 展开具体问题。`Synced` 按轮次和事项修订核销外部同步。
* 全局事项、摘要及投递队列仅供对应权限的处理方读取。局部查询按 Scope 或 `Audience` 标签隔离节点和边。不可用局部令牌复用全局结果。S-55 比较可见结果、顺序、页标志和同预算下的行为。内核的修订号和 Scope 根哈希不能充当同 Scope 下不同标签的公开分页凭据。宿主应在交付前重验权限，使用 `Notification` 重新查询，遇空或 `NotFound` 停止投递。测试没有向外部系统发消息。
* `Attempts` 等追查通过 `NeedsOverlay` 分两段展开。第一页 `Exchange.more` 为空时无需续页，否则第二段必须是同一证据、同一数据版本的剩余有界切片。超限或缺证返回 `Unavailable`，保留 `complete=false`，不能以第一条尝试推定来源。S-44 用进程内外部日志夹具核对零、1 万、100 万行和离线时的读取请求数，仅验证访问边界。S-08 的词项检索和图核验由运行时执行，向量候选由测试适配器提供。
