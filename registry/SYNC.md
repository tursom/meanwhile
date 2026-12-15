# 显式站间同步

管理员在受控中继机上用 [registry_sync.py](../tools/registry_sync.py) 从一个公开站的精确坐标向另一个公开站复制发行物及依赖闭包。可配置多个站，每次只处理指定方向的一对。站点不主动联网，不接受 URL。无定时任务、公开下载回退、普通投稿回退或自动转发。`REGISTRY_PRIVATE=1` 的站不参与。

## 双方分别启用

1. 在各站核对 `GET /v1/info` 的持久 `site_id`，通过独立渠道交换。为每对站生成独立随机密钥（如 `openssl rand -hex 32`），只存入两站的受保护环境，不交给中继。各站管理员令牌必须各不相同，也不能用作配对密钥。
2. 分别设置 `REGISTRY_SYNC_PEERS` 并重启相应应用。键为**对端** UUID。源站 A 与目标站 B 配置如下，替换尖括号占位符。缺省 `{}` 禁用全部方向。`trusted` 默认 `false`，是本站提供给策略的事实；它不代替方向开关、配对认证或审核证据。

```text
A: {"<B-UUID>":{"key":"<64位小写十六进制>","trusted":true,"outbound":true}}
B: {"<A-UUID>":{"key":"<相同配对密钥>","trusted":true,"namespace":"mirror_a"}}
```

`outbound` 默认关闭。指定 `namespace` 才开放入站，只接受以 `mirror_` 开头的本站空间，必须未分配或由站点持有。第一次实际收稿才建空间。不会在源作者的同名空间下代发。反向复制需分别启用反向权限。

3. 按 [策略管理 API](POLICY_IR.md#管理-api) 读取、预演、按修订号启用各站完整策略。新站两方向默认拒绝。以下仅为分别追加到两站 `rules` 的例子，第一条用于 A，第二条用于 B；不要替换其他需要保留的规则。要让 B 直发，可将入站决定改为 `allow`，仍受本站强制审核和 `publish` 约束。

```json
[
  {"id":"export_partner","actions":["sync_out"],"when":{"get":"peer.trusted"},"decision":"allow","reason":"partner"},
  {"id":"inspect_partner","actions":["sync_in"],"when":{"get":"peer.trusted"},"decision":"review","reason":"local_review"}
]
```

## 预演与确认

在安装了 Registry 依赖的中继机上，从仓库根目录运行。中继必须是双方都信任的管理环境，能看到两个站的管理员令牌和传输内容。在受保护环境分别注入 `REGISTRY_SYNC_TOKEN_A`、`REGISTRY_SYNC_TOKEN_B`，不要把值写进命令行或日志。`REGISTRY_SYNC_SITES` 是中继**本地**白名单，别名匹配 `[A-Z][A-Z0-9_]{0,31}`。以下地址必须替换为实际值。

```bash
export REGISTRY_SYNC_SITES='{
  "A":{"site_id":"<A-UUID>","host":"a.example.org","ip":"<A公网IPv4>","port":443},
  "B":{"site_id":"<B-UUID>","host":"b.example.org","ip":"<B公网IPv4>","port":443}
}'
registry/.venv/bin/python -B tools/registry_sync.py --online A B alice demo 1.0.0
# 检查两站、逐包事实、命中规则、摘要、目标空间及待审情况后，再使用本次 confirm 原值：
registry/.venv/bin/python -B tools/registry_sync.py --online A B alice demo 1.0.0 --confirm '<到期秒数>.<摘要>'
```

没有 `--online` 不联网。只连接固定公网 IPv4，以 `host` 校验 HTTPS 证书，不根据域名重新解析，不跟随跳转，不读系统代理、Cookie 或远端地址。仅隔离本机测试可加 `--allow-loopback`，只给 `host` 和 `ip` 都为 `127.0.0.1` 的条目使用 HTTP。先无凭据核对双方 UUID 和公开模式；每个令牌只发到对应站的固定同步路径。不跨站转发头、私有审批意见、账号、回执、策略正文或库存列表。包的公开原文（含注释）、公开描述和随附声明本身须由发布人确保适合再分发。

预演只读有界元数据，在管理员本机显示双方结果，不取原文、不写审计、不生成传输许可。`blocked` 为真或没有可操作包时不提供 CLI 确认码。`--confirm` 重跑预演并比对摘要；更换方向、坐标、策略修订、信任配置或计划内容须重新确认。同步需要两站和中继时钟一致，计划最长 600 秒，出站交付证明最长 60 秒且不能超过计划有效期。

| 目标状态 | 处理 |
|---|---|
| `present` | 本站已有公开且发行摘要相同的副本，复用其坐标，不传输。 |
| `publish` | 预计可直发；实收后重验原件、依赖和策略才可上架。 |
| `review` / `pending` | 本次将待审 / 已有待审。管理员在原审核队列按本站标准批准或驳回。批准时重新判断当前 `publish`。 |
| `deferred` | 依赖尚不能公开，不取父包。依赖获批后重新预演和确认。 |
| `denied` / `rejected` / `conflict` | 策略拒绝、同摘要已被驳回、同 UUID 同版本冲突或坐标不可用。停止本次计划，不覆盖或换源。 |

按依赖顺序**逐包提交**，不是跨站事务。限流、断线、超时或核验失败时停止，查目标站待审队列、公开版本和 `/v1/moderation/audit` 后重新预演。已完成的包不会回滚或再次导入。下架、撤销或策略变化可阻止后续分发，不会追删已交付的其他站副本。这里不自动订阅外部撤销流。

## 协议边界

全部为 `POST /v1/admin/sync/…`，JSON，本站管理员 Bearer。站间消息用独立用途标签的 HMAC-SHA256（`meanwhile.registry.sync/1`）绑定站点对、方向、期限和上下文；配对认证不是作者签名或第三方可验证的审核凭证。双方都持有配对密钥，不能用于对抗持密钥一方伪造证明。轮换密钥时同步更新两站配置。

1. B `/intent`：输入 `source,target,namespace,id,version,expires`。绑定 B 修订、审核开关、信任配置和导入空间。
2. A `/offer`：验证意向，逐包查当前公开资格、依赖、`publish` 及 `sync_out`。仅全通过才返回带认证的有界清单（依赖在先），包含随包 `attestations` 原件和其他公开投稿字段的摘要。只将清单转给 B。
3. B `/preview`：核对清单、本站库存、声明及精确依赖，逐包试算 `sync_in` 与 `publish`。B `/confirm` 只接受 `{offer,confirm}`，在写锁内重算，返回逐包许可。对端不能传入策略事实。确认及执行写本地审计，包含修订、事实摘要、对端和命中规则。
4. A `/export`：凭 `{offer,confirm,index,snapshot,grant}` 在写锁内重新检查整个公开闭包、策略和待传原文长度及 SHA-256，返回 `raw,metadata,issued,proof`。A 的交付决定生效于此时，后续远端变化不能原子撤回已经发出的字节。
5. B `/import`：接收上一步结果和原 `ticket`，验证授权、时效和传输摘要。用 `publishing.Draft`、`prepare` 在隔离进程校验；写锁下再次核对计划和 `available`，重算发行摘要及实测 `sync_in`，复用 `publish` 或建立 `pending` 稿。`upload` 只适用于人工投稿。`sync_from` 只在本站回执中，不写入公开发行物。声明按原顺序保留，由 B 独立验证；不将 A 的 `reviewed`、本地签发记录或批准状态移植到 B。

沿用单包原文 2 MiB、闭包 64 包 / 16 MiB 的限制。带声明的清单另限 960 KiB；同步请求 1 MiB，`/import` 15 MiB。错误 403 表示权限、认证或计划拒绝，404 表示源版本不可公开，409 表示计划过期、状态冲突或需要重新预演，422 表示内容或依赖校验失败。无自动重试。

实测：`registry/.venv/bin/python -B -m pytest -q registry/tests/test_sync*.py`。使用临时 SQLite 数据库，含两个独立 Uvicorn 进程和真实 CLI 回环传输。
