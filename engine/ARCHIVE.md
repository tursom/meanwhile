# SQLite 与 BlobDB 存档冷归档

在工作区根目录执行。命令只接收档名，不带路径或后缀。

```sh
python3 engine/story.py list
python3 engine/story.py archive 雾松
python3 engine/story.py archive --inactive
python3 engine/story.py show 雾松 --json
python3 engine/story.py restore 雾松
```

- `archive 名` 把 `saves/名.sqlite` 压为 `saves/名.sqlite.zst`。可点名当前档；不更改 `CURRENT`。整库归档保留全部节点、CAS 对象、摘要、分支、标签、当前分支、存档身份、修订号和请求回执，区别于只导出一条路线的 `copy`。
- BlobDB 热档为 `saves/名.blobdb/`，归档后为 `saves/名.blobdb.zst`。归档先将逻辑记录分批复制到 SQLite 映像，核对内容块、引用、时间线及全库摘要。冷读使用验证后的临时 SQLite，恢复和首次写入在私有目录重建 BlobDB。需要为映像和重建库预留空间。删除或归档会释放服务保留的空闲句柄，活跃请求持有独占目录时不能退役。具体见[运行配置](../native/LSM.md)和[停服备份恢复](../native/BLOB_MIGRATION.md)。
- [开档锁定的资源](TIMELINE.md#开档锁定的资源)及运行状态随库保存。`restore` 不会用当前清单重新装配故事、地图或世界书，也不恢复工作区的 `content/<package>/package.yaml` 源文件。
- `archive --inactive` 跳过 `CURRENT` 指向的档和已归档的档。**没有 CURRENT 时，所有热档都符合条件**；记录格式错误或为链接时拒绝执行。逐档发布，遇错停止，已完成的档不回滚。不要用修改时间推断当前档。
- `restore 名` 只解档，不切档。对热档执行 `restore`、对冷档点名执行 `archive` 都会报错。归档、解档不会推进剧情或改变版本号。
- `list` 用 `[已归档]` 标记冷档。`show`、`history`、`context` 等只读命令，以及 `copy`、`visit` 的来源，按需解到 `saves/` 内的临时目录，只读打开，用完清理。`switch` 或写入冷档时在临时库操作，成功关闭后才发布热档；版本冲突、事务失败不消耗原归档。
- 管理端列表和详情返回 `archived` 布尔值，列表中的异常档返回 `error`。切换、复制和写入遵循相同规则。删除移除对应文件或目录，删除当前档也清除 `CURRENT`。**删除不可撤销**。归档和显式解档可使用 CLI 或已启用的维护接口。

## 安全与限制

- 需要带 `compression.zstd` 和 `sqlite3` 的 Python 3.14、配套的 `meanwhile_native` 扩展，以及支持硬链接的本地文件系统。CLI 和管理端串行持有相同的目录锁：POSIX 使用 `flock`；Windows 建议使用本地 NTFS，按目录身份锁定系统互斥量，拒绝目录联接、重解析点、设备名和大小写别名。只在可信、可写的 `saves/` 使用，不要同时用外部程序操作文件或保持连接，也不要让 WSL 与 Windows 原生进程同时访问同一存档。所有写入端升级后再归档。
- Windows 下先检查 SQLite 独占事务，再在目录锁内切换为禁止并发读写、允许移除的文件句柄并复核文件身份。发布前同步暂存文件；Windows 不支持 POSIX 目录 `fsync`，不能保证断电后目录项持久化。备份和存档目录的隐私依赖 Windows ACL，不能依赖 Unix 权限位。
- 只接受 [Rust 原生存档](../native/README.md)。SQLite 映像要求 `application_id=0x4d574c44`、`user_version=1` 和 `records` 表。旧版 SQL 时间线须先迁移。已有同名档即使为空也不会覆盖。
- 单库原始大小上限 8 GiB。只接受带原始大小和校验和的单帧 Zstd，不接受拼接、截断或尾随数据。归档和解档都会回读比对 SHA-256，检查 SQLite 完整性，并通过原生接口核对目录、节点父链、分支头与标签；不逐节点重放或校验所有内容块。不是加密、签名或备份，重要存档仍需独立备份。
- 归档时除压缩文件外，还需为回读校验预留一份原库大小的临时空间。读取冷档也要完整解压并校验；列出多个冷档会逐一解压、占用目录锁。进程被强杀可能残留含明文的临时目录。
- 拒绝存档链接（含悬空链接和多重硬链接）、特殊文件、同名多格式以及 `.sqlite-journal`、`.sqlite-wal`、`.sqlite-shm` 旁文件。归档和删除 SQLite 热档还要求能取得 SQLite 独占事务。遇到旁文件请保留整组文件，关闭其他连接并由维护者核实日志恢复情况，**不要直接删除日志**。
- BlobDB 目录发布使用同一文件系统的不覆盖重命名。Linux 需要 `renameat2`，macOS 需要 `renamex_np`，Windows 使用系统重命名。以下硬链接规则适用于单文件目标。
- 新建、复制和格式转换在同一文件系统临时写入，目标以不覆盖的硬链接原子发布。目标同步后才移除源。**两个文件名的变化不是单个事务**，`CURRENT` 也单独更新。发布前失败保留源；中断或同步失败时先核实文件现状，不要盲目重试。若两种格式并存，先备份两份及相关日志，在隔离目录分别核对解压内容、节点和分支；确认所需版本后将另一份移出 `saves/`，再用 `list` 和 `show 名 --json` 核对。程序不会自动择一覆盖。

## 临时档测试

```sh
engine/.venv/bin/python -B -m unittest discover -s engine -p test_archive.py -v
```
