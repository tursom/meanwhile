import { JSON_SCHEMA, dump, load } from 'js-yaml'
import { extractLabel } from './mwBlocks.ts'
import type { MwDraft } from './mwModel.ts'

export interface StudioActionSummary {
  key: string
  op: string
  label: string
  missing: boolean
}

export interface StudioModuleSummary {
  key: string
  kind: string
  title: string
  op?: string
  vizType?: string
  fields: string[]
  missing: boolean
}

export interface StudioPageSummary {
  key: string
  title: string
  layoutType: string
  toolbar: StudioActionSummary[]
  modules: StudioModuleSummary[]
}

export interface StudioPreview {
  id: string
  matchPacks: string[]
  pages: StudioPageSummary[]
  warnings: string[]
  parseError?: string
}

function asRecord(v: unknown): Record<string, unknown> | null {
  return typeof v === 'object' && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : null
}

function asString(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v : fallback
}

function asList(v: unknown): unknown[] {
  return Array.isArray(v) ? v : []
}

function collectLayoutModules(layout: unknown): string[] {
  const rec = asRecord(layout)
  if (!rec) return []
  if (typeof rec.module === 'string') return [rec.module]
  const out: string[] = []
  for (const child of asList(rec.children)) {
    out.push(...collectLayoutModules(child))
  }
  return out
}

function knownLocalOps(draft: MwDraft): Set<string> {
  const ops = new Set<string>()
  for (const b of draft.rawBlocks) {
    if (b.kind === 'node' || b.kind === 'edge') ops.add('Initialize')
    if (b.kind === 'action' || b.kind === 'view') {
      ops.add(b.name)
    }
  }
  return ops
}

function checkOpMissing(op: string, packId: string, localOps: Set<string>): boolean {
  if (!op || !packId) return false
  const prefix = `${packId}.`
  if (!op.startsWith(prefix)) return false
  const short = op.slice(prefix.length)
  return !localOps.has(short)
}

export function parseStudioPreview(yamlText: string | null, draft: MwDraft): StudioPreview | null {
  if (!yamlText || !yamlText.trim()) return null
  let parsed: unknown
  try {
    parsed = load(yamlText, { schema: JSON_SCHEMA })
  } catch (err) {
    return {
      id: draft.packId,
      matchPacks: [],
      pages: [],
      warnings: [],
      parseError: err instanceof Error ? err.message : String(err),
    }
  }
  const root = asRecord(parsed)
  if (!root) {
    return {
      id: draft.packId,
      matchPacks: [],
      pages: [],
      warnings: [],
      parseError: '看板配置必须是一个 YAML 对象',
    }
  }

  const localOps = knownLocalOps(draft)
  const warnings: string[] = []
  const actionsMap = new Map<string, StudioActionSummary>()
  const rawActions = asRecord(root.actions) ?? {}
  for (const [key, val] of Object.entries(rawActions)) {
    const rec = asRecord(val)
    if (!rec) continue
    const op = asString(rec.op)
    const missing = checkOpMissing(op, draft.packId, localOps)
    if (missing) warnings.push(`按钮「${asString(rec.label, key)}」引用的操作 ${op} 在当前包中未找到`)
    actionsMap.set(key, { key, op, label: asString(rec.label, key), missing })
  }

  const modulesMap = new Map<string, StudioModuleSummary>()
  const rawModules = asRecord(root.modules) ?? {}
  for (const [key, val] of Object.entries(rawModules)) {
    const rec = asRecord(val)
    if (!rec) continue
    const source = asRecord(rec.source)
    const op = source ? asString(source.op) || undefined : undefined
    const viz = asRecord(rec.viz)
    const vizType = viz ? asString(viz.type) || undefined : undefined
    const fields: string[] = []
    if (viz) {
      for (const col of asList(viz.columns)) {
        const c = asRecord(col)
        if (c) fields.push(asString(c.label, asString(c.field)))
      }
      for (const f of asList(viz.fields)) {
        const r = asRecord(f)
        if (r) fields.push(asString(r.label, asString(r.field)))
      }
    }
    const missing = op ? checkOpMissing(op, draft.packId, localOps) : false
    if (missing) warnings.push(`模块「${asString(rec.title, key)}」引用的视图 ${op} 在当前包中未找到`)
    modulesMap.set(key, {
      key,
      kind: asString(rec.kind, 'query'),
      title: asString(rec.title, key),
      op,
      vizType,
      fields,
      missing,
    })
  }

  const pages: StudioPageSummary[] = []
  const workspace = asRecord(root.workspace)
  const rawPages = asRecord(workspace?.pages) ?? {}
  for (const [key, val] of Object.entries(rawPages)) {
    const rec = asRecord(val)
    if (!rec) continue
    const toolbar = asList(rec.toolbar)
      .map(item => (typeof item === 'string' ? actionsMap.get(item) : undefined))
      .filter((x): x is StudioActionSummary => Boolean(x))
    const modKeys = collectLayoutModules(rec.layout)
    const modules = modKeys
      .map(k => modulesMap.get(k))
      .filter((x): x is StudioModuleSummary => Boolean(x))
    pages.push({
      key,
      title: asString(rec.title, key),
      layoutType: asString(asRecord(rec.layout)?.type, 'stack'),
      toolbar,
      modules,
    })
  }

  return {
    id: asString(root.id, draft.packId),
    matchPacks: asList(root.match_packs).filter((x): x is string => typeof x === 'string'),
    pages,
    warnings,
  }
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Rewrite pack id, match_packs, and self-op references when forking a pack's studio.yaml. */
export function forkStudioYaml(yamlText: string | null, oldPackId: string, newPackId: string): string | null {
  if (!yamlText || !yamlText.trim() || !oldPackId || oldPackId === newPackId) return yamlText
  const escapedOld = escapeRegExp(oldPackId)
  return yamlText
    .replace(new RegExp(`^(id:\\s*)${escapedOld}(\\s*)$`, 'm'), `$1${newPackId}$2`)
    .replace(new RegExp(`(match_packs:\\s*\\[[^\\]]*)\\b${escapedOld}\\b`, 'm'), `$1${newPackId}`)
    .replace(new RegExp(`\\b${escapedOld}\\.`, 'g'), `${newPackId}.`)
}

/** Generate a clean starter studio.yaml from the current MW draft's actions and views. */
export function createStarterStudioYaml(draft: MwDraft): string {
  const pkg = draft.packId || 'my.story'
  const actions: Record<string, { op: string; label: string }> = {}
  const toolbar: string[] = []
  const modules: Record<string, { kind: string; title: string; source: { op: string }; viz: { type: string } }> = {}
  const children: Array<{ module: string }> = []

  if (draft.rawBlocks.some(b => b.kind === 'node' || b.kind === 'edge')) {
    actions.initialize = { op: `${pkg}.Initialize`, label: 'Initialize' }
    toolbar.push('initialize')
  }
  for (const b of draft.rawBlocks) {
    if (b.kind === 'action' && toolbar.length < 8) {
      const key = b.name.toLowerCase()
      actions[key] = { op: `${pkg}.${b.name}`, label: extractLabel(b.source) || b.name }
      toolbar.push(key)
    }
    if (b.kind === 'view' && children.length < 4) {
      const labelMatch = b.source.match(/\blabel\s*:\s*"((?:\\.|[^"\\])*)"/)
      const key = b.name.toLowerCase()
      modules[key] = {
        kind: 'query',
        title: labelMatch ? labelMatch[1] : b.name,
        source: { op: `${pkg}.${b.name}` },
        viz: { type: 'table' },
      }
      children.push({ module: key })
    }
  }

  const doc = {
    format: 'meanwhile.studio/1',
    id: pkg,
    match_packs: [pkg],
    ...(Object.keys(actions).length > 0 ? { actions } : {}),
    ...(Object.keys(modules).length > 0 ? { modules } : {}),
    workspace: {
      default_tabs: [{ page: 'overview', pinned: true }],
      pages: {
        overview: {
          title: draft.guide.title || '世界总览',
          ...(toolbar.length > 0 ? { toolbar } : {}),
          layout: { type: 'stack', children },
        },
      },
    },
  }
  return dump(doc, { noRefs: true, lineWidth: 120 })
}

/** Suggest initial node ids from guide `focus:` entries (e.g. ward, passenger). */
export function suggestFocusNodes(draft: MwDraft): string[] {
  const focusLine = draft.guide.rawRest.find(line => /^focus\s*:\s*\{/.test(line.trim()))
  if (!focusLine) return ['actor']
  const found: string[] = []
  const re = /default\s+"([^"]+)"/g
  let m: RegExpExecArray | null
  while ((m = re.exec(focusLine))) {
    if (!found.includes(m[1])) found.push(m[1])
  }
  return found.length > 0 ? found : ['actor']
}
