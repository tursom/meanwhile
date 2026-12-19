import { createContext, useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import {
  Boxes, Check, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Clock, CodeXml, Ellipsis,
  EyeOff, FolderTree, History, Layers, LayoutGrid, List, Network, PanelBottom, PanelLeft, PanelRight,
  PanelsTopLeft, Play, ReceiptText, RotateCcw, Search, SlidersHorizontal, SquareTerminal, TimerReset,
  type LucideIcon,
} from 'lucide-react'
import type { DockPosition, LayoutPrefs, ToolWindowSpec } from './schema'
import './ideShell.css'

type Dock = Exclude<DockPosition, 'hidden'>
const positions: DockPosition[] = ['left', 'right', 'bottom', 'hidden']
const labels = { left: '左侧', right: '右侧', bottom: '底部', hidden: '隐藏' }
const positionIcons = { left: PanelLeft, right: PanelRight, bottom: PanelBottom, hidden: EyeOff }
const preferred = { left: 'builtin.variables', right: 'builtin.action_runner', bottom: 'builtin.receipts' }
export const FooterAction = createContext<HTMLDivElement | null>(null)
const icons = new Map<string, LucideIcon>([
  ['builtin.variables', SlidersHorizontal], ['builtin.atlas_dir', FolderTree], ['builtin.inspector', Search],
  ['builtin.action_runner', Play], ['builtin.receipts', ReceiptText], ['builtin.resume', TimerReset],
  ['builtin.timeline', History], ['builtin.raw_workbench', SquareTerminal],
  ...Object.entries({ boxes: Boxes, clock: Clock, code: CodeXml, history: History, layers: Layers, list: List,
    network: Network, play: Play, search: Search, terminal: SquareTerminal }),
])

function WindowIcon({ tool }: { tool: ToolWindowSpec }) {
  const Icon = icons.get(tool.icon?.toLowerCase() ?? '') ?? icons.get(tool.builtin ?? tool.id) ?? LayoutGrid
  return <Icon size={17} aria-hidden />
}

function position(prefs: LayoutPrefs, tool: ToolWindowSpec) {
  return Object.hasOwn(prefs.dock_overrides, tool.id) ? prefs.dock_overrides[tool.id] : tool.default_dock
}

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, Math.round(value)))
}

// Rebuild from the current registry rather than trusting IDs or extra fields in storage.
export function dockLayout(windows: ToolWindowSpec[], saved?: LayoutPrefs | null): LayoutPrefs {
  if (saved?.version !== 1) saved = null
  const overrides = saved?.dock_overrides
  function size(dock: Dock, fallback: number, min: number, max: number) {
    const value = saved?.sizes?.[dock]
    return typeof value === 'number' && Number.isFinite(value) ? clamp(value, min, max) : fallback
  }
  const prefs: LayoutPrefs = {
    version: 1,
    dock_overrides: Object.fromEntries(windows.flatMap(tool => {
      const to = overrides?.[tool.id]
      return to && positions.includes(to) && to !== tool.default_dock ? [[tool.id, to]] : []
    })),
    sizes: { left: size('left', 248, 220, 480), right: size('right', 368, 220, 480), bottom: size('bottom', 220, 140, Infinity) },
    active_window: { left: null, right: null, bottom: null },
  }
  for (const dock of ['left', 'right', 'bottom'] as const) {
    const id = saved?.active_window?.[dock]
    if (id === null || (!saved && dock === 'bottom')) continue
    const tools = windows.filter(tool => position(prefs, tool) === dock)
    prefs.active_window[dock] = tools.find(tool => tool.id === id)?.id
      ?? tools.find(tool => tool.id === preferred[dock])?.id ?? tools[0]?.id ?? null
  }
  return prefs
}

// No destination means reveal, including windows hidden by default or by the user.
export function placeWindow(windows: ToolWindowSpec[], prefs: LayoutPrefs, id: string, to?: DockPosition) {
  const tool = windows.find(item => item.id === id)
  if (!tool) return prefs
  let target = to ?? position(prefs, tool)
  if (!to && target === 'hidden') target = tool.default_dock === 'hidden' ? 'right' : tool.default_dock
  return dockLayout(windows, {
    ...prefs, dock_overrides: { ...prefs.dock_overrides, [id]: target },
    active_window: target === 'hidden' ? prefs.active_window : { ...prefs.active_window, [target]: id },
  })
}

function load(key: string) {
  let saved: LayoutPrefs | null = null
  try { saved = JSON.parse(localStorage.getItem(key) ?? 'null') } catch { /* storage is optional */ }
  return { key, saved, edited: false, drawer: null as Dock | null }
}

function viewport() {
  return { width: window.innerWidth, height: window.innerHeight, vh: window.innerHeight }
}

// Observe the mounted shell, which can be replaced independently of the session.
function useStage({ stage, setArea }: Docks) {
  const [measured, setMeasured] = useState(false)
  useLayoutEffect(() => {
    const node = stage.current!
    function measure() {
      const next = viewport()
      next.width = Math.min(next.width, node.clientWidth || next.width)
      next.height = node.clientHeight || next.height
      setArea(old => old.width === next.width && old.height === next.height && old.vh === next.vh ? old : next)
    }
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    window.addEventListener('resize', measure)
    measure()
    setMeasured(true)
    return () => { observer.disconnect(); window.removeEventListener('resize', measure) }
  }, [stage, setArea])
  return measured
}

export function useDocks(windows: ToolWindowSpec[], storageKey: string) {
  const stage = useRef<HTMLDivElement>(null)
  const [area, setArea] = useState(viewport)
  const [session, setSession] = useState(() => load(storageKey))
  const compact = area.width < 960 || area.height < 320
  if (session.key !== storageKey) setSession(load(storageKey))
  else if (!compact && session.drawer) setSession({ ...session, drawer: null })
  useEffect(() => {
    if (!session.edited) return
    try {
      if (session.saved) localStorage.setItem(session.key, JSON.stringify(session.saved))
      else localStorage.removeItem(session.key)
    } catch { /* retain the in-memory layout */ }
  }, [session.edited, session.key, session.saved])

  const prefs = dockLayout(windows, session.saved)
  // Narrow screens start closed, independently of the saved desktop tabs.
  const active: LayoutPrefs['active_window'] = compact ? { left: null, right: null, bottom: null } : prefs.active_window
  if (compact && session.drawer) active[session.drawer] = prefs.active_window[session.drawer]

  const edit = useCallback((change: (layout: LayoutPrefs) => LayoutPrefs, opening?: ToolWindowSpec) => {
    setSession(old => {
      if (old.key !== storageKey) return old
      const saved = change(dockLayout(windows, old.saved))
      const target = opening ? position(saved, opening) : old.drawer
      return { ...old, saved, edited: true, drawer: compact && target !== 'hidden' ? target : null }
    })
  }, [compact, windows, storageKey])
  const move = useCallback((id: string, to?: DockPosition) => {
    const tool = windows.find(item => item.id === id)
    if (tool) edit(layout => placeWindow(windows, layout, id, to), tool)
  }, [edit, windows])
  const reveal = useCallback((id: string) => move(id), [move])
  function collapse(dock: Dock) {
    if (compact) setSession(old => ({ ...old, drawer: null }))
    else edit(layout => ({ ...layout, active_window: { ...layout.active_window, [dock]: null } }))
  }
  return {
    stage, area, setArea, compact, windows, prefs, active, move, collapse, reveal,
    visible(id: string) { return Object.values(active).includes(id) },
    reset() { setSession({ key: storageKey, saved: null, edited: true, drawer: null }) },
    resize(dock: Dock, size: number) {
      edit(layout => ({ ...layout, sizes: { ...layout.sizes, [dock]: size } }))
    },
  }
}

type Docks = ReturnType<typeof useDocks>
type RenderWindow = (window: ToolWindowSpec) => ReactNode
export interface WindowBadge {
  count?: number
  dot?: boolean
  tone?: 'accent' | 'danger' | 'ok' | 'info'
}
export type WindowBadges = Record<string, WindowBadge | undefined>

function Badge({ badge }: { badge?: WindowBadge }) {
  if (!badge) return null
  if (badge.count && badge.count > 0) {
    return <span className={`ide-badge ide-badge-${badge.tone ?? 'accent'}`} aria-hidden>{badge.count > 99 ? '99+' : badge.count}</span>
  }
  if (badge.dot) return <span className={`ide-dot ide-badge-${badge.tone ?? 'accent'}`} aria-hidden />
  return null
}

// Keep 400px for the canvas in addition to two 40px rails. Only constrain the
// rendered sizes: a smaller container must not overwrite the preferred sizes.
export function dockSizes({ area, active, prefs, compact }: Pick<Docks, 'area' | 'active' | 'prefs' | 'compact'>) {
  const budget = Math.max(480, area.width - 400 - 2 * 40)
  const left = active.left ? prefs.sizes.left : 0
  const right = active.right ? prefs.sizes.right : 0
  const l = Math.min(left, Math.max(Math.floor(budget / 2), budget - right))
  const r = Math.min(right, Math.max(Math.ceil(budget / 2), budget - left))
  const bottomMax = Math.max(140, Math.min(Math.floor(area.vh / 2), area.height - 180))
  return {
    left: { min: 220, max: Math.min(480, budget - r), value: compact ? prefs.sizes.left : l },
    right: { min: 220, max: Math.min(480, budget - l), value: compact ? prefs.sizes.right : r },
    bottom: { min: 140, max: bottomMax, value: Math.min(prefs.sizes.bottom, bottomMax) },
  }
}

function Splitter({ dock, bounds, preview, commit }: {
  dock: Dock; bounds: ReturnType<typeof dockSizes>[Dock]; preview: (size: number | null) => void; commit: (size: number) => void
}) {
  const origin = useRef<number | null>(null)
  const bottom = dock === 'bottom'
  const { value, min, max } = bounds
  const coordinate = (e: { clientX: number; clientY: number }) => bottom ? -e.clientY : dock === 'left' ? e.clientX : -e.clientX
  function onKeyDown(e: KeyboardEvent) {
    const increase = bottom ? 'ArrowUp' : dock === 'left' ? 'ArrowRight' : 'ArrowLeft'
    const decrease = bottom ? 'ArrowDown' : dock === 'left' ? 'ArrowLeft' : 'ArrowRight'
    const step = e.shiftKey ? 40 : 10
    const next = e.key === 'Home' ? min : e.key === 'End' ? max : e.key === increase ? value + step : e.key === decrease ? value - step : null
    if (next === null) return
    e.preventDefault()
    commit(clamp(next, min, max))
  }
  return <div className="ide-splitter" role="separator" aria-label={`调整${labels[dock]}${bottom ? '高度' : '宽度'}`}
    aria-orientation={bottom ? 'horizontal' : 'vertical'} tabIndex={0} onKeyDown={onKeyDown}
    aria-valuemin={min} aria-valuemax={max} aria-valuenow={value} aria-valuetext={`${value} 像素`}
    onPointerDown={e => {
      if (!e.isPrimary || e.button !== 0) return
      e.currentTarget.setPointerCapture(e.pointerId)
      origin.current = coordinate(e) - value
    }}
    onPointerMove={e => {
      if (origin.current !== null && e.currentTarget.hasPointerCapture(e.pointerId)) preview(clamp(coordinate(e) - origin.current, min, max))
    }}
    onPointerUp={e => {
      if (origin.current === null || !e.currentTarget.hasPointerCapture(e.pointerId)) return
      const size = clamp(coordinate(e) - origin.current, min, max)
      if (size !== value) commit(size)
    }}
    onLostPointerCapture={() => { origin.current = null; preview(null) }} />
}

function navigate(e: KeyboardEvent, vertical: boolean, activate = false) {
  const buttons = Array.from(e.currentTarget.querySelectorAll('button'))
  const index = buttons.indexOf(e.target as HTMLButtonElement)
  const prev = vertical ? 'ArrowUp' : 'ArrowLeft'
  const next = vertical ? 'ArrowDown' : 'ArrowRight'
  if (!buttons.length) return
  const i = e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1 : e.key === prev ? index - 1 : e.key === next ? index + 1 : null
  if (i === null) return
  e.preventDefault()
  const item = buttons[(i + buttons.length) % buttons.length]
  item.focus()
  if (activate && item.getAttribute('aria-selected') !== 'true') item.click()
}

function Menu({ label, trigger, children }: { label: string; trigger: ReactNode; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  const button = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (open) list.current?.querySelector('button')?.focus()
  }, [open])
  return <div className="ide-menu" onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false) }}>
    <button className="ide-btn" type="button" aria-label={label} title={label} aria-expanded={open} aria-haspopup="menu"
      ref={button} onClick={() => setOpen(!open)} onKeyDown={e => { if (e.key === 'ArrowDown') setOpen(true) }}>{trigger}</button>
    {open && <div className="ide-menu-list" ref={list} role="menu" aria-label={label}
      onClick={() => { setOpen(false); button.current?.focus() }}
      onKeyDown={e => {
        if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); button.current?.focus() }
        else navigate(e, true)
      }}>{children}</div>}
  </div>
}

function Rail({ docks, dock, badges }: { docks: Docks; dock: 'left' | 'right'; badges?: WindowBadges }) {
  const tools = docks.windows.filter(tool => position(docks.prefs, tool) === dock)
  if (!tools.length) return null
  return <div className={`ide-rail ide-rail-${dock}`} role="group" aria-label={`${labels[dock]}活动栏`} onKeyDown={e => navigate(e, docks.area.width > 600)}>
    {tools.map(tool => {
      const title = tool.title ?? tool.id
      const active = docks.visible(tool.id)
      const badge = badges?.[tool.id]
      return <button key={tool.id} className="ide-btn ide-rail-btn" type="button" aria-label={title} aria-pressed={active}
        title={active ? `收起${title}` : title} onClick={() => active ? docks.collapse(dock) : docks.reveal(tool.id)}>
        <WindowIcon tool={tool} />
        <Badge badge={badge} />
      </button>
    })}
  </div>
}

function Panel({ docks, dock, renderWindow, action, badges }: {
  docks: Docks; dock: Dock; renderWindow: RenderWindow; action?: (element: HTMLDivElement | null) => void; badges?: WindowBadges
}) {
  const id = useId()
  const tabs = useRef<HTMLDivElement>(null)
  const previous = useRef<string | null>(docks.prefs.active_window[dock])
  const [drag, setDrag] = useState<number | null>(null)
  const tools = docks.windows.filter(tool => position(docks.prefs, tool) === dock)
  const current = tools.find(tool => docks.active[dock] === tool.id)
  const bottom = dock === 'bottom'
  const drawer = docks.compact && !bottom
  const bounds = dockSizes(docks)[dock]
  const size = drag ?? bounds.value
  useLayoutEffect(() => {
    setDrag(null)
    if (current) previous.current = current.id
    const selected = tabs.current?.querySelector<HTMLButtonElement>('[aria-selected=true]')
    selected?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    if (drawer) selected?.focus({ preventScroll: true })
  }, [current?.id, drawer])
  if (!tools.length || (!current && !bottom)) return null
  const Fold = bottom ? current ? ChevronDown : ChevronUp : dock === 'left' ? ChevronLeft : ChevronRight
  const fold = `${current ? '收起' : '展开'}${labels[dock]}停靠区`
  return <section className={`ide-panel ide-${dock}`} aria-label={`${labels[dock]}停靠区`}
    style={bottom ? { height: current ? size : undefined } : { width: size }}>
    <div className="ide-titlebar">
      <div ref={tabs} role="tablist" aria-label={`${labels[dock]}工具窗`} className="ide-tabs" onKeyDown={e => navigate(e, false, true)}>
        {tools.map((tool, index) => {
          const title = tool.title ?? tool.id
          return <button type="button" role="tab" key={tool.id} title={title} aria-label={title}
            id={`${id}-${index}`} aria-selected={current === tool} aria-controls={current === tool ? id : undefined}
            className="ide-btn" tabIndex={(current ? current === tool : index === 0) ? 0 : -1}
            onClick={() => bottom && current === tool ? docks.collapse(dock) : docks.reveal(tool.id)}>
            {bottom && <WindowIcon tool={tool} />}<span>{title}</span><Badge badge={badges?.[tool.id]} />
          </button>
        })}
      </div>
      {current && <Menu label={`${current.title ?? current.id} · 停靠位置`} trigger={<Ellipsis size={15} />}>
        {positions.map(to => {
          const Icon = positionIcons[to]
          return <button className="ide-btn" type="button" key={to} role="menuitem" onClick={() => docks.move(current.id, to)}>
            <Icon size={15} />{to === 'hidden' ? '隐藏' : `停靠到${labels[to]}`}{to === dock && <Check size={14} />}
          </button>
        })}
      </Menu>}
      <button className="ide-btn" type="button" aria-label={fold} title={fold}
        onClick={() => {
          if (!current) docks.reveal(tools.find(tool => tool.id === previous.current)?.id ?? tools[0].id)
          else {
            if (!bottom) docks.stage.current?.querySelector<HTMLButtonElement>(`.ide-rail-${dock} [aria-pressed=true]`)?.focus()
            docks.collapse(dock)
          }
        }}><Fold size={15} /></button>
      {bottom && !docks.compact && <div className="ide-action" ref={action}/>}
    </div>
    {current && <div className="ide-window" key={current.id} role="tabpanel" id={id} tabIndex={0}
      aria-labelledby={`${id}-${tools.indexOf(current)}`}>{renderWindow(current)}</div>}
    {current && !drawer && <Splitter dock={dock} bounds={bounds} preview={setDrag} commit={size => docks.resize(dock, size)} />}
  </section>
}

export function IdeShell({ docks, header, children, renderWindow, badges }: {
  docks: ReturnType<typeof useDocks>; header: ReactNode; children: ReactNode; renderWindow: (window: ToolWindowSpec) => ReactNode; badges?: WindowBadges
}) {
  // A narrow host can sit inside a wide viewport. Do not start subscriptions
  // for the desktop defaults until the host has actually been measured.
  const mountedWindow = useStage(docks) ? renderWindow : () => null
  const [action, setAction] = useState<HTMLDivElement | null>(null)
  const overlay = docks.compact && (docks.active.left ? 'left' : docks.active.right ? 'right' : null)
  const canvas = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => { if (canvas.current) canvas.current.inert = !!overlay }, [overlay])
  function closeDrawer() {
    if (!overlay) return
    docks.stage.current?.querySelector<HTMLButtonElement>('.ide-rail [aria-pressed=true]')?.focus()
    docks.collapse(overlay)
  }
  return <FooterAction.Provider value={action}><div className={`ide-shell${docks.compact ? ' ide-compact' : ''}`}
    onKeyDown={e => { if (overlay && e.key === 'Escape' && !e.defaultPrevented) closeDrawer() }}>
    <div className="ide-top">
      <div className="ide-header">{header}</div>
      <div className="ide-top-tools">
        <Menu label="窗口" trigger={<><PanelsTopLeft size={14} /><span>窗口</span><ChevronDown size={12} /></>}>
          {docks.windows.map(tool => <button className="ide-btn" key={tool.id} type="button" role="menuitem" onClick={() => docks.reveal(tool.id)}>
            <WindowIcon tool={tool} /><span>{tool.title ?? tool.id}</span>
            <Badge badge={badges?.[tool.id]} />
            {docks.visible(tool.id) && <Check size={14} />}<small>{labels[position(docks.prefs, tool)]}</small>
          </button>)}
        </Menu>
        <button className="ide-btn" type="button" title="重置窗口" aria-label="重置窗口" onClick={docks.reset}>
          <RotateCcw size={14} />
        </button>
      </div>
    </div>
    <div className="ide-stage" ref={docks.stage}>
      <div className="ide-main">
        {(!docks.active.left || docks.compact) && <Rail dock="left" docks={docks} badges={badges} />}
        <Panel dock="left" docks={docks} renderWindow={mountedWindow} badges={badges} />
        <div className="ide-canvas" ref={canvas}>{children}</div>
        <Panel dock="right" docks={docks} renderWindow={mountedWindow} badges={badges} />
        {(!docks.active.right || docks.compact) && <Rail dock="right" docks={docks} badges={badges} />}
        {overlay && <div className="ide-scrim" aria-hidden onClick={closeDrawer} />}
      </div>
      <Panel dock="bottom" docks={docks} renderWindow={mountedWindow} action={setAction} badges={badges} />
    </div>
  </div></FooterAction.Provider>
}
