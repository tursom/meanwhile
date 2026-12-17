# 阶段 5 切换记录

## 入口与兼容范围

`web/` 和 `client/story` 默认使用 `meanwhile.server` 的 `/api/v2`。离线命令通过 `meanwhile.cli` 使用同一组应用服务和 `native/v2`。Go 客户端仅在显式选择 `v1` 或旧宿主协议时连接独立维护的旧服务，v2 请求失败不会自动切换。源码基线 `c4b73f9` 可用于隔离复现旧版本。

- 切换代码不会迁移个人数据。旧存档、账号和工坊锁需保留原版备份。`tools/convert_world_store.py` 负责 v2 SQLite、BlobDB 和两类冷归档之间的转换。
- `tools/compile_building.py` 适配已核验的 `reality.Basic` 和内置依赖。旧可执行 IR 需另写蓝图。Registry 和工坊只按固定摘要接收 `human`、`life` 中的静态资料。Studio 通过资源库管理蓝图，独立工坊的签名与组合锁流程见[工坊文档](../../workshop/README.md)。

## 回归证据

使用[开发与验证命令](../../README.md#开发与验证)在 Linux 运行。Rust 工作区 249 项，RPG 默认和最小特性分别 15 项、12 项，KM 22 项。Python 含 Registry 的 Chromium 用例共 512 项和 419 个子用例。Go 全包、Web 构建和 14 项单测、真实临时服务 5 项 Playwright 测试、5 条分层约束、代码生成鲜度检查均通过。工坊冒烟覆盖 5 个包、1 个整合包和导入后的真实查询。

`evaluation/story/` 中的 16 份金标、签核、量表和场景文件与原件逐字节一致。两套签核覆盖 30 和 45 条样本。评测使用真实 v2 临时服务和离线模型记录，未重新调用付费模型。此次本机验证使用 SQLite Registry，未执行 PostgreSQL、Windows 或 macOS 专项测试。

旧引擎的独立基线运行共 1,627 项，4 项跳过。`test_evolution_view` 两项错误及 `test_graph_ir_boundaries` 一项失败可在未修改的 `c4b73f9` 复现。旧引擎单测随实现退役。`tests/test_projection_regressions.py` 和 `tests/test_cutover.py` 用 v2 真实接口验证作用域切换、预演中断、读写边界、分支复制和回执重放。存储契约测试另覆盖初始化回执中的紧凑 MessagePack 空值。

## 磁盘对比

同机 release 单轮复核。每组重开后随机读 1,000 次。`turn` 提交 2,000 次，`large` 提交 1,000 次。表内按旧版 → v2 排列，两个版本使用相同请求语料。旧版计时包含 Python 调用开销。计量边界和多轮复现见 [WorldStore 基准](../../native/v2/crates/store/examples/README.md)。

| 负载 | 后端 | 进程写入字节 | 历史读取 P50 µs | 重开 ms |
|---|---|---:|---:|---:|
| turn | SQLite | 253435904 → 156229632 | 29.54 → 15.26 | 0.20 → 2.78 |
| turn | BlobDB | 20168704 → 18735104 | 28.65 → 7.47 | 4.35 → 7.29 |
| large | SQLite | 167751680 → 131227648 | 364.09 → 123.12 | 0.19 → 1.50 |
| large | BlobDB | 84414464 → 71671808 | 408.48 → 104.22 | 5.21 → 6.08 |

四组进程写入量和历史读取中位耗时均下降。四组重开时间均增加。SQLite 的 `turn` 关闭后占用从 8,945,664 增至 11,149,312 字节，其余三组占用下降。
