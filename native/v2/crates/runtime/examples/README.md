# ADJ-01 多跳图基准

验证 ADJ-06 持久布局时，参见[布局对照说明](../../../../../docs/v2/adj06_experiment.md)。`layouts` 使用独立临时库，启用 `graph-bench` 后可选。`all` 和 `scale` 不会运行布局实验。

在 `native/v2` 下运行。先用小图验证三个后端和 JSON 输出。

```sh
cargo run --locked -p meanwhile-runtime --features graph-bench --example bench_graph -- \
  --nodes 64 --degree 3 --hub-edges 96 --samples 2 > /tmp/graph-smoke.json
python3 - <<'PY'
import json
rows = json.load(open('/tmp/graph-smoke.json'))['results']
assert len(rows) == 57
assert all((r['hits'], r['depth']) == (40, 3) for r in rows if r['case'] == 'hot')
PY
```

## 分版本复跑

在已提供 `meanwhile_store::graph_metrics()` 和 `graph-metrics` 的基线及优化工作树各运行一次，分别设置 `variant=base` 和 `variant=optimized`。两边使用相同的 example、runtime manifest 中的 feature 和 example 声明、工具链及参数。分开构建目录，避免不同工作树复用旧二进制。程序只使用临时合成库，退出时清理。

```sh
variant=base
export CARGO_TARGET_DIR="$PWD/target/graph-$variant"
cargo build --release --locked -p meanwhile-runtime --features graph-bench --example bench_graph
for backend in memory sqlite blobdb; do
  for scenario in cold hot mixed hub; do
    "$CARGO_TARGET_DIR/release/examples/bench_graph" --backend "$backend" --scenario "$scenario" \
      --nodes 10000 --degree 5 --hub-edges 20000 --samples 20 --warmup 1 --hops 3 \
      > "/tmp/graph-$variant-$backend-$scenario.json" || exit 1
  done
  "$CARGO_TARGET_DIR/release/examples/bench_graph" --backend "$backend" --scenario hot \
    --hops 4 --samples 20 > "/tmp/graph-$variant-$backend-hot4.json" || exit 1
done
```

`--help` 列出参数。后端和场景默认均为 `all`，默认采样 10 次。普通图在一个 Scope 中按 `(源编号 × 出度 + 序号 + 1) % 节点数` 连出边，根为 0。默认 1 万节点、5 万边。小图可能提前遍历完，比较时先核对 `hits`（含起点，按节点去重）和实际 `depth`。结果截断或同组查询结果不一致会报错退出。

| 场景 | 测量内容 |
| --- | --- |
| `cold` | 分别执行 1、2 跳 BFS。SQLite 和 BlobDB 每个样本关闭后重开，保留 OS 页缓存。Memory 只重新打开快照，标记为 `fresh_snapshot`。 |
| `hot` | `Traverse` BFS、`ShortestPath`、`Propagate` 各跑 `edge_guard` 与 `allowed_tags` 开关的四种组合。节点和边的 `tag=ok` 都获准，guard 通过 VM 读取 `cost <= limit`，保持命中集相同。单位边权，后两者按最大成本和累加成本阈值控制深度，可能继续检查边界节点的出边。 |
| `mixed` | 把根的第一条边替换为无索引组件，保持边数不变。`mixed_all` 通用两跳，`mixed_primary` 指定该组件，只有第一跳可达。 |
| `hub` | 额外一个超级节点，默认 2 万条出边交替分布在两个索引组件中，允许平行边。`ordinary` 为普通起点一跳，`hub_bucket` 只取其中一个桶。`hub_write` 从该图连续提交，每次新增一条超级节点出边，记录每次 commit 的 KV 写入量。 |

每个读样本从 `open_snapshot` 开始，创建新的 runtime `View`、tracker、预算并执行 compute 内置算子。结果比较、造图、库重开和关闭不计入查询。除冷读外各读组先执行 `--warmup` 次，热读仍可能发生缓存淘汰。写入不预热，排除补丁构造。

标准输出为一个 JSON 对象。`results` 每行的 `p50_ns`、`p95_ns` 按最近秩计算。`latency_ns`、`read_blocks`、`read_bytes`、`hamt_ns`、`write_bytes` 为按采样顺序对齐的数组，后四项是单次操作前后 store 计数差值。KV 块字节不含文件系统和后台压缩开销。`reopen_ns` 仅持久库冷读有值。`peak_rss_kib` 是 Linux 进程 `VmHWM`，包含造图和同进程全部场景，无法读取时为 `null`。按后端和场景拆进程可隔离峰值。

## `scale` 大图专项

`scale` 单独启用，原 `all` 的场景和输出保持不变。在 `native/v2` 下按规模和后端分进程运行。`TMPDIR` 应指向用于测试的本地磁盘。百万节点时进程可能使用数十 GiB 内存，建库期间数据库和日志需要额外空间。默认串行执行，每个进程仅生成一个临时合成库。

```sh
set -e
export CARGO_TARGET_DIR="$PWD/target"
export TMPDIR="$CARGO_TARGET_DIR/adj-temp"
mkdir -p "$TMPDIR" "$CARGO_TARGET_DIR/adj-results"
cargo build --release --locked -p meanwhile-runtime --features graph-bench --example bench_graph
bench="$CARGO_TARGET_DIR/release/examples/bench_graph"
out="$CARGO_TARGET_DIR/adj-results"
for n in 10000 100000 500000 1000000; do
  for backend in memory sqlite blobdb; do
    "$bench" --scenario scale --backend "$backend" --nodes "$n" --samples 7 --hops 4 > "$out/$backend-$n.json"
  done
done
for n in 100000 1000000; do
  for backend in sqlite blobdb; do
    "$bench" --scenario scale --backend "$backend" --nodes "$n" --samples 7 --hops 4 \
      --cache-generation 32768 > "$out/ab-$backend-$n.json"
  done
done
```

`--cache-generation` 用于持久后端的历史双代对照。`scale` 和布局实验显式保留旧基线，默认每代 2,048 块，写入缓存保持默认。按块数限制不保证固定字节数。正式后端已采用按字节计量的 LRU，参见 [读缓存复测](bench_cache/README.md)。

| `case` | 采样方法 |
| --- | --- |
| `populate` | 一次性建图。持久库首次关闭后统计文件长度之和 `disk_bytes`，含后端自身文件。Memory 无磁盘写入。 |
| `resident` | 新提交的完整驻留快照，每组单独预热，断言所有样本均为零 KV 读。二跳只测普通 BFS，三跳至 `--hops` 测三算子与 guard、ABAC 组合。`separate_key_sha_ns` 来自相同次数的第二轮查找计时，避免额外计时探针抬高第一轮 HAMT 占比。 |
| `cold` / `warm` | 同一样本先重开持久库执行一次，再立即新建 View 重查一次，不清 OS 页缓存。测普通 BFS 各跳数及最大深度下同时启用 guard 和 ABAC 的三算子。每次结果和驻留版本逐项比较，重开时间单列。 |
| `branches` | 同句柄上创建两个分支，同时发起两读两写。每个写线程逐次提交一条不同的新边，每个读线程查分支头和固定父快照。轮数取 `max(samples,10)`。验证父快照和兄弟分支不可见，结束后逐边检查归属。`wall_ns` 是整组时间，四行不可相加。 |

`blocks` 将所有样本按 CAS 类型累计。`*_branch` 为 HAMT 内部分支，`node_leaf`、`edge_leaf` 含实体本体，`adj_leaf` 含节点邻接块引用。`kv_ns` 计获取编码块，`decode_ns` 含解包与反序列化，`verify_ns` 计内容摘要校验。三者均与 `hamt_ns` 分离。`key_sha_ns` 为路径键摘要，已计入 `hamt_ns`。`cache_hits` 计冷快照读缓存命中，包括未命中后重走路径的命中。读场景的块缓存命中率为 `cache_hits / (cache_hits + sum(read_blocks))`。`evictions` 是淘汰的条目数，可包含同一块多次淘汰。`transactions` 含打开分支头快照的事务。单边写放大按 `sum(write_bytes) / (rounds × patch_bytes)` 计算，分母为 MessagePack 编码的单条 `PutEdge`。此比值不包含回执、目录、WAL 和后台压缩等物理开销。
