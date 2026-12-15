# 独立工坊账号

默认只允许已有账号登录，不开放新注册，也不连接第三方。原有管理员和 `owner`、`publish`、`read` 令牌仍按 `/v1/me` 验证。新会话也使用 Bearer；没有自动续期、静默登录、密码找回或账号合并。个人公开资料由社区模块管理。

## 接入

在仓库根目录用 `registry/.venv/bin/python -m pip install -r registry/requirements.txt` 更新独立站依赖。Compose 需重建应用镜像。

- `main.py` 顶层 `from . import accounts`，在挂载静态站点前 `app.include_router(accounts.router)`，无需再加前缀。在 `lifespan` 启动阶段同步调用 `accounts.configure(app)`。配置读取环境，不访问 IdP，不依赖数据库是否已打开。
- **必须在 `Database.initialize()` 前导入模块**。沿用 `Base.metadata.create_all()`，只新增 `account_passwords`（用户及密码哈希）、`account_sessions`（登录会话的令牌 ID）和 `account_oidc_flows`（短期握手）。不更改 `users`、`namespaces`、`tokens`，不为旧用户补密码。保留 `main.py` 的 JSON 限制、校验错误脱敏、限流、CSP、`no-referrer` 和 `private, no-store` 响应头。
- `app.js` 中 `import {accounts} from './accounts.js'`。读取 `/info` 后创建一次 `const identity = accounts(ui)`，登录按钮调用 `() => identity.login()`。初始化时 `if (!await identity.resume()) navigate('browse')`；再处理普通资源链接。`resume()` 仅在回调登录并已导航时返回 `true`；失败弹窗，返回 `false`。
- `ui` 使用现有的 `api, el, stack, row, muted, field, input, button, form, dialog, modal, notify, site, signIn`。`site` 可为 `/info` 结果或 getter。`signIn(token)` 必须先 `await api('/me', undefined, 'GET', token)`，成功才写入页面内存中的 `account` 和 `secret`，关闭弹窗并导航到 `browse`，失败向上抛错。
- 确认退出后先 `await identity.logout()`，再清空 `secret`、`account` 和页面私有状态并导航。手工粘贴令牌只清本页，不调用撤销。请求失败也要允许本地退出，模块会提示无法确认撤销。关闭、刷新页面不会撤销服务器会话；需要立即失效时可在令牌页按 ID 撤销。

## 配置

| 环境变量 | 行为 |
| --- | --- |
| `REGISTRY_OPEN_SIGNUP` | `0`（默认）禁止新建账号，`1` 同时开放密码和已配置的 OIDC 注册。已有用户仍可登录。私有站点也遵循此开关，开放注册意味着外部用户可自行取得读写身份。 |
| `REGISTRY_OIDC_ISSUER` | 提供方的精确 HTTPS issuer，例如 `https://id.example.org/realms/workshop`。须与 discovery 和 ID Token 一致，包括末尾斜杠。 |
| `REGISTRY_OIDC_CLIENT_ID` | 此站专用的机密 Web 客户端 ID。 |
| `REGISTRY_OIDC_CLIENT_SECRET` | 仅向服务端注入；使用密钥管理系统或受保护的部署环境。不能放入代码、静态站点、URL、前端配置或日志。 |
| `REGISTRY_OIDC_REDIRECT_URI` | 唯一对外 HTTPS 根地址，例如 `https://workshop.example.org/`，末尾 `/` 必填，不能有查询串或片段。在提供方逐字登记，勿用通配符。 |

四个 OIDC 变量全部留空即关闭，部分配置会拒绝启动。每个站点只配置一个可信 issuer。需支持标准 discovery、HTTPS 端点、授权码流程、`openid`、`response_mode=fragment`、`client_secret_basic`、PKCE `S256`（须在元数据声明）和 `RS256` 签名。禁止配置仅支持隐式流或仅支持 query 回调的客户端。反向代理保留浏览器 `Origin`；不要根据请求的 `Host` 拼接回调地址。多进程共享同一数据库和配置。

生产环境全站启用 HTTPS，限制登录、注册与 OIDC 请求频率和并发；不记录请求体、Cookie、Authorization、令牌响应或第三方凭据。应用已有每进程限频，额外限制每进程并行 2 次 Argon2id（每次 64 MiB、3 轮）。按真实来源做额外限流。保护数据库和备份，限制运维人员访问容器环境。不要在生产环境启用协议调试日志。

## HTTP 合同

以下路径统一加 `/v1/accounts`。POST 发送 `Content-Type: application/json`，不接受额外注册字段。普通成功为 200。`session` 格式与 `/v1/tokens` 签发结果一致：`{id: number, token: string, expires: number}`，`expires` 为 Unix 秒，固定 8 小时。明文仅在创建时返回，服务端仅存令牌摘要。后续请求用 `Authorization: Bearer <token>`，`GET /v1/me` 返回 `{user, scope: "owner", namespace, token_id}`。会话能在本空间签发 `publish` 和 `read`，不能签发 `owner` 或成为管理员。

| 路径 | 请求与结果 |
| --- | --- |
| `GET /options` | 公开，返回 `{open_signup: boolean, oidc: boolean}`，不暴露提供方密钥。 |
| `POST /register` | `{namespace, password}`；新建独立账号及同名空间，返回 `session`。 |
| `POST /login` | `{namespace, password}`；成功返回新的 `session`，不替换其他会话。 |
| `POST /logout` | Bearer + `{}`；只撤销本次请求所用、由上述登录流程创建的会话，返回 `{revoked: true}`。管理员和手工签发的有效令牌返回 `{revoked: false}`。不退出 IdP，不连带撤销其他令牌。 |
| `POST /oidc/start` | 同源请求。`{}` 仅登录；`{namespace}` 仅注册。返回 `{url}`，设置 5 分钟 `__Host-mw-oidc` 随机绑定 Cookie；浏览器导航至授权 URL。 |
| `POST /oidc/callback` | 同源请求。`{state, code, iss?}` + 绑定 Cookie，成功返回 `session`。由首页模块提交，不是 IdP 登记的跳转地址。 |

命名空间匹配 `[a-z][a-z0-9_]{0,63}`，保留 `admin`、`registry`、`official`、`core`。密码 12 至 256 个字符，不允许全空白或 NUL，不做 trim。占用检查在写事务内复核，包括管理员邀请、站点发布和并发注册。密码账号以 `('password', namespace)` 识别。OIDC 仅按已验证的 `(issuer, sub)` 识别，不从邮箱、昵称、`preferred_username` 或同名空间关联账号；首次需明确选择「注册」。不支持将原有邀请账号改为密码或第三方账号。

错误为 `{detail: string}`：400 流程无效或过期；401 登录失败或令牌无效；403 注册关闭、保留名、来源不匹配或第三方身份尚未注册；404 OIDC 关闭；409 已占用或已注册；422 字段校验失败；429 限流；502 无法获取可用的提供方配置。回调失败后需要重新发起，不能重放授权码。

### 上传空间与署名

`namespace` 只表示本站上传空间。`owner` 和 `publish` 可在自己的空间验包和投稿，`read` 无此权限。获许可的转载者使用自己的站内凭据和原件中的包、资源 UUID，无需验证作者身份或向本站申请编号。审核批准时复查投稿账号与空间归属（管理员可代发）。账号、社区显示名、上传记录均不证明作者身份、发行权或转载许可。

站内权限、[站点策略](POLICY_IR.md)和审核分别执行；只有站点管理员可读取、预演和设置策略，账号所有者无此权限。详见[发布协议](README.md#客户端协议)。

### 回调安全

1. 仅两次 OIDC POST 使用 `credentials: 'same-origin'`，校验固定 `Origin`。原 `api()` 保持 `credentials: 'omit'`。临时 Cookie 使用 `Secure; HttpOnly; SameSite=Lax; Path=/`，不含登录令牌。一个浏览器同一站点只保留最近一次握手。
2. Authlib 生成 S256 challenge；服务端从随机 Cookie 派生 verifier。数据库以提供方配置、state 和 Cookie 的联合摘要索引流程，保存 nonce、明确选择的空间和有效期。回调在网络请求前原子消费该流程，过期记录在下次发起时清理。
3. IdP 重定向到 `https://站点/#code=…&state=…`，片段不会发给静态站或代理。`resume()` 清除地址栏片段后再 POST；不转发第三方错误原文。浏览器不写入 localStorage、sessionStorage 或 IndexedDB。密码、站点令牌和提供方令牌都不进回调 URL。
4. 服务端通过 Authlib 换码，使用提供方 JWKS 和 joserfc 校验签名，按 OIDC 校验 issuer、audience、授权方、时间、nonce 和 subject。只用校验过的身份，不将第三方 access/refresh/ID token 发回浏览器或写入数据库。第三方密钥请求不携带访问令牌。

## 验证

集成后，在仓库根目录运行：

```bash
registry/.venv/bin/python -m pip install -r registry/requirements-test.txt
registry/.venv/bin/python -B -m pytest -q -p no:cacheprovider registry/tests/test_accounts.py
node --check registry/frontend/accounts.js
REGISTRY_DB_PASSWORD=test-only REGISTRY_ADMIN_TOKEN=test-only docker compose --env-file /dev/null -f registry/compose.yaml config -q
```

账号测试强制使用临时 SQLite、虚拟管理员和本地密钥。模拟传输层，实际执行授权 URL、PKCE、JWT 签名及 claims 校验；覆盖关闭注册、邀请冲突、并发、手工令牌保护、过期、不同浏览器、重放和异常签名等。无需真实 IdP。

已在独立虚拟环境安装 Playwright 并备有 Chromium 时，可指定 `CHROMIUM` 为现有可执行文件路径；未指定时使用 Playwright 默认浏览器：

```bash
REGISTRY_TEST_BROWSER=1 registry/.venv/bin/python -B -m pytest -q -p no:cacheprovider registry/tests/test_accounts.py::test_browser
```

浏览器测试通过 `TestClient` 和拦截的模拟 IdP 运行真实首页，不监听外部端口。检查窄屏布局、令牌登录、密码注册及登录、第三方注册回调、地址栏清理、浏览器存储和撤销范围。部署验收另在隔离的 HTTPS 测试站验证实际 IdP 的回调模式、证书、代理和时钟同步。
