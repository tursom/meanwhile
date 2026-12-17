# Native 时间线与停机迁移

CLI、常驻服务和管理台通过 `story.database()` 打开同一种存档。`NativeDB` 提供调用方事务，`timeline` 做版本、分支和历史投影，`blocks.View` 提供只读、分观察者的逻辑视图。Rust WorldStore 负责所有写入。仅支持 Native 记录格式，更早的 `nodes.snapshot` 等 SQL 表需离线迁移。

后续设计见[并发事件结算](CONCURRENT_EVENTS.md)与[跨世界信息与实体传递](CROSS_WORLD.md)。两份草案都保留单父节点，目前尚未接入服务。

## 存储契约

- SQLite 的 `application_id=0x4d574c44`、`user_version=1` 与逻辑世界的 `schema_version=14` 是三件事。禁止靠改 PRAGMA 转换存档。
- `records` 存放目录、内容块、历史节点和请求回执。每个节点有世界、私有数据和摘要三个根，节点读取不依赖父链回放。内容块有类型、长度和校验，写时复制共享未变子树。具体格式见 [Native](../native/README.md)。
- 预演在内存覆盖层执行，不发布节点、分支、回执或模型答复。普通回合、独立时钟、管理操作共用历史，只有普通回合增加玩家回合号。
- HTTP 的 `snapshot` / `stage` 在读取开始时固定目录值和 SQLite 已提交记录的最大 `rowid`。节点、内容块、标签和回执只追加。每次覆盖已提交的分支头时，SQLite 使用新 `rowid`，在辅助表 `branch_history` 保留该事务开始前的旧值。老快照只在遇到更新的分支头时回查历史。发布在 `BEGIN IMMEDIATE` 中复核目录和边界，冲突时整个丢弃。辅助表随分支移动增长，不参与逻辑复制。禁止运行中直接改表、删除记录或执行 `VACUUM`。
- [BlobDB 宿主](../native/LSM.md)使用 RocksDB 快照和序列号。在写入许可内核对序列号，将全部变更与回执通过同步 `WriteBatch` 一次发布。SQLite 与 BlobDB 共用逻辑目录、历史节点和块格式。同名转换保留版本令牌的逻辑档名。请使用[离线工具](../native/BLOB_MIGRATION.md)转换整个存档。
- 服务端按存档身份、分支、头和修订校验；CLI 还受本地 checkout 影响。撤销不删除历史或成功回执。重新生成在同一事务内从父节点分支；发布失败连新建分支一起回滚。复制只携带指定节点的祖先、私有记录和偏好，保留原节点编号，重建身份，不转移授权或回执。
- 绑定执行冻结输入后结束读事务，模型调用不持写锁。正式发布前复查存档文件身份、节点、修订和权限。重放绑定回执检查原结果节点的授权。
- `timeline.reader` 当前会解码完整逻辑状态及私有记录。`View.window` 的可见性不等于存储局部性。不要向非受信调用者返回 `World`、`Candidate`、完整私有树或块地址。

## 分支与标签

新布局中 `C` 记录存档身份、活动分支、偏好、全局 `next` 和节点计数。`refs_v1` 包含分支数、标签数和目录修订号。分支键为 `F` 加分支名的 UTF-8 字节，值包含 `head` 与 `revision`。标签键为 `T` 加标签名，值为固定节点 ID。普通提交更新 `C` 和目标 `F`，无需扫描无关引用。同一分支回到原节点也会推进分支修订号。非活动分支移动也会使上一版时间线游标失效。全局节点编号和冲突处理保持原样。

`Story.catalog(branch=None, tag=None)` 读取指定分支及可选标签，未指定分支时选择活动分支，返回的 `branches` 和 `tags` 只含命中的项。`branch_count`、`tag_count` 是整档计数。列出所有引用时使用 `Story.info()`。低层 JSON 命令 `fork`、`tag`、`checkout`、`undo`、`move_head`、`preference` 默认仍返回完整目录，传 `compact=true` 只返回活动分支及计数。

**升级前备份原档并统一升级所有读写端。** 旧 Native 档仍可读取内联 `branches`、`tags`。普通读取和预演保留原布局。第一次成功发布目录时，新版引擎在同一事务内拆出全部引用。此后旧扩展不能读写该档。原始 KV 备份与跨后端复制保留源布局，恢复旧二进制前也应核对档案版本。节点键升级与引用拆分互相独立。

## 节点计数和分页

新建、导入、另存和升级得到的 Native 档在 `C` 目录中保存 `node_count`，节点键为 `N` 加八字节大端无符号 ID。目录与新增节点一起发布。计数包含起点及脱离分支的节点，撤销不减，创建分支不增。复制或导入后 ID 可以跳号。`next` 只决定下一次分配的编号。

- `timeline.node_count(db)` 读取计数。对新布局，只需读取核心目录，成本不随历史节点、分支或标签数量线性增长。
- `timeline.node_page(db, limit=128, cursor=None, ancestor=None, reverse=True, summaries=True)` 返回 `(rows, next_cursor)`。每页 1–256 条。按 ID 倒序，传 `reverse=False` 改为升序。传 `ancestor` 从指定节点沿父链回溯，需倒序。游标限定原目录版本、方向、范围及是否读取摘要，失效后从首页重新查询。游标仅用于读取。
- `timeline.nodes` 与 `timeline.summaries` 保留按 ID 升序迭代的语义，每次只向 Native 请求一页。底层对应 `node_count`、`node_page` 和 `check_timeline`。旧 `nodes` 命令仅接受至多 256 个节点，超限明确报错。归档校验流式检查全部节点，遇到非连续父节点时按 ID 补读，核对根、步数、目录计数及所有分支和标签。
- 故事宿主将节点展示字段和输入、正文各至多 256 字的节选存入摘要块。页面批量读取摘要。旧节点缺少节选时按原字段回读，不修改原记录。管理台接口见[服务文档](../story_server/README.md)。

### 从十进制节点键升级

原 Native 档的目录没有 `node_count`，沿用十进制节点键。当前版本可以继续读写，计数会扫描节点区间，稀疏历史的分页也可能需要扫描。常规读取不会转换布局。两种布局使用同一个 SQLite 容器版本，旧扩展无法打开带新目录字段的档。更新所有使用者的 Native 扩展后再使用新档。

如需升级已有 Native 档，停止写入并准备一致的热档副本，冷档先在副本上恢复。在仓库根目录对副本执行以下命令。第二个路径必须不存在。

```sh
umask 077
cargo build --release --locked --manifest-path native/Cargo.toml
native/target/release/world-store upgrade-nodes "$WORK/old.sqlite" "$WORK/upgraded.sqlite"
printf '%s\n' '{"op":"check_timeline"}' | native/target/release/world-store run "$WORK/upgraded.sqlite"
```

命令以只读方式打开 SQLite 源文件，保留存档身份、分支修订、标签、全部节点、内容块和回执。只转换节点键及目录，校验源和目标时间线，不核验所有世界块。失败时隔离目标并重新选用新路径。另行核对历史快照和回执后再切换，同一身份不能并行续玩。实验 LSM 后端可在隔离目录上使用 `--backend 名称 upgrade-nodes 旧目录 新目录`，源目录需要独占打开，目标写集暂存在内存中。

### 规模验证

Linux 下使用安装好新扩展的引擎环境执行 `engine/.venv/bin/python -B tools/bench_timeline.py --sizes 1000 10000 100000 1000000`。生成独立 SQLite 临时档，按节点数启动新读进程。计数取 101 次中位数，首页取 21 次中位数。完整遍历与校验各一次。峰值增量涵盖这四项操作，使用 Linux 读取进程自身的 `VmHWM` 减去打开目录后的常驻内存。摘要仅含步数，时间不含 HTTP、管理台和完整故事渲染。

| 历史节点 | 计数 µs | 首屏 128 条 ms | 全量分页遍历 ms | 父链校验 ms | 峰值增量 KiB |
|---:|---:|---:|---:|---:|---:|
| 1,000 | 5.26 | 0.35 | 1.97 | 1.02 | 596 |
| 10,000 | 5.21 | 0.38 | 16.24 | 16.67 | 1,340 |
| 100,000 | 5.74 | 0.39 | 148.73 | 110.96 | 1,336 |
| 1,000,000 | 5.49 | 0.42 | 1,560.47 | 1,185.44 | 1,336 |

## 离线迁移

1. 准备旧发行物、旧 Python 环境和新发行物的独立环境。停止所有 CLI、Web、后台写入和维护任务。备份整个存档目录、CURRENT、服务端配置、绑定及归属数据，并核对可恢复性。离线阶段不要让新旧进程同时访问存档。
2. 在受限目录复制每个旧库。冷档先用旧发行物在副本上解档；有 WAL 或旁文件的库先用旧发行物完成一致性备份。导出要求独立 v14/12 热库，更早的版本应先使用相应历史发行物完成升级。
3. 将 `tools/export_native.py` 放到**冻结的旧仓库**的 `tools/` 下，使用旧版引擎执行导出。可一并放入 `frozen_export_tests.py` 和 `check_native_transfer.py` 运行合成测试。导出器不能在新引擎上读取旧库。JSONL 包含私密数据和逐节点的完整世界，必须限制访问并预留磁盘。

```sh
umask 077
"$OLD/engine/.venv/bin/python" -B "$OLD/tools/export_native.py" "$WORK/slot.sqlite" "$WORK/slot.jsonl"
"$NEW/native/target/release/world-store" import "$STAGE/slot.sqlite" "$WORK/slot.jsonl"
```

4. 每个目标必须是新路径，失败后隔离失败产物，不覆盖旧档。核对原始身份、分支和修订、活动引用、标签、历史及脱离分支节点、私有经历和待办、偏好、已提交请求的原始回执。确认新库可重开并在另一个测试副本上预演与续玩。程序清单及锁定制品必须经部署方验证和授权，不能以未绑定回合代替。任何失败都中止整批切换。
5. 按清单恢复原来的冷热状态，核对 CURRENT 和所有文件名。停机状态下用已验收的整套目录、服务程序及扩展一起切换，保留只读备份。重新发起 context、预演和创世确认；不要延用旧版版本号、游标和审批摘要。全量只读验收通过才放开写入。
6. 开放写入前若验收失败，回退完整旧发行物、虚拟环境、存档目录和服务配置。开放写入后不能直接覆盖新进度；先停写并保存两套数据，再单独处理新增历史。

## 验收

用 `engine/.venv/bin/python -B -m unittest discover -s engine` 验证运行时，用 `PYTHONPATH=engine engine/.venv/bin/python -B -m unittest discover -s native/tests` 验证宿主。`tools/check_native_transfer.py` 只用于旧发行物中的临时合成档，不代替实际逐档验收。
