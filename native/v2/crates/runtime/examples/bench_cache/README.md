# 持久化图读缓存淘汰策略对照

持久化后端正式使用按估算字节计费的精确 LRU。默认每个独立句柄 64 MiB，可用 `MEANWHILE_READ_CACHE_MIB` 配置。Rust 可通过 `PersistentBackend::open_with_read_cache` 直接指定字节预算，通过 `read_cache_stats()` 读取当前预算、估计占用、条目、命中、加载、淘汰和旁路次数。计数在同一后端的克隆与快照间共享。写入去重表、MemoryBackend 和存储格式不变。

## 正式读缓存复测

在仓库根目录运行以下命令，输出 CSV。每次自动新建临时库，对同一张图分别用旧双代基线、环境指定的正式 LRU 和固定 256 MiB 的正式 LRU 重开。每组执行一次冷读和五次复查，逐次比较查询结果。`charged` 使用正式路径对实际解码内容计费，无需下文的校准表。`hits`、`evictions`、`bypasses` 为句柄累计值，`reads` 和 `encoded_bytes` 为单次查询值。

```bash
cargo run --release --locked --manifest-path native/v2/Cargo.toml \
  -p meanwhile-runtime --features graph-bench --example bench_cache -- \
  sqlite 100000 --production
```

以下为选型时的四策略实验，保留每代 2,048 块的历史基线供复现。实验仅在 `graph-bench` 下对临时库安装指定的替换策略。

## 结果

本次在 Linux 上使用单作用域、出度 5 的合成图。两档规模分别为 10 万节点、50 万边和 100 万节点、500 万边。两种后端在相同规模录得完全相同的逻辑访问序列。下面用百万节点说明。

如果命中时维护链表成为瓶颈，简化 MGLRU 值得保留为候选。32 MiB 时它在交错负载中比 LRU 少读 3.4% 的块，64 MiB 时只少读 0.07%。在 16 MiB 下切换到新热点，LRU 第二次访问已无回读，简化 MGLRU 还要读 91 块。当前数据无法支持引入更复杂的自适应策略。

### 每次复查四跳最短路径的平均 KV 读块数

每个组合从空缓存运行 6 次，排除首次。原版按块数限制的缓存单独实测前四次分别为 18,829、18,579、18,580、18,588。下表双代使用等字节预算，每代各半。

| MiB | 双代 | LRU | CLOCK | 简化 MGLRU |
|---:|---:|---:|---:|---:|
| 16 | 20,344 | 19,670 | 20,101.6 | 19,621.4 |
| 32 | 19,190.6 | 18,818 | 18,955 | 18,801.2 |
| 64 | 18,302.6 | 17,819 | 17,952 | 17,788.4 |
| 128 | 17,048.8 | 16,322 | 16,545 | 16,159.2 |
| 256 | 14,655.4 | 0 | 0 | 0 |
| 512 | 0 | 0 | 0 | 0 |

单次访问 16,771 个不同块，解码载荷估计为 240.7 MiB，加上元数据约 242 MiB。256 MiB 已可容纳，但双代在回访旧块时也要向新一代晋升，新一代满了就清空上一代的剩余块。逐块淘汰的三个策略在这个容量下均无需淘汰。10 万节点同一查询约 167 MiB，也在 256 MiB 出现类似差别。此处的 256 MiB 仅适用于所测工作集，不能直接用作多库服务的默认值。

### 大扫描与小查询交错回放

取 12 个不同起点的四跳查询，每约 1,024 次块访问在完整读取路径边界插入一次三跳 BFS。两个小查询起点 A、B 的比例为 4 比 1。64 MiB 下的 432 次小查询包括第一次装入。命中率计入预探测失败后在事务中重走前缀的命中。

| 策略 | 小查询读块 | 小查询命中率 | 混合总读块 | 混合读取 MiB | 各段结束时元数据估计最大值 MiB |
|---|---:|---:|---:|---:|---:|
| 双代 | 66,287 | 90.47% | 287,768 | 401.7 | 0.39 |
| LRU | 1,524 | 99.76% | 215,792 | 295.9 | 0.49 |
| CLOCK | 32,628 | 95.13% | 247,614 | 340.9 | 0.49 |
| 简化 MGLRU | 1,524 | 99.76% | 215,645 | 295.6 | 0.53 |

交错访问会持续刷新小查询的热度。如果让整个大扫描先跑完，64 MiB 下这四种算法随后第一次小查询平均都要读 706 至 725 块。256 MiB 下 LRU 和简化 MGLRU 可保住全部小查询块，CLOCK 仍需约 312 块，双代约 627 块。

### 数据库端到端查询

每组用独立句柄测 5 次最短路径复查的 P50。另开新句柄预热 A 和 B，在同一缓存和原有互斥锁上跑 4 轮。每轮一个线程跑一次大扫描，另三个线程各跑 16 次小查询，共 192 次小查询，报告其 P95。并发的实际交错顺序由调度决定，与上面的固定回放分开解读。

| 后端 | MiB | 指标 ms | 双代 | LRU | CLOCK | 简化 MGLRU |
|---|---:|---|---:|---:|---:|---:|
| SQLite | 64 | 复查 P50 | 482.96 | 496.38 | 486.09 | 514.87 |
| SQLite | 64 | 小查询 P95 | 20.93 | 16.66 | 27.84 | 13.74 |
| BlobDB | 64 | 复查 P50 | 350.77 | 341.95 | 341.80 | 343.46 |
| BlobDB | 64 | 小查询 P95 | 15.66 | 14.96 | 20.56 | 14.49 |
| SQLite | 256 | 复查 P50 | 406.04 | 35.03 | 35.41 | 34.66 |
| SQLite | 256 | 小查询 P95 | 41.62 | 11.73 | 12.49 | 12.55 |
| BlobDB | 256 | 复查 P50 | 296.85 | 37.15 | 35.97 | 40.91 |
| BlobDB | 256 | 小查询 P95 | 29.73 | 11.21 | 11.03 | 13.22 |

后端读块数统计 KV 层对内容寻址块的读取。保留操作系统文件缓存，未隔离同机负载。两档预算的策略执行顺序互为逆序，未做随机化重复实验。实验适配器额外维护键与整数编号的映射。不要用几毫秒的差距推断稳定的延迟排序，也不能把读块数直接换算成物理 I/O。

## 设计与校验

- `Dual` 保留当前双代晋升及轮换规则。`Lru` 使用精确双向链表。`Clock` 入队和命中时设置引用位，逐块给予第二次机会。`Multi` 使用最多八代，按新装入字节数推进，每代目标为总预算的八分之一。命中只记录最新代号，淘汰扫描时才移动队列位置。没有实现 Linux MGLRU 的频率分层和重新缺页反馈。
- `calibrate` 按块类型及条目数分别启动子进程，批量构造本合成数据的等价集合，通过 `/proc/self/smaps_rollup` 的 `Private_Dirty` 增量估计解码载荷。本次覆盖 171 种形状。按上面顺序另加每块 96、104、104、112 字节估算元数据。预算排除模拟器、数据库引擎和其他对象，不能约束进程 RSS。真实可变长内容需要重新估算。
- 采集时重新打开临时库，扩大缓存以保留全部不同块。`paths.bin` 为小端 u32 数组，最高位标记读取路径起点，其余位为 `blocks.csv` 数据行的零基编号。消除预探测重试造成的重复前缀后，模拟器按策略重建各自的预探测与事务路径。`phases.csv` 的 `end` 是累计访问数，`unique` 仅含本阶段首次装入的块。`footprint.csv` 的 `distinct` 独立统计每阶段的不同块数。
- `replay` 先用真实的 4,096 块双代基线校验读块数、字节、命中和淘汰。`live` 把全部查询结果与默认策略逐一比较。`summarize.py` 检查两个后端的轨迹、预算、样本数及全部 192 次单线程实库查询与回放的读块数和字节数。本次 16 个基线样本、6,464 个实库样本均通过相应校验。
- `simulation.csv` 将冷读和复查拆开。`after_scan` 是完整扫描后的首次小查询，`recover` 为随后三次。`switch_first` 和 `return_first` 分别为切换到 B 和回到 A 的首次查询。`load_proxy_ns` 按块形状的首次加载时间中位数求和，仅为成本估计。`replay_ns` 测量整数编号的回放循环，排除了锁、键哈希、对象分配和数据库读取。实际查询耗时见 `latency.csv`。

## 复跑

从仓库根目录使用 Linux、Bash、Rust 和 Python 3。为百万节点临时数据库和建图过程预留充足内存及磁盘空间。基准仅接收后端类型和规模，自动建库并清理。每次使用新的输出目录。

```bash
set -eu
export TMPDIR="$PWD/native/v2/target/cache-replay-tmp"
mkdir -p "$TMPDIR"
cargo build --release --locked --manifest-path native/v2/Cargo.toml \
  -p meanwhile-runtime --features graph-bench --example bench_cache
bench="$PWD/native/v2/target/release/examples/bench_cache"
out=$(mktemp -d)
echo "$out"
for n in 100000 1000000; do
  for backend in blobdb sqlite; do
    "$bench" "$backend" "$n" "$out/$backend-$n"
  done
done
"$bench" calibrate "$out"/*-[0-9]* > "$out/weights.csv"
for n in 100000 1000000; do
  for backend in blobdb sqlite; do
    dir="$out/$backend-$n"
    "$bench" replay "$dir" "$out/weights.csv" > "$dir/replay.csv"
    "$bench" "$backend" "$n" "$out/weights.csv" live > "$dir/live.csv"
  done
done
python3 native/v2/crates/runtime/examples/bench_cache/summarize.py "$out"
```

若只想复核本次数据，可在结果包解压目录中运行 `python3 summarize.py .`。使用随包附带的 `weights.csv` 和各目录的 `paths.bin`、`blocks.csv`、`phases.csv`、`baseline.csv` 即可通过 `bench_cache replay` 单独复跑，无需重新建库。
