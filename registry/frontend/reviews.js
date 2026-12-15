const labels = {authorship:'署名', release:'发行', content_review:'内容审核', revocation:'撤销'}
const encode = text => new TextEncoder().encode(text)
const decode = value => Uint8Array.from(atob(value.replaceAll('-', '+').replaceAll('_', '/')), c => c.charCodeAt(0))

// Local reviews and revocations contain only fixed ASCII keys, strings and safe integers.
function canonical(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value)
  return '{' + Object.keys(value).sort().map(k => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}'
}

async function verify(envelope, type, key) {
  const s = envelope.statement
  if (s.format !== 'meanwhile.attestation/1' || s.type !== type || s.issuer !== s.key_id ||
      !/^ed25519:[\w-]{43}$/.test(s.key_id) || (key && key !== s.key_id)) return false
  const publicKey = await crypto.subtle.importKey('raw', decode(s.key_id.slice(8)), 'Ed25519', false, ['verify'])
  return crypto.subtle.verify('Ed25519', publicKey, decode(envelope.signature), encode(s.format + '\0' + canonical(s)))
}

async function check(item, doc) {
  const {envelope, fingerprint, revocation} = item
  const s = envelope.statement
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', encode(canonical(envelope))))
  if (Array.from(digest, b => b.toString(16).padStart(2,'0')).join('') !== fingerprint ||
      !['package_id','version','release_digest'].every(k => s.subject[k] === doc[k]) ||
      !await verify(envelope, 'content_review')) return false
  return !revocation || (revocation.statement.target === fingerprint && await verify(revocation, 'revocation', s.key_id))
}

export function reviews(ui, doc, explain) {
  const {el,stack,row,muted,button,api,dialog,badge,date,admin,navigate} = ui
  const original = doc.attestations || []
  const json = value => el('pre','',JSON.stringify(value, null, 2))
  const release = original.map(envelope => {
    const s = envelope.statement
    return el('details','',el('summary','',labels[s.type] || s.type, ' · ', s.key_id),json(envelope))
  })
  async function history() {
    const info = await api('/reviews/key')
    const list = stack(), more = row()
    async function load(after=0) {
      const {items} = await api(`/reviews?release_digest=${doc.release_digest}&after=${after}`)
      if (!items.length && !after) list.append(muted('暂无本站签署的审核声明'))
      for (const item of items) {
        const s = item.envelope.statement
        const valid = await check(item, doc).catch(() => null)
        const status = item.revocation ? '已撤销' : s.expires_at * 1000 <= Date.now() ? '已过期' :
          s.result === 'approved' ? '通过' : '驳回'
        list.append(stack(row(badge(status),badge(valid === null ? '浏览器未能验签' : valid ? '签名有效' : '核验失败',
          valid ? 'ok' : 'alert'), s.key_id !== info.key_id && badge('非当前公钥','alert')),
          muted(`${s.policy.id} · ${s.policy.jurisdiction} · ${s.policy.version}`),
          muted(`${date(s.issued_at*1000)} 至 ${date(s.expires_at*1000)}`),
          el('details','',el('summary','mono',item.fingerprint),json(item.envelope),item.revocation && json(item.revocation)),
          admin() && !item.revocation && s.key_id === info.key_id && button('撤销此声明','x', () =>
            explain('撤销审核声明并停止依赖它的发行物下载', async reason => {
              await api('/moderation/decisions', {action:'revoke', target:item.fingerprint, reason})
              navigate('review')
            }), 'danger')))
      }
      more.replaceChildren(...(items.length === 50 ? [button('加载更多','plus',() => load(items.at(-1).id))] : []))
    }
    await load()
    dialog('本站审核记录',stack(muted('当前审核公钥'),el('code','hash',info.key_id || '未配置'),
      muted('记录按发行摘要汇总。签名有效不等于作者身份，也不代表当前上架许可。'),list,more),true)
  }
  return stack(row(muted(`随稿声明 · ${original.length}`),doc.release_digest && button('本站审核记录','shield-check',history)),
    ...release,muted('上传空间不代表作者身份。随稿签名不自动获得本站信任。'))
}
