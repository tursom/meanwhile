// Structured visual model for MW `view` blocks.
// Supports `guide`, `scan ... [prefix (...)] [limit N]`, and `project [where ...] { ... }`,
// keeping strings quote-free in the UI and decoding escaped JSON strings cleanly for display.

import type { MwDraft } from './mwModel.ts'
import { isQuotedString, unquoteValue } from './mwTypedValue.ts'

export interface ViewParam {
  name: string
  type: string
}

export interface ViewColumn {
  id: string
  key: string
  expr: string
  label: string
}

export interface ViewScan {
  index: string
  prefix: string
  limit: string
}

export interface ViewModel {
  name: string
  params: ViewParam[]
  guideRaw: string
  label: string
  scan: ViewScan | null
  where: string
  columns: ViewColumn[]
  otherLines: string[]
}

let vseq = 0
export function nextViewColId(): string {
  vseq += 1
  return `vc_${Date.now().toString(36)}_${vseq}`
}

function findMatchingBrace(source: string, openIdx: number): number {
  let depth = 0
  let quote: string | null = null
  for (let i = openIdx; i < source.length; i += 1) {
    const ch = source[i]
    if (quote) {
      if (ch === '\\') { i += 1; continue }
      if (ch === quote) quote = null
      continue
    }
    if (ch === '/' && source[i + 1] === '/') {
      while (i < source.length && source[i] !== '\n') i += 1
      continue
    }
    if (ch === '"' || ch === "'") { quote = ch; continue }
    if (ch === '{') depth += 1
    else if (ch === '}') {
      depth -= 1
      if (depth === 0) return i
    }
  }
  return -1
}

function splitTopLevel(source: string, sep: string): string[] {
  const out: string[] = []
  let start = 0
  let p = 0, b = 0, c = 0
  let quote: string | null = null
  for (let i = 0; i < source.length; i += 1) {
    const ch = source[i]
    if (quote) {
      if (ch === '\\') { i += 1; continue }
      if (ch === quote) quote = null
      continue
    }
    if (ch === '"' || ch === "'") { quote = ch; continue }
    if (ch === '(') p += 1
    else if (ch === ')') p = Math.max(0, p - 1)
    else if (ch === '[') b += 1
    else if (ch === ']') b = Math.max(0, b - 1)
    else if (ch === '{') c += 1
    else if (ch === '}') c = Math.max(0, c - 1)
    else if (ch === sep && p === 0 && b === 0 && c === 0) {
      out.push(source.slice(start, i))
      start = i + 1
    }
  }
  out.push(source.slice(start))
  return out
}

function parseParams(raw: string): ViewParam[] {
  const t = raw.trim()
  if (!t) return []
  return splitTopLevel(t, ',')
    .map(p => p.trim())
    .filter(Boolean)
    .map(p => {
      const colon = p.indexOf(':')
      if (colon === -1) return { name: p, type: 'node' }
      return { name: p.slice(0, colon).trim(), type: p.slice(colon + 1).trim() }
    })
}

function extractFieldLabels(guideRaw: string): Map<string, string> {
  const map = new Map<string, string>()
  const m = guideRaw.match(/\bfields\s*:\s*\{([\s\S]*?)\}/)
  if (!m) return map
  for (const part of splitTopLevel(m[1], ',')) {
    const colon = part.indexOf(':')
    if (colon === -1) continue
    const key = part.slice(0, colon).trim()
    const val = part.slice(colon + 1).trim()
    if (key && isQuotedString(val)) map.set(key, unquoteValue(val))
  }
  return map
}

export function parseViewBlock(source: string): ViewModel | null {
  const lines = source.trim().split(/\r?\n/)
  let headIdx = 0
  while (headIdx < lines.length && lines[headIdx].trim().startsWith('//')) headIdx += 1
  const bodySource = lines.slice(headIdx).join('\n')

  const headM = bodySource.match(/^view\s+([\p{L}_][\p{L}\p{N}_]*)\s*\(([^)]*)\)\s*\{/u)
  if (!headM) return null
  const openIdx = bodySource.indexOf('{')
  const closeIdx = findMatchingBrace(bodySource, openIdx)
  if (closeIdx === -1) return null

  const inner = bodySource.slice(openIdx + 1, closeIdx)
  const rawLines = inner.split(/\r?\n/)

  const stmts: string[] = []
  let buf = ''
  let depth = 0
  for (const line of rawLines) {
    const t = line.trim()
    if (!buf) {
      if (!t || t.startsWith('//')) continue
      buf = t
      depth = (t.match(/\{/g) ?? []).length - (t.match(/\}/g) ?? []).length
      if (depth <= 0) { stmts.push(buf); buf = '' }
    } else {
      buf += '\n' + t
      depth += (t.match(/\{/g) ?? []).length - (t.match(/\}/g) ?? []).length
      if (depth <= 0) { stmts.push(buf); buf = '' }
    }
  }
  if (buf) stmts.push(buf)

  let guideRaw = ''
  let label = ''
  let fieldLabels = new Map<string, string>()
  let scan: ViewScan | null = null
  let where = ''
  const columns: ViewColumn[] = []
  const otherLines: string[] = []

  for (const stmt of stmts) {
    if (/^guide\s*\{/.test(stmt) && !guideRaw) {
      guideRaw = stmt
      const lm = stmt.match(/\blabel\s*:\s*"((?:\\.|[^"\\])*)"/)
      if (lm) label = unquoteValue(`"${lm[1]}"`)
      fieldLabels = extractFieldLabels(stmt)
      continue
    }
    const scanM = stmt.match(/^scan\s+([\p{L}_][\p{L}\p{N}_.:]*)(?:\s+prefix\s*\(([^)]*)\))?(?:\s+limit\s+(\d+))?$/u)
    if (scanM) {
      scan = {
        index: scanM[1],
        prefix: (scanM[2] ?? '').trim(),
        limit: scanM[3] ?? '512',
      }
      continue
    }
    const projM = stmt.match(/^project(?:\s+where\s+([\s\S]+?))?\s*\{([\s\S]*)\}$/)
    if (projM) {
      where = (projM[1] ?? '').trim()
      for (const part of splitTopLevel(projM[2], ',')) {
        const item = part.trim()
        if (!item) continue
        const colon = item.indexOf(':')
        if (colon === -1) continue
        const key = item.slice(0, colon).trim()
        const expr = item.slice(colon + 1).trim()
        columns.push({
          id: nextViewColId(),
          key,
          expr,
          label: fieldLabels.get(key) ?? '',
        })
      }
      continue
    }
    otherLines.push(stmt)
  }

  return {
    name: headM[1],
    params: parseParams(headM[2]),
    guideRaw,
    label,
    scan,
    where,
    columns,
    otherLines,
  }
}

export function serializeViewBlock(model: ViewModel): string {
  const paramStr = model.params.filter(p => p.name.trim()).map(p => `${p.name.trim()}: ${p.type}`).join(', ')
  const lines: string[] = [`view ${model.name}(${paramStr}) {`]
  if (model.guideRaw) {
    let g = model.guideRaw
    if (model.label.trim()) {
      if (/\blabel\s*:\s*"(?:\\.|[^"\\])*"/.test(g)) {
        g = g.replace(/\blabel\s*:\s*"(?:\\.|[^"\\])*"/, `label: ${JSON.stringify(model.label.trim())}`)
      } else {
        g = g.replace(/guide\s*\{/, `guide { label: ${JSON.stringify(model.label.trim())} `)
      }
    }
    for (const gl of g.split(/\r?\n/)) lines.push(`    ${gl}`)
  } else if (model.label.trim()) {
    lines.push(`    guide { label: ${JSON.stringify(model.label.trim())} }`)
  }
  if (model.scan && model.scan.index.trim()) {
    const prefix = model.scan.prefix.trim() ? ` prefix (${model.scan.prefix.trim()})` : ''
    const limit = model.scan.limit.trim() ? ` limit ${model.scan.limit.trim()}` : ''
    lines.push(`    scan ${model.scan.index.trim()}${prefix}${limit}`)
  }
  for (const extra of model.otherLines) {
    for (const l of extra.split(/\r?\n/)) lines.push(`    ${l}`)
  }
  if (model.columns.length > 0 || model.where.trim()) {
    const header = model.where.trim() ? `    project where ${model.where.trim()} {` : '    project {'
    lines.push(header)
    for (const col of model.columns) {
      if (!col.key.trim()) continue
      lines.push(`        ${col.key.trim()}: ${col.expr.trim() || '""'},`)
    }
    lines.push('    }')
  }
  lines.push('}')
  return lines.join('\n')
}

export function inferColumnType(expr: string, draft: MwDraft): string {
  const t = expr.trim()
  if (isQuotedString(t)) return 'str'
  if (t === 'true' || t === 'false') return 'bool'
  if (/^-?\d+$/.test(t)) return 'int'
  if (/^-?\d+\.\d+$/.test(t)) return 'float'
  if (t === 'node' || t === 'edge') return t
  if (t.includes(' has ')) return 'bool'
  if (/^match\b/.test(t)) return 'expr'
  // Check local component field type for `var:Comp.field`
  const refM = t.match(/:([A-Za-z0-9_.:]+)\.([\p{L}_][\p{L}\p{N}_]*)$/u)
  if (refM) {
    const compName = refM[1]
    const fieldName = refM[2]
    const local = draft.components.find(c => c.name === compName)
    const found = local?.fields.find(f => f.name === fieldName)
    if (found) return found.type
    if (compName.endsWith('::Scene') && fieldName === 'name') return 'str'
    if (compName.endsWith('::Speaker') && fieldName === 'name') return 'str'
    if (compName.endsWith('::Passage') && fieldName === 'open') return 'bool'
    if (compName.endsWith('::Placement') && fieldName === 'at') return 'node'
    if (compName.endsWith('::Placement') && fieldName === 'relation') return 'str'
  }
  return 'expr'
}

export function tryDecodeJsonString(expr: string): Record<string, unknown> | unknown[] | null {
  if (!isQuotedString(expr)) return null
  const text = unquoteValue(expr).trim()
  if (!text.startsWith('{') && !text.startsWith('[')) return null
  try {
    const parsed = JSON.parse(text)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown> | unknown[]) : null
  } catch {
    return null
  }
}

export function listIndexNames(draft: MwDraft): string[] {
  return draft.rawBlocks.filter(b => b.kind === 'index').map(b => b.name)
}
