# WorldStore 本机 LSM 后端与性能测试

`lsm` 是按需编译的实验功能。一个独占目录对应一个世界。`Engine::lsm`、`native_story.Story` 和离线 `world-store` 可以选后端。既有 SQLite 单文件、常驻服务、管理台、存档发现、冷归档和 HTTP 多命令事务保持原样。请使用受信私有目录，保留原档。LSM 路径不可交给 SQLite 的归档或迁移工具。

| 名称 | 实现 | 大值处理 |
|---|---|---|
| `sqlite` | 现有 SQLite 后端 | 现有行及索引布局 |
| `rocksdb` | rocksdb 0.25.0，RocksDB 11.8.1 | 普通 SST |
| `blobdb` | 同一 RocksDB 的集成 BlobDB | 4 KiB 起分离 |
| `fjall` | fjall 3.1.13，lsm-tree 3.1.10 | 普通 SST |
| `fjall-blob` | 同一 Fjall 的 KV separation | 4 KiB 起分离 |

两种 LSM 都使用 16 MiB 写缓冲目标，关闭额外的数据库压缩。分离阈值作用于引擎编码后的记录，保留 MWBL 的校验、内容寻址与压缩。后台合并、缓存和日志保留沿用各库默认配置。

## 使用

从仓库根目录运行。下面是 Linux 的独立构建示例，需 Rust 1.90+、C++ 工具链、libclang 和已安装引擎依赖的 Python 3.14。首次编译包含 RocksDB C++ 源码。

```sh
export CXX=clang++
cargo test --manifest-path native/Cargo.toml --locked --release --workspace --features lsm
cargo build --manifest-path native/Cargo.toml --locked --release --features python,lsm
work=$(mktemp -d "$PWD/native/target/lsm.XXXXXXXX")
cp native/target/release/libmeanwhile_native.so "$work/meanwhile_native.so"
export PYTHONPATH="$work:$PWD/engine"
py=engine/.venv/bin/python
"$py" -B -m unittest discover -s native/tests -p 'test_*.py'
"$py" -B engine/native_story.py "$work/demo" new --backend blobdb --story old-town
"$py" -B engine/native_story.py "$work/demo" info --backend blobdb
native/target/release/world-store --backend blobdb run "$work/demo" <<<'{"op":"info"}'
```

Python 使用 `Story(path, create=True, backend='fjall')` 新建，关闭后用 `Story(path, backend='fjall')` 重开。Rust 使用 `Engine::lsm(path, create, LsmKind::Fjall)`。`world-store --backend 名称` 支持 `create`、`run`、`import`。新建路径必须不存在。创建失败可能留下目录，检查失败原因后使用新的空路径。重开必须指定相同后端。

## 一致性和限制

- [适配器](src/storage/lsm.rs) 对 `WORLDSTORE` 文件持独占锁，目录标记记录格式版本及后端。引擎持有唯一数据库句柄，不允许另一个实例同时打开。写入者必须遵守这套目录约定。
- 每条命令先在内存中暂存修改，可读到自己的写入。预演或校验失败直接丢弃修改。成功时通过单个 RocksDB `WriteBatch` 加 `sync=true` 或 Fjall `batch` 加 `SyncAll` 持久化。候选发布仍检查基线和回执。存储 I/O 失败后须重开并核对请求结果。
- [契约测试](tests/world.rs) 覆盖分支、撤销、预演、冲突、回执、导入失败回滚、复制、重开和排他打开。[进程退出测试](tests/test_lsm.py) 在成功提交和分叉后直接退出写进程，重新核对分支、个人经历与回执。未模拟断电、写入中途设备故障或文件系统损坏。
- 大型导入会在内存中暂存整批数据。LSM 尚未实现 SQLite 宿主的外层 `stage`、`snapshot`、保存点和独立公开回执事务。接入服务之前需要解决并发句柄、归档、备份和迁移。

## 复测

沿用上方的 `PYTHONPATH` 和 `py`。脚本默认在 `native/target` 下使用新的临时目录。可传 `--root` 指向目标磁盘，避免把临时库放在内存盘上。Linux 进程需要可读取 `/proc/self/io`。

```sh
"$py" -B tools/bench_world_store.py --repeat 2 > "$work/main.jsonl"
"$py" -B tools/bench_world_store.py --backends blobdb fjall sqlite fjall-blob rocksdb > "$work/third.jsonl"
"$py" -B tools/bench_world_store.py --cases large --count 4096 > "$work/long.jsonl"
```

每个样本用独立进程、独立数据库和一个写入者。先开局，计时逐次同步提交。写完显式刷出 LSM 内存表并关库，统计目录磁盘占用。随后重新打开并读取目录，按固定种子随机读取 1,000 个历史值并逐个比对，核对分支位置和最后一份回执。

| 负载 | 每库提交数 | 计时路径 |
|---|---:|---|
| `story` | 100 | `old-town`、种子 19，每回合推进一分钟，改变姿态，600 个伪随机汉字。包含 `Story.play` 的宿主结算、投影、渲染与发布，排除模型和 HTTP |
| `turn` | 2,000 | Native `World.execute` 提交，600 字正文、姿态、私有值和可去重回执 |
| `large` | 1,000 | 同一底层入口，每批一个 64 KiB 伪随机十六进制字符串，另做 4,096 批长跑 |
| `bulk` | 1,024 | 每批 16 组 × 64 个独立 96 字节字符串。每组大于 4 KiB，按当前分块规则产生 1,048,576 个叶块，另有目录、节点及回执 |

吞吐量只用提交调用的总时间，排除输入生成、手动刷表和关库。读取包含 Python 绑定及结果解码。重开计时包括 `info`，保留操作系统页缓存。进程写入量采用 `/proc/self/io` 的 `write_bytes` 从开局后到关库的差值，包含后台工作。该数值受页缓存和日志策略影响，不能直接换算成 SSD 物理写放大。磁盘占用按 `st_blocks` 计算，含仍然保留的日志。峰值 RSS 含 Python 和数据库。没有强制全库合并或等量缓存配额。

## 实测结果

Linux x86-64，i5-12400，12 个逻辑 CPU，64 GiB 内存，本地虚拟块设备，Rust 1.100.1 release。共 82,340 次提交和 65,000 次历史值校验。[65 组原始结果](lsm-results.jsonl)按 `case`、`commits`、`backend` 和 `run` 区分。标准测试分别按正序、逆序和第三种顺序运行，下表对每项指标取三次结果的中位数。4,096 批大值长跑单独执行一次。

### 提交延迟

各单元格为 P50 / P99，单位毫秒。

| 后端 | 完整故事 | 底层普通提交 | 64 KiB × 1,000 | 百万小块，每批 1,024 个 |
|---|---:|---:|---:|---:|
| SQLite | 22.98 / 36.25 | 2.17 / 4.64 | 3.75 / 6.44 | 24.51 / 117.26 |
| RocksDB | 22.34 / 49.84 | 0.63 / 1.33 | 2.50 / 4.15 | 13.03 / 38.84 |
| BlobDB | 21.46 / 34.61 | 0.69 / 1.45 | 2.45 / 3.22 | 11.98 / 34.29 |
| Fjall | 21.13 / 34.35 | 0.65 / 1.42 | 2.40 / 3.30 | 6.34 / 25.65 |
| Fjall 分离 | 21.22 / 34.78 | 0.64 / 1.34 | 2.40 / 3.76 | 6.94 / 143.99 |

完整故事中，最快一组的 P50 比 SQLite 低约 8%。主机有其他活动，各轮尾延迟波动较大，单个故事样本只有 100 轮。比较小幅差异时应参考三轮原始记录。普通提交里，LSM 的中位延迟降至 0.63–0.69 ms。小值通常达不到分离阈值，同一引擎两种模式的计时差异不能直接归因于分离。

### 百万小块

| 后端 | 批/秒 | 历史读取 P50 / P99 µs | 重开 ms | 进程写入 MiB | 落盘 MiB | 峰值 RSS MiB |
|---|---:|---:|---:|---:|---:|---:|
| SQLite | 28.47 | 77.53 / 91.47 | 0.21 | 9,179 | 316.61 | 60.63 |
| RocksDB | 67.64 | 83.00 / 112.09 | 5.63 | 1,086 | 250.67 | 118.81 |
| BlobDB | 78.38 | 84.93 / 138.34 | 5.74 | 1,086 | 250.67 | 119.12 |
| Fjall | 139.82 | 259.44 / 381.71 | 230.31 | 1,100 | 305.78 | 157.88 |
| Fjall 分离 | 72.54 | 243.43 / 286.45 | 207.97 | 1,100 | 305.78 | 164.29 |

Fjall 的批量写入吞吐约为 SQLite 的 4.9 倍，历史读取 P50 约为 3.3 倍。RocksDB 的批量吞吐约为 SQLite 的 2.4 倍，历史读取 P50 增加约 5.5 µs。SQLite 在这组随机哈希索引写入中产生的进程写入量最高，同时重开最快、内存开销最低。

### 大值长跑

| 后端 | 提交 P50 ms | 历史读取 P50 µs | 进程写入 MiB | 落盘 MiB | 峰值 RSS MiB |
|---|---:|---:|---:|---:|---:|
| SQLite | 4.21 | 363 | 557.72 | 161.06 | 60.18 |
| RocksDB | 2.47 | 371 | 516.48 | 156.17 | 117.52 |
| BlobDB | 2.45 | 401 | 336.43 | 156.37 | 86.55 |
| Fjall | 2.42 | 366 | 551.03 | 186.48 | 128.68 |
| Fjall 分离 | 2.40 | 362 | 338.24 | 186.44 | 96.03 |

在本次 4,096 批大值长跑中，分离大值使 RocksDB 和 Fjall 的进程写入量分别降低约 35% 和 39%，两者提交 P50 都只下降约 0.02 ms。短跑时同组进程写入量接近。判断收益需要覆盖足够的后台合并工作。

**建议** 保留 SQLite 作为常规存档默认值。对需要长期持有句柄、高频写入且经常查历史的部署，优先继续验证 RocksDB 和 BlobDB。偏重小块批量写入时可以试用 Fjall，同时评估随机读、重开成本和每个活跃世界的内存占用。
