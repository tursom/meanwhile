import { useState } from 'react'
import { routes } from '../gen/client'
import { count, list, record, text } from '../resources'
import { unwrap, useResource, useSession } from '../session'

const kinds = ['game', 'manage', 'author', 'collab'] as const
export function Account() {
  const { login, sdk } = useSession()
  const [kind, setKind] = useState<typeof kinds[number]>('game')
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState('')
  const { data, error, refresh } = useResource({ resource: 'tokens', topics: ['account.tokens'] }, async signal => {
    const payload = record(await unwrap(sdk.GET(routes.MeTokens, { signal })))
    return { revision: count(payload.revision), tokens: list(payload.tokens).map(item => {
      const t = record(item)
      return { id: text(t.id), kind: text(t.kind), label: text(t.label), expires: count(t.expires_at) }
    }) }
  })
  async function change(id?: string, label = '') {
    if (!data || busy) return
    if (id && !confirm('撤销这个令牌？使用它的客户端将失去访问权限。')) return
    setBusy(true); setFailure(''); setSecret('')
    const expected_rev = data.revision
    try {
      if (id) await unwrap(sdk.DELETE(routes.MeTokens, { body: { id, expected_rev } }))
      else {
        const issued = record(await unwrap(sdk.POST(routes.MeTokens, { body: { label, kind, expected_rev } })))
        setSecret(text(issued.token))
      }
      refresh()
    } catch (e) { setFailure(String(e)) } finally { setBusy(false) }
  }
  return <section className="stack">
    <div><span className="eyebrow">{login}</span><h1>个人令牌</h1></div>
    <form className="panel stack" onSubmit={e => {
      e.preventDefault(); void change(undefined, String(new FormData(e.currentTarget).get('label')))
    }}>
      <div className="fields">
        <label>用途<select value={kind} onChange={e => setKind(e.target.value as typeof kind)}>
          {kinds.map(k => <option key={k}>{k}</option>)}</select></label>
        <label>备注<input name="label" placeholder="例：本机 CLI"/></label>
      </div>
      <button disabled={!data || busy || !!secret} className="primary">签发令牌</button>
      {secret && <div className="stack"><strong>仅显示一次，请保存到安全位置。</strong>
        <input aria-label="新令牌" readOnly value={secret} onFocus={e => e.currentTarget.select()}/>
        <button type="button" onClick={() => setSecret('')}>已保存，隐藏令牌</button></div>}
      {(error || failure) && <p className="error" role="alert">{error || failure}</p>}
    </form>
    <div className="panel stack"><h2>有效令牌</h2>{data?.tokens.map(t => <div className="between" key={t.id}>
      <div><strong>{t.label || t.kind}</strong> <span className="chip">{t.kind}</span>　<small>{new Date(t.expires * 1000).toLocaleDateString()} 到期</small></div>
      <button className="danger" disabled={busy} onClick={() => change(t.id)}>撤销</button>
    </div>)}</div>
  </section>
}
