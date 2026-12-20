import { blockStatements, componentRecords } from './mwEntity.ts'
import type { BlockKind, MwDraft, MwRawBlock } from './mwModel.ts'

export interface FlowNode {
  id: string
  blockId: string
  kind: Extract<BlockKind, 'action' | 'event' | 'on'>
  name: string
  label: string
  touches: string[]
}

export interface FlowEdge {
  from: string
  to: string
  kind: 'emit' | 'trigger'
}

export interface FlowGraph {
  nodes: FlowNode[]
  edges: FlowEdge[]
}

export interface BuilderCondition {
  kind: 'has' | 'lacks' | 'eq' | 'neq' | 'nonempty'
  target: string
  component: string
  field: string
  value: string
}

export interface BuilderEffect {
  kind: 'patch_field' | 'set_field' | 'emit_event'
  target: string
  component: string
  field: string
  value: string
  eventName: string
}

export interface SimpleActionSpec {
  name: string
  label: string
  summary: string
  permission: 'write' | 'author'
  params: Array<{ name: string; type: 'node' | 'edge' | 'str' | 'int' | 'bool' }>
  conditions: BuilderCondition[]
  effects: BuilderEffect[]
}

export function extractLabel(source: string): string {
  const guide = blockStatements(source)?.statements.find(s => /^guide\s*\{/.test(s.text))
  const match = guide?.text.match(/\blabel\s*:\s*"((?:\\.|[^"\\])*)"/)
  return match ? match[1] : ''
}

function extractTouches(source: string): string[] {
  const found = new Set<string>()
  for (const { text } of blockStatements(source)?.statements ?? []) {
    if (/^(?:for|step)\s/.test(text)) {
      for (const name of extractTouches(text)) found.add(name)
    }
    for (const record of componentRecords(text)) found.add(record.component)
    const set = text.match(/^set\s+[\p{L}_][\p{L}\p{N}_.]*:([\p{L}\p{N}_.:]+)\./u)
    if (set) found.add(set[1])
  }
  return [...found]
}

function extractEmits(source: string): string[] {
  const found = new Set<string>()
  const re = /\bemit\s+([\p{L}_][\p{L}\p{N}_]*)\b/gu
  let m: RegExpExecArray | null
  while ((m = re.exec(source))) found.add(m[1])
  return [...found]
}

export function buildFlowGraph(draft: MwDraft): FlowGraph {
  const nodes: FlowNode[] = []
  const edges: FlowEdge[] = []
  const eventNodes = new Map<string, string>()

  for (const b of draft.rawBlocks) {
    if (b.kind !== 'action' && b.kind !== 'event' && b.kind !== 'on') continue
    const node: FlowNode = {
      id: `${b.kind}:${b.id}`,
      blockId: b.id,
      kind: b.kind,
      name: b.name,
      label: extractLabel(b.source) || b.name,
      touches: extractTouches(b.source),
    }
    nodes.push(node)
    if (b.kind === 'event') eventNodes.set(b.name, node.id)
  }

  for (const b of draft.rawBlocks) {
    if (b.kind !== 'action' && b.kind !== 'on') continue
    const fromId = `${b.kind}:${b.id}`
    if (b.kind === 'on') {
      const evId = eventNodes.get(b.name)
      if (evId) edges.push({ from: evId, to: fromId, kind: 'trigger' })
    }
    for (const emitted of extractEmits(b.source)) {
      const evId = eventNodes.get(emitted)
      if (evId) edges.push({ from: fromId, to: evId, kind: 'emit' })
    }
  }

  return { nodes, edges }
}

function formatLiteral(raw: string): string {
  const t = raw.trim()
  if (t === 'true' || t === 'false' || /^-?\d+(?:\.\d+)?$/.test(t)) return t
  if ((t.startsWith('"') && t.endsWith('"')) || (t.startsWith("'") && t.endsWith("'"))) return t
  return JSON.stringify(t)
}

export function conditionToCode(cond: BuilderCondition): string | null {
  const target = cond.target.trim()
  if (!target) return null
  if (cond.kind === 'has') return cond.component ? `${target} has ${cond.component}` : null
  if (cond.kind === 'lacks') return cond.component ? `${target} lacks ${cond.component}` : null
  if (cond.kind === 'nonempty') return `len(${target}) > 0`
  if (!cond.component || !cond.field) return null
  const ref = `${target}:${cond.component}.${cond.field}`
  const val = formatLiteral(cond.value)
  return cond.kind === 'eq' ? `${ref} == ${val}` : `${ref} != ${val}`
}

export function effectToCode(eff: BuilderEffect): string | null {
  if (eff.kind === 'emit_event') {
    if (!eff.eventName.trim()) return null
    return `emit ${eff.eventName.trim()} {}`
  }
  const target = eff.target.trim()
  if (!target || !eff.component || !eff.field) return null
  const val = formatLiteral(eff.value)
  if (eff.kind === 'set_field') return `set ${target}:${eff.component}.${eff.field} = ${val}`
  return `patch ${target}:${eff.component} { ${eff.field}: ${val} }`
}

export function conditionToSentence(cond: BuilderCondition): string {
  if (cond.kind === 'has') return `「${cond.target}」拥有卡片「${cond.component}」`
  if (cond.kind === 'lacks') return `「${cond.target}」还没有卡片「${cond.component}」`
  if (cond.kind === 'nonempty') return `「${cond.target}」不能为空`
  const op = cond.kind === 'eq' ? '等于' : '不等于'
  return `「${cond.target}」的 ${cond.component}.${cond.field} ${op} ${cond.value || '""'}`
}

export function effectToSentence(eff: BuilderEffect): string {
  if (eff.kind === 'emit_event') return `触发事件「${eff.eventName}」`
  if (eff.kind === 'set_field') return `更新「${eff.target}」的 ${eff.component}.${eff.field} 为 ${eff.value || '""'}`
  return `给「${eff.target}」写入卡片 ${eff.component}（${eff.field} = ${eff.value || '""'}）`
}

export function buildActionBlock(spec: SimpleActionSpec): MwRawBlock {
  const safeName = spec.name.trim().replace(/[^A-Za-z0-9_]/g, '') || 'NewAction'
  const paramStr = spec.params
    .filter(p => p.name.trim())
    .map(p => `${p.name.trim()}: ${p.type}`)
    .join(', ')
  const lines: string[] = [`action ${safeName}(${paramStr}) requires ${spec.permission} {`]
  if (spec.label.trim() || spec.summary.trim()) {
    const parts: string[] = []
    if (spec.label.trim()) parts.push(`label: ${JSON.stringify(spec.label.trim())}`)
    if (spec.summary.trim()) parts.push(`summary: ${JSON.stringify(spec.summary.trim())}`)
    lines.push(`    guide { ${parts.join(' ')} }`)
  }
  for (const cond of spec.conditions) {
    const code = conditionToCode(cond)
    if (code) lines.push(`    guard ${code}`)
  }
  for (const eff of spec.effects) {
    const code = effectToCode(eff)
    if (code) lines.push(`    ${code}`)
  }
  lines.push('}')
  const source = lines.join('\n')
  return {
    id: `action:${safeName}:${Date.now()}`,
    kind: 'action',
    name: safeName,
    preview: `action ${safeName}(${paramStr}) requires ${spec.permission} { ... }`,
    source,
  }
}
