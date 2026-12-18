import { useState } from 'react'
import { routes } from '../gen/client'
import type { Workspace } from '../resources'
import { ApiError, unwrap, useSession } from '../session'

const operations = {
  branches: '新建分支', fork: '从修订分叉', tag: '添加标签', copy: '复制工作区',
  archive: '归档', restore: '恢复到新工作区', undo: '撤销上次提交', delete: '删除工作区',
}
type Operation = keyof typeof operations
interface Props {
  workspace: Workspace; branch: string
  crossLock: boolean; reviewUndo: () => void
  changed: (target?: string) => void
}
export function Manage({ workspace, branch, changed, crossLock, reviewUndo }: Props) {
  const { id, branches, delete_token } = workspace
  const revision = branches[branch]
  const { sdk, cache } = useSession()
  const [op, setOp] = useState<Operation>('branches')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const destructive = op === 'delete' || op === 'undo'
  const creates = op === 'copy' || op === 'restore'
  async function submit(form: HTMLFormElement) {
    const inputs = new FormData(form)
    const name = String(inputs.get('name') ?? '').trim()
    const archive = String(inputs.get('archive') ?? '').trim()
    const pos = { branch, expected_rev: revision }
    const params = { path: { id } }
    const at = inputs.get('at') ? Number(inputs.get('at')) : undefined
    const named = { params, body: { ...pos, name, at } }
    setError(''); setMessage('')
    if (op === 'undo' && crossLock) return reviewUndo()
    if (!destructive && (!name || (creates && (/[/\\]/.test(name) || ['.', '..'].includes(name))))) {
      setError('请检查目标名称'); return
    }
    if (op === 'delete') {
      const heads = Object.entries(branches).map(([name, rev]) => `${name} · #${rev}`).join('\n')
      if (!confirm(`确认删除工作区「${id}」？\n所有分支和归档都会删除，此操作不可恢复。\n${heads}`)) return
    } else if (op === 'undo' && !confirm(`确认${operations[op]}？\n${id} · ${branch} · #${revision}`)) return
    setBusy(true)
    try {
      switch (op) {
        case 'branches': await unwrap(sdk.POST(routes.WorkspacesIdBranches, named)); break
        case 'fork': await unwrap(sdk.POST(routes.WorkspacesIdFork, named)); break
        case 'tag': await unwrap(sdk.POST(routes.WorkspacesIdTag, named)); break
        case 'copy': await unwrap(sdk.POST(routes.WorkspacesIdCopy, named)); break
        case 'archive': await unwrap(sdk.POST(routes.WorkspacesIdArchive, named)); break
        case 'restore': await unwrap(sdk.POST(routes.WorkspacesIdRestore, { params, body: { ...pos, name, archive } })); break
        case 'undo': await unwrap(sdk.POST(routes.WorkspacesIdUndo, { params, body: pos })); break
        case 'delete': {
          const body = { ...pos, confirm: true, delete_token }
          await unwrap(sdk.DELETE(routes.WorkspacesId, { params, body }))
          break
        }
      }
      if (creates || op === 'delete') cache.invalidate({ topic: creates ? 'workspace.created' : 'workspace.deleted', workspace_id: creates ? name : id, branch })
      if (op === 'undo') cache.invalidate({ topic: 'workspace.commit', workspace_id: id, branch })
      changed(op === 'delete' ? '' : creates ? name : undefined)
      setMessage(`${operations[op]}成功 ${name}`)
    } catch (e) {
      if (op === 'undo' && e instanceof ApiError && e.detail.context?.reason === 'blueprint_approval_required') {
        cache.invalidate({ topic: 'workspace.commit', workspace_id: id, branch })
        reviewUndo()
      } else setError(String(e))
    } finally { setBusy(false) }
  }
  return <form className="panel stack" onSubmit={e => { e.preventDefault(); if (!busy) void submit(e.currentTarget) }}>
    <h2>管理工作区</h2>
    <label>操作<select value={op} disabled={busy} onChange={e => { setOp(e.target.value as Operation); setError(''); setMessage('') }}>
      {Object.entries(operations).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select></label>
    {op === 'restore' && <label>来源归档<input name="archive" required/></label>}
    {!destructive && <label key={op}>目标名称<input name="name" required maxLength={128}/></label>}
    {op === 'fork' && <label>历史修订<input type="number" name="at" min={0} max={revision} required/></label>}
    {op === 'undo' && crossLock && <small>此次撤销将同时恢复蓝图和世界数据，需要预演后确认。</small>}
    <button disabled={busy} className={destructive ? 'danger' : ''}>{op === 'undo' && crossLock ? '前往蓝图管理预演撤销' : operations[op]}</button>
    {error && <p role="alert" className="error">{error}</p>}{message && <p role="status">{message}</p>}
  </form>
}
