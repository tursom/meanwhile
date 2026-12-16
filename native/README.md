# Meanwhile Native

Rust 工作区提供寄存器 VM、有界图查询、二进制块、内存与 SQLite 世界存储，以及本机 Python 绑定。入口是 [lib.rs](src/lib.rs)。设计背景见[世界内核](../engine/NATIVE_ENGINE.md)和[存档布局](../engine/SAVE_STORAGE.md)。

**当前范围**：CLI、常驻服务和管理台共用 [NativeDB](../engine/native_db.py) 与 [Story](../engine/native_story.py)。世界操作不再经 Python SQL 时间线或 CAS。旧格式必须[停机离线迁移](../engine/TIMELINE.md#离线迁移)，不得混用发行物和存档。

**存储后端** 标准兼容包使用 SQLite。编入 `python,lsm` 后服务、管理台与业务 CLI 的新档默认使用集成 BlobDB，仍可选择 SQLite。低层 `Story` 和 `world-store` 另支持 RocksDB、Fjall 及 Fjall 键值分离。见[构建和运行配置](LSM.md)与[迁移、备份和恢复](BLOB_MIGRATION.md)。

## 构建与验证

从仓库根目录执行。Rust stable、Cargo 和 C 编译工具用于构建（SQLite 随库编译），Python 宿主使用 3.14。使用预编译 wheel 的环境无须 Rust。每个使用引擎的虚拟环境均须安装扩展；改动 Rust 后重新构建安装。

```sh
cargo test --manifest-path native/Cargo.toml --locked --workspace
cargo test --manifest-path native/Cargo.toml --locked --no-default-features -p meanwhile-native
cargo build --manifest-path native/Cargo.toml --release --locked --features python
engine/.venv/bin/python -m pip install ./native -r engine/requirements-test.txt
admin/.venv/bin/python -m pip install ./native -r admin/requirements.txt
PYTHONPATH=engine engine/.venv/bin/python -B -m unittest discover -s native/tests -p 'test_*.py'
engine/.venv/bin/python -B -m unittest discover -s engine
```

`--no-default-features` 单独测试无 SQLite、无 Python 的内存后端。Rust 核心与 Python 绑定分别构建；跨平台安装可使用 `python -m pip wheel ./native --no-deps`，再在目标环境安装对应平台的 wheel。

## 用普通故事试跑

以下 Linux 示例只在临时目录建档。`new` 拒绝覆盖文件，`info` 给出分支的 `head` 和 `revision`。预演不产生回执或写锁。正式提交必须携带所读版本和本档唯一请求 ID。重复同一请求只重放原结果；同 ID 不同内容会报冲突。

```sh
DB="$(mktemp -d)/demo.mw"
PY=engine/.venv/bin/python
"$PY" -B engine/native_story.py "$DB" new --story old-town
TURN='{"input":"观察","narration":"街灯亮了。","minutes":1}'
printf '%s\n' "$TURN" | "$PY" -B engine/native_story.py "$DB" preview --head 0 --revision 0 --request-id demo-1
printf '%s\n' "$TURN" | "$PY" -B engine/native_story.py "$DB" commit --head 0 --revision 0 --request-id demo-1
"$PY" -B engine/native_story.py "$DB" info
```

## 世界运行时

`Story` 是受信本机工具。`read`、`memories` 和私有状态接口是管理视图，不执行网络用户鉴权。命令行只暴露上面的四个操作；其余接口通过 Python 调用。`fork` 指向一个不可变历史节点，`undo` 回退当前分支并增加修订号。

1. [WorldStore::begin](src/world.rs) 校验存档、分支和请求，先查幂等回执，再固定预期头、修订、基线节点和下一个节点编号。`Candidate` 只使用一次；读取结束就释放事务，模型调用期间不持有数据库锁。
2. 宿主按固定基线解析草稿，执行规则并暂存投影。普通回合、独立演化和零分钟管理操作共用一次发布。模拟中断以实际结束时间计时；未发生的后续变化不落库。导演探测和待审核的构建只返回任务，没有可发布的世界。
3. [settle](src/settlement.rs) 检查世界身份、代次、计数、实际分钟和程序绑定；[journal](src/journal.rs) 按主体与代次记录个人经历、按动作顺序记录发言，维护事件和到期索引。删除公共事件不删除角色先前获得的经历。
4. Rust 计算世界与私有记录的差异，在同一事务内复查基线、发布节点、分支和回执。预演丢弃工作集。其他分支消耗预留的节点编号也会产生冲突，需重读再预演。带故事清单的世界禁止直接使用底层 `commit` 或 `preview` 更新。

| 能力 | 实现与入口 |
|---|---|
| 时钟与规则 | [time](src/time.rs) 推进和定时器、[resources](src/resources.rs) 资源阈值和预算、[actions](src/actions.rs) 写冲突、[life](src/life.rs) 过期与回收 |
| 图演化 | [evolution](src/evolution.rs) 查询、累积余量、写入归并和中断；[jobs](src/jobs.rs) 活动、竞争和确定性抽取 |
| 观察者 | [cognition](src/cognition.rs) 经历编码、记忆投影、注意力与资源竞争。`Story.memories(node, who)` 读取指定主体经历 |
| 场外模拟 | [native_simulation](../engine/native_simulation.py) 在私有覆盖层处理因果、任务、导演和构建审查。用 `play({'input': text, 'minutes': n}, preview=True, ...)` 获取导演任务；在同一版本的完整草稿中提交 `simulation.director_replies` |
| 绑定回合 | [native_scopes](../engine/native_scopes.py) 提供 `Story(path, binding=Binding(...))`。绑定由部署方装配，玩家只能传意图。执行、发布、重放都要验证授权，撤权与发布应共用部署锁。重放检查原结果节点，不重跑模型 |
| 管理 | [native_management](../engine/native_management.py) 提供 `control`、`visit`、`depart`、`author_preview`、`author_apply`、`author_history`。仅限未绑定世界。创世摘要绑定目标、版本和实际变更，宿主仍须先取得玩家明确确认 |

**边界**：[回合主计划](src/turn.rs)、[动作重写](src/rewrite.rs)、[十进制公式](src/formula.rs)、[图结构与路径](src/world_graph.rs)、[场外模拟](src/simulation.rs) 由 Rust 执行。PyO3 适配器仍使用 Python 宿主的模型、资源绑定、领域回调、作用域程序、授权与 AI 编排、叙事和展示。`Story` 仍传输完整公开状态；显式试用 `/4` 新档的普通回合可由 Native 选择[局部私有工作集](../engine/LONG_HORIZON.md#6-l5普通回合的增量发布)。不要把 `Candidate.inputs()`、`private_batch` 或 `Outcome` 暴露给客户端。

## Rust 存储与计算

- `WorldStore::execute` 提供 `start`、`info`、`read`、`batch`、`preview`、`commit`、`receipt`、`find_receipt`、`fork`、`tag`、`checkout`、`undo`。`Engine::memory()` 与 `Engine::sqlite(path, create)` 运行相同契约测试。`Engine::request` 接受同形的 JSON 值。`world-store create NEW_DB` 或 `world-store run DB` 从标准输入读一条底层命令。
- 低层命令及 `meanwhile_native.World` 只能由可信宿主构造。`set`、`delete`、`set_private`、`delete_private`、`calculate`、`query` 不是玩家动作，不能从客户端、资源包或模型直接透传。宿主负责权限、资源绑定和可见性。一次批次从同一前态读取，写入路径为对象键数组，拒绝重叠写和不完整查询结果。示例见[契约测试](tests/world.rs)。
- [VM](vm/README.md) 与 [Petgraph](compute/README.md) 可独立调用。计算计划只缓存指令，不缓存输入或授权。图查询接收已授权完整邻域，支持邻接、聚合、有界传播和私有续算。
- SQLite `application_id=0x4d574c44`、`user_version=1`，独立数据库按存档隔离。`records` 的键前缀 `C/F/T/N/B/R` 分别为核心目录、分支、标签、历史节点、不可变内容块和回执。使用 `catalog` 点查单条分支，`info` 枚举全部引用。旧档升级与回退限制见[分支与标签](../engine/TIMELINE.md#分支与标签)。对象键超过 64 个时按键哈希分片，更新合并同页写入，引用未改子树。数组作为整体值处理。`MWBL` 自描述类型块带 SHA-256 和 CRC32，载荷达到 512 字节且有收益时使用 zlib。单块未压缩上限 16 MiB。
- SQLite 读事务上叠加内存工作集进行预演；正式提交使用 `BEGIN IMMEDIATE`。回执将 `text` 无损拆为前缀、原 `rendered` 引用和后缀，无法拆分时保存原字段；不调用渲染器重建。撤销不删除历史和回执。

## 离线迁移验证

导出器只用于冻结的旧版本和**隔离副本**，要求现行 v14/12 独立热库，不接受在线库、带旁文件的库或冷归档。JSONL 明文包含私有内容和完整历史，准备受限的临时目录和足够空间。导出端与导入端都不覆盖目标。导入逐行检查父链、分支、回执引用和尾部 SHA-256；校验和不能证明来源可信。导入失败会回滚记录，但可能留下空的已初始化文件，重新执行需使用新路径。

```sh
"$OLD/engine/.venv/bin/python" -B "$OLD/tools/export_native.py" /isolated/copy.sqlite /isolated/transfer.jsonl
"$NEW/native/target/release/world-store" import /isolated/demo.mw /isolated/transfer.jsonl
```

迁移保留逻辑数据，不签发授权或装配旧程序。是否允许继续执行取决于宿主能力。以下脚本不需要玩家档，在临时目录生成 100 回合并逐条核对历史、私有记录、摘要和回执。默认加载 Linux release `.so`，其他平台用 `--lib` 指定已构建扩展。

```sh
"$OLD/engine/.venv/bin/python" -B "$OLD/tools/check_native_transfer.py" --lib "$NEW/native/target/release/libmeanwhile_native.so"
"$OLD/engine/.venv/bin/python" -B "$OLD/tools/check_native_transfer.py" --diverse --lib "$NEW/native/target/release/libmeanwhile_native.so"
```

一次本机对照（1,000 件远处物品、1,000 条历史事件、100 回合、每轮 600 字并改变姿态）如下。数值为关闭连接后的整个 SQLite 文件大小，包含起点、101 个节点和 100 份回执。`--diverse` 使用固定种子伪随机汉字，不代表真实叙事分布。不是吞吐量测试。

| 正文样本 | 原库 | 新库 | 减少 |
|---|---:|---:|---:|
| 重复短句 | 3,579,904 B | 2,228,224 B | 37.8% |
| 低重复度 | 3,579,904 B | 2,617,344 B | 26.9% |
