# Meanwhile Workshop · 独立资源服务器

在仓库根目录执行下列命令。FastAPI 入口 `registry.backend.main:app`，网站和 API 共用一个源。只分发单个 UTF-8 `package.yaml`，不连接游戏管理服务、不读取玩家存档或本地创作目录。网站是原生模块，无 Node 构建或外部 CDN。图标来自 lucide-static 1.91.0，见 [LICENSE](frontend/icons/LICENSE)。

## Windows Docker Desktop

请启用 Docker Desktop 的 **Linux 容器**，使用支持 `up --wait` 的 Compose v2 和 BuildKit。镜像构建时编译 `meanwhile_v2`，首次构建需要下载 Rust 依赖并编译 RocksDB。运行容器无需特权模式。只连接已有资源站时无需安装 Docker。

在独立的 PowerShell 5.1 / 7 窗口进入仓库根目录，确认 `docker info --format '{{.OSType}}'` 输出 `linux`。以下示例使用新项目 `meanwhile-demo` 和空闲的本机端口 `8041`。**只在首次建站时**生成两个独立密钥；已有站点应从安全存储载入原值，尤其不要为已有数据库卷重新生成密码。

```powershell
function New-RegistrySecret {
    $bytes = [byte[]]::new(32)
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
}
$env:REGISTRY_DB_PASSWORD = New-RegistrySecret
$env:REGISTRY_ADMIN_TOKEN = New-RegistrySecret
```

妥善保管密钥，`$env:` 只在本窗口及其子进程中生效。以下命令在同一窗口逐条执行，遇错先停止。`config -q` 只校验，避免打印含凭据的配置。

```powershell
$env:REGISTRY_PORT = '8041'
docker compose -p meanwhile-demo -f .\registry\compose.yaml config -q
docker compose -p meanwhile-demo -f .\registry\compose.yaml up -d --build --wait
docker compose -p meanwhile-demo -f .\registry\compose.yaml ps
Invoke-RestMethod -Uri 'http://127.0.0.1:8041/v1/info'
```

确认返回 `site_id` 和 `protocol` 后打开 <http://127.0.0.1:8041/>。使用站点管理员令牌登录，按需给作者签发普通令牌。在另一窗口按[工坊配置](../workshop/README.md#接入自己的资源站)接入。端口有变时同步调整检查地址和工坊源地址。结束演示时在原窗口运行 `docker compose -p meanwhile-demo -f .\registry\compose.yaml down`，保留 PostgreSQL 卷。下次使用相同项目名和密钥。

## 本机 SQLite 演示

建议使用 Linux、Python 3.13+、Rust、C++ 工具链和 libclang。`registry/requirements.txt` 从仓库根目录安装主项目、`./native/v2/crates/py` 和 `./native/v2/crates/compiler`。发布校验使用 `python -I` 隔离进程，必须在运行服务的同一虚拟环境中安装三者。升级契约、SDK 或原生代码后重新安装。

```bash
python3 -m venv registry/.venv
registry/.venv/bin/python -m pip install -r registry/requirements.txt
registry/.venv/bin/python -I -c 'import meanwhile.contracts.packaging, meanwhile.sdk, meanwhile_v2'

export REGISTRY_ADMIN_TOKEN="$(openssl rand -hex 32)"
demo=$(mktemp -d)
export REGISTRY_DATABASE_URL="sqlite:///$demo/registry.sqlite"
export REGISTRY_REQUIRE_REVIEW=0 REGISTRY_PRIVATE=0
registry/.venv/bin/python -B -m uvicorn registry.backend.main:app --host 127.0.0.1 --port 8041
```

打开 <http://127.0.0.1:8041/>。使用本机终端中的管理员令牌登录本站；不要把它发给其他人或放进 URL。可在「令牌」为 `alice` 创建所有者或发布令牌。发布页选择单个文件，预览将上传该文件供解析；核对原文、授权和每条依赖的作者与原文摘要，确认后才提交。发布后无法覆盖，含注释、隐藏资料的原文均可下载。浏览器发布需 localhost、127.0.0.1 或 HTTPS 安全上下文。令牌只在页面内存使用，刷新后重新登录。

先用自有资料测试。获授权后，可按 `human → narrative → shared → life → fantasy` 顺序试发[五个示例包](tests/fixtures/fantasy)，搜索「林间药铺」。本机搜索、组合和安装见[工坊](../workshop/README.md)。Ctrl+C 停止，复用同一路径即可保留站点 UUID 与历史。清理演示时只移除本次临时目录。

| 环境变量 | 行为 |
| --- | --- |
| `REGISTRY_DATABASE_URL` | 默认 `registry/registry.sqlite3`。支持 `sqlite:////绝对路径`、`postgres://`、`postgresql://`、`postgresql+psycopg://`。SQLite 仅推荐本机文件库。 |
| `REGISTRY_ADMIN_TOKEN` | 站点管理员，可代发、管理邀请、处理审核和举报、设置站点策略。不设时禁用此身份；不会生成默认口令。 |
| `REGISTRY_REQUIRE_REVIEW` | `0` 默认策略可直发；`1` 所有新稿含管理员稿件都须审核。策略只能收紧此限制，切换时不改变已提交稿件。 |
| `REGISTRY_PRIVATE` | `0` 默认匿名搜索、查版本、下载；`1` 整站资源要求登录。站点身份与静态登录界面仍可读。 |

## PostgreSQL Compose

```bash
export REGISTRY_DB_PASSWORD="$(openssl rand -hex 32)"
export REGISTRY_ADMIN_TOKEN="$(openssl rand -hex 32)"
export REGISTRY_REQUIRE_REVIEW=1 REGISTRY_PRIVATE=0
docker compose -f registry/compose.yaml config -q
docker compose -f registry/compose.yaml up -d --build
docker compose -f registry/compose.yaml ps
curl -fsS http://127.0.0.1:8041/v1/info
# 停止并保留数据库卷
docker compose -f registry/compose.yaml down
```

只在首次部署生成密钥，保存到受保护的环境文件或密钥系统。数据库密码使用随机十六进制，避免连接 URL 转义问题。已有卷的 PostgreSQL 密码不会随 Compose 环境变量自动更改。管理员令牌轮换后重建应用容器，其他令牌单独撤销。数据库不映射宿主端口，应用默认绑定回环 `REGISTRY_PORT=8041`。构建上下文为仓库根，`Dockerfile.dockerignore` 仅放行站点代码、静态文件、依赖清单、`meanwhile` Python 源码和 `native/v2` 构建输入。最终镜像只安装生成的 wheel 和站点文件，无玩家目录挂载。

公网需在前端代理终止 HTTPS、按真实来源限频、限制连接与请求体、设置上传超时，并禁止记录请求原文、Authorization 和令牌响应。容器默认不信任转发头，应用按直接对端 IP 每进程每分钟限制 900 个读请求、90 个写请求；反代后同一代理共享额度。上线前按规模评估，限制并发与数据库权限。首次启动自动建表，使用专用空库；`create_all` 不代替升级迁移。备份整个数据库（含原文、审计、UUID 与令牌摘要），升级前验证恢复，不要将带相同站点身份的副本当作另一独立站点上线。

## 账号与社区

默认按邀请开放。设置 `REGISTRY_OPEN_SIGNUP=1` 允许新账号注册，密码登录和 OIDC 配置见 [ACCOUNTS.md](ACCOUNTS.md)。新版使用专用空库，会建立策略修订表和发行可见性字段；不支持直接复用旧库或在线转换旧包。

站内账号仅控制本站权限。获许可的转载者可以原样上传到自己的空间，保留包和资源 UUID，无需作者认证。账号和 UUID 不证明署名、许可或发行权，见[工坊签名说明](../workshop/README.md#作者签名和发布)。

资源详情支持收藏、订阅、评价、评论、回复和分享版本链接。社区页提供作者、动态、下载榜、评分榜及推荐，详见 [COMMUNITY.md](COMMUNITY.md)。下载统计是成功响应的清单请求数，包含查看原文和客户端安装，不是独立玩家数。

登录后从资源详情点「加入整合包」，在「整合包」中核对根包坐标，预览并发布。整合包对应 `kind: bundle`，必须 `resources: []` 并绑定至少一个可用的本站依赖。其他玩家按普通资源坐标安装整合包即可。跨站组合使用[工坊分享锁](../workshop/README.md#安装分享与更新)，不在站点转发原文。`GET /v1/packages` 支持 `kind=package|bundle`，用 `sort=version&namespace=...&id=...` 按数字版本降序分页获取仍可安装的版本。

## 可选 HTTPS 入口

只在独立部署主机操作。准备 DNS 和可用的 TCP 80/443，先按上节配置站点令牌、数据库密码，设置 `WORKSHOP_DOMAIN` 为本站实际域名（不含协议、路径和端口）。已有反代时不要启用这个覆盖文件。Caddy 只代理资源站，不代理游戏管理台。覆盖文件强制开启发布审核，注册仍须显式启用。

```sh
docker compose -f registry/compose.yaml -f registry/compose.public.yaml config -q
docker compose -f registry/compose.yaml -f registry/compose.public.yaml up -d --build
```

首次启动会申请证书；证书和数据库分别存储在持久卷中。按实际负载配置上游按 IP 限流；默认不信任代理传入的地址，代理后各用户共享应用层限额。先在测试域名验证 HTTPS、审核、注册策略与数据恢复，再开放真实用户访问。

## 客户端协议

写操作使用 `Authorization: Bearer <token>`，POST 仅接收 `application/json`。以下例子发布一个空组件；请求重试时保留相同的 `$payload`。换内容或修正已记录的失败须换 UUID。

```bash
base=http://127.0.0.1:8041/v1
auth="Authorization: Bearer $REGISTRY_ADMIN_TOKEN"
rid=$(python3 -c 'import uuid; print(uuid.uuid4())')
payload=$(printf '{"request_id":"%s","namespace":"demo","raw":"format: meanwhile.package/2\\npackage_id: 0194a72e-7c80-7b25-8c6e-5f1a3d927846\\nid: example\\nversion: 1.0.0\\nresources: []\\n","license":"CC0-1.0","rating":"general","description":"示例组件","requires":{}}' "$rid")
curl -fsS -H "$auth" -H 'Content-Type: application/json' -d "$payload" "$base/submissions"
curl -fsS -H "$auth" "$base/submissions/$rid"
curl -fsS "$base/packages?q=example&cursor="
curl -fsS "$base/packages/demo/example/versions/1.0.0/manifest"
```

| 路径（前缀 `/v1`） | 契约 |
| --- | --- |
| `GET /info` | `site_id`（持久 UUID）、`protocol:workshop.release/1`、`private`、`require_review`。 |
| `GET /admin/policy`、`POST /admin/policy/preview`、`PUT /admin/policy` | 管理员读取、只读预演、按预期修订号原子启用。见[站点策略 IR](POLICY_IR.md#管理-api)。 |
| `GET /packages` | `q` 匹配包或资源 UUID、运行时名、空间、简介、资源名称及标签（中文子串）；`tag`、`namespace`、`id`、`version`、`rating` 精确过滤，`limit` 默认 20、最多 50。返回 `{items:[release],next_cursor:string\|null}`，按发布时间倒序，翻页保留筛选条件并传 `cursor`。 |
| `GET /packages/{namespace}/{id}/versions/{version}` | 可公开时返回 `release`，含 `format,namespace,id,package_id,version,provides,sha256,digest,release_digest,license,rating,description,requires,dependency_ids,size,validator,status,installable,reason` 等。附加 `/manifest` 获取原始字节。策略隐藏返回 404；下架或阻断只保留状态、原因和不可安装标记，禁止下载。 |
| `POST /submissions/inspect` | `{namespace,raw}` 返回 `id,package_id,version,provides,requires,dependency_ids`，不入库、不替投稿人选绑定。 |
| `POST /submissions` | 见上例。返回 `{request_id,submission_id,status,release,url}`；`status` 为 `published` 或 `pending`，`url` 为固定版本相对路径，待审时尚不可访问。 |
| `GET /submissions/{request_id}`、`GET /submissions` | 本人当前进度、原因和历史，列表可传 `before=上页末条submission_id`。 |
| `GET /me`、`POST /tokens` | 查看当前身份；签发 `{"namespace":"alice","scope":"publish","days":30}`，有效 1 至 365 天，明文仅返回一次。 |
| `GET /tokens`、`DELETE /tokens/{id}` | 查看范围、到期时间与撤销状态，或撤销。列表可用 `before` 按 ID 向前翻页。 |
| `POST /reports` | 已登录用户举报 `{namespace,id,version,reason}`。 |
| `GET /moderation/queue`、`GET /moderation/submissions/{submission_id}` | 管理员查 `submissions` 和 `reports`（分别取最早 20 条，`after` 按对应 ID 向后翻页），审阅待审原文。 |
| `POST /moderation/decisions` | `{"action":"approve","submission_id":1}`；`reject` 同时提供 `reason`；`withdraw` 提供 `namespace,id,version,reason`；`resolve` 提供 `report_id,reason`。下架和举报结案独立。 |
| `GET /moderation/audit` | 管理员按时间倒序查看操作记录，使用 `before` 翻页。 |

`namespace` 和运行时名 `id` 均为 `[a-z][a-z0-9_]{0,63}`，版本为精确三段数字，最长 64 字符。许可非空、最长 128 字符；简介最长 4000 字符；分级为 `general`、`teen` 或 `mature`。投稿请求 `requires` 每项按 `"运行时名":{"namespace":"空间","version":"1.0.0","sha256":"64位小写十六进制"}` 绑定本站当前可见版本。同一个闭包同名包必须同空间、同版本、同摘要。

清单只接受 `format: meanwhile.package/2`，保留 `id,version,resources`，必填 `package_id`，可选展示名 `name`。清单 `requires` 为运行时名到精确版本的映射，非空时 `dependency_ids` 必须逐一绑定对应包 UUID。每个资源保留 `id,type,data`，另须 `resource_id,resource_version`，`coexistence` 可选 `parallel` 或 `singleton`（默认）。所有 UUID 采用小写标准带连字符形式。

`/info.protocol` 是传输协议，不是发行格式。发行文档为 `meanwhile.release/2`，必须有 `package_id` 和从原文重算的 `provides:[{id,resource_id,resource_version,definition_digest,coexistence}]`，空包为 `[]`。`sha256` 计算原文字节（含注释和换行），`digest` 为规范化清单的 SHA-256。本站 `release_digest` 对 `format,package_id,version,provides,size,sha256,license,requires` 对象的紧凑、按键排序、UTF-8 JSON 做 SHA-256（非 ASCII 不转义；此处 `requires` 为运行时名到依赖 `release_digest` 的映射）。镜像空间和审核状态不参与摘要。同包 UUID 同版本不同发行摘要返回 409，不覆盖原件。

## 运行保证与边界

- 管理员首次发令牌时可建立邀请账号；`owner` 可在本空间创建 `publish`、`read` 令牌，不能授予审核权。`read` 可举报但不能发布。数据库只存令牌摘要。`official`、`admin`、`registry`、`core` 仅管理员保留。管理员直接向空命名空间发布时该空间归站点，不再转让；代发前应先创建实际作者。所有者撤销后，已签发的其他令牌需分别撤销。
- 通过请求结构及授权检查的提交按 `(账号,request_id)` 固定请求摘要和首次回执，包含确定性校验失败。换内容返回 409；超时断线可查询或重放同一请求。审核结果另查当前进度。失败和驳回不占正式版本。已发布坐标与绑定不可变，已下架版本号也不能再用；审核批准时复查坐标及依赖可见性。下架在同一事务递归标记反向依赖，元数据保留 `withdrawn` 或 `blocked` 及原因，禁止下载；不影响已下载副本。
- 清单通过 `meanwhile.contracts.packaging.parse_manifest` 解析。校验进程只使用本次投稿和站内精确依赖闭包，由 `meanwhile_v2` 编译蓝图。整份蓝图使用唯一的 `core.Blueprint` 资源，`data` 放置 `meanwhile.blueprint/2` 文档，包名和依赖必须与清单一致，版本取主版本号。示例中 `human`、`life` 的程序只按已知规范摘要作为静态资料接收。
- 原文按 SHA-256 去重，依赖有版本外键。每包最多 2 MiB，闭包含根最多 64 包、16 MiB。投稿请求体上限 13 MiB。每个应用进程最多两个校验子进程，清空传入环境，墙钟超时 12 秒。Linux 下限制地址空间 512 MiB、CPU 软限制 8 秒。进程隔离不提供网络或文件系统沙箱，部署时不要挂载敏感目录。安装端仍须独立验包。
- 常见错误：401 无令牌或失效、403 无权限、404 不存在或未发布、409 版本/请求冲突、410 禁止下载、413 超限、422 校验失败、429 限流、503 校验服务不可用或站内数据异常。错误文本在 `detail`。支持[离线作者签名](../workshop/KEYS.md)、[独立审核和撤销](REVIEW.md)、[显式站间同步](SYNC.md)。下架不删除私人副本。

## 验证

```bash
registry/.venv/bin/python -m pip install -r registry/requirements-test.txt
registry/.venv/bin/python -B -m pytest -q registry/tests workshop tools/test_registry_v2.py
node --check registry/frontend/app.js
# 选做：已安装 Chromium 时可用 CHROMIUM 指向可执行文件
registry/.venv/bin/python -m pip install playwright
registry/.venv/bin/python -m playwright install chromium
registry/.venv/bin/python -B registry/tests/browser.py
```

默认测试各用临时 SQLite 文件，忽略部署数据库、令牌和审核设置。可显式传 `REGISTRY_TEST_POSTGRES_URL=postgresql://...` 指向专用测试库，按用例创建和移除随机 schema，勿指向生产库。五包测试仅读取仓库示例。浏览器测试临时绑定随机回环端口，覆盖登录、发布、审核、正文转义和下载字节，结束关闭服务。
