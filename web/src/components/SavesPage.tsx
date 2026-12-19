import { useEffect, useMemo, useState, type MutableRefObject } from 'react'
import { ArrowUpRight, GitBranch, Plus, Layers3, RefreshCw, ArrowLeft, Boxes } from 'lucide-react'
import { commits, useWorkspace, type Workspace } from '../resources'
import { useResource, useSession, unwrap } from '../session'
import { routes } from '../gen/client'
import { Atlas } from '../studio/Atlas'
import { Studio } from '../studio/Studio'
import { httpStudioClient } from '../studio/httpClient'
import { Blueprints, Inventory } from '../blueprints/Blueprints'
import { Digest } from '../blueprints/Picker'
import { useBlueprintCommit } from '../blueprints/commit'
import type { Lock } from '../blueprints/model'
import { NewWorkspace } from './NewWorkspace'
import { Timeline } from './Timeline'
import { Manage } from './Manage'

interface Snapshot { workspace: Workspace; branch: string; lock: Lock; historical: boolean }
function HistoricalAtlas({ workspace: { id }, branch, lock }: Snapshot) {
  const { sdk } = useSession()
  const { revision, lock_id } = lock
  const { data, error } = useResource({ resource: 'studio', workspace: id, branch, revision, lock: lock_id,
    topics: [] }, signal => unwrap(sdk.GET(routes.WorkspacesIdStudio, {
    signal, params: { path: { id }, query: { branch, at: revision } },
  })))
  return data ? <Atlas schema={data}/> : <p role="status">{error || '正在读取蓝图…'}</p>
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
    <Inventory lock={lock}/><h2>历史蓝图图谱</h2><HistoricalAtlas {...props}/>
  </div>
}

type Page = 'details' | 'blueprints' | 'undo'
type Commit = ReturnType<typeof useBlueprintCommit>
interface Navigation {
  studio: boolean
  selected: string
  choose: (id: string) => void
  list: { data?: string[]; loading: boolean; error?: string }
  leave: MutableRefObject<(() => boolean) | undefined>
  navigate: (tab: 'saves' | 'studio') => boolean
}
function Details({ selected: id, choose, commit, studio, navigate, leave, list }: Navigation & { commit: Commit }) {
  const { sdk, login, cache, principal } = useSession()
  const client = useMemo(() => httpStudioClient(id, sdk, cache), [id, sdk, cache])
  const [branch, setBranch] = useState('main')
  const [page, setPage] = useState<Page>('details')
  const [at, setAt] = useState<number>()
  const [fork, setFork] = useState('')
  const { data, error, refresh } = useWorkspace(id)
  const state = useResource({ resource: 'blueprints', workspace: id, branch, revision: at,
    topics: at === undefined ? commits : [] }, signal => unwrap(sdk.GET(routes.WorkspacesIdBlueprints, {
    signal, params: { path: { id }, query: { branch, at } },
  })))
  function open(next: Page, revision?: number) {
    if (studio && !navigate('saves')) return
    setAt(revision); setPage(next)
  }
  function switchBranch(name: string) {
    if (studio && leave.current?.() === false) return
    setBranch(name); setAt(undefined); if (page === 'undo') setPage('blueprints')
  }
  useEffect(() => {
    if (fork && data && Object.hasOwn(data.branches, fork)) { setBranch(fork); open('blueprints'); setFork('') }
  }, [fork, data])
  if (error || !data) return <p role="status">{error || '正在打开工作区…'}</p>
  const lock = state.data
  const head = data.branches[branch]
  const historical = at !== undefined
  const managing = page === 'blueprints' || page === 'undo'
  const mismatch = lock && (lock.revision !== (at ?? head) || (!historical && lock.lock_id !== data.locks[branch]))
  const inspect = (revision: number) => open('blueprints', revision === head ? undefined : revision)
  const branches = <><GitBranch size={15}/>
    <select aria-label="分支" value={branch} onChange={event => switchBranch(event.target.value)}>
      {Object.keys(data.branches).map(name => <option key={name}>{name}</option>)}
    </select></>
  const notices = <>
    {state.error && <p className="error" role="alert">{state.error}</p>}
    {mismatch && <p role="status">修订与蓝图锁尚未同步。<button onClick={() => { refresh(); state.refresh() }}>重新读取</button></p>}
  </>
  if (studio) {
    const toolbar = <>
      <div className="sc-group">
        <select className="sc-save" aria-label="工作台存档" value={id} onChange={event => {
          if (leave.current?.() !== false) choose(event.target.value)
        }}>{list.data?.map(name => <option key={name}>{name}</option>)}</select>
        <span className="sc-branch">{branches}</span>
        <span className="sc-rev">修订 {at ?? head}</span>
        <button className="sc-icon-btn" aria-label="重新读取工作台" title="重新读取工作台" onClick={() => cache.reconnect()}><RefreshCw size={13}/></button>
      </div>
      <div className="sc-group sc-nav-actions">
        <button title="蓝图管理" aria-label="蓝图管理" onClick={() => open('blueprints')}><Boxes size={14}/><span>蓝图管理</span></button>
        <button className="sc-back sc-icon-btn" title="返回管理" aria-label="返回管理" onClick={() => open('details')}><ArrowLeft size={14}/></button>
      </div>
    </>
    return <div className="sc-screen">{notices}
      {historical ? <div className="sc-history"><div className="row">{toolbar}<button onClick={() => setAt(undefined)}>返回分支头</button></div>
        {lock && !mismatch && <HistoricalAtlas workspace={data} branch={branch} lock={lock} historical/>}</div> :
        lock ? <fieldset className="bp sc-frame" disabled={mismatch}>
          <Studio key={JSON.stringify([branch, data.instanceId])} target={{ branch, scopes: data.scopes, lock }} client={client} principal={principal}
            toolbar={toolbar} inspect={inspect} leave={leave} committed={() => cache.invalidate({ topic: 'workspace.commit', workspace_id: id, branch })}/>
        </fieldset> : <div className="row">{toolbar}<small>正在读取蓝图…</small></div>}
    </div>
  }
  return <div className="stack">
    <div className="between">
      <div><span className="eyebrow">{managing ? '蓝图管理' : '工作区详情'}</span><h1>{id}</h1></div>
      <div className="row">{branches}<strong>修订 {at ?? head}</strong>
        {historical ? <button onClick={() => open('blueprints')}>返回分支头</button> : <>
          {!managing && <button onClick={() => open('blueprints')}>蓝图管理</button>}
          <button className="primary" onClick={() => navigate('studio')}>进入工作台<ArrowUpRight size={16}/></button>
        </>}
        {page !== 'details' && <button onClick={() => open('details')}>返回管理</button>}
      </div>
    </div>
    {lock && <div className="row bp-context"><span>账号　{login}</span><span>蓝图锁　<Digest value={lock.lock_id}/></span>
      <span>作用域　{data.scopes.join(' · ')}</span></div>}
    {notices}
    {historical ? lock && !mismatch && <Historical workspace={data} branch={branch} lock={lock} historical forked={setFork}/> :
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

export function SavesPage(props: Navigation) {
  const { selected, studio, navigate, list: { data, error, loading } } = props
  const [create, setCreate] = useState(false)
  const commit = useBlueprintCommit()
  function choose(id: string) { props.choose(id); setCreate(false) }
  if (create && !studio) return <NewWorkspace created={choose} cancel={() => setCreate(false)}/>
  if (selected && (loading || data?.includes(selected))) return <>
    {!studio && <button className="back" onClick={() => choose('')}>← 所有工作区</button>}
    {commit.banner}<Details key={selected} {...props} choose={choose} commit={commit}/></>
  if (studio) return <section className="sc-picker">
    <div className="row"><select aria-label="工作台存档" value="" onChange={event => choose(event.target.value)}>
      <option value="" disabled>选择存档</option>{data?.map(id => <option key={id}>{id}</option>)}
    </select></div>
    {error ? <p role="alert" className="error">{error}</p> : <div className="sc-empty"><Layers3 size={30}/>
      <h2>{loading ? '正在读取存档…' : data?.length ? '选择要打开的存档' : '暂无存档'}</h2>
      {data?.map(id => <button key={id} onClick={() => choose(id)}>{id}<ArrowUpRight size={15}/></button>)}
      <button onClick={() => { setCreate(true); navigate('saves') }}><Plus size={14}/>新建工作区</button>
    </div>}
  </section>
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
