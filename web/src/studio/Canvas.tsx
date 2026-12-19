import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ChevronDown, FileText, Network, PanelsTopLeft, Pin, Plus, Search, Share2, Terminal, X } from 'lucide-react'
import { useStudio } from './context'
import { PageView, VariableInput } from './widgets'
import { activate, closeTab, initialParams, instance, reconcileCanvas, restoreCanvas, serializeCanvas, tabTitle, togglePin } from './tabs'
import type { PageSpec, StudioConfig, TabInstance } from './schema'

export function Dialog({ title, close, children, wide }: { title: string; close: () => void; children: ReactNode; wide?: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])
  return <dialog className={`sc-dialog${wide ? ' sc-wide' : ''}`} ref={dialog} aria-label={title}
    onCancel={e => { e.preventDefault(); close() }}>
    <div className="between sc-dialog-head"><h2>{title}</h2><button type="button" aria-label="关闭对话框" onClick={close}><X size={15}/></button></div>
    {children}
  </dialog>
}

interface Prompt { page: string; input: Record<string, unknown>; error?: string; replace?: number }
export function useCanvas(config: StudioConfig, scope: string, key: string, canRemember: boolean) {
  const memory = useMemo(() => new Map<string, unknown>(), [config])
  const dirty = useMemo(() => new Set<string>(), [config])
  const [remembered] = useState(() => new Set<string>())
  const pages = config.workspace.pages
  const [state, set] = useState(() => {
    let data: string | null = null
    try { data = sessionStorage.getItem(key) } catch { /* Private browsing. */ }
    return restoreCanvas(config, scope, data, canRemember ? remembered : undefined)
  })
  const [prompt, ask] = useState<Prompt>()
  const [menu, showMenu] = useState<'new' | 'all'>()
  const [previous, setPrevious] = useState(pages)
  if (previous !== pages) {
    setPrevious(pages)
    set(reconcileCanvas(state, previous, pages))
    ask(undefined)
    showMenu(undefined)
  }
  const active = state.open_tabs.find(t => t.id === state.active_tab_id)
  useEffect(() => {
    try { sessionStorage.setItem(key, serializeCanvas(state, pages, scope, remembered)) } catch { /* Keep the in-memory session. */ }
  }, [key, state, pages, scope, remembered])

  function openPage(page: string, input: Record<string, unknown> = {}, replace?: number) {
    showMenu(undefined)
    if (!Object.hasOwn(pages, page)) {
      set(s => ({ ...s, warnings: [...s.warnings, `页面不可用：${page}`] })); return
    }
    const values = initialParams(pages[page], input)
    try {
      const tab = instance(pages, scope, page, values)
      set(s => activate(s, tab))
    } catch {
      ask({ page, input: values, replace })
    }
  }
  function close(tab: TabInstance) {
    const prefix = tab.id + '/'
    if (tab.pinned || ([...dirty].some(k => k.startsWith(prefix)) && !confirm('放弃本页未提交的表单草稿？'))) return
    for (const collection of [memory, dirty]) for (const k of collection.keys()) if (k.startsWith(prefix)) collection.delete(k)
    remembered.delete(tab.id)
    set(s => closeTab(s, tab.id))
  }
  return { active, state, set, openPage, close, prompt, ask, menu, showMenu, memory, dirty, remembered, canRemember }
}

type Controller = ReturnType<typeof useCanvas>
function Parameters({ canvas, prompt }: { canvas: Controller; prompt: Prompt }) {
  const { config, scope } = useStudio()
  const { page, input, error, replace } = prompt
  const spec = config.workspace.pages[page]
  const fields = Object.entries(spec.params ?? {})
  const [remember, setRemember] = useState(false)
  const close = () => canvas.ask(undefined)
  return <Dialog title={`打开${spec.title}`} close={close}>
    <form className="stack" onSubmit={event => {
      event.preventDefault()
      try {
        const tab = instance(config.workspace.pages, scope, page, input)
        if (remember) canvas.remembered.add(tab.id)
        canvas.set(s => activate({ ...s, unbound: s.unbound.filter((_, i) => i !== replace) }, tab))
        close()
      } catch (e) { canvas.ask({ ...prompt, error: String(e) }) }
    }}>
      {fields.map(([name, field]) => <VariableInput key={name} name={name} spec={field} value={input[name]}
        onChange={value => canvas.ask({ ...prompt, input: { ...input, [name]: value }, error: undefined })}/>)}
      {canvas.canRemember && fields.length > 0 && fields.every(([, field]) => field.type.startsWith('ref(')) &&
        <label className="row"><input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)}/>
          在此浏览器标签中记住本作用域的实体 ID（仅限非敏感内容）</label>}
      {error && <p role="alert" className="error">{error}</p>}
      <div className="sc-actions"><button type="button" onClick={close}>取消</button><button className="primary">打开页面</button></div>
    </form>
  </Dialog>
}

function Viewport({ tab, full, children }: { tab: TabInstance; full?: boolean; children: ReactNode }) {
  const { memory } = useStudio()
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const node = ref.current!
    const key = tab.id + '/scroll'
    node.scrollTop = Number(memory.get(key) ?? 0)
    function save() { memory.set(key, node.scrollTop) }
    node.addEventListener('scroll', save)
    return () => node.removeEventListener('scroll', save)
  }, [tab.id, memory])
  return <div className={`sc-body${full ? ' sc-body-full' : ''}`} ref={ref}>{children}</div>
}

function PageIcon({ spec }: { spec?: PageSpec }) {
  if (spec?.builtin === 'builtin.raw_workbench') return <Terminal size={13}/>
  if (spec?.builtin === 'builtin.atlas') return <Network size={13}/>
  if (spec?.builtin === 'builtin.world_graph') return <Share2 size={13}/>
  return <FileText size={13}/>
}

function MenuDialog({ mode, canvas, pages, select, title }: {
  mode: 'new' | 'all'; canvas: Controller; pages: Record<string, PageSpec>
  select(tab: TabInstance): void; title(tab: TabInstance): string
}) {
  const [filter, setFilter] = useState('')
  const query = filter.trim().toLowerCase()
  const entries = Object.entries(pages)
  const tabs = canvas.state.open_tabs
  const showFilter = (mode === 'new' ? entries.length : tabs.length) > 4
  const matchedPages = entries.filter(([key, page]) => !query || `${key} ${page.title}`.toLowerCase().includes(query))
  const matchedTabs = tabs.filter(tab => !query || `${tab.page} ${title(tab)}`.toLowerCase().includes(query))
  return <Dialog title={mode === 'new' ? '新建页面' : '全部标签'} close={() => canvas.showMenu(undefined)}>
    {showFilter && <label className="sc-search">
      <Search size={13}/>
      <input type="search" aria-label="筛选列表" placeholder={mode === 'new' ? '搜索页面模板…' : '搜索已打开的标签…'}
        value={filter} onChange={e => setFilter(e.target.value)}/>
      {filter && <button type="button" className="sc-search-clear" aria-label="清除筛选" onClick={() => setFilter('')}><X size={12}/></button>}
    </label>}
    <div className="sc-pages">
      {mode === 'new' ? (matchedPages.length ? matchedPages.map(([key, page]) => {
        const paramCount = page.params ? Object.keys(page.params).length : 0
        return <button type="button" key={key} aria-label={page.title} onClick={() => canvas.openPage(key)}>
          <span className="sc-page-item-title"><PageIcon spec={page}/><span>{page.title}</span>
            {paramCount > 0 && <span className="sc-mini-tag">需参数</span>}
            {page.builtin && <span className="sc-mini-tag sc-mini-tag-muted">内置</span>}
          </span>
          <small>{key}</small>
        </button>
      }) : <p className="sc-empty-hint">未找到匹配的页面模板</p>) : (matchedTabs.length ? matchedTabs.map(tab => {
        const isCurrent = tab === canvas.active
        return <div className="sc-tab-row" key={tab.id}>
          <button type="button" className="sc-tab-row-main" aria-pressed={isCurrent} onClick={() => select(tab)}>
            <PageIcon spec={pages[tab.page]}/><span>{title(tab)}</span>
            {tab.pinned && <span className="sc-mini-tag">固定</span>}
            {isCurrent && <span className="sc-mini-tag sc-mini-tag-ok">当前</span>}
          </button>
          {!tab.pinned && <button type="button" className="sc-tab-row-close" aria-label={`关闭 ${title(tab)}`}
            onClick={() => canvas.close(tab)}><X size={13}/></button>}
        </div>
      }) : <p className="sc-empty-hint">没有匹配的标签页</p>)}
    </div>
  </Dialog>
}

export function Canvas({ canvas, builtins }: { canvas: Controller; builtins: { atlas: ReactNode; raw: ReactNode; worldGraph: ReactNode } }) {
  const { config } = useStudio()
  const { state, active, menu, showMenu, set, openPage } = canvas
  const pages = config.workspace.pages
  const tabList = useRef<HTMLDivElement>(null)
  const current = useRef<HTMLButtonElement>(null)
  const spec = active && pages[active.page]
  useLayoutEffect(() => { current.current?.scrollIntoView({ inline: 'nearest', block: 'nearest' }) }, [active])
  const title = (tab: TabInstance) => tabTitle(tab, pages[tab.page])
  function select(tab: TabInstance) { set(s => activate(s, tab)); showMenu(undefined) }
  const full = !!spec && (spec.builtin === 'builtin.atlas' || spec.builtin === 'builtin.world_graph' || (!spec.builtin && spec.fit === 'fill'))
  return <section className="sc-canvas" aria-label="中央工作区">
    <div className="sc-strip">
      <div role="group" aria-label="打开的页面" className="sc-tabs" ref={tabList}>
        {state.open_tabs.map((tab, index) => <div className="sc-tab" data-active={tab === active} data-pinned={tab.pinned} key={tab.id}
          onAuxClick={e => { if (e.button === 1 && !tab.pinned) { e.preventDefault(); canvas.close(tab) } }}>
          <button type="button" ref={tab === active ? current : undefined} aria-pressed={tab === active} title={title(tab)}
            onClick={() => select(tab)} onKeyDown={event => {
              const offset = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
              if (!offset) return
              event.preventDefault()
              const target = (index + offset + state.open_tabs.length) % state.open_tabs.length
              select(state.open_tabs[target])
              tabList.current?.querySelectorAll<HTMLButtonElement>('.sc-tab > button:first-child')[target]?.focus()
            }}><PageIcon spec={pages[tab.page]}/><span>{title(tab)}</span></button>
          <button type="button" className="sc-pin" title={tab.pinned ? '取消固定' : '固定'} aria-label={`${tab.pinned ? '取消固定' : '固定'} ${title(tab)}`}
            onClick={() => set(s => togglePin(s, tab))}><Pin size={11} fill={tab.pinned ? 'currentColor' : 'none'}/></button>
          {!tab.pinned && <button type="button" className="sc-close" aria-label={`关闭 ${title(tab)}`} onClick={() => canvas.close(tab)}><X size={13}/></button>}
        </div>)}
      </div>
      <div className="sc-strip-actions">
        <button type="button" aria-label="新建页面" title="新建页面" onClick={() => showMenu('new')}><Plus size={15}/></button>
        <button type="button" aria-label="全部标签" title="全部标签" onClick={() => showMenu('all')}>
          <ChevronDown size={15}/>{state.open_tabs.length > 0 && <small className="sc-tab-count">{state.open_tabs.length}</small>}
        </button>
      </div>
    </div>
    {(state.unbound.length > 0 || state.warnings.length > 0) && <div className="sc-notices">
      {state.warnings.map((warning, i) => <div className="between" key={i}><span>{warning}</span><button type="button" aria-label="关闭提示"
        onClick={() => set(s => ({ ...s, warnings: s.warnings.filter((_, k) => i !== k) }))}><X size={13}/></button></div>)}
      {state.unbound.map((name, i) => <div className="row" key={i}>
        <button type="button" onClick={() => openPage(name, {}, i)}>重新绑定 · {pages[name].title}</button>
        <button type="button" aria-label="移除未绑定页面" onClick={() => set(s => ({ ...s, unbound: s.unbound.filter((_, k) => k !== i) }))}><X size={13}/></button>
      </div>)}
    </div>}
    {active && spec ? <Viewport key={active.id} tab={active} full={full}>
      {spec.builtin === 'builtin.atlas' ? builtins.atlas
        : spec.builtin === 'builtin.world_graph' ? builtins.worldGraph
        : spec.builtin === 'builtin.raw_workbench' ? builtins.raw
        : <PageView tab={active}/>}
    </Viewport> : <div className="sc-empty"><PanelsTopLeft size={28}/><h2>没有打开的页面</h2>
      <p>从左侧大纲或点击下方按钮打开看板、世界图、蓝图图谱或原始执行台。</p>
      <button type="button" className="primary" onClick={() => showMenu('new')}><Plus size={15}/>新建页面</button></div>}
    {menu && <MenuDialog mode={menu} canvas={canvas} pages={pages} select={select} title={title}/>}
    {canvas.prompt && <Parameters canvas={canvas} prompt={canvas.prompt}/>}
  </section>
}
