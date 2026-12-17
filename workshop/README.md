# 创意工坊 · 本机组合、安装和发布

[独立资源站](../registry/README.md) 负责账号、分发与审核。工坊通过 Python 接口管理本地组合，与资源站共享 [清单与发行契约](../meanwhile/contracts/packaging.py) 和 [v2 编译校验](../registry/backend/worker.py)。使用组合无需启动资源站进程。当前 v2 宿主没有工坊 HTTP 路由，安装组合也不会创建或更改游戏工作区。

## 安装与验证

在仓库根目录使用 Python 3.13+、Rust、C++ 工具链和 libclang。以下命令将 Python 包和 `meanwhile_v2` 一起装入同一环境。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install '.[test]' ./native/v2/crates/py
.venv/bin/python -m pytest workshop
```

本机索引默认位于 `~/.local/share/meanwhile/workshop/index.sqlite`，可用 `STORY_WORKSHOP_HOME` 指定目录。首次试用建议指向新的临时目录。以下示例从仓库根运行，使用 `workshop.manager.database()` 打开索引。

## 离线导入与手动冲突处理

以下示例使用[五包测试资料](../registry/tests/fixtures/fantasy)，只生成预览和计划。

```python
from pathlib import Path
from workshop import local
from workshop.manager import database

files = Path('registry/tests/fixtures/fantasy').glob('*.yaml')
raw = [path.read_bytes().decode('utf-8') for path in sorted(files)]
with database() as manager:
    plan = local.preview(manager, None, profile_id='药铺', manifests=raw,
                         workspace=[], decisions={}, exclude=[])
    print(plan)
```

1. 提供完整 `meanwhile.package/2` 清单及其依赖。使用 `workspace` 选择本机包时，第二个参数传入返回 `(包名到原文的映射, 修订号)` 的快照函数，确认时传同一函数。更新已有本地组合需传 `base_lock`。
2. 检查 `errors`、`conflicts` 和 `bindings`。用 `decisions` 指定冲突 ID 到选项 ID 的映射，用 `exclude` 指定要停用的根包键或原文 SHA-256，重新预览。停用根包不会删除其他根包仍依赖的内容。
3. 同资源 UUID 同版本不同定义须排除冲突来源。不同版本只有全部声明 `parallel` 且能隔离时才支持并存。显式声明 `accepts` 的简单数据可以选择兼容修订。选择绑定到具体来源，修订改变后须重新确认。
4. 核对计划且 `ready` 为真后，在 `with database() as manager` 中调用 `manager.apply(plan['plan_id'])`。用回执的 `lock_id` 和 `manager.manifests('药铺', lock_id)` 读取装配结果。每次打开都从缓存原文重新核对依赖、修订和编译结果，原始资料保持不变。

未执行计划有效期 30 分钟。重复确认同一计划复用回执。每个组合最多 64 个包、合计 16 MiB，单包 2 MiB。发布和安装均检查精确版本、包 UUID、资源修订和原文 SHA-256。蓝图编译使用版本的主版本号。示例中的 `human` 和 `life` 仅按已知摘要作为静态资料接受，不执行其中的旧程序。

## 接入自己的资源站

基址不加 `/v1`。别名由小写字母开头，只含小写字母、数字和下划线，最长 64 字符。只接受 HTTPS，回环开发地址允许 HTTP。仅连接显式配置的地址，不跟随重定向。环境源只读，优先于同名本机源。令牌只给对应的环境源使用，更换地址时同时核对令牌。公开读取无需令牌，发布使用最小权限的普通站点令牌。

```sh
export STORY_REGISTRIES='{"community":"https://packages.example.org","dev":"http://127.0.0.1:8041"}'
export STORY_REGISTRY_TOKEN_COMMUNITY="$MY_PUBLISH_TOKEN"
```

Windows PowerShell 可用 `$env:STORY_REGISTRIES = '{"dev":"http://127.0.0.1:8041"}'` 连接 [Docker Desktop 示例](../registry/README.md#windows-docker-desktop)。

```python
from workshop.locks import registry
from workshop.manager import database

with database() as manager:
    print(manager.profiles())
    print(registry('dev').identity())
    print(registry('dev').search('林间药铺', None))
```

`manager.change_source(name, expected_url, url)` 修改匿名本机源。新增时 `expected_url` 为 `None`，删除时 `url` 为 `None`。改址或移除不改变既有锁，重新联网会核对地址和站点身份。

## 安装、分享与更新

在 `database()` 上下文中预览安装，例如 `manager.plan('install', '雾松谷', 'community', ['alice/fantasy@1.0.0', 'dev:bob/extra@2.0.0'], {'life': 'dev'})`。核对来源、许可、版本、签名和缓存状态后调用 `manager.apply(plan_id)`。更新时提交完整根包列表，省略的旧根包会移除。

- 根包坐标可带源前缀。依赖默认随声明它的包走，`overrides` 对指定包的依赖边生效，作者、精确版本和摘要仍须匹配。拒绝未使用的覆盖、循环、版本冲突或同名异文。安装和更新联网复核可用性，不能用缓存绕过下架。
- `manager.export(profile_id, lock_id)` 导出 `meanwhile.lock/2`，包含源别名、站点指纹、根包、覆盖及精确依赖，无令牌、URL、路径、简介或包原文。接收端需独立核对站点，配置同名源，再用 `manager.preview_import(profile_id, document)` 复核整个依赖图。
- `manager.updates(profile_id, lock_id)` 按三段整数版本查找各根包可用更新，返回完整建议列表。用原来的源和覆盖重新预览。变更默认站点需新建组合。
- `manager.plan('rollback', profile_id)` 离线预览回滚，无法获知新的撤销。`manager.plan('remove', profile_id)` 预览卸载。确认后在同一事务更新索引和回执，保留各组合当前版、上一版及其共享缓存，清理无引用的锁和原文。

## 原站不可用时

用 `workshop.transfer.export(manager.current_lock(profile_id, lock_id))` 导出 `meanwhile.transfer/1`，仅包含已安装远程发行物的精确依赖、公开签名、许可与校验信息，不含站点身份或 URL。请独立核对来源、作者和许可。

`workshop.transfer.preview(manager, profile_id, document, mirror=None)` 使用新组合名，预览不联网。确认时从缓存、[明确配置的节点](SWARM.md)或指定镜像取件。`@peer` 组合不绑定原站，不能自动在线升级。已装远程组合缺原文时，可用 `manager.repair(profile_id, lock_id)` 从获准节点修复，复核签名、完整装配和当前锁，锁 ID 保持不变。下载不做种。

## 作者签名和发布

只共享有权分发的资料。清单原文包含注释、隐藏资料和剧透。UTF-8 字节、换行和注释都计入原文 SHA-256。按依赖顺序发布，每条直接依赖默认绑定同一作者，跨作者时用 `bindings` 指定。只在可信离线终端使用[密钥工具](KEYS.md)，勿向站点提交私钥、口令或恢复密钥。

1. 调用 `manager.preview_publish(sources, revision, source=..., namespace=..., id=..., license=..., rating=..., description=..., bindings=...)`。预览只向站点查询身份和依赖元数据。整合包改用 `manager.preview_bundle`，要求所有包来自目标站点，且整合包运行名与锁内包名不冲突。同一工坊内同名整合包跨版本复用 UUID。
2. 核对 `raw` 和 `release` 后可离线签署。`manager.attach(plan_id, attestations)` 产生附加公开授权历史和声明的新计划，原计划仍未签名。核对后用 `manager.publish(plan_id, snapshot)` 确认。计划 UUID 同时是远端 `request_id`，断线先查 `manager.operation(plan_id)` 和站点提交记录。`pending` 表示待审。已发布版本不能覆盖。
3. `manager.profiles()` 展示 `unsigned`、`untrusted`、`trusted`、`blocked` 状态。上传账号不证明作者身份。核实初始公钥后用 `workshop.trust.pin(manager, package_id, issuer, basis)` 绑定，`basis` 记录核对依据。`workshop.trust.update_history(manager.db, issuer, history)` 更新完整授权历史。分叉须线下核实，离线核验无法获知新撤销。

## 个人索引

嵌入宿主在认证后用 `workshop.storage.personal(PersonalScope(...))` 包围整个请求，包括 `database()` 和 `profile_manifests()` 的生命周期。宿主提供独立用户根目录、部署 ID、用户 ID、凭据类型、权限版本 `epoch`、配额预留与发布保护上下文，以及包含 `workshop` 的功能集合。只接受 `session` 或 `manage`。宿主负责校验凭据与目录归属，并在发布保护中复核权限。权限版本变化后原计划失效。

个人模式只允许离线数据，禁用资源站、镜像、工作目录取包和节点下载。未绑定身份时使用独立本机索引，多用户宿主不得将认证失败的请求转入独立模式。
