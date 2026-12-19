import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type MutableRefObject, type ReactNode } from 'react'
import { Check, ChevronDown, Copy, FileText, Globe2, Layers3, Network, Search, Settings2, Share2, SlidersHorizontal, Terminal, TimerReset, TriangleAlert, X } from 'lucide-react'
import { QueryCache } from '../cache'
import type { components } from '../gen/api'
import { HistoryView } from '../components/Timeline'
import { useActionRunner } from './ActionRunner'
import { useAtlas } from './Atlas'
import { Canvas, Dialog, useCanvas } from './Canvas'
import type { StudioClient, StudioSettings, StudioSnapshot, StudioTarget } from './client'
import { StudioContext, useStudio, type InspectedEntity, type StudioState } from './context'
import { IdeShell, useDocks, type WindowBadges } from './IdeShell'
import { composeStudio, type StudioConfig, type ToolWindowSpec } from './schema'
import { layoutKey, canvasKey } from './storage'
import { display } from './studioData'
import { tabTitle } from './tabs'
import { VariableInput, Widget } from './widgets'
import { WorldGraphView } from './WorldGraphView'
import type { Value } from './workbenchValues'
import './studio.css'

const ConfigEditor = lazy(() => import('./ConfigEditor'))

interface EntryProps {
  toolbar: ReactNode
  client: StudioClient
  principal: string
  committed(): void
  inspect(revision: number): void
  leave: MutableRefObject<(() => boolean) | undefined>
}

/** The immutable lock (not the head revision) owns the compiled program and the editor. */
export function Studio({ target, ...props }: EntryProps & { target: StudioTarget }) {
  const { client } = props
  const { branch, lock } = target
  const cache = useMemo(() => new QueryCache(), [client, branch, lock.lock_id])
  const current = useRef(target)
  useLayoutEffect(() => { current.current = target }, [target])
  const program = cache.entry({ resource: 'program', topics: [] }, signal => client.snapshot(current.current, signal))
  const settings = cache.entry({ resource: 'settings', topics: ['workspace.studio'] }, async signal => {
    const result = await client.settings(branch, current.current.lock.revision, signal)
    if (result.lock_id !== lock.lock_id) throw new Error('配置的蓝图锁与当前工作区不符')
    return result
  })
  const loaded = useSyncExternalStore(program.subscribe, program.snapshot)
  const layout = useSyncExternalStore(settings.subscribe, settings.snapshot)
  // A failed background read must not unmount an outstanding transaction or editor.
  const lastLayout = useRef<{ owner: QueryCache; data: StudioSettings }>()
  useLayoutEffect(() => {
    if (layout.data) lastLayout.current = { owner: cache, data: layout.data }
  }, [layout.data, cache])
  const available = layout.data ?? (lastLayout.current?.owner === cache ? lastLayout.current.data : undefined)
  const [previousLock, setLock] = useState(lock.lock_id)
  const [changed, setChanged] = useState(false)
  if (previousLock !== lock.lock_id) { setLock(lock.lock_id); setChanged(true) }
  useEffect(() => {
    const off = client.subscribe(event => {
      // The parent owns the branch head. Never rerun a read at an old revision on commit.
      if (!event || event.topic === 'workspace.studio') settings.refresh()
    })
    return () => { off(); cache.clear() }
  }, [client, cache, settings])
  if (loaded.error) return <p role="alert" className="error">{loaded.error} <button onClick={program.refresh}>重试</button></p>
  if (!loaded.data || (!available && !layout.error)) return <p role="status">正在装配工作台…</p>
  return <div className="sc-host">
    {changed && <div className="between bp-warning" role="status">蓝图锁已变更，旧规则下的操作草稿和查询结果已清除。
      <button onClick={() => setChanged(false)}>知道了</button></div>}
    {layout.error && <p className="error" role="alert">配置不可用 · {layout.error} <button onClick={settings.refresh}>重新读取</button></p>}
    <Workspace key={lock.lock_id} {...props} settings={available}
      refresh={settings.refresh} snapshot={{ ...target, schema: loaded.data.schema }} cache={cache}/>
  </div>
}

interface Loaded extends EntryProps {
  settings?: StudioSettings
  refresh(): void
  cache: QueryCache
  snapshot: StudioSnapshot
}

function Workspace(props: Loaded) {
  const { settings, snapshot: { schema, scopes } } = props
  const [scope, setScope] = useState(scopes[0] ?? '')
  const { config, warnings } = useMemo(() => composeStudio(settings?.configs ?? [], schema), [settings?.config_revision, schema])
  return <WorkbenchHost {...props} scope={scope} setScope={setScope} config={config} key={scope}
    warnings={[...(settings?.warnings ?? []), ...warnings]}/>
}

interface Bound extends Loaded {
  config: StudioConfig
  warnings: string[]
  scope: string
  setScope(scope: string): void
}
function WorkbenchHost(props: Bound) {
  const { config, settings, principal, client, committed, scope, snapshot: { schema, branch, lock } } = props
  const docks = useDocks(config.tool_windows ?? [], layoutKey(principal, client.id))
  const runner = useActionRunner({ client, schema, revision: lock.revision, branch, scope, lock: lock.lock_id,
    config, reveal: docks.reveal, committed })
  return <Desktop {...props} runner={runner} docks={docks} canvasKey={canvasKey(principal, client.id, settings?.instance_id, branch, scope)}/>
}

function Desktop(props: Bound & {
  runner: ReturnType<typeof useActionRunner>; docks: ReturnType<typeof useDocks>; canvasKey: string
}) {
  const { settings, client, cache, scope, setScope, config, warnings, runner, docks, leave, canvasKey,
    snapshot: { schema, branch, lock, scopes }, inspect, refresh } = props
  const canvas = useCanvas(config, scope, canvasKey, !!settings?.instance_id)
  const initialVariables = useMemo(() => Object.fromEntries(
    Object.entries(config.variables ?? {}).map(([name, field]) => [name, field.default])), [config])
  const [previous, setPrevious] = useState(config)
  const [variables, setVariables] = useState<Record<string, unknown>>(initialVariables)
  const [selection, setSelection] = useState<Value>()
  const [inspected, setInspected] = useState<InspectedEntity>()
  const [graphSeed, setGraphSeed] = useState<components['schemas']['WorldGraphNode']['id']>()
  const atlas = useAtlas(schema, () => {
    setSelection(undefined)
    setInspected(undefined)
    canvas.openPage('builtin.atlas')
    docks.reveal('builtin.inspector')
  })
  if (config !== previous) {
    setPrevious(config)
    setVariables(initialVariables)
    setSelection(undefined)
    setInspected(undefined)
  }
  const [popup, show] = useState<'settings' | 'warnings'>()
  const page = canvas.active && config.workspace.pages[canvas.active.page]
  const raw = page?.builtin === 'builtin.raw_workbench'
  const graph = page?.builtin === 'builtin.atlas'
  const { openPage, memory, dirty } = canvas
  const studio: StudioState = {
    client, reads: runner.reads, showTasks: () => docks.reveal('builtin.resume'),
    branch, scope, revision: lock.revision, lock: lock.lock_id, config, schema,
    principal: props.principal, views: settings?.views ?? [],
    variables, setVariable: (key, value) => setVariables(previous => ({ ...previous, [key]: value })),
    selection, inspected, select(value, details) { setSelection(value); setInspected(details); docks.reveal('builtin.inspector') },
    openAction(op, defaults, source) {
      const origin = source && canvas.active && page ? tabTitle(canvas.active, page) : undefined
      runner.openAction(op, defaults, origin)
    }, openPage, memory, dirty,
  }
  useLayoutEffect(() => {
    leave.current = () => !(runner.warn || dirty.size) ||
      confirm('离开将丢失未提交的草稿或待处理任务。请先核对执行结果，仍要离开吗？')
    return () => { leave.current = undefined }
  }, [leave, dirty, runner.warn])
  useEffect(() => {
    function warn(event: BeforeUnloadEvent) {
      if (dirty.size) { event.preventDefault(); event.returnValue = true }
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  useEffect(() => {
    if (!graph || docks.compact) return
    setSelection(undefined)
    docks.reveal('builtin.atlas_dir')
    docks.reveal('builtin.inspector')
  }, [graph])

  const [copied, setCopied] = useState(false)
  const badges: WindowBadges = {
    'builtin.receipts': runner.receiptCount ? { count: runner.receiptCount, tone: 'ok' } : undefined,
    'builtin.resume': runner.taskCount ? { count: runner.taskCount, tone: runner.blocked ? 'danger' : 'accent' } : undefined,
    'builtin.action_runner': runner.hasDraft ? { dot: true, tone: 'accent' } : undefined,
  }

  function renderWindow(tool: ToolWindowSpec) {
    switch (tool.builtin) {
      case 'builtin.variables': return <Outline active={canvas.active?.page} packages={lock.packages}
        open={name => { openPage(name); if (docks.compact) docks.collapse('left') }}/>
      case 'builtin.atlas_dir': return atlas.directory
      case 'builtin.inspector': return selection ? <div className="sc-entity-inspector stack">
        <div className="between">
          <h3>{inspected?.kind === 'edge' ? '边引用' : '实体引用'} · {display(selection)}</h3>
          <button type="button" className="sc-mini-btn" title="复制 JSON" onClick={() => {
            navigator.clipboard?.writeText(JSON.stringify(selection, null, 2))
            setCopied(true); setTimeout(() => setCopied(false), 1500)
          }}>{copied ? <Check size={13}/> : <Copy size={13}/>}{copied ? '已复制' : '复制'}</button>
        </div>
        {inspected?.src && inspected?.dst && <small>{display(inspected.src)} → {display(inspected.dst)}</small>}
        {inspected && inspected.comps.length > 0 && <div className="wg-inspector-comps">
          {inspected.comps.map(comp => {
            const fields = inspected.props[comp] ?? {}
            const entries = Object.entries(fields)
            return <div className="wg-comp-card" key={comp}>
              <strong>{comp}</strong>
              {entries.length > 0 ? <div className="wg-comp-fields">
                {entries.map(([k, v]) => <div className="wg-comp-row" key={k}>
                  <span>{k}</span><code>{display(v)}</code>
                </div>)}
              </div> : <small>标记组件（无字段）</small>}
            </div>
          })}
        </div>}
        {inspected?.kind === 'node' && selection.t === 'ref' && <button type="button" onClick={() => {
          setGraphSeed(selection.v as components['schemas']['WorldGraphNode']['id'])
          openPage('builtin.world_graph')
        }}><Share2 size={13}/>在世界图中以此为种子展开</button>}
        <details open={!inspected}>
          <summary><small>原始引用 JSON</small></summary>
          <pre>{JSON.stringify(selection, null, 2)}</pre>
        </details>
        <button type="button" onClick={() => { setSelection(undefined); setInspected(undefined) }}>返回定义检查器</button>
      </div> :
        atlas.inspector ?? <p className="sc-empty-hint">尚未选中定义或实体。点击看板中的实体芯片或在蓝图图谱中选择定义即可检查。</p>
      case 'builtin.timeline': return client.capabilities.timeline ? <HistoryView key={lock.revision} id={client.id} branch={branch}
        head={lock.revision} cache={cache} load={client.timeline} inspect={inspect}/> : <small>当前宿主不提供提交历史。</small>
      case 'builtin.receipts': return runner.receipts
      case 'builtin.resume': return runner.resume
      case 'builtin.raw_workbench':
      case 'builtin.action_runner':
        if (raw) return <p className="sc-empty-hint">操作表单已在中央原始执行台打开。</p>
        if (tool.builtin === 'builtin.raw_workbench' && docks.visible('builtin.action_runner')) {
          return <button type="button" onClick={() => openPage('builtin.raw_workbench')}>在中央打开原始执行台</button>
        }
        return runner.editor
      default: return <Widget module={tool.module!} path={`dock/${tool.id}`}/>
    }
  }
  const header = <div className="sc-controls">
    {props.toolbar}
    <label className="sc-scope"><span>作用域</span><select aria-label="作用域" value={scope} onChange={e => {
      if (leave.current?.() !== false) setScope(e.target.value)
    }}>{scopes.map(name => <option key={name}>{name}</option>)}</select></label>
    <div className="sc-controls-right">
      {runner.pending && <button type="button" className={`sc-alert-btn${runner.blocked ? ' sc-alert-danger' : ''}`}
        onClick={() => docks.reveal('builtin.resume')}>
        <TimerReset size={13}/>待处理任务{runner.taskCount > 0 && <span className="sc-pill">{runner.taskCount}</span>}
      </button>}
      {!!warnings.length && <button type="button" className="sc-warn-btn" onClick={() => show('warnings')}>
        <TriangleAlert size={13}/><span>配置提示</span><span className="sc-pill">{warnings.length}</span>
      </button>}
      <button type="button" className="sc-settings" aria-label="自定义布局" title="自定义布局" disabled={!settings}
        onClick={() => show('settings')}><Settings2 size={14}/><span>自定义布局</span></button>
    </div>
  </div>
  return <StudioContext.Provider value={studio}>
    <IdeShell docks={docks} header={header} renderWindow={renderWindow} badges={badges}>
      <Canvas canvas={canvas} builtins={{ atlas: <div className="sc-graph">
        <div className="row">{!docks.visible('builtin.atlas_dir') && <button onClick={() => docks.reveal('builtin.atlas_dir')}>蓝图目录</button>}
          {!docks.visible('builtin.inspector') && <button onClick={() => docks.reveal('builtin.inspector')}>检查定义</button>}</div>{atlas.graph}</div>,
        worldGraph: <WorldGraphView full initialSeed={graphSeed} initialHops={graphSeed ? 1 : 0}/>,
        raw: runner.editor }}/>
    </IdeShell>
    {popup === 'settings' && settings && <Suspense fallback={<p role="status">正在加载配置编辑器…</p>}>
      <ConfigEditor settings={settings} close={() => show(undefined)} saved={refresh}/>
    </Suspense>}
    {popup === 'warnings' && <Dialog title="配置提示" close={() => show(undefined)}>
      {warnings.map((text, i) => <p className="bp-warning" key={i}>{text}</p>)}
    </Dialog>}
  </StudioContext.Provider>
}

function Outline({ active, packages, open }: {
  active?: string; packages: StudioTarget['lock']['packages']; open(name: string): void
}) {
  const { client, config, variables, setVariable } = useStudio()
  const [search, setSearch] = useState('')
  const query = search.trim().toLowerCase()
  const pages = Object.entries(config.workspace.pages).filter(([id, page]) => `${id} ${page.title}`.toLowerCase().includes(query))
  const fields = Object.entries(config.variables ?? {}).filter(([name, field]) => `${name} ${field.label}`.toLowerCase().includes(query))
  const packs = packages.filter(pkg => pkg.id.toLowerCase().includes(query))
  return <div className="sc-outline">
    <div className="sc-world">
      <Globe2 size={14}/>
      <strong title={client.id}>{client.id}</strong>
      <small>{packages.length} 蓝图</small>
    </div>
    <label className="sc-search">
      <Search size={13}/>
      <input type="search" aria-label="搜索工作台" placeholder="筛选页面、变量、蓝图…"
        value={search} onChange={e => setSearch(e.target.value)}/>
      {search && <button type="button" className="sc-search-clear" aria-label="清除搜索" onClick={() => setSearch('')}><X size={12}/></button>}
    </label>
    {pages.length > 0 && <details open><summary><ChevronDown/><FileText/>页面<small>{pages.length}</small></summary>
      <div className="sc-outline-list">
        {pages.map(([key, spec]) => <button type="button" key={key} aria-label={`打开 ${spec.title}`} aria-pressed={key === active}
          onClick={() => open(key)}>
          {spec.builtin === 'builtin.raw_workbench' ? <Terminal/>
            : spec.builtin === 'builtin.atlas' ? <Network/>
            : spec.builtin === 'builtin.world_graph' ? <Share2/>
            : <FileText/>}
          <span>{spec.title}</span>
          {spec.params && Object.keys(spec.params).length > 0 && <small className="sc-param-dot" title="需要参数">参数</small>}
        </button>)}
      </div>
    </details>}
    {fields.length > 0 && <details open><summary><ChevronDown/><SlidersHorizontal/>变量<small>{fields.length}</small></summary>
      <div className="sc-outline-vars">
        {fields.map(([name, spec]) => <VariableInput key={name} name={name} spec={spec} value={variables[name]}
          onChange={value => setVariable(name, value)}/>)}
      </div>
    </details>}
    {packs.length > 0 && <details open><summary><ChevronDown/><Layers3/>已锁定蓝图<small>{packs.length}</small></summary>
      <div className="sc-outline-list">
        {packs.map(pkg => <div className="sc-package" key={pkg.id} title={`${pkg.id} v${pkg.version}`}><span>{pkg.id}</span><small>v{pkg.version}</small></div>)}
      </div>
    </details>}
    {!pages.length && !fields.length && !packs.length && <p className="sc-empty-hint">未找到匹配项</p>}
  </div>
}
