import {
  createContext, Fragment, useContext, useLayoutEffect, useReducer, useRef,
  useState, useSyncExternalStore, type ReactNode,
} from 'react'
import type { components } from '../gen/api'
import { Activity, AlertCircle, Braces, FileText, GitCommitHorizontal, List, Network, Play, Puzzle, RefreshCw, Search, Share2, SlidersHorizontal, Table as TableIcon, TriangleAlert, X } from 'lucide-react'
import { useStudio, type StudioState } from './context'
import { CustomViewHost } from './CustomViewHost'
import { DagViz } from './DagViz'
import { GraphViz } from './GraphViz'
import { WorldGraphView } from './WorldGraphView'
import type {
  ActionPreset, FieldSpec, LayoutChild, LayoutNode, ModuleSpec, TabInstance, VariableSpec, VizSpec,
} from './schema'
import {
  bindings, canonical, checkOptions, display, MissingInput, own, partialArgs, prepareQuery,
  toRows, variableValue, warning, type ReadResource, type Row, type Source,
} from './studioData'
import { newForm, readForm, WorkbenchFields, type FormValues } from './WorkbenchFields'
import type { Value } from './workbenchValues'
import './workbench.css'
import './widgets.css'

type Done = components['schemas']['Done']
const Page = createContext<TabInstance | undefined>(undefined)

function useMemory<T>(key: string, initial: T): [T, (value: T) => void] {
  const { memory } = useStudio()
  const [, update] = useReducer(n => n + 1, 0)
  return [memory.has(key) ? memory.get(key) as T : initial, value => {
    if (value === undefined) memory.delete(key)
    else memory.set(key, value)
    update()
  }]
}

function useScroll(path: string) {
  const { memory } = useStudio()
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const node = ref.current
    if (!node) return
    const key = path + '/scroll'
    const saved = memory.get(key) as number[] | undefined
    if (saved) [node.scrollTop, node.scrollLeft] = saved
    const save = () => memory.set(key, [node.scrollTop, node.scrollLeft])
    node.addEventListener('scroll', save)
    return () => node.removeEventListener('scroll', save)
  }, [memory, path])
  return ref
}

function message(error: unknown) { return error instanceof Error ? error.message : String(error) }
function Problem({ error }: { error: unknown }) {
  return error instanceof MissingInput ? <p className="sw-hint">{error.message}</p> :
    <div role="alert" className="error sw-alert"><TriangleAlert size={14}/><span>配置与当前蓝图不兼容 · {message(error)}</span></div>
}

function Raw({ done }: { done: Done }) {
  const [open, setOpen] = useState(false)
  return <details className="sw-raw" onToggle={e => setOpen(e.currentTarget.open)}><summary>原始数据 · #{done.revision}</summary>
    {open && <pre>{JSON.stringify(done, null, 2)}</pre>}
  </details>
}

function Result({ read, children }: { read: ReadResource; children: (done: Done) => ReactNode }) {
  const { showTasks } = useStudio()
  const { entry } = read
  const { data, error } = useSyncExternalStore(entry.subscribe, entry.snapshot, entry.snapshot)
  if (error && read.errorCode === 'NOT_FOUND') return <div className="sw-missing" role="status">
    <div className="sw-missing-head"><AlertCircle size={15}/><strong>目标不存在或尚未初始化</strong></div>
    <small>请核对当前参数，或先执行初始化操作。</small>
    <details><summary>查询详情</summary><pre>{error}</pre></details>
    <button type="button" onClick={read.retry}><RefreshCw size={12}/>重新查询</button>
  </div>
  if (error) return <div role="alert" className="error sw-alert"><span>{error}</span><button type="button" onClick={read.retry}>重试</button></div>
  if (!data) return <div className="sw-loading" role="status">正在查询…</div>
  if (data.status !== 'done') return <button type="button" className="sw-pending-btn" onClick={showTasks}>
    待补{data.status === 'needs_search' ? '检索结果' : '覆盖层数据'} · 查看任务</button>
  const alert = warning(data)
  let content: ReactNode
  try { content = children(data) } catch (e) { content = <Problem error={e}/> }
  return <>{alert && <div role="alert" className="error sw-alert"><TriangleAlert size={14}/><span>{alert}</span></div>}
    <div className="sw-content">{content}</div>
    <Raw done={data}/>
  </>
}

function Query({ source, path, tab, children }: {
  source: Source; path?: string; tab?: TabInstance; children: (done: Done) => ReactNode
}) {
  const studio = useStudio()
  const [manual, run] = useMemory(path + '/manual', '')
  try {
    const request = prepareQuery(studio, source, tab)
    if (source.auto_run === false) {
      const key = canonical(request)
      if (manual !== key) return <button type="button" className="sw-run-btn" onClick={() => run(key)}><Play size={12}/>运行查询</button>
    }
    return <Result read={studio.reads.resource(request)}>{children}</Result>
  } catch (e) { return <Problem error={e}/> }
}

type InputProps = { name: string; spec: VariableSpec; value: unknown; onChange(value: unknown): void }

function Candidates({ name, spec, value, onChange }: InputProps) {
  const { config, scope } = useStudio()
  const source = spec.options_from!
  try {
    const group = own(config.variables, name) === spec ? config.variables :
      Object.values(config.workspace.pages).find(page => own(page.params, name) === spec)?.params
    if (group) checkOptions(group, name)
  } catch (e) { return <Problem error={e}/> }
  return <Query source={source}>{done => {
    const rows = toRows(done.data)
    const options = rows.map(row => {
      const field = own(row, source.value_field)
      const label = source.label_field ? own(row, source.label_field) : field
      if (!field || !label) throw new Error(`缺少候选字段 ${!field ? source.value_field : source.label_field}`)
      return { raw: variableValue(name, spec, field.raw, scope), label: label.display }
    })
    if (!options.length) return <small>暂无候选</small>
    let selected = -1
    try {
      const key = canonical(variableValue(name, spec, value, scope))
      selected = options.findIndex(o => canonical(o.raw) === key)
    } catch { /* Manual input may still be incomplete. */ }
    return <select aria-label={`${spec.label}候选`} value={selected} onChange={e => onChange(options[Number(e.target.value)]?.raw)}>
      <option value={-1}>选择候选…</option>
      {options.map(({ label }, i) => <option key={i} value={i}>{label}</option>)}
    </select>
  }}</Query>
}

export function VariableInput(props: InputProps) {
  const { name, spec, value, onChange } = props
  const common = { value: value == null ? '' : display(value), 'aria-label': spec.label }
  return <div className="sw-variable">
    <label>{spec.label}{spec.type === 'bool' ?
      <select {...common} onChange={e => onChange(e.target.value === '' ? undefined : e.target.value === 'true')}>
        <option value="">请选择</option><option value="true">是</option><option value="false">否</option>
      </select> : <input {...common} type={spec.type === 'int' || spec.type === 'float' ? 'number' : 'text'}
        step={spec.type === 'float' ? 'any' : undefined}
        placeholder={spec.placeholder ?? `${name} · ${spec.type}`} onChange={e => onChange(e.target.value || undefined)}/>}
    </label>
    {spec.options_from && <Candidates {...props}/>}
  </div>
}

type ActionProps = { action: string | ActionPreset; label?: string; row?: Row; bind?: Record<string, unknown> }
function actionInfo(studio: StudioState, action: ActionProps['action']) {
  const preset = typeof action === 'string' ? own(studio.config.actions, action) : action
  if (!preset) throw new Error(`未知动作模板 ${action}`)
  const { op } = preset
  const info = own(studio.schema.ops.actions, op)
  if (!info || own(studio.schema.ops.queries, op) || own(studio.schema.views, op)) throw new Error(`不是可用动作 ${op}`)
  const permission = info.required_perm
  const supported = permission === 'read' || permission === 'write' || (permission === 'author' && studio.client.capabilities?.author)
  const reason = !supported ? `当前工作台不支持 ${permission} 权限` : !studio.scope ? '请选择作用域' : ''
  const label = preset.label ?? own(studio.config.labels?.ops, op) ?? op
  return { preset, ...info, label, reason }
}

function ActionButton({ action, label, row, bind }: ActionProps) {
  const studio = useStudio(), tab = useContext(Page)
  try {
    const info = actionInfo(studio, action)
    const { op, defaults } = info.preset
    const args = partialArgs(studio, info.params, bindings(studio, tab, defaults, bind, row))
    return <span><button type="button" title={op} disabled={!!info.reason}
      onClick={() => studio.openAction(op, structuredClone(args), tab?.id)}>{label ?? info.label}</button>
      {info.reason && <small>{info.reason}</small>}</span>
  } catch (e) { return <span><button type="button" disabled>{label ?? '动作不可用'}</button> <Problem error={e}/></span> }
}

function InlineForm({ path, action }: { path: string; action: ActionProps['action'] }) {
  const studio = useStudio(), tab = useContext(Page)
  const key = path + '/form'
  const [draft, save] = useMemory<FormValues | undefined>(key, undefined)
  const [error, setError] = useState('')
  function change(next?: FormValues) {
    if (next) studio.dirty.add(key)
    else studio.dirty.delete(key)
    save(next)
    setError('')
  }
  try {
    const { params, preset, reason, label } = actionInfo(studio, action)
    const { op, defaults, hidden_params } = preset
    const { scope, schema, config } = studio
    const form = draft ?? newForm(params, partialArgs(studio, params, bindings(studio, tab, defaults)))
    const visible = Object.fromEntries(Object.entries(params).filter(([name]) =>
      !hidden_params?.includes(name) || !Object.hasOwn(defaults ?? {}, name)))
    return <form className="workbench stack" onSubmit={event => {
      event.preventDefault()
      if (reason) return
      try { studio.openAction(op, readForm(params, form, scope, schema.enums ?? {}), tab?.id) }
      catch (e) { setError(message(e)) }
    }}>
      <WorkbenchFields params={visible} form={form} scope={scope} enums={schema.enums ?? {}}
        labels={config.labels?.params} onChange={change}/>
      <div className="row"><button disabled={!!reason}>{label} · 打开执行器</button>
        {draft && <button type="button" onClick={() => change()}>重置表单</button>}
        <small>{op} {reason}</small></div>
      {error && <span className="error" role="alert">{error}</span>}
    </form>
  } catch (e) { return <Problem error={e}/> }
}

function CellValue({ row, spec }: { row: Row; spec: FieldSpec }) {
  const studio = useStudio(), tab = useContext(Page)
  const cell = own(row, spec.field)
  if (!cell) return <small>缺少字段 {spec.field}</small>
  const { raw, display: text, ref } = cell
  let click: (() => void) | undefined
  try {
    const { click_set_var: name, click_open_page: target } = spec
    if (name && target) throw new Error('不能同时设置变量和打开页面')
    if (name) {
      const variable = own(studio.config.variables, name)
      if (!variable) throw new Error(`未知变量 ${name}`)
      const value = variableValue(name, variable, raw, studio.scope)
      click = () => studio.setVariable(name, value)
    } else if (target) {
      const page = own(studio.config.workspace.pages, target.page)
      if (!page) throw new Error(`未知页面 ${target.page}`)
      const params = Object.fromEntries(Object.entries(page.params ?? {}).map(([key, v]) => [key, v.type]))
      const args = partialArgs(studio, params, bindings(studio, tab, undefined, target.bind, row))
      click = () => studio.openPage(target.page, args)
    } else if (ref) click = () => studio.select(raw)
  } catch (e) { return <span><button type="button" disabled>{text}</button> <small>{message(e)}</small></span> }
  if (!click) return <>{text}</>
  return <button type="button" className={ref ? 'chip' : undefined}
    title={ref ? canonical(ref) : undefined} aria-pressed={ref && canonical(studio.selection) === canonical(raw)}
    onClick={click}>{text || '空字符串'}</button>
}

function Table({ viz, rows, path }: { viz: Extract<VizSpec, { type: 'table' }>; rows: Row[]; path: string }) {
  const { columns, row_actions: actions } = viz
  const [filter, setFilter] = useMemory(path + '/filter', '')
  const [selected, select] = useMemory(path + '/selected', '')
  const [sort, setSort] = useMemory(path + '/sort', { field: '', order: 1 })
  const visible = rows.filter(row => !filter || columns.some(c => own(row, c.field)?.display.toLowerCase().includes(filter.toLowerCase())))
  if (sort.field) visible.sort((a, b) => sort.order * (own(a, sort.field)?.display ?? '').localeCompare(
    own(b, sort.field)?.display ?? '', undefined, { numeric: true }))
  return <div className="sw-table-wrap">
    <div className="sw-table-bar">
      <div className="sw-table-search">
        <Search size={12}/>
        <input aria-label="筛选行" placeholder="筛选…" value={filter} onChange={e => setFilter(e.target.value)}/>
        {filter && <button type="button" className="sw-clear" aria-label="清除筛选" onClick={() => setFilter('')}><X size={11}/></button>}
      </div>
      <small className="sw-table-count">{filter ? `${visible.length} / ${rows.length}` : `${rows.length} 项`}</small>
    </div>
    {!visible.length ? <p className="sw-hint">无匹配记录</p> : <div className="sw-table-scroll"><table><thead><tr>
      {columns.map(({ field, label }, i) => <th key={i} aria-sort={field !== sort.field ? 'none' : sort.order > 0 ? 'ascending' : 'descending'}>
        <button type="button" onClick={() => setSort({ field, order: field === sort.field ? -sort.order : 1 })}>
          {label ?? field}{field === sort.field && <span className="sw-sort-mark">{sort.order > 0 ? ' ↑' : ' ↓'}</span>}</button></th>)}
      {!!actions?.length && <th className="sw-col-actions">操作</th>}
    </tr></thead><tbody>{visible.map((row, i) => {
      const key = canonical(Object.fromEntries(Object.entries(row).map(([k, v]) => [k, v.raw])))
      return <tr key={i} aria-selected={selected === key} onClick={() => select(key)}>
        {columns.map((spec, j) => <td key={j} data-label={spec.label ?? spec.field}><CellValue row={row} spec={spec}/></td>)}
        {!!actions?.length && <td className="sw-col-actions"><div className="sw-row-actions">{actions.map((action, j) => <ActionButton key={j} {...action} row={row}/>)}</div></td>}
      </tr>
    })}</tbody></table></div>}
  </div>
}

function visualize(viz: VizSpec, data: Value, path: string, studio: StudioState, tab?: TabInstance) {
  if (viz.type === 'raw') return <pre>{JSON.stringify(data, null, 2)}</pre>
  const rows = toRows(data), row = rows[0]
  if (!row) return <p className="sw-hint">{('empty_text' in viz && viz.empty_text) || '暂无数据'}</p>
  switch (viz.type) {
    case 'stat': return <strong className="sw-stat"><CellValue row={row} spec={viz}/> {viz.unit}</strong>
    case 'kv': return <dl className="sw-kv">{(viz.fields ?? Object.keys(row).map((field): FieldSpec => ({ field }))).map((spec, i) =>
      <Fragment key={i}><dt>{spec.label ?? spec.field}</dt><dd><CellValue row={row} spec={spec}/></dd></Fragment>)}</dl>
    case 'table': return <Table path={path} rows={rows} viz={viz}/>
    case 'feed': return <div className="sw-feed">{rows.map((record, i) => <article key={i}>
      {viz.title_field && <strong className="sw-feed-title"><CellValue row={record} spec={{ field: viz.title_field }}/></strong>}
      <p><CellValue row={record} spec={{ field: viz.text_field }}/></p>
      {!!viz.meta_fields?.length && <div className="sw-feed-meta">{viz.meta_fields.map(field =>
        <small key={field}><span>{field}</span><CellValue row={record} spec={{ field }}/></small>)}</div>}
    </article>)}</div>
    case 'graph': return <GraphViz viz={viz} rows={rows} studio={studio} tab={tab}/>
    case 'dag': return <DagViz viz={viz} rows={rows} studio={studio} tab={tab}/>
  }
}

export function Widget({ module, path }: { module: string | ModuleSpec; path: string }) {
  const studio = useStudio(), tab = useContext(Page)
  const { config } = studio
  const spec = typeof module === 'string' ? own(config.modules, module) : module
  const scroll = useScroll(path)
  const Icon = spec?.kind === 'query'
    ? { stat: Activity, table: TableIcon, kv: List, feed: FileText, raw: Braces, graph: Network, dag: GitCommitHorizontal }[spec.viz.type]
    : spec?.kind === 'custom' ? Puzzle : spec?.kind === 'world_graph' ? Share2 : SlidersHorizontal
  return <div className="sw-widget" role="region" aria-label={spec?.title} data-size={spec?.size} data-kind={spec?.kind}>
    {!spec ? <div className="sw-widget-body"><Problem error={`未知模块 ${module}`}/></div> : <>
      <div className="sw-widget-head">
        <h3><Icon size={14}/><span>{spec.title}</span></h3>
        {spec.kind === 'query' && <small className="sw-widget-op" title={spec.source.op}>{spec.source.op.split('.').at(-1)}</small>}
        {spec.kind === 'custom' && <small className="sw-widget-op" title={`随包视图 ${spec.view}`}>{spec.view}</small>}
        {spec.kind === 'world_graph' && <small className="sw-widget-op">{spec.display?.lock_filters ? '裁剪视图' : '世界图'}</small>}
      </div>
      <div className="sw-widget-body" ref={scroll}>
        {spec.kind === 'form' ? <InlineForm action={spec.action} path={path}/> :
          spec.kind === 'custom' ? <CustomViewHost spec={spec} studio={studio} tab={tab}/> :
          spec.kind === 'world_graph' ? <WorldGraphView presetFilter={spec.filter} presetDisplay={spec.display}
            clickSetVar={spec.click_set_var} clickOpenPage={spec.click_open_page}/> :
          <Query source={spec.source} path={path} tab={tab}>{done => visualize(spec.viz, done.data, path, studio, tab)}</Query>}
      </div>
    </>}
  </div>
}

function Split({ node, path }: { node: Extract<LayoutNode, { type: 'split' }>; path: string }) {
  const [ratios, set] = useMemory(path + '/ratios', node.children.map((_, i) => node.ratios?.[i] ?? 1))
  const horizontal = node.direction === 'horizontal'
  return <div className={`sw-split ${horizontal ? 'sw-across' : ''}`} data-weighted={!!node.ratios || node.resizable}>
    {node.children.map((child, i) => <Fragment key={i}>
      {i > 0 && node.resizable && <button className="sw-divider" type="button" aria-label={`调整分栏 ${i}`}
        onPointerDown={e => e.currentTarget.setPointerCapture(e.pointerId)} onPointerMove={e => {
          const bar = e.currentTarget
          if (!bar.hasPointerCapture(e.pointerId)) return
          const a = bar.previousElementSibling!.getBoundingClientRect(), b = bar.nextElementSibling!.getBoundingClientRect()
          move(i, horizontal ? (e.clientX - a.left) / (b.right - a.left) : (e.clientY - a.top) / (b.bottom - a.top))
        }} onKeyDown={e => {
          const keys = horizontal ? ['ArrowLeft', 'ArrowRight'] : ['ArrowUp', 'ArrowDown']
          if (!keys.includes(e.key)) return
          e.preventDefault()
          move(i, ratios[i - 1] / (ratios[i - 1] + ratios[i]) + (e.key === keys[0] ? -.05 : .05))
        }}/>}
      <div className="sw-slot" style={{ flexGrow: ratios[i] }}><Layout node={child} path={`${path}/${i}`}/></div>
    </Fragment>)}
  </div>
  function move(i: number, fraction: number) {
    const next = [...ratios], total = ratios[i - 1] + ratios[i]
    next[i - 1] = Math.min(.9, Math.max(.1, fraction)) * total
    next[i] = total - next[i - 1]
    set(next)
  }
}

function Layout({ node, path }: { node: LayoutChild; path: string }) {
  const [active, set] = useMemory(path + '/active', 0)
  if ('module' in node) return <Widget module={node.module} path={path}/>
  if (node.type === 'split') return <Split node={node} path={path}/>
  if (node.type === 'tabs') return <div className="sw-tabs">
    <div className="row">{node.children.map(({ title }, i) =>
      <button type="button" key={i} aria-pressed={i === active} onClick={() => set(i)}>{title}</button>)}</div>
    {node.children[active] && <Layout key={active} node={node.children[active]} path={`${path}/${active}`}/>}
  </div>
  if (node.type === 'grid') {
    const cols = node.columns ?? 12
    return <div className="sw-grid" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0,1fr))` }}>
      {node.children.map((child, i) => <div className="sw-slot" key={i} style={{ gridColumn: `span ${Math.min(cols, child.span ?? cols)}` }}>
        <Layout node={child} path={`${path}/${i}`}/></div>)}
    </div>
  }
  return <div className="sw-stack" data-gap={node.gap}>{node.children.map((child, i) =>
    <Layout key={i} node={child} path={`${path}/${i}`}/>)}</div>
}

export function PageView({ tab }: { tab: TabInstance }) {
  const { config } = useStudio()
  const page = own(config.workspace.pages, tab.page)
  const scroll = useScroll(tab.id + '/page')
  if (!page || page.builtin) return <Problem error={`未找到声明式页面 ${tab.page}`}/>
  const paramEntries = Object.entries(tab.params)
  return <Page.Provider value={tab}><div ref={scroll} className="sw-page" data-fit={page.fit ?? 'scroll'}>
    <div className="sw-page-head">
      <div className="sw-heading">
        <h2>{page.title}</h2>
        {paramEntries.map(([key, value]) => <span className="sw-param-chip" key={key}>
          <small>{page.params?.[key]?.label ?? key}</small>{display(value)}
        </span>)}
      </div>
      {!!page.toolbar?.length && <div className="row sw-toolbar">{page.toolbar.map((action, i) => <ActionButton key={i} action={action}/>)}</div>}
    </div>
    <Layout key={tab.id} path={tab.id + '/layout'} node={page.layout}/>
  </div></Page.Provider>
}
