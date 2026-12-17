# WP-09 · WorldStore 磁盘基准

在仓库根目录执行。需要 Linux、Python 3 和可写的本地磁盘。每个后端、负载和轮次都单独起进程，在 `--root` 下新建私有目录，用完删除。这里的工作区在 ext4 上，`/tmp` 是 tmpfs。可用 `df -T` 核对两个版本是否跑在同一块磁盘上。

## v2 运行命令

保留 `meanwhile-store` 的默认特性。Python 驱动只启动已构建的 example。

```sh
examples=native/v2/crates/store/examples
cargo build --manifest-path native/v2/Cargo.toml --release -p meanwhile-store --example bench_world_store
python3 -B "$examples/bench_world_store_v2.py" --root "$examples" \
  --backends sqlite blobdb --cases turn large --reads 1000 --repeat 3
```

如使用自定义目标目录，给 Python 命令加 `--bin /path/to/release/examples/bench_world_store`。快速检查可用 `--cases turn --count 8 --reads 10`。默认只测 `turn`，重复一轮。每组输出一行 JSON，偶数轮反转后端顺序。遇到校验失败会以非零状态退出。

## v2 实测

同机三轮中位数，使用 `CXXFLAGS='-g0 -O2'`。两个后端的每次提交写入量与历史点读中位数均低于下表的旧版基准。SQLite 短记录关闭后占用和两种后端的重开时间有所增加。这里的点读不包含重新打开数据库的时间。

| 负载 | 后端 | 进程写入 B | 关闭后占用 B | 提交 P50 µs | 历史读 P50 µs | 重开 ms | 峰值 RSS KiB |
|---|---|---:|---:|---:|---:|---:|---:|
| turn | SQLite | 156229632 | 11149312 | 652.37 | 15.55 | 2.76 | 34720 |
| turn | BlobDB | 18735104 | 5304320 | 532.82 | 7.59 | 7.58 | 40124 |
| large | SQLite | 131227648 | 34107392 | 869.53 | 131.52 | 1.62 | 88620 |
| large | BlobDB | 71671808 | 33669120 | 660.38 | 103.65 | 6.35 | 106860 |

## 旧版实测与复现

使用工作区 `ddba898` 的 `tools/bench_world_store.py` 和 `engine/native_story.py`，解释器为已有 `.venv` 的 Python 3.14.10。主机为 Linux x86-64、i5-12400。现有 `native/target/release/meanwhile_native.so` 缺少 LSM 支持。下列旧扩展同时提供 `World.lsm` 和 `flush_lsm`，SHA-256 为 `ab7edc3fb55af67b362fd56be22a777fb71bd15e1970665d51895d2726245cdc`。该路径是本机已有构建产物，未从文件名推断编译时的源码版本。

```sh
examples=native/v2/crates/store/examples
old="$PWD/native/target/refs-l4kEO92f"
sha256sum "$old/meanwhile_native.so"
PYTHONPATH="$old:$PWD/engine:$PWD" .venv/bin/python -B tools/bench_world_store.py \
  --root "$examples" --backends sqlite blobdb --cases turn large --reads 1000 --repeat 3
```

以下仅为旧版数据。12 组全部通过提交、重开、历史页和末次回执校验。每组 `turn` 提交 2,000 次，原请求共 11,435,352 字节。`large` 提交 1,000 次，原请求共 65,868,138 字节。每组重开后随机读 1,000 次。表中每项独立取三轮中位数，延迟单位为 µs。

| 负载 | 后端 | 提交 P50 / P95 / P99 | 历史读 P50 / P95 / P99 | 提交/秒 |
|---|---|---:|---:|---:|
| turn | SQLite | 2472.08 / 3828.71 / 4773.20 | 28.62 / 31.51 / 36.94 | 399.64 |
| turn | BlobDB | 637.33 / 1266.70 / 1353.19 | 26.70 / 33.11 / 36.71 | 1395.70 |
| large | SQLite | 4172.22 / 13887.41 / 15202.82 | 352.38 / 386.81 / 417.25 | 152.19 |
| large | BlobDB | 2846.81 / 3225.39 / 4273.83 | 374.32 / 414.18 / 429.30 | 361.86 |

| 负载 | 后端 | 进程写入 B | 关闭后占用 B | 刷表及关闭 ms | 重开 ms | 峰值 RSS KiB |
|---|---|---:|---:|---:|---:|---:|
| turn | SQLite | 253435904 | 8945664 | 0.07 | 0.19 | 62508 |
| turn | BlobDB | 20168704 | 5660672 | 11.24 | 4.97 | 68384 |
| large | SQLite | 167751680 | 41381888 | 0.07 | 0.19 | 63208 |
| large | BlobDB | 84414464 | 40038400 | 17.09 | 5.10 | 79748 |

每组的写入量和占用量三轮均相同。旧版 BlobDB 相比 SQLite 的进程写入量在 `turn` 下降 92.04%，在 `large` 下降 49.68%。主机未独占，`turn` 第三轮提交 P99 分别升到 17.76 ms 和 10.91 ms，`large` 的 SQLite 提交 P99 三轮分别为 5.88、15.20、23.56 ms。对比时保留各轮结果。

## 负载和计量边界

- 驱动从旧脚本的 `command(case, i)` 提取数据。`turn` 使用每步按编号播种的 600 个汉字，`large` 使用 64 KiB 的十六进制文本。每组两种后端共用同一份内存输入文件，数据库始终写入磁盘目录。`request_bytes` 是原 JSON 请求的 UTF-8 总字节数，用于核对输入。v2 的内部编码长度可能不同。
- Rust 仅经 `PersistentBackend::open` 打开 `sqlite:/…/slot` 或 `blobdb:/…/slot`，通过 `WorldStore` 和返回的快照访问数据。从 `main` 版本 0 开始，提交 `i` 期望版本 `i-1`。`page` 独占一个节点，`pose` 和旧版隐式递增的 `step` 放在另一节点，私有 `last` 映射为审计键。回执保存原 `rendered`、`text`、节点、步数、分支和版本，摘要取原请求的 SHA-256。重开后核对头版本，随机读完再核对末次完整回执、`pose`、`step` 和 `last`。
- 随机序列沿用 `random.Random(923).randint(1, count)`，有放回。每次单独计时 `open_snapshot("main", Some(revision))` 和 `read_node`，随后校验版本与页面 UTF-8 内容的 SHA-256。保留系统页缓存。`process_read_bytes` 仅统计 v2 随机读阶段的 Linux `read_bytes` 增量，缓存命中时可能为零。
- `process_write_bytes` 取首次建库后到首次关库后 `/proc/self/io` 的 `write_bytes` 增量。`allocated_bytes` 递归汇总此时库目录内普通文件的 `st_blocks × 512`。旧版显式 `flush_lsm()` 再关闭 BlobDB，v2 在最后一个后端句柄释放时刷表。另报 v2 首次关闭后至二次关闭的 `post_close_write_bytes`，可检查重开后的额外写入。进程计数不能直接推算 SSD 介质写入量。
- `reopen_ms` 包含打开和查询当前头版本。提交吞吐只按提交调用耗时之和计算，百分位复用旧脚本的 `sample`。旧版计时包含 Python/扩展边界与相应 JSON 处理，v2 计时直接覆盖 Rust 存储接口，输入生成、转换和结果校验都在计时外。跨版本延迟也受这些差异影响。v2 峰值 RSS 取工作进程的 `VmHWM`，不含 Python 驱动和输入文件。
