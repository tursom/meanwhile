import { useState } from 'react'
import { ArrowUpRight, GitBranch, Plus, Layers3 } from 'lucide-react'
import { useWorkspace, useWorkspaces, type Workspace } from '../resources'
import { useResource, useSession, unwrap } from '../session'
import { routes } from '../gen/client'
import { Atlas } from '../studio/Atlas'
import { Workbench } from '../studio/Workbench'
import { NewWorkspace } from './NewWorkspace'
import { Timeline } from './Timeline'
import { Manage } from './Manage'

function Studio({ workspace, branch }: { workspace: Workspace; branch: string }) {
  const { sdk, cache } = useSession()
  const [atlas, setAtlas] = useState(false)
  const { id, scopes, branches } = workspace
  const { data, error } = useResource({ resource: 'studio', workspace: id,
    topics: ['workspace.created', 'workspace.deleted'] }, signal =>
    unwrap(sdk.GET(routes.WorkspacesIdStudio, { signal, params: { path: { id } } })))
  if (error || !data) return <p role="status">{error || '正在读取蓝图…'}</p>
  return <div className="stack">
    <div className="row tabs"><button aria-pressed={!atlas} onClick={() => setAtlas(false)}>执行台</button>
      <button aria-pressed={atlas} onClick={() => setAtlas(true)}>蓝图图谱</button></div>
    <div hidden={atlas}><Workbench id={id} branch={branch} revision={branches[branch]} schema={data} scopes={scopes} onCommit={() => {
      cache.invalidate({ topic: 'workspace.commit', workspace_id: id, branch })
    }}/></div>
    {atlas && <Atlas schema={data}/>}
  </div>
}

function Details({ id, choose }: { id: string; choose: (id: string) => void }) {
  const [branch, setBranch] = useState('main')
  const [studio, setStudio] = useState(false)
  const { data, error, refresh } = useWorkspace(id)
  if (error || !data) return <p role="status">{error || '正在打开工作区…'}</p>
  const revision = data.branches[branch]
  return <div className="stack">
    <div className="between">
      <div><span className="eyebrow">{studio ? '世界工作台' : '工作区详情'}</span><h1>{id}</h1></div>
      <div className="row"><GitBranch size={17}/>
        <select aria-label="分支" value={branch} onChange={event => setBranch(event.target.value)}>
          {Object.keys(data.branches).map(name => <option key={name}>{name}</option>)}
        </select><strong>修订 {revision}</strong>
        <button className="primary" onClick={() => setStudio(!studio)}>{studio ? '返回管理' : '进入工作台'}<ArrowUpRight size={16}/></button>
      </div>
    </div>
    {studio ? <Studio key={branch} workspace={data} branch={branch}/> : <div className="columns">
      <div className="stack">
        <div className="panel stack"><h2>已锁定蓝图</h2>
          <div className="row">{data.packs.map(p => <span className="chip" key={p.id}>{p.id} / {p.version}</span>)}</div>
          <div>作用域　{data.scopes.join(' · ')}</div>
          {Object.entries(data.tags).map(([key, rev]) => <small key={key}>{key} · #{rev}</small>)}
        </div>
        <Manage key={branch} id={id} branch={branch} revision={revision} changed={name => name === undefined ? refresh() : choose(name)}/>
      </div>
      <Timeline id={id} branch={branch} head={revision} key={JSON.stringify([branch, revision])}/>
    </div>}
  </div>
}

export function SavesPage() {
  const [selected, setSelected] = useState('')
  const [create, setCreate] = useState(false)
  const { data, error, loading } = useWorkspaces()
  function choose(id: string) { setSelected(id); setCreate(false) }
  if (create) return <NewWorkspace created={choose} cancel={() => setCreate(false)}/>
  if (selected && (loading || data?.includes(selected))) return <>
    <button className="back" onClick={() => choose('')}>← 所有工作区</button>
    <Details key={selected} id={selected} choose={choose}/></>
  return <section className="stack">
    <div className="between"><div><span className="eyebrow">存档与分支</span><h1>工作区</h1></div>
      <button className="primary" onClick={() => setCreate(true)}><Plus size={18}/>新建工作区</button></div>
    {error && <p role="alert" className="error">{error}</p>}
    {data?.length === 0 && <div className="panel empty"><Layers3 size={42}/><h2>创建第一个工作区</h2>
      <p>先选择蓝图包和初始节点，再到工作台查询、预演或提交行动。</p></div>}
    <div className="choices">{data?.map(id => <button key={id} className="workspace" onClick={() => choose(id)}>
      <Layers3 size={19}/>{id}<ArrowUpRight size={17}/></button>)}</div>
  </section>
}
