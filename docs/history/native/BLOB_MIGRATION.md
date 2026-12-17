# 停服迁移、备份与恢复单个 WorldStore

`tools/convert_world_store.py` 从明确的源路径复制整个原生存档，向一个全新的路径发布。源档保留，`CURRENT` 保持原样。源和目标可以同格式，也可以在下列四种格式之间任意转换。

| 路径 | 磁盘内容 | 恢复为热档时的后端 |
| --- | --- | --- |
| `NAME.sqlite` | 独立的 Native SQLite 文件 | SQLite |
| `NAME.blobdb` | 已关闭的 BlobDB 目录，含 `WORLDSTORE` 和完整的 `data/` | BlobDB |
| `NAME.sqlite.zst` | 单帧 Zstd 压缩的 SQLite 映像 | SQLite |
| `NAME.blobdb.zst` | 同一格式的压缩 SQLite 映像 | BlobDB |

两种冷档都沿用[引擎归档格式](../engine/ARCHIVE.md)，解压后的 SQLite 映像上限为 8 GiB。`.blobdb.zst` 也按 SQLite 映像校验，恢复到 `.blobdb` 时才重建目录。不要把 RocksDB 文件打包后改名。旧版 SQL 时间线需要先按[历史格式迁移说明](../engine/TIMELINE.md#离线迁移)升级。

## 操作前

1. 停止服务、CLI、后台任务和外部数据库连接。核对部署根目录、用户 ID、存档名和权限。用有权维护这两个路径的本机账号执行。命令只接受可信的本地路径，不读取当前档、不登录服务，也不替管理端执行账号授权或配额检查。
2. 准备 Python 3.14、引擎依赖、配套的 `engine/archive.py` 和带 `copy_store`、`store_digest` 的 `meanwhile_native`。读写 BlobDB 热档要有 `python,lsm` 功能，参见[构建说明](LSM.md#使用)。先在隔离环境验证整套发行物。切换前另行备份部署配置、账号及归属信息、资源、绑定、完整存档目录和 `CURRENT`。
3. 预先创建私有目标父目录，Unix 建议 `0700`，Windows 核对 ACL。准备足够空间容纳源物理副本、目标库、压缩文件及解压回读所需的临时 SQLite 映像。工作目录位于目标父目录。源和目标父目录可以位于不同本地文件系统。
4. 两端均按同一目录内同一 `NAME` 检查四种后缀。只要目标名字已占用就拒绝，即使该档为空或后缀不同。**同名迁移必须使用另一个目录**。若路径将交给服务使用，档名遵守引擎的 1 至 48 字限制，仅用文字、数字、下划线、短横线和内部空格。

## 命令

从仓库根目录执行。下面的绝对路径均为示例，`old`、`backup`、`next`、`check` 指向已建好的不同目录。每次只处理一个档，成功后标准输出只有一行稳定的逻辑摘要。请把摘要与账号、档名、时间和发行版本一起记录在独立可信的位置。

```sh
umask 077
py=engine/.venv/bin/python
tool=tools/convert_world_store.py
old=/srv/example/old/users/USER_ID/saves
backup=/srv/example/backup
next=/srv/example/next/users/USER_ID/saves
check=/srv/example/check

# 备份 SQLite 热档到计划按 BlobDB 恢复的冷档
digest=$("$py" -B "$tool" "$old/雾松.sqlite" "$backup/雾松.blobdb.zst") || exit 1
printf '%s\n' "$digest"

# 用备份时的摘要核验并恢复到新目录，保留原档和冷备份
"$py" -B "$tool" --expect-digest "$digest" "$backup/雾松.blobdb.zst" "$next/雾松.blobdb" || exit 1

# 独立演练反向转换，核对逻辑内容仍一致
"$py" -B "$tool" --expect-digest "$digest" "$next/雾松.blobdb" "$check/雾松.sqlite" || exit 1
```

直接热迁移可以单独执行下列第一条命令。若已运行上面的恢复示例，`next` 的目标已占用，跳过第一条。在第二条命令中，同类复制使用独立的新名字。

```sh
"$py" -B "$tool" "$old/雾松.sqlite" "$next/雾松.blobdb" || exit 1
"$py" -B "$tool" "$next/雾松.blobdb" "$backup/雾松副本.blobdb" || exit 1
```

`--expect-digest` 可选。恢复时建议传入**备份当时**的摘要，防止恢复错档或接受已改变的备份。比较的是逻辑记录，物理布局、文件哈希和压缩结果可以不同。摘要不能代替签名或加密。备份和工作副本都含私密数据。

## 校验与发布

- 沿两端的父目录查找既有 `.accounts.lock`，独占获取部署锁，发现部署标记却缺锁或处于切换中时中止。再按目录身份排序、去重，持有两端的 `archive.locked` 目录锁。独立备份目录可以没有部署标记和部署锁。BlobDB 热源还须取得 `WORLDSTORE` 共享锁。锁只能协调遵守相同规则的程序，操作期间保持停服，禁止并发改动路径。
- 拒绝路径中的 `..`、符号链接、重解析点、指向其他存档内部的 BlobDB 子路径、存档多重硬链接、特殊文件和 SQLite 的 `-journal`、`-wal`、`-shm` 旁文件。发现旁文件时保留整组文件，先用对应发行物完成日志恢复并核实一致性。
- 在私有临时目录逐文件复制源，回读比对 SHA-256。只让原生层打开工作副本，避免 RocksDB 开库写日志影响源目录。SQLite 要通过容器和完整性检查。两种冷档都通过引擎解压和回读校验。比较源映像的 `store_digest`、`copy_store` 返回值及重开目标后的 `store_digest`，发布前复核源文件身份、大小和时间戳及同名冲突。
- 对文件先同步，再用硬链接独占发布、移除私有临时名并同步父目录。BlobDB 交给 `archive.publish_blob` 同步并执行不覆盖目标的目录重命名。文件系统必须支持相应操作。Windows 的目录同步受系统限制。原子性限于一个目标名，整批切换、`CURRENT` 和部署配置需要单独管理。

## 切换与回退

1. 在独立的新目录准备完整部署。保留用户归属、逻辑档名和 `CURRENT`，核对所有其他存档与辅助文件。每个要转换的名字在目标目录预留为空。命令不切换任何指针，也不删除旧档。
2. 保持停写，在隔离环境只读核对目录清单、当前档、分支头、标签、历史节点、私有记录和回执。在另一份测试副本上演练写入、重开和恢复。任一档验收失败就停止切换。
3. 停服状态下将服务和维护端统一指向验收过的完整 `STORY_DATA_DIR`，同步切换引擎与扩展。`STORY_SAVE_BACKEND=blobdb` 或 `sqlite` 决定新建档的默认后端，已有档按实际后缀识别。单独修改该变量不会搬迁已有档。先限制外部写入，启动后复核账号和档案，再开放写入。保留旧部署和独立备份。
4. 开放写入前可停服切回完整旧部署。开放写入后先停写并保存两边数据，核对新增历史，避免回退丢失进度。

命令非零退出或进程中断时，先核查两端。发布前失败通常只留下源档，发布后父目录同步失败时目标可能已存在。强制中断也可能遗留 `.convert-*` 私有目录或多个指向同一文件的链接。保留现场、限制访问，先隔离核验。不要删除旁文件、覆盖现有档或盲目重试。

## 合成测试

```sh
engine/.venv/bin/python -B -m unittest -v tools.test_convert_world_store tools.test_blob_conversion
```

`test_convert_world_store` 使用替代原生接口注入故障并验证锁、冲突和发布。`test_blob_conversion` 使用带 `python,lsm` 的真实扩展和合成世界，逐项覆盖四种格式的 16 种组合、源物理内容不变、逻辑摘要、分支、回执、CLI 校验和句柄释放。
