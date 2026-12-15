# 工坊离线密钥与签名

[命令行工具](../tools/workshop_keys.py) 只读指定的本地文件，不连站点，不需要发布令牌，也不维护信任库。使用 Python 3.11+、支持 Ed25519 和 `public_bytes_raw()` 的 `cryptography` 及本仓库的 [attest.py](attest.py)。以下在可信的 POSIX 终端操作。`generate` 仅支持 POSIX；请用支持 Unix 权限的本地文件系统。

## 建立身份

在仓库根目录定义命令，再进入**仓库外、仅本人可访问**的已有工作目录（权限 `0700`）。替换示例路径。每条命令成功后再继续，失败时先检查输出文件。所有文件输出均独占新建，不覆盖，不自动创建目录。

```sh
tool="$PWD/tools/workshop_keys.py"
wk() { python3 -I -B "$tool" "$@"; }
cd /path/to/private-workdir
wk --help
issuer=$(wk generate primary.pem)
printf '%s\n' "$issuer"
wk key-id primary.pem
```

新口令须输入两次，首尾空白不计至少 12 个字符。使用独立的高熵长口令。只在关闭回显的终端提示中输入，不能通过参数、环境变量、管道或文件传递。私钥是加密的 Ed25519 PKCS#8 PEM，创建权限 `0600`。POSIX 下拒绝解锁符号链接、非本人所有或向组及其他人开放的文件。妥善分开备份私钥和口令，勿放入仓库、包、预览、上传请求或日志。

`generate` 和 `key-id` 打印相同的**公钥标识**（`ed25519:` 加无填充的 base64url）。请独立公布、核对并保留初始主公钥 `issuer`；后续轮换、恢复不改变它。命令示例的 shell 变量中只有公开信息。签名和历史命令打印新签名或新事件的 SHA-256 指纹，不打印私钥或口令。

## 发行、署名与核验

准备 `/api/v1/workshop/publish/preview` 的 UTF-8 JSON 响应 `preview.json`（或单独的 `release` 对象），以及预览使用的原始 `package.yaml`。确认预览来源、包 UUID、版本、许可、资源与依赖绑定都符合预期。不要用下载接口的版本描述代替预览。

```sh
wk release --key primary.pem --release preview.json --original package.yaml -o release.json
wk authorship --key primary.pem --release preview.json --original package.yaml -o author.json
wk fingerprint release.json
wk verify --release preview.json --original package.yaml release.json author.json -o attestations.json
```

`release` 表示签发发行声明，`authorship` 表示署名，不授予维护权。可加 `--expires-at` 指定到期 Unix 秒。`--issuer` 默认是签名公钥；使用轮换后、恢复后或受委派的密钥时要显式传入**初始**主公钥。

两种签名在解锁前、`verify` 在验签前，均执行以下核对：

1. 对 `format`（`meanwhile.release/2`）、`package_id`、`version`、`provides`、`size`、`sha256`、`license`、`requires` 八项构成的对象重算 `release_digest`。`requires` 是运行名到依赖发行摘要（小写 SHA-256 十六进制）的映射，空依赖用 `{}`。采用按键排序、不转义非 ASCII、无多余空白、禁止非有限数的 UTF-8 JSON，计算 SHA-256。站点、描述等额外字段不参与摘要。
2. 按字节核对原文长度与 SHA-256，注释、BOM 和换行都计入。工具不解析 YAML，不推导 `provides` 或下载依赖。签名主体只含 `package_id`、`version` 和 `release_digest`。

`verify` 接受多个独立签名对象或 JSON 列表，按参数顺序展开，至少需要一个发行或署名声明。每个身份只提供一份最新的完整历史。可选 `-o` 在验证通过后输出一维 JSON 列表，可作为 `attestations` 值，**不要附带任何 PEM**。不带 `-o` 只打印 JSON 报告。

**退出码 0 不代表获授权或可信。** `verify` 调用 `validate` 核验签名、发行绑定及所附历史的连续性；报告中 `trust_checked` 为 `false`。它不会替你确认签署者身份、当前授权、有效期、撤销状态或历史是否最新。缺失的历史、未同步的撤销和分叉无法靠离线验签排除。核对独立渠道获得的信任锚和最新授权记录后再决定是否接受。退出码 1 表示操作失败，2 表示参数错误。

## 预设门限、轮换与恢复

第一次历史操作用 `--init` 从 `[]` 开始；已有历史时用 `--history` 指向上一份**完整 JSON 列表**。每次 `-o` 输出追加一条事件后的新列表。保留原件和最新版本，避免从旧版本分叉。以下是同一身份的连续示例。

```sh
a=$(wk generate recovery-a.pem)
b=$(wk generate recovery-b.pem)
c=$(wk generate recovery-c.pem)
wk policy --init --key primary.pem --threshold 2 --member "$a" --member "$b" --member "$c" -o h1.json

wk generate next.pem
wk rotate --history h1.json --key primary.pem --new-key next.pem -o h2.json
```

策略只需要恢复**公钥**；实际部署时由各保管人独立生成、分开保管。轮换依次解锁旧、新主密钥双签。若此后丢失 `next.pem`，可按已预设的策略恢复：

```sh
wk generate restored.pem
wk recover --history h2.json --recovery-key recovery-a.pem --recovery-key recovery-c.pem \
  --new-key restored.pem -o h3.json
```

在受控离线环境中，按 `--recovery-key` 顺序分别解锁，再解锁新主密钥；同一密钥不能重复计数。未预设策略不能事后补救。轮换、恢复后需重新委派；恢复后还须重新设置恢复策略。若未执行恢复，下面示例改用实际的当前主密钥和历史。

## 委派与撤销

用预览内真实的 `package_id` 替换示例 UUID。`--until` 是未来的 Unix 秒。只需将工作公钥交给主密钥保管人，受委派者用自己的私钥签发该包的发行声明。

```sh
worker=$(wk generate worker.pem)
until_ts=$(($(date +%s) + 86400))
wk delegate --history h3.json --key restored.pem --delegate "$worker" \
  --package-id 11111111-2222-4333-8444-555555555555 --until "$until_ts" -o h4.json
wk release --key worker.pem --issuer "$issuer" --release preview.json --original package.yaml -o delegated.json
wk verify --release preview.json --original package.yaml h4.json delegated.json -o combined.json
```

`fingerprint` 对**完整签名对象**（含签名）做规范 JSON SHA-256，不是验签，也不是对原始 JSON 文件字节做散列。撤销可针对单独签名或具体委派事件。历史索引从 0 开始，本例第四个事件是委派。先核对目标，再签发撤销并分发最新历史。

```sh
grant=$(wk fingerprint h4.json --index 3)
wk revoke --history h4.json --key restored.pem --target "$grant" -o h5.json
sig=$(wk fingerprint delegated.json)
wk revoke --history h5.json --key restored.pem --target "$sig" -o h6.json
```

在仓库根目录运行 `python3 -B -m unittest -v tools.test_workshop_keys`。测试在临时目录生成一次性密钥，通过伪终端调用实际命令，不需要个人密钥、站点或存档。
