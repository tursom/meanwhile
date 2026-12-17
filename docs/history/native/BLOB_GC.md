# 集成 BlobDB 的回收与进程退出恢复

**历史节点仍引用的 `B + digest` 块全部保留。** `src/blocks.rs` 按内容地址写入并校验已有块。更改世界状态通常会新增块，旧节点仍指向旧块。RocksDB 看见的是不同的有效键，无法推断分支、标签或历史可达性。本验证没有删除键、设置 TTL、安装过滤器或清理存档。可回收负载来自单独构造的同键大值覆写。

## 默认值与接入

`Cargo.lock` 锁定 `rocksdb 0.25.0`、`librocksdb-sys 0.19.0+11.8.1`。以下 C++ 路径均相对后者的 `rocksdb/` 源码目录。

- `include/rocksdb/advanced_options.h:1082–1157` 中 `enable_blob_files` 和 `enable_blob_garbage_collection` 各自默认 `false`，目标 blob 文件大小默认 256 MiB。适配器开启分离，`min_blob_size=4096`。`db/blob/blob_file_builder.cc:113` 对小于阈值的值跳过分离。这里比较的是交给 RocksDB 的编码后字节数。
- Rust `src/db_options.rs:3682–3711` 经 C++ `db/c.cc:10283–10306` 映射到三个 GC 选项。**仅开启文件分离时主动搬迁默认关闭。** 合并仍会识别被覆盖的记录。`db/version_builder.cc:1604` 会将无关联 SST 且全部失效的文件排除在新版本之外。混有活记录的文件可长期保留。旧版本、迭代器等可能延迟物理释放。
- `db/compaction/compaction_iterator.cc:1433–1485,2018–2040` 在合并时按文件号选最老的 `floor(0.25 × 文件数)` 个文件，搬迁合并输入中仍有效的记录。默认比例下少于四个文件时没有候选。年龄按文件数计算，与经过的时间无关。
- `db/version_set.cc:3855–3946` 与 `db/compaction/compaction_picker_level.cc:325–328` 控制额外的后台合并。默认 `force_threshold=1.0` 直接跳过此调度。开启 GC 并设为 `0.5` 时，候选组累计垃圾字节达到该组记录字节的 50% 才会标记关联最老文件的 SST。该值不限制全库垃圾比例。常规合并中的搬迁仍受年龄控制，即使垃圾为零也能发生。

当前 `src/storage/lsm.rs` 显式设置 `set_enable_blob_gc(false)`。`src/storage/lsm/blob_options.rs` 是压力测试使用的可选配置。若要评估覆写密集的场景，可在 `lsm.rs` 声明 `mod blob_options;`，于 BlobDB 建库及重开时在设置 4 KiB 分离后用 `blob_options::configure_blob_gc(&mut opts)` 替换显式关闭。函数启用 GC，年龄比例 0.25，额外合并阈值 0.5。对历史追加为主的库，先观察垃圾量和搬迁量，再决定启用程度。不要在每次提交后手动全库合并。

## 复现

从项目根目录执行。构建副本与合成库都放入新临时目录。已有的编译缓存可以省去 C++ 编译，缺少缓存时跳过复制即可。

```bash
work=$(mktemp -d)
mkdir "$work/build"
if [ -d native/target/release ]; then cp -a --reflink=auto native/target/release "$work/build/"; fi
export CXX=clang++ CARGO_TARGET_DIR="$work/build" TMPDIR="$work"
cd native
cargo test --offline --locked --release --features lsm --test blob_gc -- \
  --include-ignored --nocapture --test-threads=1
BLOB_GC_ROUNDS=256 cargo test --offline --locked --release --features lsm --test blob_gc -- \
  --include-ignored --nocapture --test-threads=1
```

`direct_writer_exit` 正常参与 `lsm` 测试。耗时的 `mixed_files_and_live_history` 默认忽略，以上命令显式包含它。默认 128 轮，`BLOB_GC_ROUNDS` 至少 32，增加轮数会增加空间和校验时间。每个策略用一个全新临时库，结束后自动清理。构建副本由调用者清理。

### 压力模型与统计口径

直接用 Rust RocksDB API 比较三种策略，统一设置 16 MiB 写缓冲、无 RocksDB 压缩、4 KiB 分离、同步 WAL、开启统计，保留自动合并。`Default` 仅分离，`AgeOnly` 另设 `set_enable_blob_gc(true)`，`Threshold` 使用上面的配置函数。

每轮 64 个同步 `WriteBatch`。每批用确定性数据经 `meanwhile_codec::encode` 生成一个独立地址的叶块，写入 `B` 键，并新增一个不可变 `N` 引用。混合组还覆写三个 8 KiB 热值，共 192 个循环使用的 `H` 键。纯历史组省略 `H`。`N`、`H` 是合成结构。每轮末 `flush` 让后续覆写命中真实 blob 文件，每 32 轮等待后台合并。此节奏刻意制造混合文件，不能用于估算故事提交吞吐。

后台完成后，执行一次全范围 `compact_range_opt` 且 `BottommostLevelCompaction::Force`，随后关闭并以禁止建库的方式重开。三个阶段均沿每条引用用 `decode_at` 校验地址、校验和、类型和原值，并核对所有最新热值。手动强制合并仍遵循 GC 年龄比例。Rust 封装不返回该调用的状态，测试额外检查合并写入计数增长、`wait_for_compact` 成功及 `rocksdb.background-errors=0`。

- `live` 是 `rocksdb.live-blob-file-size`，包含当前版本全部 blob 文件的垃圾和格式开销。`garbage` 是 `rocksdb.live-blob-file-garbage-size`，统计已识别的失效记录字节。两者见 `db/version_set.h:456–473`。覆写量只算值，垃圾还包括记录头和键，且识别可能滞后。
- `disk` 汇总目录中 `.blob` 文件的逻辑长度，不含 SST、WAL、日志和文件系统分配差异。`moved`、`moved_bytes` 和 `compact_write` 分别取 `BlobDbGcNumKeysRelocated`、`BlobDbGcBytesRelocated` 和 `CompactWriteBytes`，见 `db/compaction/compaction_job.cc:1812–1819,2437–2440`。均为本次打开以来的累计值，重开后重新计数。搬迁量允许同一活值多次计入，不能当作回收量，也不能与合并写入量相加。

## 本机实测

Linux，`/tmp` 为 tmpfs，Rust 1.100.1、clang++ 23.1.7，release，单测试线程。128 和 256 轮各取一次完整五组运行，Rust 各 2 项通过，测试用时分别为 43.99 和 86.34 秒。每组分别写 8,192 或 16,384 批，保留编码后 CAS 78,935,671 或 157,872,753 字节。混合组另有 1.5 MiB 最新热值，累计覆写旧值分别为 190.5 和 382.5 MiB。

下表均为 MiB。文件总长和垃圾列中，箭头左边为等待后台合并后的值，右边为强制合并后的值。两轮所有组重开后的文件总长和垃圾字节都与强制合并后相同，采样时 `.blob` 长度合计等于 `live`。搬迁和合并写入两列只取手动合并前的累计值。

| 轮数 | 负载 | 策略 | 文件总长 | 已识别垃圾 | 后台搬迁 | 后台合并写入 |
|---:|---|---|---:|---:|---:|---:|
| 128 | 混合 | Default | 268.66 → 268.66 | 191.36 → 191.36 | 0 | 12.72 |
| 128 | 混合 | AgeOnly | 93.87 → 89.35 | 16.57 → 12.05 | 284.64 | 299.43 |
| 128 | 混合 | Threshold | 93.87 → 89.35 | 16.57 → 12.05 | 399.91 | 421.99 |
| 128 | 纯历史 | Default | 75.79 → 75.79 | 0 → 0 | 0 | 10.66 |
| 128 | 纯历史 | Threshold | 75.79 → 75.79 | 0 → 0 | 233.48 | 245.15 |
| 256 | 混合 | Default | 537.32 → 537.32 | 382.72 → 384.23 | 0 | 34.22 |
| 256 | 混合 | AgeOnly | 196.78 → 177.19 | 42.19 → 24.11 | 823.95 | 864.10 |
| 256 | 混合 | Threshold | 183.22 → 153.08 | 28.63 → 0 | 1025.08 | 1077.68 |
| 256 | 纯历史 | Default | 151.59 → 151.59 | 0 → 0 | 0 | 25.94 |
| 256 | 纯历史 | Threshold | 151.58 → 151.58 | 0 → 0 | 628.10 | 657.57 |

混合组 256 轮时，额外调度相对只开启搬迁少留约 13.56 MiB 垃圾，增加约 214 MiB 合并写入。128 轮结束时两者残留相同。默认组手动合并有时只让更多旧记录被识别，混合文件没有缩小。纯历史组没有可回收的逻辑旧值，开启搬迁的主要代价是反复重写活块。后台调度和文件布局会影响数字，测试不要求特定文件数或一次合并清零。未覆盖长期持有快照、多列族、真实磁盘吞吐及生产负载分布。

## 退出与恢复

**Rust 直接接口**使用 `Engine::lsm`。子进程写入节点 0–15 后显式刷盘，再同步提交节点 16，立即 `process::exit(91)` 跳过 Rust 析构。父进程先确认 `.blob` 文件存在，再重开验证时间线、分支位置、全部 17 个节点值和 16 张回执。末批没有显式刷盘，测试未跟踪其实际 WAL 回放路径。

**Python 宿主接口**只通过 `World(path, mode=...)` 建库和重开。接上文的临时构建目录，在 `native/` 中执行以下命令。使用全新的模块目录，避免误用旧扩展。

```bash
cargo build --offline --locked --release --features lsm,python --lib
mkdir -p "$work/py"
cp "$CARGO_TARGET_DIR/release/libmeanwhile_native.so" "$work/py/meanwhile_native.so"
PYTHONPATH="$work/py" python3 -B tests/test_blobdb_recovery.py -v
```

本机新宿主测试 1 项通过，覆盖三个独立临时库。每次先同步提交基线，再在同一个 `stage` 中提交两条命令并建立侧分支。子进程分别在暂存后、`rollback` 返回后、`commit` 返回后执行 `os._exit(91)`。父进程首次用 `blobdb-ro` 快照检查分支、历史内容、时间线和回执，前两种只见基线，最后一种可见整批。再用 `blobdb-rw` 验证请求重放和后续写入，最后只读重开。宿主只读是逻辑权限，底层允许恢复。短事务可能完全通过 WAL 恢复，未要求生成 blob 文件。

以上退出点均在调用之间。未模拟同步写入中途、GC 安装版本中途、断电丢失页缓存、设备故障或文件损坏，不能据此推断这些情况下的恢复保证。
