# v2 索引兼容性检查与副本迁移

适用于 `LocalWorkspaces` 管理的 v2 目录，包括离线 CLI、本机工作台、服务器和随工作区保存的归档。旧编号和邻接修复仅支持 SQLite。当前 BlobDB 和 `config/4` 工作区可随目录检查，`config/4` 按修订核验历史锁，不执行旧索引修复。通过检查的 `config/3` 如需启用蓝图变更，再按[离线转换蓝图锁格式](blueprint_conversion.md)操作。针对[复审第三个 P1](implementation_reaudit.md)，测试样本由 `c68f2c3` 和 `5200303` 的实际宿主与扩展生成。v1、独立 BlobDB、外部搜索服务及任意手工拼装的数据库不在工具支持范围内。

## 升级前准备

1. 在新版本代码目录按[根 README](../../README.md)准备独立的 Python 环境、Rust 工具链和依赖，安装与目标代码一致的 `meanwhile_v2`，有归档时需要 `zstd`。保留旧版服务和扩展。先在联网的构建环境执行下方的 Cargo 命令，准备好依赖缓存。检查和迁移通过 Cargo 的 `--locked --offline` 运行本机工具，不连接服务。
2. 停止所有使用这个目录的服务、CLI 和任务，处理完挂起请求，正常关闭数据库。备份完整目录、配套默认蓝图和旧程序。只在受信任的封闭副本上操作。发现 `store-wal`、`store-shm` 或 `store-journal` 时，用原版程序正常恢复并关闭，再重新备份。**不要手工删除这些文件**。
3. 准备私有临时空间及一个尚不存在的输出目录，输出的父目录须存在。检查会复制数据库，试迁移会额外生成新库，归档还会解压、重建、压缩并再次恢复验证。大工作区的耗时取决于所有历史修订的图规模总和。迁移离线运行，切换前自行核对新目录实际占用和部署配额。

```sh
. .venv/bin/activate
cargo build --locked --manifest-path native/v2/Cargo.toml -p meanwhile-py --bin v2-index-upgrade
python -m tools.v2_index_upgrade check --packs /srv/backup/packs
python -m tools.v2_index_upgrade check --root /srv/backup/v2
```

`--root` 显式指定一个完整的数据根目录或单个账号目录，后者直接包含 `workspaces/` 或 `library.json`。每个部署、离线目录分别运行。多账号报告用相对路径中的账号目录散列定位，工作区另列出 `workspace` 原名。完整目录迁移会原样复制账号凭据文件和工作区实例密钥，保护备份、报告和输出目录。拒绝符号链接、硬链接及无法识别的目录项。不要把方案、输出或报告写入输入目录。

`--packs` 单独检查默认资源树中的 `*/*/blueprint.mw` 和 `*/*/blueprint.yaml`。默认资源由部署方另行审阅、发布，在切换前对准备启用的资源树再检查一次。工具不会改共享蓝图。账号的 `library.json` 和各 `manifest.json` 中的 `docs` 各自检查，更新资源库无法修好已锁定的工作区。

## 阅读报告并审定变更

`targets` 逐项给出路径、包名、`plan_key`、问题 `issues` 和历史核验结果 `history`。查看 `span.pack_id`、`span.rule`、`message` 和 `original` 定位声明。检查使用编译器展开的表达式，能发现经谓词间接读取的依赖。正常编译、新建工作区、资源库编辑始终应用严格规则。

| 检查结果 | 需要的处理 |
| --- | --- |
| `indexes.NAME.where` 引用其他组件，如 `not has(node, Off)` | 逐个给出只读当前行的替代表达式。若目标组件没有等价字段，先评估业务含义。 |
| `indexes.NAME.where` 读取引用字段，包括可选值和列表内的引用，或读取未绑定槽 | 替换为只读本行非引用字段的有效布尔表达式。 |
| `search_indexes.NAME` 与同包有序索引重名 | 为全文索引指定未占用的局部名。工具依据原依赖解析更新 `queries`、`views` 中的 `text_search`、`semantic_search`，保留有序索引及其调用。若重命名导致其他调用改指，迁移失败。 |
| `issues` 为空，`legacy=true` | 即使蓝图可编译，[组件编号及包摘要](component_ids.md)也可能已变化。无需改蓝图，仍要执行副本迁移。 |
| `format` 为 `config/2` | 图存储格式和组件编号分别检查。迁移将旧邻接布局转为 `config/3`，从实体重建有序索引和全文检索文档，保留原始回执和审计数据。 |
| `error` | 核对包依赖、编译失败位置、工作区锁、归档或存储完整性。先解决错误再试。不要直接替换锁摘要或删除历史页。 |

方案是一个 JSON 对象。每个键取自报告的 `plan_key`，对应一整组文档的摘要。同一组完全相同的文档共用一项，库和锁的文档集不同就分别填写。只列出需修改的组，所有问题都要有明确处理，多余项也会被拒绝。下面假设 `lab.idx` 同时有两种非法过滤器和同名索引，`Data` 已有布尔字段 `active`。将示例键换成实际值。

```json
{
  "sha256:替换为报告中的完整摘要": {
    "filters": {
      "lab.idx.live": "active",
      "lab.idx.refs": "true"
    },
    "rename_search": {"lab.idx.live": "words"}
  }
}
```

**示例会改变查询语义。** `"true"` 将所有目标行纳入索引。`active` 与 `not has(node, Off)` 是否等价由业务方判断。新规则也用于旧修订，可能改变视图结果和后续调度。全文索引按声明的分析器重建。工具不新增字段、不推断值、不删索引，也不替换已有包版本、动作或业务规则。需要改组件或补历史数据才能表达原意时，保留旧版服务与原始快照，另行设计业务迁移。

## 试迁移、发布与回退

```sh
python -m tools.v2_index_upgrade check --root /srv/backup/v2 --plan /srv/review/plan.json
python -m tools.v2_index_upgrade migrate --root /srv/backup/v2 --plan /srv/review/plan.json \
  --confirm 'sha256:替换为上一步返回的confirmation' --output /srv/staging/v2-new
python -m tools.v2_index_upgrade check --root /srv/staging/v2-new
```

无蓝图修复时两条命令均可省略 `--plan`。`check` 对已有方案的目标执行完整试迁移，只使用临时文件。`ready=true` 且 `migration_needed=true` 时会给出 `confirmation`。核对全部目标、过滤器、索引名、分支头和回执数量后，再显式传入该摘要。它用于检测路径、原始文件、方案或报告变化，不提供身份认证。输入变更后重新检查。`migrate` 在目标同级暂存，使用目标 Python 宿主重新打开并比较分支头，全部成功才重命名发布。只在看到 `published` 后使用输出。失败保留输入，不覆盖已有输出。

检查退出码 `0` 表示无需迁移或指定方案已通过试迁移，`1` 表示未提供方案时发现迁移需求或仍需处理，`2` 表示输入、工具、核验或确认错误。迁移退出码 `0` 表示已发布，`1` 表示未发布，`2` 表示失败。最终检查应看到 `migration_needed=false`、`ready=true`。用新环境核对代表性历史查询、分支、权限和归档，再停机切换根目录。保留原版快照和对应程序。回退时停止新实例并切回配套旧版和旧目录。切换后写入的新修订不会自动回流。

## 历史与幂等边界

- 工具用原文档的规范字节和依赖顺序重算旧锁，核对桥和组件模式，逐修订校验根和可达内容页。旧锁升级时按全限定组件名映射旧编号，重建节点、边、邻接、有序及全文索引。索引计算复用提交时的 VM、排序键及分析器，覆盖初始化、分叉、撤销和非当前分支上的历史，未重放业务动作。
- 新库关闭重开后检查修订根、父关系、撤销目标、活动分支、分支头、标签、节点与边的身份、代次、端点、字段、原审计数据和收件箱。核对完整解码的回执与历史发件箱摘要。归档必须匹配原锁，随工作区一起迁移。不会发布新修订、回执、发件箱事件或 SSE。该校验不能证明新旧过滤条件业务等价，也不能凭空恢复源库已经丢失的信息。
- 旧回执保留原请求摘要和内容，迁移在对应修订的保留审计键 `meanwhile/migration/indexes-v1/receipt` 记录原锁和编号映射。重试仍需通过当前权限检查，按原编号核验请求摘要，包括授权版本、遮蔽字段、临时组件、分支、预期修订、预算和命令。使用目标编译结果更新外部适配器的数字组件 ID，切勿继续套用旧数字。授权版本变化仍可能导致 `IDEMPOTENCY_CONFLICT`。
- 历史发件箱保留当时的索引名与载荷。外部搜索副本需要按新快照重建，再从原发件箱末尾继续消费。视图版本和作用域散列可能变化，清理缓存、旧审批草稿及续算状态。保留原实例身份和来源记录，不同时启动两份副本。

跨版本回归见 [tools/test_v2_index_upgrade.py](../../tools/test_v2_index_upgrade.py)。执行 `python -m pytest -q tools/test_v2_index_upgrade.py` 和 `cargo test --locked --workspace --manifest-path native/v2/Cargo.toml`。测试仅在临时目录解包合成数据。
