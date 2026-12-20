# Meanwhile v2 架构重构文档包

编写 MW 蓝图或示例时请用英文标识符，例如 `Withdrawal.status`、`canReview(operator, order)`。中文显示名和操作提示放在 [`guide`](meanwhile_language.md#用-guide-引导操作) 中。

本目录存放 Meanwhile v2 重构的完整基线文档（现状诊断 → 目标架构 → 冻结契约 → 分步实施清单），可直接作为 Coding Agent（如 GPT）的实施依据。

阶段 5 切换后，安装和验收以[当前入口](../../README.md)为准。参阅[切换记录](stage5_verification.md)了解回归范围和性能数据。计划中的旧源码路径可在提交 `c4b73f9` 查阅，旧版操作文档保存在 [docs/history](../history/README.md)。

[用 MW 描述执行它的运行时](examples/runtime.md)：[架构源码](examples/runtime.mw)用顶层 `node` 和 `edge` 描述静态关系，再用独立的 `Probe` 动作验证同一事务与外部查询的可见性。

组件编号规则、图查询过滤和旧存档兼容性见[全局组件 ID 与 128 位边过滤](component_ids.md)。

[Meanwhile 蓝图语言](meanwhile_language.md)用背包和步进时钟演示 `.mw` 源码写法。[组件成员与静态调用](meanwhile_domain_language.md)说明纯函数和显式 `call` 的实现边界。命令行用法见[蓝图开发](../../README.md#用-mw-编写蓝图)。

[MW 目录包设计](mw_package_design.md)说明如何用 `pack.toml` 管理包名、版本与依赖，让同目录多个 `.mw` 共同编译为一份蓝图，以及旧包的迁移与验收方式。参见[距离测量示例](examples/survey)。

[语言 0.2](meanwhile_language.md#8-02用-ecs-表达业务用-match-做选择)说明[普通函数、组件函数与内建成员](meanwhile_domain_language.md#02-函数归属与迁移)、单跳关系与边遍历，并以[提现与审核打款](meanwhile_withdrawal.md)演示 ECS 建模、`match` 分支和单向生成候选状态图。

[MW 业务模型检查](mw_model_checking.md)用 [verifier.mw](examples/verifier.mw) 演示搜索协议，用 [withdrawal_checks.mw](examples/withdrawal_checks.mw) 检查资金与凭证。参见[集合表达式](meanwhile_language.md#集合查询与聚合)和[单订单验证与故障包运行说明](examples/verification/README.md)。

[Meanwhile 语言工具设计](mw_language_tools_design.md)说明 [VS Code 插件](../../editors/vscode/README.md)与 [Rust 语言服务](../../tools/mw-lsp/README.md)如何复用 `mwc` 的前端和编译器，处理未完成源码、跨包导航及未保存的依赖。

[存档蓝图管理设计](blueprint_evolution.md)说明修订级蓝图锁、依赖解析、数据迁移、初始化、分支撤销和验收方案。使用方法见[宿主说明](../../meanwhile/server/README.md#存档蓝图管理)，单锁旧库见[离线转换](blueprint_conversion.md)。

[Studio 工作台](studio_workbench_design.md)说明多实例页面、停靠工具窗、声明式看板和 `StudioClient` 宿主边界。参考[步进时钟预设](../../packs/std/time_stepped/studio.yaml)和[配置管理接口](../../meanwhile/server/README.md#工作台配置)。

[团队知识管理设计稿](team_knowledge_design.md)接续团队沟通与 API 协作场景，记录金额变更回放、现有蓝图边界和多人试点方案。

[启发式提示词系统与通用客户端 `mw` 设计](heuristic_client_design.md)说明 `.mw` 原生 `guide` 声明、Rust `RedactingView` 授权求值、服务端 `/horizon` 与 `/affordances` 接口、跨领域通用 Go 客户端 `client/mw` 重构规范以及 `WP-H1`–`WP-H5` 实施任务卡。

图存储的实施范围见[邻接设计](graph_adjacency_design.md)，实测结果与后续阶段的启用条件见[多跳基准报告](graph_adjacency_results.md)。升级 `config/2` 时请使用[离线副本迁移](graph_adjacency_migration.md)。

## 阅读与使用顺序

1. **[architecture_audit.md](./architecture_audit.md)** — 现状架构审计（全仓依赖环、Rust/Python 边界问题、契约漂移与扩展瓶颈）。
2. **[target_architecture.md](./target_architecture.md)** — v2 目标架构总览（纯 ECS 图模型、全 Rust `Blueprint` 编译器与运行时、图算子、`EphemeralOverlay`、三路检索、防侧信道权限、大 Scope 存储与薄 Python 宿主）。
3. **[v2_frozen_contracts.md](./v2_frozen_contracts.md)** — **冻结接口契约（权威规范，严禁自由发挥）**（Cargo 依赖白名单、`import-linter` 规则、全栈 Rust `pub struct/enum/trait` 签名、YAML 蓝图 Schema、PyO3 6 入口 ABI、Python Ports、HTTP `/api/v2` 与 9 条跨层接缝矩阵）。
4. **[implementation_plan.md](./implementation_plan.md)** — 17 张可独立交付的任务卡（`WP-00`–`WP-16`）、依赖 DAG、参考旧代码路径与自动化验收命令。

## 交给 GPT 执行单个 WP 的推荐提示词模板

```text
请严格按照仓库中的以下文档实现 `WP-XX`：
1. docs/v2/implementation_plan.md（重点阅读 §0 全局执行约束与 WP-XX 任务卡）
2. docs/v2/v2_frozen_contracts.md（对应章节与 §9 跨层协作接缝总表，所有类型/签名/依赖白名单逐字遵守，禁止自由发挥）
3. 必要背景参考 docs/v2/target_architecture.md

要求：
- 严禁修改当前 WP 范围外的文件或擅自改动旧 engine/story_server/admin 代码；
- 如发现契约冲突，先停止编码并指出冲突点，不要自行改签名；
- 完成后实际运行 WP-XX 的全部验收命令并汇报真实结果。
```
