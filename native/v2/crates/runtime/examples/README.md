# ADJ-01 多跳图基准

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
