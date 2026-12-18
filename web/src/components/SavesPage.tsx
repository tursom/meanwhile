import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, GitBranch, Plus, Layers3 } from 'lucide-react'
import { commits, useWorkspace, useWorkspaces, type Workspace } from '../resources'
import { useResource, useSession, unwrap } from '../session'
import { routes } from '../gen/client'
import { Atlas } from '../studio/Atlas'
import { Workbench } from '../studio/Workbench'
import { Blueprints, Inventory } from '../blueprints/Blueprints'
import { Digest } from '../blueprints/Picker'
import { useBlueprintCommit } from '../blueprints/commit'
import type { Lock } from '../blueprints/model'
import { NewWorkspace } from './NewWorkspace'
import { Timeline } from './Timeline'
import { Manage } from './Manage'

interface Snapshot { workspace: Workspace; branch: string; lock: Lock; historical: boolean }
function Studio({ workspace, branch, lock, historical }: Snapshot) {
  const { sdk, cache } = useSession()
  const [atlas, setAtlas] = useState(historical)
  const { id, scopes } = workspace
  const { revision, lock_id } = lock
  const { data, error } = useResource({ resource: 'studio', workspace: id, branch, revision, lock: lock_id,
    topics: [] }, signal => unwrap(sdk.GET(routes.WorkspacesIdStudio, {
    signal, params: { path: { id }, query: { branch, at: revision } },
  })))
  // A normal action advances the revision without changing the immutable schema.
  // Keep its editor and receipt mounted only while the exact lock is unchanged.
  const previous = useRef<{ lock: string; schema: typeof data }>()
  const changed = previous.current && previous.current.lock !== lock_id
  const schema = data ?? (!changed && previous.current?.schema)
  useEffect(() => { if (data) previous.current = { lock: lock_id, schema: data } }, [data, lock_id])
  const [stale, setStale] = useState(false)
  useEffect(() => { if (changed) setStale(true) }, [changed])
  if (error || !schema) return <p role="status">{error || '正在读取蓝图…'}</p>
  if (historical) return <Atlas schema={schema}/>
  return <div className="stack">
    {stale && <div className="between bp-warning" role="status">蓝图锁已变更，旧规则下的操作草稿和查询结果已清除。
      <button onClick={() => setStale(false)}>知道了</button></div>}
    <div className="row tabs"><button aria-pressed={!atlas} onClick={() => setAtlas(false)}>执行台</button>
      <button aria-pressed={atlas} onClick={() => setAtlas(true)}>蓝图图谱</button></div>
    <div hidden={atlas}><Workbench key={lock_id} id={id} branch={branch} revision={revision} schema={schema} scopes={scopes} onCommit={() => {
      cache.invalidate({ topic: 'workspace.commit', workspace_id: id, branch })
    }}/></div>
    {atlas && <Atlas key={lock_id} schema={schema}/>}
  </div>
}

function Historical(props: Snapshot & { forked: (name: string) => void }) {
  const { sdk, cache } = useSession()
  const { workspace, branch, lock } = props
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  return <div className="stack bp">
    <form className="panel stack" onSubmit={async event => {
      event.preventDefault()
      const name = String(new FormData(event.currentTarget).get('name')).trim()
      if (busy || !name) return
      setBusy(true); setError('')
      try {
        await unwrap(sdk.POST(routes.WorkspacesIdFork, { params: { path: { id: workspace.id } },
          body: { branch, expected_rev: workspace.branches[branch], at: lock.revision, name } }))
        cache.invalidate({ topic: 'workspace.branches', workspace_id: workspace.id, branch })
        props.forked(name)
      } catch (e) { setError(String(e)) } finally { setBusy(false) }
    }}>
      <h2>历史修订 · 只读</h2><p>要在此版本上试用新蓝图，请先创建独立分支。</p>
      <div className="row"><input name="name" aria-label="新分支名称" required placeholder="新分支名称" maxLength={128}/>
        <button className="primary" disabled={busy}>从这里创建分支</button></div>
      {error && <p className="error" role="alert">{error}</p>}
    </form>
    <Inventory lock={lock}/><h2>历史蓝图图谱</h2><Studio {...props}/>
  </div>
}

type Page = 'details' | 'studio' | 'blueprints' | 'undo'
type Commit = ReturnType<typeof useBlueprintCommit>
function Details({ id, choose, commit }: { id: string; choose: (id: string) => void; commit: Commit }) {
  const { sdk, login } = useSession()
  const [branch, setBranch] = useState('main')
  const [page, setPage] = useState<Page>('details')
  const [at, setAt] = useState<number>()
  const [fork, setFork] = useState('')
  const { data, error, refresh } = useWorkspace(id)
  const state = useResource({ resource: 'blueprints', workspace: id, branch, revision: at,
    topics: at === undefined ? commits : [] }, signal => unwrap(sdk.GET(routes.WorkspacesIdBlueprints, {
    signal, params: { path: { id }, query: { branch, at } },
  })))
  function open(next: Page, revision?: number) { setAt(revision); setPage(next) }
  function switchBranch(name: string) {
    setBranch(name); open(page === 'undo' ? 'blueprints' : page)
  }
  useEffect(() => {
    if (fork && data && Object.hasOwn(data.branches, fork)) { setBranch(fork); open('blueprints'); setFork('') }
  }, [fork, data])
  if (error || !data) return <p role="status">{error || '正在打开工作区…'}</p>
  const lock = state.data
  const head = data.branches[branch]
  const historical = at !== undefined
  const studio = page === 'studio'
  const managing = page === 'blueprints' || page === 'undo'
  const mismatch = lock && (lock.revision !== (at ?? head) || (!historical && lock.lock_id !== data.locks[branch]))
  const inspect = (revision: number) => open('blueprints', revision === head ? undefined : revision)
  return <div className="stack">
    <div className="between">
      <div><span className="eyebrow">{studio ? '世界工作台' : managing ? '蓝图管理' : '工作区详情'}</span><h1>{id}</h1></div>
      <div className="row"><GitBranch size={17}/>
        <select aria-label="分支" value={branch} onChange={event => switchBranch(event.target.value)}>
          {Object.keys(data.branches).map(name => <option key={name}>{name}</option>)}
        </select><strong>修订 {at ?? head}</strong>
        {historical ? <button onClick={() => open('blueprints')}>返回分支头</button> : <>
          {!managing && <button onClick={() => open('blueprints')}>蓝图管理</button>}
          {!studio && <button className="primary" onClick={() => open('studio')}>进入工作台<ArrowUpRight size={16}/></button>}
        </>}
        {page !== 'details' && <button onClick={() => open('details')}>返回管理</button>}
      </div>
    </div>
    {lock && <div className="row bp-context"><span>账号　{login}</span><span>蓝图锁　<Digest value={lock.lock_id}/></span>
      <span>作用域　{data.scopes.join(' · ')}</span></div>}
    {state.error && <p className="error" role="alert">{state.error}</p>}
    {mismatch && <p role="status">修订与蓝图锁尚未同步。<button onClick={() => { refresh(); state.refresh() }}>重新读取</button></p>}
    {historical ? lock && !mismatch && <Historical workspace={data} branch={branch} lock={lock} historical forked={setFork}/> :
      studio ? lock && <fieldset className="bp" disabled={mismatch}>
        <Studio key={branch} workspace={data} branch={branch} lock={lock} historical={false}/></fieldset> :
      managing ? lock && <fieldset className="bp" disabled={commit.pending || mismatch || state.loading}>
        <Blueprints key={branch} id={id} branch={branch} lock={lock}
          scopes={data.scopes} undo={page === 'undo'} inspect={inspect} submit={commit.submit}/>
      </fieldset> : <div className="columns">
        <div className="stack">
          <div className="panel stack"><h2>已锁定蓝图</h2>
            <div className="row">{lock?.packages.map(p => <span className="chip" key={p.id}>{p.id} / {p.version}</span>)}
              {lock?.packages.length === 0 && <small>尚未安装蓝图</small>}</div>
            {Object.entries(data.tags).map(([key, rev]) => <small key={key}>{key} · #{rev}</small>)}
          </div>
          <Manage key={branch} workspace={data} branch={branch} changed={name => name === undefined ? refresh() : choose(name)}
            crossLock={!!lock?.undo_available} reviewUndo={() => open('undo')}/>
        </div>
        <Timeline id={id} branch={branch} head={head} inspect={inspect} key={JSON.stringify([branch, head])}/>
      </div>}
  </div>
}

export function SavesPage() {
  const [selected, setSelected] = useState('')
  const [create, setCreate] = useState(false)
  const { data, error, loading } = useWorkspaces()
  const commit = useBlueprintCommit()
  function choose(id: string) { setSelected(id); setCreate(false) }
  if (create) return <NewWorkspace created={choose} cancel={() => setCreate(false)}/>
  if (selected && (loading || data?.includes(selected))) return <>
    <button className="back" onClick={() => choose('')}>← 所有工作区</button>
    {commit.banner}<Details key={selected} id={selected} choose={choose} commit={commit}/></>
  return <section className="stack">
    {commit.banner}
    <div className="between"><div><span className="eyebrow">存档与分支</span><h1>工作区</h1></div>
      <button className="primary" onClick={() => setCreate(true)}><Plus size={18}/>新建工作区</button></div>
    {error && <p role="alert" className="error">{error}</p>}
    {data?.length === 0 && <div className="panel empty"><Layers3 size={42}/><h2>创建第一个工作区</h2>
      <p>先选择蓝图包和初始节点，再到工作台查询、预演或提交行动。</p></div>}
    <div className="choices">{data?.map(id => <button key={id} className="workspace" onClick={() => choose(id)}>
      <Layers3 size={19}/>{id}<ArrowUpRight size={17}/></button>)}</div>
  </section>
}
