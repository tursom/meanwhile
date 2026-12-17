import { useState } from 'react'
import { JSON_SCHEMA, load } from 'js-yaml'
import { PackagePlus, Trash2 } from 'lucide-react'
import { routes } from '../gen/client'
import { record, text, useLibrary } from '../resources'
import { unwrap, useSession } from '../session'

export function LocalWorkshop() {
  const { sdk, cache } = useSession()
  const { data, error } = useLibrary()
  const [draft, setDraft] = useState('')
  const [base, setBase] = useState('')
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState('')
  const [success, setSuccess] = useState('')
  const [filter, setFilter] = useState('')
  function edit(content: string) {
    if (!draft || !content) setBase(data?.revision ?? '')
    setDraft(content); setFailure(''); setSuccess('')
  }
  async function change(remove?: string) {
    if (!data || busy) return
    setBusy(true); setFailure(''); setSuccess('')
    try {
      const document = remove ? {} : record(load(draft, { schema: JSON_SCHEMA }))
      const pkg = remove ?? text(record(document.pack).id)
      if (!pkg || /[/\\]/.test(pkg) || ['.', '..'].includes(pkg)) throw new Error('无效的包名')
      const params = { path: { pkg } }
      if (remove) {
        if (!confirm(`确认从个人资源库删除 ${pkg}？`)) return
        await unwrap(sdk.DELETE(routes.LibraryPacksPkg, { params, body: { expected_revision: data.revision } }))
      } else {
        if (data.packs.some(p => p.id === pkg) && !confirm(`确认覆盖资源库中的 ${pkg}？`)) return
        await unwrap(sdk.PUT(routes.LibraryPacksPkg, { params, body: { expected_revision: base, document } }))
        edit('')
      }
      cache.invalidate({ topic: 'library.packs', workspace_id: '', branch: 'main' })
      setSuccess(`${pkg} 已${remove ? '删除' : '通过编译并保存'}`)
    } catch (e) { setFailure(String(e)) } finally { setBusy(false) }
  }
  return <section className="stack"><div><span className="eyebrow">本地工坊</span><h1>蓝图资源库</h1></div>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="columns">
      <div className="panel stack">
        <label>搜索已安装包<input type="search" value={filter} onChange={e => setFilter(e.target.value)}/></label>
        {data?.packs.filter(p => p.id.includes(filter.trim())).map(p => <div className="between pack" key={p.id}>
          <div><strong>{p.id}</strong> <span className="chip">v{p.version}</span>
            <small title={p.digest}>{p.digest.slice(0, 20)}…</small>
            {p.requires.length > 0 && <small>依赖 {p.requires.map(r => r.id).join('、')}</small>}</div>
          <button aria-label={`删除 ${p.id}`} disabled={busy} onClick={() => change(p.id)}><Trash2 size={15}/></button>
        </div>)}
      </div>
      <section className="panel stack"><h2>安装或更新</h2>
        <p className="muted">提交完整的 meanwhile.blueprint/2 文档。服务端会编译检查依赖，已有工作区继续使用锁定版本。</p>
        <label>加载文件<input disabled={busy || !data} type="file" accept=".yaml,.yml,.json" onChange={async e => {
          const file = e.target.files?.[0]
          if (file) try { edit(await file.text()) } catch { setFailure('无法读取文件') }
        }}/></label>
        <label>蓝图 YAML / JSON<textarea rows={12} spellCheck={false} disabled={busy || !data}
          placeholder={'format: meanwhile.blueprint/2\npack: {id: demo.local, version: 1}'}
          value={draft} onChange={e => edit(e.target.value)}/></label>
        {draft && base !== data?.revision && <p className="error">资源库已变更。请核对新版，再重新载入文档。</p>}
        <button className="primary" disabled={busy || !draft || base !== data?.revision} onClick={() => change()}>
          <PackagePlus size={17}/>编译并保存</button>
        {failure && <p className="error" role="alert">{failure}</p>}
        {success && <p role="status">{success}</p>}
      </section>
    </div>
  </section>
}
