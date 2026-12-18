# ADJ-03 离线升级 `config/2` 工作区

正常打开和归档恢复不接受 `config/2`。不要直接改配置键，旧作用域的字段、摘要和邻接页都需要转换。归档外层仍为 `meanwhile.store/2`。转换到 `config/3` 后可继续[离线转换蓝图锁](blueprint_conversion.md)。即使组件编号相同，使用旧表达式文本摘要的锁也不等于 `expr-ast/v1`；工具报告 `VERSION_CONFLICT` 时应保留原版，不得改写摘要。

1. 停止写入并关闭所有句柄，备份完整目录和配套旧程序。准备一份独立的 v2 SQLite 部署或账号目录副本，包含原工作区清单、实例密钥、库和归档。如有 WAL、SHM 或 journal 残留，先用原版本完成检查点并正常关闭，勿直接删除旁文件。
2. 在仓库根目录按 [安装说明](../../README.md) 构建当前 Python 扩展，准备 `zstd` 和 Cargo 离线依赖。在私有目录预留暂存及输出空间。下例中的 `snapshot` 是已关闭的副本，`upgraded` 必须不存在且位于输入目录之外。

```sh
python -m tools.v2_index_upgrade check --root /private/snapshot
```

检查 `targets[].history.store` 和 `archives` 的 `format`、分支头、修订与回执数。`legacy` 指旧 pack 锁。即使 `legacy=false`，`format="config/2"` 仍需升级。同 pack 无需修复计划，保留审计、收件箱和回执，从图数据重建双向邻接、有序索引和检索文档。检查会在临时副本演练并冷读核验全部历史。

无计划检查发现待迁移项时退出码为 1。只有 `ready=true` 且提供 `confirmation` 才可发布。存在旧索引诊断时，按报告里的 `plan_key` 准备 JSON 修复计划，值为 `filters` 和 `rename_search` 映射，键为限定索引名。检查和迁移都加同一 `--plan`。遇到损坏或锁不符时停止，核对备份和清单。

```sh
python -m tools.v2_index_upgrade migrate --root /private/snapshot \
  --output /private/upgraded --confirm '<本次检查返回的 confirmation>'
python -m tools.v2_index_upgrade check --root /private/upgraded
```

核对 `published` 路径和复检的 `migration_needed=false`，抽查历史查询及归档恢复后再切换服务目录。输入或计划变化需重新检查。保留原目录供旧程序回退，切换后的新增写入不会同步回旧库。
