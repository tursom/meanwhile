import type { components } from '../gen/api'
import { canonical, checkOptions, own as get } from './studioData.ts'
import { initialParams } from './tabs.ts'
import { buildArgs, isObject, unwrapOptional, type Params, type Value } from './workbenchValues.ts'

type S = components['schemas']
type Bindings = Record<string, unknown>
export type DockPosition = 'left' | 'right' | 'bottom' | 'hidden'
export type BuiltinToolWindowId = 'builtin.variables' | 'builtin.atlas_dir' | 'builtin.inspector' |
  'builtin.action_runner' | 'builtin.resume' | 'builtin.receipts' | 'builtin.timeline' | 'builtin.raw_workbench'
export type BuiltinPageId = 'builtin.atlas' | 'builtin.raw_workbench' | 'builtin.world_graph'

export interface StudioConfig {
  format: 'meanwhile.studio/1'
  id: string
  title?: string
  match_packs?: string[]
  order?: number
  variables?: Record<string, VariableSpec>
  labels?: { ops?: Record<string, string>; params?: Record<string, string> }
  actions?: Record<string, ActionPreset>
  modules?: Record<string, ModuleSpec>
  tool_windows?: ToolWindowSpec[]
  workspace: { pages: Record<string, PageSpec>; default_tabs: DefaultTabSpec[] }
}

export interface VariableSpec {
  label: string
  type: 'ref(node)' | 'ref(edge)' | 'str' | 'int' | 'float' | 'bool'
  default?: string | number | boolean
  placeholder?: string
  options_from?: { op: string; params?: Bindings; value_field: string; label_field?: string }
}

export interface ActionPreset {
  op: string
  label?: string
  defaults?: Bindings
  hidden_params?: string[]
}

export type ToolWindowSpec = { id: string; title?: string; icon?: string; default_dock: DockPosition } & (
  | { builtin: BuiltinToolWindowId; module?: never }
  | { module: string | ModuleSpec; builtin?: never }
)

export type PageSpec =
  | { title: string; builtin: BuiltinPageId; layout?: never; params?: never }
  | {
      builtin?: never
      title: string
      title_template?: string
      params?: Record<string, VariableSpec>
      toolbar?: string[]
      fit?: 'scroll' | 'fill'
      layout: LayoutNode
    }

export interface DefaultTabSpec { page: string; params?: Bindings; pinned?: boolean }
export interface OpenPageAction { page: string; bind?: Bindings }
export type LayoutNode =
  | { type: 'grid'; columns?: number; children: Array<LayoutChild & { span?: number }> }
  | { type: 'split'; direction: 'horizontal' | 'vertical'; ratios?: number[]; resizable?: boolean; children: LayoutChild[] }
  | { type: 'stack'; gap?: 'sm' | 'md'; children: LayoutChild[] }
  | { type: 'tabs'; children: Array<{ title: string } & LayoutChild> }
export type LayoutChild = LayoutNode | { module: string | ModuleSpec }
export interface ModuleSource { op: string; params?: Bindings; auto_run?: boolean }
export interface WorldGraphFilter {
  node_comps?: string[]
  exclude_node_comps?: string[]
  edge_comps?: string[]
  exclude_edge_comps?: string[]
  include_isolated?: boolean
  hops?: number
  seed?: unknown
  search?: string
  max_nodes?: number
  max_edges?: number
}
export interface WorldGraphDisplay {
  label_fields?: string[]
  group_by?: string
  edge_label_field?: string
  layout?: 'force' | 'layered'
  show_controls?: boolean
  lock_filters?: boolean
}
export type ModuleSpec = { title: string; size?: 'auto' | 'sm' | 'md' | 'lg' } & (
  | { kind: 'query'; source: ModuleSource; viz: VizSpec; action?: never; view?: never; sources?: never; params?: never; actions?: never; filter?: never; display?: never }
  | { kind: 'form'; action: string | ActionPreset; source?: never; viz?: never; view?: never; sources?: never; params?: never; actions?: never; filter?: never; display?: never }
  | {
      kind: 'custom'
      view: string
      sources?: Record<string, ModuleSource>
      params?: Bindings
      actions?: Record<string, string | ActionPreset>
      source?: never
      viz?: never
      action?: never
      filter?: never
      display?: never
    }
  | {
      kind: 'world_graph'
      filter?: WorldGraphFilter
      display?: WorldGraphDisplay
      click_set_var?: string
      click_open_page?: OpenPageAction
      source?: never
      viz?: never
      action?: never
      view?: never
      sources?: never
      params?: never
      actions?: never
    }
)
export type FieldSpec = { field: string; label?: string } & (
  | { click_set_var?: string; click_open_page?: never }
  | { click_set_var?: never; click_open_page: OpenPageAction }
)
export interface RowAction { label: string; action: string | ActionPreset; bind?: Bindings }
export type GraphViz = {
  type: 'graph'
  source_field: string
  target_field: string
  label_field?: string
  group_field?: string
  empty_text?: string
} & (
  | { click_set_var?: string; click_open_page?: never }
  | { click_set_var?: never; click_open_page: OpenPageAction }
)
export type DagViz = {
  type: 'dag'
  id_field: string
  parent_field: string
  label_field?: string
  branch_field?: string
  chips_field?: string
  meta_fields?: string[]
  empty_text?: string
} & (
  | { click_set_var?: string; click_open_page?: never }
  | { click_set_var?: never; click_open_page: OpenPageAction }
)
export type VizSpec =
  | { type: 'stat'; field: string; unit?: string; empty_text?: string }
  | { type: 'kv'; fields?: FieldSpec[] }
  | { type: 'table'; columns: FieldSpec[]; row_actions?: RowAction[]; empty_text?: string }
  | { type: 'feed'; text_field: string; title_field?: string; meta_fields?: string[] }
  | { type: 'raw' }
  | GraphViz
  | DagViz

export interface TabInstance {
  id: string
  page: string
  readonly params: Readonly<Record<string, Value>>
  pinned: boolean
}
export interface CanvasSession { open_tabs: TabInstance[]; active_tab_id: string | null }
export interface LayoutPrefs {
  version: 1
  dock_overrides: Record<string, DockPosition>
  active_window: Record<'left' | 'right' | 'bottom', string | null>
  sizes: { left: number; right: number; bottom: number }
}

const pages: Record<BuiltinPageId, PageSpec> = {
  'builtin.raw_workbench': { title: '原始执行台', builtin: 'builtin.raw_workbench' },
  'builtin.atlas': { title: '蓝图图谱', builtin: 'builtin.atlas' },
  'builtin.world_graph': { title: '世界图', builtin: 'builtin.world_graph' },
}
const docks: Record<BuiltinToolWindowId, [DockPosition, string]> = {
  'builtin.variables': ['left', '变量与上下文'], 'builtin.atlas_dir': ['left', '蓝图目录'],
  'builtin.action_runner': ['right', '动作执行器'], 'builtin.inspector': ['right', '检查器'],
  'builtin.receipts': ['bottom', '回执与投递'], 'builtin.resume': ['bottom', '挂起续算'],
  'builtin.timeline': ['bottom', '提交历史'], 'builtin.raw_workbench': ['hidden', '原始执行台'],
}
const reserved = new Set(['scope', 'branch', 'revision', 'selection', 'row'])

// Source validation is independent of the target lock. Reject extra keys, including
// fields from another arm of a union, rather than silently dropping editor input.
type Check = (value: unknown, path: string) => void
type Shape = Record<string, Check>
function fail(path: string, detail: string): never { throw new Error(`${path}：${detail}`) }
function object(value: unknown, path: string) {
  if (!isObject(value)) fail(path, '需要对象')
  return value
}
function shape(required: Shape, optional: Shape = {}): Check {
  return (value, path) => {
    const obj = object(value, path)
    for (const key of Object.keys(required)) if (!Object.hasOwn(obj, key)) fail(path, `缺少 ${key}`)
    for (const [key, item] of Object.entries(obj)) {
      const check = get(required, key) ?? get(optional, key)
      if (!check) fail(path, `未知字段 ${key}`)
      check(item, `${path}.${key}`)
    }
  }
}
function list(check: Check): Check {
  return (value, path) => {
    if (!Array.isArray(value)) fail(path, '需要数组')
    value.forEach((item, i) => check(item, `${path}[${i}]`))
  }
}
function record(keyCheck: Check, check: Check): Check {
  return (value, path) => {
    for (const [key, item] of Object.entries(object(value, path))) {
      keyCheck(key, `${path}.${key}`)
      check(item, `${path}.${key}`)
    }
  }
}
function choices(...options: string[]): Check {
  return (v, p) => { if (typeof v !== 'string' || !options.includes(v)) fail(p, `应为 ${options.join(' / ')}`) }
}
const text: Check = (v, p) => { if (typeof v !== 'string') fail(p, '需要字符串') }
const bool: Check = (v, p) => { if (typeof v !== 'boolean') fail(p, '需要布尔值') }
const number: Check = (v, p) => { if (!Number.isFinite(v)) fail(p, '需要有限数字') }
const positive: Check = (v, p) => { if (!Number.isSafeInteger(v) || Number(v) <= 0) fail(p, '需要正整数') }
function name(v: unknown, p: string): asserts v is string {
  if (typeof v !== 'string' || !v.trim() || [...v].length > 128 || v === '__proto__') fail(p, '名称无效')
}
const local: Check = (v, p) => {
  name(v, p)
  if (v.includes(':') || v.startsWith('builtin.')) fail(p, '局部名不能使用限定名或 builtin.*')
}
const variable: Check = (v, p) => {
  name(v, p)
  if (!/^[A-Za-z_]\w*$/.test(v) || reserved.has(v)) fail(p, '非法或保留的变量名')
}
const reference: Check = (v, p) => {
  name(v, p)
  if (Object.hasOwn(pages, v)) return
  const parts = v.split(':')
  if (parts.length > 2) fail(p, '无效限定名')
  parts.forEach(part => local(part, p))
}
function inline(check: Check): Check {
  return (v, p) => typeof v === 'string' ? reference(v, p) : check(v, p)
}
function bindings(mode: 'static' | 'normal' | 'row' = 'normal'): Check {
  return record(name, (v, p) => {
    if (typeof v !== 'string' || !v.includes('$')) return
    if (mode === 'row' && /^\$row\.[A-Za-z_]\w*$/.test(v)) return
    if (mode === 'static' || !/^\$[A-Za-z_]\w*$/.test(v) || v === '$row') fail(p, `无效引用 ${v}`)
  })
}
const variables = record(variable, (v, p) => {
  const spec = object(v, p)
  const kind = spec.type
  const initial: Check = (value, path) => {
    if (kind === 'int') { if (!Number.isSafeInteger(value)) fail(path, '需要整数') }
    else if (kind === 'float') number(value, path)
    else if (kind === 'bool') bool(value, path)
    else if (kind === 'str') text(value, path)
    else if (typeof value !== 'string' || !value.trim()) fail(path, '引用不能为空')
  }
  shape({ label: text, type: choices('ref(node)', 'ref(edge)', 'int', 'float', 'str', 'bool') }, {
    default: initial, placeholder: text,
    options_from: shape({ op: name, value_field: name }, { params: bindings(), label_field: text }),
  })(v, p)
})
const viewId: Check = (v, p) => {
  if (typeof v !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(v) || v.includes('..')) fail(p, '视图 ID 无效')
}
const clickOpen = shape({ page: reference }, { bind: bindings('row') })
const querySource = shape({ op: name }, { params: bindings(), auto_run: bool })
const action = shape({ op: name }, { label: text, defaults: bindings(), hidden_params: list(name) })
const field: Check = (v, p) => {
  const item = object(v, p)
  if ('click_set_var' in item && 'click_open_page' in item) fail(p, '点击事件不能同时设置变量和打开页面')
  shape({ field: name }, { label: text, click_set_var: variable, click_open_page: clickOpen })(item, p)
}
const viz: Check = (v, p) => {
  const item = object(v, p)
  switch (item.type) {
    case 'stat': return shape({ type: text, field: name }, { unit: text, empty_text: text })(v, p)
    case 'kv': return shape({ type: text }, { fields: list(field) })(v, p)
    case 'table': return shape({ type: text, columns: list(field) }, {
      row_actions: list(shape({ label: text, action: inline(action) }, { bind: bindings('row') })), empty_text: text,
    })(v, p)
    case 'feed': return shape({ type: text, text_field: name }, { title_field: name, meta_fields: list(name) })(v, p)
    case 'raw': return shape({ type: text })(v, p)
    case 'graph':
      if ('click_set_var' in item && 'click_open_page' in item) fail(p, '点击事件不能同时设置变量和打开页面')
      return shape({ type: text, source_field: name, target_field: name }, {
        label_field: name, group_field: name, click_set_var: variable, click_open_page: clickOpen, empty_text: text,
      })(v, p)
    case 'dag':
      if ('click_set_var' in item && 'click_open_page' in item) fail(p, '点击事件不能同时设置变量和打开页面')
      return shape({ type: text, id_field: name, parent_field: name }, {
        label_field: name, branch_field: name, chips_field: name, meta_fields: list(name),
        click_set_var: variable, click_open_page: clickOpen, empty_text: text,
      })(v, p)
    default: fail(p, '未知展示类型')
  }
}
const range = (min: number, max: number): Check => (v, p) => {
  if (!Number.isSafeInteger(v) || Number(v) < min || Number(v) > max) fail(p, `应为 ${min}–${max} 之间的整数`)
}
const worldGraphFilter = shape({}, {
  node_comps: list(name), exclude_node_comps: list(name),
  edge_comps: list(name), exclude_edge_comps: list(name),
  include_isolated: bool, hops: range(0, 4), seed: (v, p) => {
    if (typeof v === 'string' && v.includes('$') && (!/^\$[A-Za-z_]\w*$/.test(v) || v === '$row')) fail(p, `无效引用 ${v}`)
  }, search: text, max_nodes: range(1, 1000), max_edges: range(1, 2000),
})
const worldGraphDisplay = shape({}, {
  label_fields: list(name), group_by: name, edge_label_field: name,
  layout: choices('force', 'layered'), show_controls: bool, lock_filters: bool,
})
const moduleSpec: Check = (v, p) => {
  const optional = { size: choices('auto', 'sm', 'md', 'lg') }
  const item = object(v, p)
  const kind = item.kind
  if (kind === 'form') return shape({ title: text, kind: text, action: inline(action) }, optional)(v, p)
  if (kind === 'custom') return shape({ title: text, kind: text, view: viewId }, {
    ...optional, sources: record(local, querySource), params: bindings(), actions: record(local, inline(action)),
  })(v, p)
  if (kind === 'world_graph') {
    if ('click_set_var' in item && 'click_open_page' in item) fail(p, '点击事件不能同时设置变量和打开页面')
    return shape({ title: text, kind: text }, {
      ...optional, filter: worldGraphFilter, display: worldGraphDisplay,
      click_set_var: variable, click_open_page: clickOpen,
    })(v, p)
  }
  shape({ title: text, kind: choices('query'), viz, source: querySource }, optional)(v, p)
}
function layout(depth = 1, parent?: Bindings): Check {
  return (v, p) => {
    const item = object(v, p)
    const required: Shape = {}
    const optional: Shape = {}
    if (parent?.type === 'tabs') required.title = text
    if (parent?.type === 'grid') optional.span = (span, path) => {
      positive(span, path)
      if (Number(span) > Number(parent.columns ?? 12)) fail(path, 'span 超出网格列数')
    }
    if (parent && 'module' in item) return shape({ ...required, module: inline(moduleSpec) }, optional)(v, p)
    if (depth > 3) fail(p, '布局深度超过 3 层')
    if (!Array.isArray(item.children) || !item.children.length) fail(p, '布局缺少子项')
    required.children = list(layout(depth + 1, item))
    required.type = choices('grid', 'split', 'stack', 'tabs')
    if (item.type === 'grid') optional.columns = positive
    if (item.type === 'stack') optional.gap = choices('sm', 'md')
    if (item.type === 'split') {
      required.direction = choices('horizontal', 'vertical')
      optional.resizable = bool
      optional.ratios = list((n, path) => { if (typeof n !== 'number' || n <= 0) fail(path, '比例须大于 0') })
      if (Array.isArray(item.ratios) && item.ratios.length !== item.children.length) fail(p, 'ratios 与子项数量不符')
    }
    shape(required, optional)(v, p)
  }
}
const page: Check = (v, p) => {
  const item = object(v, p)
  if ('builtin' in item) return shape({ title: text, builtin: choices(...Object.keys(pages)) })(v, p)
  shape({ title: text, layout: layout() }, { title_template: text, params: variables, toolbar: list(reference),
    fit: choices('scroll', 'fill') })(v, p)
  if (typeof item.title_template === 'string') {
    for (const [, key] of item.title_template.matchAll(/\$([A-Za-z_]\w*)/g)) {
      if (!Object.hasOwn(item.params ?? {}, key)) fail(p, `标题引用了未声明的身份参数 $${key}`)
    }
  }
}
const tool: Check = (v, p) => {
  const item = object(v, p)
  const default_dock = choices('left', 'right', 'bottom', 'hidden')
  if ('builtin' in item) {
    shape({ id: name, builtin: choices(...Object.keys(docks)), default_dock })(v, p)
    if (item.id !== item.builtin) fail(p, '内置工具窗 ID 不匹配')
  } else shape({ id: local, module: inline(moduleSpec), default_dock }, { title: text, icon: text })(v, p)
}
const source = shape({
  format: choices('meanwhile.studio/1'), id: local,
  workspace: shape({ pages: record(local, page), default_tabs: list(shape({ page: reference }, {
    params: bindings('static'), pinned: bool,
  })) }),
}, {
  title: text, order: number, match_packs: list(name), variables,
  labels: shape({}, { ops: record(name, text), params: record(name, text) }),
  actions: record(local, action), modules: record(local, moduleSpec), tool_windows: list(tool),
})

export function parseStudioConfig(raw: unknown): StudioConfig {
  // Same bounds as the host, including arbitrary literal/Tagged Value subtrees.
  let count = 0
  function visit(value: unknown, depth: number, binary64 = false) {
    if (++count > 20000 || depth > 32) fail('studio', '配置过大或嵌套过深')
    if (Array.isArray(value)) {
      for (const child of value) visit(child, depth + 1)
    } else if (isObject(value)) {
      const proto = Object.getPrototypeOf(value)
      if (proto !== null && proto !== Object.prototype) fail('studio', '需要普通 JSON 对象')
      for (const [key, child] of Object.entries(value)) {
        visit(key, depth + 1)
        visit(child, depth + 1, (key === 'v' && value.t === 'float') || (key === 'default' && value.type === 'float'))
      }
    } else if (value !== null && typeof value !== 'boolean' && typeof value !== 'string' &&
        !(typeof value === 'number' && (binary64 ? Number.isFinite(value) : Math.abs(value) < 2 ** 53))) {
      fail('studio', '不是安全的 JSON 值')
    }
  }
  visit(raw, 0)
  source(raw, 'studio')
  const config = raw as StudioConfig
  const ids = config.tool_windows?.map(w => w.id) ?? []
  if (new Set(ids).size !== ids.length) fail(config.id, '工具窗 ID 重复')
  return config
}

function walk(node: LayoutNode, visit: (item: { module: string | ModuleSpec }) => void) {
  for (const child of node.children) {
    if ('module' in child) visit(child)
    else walk(child, visit)
  }
}
function fields(viz: VizSpec) {
  return viz.type === 'table' ? viz.columns : viz.type === 'kv' ? viz.fields ?? [] : []
}

// Composition and editor export must agree about every reference site. Only
// registry names are rewritten, never op names, binding literals or labels.
function rewrite(config: StudioConfig, rename: (key: string) => string) {
  function registry<T>(items: Record<string, T>) {
    return Object.fromEntries(Object.entries(items).map(([key, value]) => [rename(key), value]))
  }
  function moduleRefs(spec: ModuleSpec) {
    if (spec.kind === 'form') {
      if (typeof spec.action === 'string') spec.action = rename(spec.action)
      return
    }
    if (spec.kind === 'custom') {
      if (spec.actions) {
        for (const [key, item] of Object.entries(spec.actions)) {
          if (typeof item === 'string') spec.actions[key] = rename(item)
        }
      }
      return
    }
    if (spec.kind === 'world_graph') {
      if (spec.click_open_page) spec.click_open_page.page = rename(spec.click_open_page.page)
      return
    }
    for (const field of fields(spec.viz)) {
      const open = field.click_open_page
      if (open) open.page = rename(open.page)
    }
    if ((spec.viz.type === 'graph' || spec.viz.type === 'dag') && spec.viz.click_open_page) {
      spec.viz.click_open_page.page = rename(spec.viz.click_open_page.page)
    }
    if (spec.viz.type === 'table') for (const row of spec.viz.row_actions ?? []) {
      if (typeof row.action === 'string') row.action = rename(row.action)
    }
  }
  function mount(item: { module: string | ModuleSpec }) {
    if (typeof item.module === 'string') item.module = rename(item.module)
    else moduleRefs(item.module)
  }
  if (config.actions) config.actions = registry(config.actions)
  if (config.modules) {
    config.modules = registry(config.modules)
    Object.values(config.modules).forEach(moduleRefs)
  }
  const workspace = config.workspace
  workspace.pages = registry(workspace.pages)
  for (const page of Object.values(workspace.pages)) {
    if (page.builtin) continue
    if (page.toolbar) page.toolbar = page.toolbar.map(rename)
    walk(page.layout, mount)
  }
  for (const tab of workspace.default_tabs) tab.page = rename(tab.page)
  for (const tool of config.tool_windows ?? []) {
    if (tool.builtin) continue
    tool.id = rename(tool.id)
    mount(tool)
  }
  return config
}

export function exportStudioConfig(config: StudioConfig): StudioConfig {
  const result = structuredClone(config)
  delete result.match_packs
  delete result.order
  for (const key of Object.keys(pages)) delete result.workspace.pages[key]
  const tools: ToolWindowSpec[] = []
  for (const tool of result.tool_windows ?? []) {
    if (!tool.builtin) tools.push(tool)
    else if (tool.default_dock !== docks[tool.builtin][0]) {
      tools.push({ id: tool.id, builtin: tool.builtin, default_dock: tool.default_dock })
    }
  }
  if (tools.length) result.tool_windows = tools
  else delete result.tool_windows

  const names = new Map<string, string>(), used = new Set<string>()
  return rewrite(result, key => {
    if (!key.includes(':')) return key
    const known = names.get(key)
    if (known) return known
    const short = key.slice(key.indexOf(':') + 1)
    let candidate = short
    for (let i = 2; used.has(candidate); i++) candidate = `${[...short].slice(0, 110).join('')}_${i}`
    names.set(key, candidate)
    used.add(candidate)
    return candidate
  })
}

function shared<T>(sources: StudioConfig[], select: (c: StudioConfig) => Record<string, T> | undefined,
                   path: string, warnings: string[]) {
  const declarations = new Map<string, { value: T; owners: string[]; conflict: boolean }>()
  for (const source of sources) for (const [key, value] of Object.entries(select(source) ?? {})) {
    const old = declarations.get(key)
    if (!old) declarations.set(key, { value, owners: [source.id], conflict: false })
    else {
      old.owners.push(source.id)
      old.conflict ||= canonical(value) !== canonical(old.value)
    }
  }
  const result: Record<string, T> = {}
  for (const [key, item] of declarations) {
    if (item.conflict) warnings.push(`${path}.${key} 定义冲突：${item.owners.join('、')}`)
    else result[key] = item.value
  }
  return result
}

export function composeStudio(configs: StudioConfig[], schema: S['CompiledSummary']): { config: StudioConfig; warnings: string[] } {
  const warnings: string[] = []
  const unique = new Map<string, StudioConfig | null>()
  for (const raw of configs) {
    try {
      const item = parseStudioConfig(raw)
      if (unique.has(item.id)) {
        if (unique.get(item.id)) warnings.push(`配置 ID 重复：${item.id}`)
        unique.set(item.id, null)
      } else unique.set(item.id, item)
    } catch (error) { warnings.push(`${raw?.id ?? 'studio'}：${String(error)}`) }
  }
  // The host already matched the branch lock (or supplied one complete override).
  const sources = [...unique.values()].filter((s): s is StudioConfig => !!s)
    .sort((a, b) => (a.order ?? 0) - (b.order ?? 0) || (a.id < b.id ? -1 : 1))
    .map(s => rewrite(JSON.parse(JSON.stringify(s)), key =>
      key.includes(':') || key.startsWith('builtin.') ? key : `${s.id}:${key}`))

  const actions: Record<string, ActionPreset> = {}, modules: Record<string, ModuleSpec> = {}
  const workspace: StudioConfig['workspace'] = { pages: {}, default_tabs: [] }
  const tools: ToolWindowSpec[] = []
  for (const source of sources) {
    Object.assign(actions, source.actions)
    Object.assign(modules, source.modules)
    Object.assign(workspace.pages, source.workspace.pages)
    workspace.default_tabs.push(...source.workspace.default_tabs)
    tools.push(...(source.tool_windows ?? []).filter(t => !t.builtin))
  }
  Object.assign(workspace.pages, structuredClone(pages))
  if (!sources.length) workspace.default_tabs = [{ page: 'builtin.raw_workbench' }, { page: 'builtin.atlas' }]
  const overrides = shared(sources, s => Object.fromEntries((s.tool_windows ?? [])
    .filter(t => t.builtin).map(t => [t.id, t.default_dock])), 'tool_windows', warnings)
  for (const id of Object.keys(docks) as BuiltinToolWindowId[]) {
    const [position, title] = docks[id]
    tools.push({ id, builtin: id, title, default_dock: overrides[id] ?? position })
  }
  const config: StudioConfig = {
    format: 'meanwhile.studio/1', id: sources.length === 1 ? sources[0].id : 'workspace',
    variables: shared(sources, s => s.variables, 'variables', warnings),
    labels: { ops: shared(sources, s => s.labels?.ops, 'labels.ops', warnings),
      params: shared(sources, s => s.labels?.params, 'labels.params', warnings) },
    actions, modules, workspace, tool_windows: tools,
  }
  if (sources.length === 1 && sources[0].title !== undefined) config.title = sources[0].title
  validate(config, schema, warnings)
  return { config, warnings }
}

function types(specs: Record<string, VariableSpec> = {}): Params {
  return Object.fromEntries(Object.entries(specs).map(([key, spec]) => [key, spec.type]))
}

// Retain incompatible references at their original mount. Widgets can then show
// a local error (and editors can repair the original), without disabling valid
// mounts of the same template. No execution or runtime variable resolution here.
function validate(config: StudioConfig, schema: S['CompiledSummary'], warnings: string[]) {
  const { actions = {}, modules = {}, variables = {}, workspace } = config
  const unusedActions = new Set(Object.keys(actions)), unusedModules = new Set(Object.keys(modules))
  const globals = { ...types(variables), scope: 'str', branch: 'str', revision: 'int', selection: 'ref' }
  const diagnostics = new Set<string>()
  function check(path: string, work: () => void) {
    try { work() } catch (e) { diagnostics.add(`${path}：${e instanceof Error ? e.message : String(e)}`) }
  }
  function argumentsOf(path: string, signature: Params, input: Bindings, env: Params, complete = false) {
    if (complete) for (const key of Object.keys(signature)) {
      if (!Object.hasOwn(input, key)) fail(path, `缺少参数 ${key}`)
    }
    for (const [key, value] of Object.entries(input)) {
      const type = get(signature, key)
      if (!type) fail(path, `未知参数 ${key}`)
      if (typeof value !== 'string' || !value.startsWith('$')) {
        try { buildArgs({ [key]: type }, { [key]: value }, 'studio', schema.enums) }
        catch { fail(path, `参数 ${key} 应为 ${type}`) }
        continue
      }
      if (value.startsWith('$row.')) continue // CompiledSummary has no result field types.
      const actual = get(env, value.slice(1)), expected = unwrapOptional(type)
      if (!actual) fail(path, `未声明变量 ${value}`)
      if (actual === expected || (actual === 'ref' && expected.startsWith('ref(')) ||
          (actual.startsWith('ref(') && (expected === 'ref' || expected === 'ref(any)')) ||
          (actual === 'str' && get(schema.enums, expected))) continue
      fail(path, `${key} 需要 ${type}，${value} 是 ${actual}`)
    }
  }
  function query({ op, params }: { op: string; params?: Bindings }, env: Params) {
    const q = get(schema.ops.queries, op), v = get(schema.views, op)
    const signature = q ?? v
    if (!signature || (q && v) || get(schema.ops.actions, op)) fail(op, '不是可用的只读查询或视图')
    argumentsOf(op, signature, params ?? {}, env, true)
  }
  function options(path: string, specs: Record<string, VariableSpec>, env: Params) {
    for (const [key, spec] of Object.entries(specs)) {
      const source = spec.options_from
      if (source) check(`${path}.$${key}.options_from`, () => {
        checkOptions(specs, key)
        query(source, env)
      })
    }
  }
  function preset(ref: string | ActionPreset, env: Params, bind?: Bindings) {
    if (typeof ref === 'string') unusedActions.delete(ref)
    const action = typeof ref === 'string' ? get(actions, ref) : ref
    if (!action) fail(String(ref), '未知动作模板')
    const { op, defaults, hidden_params } = action
    const info = get(schema.ops.actions, op)
    if (!info || get(schema.ops.queries, op) || get(schema.views, op)) fail(op, '不是可用的动作')
    const values = { ...defaults, ...bind }
    for (const key of hidden_params ?? []) if (!Object.hasOwn(values, key)) fail(op, `隐藏参数 ${key} 缺少默认值`)
    argumentsOf(op, info.params, values, env)
  }
  function mount(path: string, ref: string | ModuleSpec, env: Params) {
    if (typeof ref === 'string') {
      unusedModules.delete(ref)
      path += ` → ${ref}`
    }
    const spec = typeof ref === 'string' ? get(modules, ref) : ref
    if (!spec) { diagnostics.add(`${path}：未知模块`); return }
    if (spec.kind === 'form') return check(path, () => preset(spec.action, env))
    if (spec.kind === 'custom') {
      for (const [key, src] of Object.entries(spec.sources ?? {})) check(`${path}.sources.${key}`, () => query(src, env))
      for (const [key, value] of Object.entries(spec.params ?? {})) {
        check(`${path}.params.${key}`, () => {
          if (typeof value === 'string' && value.startsWith('$')) {
            if (value.startsWith('$row.') || !get(env, value.slice(1))) fail(key, `未声明变量 ${value}`)
          }
        })
      }
      for (const [key, act] of Object.entries(spec.actions ?? {})) check(`${path}.actions.${key}`, () => preset(act, env))
      return
    }
    if (spec.kind === 'world_graph') {
      const flt = spec.filter ?? {}
      for (const listKey of ['node_comps', 'exclude_node_comps', 'edge_comps', 'exclude_edge_comps'] as const) {
        for (const comp of flt[listKey] ?? []) {
          check(`${path}.filter.${listKey}`, () => {
            if (!get(schema.schemas, comp)) fail(comp, '未知组件')
          })
        }
      }
      if (flt.seed !== undefined) check(`${path}.filter.seed`, () => argumentsOf(path, { seed: 'ref(node)' }, { seed: flt.seed }, env))
      check(path, () => {
        if (spec.click_set_var && !get(variables, spec.click_set_var)) fail(spec.click_set_var, '未知全局变量')
        if (!spec.click_open_page) return
        const target = get(workspace.pages, spec.click_open_page.page)
        if (!target) fail(spec.click_open_page.page, '未知目标页面')
        argumentsOf(spec.click_open_page.page, types(target.params), spec.click_open_page.bind ?? {}, env)
      })
      return
    }
    check(path, () => query(spec.source, env))
    function checkClick(clickPath: string, clickSetVar?: string, clickOpenPage?: OpenPageAction) {
      check(clickPath, () => {
        if (clickSetVar && !get(variables, clickSetVar)) fail(clickSetVar, '未知全局变量')
        if (!clickOpenPage) return
        const target = get(workspace.pages, clickOpenPage.page)
        if (!target) fail(clickOpenPage.page, '未知目标页面')
        argumentsOf(clickOpenPage.page, types(target.params), clickOpenPage.bind ?? {}, env)
      })
    }
    for (const field of fields(spec.viz)) checkClick(`${path}.${field.field}`, field.click_set_var, field.click_open_page)
    if (spec.viz.type === 'graph' || spec.viz.type === 'dag') {
      checkClick(path, spec.viz.click_set_var, spec.viz.click_open_page)
    }
    if (spec.viz.type === 'table') for (const row of spec.viz.row_actions ?? []) {
      check(`${path}.${row.label}`, () => preset(row.action, env, row.bind))
    }
  }
  options('variables', variables, globals)
  for (const [key, page] of Object.entries(workspace.pages)) {
    if (page.builtin) continue
    const env = { ...globals, ...types(page.params) }
    options(key, page.params ?? {}, env)
    for (const name of page.toolbar ?? []) check(`${key}.toolbar.${name}`, () => preset(name, env))
    walk(page.layout, item => mount(key, item.module, env))
  }
  for (const tool of config.tool_windows ?? []) if (!tool.builtin) mount(tool.id, tool.module, globals)
  for (const key of unusedModules) mount('modules', key, globals)
  for (const key of unusedActions) check(key, () => preset(key, globals))

  // Validate defaults with the canvas rules, but do not mistake the temporary
  // validation scope for the active one. Only deduplicate identical inputs here;
  // the canvas resolves ID strings vs tagged refs once it knows the real scope.
  const seen = new Set<string>()
  workspace.default_tabs = workspace.default_tabs.filter((tab, i) => {
    try {
      const target = get(workspace.pages, tab.page)
      if (!target) fail(tab.page, '未知默认页面')
      const input = initialParams(target, tab.params)
      buildArgs(types(target.params), input, 'studio')
      const id = canonical([tab.page, input])
      if (seen.has(id)) return false
      seen.add(id)
      return true
    } catch (e) {
      diagnostics.add(`default_tabs[${i}] ${tab.page}：${String(e)}`)
      return false
    }
  })
  warnings.push(...diagnostics)
}
