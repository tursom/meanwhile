import type { CanvasSession, PageSpec, StudioConfig, TabInstance } from './schema'
import { buildArgs, isObject, isValue } from './workbenchValues.ts'
import { canonical, display } from './studioData.ts'

type Pages = Record<string, PageSpec>
type Params = Record<string, unknown>
export type CanvasState = CanvasSession & { unbound: string[]; warnings: string[] }
export const emptyCanvas = (): CanvasState => ({ open_tabs: [], active_tab_id: null, unbound: [], warnings: [] })

export function tabTitle(tab: TabInstance, page: PageSpec) {
  if (!('title_template' in page) || !page.title_template) return page.title
  return page.title_template.replace(/\$([a-zA-Z_]\w*)/g, (_, key: string) => display(tab.params[key]))
}

export function initialParams(page: PageSpec, input: Params = {}) {
  const params = page.params ?? {}
  const defaults = Object.entries(params).flatMap(([key, spec]) => spec.default === undefined ? [] : [[key, spec.default]])
  return { ...Object.fromEntries(defaults), ...input }
}

/** Resolve only declared identity parameters, never a global variable with the same name. */
export function instance(pages: Pages, scope: string, page: string, input: Params = {}, pinned = false): TabInstance {
  if (!Object.hasOwn(pages, page)) throw new Error(`页面模板已移除：${page}`)
  const spec = pages[page]
  const types = Object.fromEntries(Object.entries(spec.params ?? {}).map(([key, field]) => [key, field.type]))
  const args = buildArgs(types, initialParams(spec, input), scope)
  return { page, id: canonical([page, args]), params: args, pinned }
}

function insert(items: TabInstance[], tab: TabInstance) {
  const index = items.findIndex(t => !t.pinned)
  const at = index < 0 ? items.length : index
  return [...items.slice(0, at), tab, ...items.slice(at)]
}
export function activate(state: CanvasState, tab: TabInstance): CanvasState {
  if (state.open_tabs.some(item => item.id === tab.id)) return { ...state, active_tab_id: tab.id }
  return { ...state, active_tab_id: tab.id,
    open_tabs: tab.pinned ? insert(state.open_tabs, tab) : [...state.open_tabs, tab] }
}
export function togglePin(state: CanvasState, tab: TabInstance): CanvasState {
  const other = state.open_tabs.filter(t => t.id !== tab.id)
  return { ...state, open_tabs: insert(other, { ...tab, pinned: !tab.pinned }) }
}
export function closeTab(state: CanvasState, id: string): CanvasState {
  const index = state.open_tabs.findIndex(t => t.id === id)
  if (index < 0 || state.open_tabs[index].pinned) return state
  const tabs = state.open_tabs.filter(t => t.id !== id)
  const next = state.active_tab_id === id ? (tabs[index] ?? tabs[index - 1])?.id ?? null : state.active_tab_id
  return { ...state, open_tabs: tabs, active_tab_id: next }
}

// Never persist runtime keys (they contain arguments), titles or arbitrarily shaped query values.
// The only restorable entity data is a user-approved identity in the current persistent scope.
function publicIds(tab: TabInstance, scope: string) {
  const values: Record<string, string> = Object.create(null)
  for (const [key, arg] of Object.entries(tab.params)) {
    if (!isValue(arg) || arg.t !== 'ref' || !isObject(arg.v) || arg.v.origin !== 'persistent' ||
        arg.v.scope !== scope || !isObject(arg.v.id) || typeof arg.v.id.id !== 'string') return undefined
    values[key] = arg.v.id.id
  }
  return values
}

function signature(spec: PageSpec) {
  return canonical(Object.fromEntries(Object.entries(spec.params ?? {}).map(([name, field]) => [name, field.type])))
}

/** Revalidate live tabs directly: a config event is not a reload, and should not
 * discard private in-memory bindings merely because they cannot be persisted. */
export function reconcileCanvas(state: CanvasState, previous: Pages, pages: Pages): CanvasState {
  const valid = (page: string) => Object.hasOwn(pages, page) && signature(previous[page]) === signature(pages[page])
  const tabs = state.open_tabs.filter(tab => valid(tab.page))
  const unbound = state.unbound.filter(valid)
  const warnings = [...state.warnings]
  if (tabs.length !== state.open_tabs.length || unbound.length !== state.unbound.length) {
    warnings.push('布局已更新，已关闭被移除或参数定义发生变化的页面。')
  }
  const active = tabs.find(tab => tab.id === state.active_tab_id) ?? tabs[0]
  return { open_tabs: tabs, active_tab_id: active?.id ?? null, unbound, warnings }
}

export function serializeCanvas(state: CanvasState, pages: Pages, scope: string, remembered: Set<string>) {
  const tabs = state.open_tabs.map(tab => ({ page: tab.page, pinned: tab.pinned, shape: signature(pages[tab.page]),
    ids: remembered.has(tab.id) ? publicIds(tab, scope) : undefined }))
  return JSON.stringify({ version: 1, tabs, active: state.open_tabs.findIndex(t => t.id === state.active_tab_id), unbound: state.unbound })
}

export function restoreCanvas(config: StudioConfig, scope: string, stored: string | null, remembered?: Set<string>): CanvasState {
  const { pages, default_tabs } = config.workspace
  let state = emptyCanvas()
  let saved: unknown
  try { if (stored) saved = JSON.parse(stored) } catch { /* Ignore a corrupt session. */ }
  let active: string | undefined
  if (isObject(saved) && saved.version === 1 && Array.isArray(saved.tabs)) {
    if (Array.isArray(saved.unbound)) state.unbound = saved.unbound.filter(k => typeof k === 'string' && Object.hasOwn(pages, k))
    for (const [index, item] of saved.tabs.entries()) {
      if (!isObject(item) || typeof item.page !== 'string' || !Object.hasOwn(pages, item.page)) {
        state.warnings.push('已移除不可用的页面模板。'); continue
      }
      const spec = pages[item.page]
      if (item.shape !== signature(spec)) { state.warnings.push(`${spec.title} 的参数定义已变化，请重新打开。`); continue }
      const bound = Object.keys(spec.params ?? {}).length > 0
      if (bound && (!remembered || !isObject(item.ids) || !Object.values(item.ids).every(v => typeof v === 'string') ||
        !Object.entries(spec.params ?? {}).every(([key, field]) => field.type.startsWith('ref(') && Object.hasOwn(item.ids as object, key)))) {
        state.unbound.push(item.page); continue
      }
      try {
        const tab = instance(pages, scope, item.page, bound ? item.ids as Params : {}, item.pinned === true)
        if (bound) remembered?.add(tab.id)
        state = activate(state, tab)
        if (index === saved.active) active = tab.id
      } catch { state.unbound.push(item.page) }
    }
  } else {
    for (const t of default_tabs) {
      try { state = activate(state, instance(pages, scope, t.page, t.params, t.pinned)) }
      catch (error) { state.warnings.push(String(error)) }
    }
  }
  return { ...state, active_tab_id: active ?? state.open_tabs[0]?.id ?? null }
}
