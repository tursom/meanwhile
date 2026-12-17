import { useState } from 'react'
import { routes } from '../gen/client'
import { useLibrary } from '../resources'
import { unwrap, useSession } from '../session'

export function NewWorkspace({ created, cancel }: { created: (id: string) => void; cancel: () => void }) {
  const { sdk, cache } = useSession()
  const { data, error } = useLibrary()
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState('')
  return <form className="panel stack" onSubmit={async event => {
    event.preventDefault()
    if (!data || busy) return
    const form = new FormData(event.currentTarget)
    const id = String(form.get('name')).trim()
    const scope = String(form.get('scope')).trim()
    const nodes = String(form.get('nodes')).split(/[\n,，]/).map(s => s.trim()).filter(Boolean)
    const packs = form.getAll('pack').map(String)
    if (!id || /[/\\]/.test(id) || ['.', '..'].includes(id) || !scope || !packs.length || new Set(nodes).size !== nodes.length) {
      setFailure('请填写有效的工作区、作用域和不重复的节点，并选择至少一个蓝图包。'); return
    }
    setBusy(true); setFailure('')
    try {
      await unwrap(sdk.POST(routes.Workspaces, { body: { id, initial_nodes: { [scope]: nodes }, packs, revision: data.revision } }))
      cache.invalidate({ topic: 'workspace.created', workspace_id: id, branch: 'main' })
      created(id)
    } catch (e) { setFailure(String(e)) } finally { setBusy(false) }
  }}>
    <h2>新建工作区</h2>
    <div className="fields">
      <label>工作区名称<input required name="name" maxLength={128} autoFocus placeholder="例：钟楼"/></label>
      <label>作用域<input required name="scope" defaultValue="main" maxLength={128}/></label>
      <label>初始节点<input name="nodes" placeholder="clock, task（用逗号分隔）"/></label>
    </div>
    <div><h3>蓝图包</h3><p className="muted">选择根包，服务端会解析依赖并锁定本次版本。</p></div>
    <div className="choices">{data?.packs.map(p => <label key={p.id} className="choice">
      <input type="checkbox" name="pack" value={p.id}/>{p.id} <small>v{p.version}</small>
    </label>)}</div>
    {(error || failure) && <p role="alert" className="error">{error || failure}</p>}
    <div className="row"><button disabled={busy || !data} className="primary">创建工作区</button>
      <button type="button" disabled={busy} onClick={cancel}>取消</button></div>
  </form>
}
