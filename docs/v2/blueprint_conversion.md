# 离线转换蓝图锁格式

**前提：输入锁必须能由当前编译器复核。** 这是存储格式转换，不是编译摘要迁移。使用旧表达式文本摘要的 `config/3` 或 `config/4` 不能通过 `expr-ast/v1` 核验，请保留匹配版本。转换工具不会替换历史文档、回执或锁中的摘要来绕过检查。

[`tools.v2_blueprint_upgrade`](../../tools/v2_blueprint_upgrade.py) 将已停写的 `config/3` 工作区及其冷归档一起转换到 `config/4`，发布到一个新目录。支持 Linux 上由 `LocalWorkspaces` 管理的 SQLite 和 BlobDB。可指定单个账号目录或包含多个账号散列目录的数据根。一个目录内可以有两种后端，已是 `config/4` 的工作区也会校验并随目录保留。

转换保留账号、工作区实例、`approval.key`、导入来源、桥和绑定键。它不切换服务、不替换资源库、不执行蓝图升级、不增加修订。只需换后端或备份单个库时见[单库导出与恢复](#单库导出与恢复)。

## 准备封闭副本

1. 按[根目录说明](../../README.md)准备与当前代码一致的 Python 宿主、`meanwhile_v2` 扩展、Rust 工具链和 `zstd`。以下命令在仓库根目录运行。先备齐 Cargo 依赖，工具运行时使用 `--locked --offline` 构建私有助手。
2. 停止所有相关服务、任务和 CLI，处理挂起请求，正常关闭数据库。使用独立、可信的完整备份，保留原程序和原目录。不要手工删除 `store-wal`、`store-shm` 或 `store-journal`。遇到这些文件时用原版恢复、正常关闭后重新备份。工具拒绝链接、特殊文件、活动写锁、异常目录结构和缺失的存储。
3. 在备份旁和输出目录的父目录预留私有临时空间。检查也会复制整个目录、重建并重开库、解压和验证归档。输出父目录须已存在，输出目录必须位于输入之外且尚不存在。报告也要保存在输入之外。
4. 若有 `config/2`、旧编号或需要修复的索引声明，先执行[索引兼容性检查](index_migration.md)，用原迁移工具取得通过检查的 `config/3` 副本，再将该副本作为本次输入。若已有 `config/3` 且只是使用旧版全文倒排或有序索引布局，直接运行下面的 `v2_blueprint_upgrade check`。旧格式与新版文档索引不能混用。v1 不受支持。

```sh
. .venv/bin/activate
cargo build --locked --manifest-path native/v2/Cargo.toml -p meanwhile-py \
  --bin v2-index-upgrade --bin v2-blueprint-upgrade
python -m tools.v2_blueprint_upgrade check --root /srv/backup/v2
```

## 核对并发布

`check` 在临时目录执行完整转换，退出时清理。`ready=true` 且 `migration_needed=true` 表示试转换通过，退出码为 `1`，报告含 `confirmation`。无需转换时退出码为 `0`，没有确认摘要。检查或迁移失败返回 `2`。完整报告按 `targets[].path` 定位工作区，`converted` 标明该项是否进行了格式转换。`history.store` 和 `history.archives` 分别列出主库和各归档的修订数、分支数及锁数量。转换项还列出回执数和发件箱行数。报告不含蓝图正文、绑定内容或实例密钥。

核对后把 `check` 返回的完整摘要传给 `--confirm`。摘要绑定输入路径、目录内容和检查结果，只用于检测变化。`migrate` 重新执行转换、核验摘要及源目录，最后通过 Linux 的 `RENAME_NOREPLACE` 一次发布整个目录。已有目标即使为空也不会被覆盖。

```sh
python -m tools.v2_blueprint_upgrade migrate --root /srv/backup/v2 \
  --confirm 'sha256:替换为上一步返回的完整摘要' --output /srv/staging/v2-new
python -m tools.v2_blueprint_upgrade check --root /srv/staging/v2-new
python -m tools.v2_index_upgrade check --root /srv/staging/v2-new
```

迁移成功返回 `0` 和 `published`。后两次检查都应返回 `ready=true`、`migration_needed=false`。失败后先检查目录现状，尤其是重命名之后的磁盘同步失败，此时输出可能已经存在。不要覆盖或合并失败输出。切换前复核部署配额、历史查询、旧请求重试和归档恢复。停止旧实例，清理缓存和未提交审批，切换到验证过的新目录。**不要同时启动两个拥有相同实例密钥的副本。** 回退时停服并切回配套的旧目录与旧程序。新写入不会自动回流。

## 保留和核验的内容

- `manifest.json` 继续保存原始 `docs` 及其顺序。原清单未记录玩家选择的根包，因此全部包 ID 按字典序写入 `roots`，并写入 `roots_origin=legacy_preserved`。空包集合写为 `roots=[]`。缺少 `roots` 或 `StoreOptions.roots=None` 表示旧格式。
- [原生助手](../../native/v2/crates/py/src/bin/v2-blueprint-upgrade.rs) 用原始文档编译，保持组件编号、布局和 `pack_digest`。锁内按包 ID 排序，每份文档直接从原始 JSON 值规范化，不补写类型默认值。新修订的实际蓝图由修订锁决定，打开库始终提供创世清单。
- 遇到使用旧索引布局的 `config/3` 修订时，转换器按旧类型逐页校验地址和内容摘要，再从原实体字段重建有序索引和检索文档，不从词频猜测正文。原回执和历史发件箱保持不变。任意一页无法校验都会中止转换。更换检索引擎后，召回结果与排序可能改变，切换前请抽查重要查询。
- 原生转换检查格式、原包和桥，冷重开后逐修订核验根、图页和撤销链，并比较目录、回执与发件箱。保留稀疏修订号、标签、活跃分支、旧索引迁移标记和导入基线。宿主重新打开输出，验证声明的绑定，并按各分支祖先链检查历史锁。每份旧归档先按原单锁解包，独立转换、重新归档，再恢复到临时库核验。任一失败都阻止整批发布。

## 单库导出与恢复

[`tools.convert_world_store`](../../tools/convert_world_store.py) 保持原格式，支持 SQLite 与 BlobDB 互换。两次都传原工作区的创世清单，包括 `docs`、`roots`、桥和绑定键。`config/4` 归档含历史蓝图和私有世界数据。另行保护原清单、账号及实例密钥。将下方路径换成已关闭副本的实际路径。

```sh
python -m tools.convert_world_store /srv/backup/workspace/store /srv/export/world.sqlite.zst \
  --options /srv/backup/workspace/manifest.json
python -m tools.convert_world_store /srv/export/world.sqlite.zst /srv/staging/restored.blobdb \
  --options /srv/backup/workspace/manifest.json --expect-digest '替换为上一步输出的十六进制摘要'
```

回归测试使用临时合成工作区和历史测试样本，运行 `python -m pytest -q tools/test_v2_blueprint_upgrade.py tools/test_v2_index_upgrade.py tools/test_v2_adjacency_upgrade.py tools/test_convert_world_store.py tools/test_blob_conversion.py`。
