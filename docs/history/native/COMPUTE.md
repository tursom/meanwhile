# meanwhile-compute

Rust 2021，只读、无持久状态。唯一入口为
`meanwhile_compute::query(input: &serde_json::Value) -> Result<serde_json::Value, String>`。
在 `native/` 下运行 `cargo test -p meanwhile-compute`，不需要 Python 或数据库。

## 绑定示例

每次传一个 JSON 对象。下面三个请求用同一份图数据；每次调用独立构建局部 `StableDiGraph`。

```rust
use meanwhile_compute::query;
use serde_json::json;

let graph = json!({
    "scope":{"id":"room","gen":4}, "complete":true,
    "nodes":[
        {"id":"A","gen":1,"type":"room","attrs":{}},
        {"id":"B","gen":2,"type":"room","attrs":{"energy":6,"enabled":true}}
    ],
    "edges":[{
        "id":"e1","gen":3,"type":"link",
        "source":{"id":"A","gen":1}, "target":{"id":"B","gen":2},
        "attrs":{"weight":70,"propagation_enabled":true}
    }]
});
let neighbors = query(&json!({
    "op":"neighbors", "graph":graph, "node":{"id":"A","gen":1},
    "expected_scope":{"id":"room","gen":4}, "spec":{"direction":"out"}
}))?;
assert_eq!(neighbors["neighbors"], json!([
    {"edge":{"id":"e1","gen":3},"node":{"id":"B","gen":2}}
]));

let aggregate = query(&json!({
    "op":"aggregate", "graph":graph, "node":{"id":"A","gen":1},
    "spec":{"allowed_types":["link"],"neighbor_flag":"enabled",
            "reducer":"weighted_sum","field":"energy"}
}))?;
assert_eq!(aggregate["value"], 420);

let propagation = query(&json!({
    "op":"propagate", "graph":graph, "seeds":{"A":100},
    "spec":{
        "edge_filter":{"allowed_types":["link"],"require_propagation_enabled":true},
        "transfer":{"scale":100,"noise_floor":5},
        "frontier":{"max_hops":3,"max_visited_nodes":20}
    }
}))?;
assert_eq!(propagation, json!({
    "complete":true,"truncated":false,"values":{"A":100,"B":70}
}));
# Ok::<(), String>(())
```

## 视图契约

- 宿主在同一逻辑采样点解析权限、作用域、有效期和事务覆盖，只传已授权、完整的邻域及列。宿主负责核对版本和投影输出。本库不查询外部数据，不接受查询语言，不缓存图或本地索引。`complete:false` 或 `truncated:true` 的输入直接报错。
- 每图仅一个作用域。生产调用建议同时提供 `graph.scope` 与请求的 `expected_scope`（完全匹配的 `{id,gen}`）；省略两者仅表示调用内的匿名局部视图。节点和边各自按 ID 唯一，同名多代不能共存。`id` 非空、最多 64 个字符，`gen` 为正整数，`type` 非空，`attrs` 为对象。端点和查询起点仅接受 `{id,gen}`，即使边被过滤也检查端点。种子和传播结果沿用本视图局部 ID，不能跨视图复用映射。
- 数字必须是有符号 64 位整数。绑定在转换为 `Value` 前负责拒绝重复 JSON 键等会丢失的信息。JSON 树最多 65,536 项（含键）、深度 48、紧凑 UTF-8 编码 1 MiB；传播按各顶层参数分别检查，其他查询按整个请求检查。结果也受限。

## 邻接与聚合

`spec.direction` 为 `out`（默认）、`in` 或 `both`，按物理有向边遍历；`both` 的自环计一次，平行边分别计。顺序为边 ID 升序。边和节点默认 `valid:true`，不接受无效起点；过滤无效邻居、无效边和 `attrs.enabled:false` 的边。传播专用的 `bidirectional` 和 `propagation_enabled` 不改变邻接。可选 `allowed_types` 限制边类型，`neighbor_flag` 指定邻居必需的布尔属性，只有真值通过。

`aggregate` 必须选 `reducer`：`count`、`exists`、`sum` 或 `weighted_sum`。后两者用 `field` 指定邻居整数属性；加权和为逐边的属性值乘 `edge.attrs.weight` 后求和，不除以精度。宽整数精确累积，最终越界报错。空集分别返回 `0`、`false`、`0`、`0`。

完整结果含 `complete:true, truncated:false`、`neighbors` 或 `value`，以及 `edge_scans`、`dependencies`。依赖包含 `scope`、起点 `node` 和 `direction`（用于空邻域及增删边失效），以及过滤前的 `nodes`、`edges` 身份列表。`spec.max_edge_scans` 在过滤前按候选边计，默认/上限 100,000；`spec.max_bytes` 默认/上限 1 MiB。

## 有界传播

`propagate` 的 `graph`、`seeds`、`spec` 对照 `engine/runtime/propagation.py`。`seeds` 映射局部节点 ID 到 `[0,scale]` 的信号。按层推进，标签保留源、节点、访问集；同层同标签取最大值，只有同源同目标的更早标签在信号不弱且访问集为子集时才能剪枝。按目标取 `max_branch`，达到半径的末层仍计入结果。

- `edge_filter` 可选。只沿有效边正向传输；`attrs.bidirectional:true` 允许反向，自环不重复。`enabled` 与 `propagation_enabled` 二选一，缺省时按 `require_propagation_enabled` 决定是否允许。节点 `port:true` 只接收、不扩展。
- `transfer.scale` 必需且为正。每跳计算 `floor(signal * weight * conductivity / scale²)`，只舍入一次。权重、目标传导率和 `noise_floor` 均在 `[0,scale]`，等于阈值仍保留。边 `precision` 如有必须等于 `scale`。默认传导率为 `scale`；显式 `factors:["edge.weight"]` 忽略传导率，`["edge.weight","node.conductivity"]` 则要求提供。`cycle_policy` 默认 `simple_path`；`damped_visit` 需要 `0 <= revisit_decay < scale`，重访在整跳舍入前再乘 `revisit_decay / scale`。
- `frontier.max_hops`、`max_visited_nodes` 必需且为正。其他正整数预算的默认值也是上限：`max_frontier_size=4096`、`max_labels=8192`、`max_edge_scans=100000`、`max_steps=1000000`、`max_bytes=1048576`。按完整波次预扣扫描及支配检查成本；续算累计计费。
- `output.top_k`（1 至 4096）改为返回匿名 `top_k.selected`。按信号降序、`priority_field` 整数降序、许可 `features` 元组规范 JSON 字节升序；同类合并为 `{score,priority,features,count}`。可设 `include_remaining:true`。不返回节点 ID。

## 未完成和错误

仅 `complete:true` 可以使用结果。遍历配额耗尽默认 `Err`；顶层 `diagnostic:true` 时仅返回 `{"complete":false,"truncated":true}`。硬步数、字节、非法输入或算术错误始终 `Err`，不返回部分结果。

传播可传正整数 `batch_hops` 在完整波次之间暂停，返回 `{"complete":false,"truncated":false,"state":...}`。续算时传回同一 `graph`、`seeds`、`spec`、`revision` 和原样 `state`，可改变或省略 `batch_hops`。节点、边数组可重排。`revision` 应由宿主绑定采样点、版本、依赖和授权代次。检查点含路径及计数，**只供受信宿主私下保管**；SHA-256 检测漂移，不认证来源。不可把 `state`、局部身份或依赖原样投影给未授权调用者。
