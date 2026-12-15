# Registry 投稿声明与内容审核

上传账号只控制上传空间；`authorship` 是署名声明，`release` 是发行声明，`content_review` 说明某把审核密钥对特定发行物作出的判断。验签只证明密钥签过该声明，不能证明现实身份、版权或内容安全。本站审核不会生成作者签名，也不能满足策略的 `signature.trusted`。发行授权与审核信任分开配置。

## 投稿与原件

`POST /v1/submissions` 在原有字段外接受可选 `attestations`，值为 `meanwhile.attestation/1` 信封数组，默认 `[]`，最多 128 条、规范 JSON 256 KiB。网页发布预览可粘贴数组，**不要提交私钥或口令**。服务器先校验清单和精确依赖，重算 [发行摘要](README.md#客户端协议)，再调用 `workshop.attest.validate` 校验格式、签名、授权历史及 `subject={package_id,version,release_digest}`。签名损坏或错绑返回 422；审批前重新核对。正确签署但已过期的声明保留作历史，不作为有效审核依据。

- `Blob.raw` 保存含注释和换行的原文，`Submission.receipt` 保留首次回执，`Release.document.attestations` 保留随稿信封及顺序。同一请求 ID 改换签名返回 409。审核、复审和撤销不修改原件、发行摘要或回执。
- 站间同步读原件，不从本站签发日志拼装投稿。相同摘要的其他投稿、镜像空间、上传者、源站审核状态均不会自动取得本次批准。无声明也可投稿；是否进入待审、是否公开分别受站点要求和策略约束。

## 本站签发

站点独立使用加密的 Ed25519 PKCS#8 PEM。只读挂载到后端进程，不置于静态文件目录、源码或数据库。密钥与密码文件都应限制访问，保留用于撤销的安全备份。多个工作进程需使用相同配置并同步时钟。

```sh
export REGISTRY_REQUIRE_REVIEW=1
export REGISTRY_REVIEW_KEY=/run/secrets/review.pem
export REGISTRY_REVIEW_PASSWORD_FILE=/run/secrets/review-password
export REGISTRY_REVIEW_POLICY_ID=site.review
export REGISTRY_REVIEW_JURISDICTION=local
export REGISTRY_REVIEW_POLICY_VERSION=1
export REGISTRY_REVIEW_TTL=2592000
```

两个文件路径都未设置时可进行不签名的人工审核。只配置一项、明文 PEM、密码错误或参数无效时，签发返回 503，事务回滚，不降级为无签名批准。密码按字节读，移除末尾 CR/LF。后四项为默认值；有效期单位秒，范围 1 至 315360000。此处政策描述内容审核标准，独立于站点策略 IR 修订号。配置密钥本身不强制待审。

沿用管理员 `POST /v1/moderation/decisions` 的 `approve`、`reject`。签发时返回 `site_review`，对应 `approved` 或 `rejected`。直发、预演、发布策略拒绝都不签发。公开声明仅包含发行目标、政策、结论、公钥和时间等协议字段，不公开审核原因、账号、待审原文。公开站的驳回声明也会公开包 UUID、版本及发行摘要。

## 发现与核验

- `GET /v1/reviews/key`：`site_id,key_id,policy,ttl`。未配置返回 `key_id:null`。`ed25519:` 后是原始公钥的无填充 base64url。请另行核对公钥，不要仅凭域名或首次响应建立信任。
- `GET /v1/reviews?after=0`：本站签发日志，按递增 ID 每次至多 50 条，以最后一个 `id` 继续。私有站须有读取权限。每项含 `id,fingerprint,envelope,revocation`；可加 `release_digest` 查询该摘要的本站审核历史，每条记录随附已知同密钥撤销。无过滤的日志还包含本站签发的独立撤销。即使已下架也能核验声明；日志不是当前上架清单。
- 网页版本详情的「本站审核记录」用浏览器 Web Crypto 复核签名、目标、指纹和随附撤销。旧公钥与当前公钥分开标注。离线程序应使用 `verify(envelope)`、`subject(doc)`、`fingerprint(envelope)`；撤销须验签并匹配原签名密钥和完整信封指纹。验签后仍须独立检查时效、撤销及本机信任配置。未查到撤销不保证其他节点没有更新。

## 采信外部审核

`REGISTRY_TRUSTED_REVIEWS` 为 JSON 数组，默认 `[]`，至多 128 项。以下占位符换成独立核对过的审核公钥。不要把站点 UUID、作者密钥或对端同步密钥当审核公钥。

```json
[{"key_id":"ed25519:<审核公钥>","policy":{"id":"site.review","jurisdiction":"local","version":"1"},"max_age":604800}]
```

只认直接签发（`issuer == key_id`）、审核公钥及三项政策字段精确匹配、目标一致、`approved`、未撤销的有效声明。`max_age` 必填，范围同 TTL；到期点取签发时间加 `max_age` 与声明过期时间的较早值。保存选用的声明指纹、审核公钥、时限及信任项摘要。移除或更改该信任项即不再认可此证据，不能通过重传省略撤销来恢复。错误配置返回 503。

符合条件的审核可提供 `review.accepted`，不会绕过 `REGISTRY_REQUIRE_REVIEW=1`、入站待审或发布策略。可在策略中要求 `review.accepted` 和 `dependencies.approved`。已签审核过期、撤销或采信依据失效时，即使策略允许也隐藏本包和全部反向依赖，搜索、社区、详情、下载、新依赖绑定、同步出站共用该判定。请求时检查，不依赖定时服务。失效版本的公开详情和下载返回 404；投稿进度显示 `blocked`。策略预演反映当前证据，激活新策略不能恢复已撤销的审核。

## 撤销与复审

以下操作均为管理员 `POST /v1/moderation/decisions`，`reason` 必填。`target` 是审核**完整信封**的 SHA-256 小写十六进制指纹，不是发行摘要。

| `action` | 其他字段 | 行为 |
|---|---|---|
| `revoke` | `target` | 使用原审核密钥签发 `revocation`，返回 `revocation`。已撤销或当前密钥不是原密钥返回 409。 |
| `import_revocation` | `envelope` | 登记外部或离线签发的撤销。按签发公钥与目标双重匹配，其他密钥的撤销不能使该证据失效。随获准入库的投稿转送的撤销也会记入。 |
| `rereview` | `namespace,id,version,target` | 仅对当前审核已失效的原版本重新批准。复核原文、依赖、摘要、签名和当前策略，须配置本站签名密钥。旧指纹或仍有效的审核返回 409。成功追加新声明并重算公开资格。 |
| `withdraw` | `namespace,id,version` | 永久下架并阻断反向依赖，不能通过复审恢复。下架与撤销声明是独立操作；需要撤回对外声明时还要执行 `revoke`。 |

网页可在审核历史中撤销，或在管理审核页复审。`GET /v1/moderation/queue` 的 `rereviews` 返回直接失效的版本、`release_id` 和旧指纹，`GET /v1/moderation/rereviews/{release_id}` 供管理员取原文。依赖先复审；仅因依赖失效被阻断的版本无需重复签署。审核日志、撤销与原件分别保存，旧记录不覆盖。本站不会主动轮询其他站点的撤销，运营者应及时导入并限制证据时效。
