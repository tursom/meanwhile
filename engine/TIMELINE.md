# Native 时间线与停机迁移

CLI、常驻服务和管理台通过 `story.database()` 打开同一种存档。`NativeDB` 提供调用方事务，`timeline` 做版本、分支和历史投影，`blocks.View` 提供只读、分观察者的逻辑视图。写入只能通过 Rust WorldStore；数据库不再有 `nodes.snapshot`、`turn_receipts` 等 SQL 表，也没有旧格式读取分支。

## 存储契约

- SQLite 的 `application_id=0x4d574c44`、`user_version=1` 与逻辑世界的 `schema_version=14` 是三件事。禁止靠改 PRAGMA 转换存档。
- `records` 存放目录、内容块、历史节点和请求回执。每个节点有世界、私有数据和摘要三个根，节点读取不依赖父链回放。内容块有类型、长度和校验，写时复制共享未变子树。具体格式见 [Native](../native/README.md)。
- 预演在内存覆盖层执行，不发布节点、分支、回执或模型答复。普通回合、独立时钟、管理操作共用历史，只有普通回合增加玩家回合号。
- HTTP 的 `snapshot` / `stage` 在读取开始时固定目录值和 SQLite 已提交记录的最大 `rowid`。除目录以外，节点、内容块和回执只追加，后续读取仅看固定范围及本次写集。写集发布时在 `BEGIN IMMEDIATE` 中复核两者，失败则整个丢弃。`rowid` 只是这个后端在单次请求里的可见性边界，不是节点 ID。禁止运行中直接改表、删除记录或执行 `VACUUM`。CLI 和文件维护仍使用显式事务。
- 服务端按存档身份、分支、头和修订校验；CLI 还受本地 checkout 影响。撤销不删除历史或成功回执。重新生成在同一事务内从父节点分支；发布失败连新建分支一起回滚。复制只携带指定节点的祖先、私有记录和偏好，保留原节点编号，重建身份，不转移授权或回执。
- 绑定执行冻结输入后结束读事务，模型调用不持写锁。正式发布前复查存档文件身份、节点、修订和权限。重放绑定回执检查原结果节点的授权。
- `timeline.reader` 当前会解码完整逻辑状态及私有记录。`View.window` 的可见性不等于存储局部性。不要向非受信调用者返回 `World`、`Candidate`、完整私有树或块地址。

## 离线迁移

1. 准备旧发行物、旧 Python 环境和新发行物的独立环境。停止所有 CLI、Web、后台写入和维护任务。备份整个存档目录、CURRENT、服务端配置、绑定及归属数据，并核对可恢复性。离线阶段不要让新旧进程同时访问存档。
2. 在受限目录复制每个旧库。冷档先用旧发行物在副本上解档；有 WAL 或旁文件的库先用旧发行物完成一致性备份。导出要求独立 v14/12 热库，更早的版本应先使用相应历史发行物完成升级。
3. 将 `tools/export_native.py` 放到**冻结的旧仓库**的 `tools/` 下，使用旧版引擎执行导出。可一并放入 `frozen_export_tests.py` 和 `check_native_transfer.py` 运行合成测试。导出器不能在新引擎上读取旧库。JSONL 包含私密数据和逐节点的完整世界，必须限制访问并预留磁盘。

```sh
umask 077
"$OLD/engine/.venv/bin/python" -B "$OLD/tools/export_native.py" "$WORK/slot.sqlite" "$WORK/slot.jsonl"
"$NEW/native/target/release/world-store" import "$STAGE/slot.sqlite" "$WORK/slot.jsonl"
```

4. 每个目标必须是新路径，失败后隔离失败产物，不覆盖旧档。核对原始身份、分支和修订、活动引用、标签、历史及脱离分支节点、私有经历和待办、偏好、已提交请求的原始回执。确认新库可重开并在另一个测试副本上预演与续玩。程序清单及锁定制品必须经部署方验证和授权，不能以未绑定回合代替。任何失败都中止整批切换。
5. 按清单恢复原来的冷热状态，核对 CURRENT 和所有文件名。停机状态下用已验收的整套目录、服务程序及扩展一起切换，保留只读备份。重新发起 context、预演和创世确认；不要延用旧版版本号、游标和审批摘要。全量只读验收通过才放开写入。
6. 开放写入前若验收失败，回退完整旧发行物、虚拟环境、存档目录和服务配置。开放写入后不能直接覆盖新进度；先停写并保存两套数据，再单独处理新增历史。

## 验收

用 `engine/.venv/bin/python -B -m unittest discover -s engine` 验证运行时，用 `PYTHONPATH=engine engine/.venv/bin/python -B -m unittest discover -s native/tests` 验证宿主。`tools/check_native_transfer.py` 只用于旧发行物中的临时合成档，不代替实际逐档验收。
