import { useEffect, useRef, useState } from 'react'
import { ArrowUpCircle, PackagePlus, RefreshCw, Undo2 } from 'lucide-react'
import { routes } from '../gen/client'
import { commits } from '../resources'
import { unwrap, useResource, useSession } from '../session'
import { currentChoices, makeDraft, selectionFor, type Approved, type Choice, type Lock } from './model'
import { failure } from './commit'
import { Configure, Digest, labels, Picker } from './Picker'
import { Report, type Review } from './Report'
import './blueprints.css'

interface Target { id: string; branch: string; lock: Lock }
interface Props extends Target {
  scopes: string[]; undo: boolean; inspect: (revision: number) => void
  submit: (id: string, approved: Approved) => void
}

export function Inventory({ lock }: { lock: Lock }) {
  return <section className="panel stack">
    <div className="between"><h2>已安装 · {lock.packages.length}</h2><small>来源　存档锁定</small></div>
    {!lock.packages.length && <p className="muted">当前修订尚未安装蓝图。</p>}
    {lock.packages.map(p => <div className="pack" key={p.id}>
      <div className="between"><strong>{p.id}　v{p.version}</strong><span className="chip">{lock.roots.includes(p.id) ? '根包' : '依赖包'}</span></div>
      {p.requires.length > 0 && <small>依赖　{p.requires.map(r => `${r.id} v${r.version}`).join('、')}</small>}
      <details><summary>文档摘要　<Digest value={p.digest}/></summary><code>{p.digest}</code></details>
    </div>)}
  </section>
}

function History({ id, branch, lock, inspect }: Target & Pick<Props, 'inspect'>) {
  const { sdk } = useSession()
  const [cursors, setCursors] = useState<string[]>([])
  const cursor = cursors.at(-1)
  const { data, error, loading } = useResource({ resource: 'blueprint-history', workspace: id, branch, cursor,
    revision: lock.revision, topics: commits }, signal => unwrap(sdk.GET(routes.WorkspacesIdBlueprintsHistory, {
    params: { path: { id }, query: { branch, cursor, limit: 10 } }, signal,
  })))
  return <section className="panel stack" aria-label="蓝图变更历史">
    <h2>蓝图变更历史</h2>
    {error && <p role="alert" className="error">{error}</p>}
    {data?.entries.length === 0 && <p className="muted">此页没有蓝图变更记录。</p>}
    {data?.entries.map(row => <div className="pack" key={row.revision}>
      <div className="row"><button onClick={() => inspect(row.parent_rev)}>修订 {row.parent_rev}</button> →
        <button disabled={row.revision === lock.revision} onClick={() => inspect(row.revision)}>修订 {row.revision}</button><strong>{labels.get(row.op) ?? row.op}</strong></div>
      {row.changes.map(c => <p key={c.id}>{labels.get(c.op) ?? c.op}　{c.id} v{c.version}</p>)}
      <small><Digest value={row.source_lock_id}/> → <Digest value={row.target_lock_id}/></small>
    </div>)}
    {(cursor || data?.next_cursor) && <div className="row">
      <button disabled={loading || !cursor} onClick={() => setCursors(cursors.slice(0, -1))}>上一页</button>
      <button disabled={loading || !data?.next_cursor} onClick={() => data?.next_cursor && setCursors([...cursors, data.next_cursor])}>下一页</button>
    </div>}
  </section>
}

type Mode = 'add' | 'updates' | 'undo'
function Editor({ id, branch, lock, scopes, mode, cancel, submit }: Props & { mode: Mode; cancel: () => void }) {
  const { sdk, cache } = useSession()
  const undo = mode === 'undo'
  const [choices, setChoices] = useState<Choice[]>([])
  const [review, setReview] = useState<Review>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const result = useRef<HTMLDivElement>(null)
  const { data, error: loadError, loading, refresh } = useResource({ resource: undo ? 'blueprint-undo' : 'blueprint-updates', workspace: id,
    branch, revision: lock.revision, lock: lock.lock_id, topics: undo ? [] : [...commits, 'library.packs'] }, async signal =>
    undo ? undefined : unwrap(sdk.GET(routes.WorkspacesIdBlueprintsUpdates, { params: { path: { id }, query: { branch } }, signal })))
  const outdated = !undo && data && (data.lock_id !== lock.lock_id || data.revision !== lock.revision ||
    !currentChoices(choices, data, review?.preview))
  const ready = undo ? lock.undo_available : !loading && data && !outdated && choices.length > 0
  useEffect(() => {
    if (outdated && review) { setReview(undefined); setError('候选或依赖已变更，请重新核对并预演。') }
  }, [outdated, review])
  useEffect(() => { if (review) result.current?.scrollIntoView({ block: 'start' }) }, [review])
  function edit(next: Choice[]) { setReview(undefined); setError(''); setChoices(next) }
  async function preview() {
    if (busy || !ready) return
    setReview(undefined); setError(''); setBusy('正在解析依赖…')
    try {
      const draft = makeDraft(branch, lock, undo ? 'undo' : choices)
      const params = { path: { id } }
      const resolution = await unwrap(sdk.POST(routes.WorkspacesIdBlueprintsResolve, { params, body: { draft } }))
      if (!resolution) throw new Error('服务端未返回解析结果')
      const selection = selectionFor(resolution)
      if (!selection) { setReview({ draft, resolution }); return }
      setBusy('正在预演世界数据与索引变化…')
      const report = await unwrap(sdk.POST(routes.WorkspacesIdBlueprintsPreview, { params, body: { draft, selection } }))
      if (!report) throw new Error('服务端未返回预演报告')
      setReview({ draft, resolution, preview: report })
    } catch (e) {
      setError(failure(e))
      cache.invalidate({ topic: 'workspace.commit', workspace_id: id, branch })
    } finally { setBusy('') }
  }
  return <fieldset className="stack" disabled={!!busy}>
    <div className={undo ? 'stack' : 'columns'}>
      {!undo && <section className="panel stack">
        <div className="between"><h2>{mode === 'add' ? '可添加蓝图' : '可用更新'}</h2>
          <button onClick={refresh} disabled={loading}><RefreshCw size={15}/>重新检查</button></div>
        {loadError && <p className="error" role="alert">{loadError}</p>}
        {loading && <small role="status">正在检查本地资源库…</small>}
        {data && <Picker key={mode} lock={lock} updates={data} additions={mode === 'add'} choices={choices} edit={edit}/>}
      </section>}
      <section className="panel stack">
        <h2>{undo ? '撤销上次蓝图变更' : `变更草稿 · ${choices.length}`}</h2>
        {undo ? <p>将恢复上一次撤销目标的蓝图、世界数据和索引，并在当前分支创建新修订。请先核对预演报告。</p> : <>
          {!choices.length && <p className="muted">勾选要添加或更新的蓝图。同一份草稿可以包含多个包，切换列表会保留选择。</p>}
          {choices.map((choice, index) => <Configure key={choice.candidate.id} choice={choice} scopes={scopes}
            promote={choice.candidate.op === 'add' && lock.packages.some(p => p.id === choice.candidate.id)}
            update={patch => edit(choices.map((c, i) => i === index ? { ...c, ...patch } : c))}
            remove={() => edit(choices.filter(c => c !== choice))}/>)}
          {outdated && <p role="alert" className="error">分支或候选已变化。请取消草稿，刷新数据后重新选择。</p>}
        </>}
        <div className="row"><button className="primary" disabled={!ready} onClick={preview}>
          {undo ? '预演撤销' : '预演变更'}</button><button onClick={cancel}>取消草稿</button></div>
        <small role="status">{busy || '预演不会写入存档，也不会推进剧情。'}</small>
        {error && <p role="alert" className="error">{error}</p>}
      </section>
    </div>
    <div ref={result}>{review && !outdated && <fieldset disabled={!ready}>
      <Report review={review} id={id} submit={approved => { if (ready) submit(id, approved) }}/>
    </fieldset>}</div>
  </fieldset>
}

export function Blueprints(props: Props) {
  const { lock } = props
  const [editor, setEditor] = useState<{ mode: Mode; revision: number; lock: string } | undefined>(
    props.undo && lock.undo_available ? { mode: 'undo', revision: lock.revision, lock: lock.lock_id } : undefined)
  function setMode(mode: Mode) { setEditor({ mode, revision: lock.revision, lock: lock.lock_id }) }
  const stale = editor && (editor.revision !== lock.revision || editor.lock !== lock.lock_id)
  const mode = !stale && editor?.mode
  return <div className="stack bp">
    {lock.supported ? <div className="between">
      <div className="row">
        <button aria-pressed={mode === 'add'} onClick={() => setMode('add')}><PackagePlus size={17}/>添加蓝图</button>
        <button aria-pressed={mode === 'updates'} onClick={() => setMode('updates')}><ArrowUpCircle size={17}/>检查更新</button>
      </div>
      {lock.undo_available && <button aria-pressed={mode === 'undo'} onClick={() => setMode('undo')}><Undo2 size={16}/>撤销蓝图变更</button>}
    </div> : <p className="bp-warning">此工作区仅支持查看蓝图。旧格式存档需要先离线转换副本，受信导入的存档请通过受信流程管理。</p>}
    {stale && <p role="status" className="bp-warning">分支已更新，基于修订 {editor.revision} 的草稿和预演已失效。请重新选择蓝图。</p>}
    {lock.supported && mode && <Editor key={mode === 'undo' ? 'undo' : 'edit'} {...props} mode={mode} cancel={() => setEditor(undefined)}
      submit={(id, approved) => { setEditor(undefined); props.submit(id, approved) }}/>}
    <div className="columns"><Inventory lock={lock}/><History key={lock.revision} {...props}/></div>
  </div>
}
