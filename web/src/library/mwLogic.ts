// Unified vertical step-flow model for MW `action` and `on` reaction logic.
// Unknown statements or complex sub-expressions fall back cleanly to `raw`
// so existing hand-written scripts are never corrupted on round-trip.

import type { MwDraft } from './mwModel.ts'
import { displayRawValue, type TypedVar } from './mwTypedValue.ts'

export type LogicOp = '==' | '!=' | '>=' | '<=' | '>' | '<'

export type LogicCondition =
  | { kind: 'has'; target: string; component: string }
  | { kind: 'lacks'; target: string; component: string }
  | { kind: 'nonempty'; target: string }
  | { kind: 'compare'; target: string; component: string; field: string; op: LogicOp; value: string }
  | { kind: 'var_compare'; left: string; op: LogicOp; right: string }
  | { kind: 'raw'; source: string }

export type LogicStep =
  | { id: string; kind: 'guard'; combinator: 'and' | 'or'; conditions: LogicCondition[] }
  | { id: string; kind: 'let_random'; bind: string; min: string; max: string }
  | { id: string; kind: 'let_value'; bind: string; expr: string }
  | { id: string; kind: 'create_node'; bind: string; idExpr: string }
  | { id: string; kind: 'create_edge'; from: string; to: string; bind: string; idExpr: string }
  | { id: string; kind: 'set'; target: string; component: string; field: string; value: string }
  | { id: string; kind: 'patch'; target: string; component: string; fields: Array<{ key: string; value: string }> }
  | { id: string; kind: 'emit'; event: string; args: Array<{ key: string; value: string }> }
  | { id: string; kind: 'raw'; source: string }

export interface LogicParam {
  name: string
  type: string
}

export interface LogicBlock {
  blockKind: 'action' | 'on'
  name: string
  permission: 'write' | 'author' | 'system_sync' | string
  params: LogicParam[]
  guideRaw: string
  label: string
  summary: string
  steps: LogicStep[]
}

export interface CardCatalogEntry {
  name: string
  fields: Array<{ name: string; type: string }>
}

let seq = 0
export function nextStepId(prefix = 's'): string {
  seq += 1
  return `${prefix}_${Date.now().toString(36)}_${seq}`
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

function splitByWord(expr: string, word: 'and' | 'or'): string[] {
  const parts: string[] = []
  let start = 0
  let p = 0, b = 0, c = 0
  let quote: string | null = null
  for (let i = 0; i < expr.length; i += 1) {
    const ch = expr[i]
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
    else if (p === 0 && b === 0 && c === 0) {
      const slice = expr.slice(i)
      const re = word === 'and' ? /^and\b/ : /^or\b/
      const prevOk = i === 0 || /[\s)]/.test(expr[i - 1])
      if (prevOk && re.test(slice)) {
        const nextIdx = i + word.length
        if (nextIdx >= expr.length || /[\s(]/.test(expr[nextIdx])) {
          parts.push(expr.slice(start, i).trim())
          start = nextIdx
          i = nextIdx - 1
        }
      }
    }
  }
  parts.push(expr.slice(start).trim())
  return parts.filter(Boolean)
}

function parseSingleCondition(raw: string): LogicCondition {
  const t = raw.trim()
  const hasM = t.match(/^([\p{L}_][\p{L}\p{N}_.]*)\s+has\s+([A-Za-z0-9_.:]+)$/u)
  if (hasM) return { kind: 'has', target: hasM[1], component: hasM[2] }
  const lacksM = t.match(/^([\p{L}_][\p{L}\p{N}_.]*)\s+lacks\s+([A-Za-z0-9_.:]+)$/u)
  if (lacksM) return { kind: 'lacks', target: lacksM[1], component: lacksM[2] }
  const lenM = t.match(/^len\(([\p{L}_][\p{L}\p{N}_.]*)\)\s*>\s*0$/u)
  if (lenM) return { kind: 'nonempty', target: lenM[1] }
  const cmpM = t.match(/^([\p{L}_][\p{L}\p{N}_.]*):([A-Za-z0-9_.:]+)\.([\p{L}_][\p{L}\p{N}_]*)\s*(==|!=|>=|<=|>|<)\s*(.+)$/u)
  if (cmpM) {
    return {
      kind: 'compare',
      target: cmpM[1],
      component: cmpM[2],
      field: cmpM[3],
      op: cmpM[4] as LogicOp,
      value: cmpM[5].trim(),
    }
  }
  const vcmpM = t.match(/^([\p{L}_][\p{L}\p{N}_.]*)\s*(==|!=|>=|<=|>|<)\s*(.+)$/u)
  if (vcmpM) {
    return { kind: 'var_compare', left: vcmpM[1], op: vcmpM[2] as LogicOp, right: vcmpM[3].trim() }
  }
  return { kind: 'raw', source: t }
}

function parseGuard(expr: string): { combinator: 'and' | 'or'; conditions: LogicCondition[] } {
  const orParts = splitByWord(expr, 'or')
  const andParts = splitByWord(expr, 'and')
  // Only split cleanly on top-level combinator when there's no mixing.
  if (andParts.length > 1 && orParts.length === 1) {
    return { combinator: 'and', conditions: andParts.map(parseSingleCondition) }
  }
  if (orParts.length > 1 && andParts.length === 1) {
    return { combinator: 'or', conditions: orParts.map(parseSingleCondition) }
  }
  return { combinator: 'and', conditions: [parseSingleCondition(expr)] }
}

function parseKeyValues(body: string): Array<{ key: string; value: string }> {
  const trimmed = body.trim()
  if (!trimmed) return []
  const items: Array<{ key: string; value: string }> = []
  for (const part of splitTopLevel(trimmed, ',')) {
    const p = part.trim()
    if (!p) continue
    const colon = p.indexOf(':')
    if (colon === -1) items.push({ key: p, value: p })
    else items.push({ key: p.slice(0, colon).trim(), value: p.slice(colon + 1).trim() })
  }
  return items
}

function parseParams(raw: string): LogicParam[] {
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

function unquoteStr(raw: string): string {
  const t = raw.trim()
  if (t.length >= 2 && t.startsWith('"') && t.endsWith('"')) {
    try { return String(JSON.parse(t)) } catch { return t.slice(1, -1) }
  }
  return t
}

export function parseLogicBlock(source: string): LogicBlock | null {
  const trimmed = source.trim()
  // Strip optional leading comments into raw steps if needed? Keep head match anchored.
  const lines = trimmed.split(/\r?\n/)
  let headIdx = 0
  while (headIdx < lines.length && lines[headIdx].trim().startsWith('//')) headIdx += 1
  const bodySource = lines.slice(headIdx).join('\n')

  let blockKind: 'action' | 'on'
  let name = ''
  let permission = 'write'
  let params: LogicParam[] = []

  const actionHead = bodySource.match(/^action\s+([\p{L}_][\p{L}\p{N}_]*)\s*\(([^)]*)\)\s+requires\s+(\w+)\s*\{/u)
  const onHead = bodySource.match(/^on\s+([\p{L}_][\p{L}\p{N}_]*)\s*\{/u)
  if (actionHead) {
    blockKind = 'action'
    name = actionHead[1]
    params = parseParams(actionHead[2])
    permission = actionHead[3]
  } else if (onHead) {
    blockKind = 'on'
    name = onHead[1]
  } else {
    return null
  }

  const openIdx = bodySource.indexOf('{')
  const closeIdx = findMatchingBrace(bodySource, openIdx)
  if (closeIdx === -1) return null

  const inner = bodySource.slice(openIdx + 1, closeIdx)
  const rawLines = inner.split(/\r?\n/)

  let guideRaw = ''
  let label = ''
  let summary = ''
  const steps: LogicStep[] = []

  // Group multi-line statements preserving comments verbatim.
  const stmts: string[] = []
  let buf = ''
  let depth = 0
  for (const line of rawLines) {
    const t = line.trim()
    if (!buf) {
      if (!t) continue
      if (t.startsWith('//')) { stmts.push(line.trim()); continue }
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

  for (const stmt of stmts) {
    if (blockKind === 'action' && /^guide\s*\{/.test(stmt) && !guideRaw) {
      guideRaw = stmt
      const lm = stmt.match(/\blabel\s*:\s*"((?:\\.|[^"\\])*)"/)
      const sm = stmt.match(/\bsummary\s*:\s*"((?:\\.|[^"\\])*)"/)
      if (lm) label = unquoteStr(`"${lm[1]}"`)
      if (sm) summary = unquoteStr(`"${sm[1]}"`)
      continue
    }
    const guardM = stmt.match(/^guard\s+([\s\S]+)$/)
    if (guardM && !stmt.includes('\n')) {
      const parsed = parseGuard(guardM[1])
      steps.push({ id: nextStepId('g'), kind: 'guard', ...parsed })
      continue
    }
    const randM = stmt.match(/^let\s+([\p{L}_][\p{L}\p{N}_]*)\s*=\s*random\(\s*([^,]+)\s*,\s*([^)]+)\s*\)$/u)
    if (randM) {
      steps.push({ id: nextStepId('r'), kind: 'let_random', bind: randM[1], min: randM[2].trim(), max: randM[3].trim() })
      continue
    }
    const letM = stmt.match(/^let\s+([\p{L}_][\p{L}\p{N}_]*)\s*=\s*(.+)$/u)
    if (letM && !stmt.includes('\n') && !stmt.includes('{')) {
      steps.push({ id: nextStepId('l'), kind: 'let_value', bind: letM[1], expr: letM[2].trim() })
      continue
    }
    const createNodeM = stmt.match(/^create\s+node\s+as\s+([\p{L}_][\p{L}\p{N}_]*)\s+id\s+(.+)$/u)
    if (createNodeM && !stmt.includes('\n')) {
      steps.push({ id: nextStepId('cn'), kind: 'create_node', bind: createNodeM[1], idExpr: createNodeM[2].trim() })
      continue
    }
    const createEdgeM = stmt.match(/^create\s+edge\s+from\s+([\p{L}_][\p{L}\p{N}_.]*)\s+to\s+([\p{L}_][\p{L}\p{N}_.]*)\s+as\s+([\p{L}_][\p{L}\p{N}_]*)\s+id\s+(.+)$/u)
    if (createEdgeM && !stmt.includes('\n')) {
      steps.push({
        id: nextStepId('ce'),
        kind: 'create_edge',
        from: createEdgeM[1],
        to: createEdgeM[2],
        bind: createEdgeM[3],
        idExpr: createEdgeM[4].trim(),
      })
      continue
    }
    const setM = stmt.match(/^set\s+([\p{L}_][\p{L}\p{N}_.]*):([A-Za-z0-9_.:]+)\.([\p{L}_][\p{L}\p{N}_]*)\s*=\s*(.+)$/u)
    if (setM && !stmt.includes('\n')) {
      steps.push({ id: nextStepId('s'), kind: 'set', target: setM[1], component: setM[2], field: setM[3], value: setM[4].trim() })
      continue
    }
    const patchM = stmt.match(/^patch\s+([\p{L}_][\p{L}\p{N}_.]*):([A-Za-z0-9_.:]+)\s*\{([\s\S]*)\}$/u)
    if (patchM) {
      steps.push({ id: nextStepId('p'), kind: 'patch', target: patchM[1], component: patchM[2], fields: parseKeyValues(patchM[3]) })
      continue
    }
    const emitM = stmt.match(/^emit\s+([\p{L}_][\p{L}\p{N}_]*)\s*\{([\s\S]*)\}$/u)
    if (emitM) {
      steps.push({ id: nextStepId('e'), kind: 'emit', event: emitM[1], args: parseKeyValues(emitM[2]) })
      continue
    }
    steps.push({ id: nextStepId('raw'), kind: 'raw', source: stmt })
  }

  return { blockKind, name, permission, params, guideRaw, label, summary, steps }
}

function serializeCondition(cond: LogicCondition): string {
  switch (cond.kind) {
    case 'has': return `${cond.target} has ${cond.component}`
    case 'lacks': return `${cond.target} lacks ${cond.component}`
    case 'nonempty': return `len(${cond.target}) > 0`
    case 'compare': return `${cond.target}:${cond.component}.${cond.field} ${cond.op} ${cond.value}`
    case 'var_compare': return `${cond.left} ${cond.op} ${cond.right}`
    case 'raw': return cond.source
  }
}

export function serializeLogicStep(step: LogicStep): string {
  switch (step.kind) {
    case 'guard': {
      const exprs = step.conditions.map(serializeCondition).filter(Boolean)
      if (exprs.length === 0) return '// (空条件)'
      return `guard ${exprs.join(` ${step.combinator} `)}`
    }
    case 'let_random':
      return `let ${step.bind || 'roll'} = random(${step.min || '1'}, ${step.max || '100'})`
    case 'let_value':
      return `let ${step.bind || 'temp'} = ${step.expr || '0'}`
    case 'create_node':
      return `create node as ${step.bind || 'obj'} id ${step.idExpr || '"new_node"'}`
    case 'create_edge':
      return `create edge from ${step.from || 'a'} to ${step.to || 'b'} as ${step.bind || 'edge'} id ${step.idExpr || '"new_edge"'}`
    case 'set':
      return `set ${step.target}:${step.component}.${step.field} = ${step.value}`
    case 'patch': {
      if (step.fields.length === 0) return `patch ${step.target}:${step.component} {}`
      const body = step.fields.map(f => (f.key === f.value ? f.key : `${f.key}: ${f.value}`)).join(', ')
      return `patch ${step.target}:${step.component} { ${body} }`
    }
    case 'emit': {
      if (step.args.length === 0) return `emit ${step.event} {}`
      const body = step.args.map(a => (a.key === a.value ? a.key : `${a.key}: ${a.value}`)).join(', ')
      return `emit ${step.event} { ${body} }`
    }
    case 'raw':
      return step.source
  }
}

export function serializeLogicBlock(block: LogicBlock): string {
  const lines: string[] = []
  if (block.blockKind === 'action') {
    const paramStr = block.params.filter(p => p.name.trim()).map(p => `${p.name.trim()}: ${p.type}`).join(', ')
    lines.push(`action ${block.name}(${paramStr}) requires ${block.permission} {`)
    if (block.guideRaw) {
      let g = block.guideRaw
      if (block.label.trim()) {
        if (/\blabel\s*:\s*"(?:\\.|[^"\\])*"/.test(g)) {
          g = g.replace(/\blabel\s*:\s*"(?:\\.|[^"\\])*"/, `label: ${JSON.stringify(block.label.trim())}`)
        } else {
          g = g.replace(/guide\s*\{/, `guide { label: ${JSON.stringify(block.label.trim())} `)
        }
      }
      if (block.summary.trim() && /\bsummary\s*:\s*"(?:\\.|[^"\\])*"/.test(g)) {
        g = g.replace(/\bsummary\s*:\s*"(?:\\.|[^"\\])*"/, `summary: ${JSON.stringify(block.summary.trim())}`)
      }
      for (const gl of g.split(/\r?\n/)) lines.push(`    ${gl}`)
    } else if (block.label.trim() || block.summary.trim()) {
      const bits: string[] = []
      if (block.label.trim()) bits.push(`label: ${JSON.stringify(block.label.trim())}`)
      if (block.summary.trim()) bits.push(`summary: ${JSON.stringify(block.summary.trim())}`)
      lines.push(`    guide { ${bits.join(' ')} }`)
    }
  } else {
    lines.push(`on ${block.name} {`)
  }
  for (const step of block.steps) {
    const text = serializeLogicStep(step)
    for (const sl of text.split(/\r?\n/)) lines.push(`    ${sl}`)
  }
  lines.push('}')
  return lines.join('\n')
}

export function buildCardCatalog(draft: MwDraft): CardCatalogEntry[] {
  return draft.components.map(c => ({
    name: c.name,
    fields: c.fields.map(f => ({ name: f.name, type: f.type })),
  }))
}

export function collectTypedVars(block: LogicBlock, draft: MwDraft, beforeIndex: number): TypedVar[] {
  const vars: TypedVar[] = []
  const push = (name: string, type: string) => {
    const t = name.trim()
    if (t && !vars.some(v => v.name === t)) vars.push({ name: t, type })
  }
  if (block.blockKind === 'action') {
    for (const p of block.params) push(p.name, p.type)
  } else {
    const ev = draft.rawBlocks.find(b => b.kind === 'event' && b.name === block.name)
    const eventLine = ev?.source.split(/\r?\n/).find(l => /^event\s+/.test(l.trim())) ?? ''
    const sigM = eventLine.trim().match(/^event\s+[\p{L}_][\p{L}\p{N}_]*\s*\(([^)]*)\)/u)
    if (sigM) {
      for (const p of parseParams(sigM[1])) push(`event.${p.name}`, p.type)
    }
  }
  for (let i = 0; i < beforeIndex; i += 1) {
    const step = block.steps[i]
    if (!step) continue
    if (step.kind === 'let_random') push(step.bind, 'int')
    else if (step.kind === 'let_value') push(step.bind, 'expr')
    else if (step.kind === 'create_node') push(step.bind, 'node')
    else if (step.kind === 'create_edge') push(step.bind, 'edge')
    else if (step.kind === 'raw') {
      const m = step.source.match(/^create\s+(node|edge)\s+.*?\bas\s+([\p{L}_][\p{L}\p{N}_]*)\b/u)
      if (m) push(m[2], m[1])
    }
  }
  return vars
}

export function collectAvailableVars(block: LogicBlock, draft: MwDraft, beforeIndex: number): string[] {
  return collectTypedVars(block, draft, beforeIndex).map(v => v.name)
}

export function getEventParamTypes(draft: MwDraft, eventName: string): Map<string, string> {
  const map = new Map<string, string>()
  const ev = draft.rawBlocks.find(b => b.kind === 'event' && b.name === eventName)
  const eventLine = ev?.source.split(/\r?\n/).find(l => /^event\s+/.test(l.trim())) ?? ''
  const sigM = eventLine.trim().match(/^event\s+[\p{L}_][\p{L}\p{N}_]*\s*\(([^)]*)\)/u)
  if (sigM) {
    for (const p of parseParams(sigM[1])) map.set(p.name, p.type)
  }
  return map
}

/** Gently detect references to a `let` variable that is defined later in the action. */
export function checkStepOrderWarnings(block: LogicBlock): Map<string, string> {
  const warnings = new Map<string, string>()
  const laterBinds = new Map<string, number>()
  block.steps.forEach((step, idx) => {
    if ((step.kind === 'let_random' || step.kind === 'let_value'
        || step.kind === 'create_node' || step.kind === 'create_edge') && step.bind.trim()) {
      laterBinds.set(step.bind.trim(), idx)
    }
  })
  block.steps.forEach((step, idx) => {
    const text = serializeLogicStep(step)
    for (const [bind, defIdx] of laterBinds.entries()) {
      if (defIdx <= idx) continue
      const re = new RegExp(`\\b${bind}\\b`)
      // Avoid matching the let binding itself
      if (re.test(text)) {
        warnings.set(step.id, `引用了「${bind}」，但它在第 ${defIdx + 1} 步才生成，建议把这步移到后面。`)
        break
      }
    }
  })
  return warnings
}

export function summarizeCondition(cond: LogicCondition): string {
  const opText: Record<LogicOp, string> = {
    '==': '等于', '!=': '不等于', '>=': '不小于', '<=': '不大于', '>': '大于', '<': '小于',
  }
  switch (cond.kind) {
    case 'has': return `「${cond.target}」拥有「${cond.component}」`
    case 'lacks': return `「${cond.target}」缺少「${cond.component}」`
    case 'nonempty': return `「${cond.target}」不为空`
    case 'compare': return `「${cond.target}」的 ${cond.component}.${cond.field} ${opText[cond.op]} ${displayRawValue(cond.value)}`
    case 'var_compare': return `「${cond.left}」${opText[cond.op]} ${displayRawValue(cond.right)}`
    case 'raw': return cond.source
  }
}

export function summarizeLogicStep(step: LogicStep): string {
  switch (step.kind) {
    case 'guard': {
      if (step.conditions.length === 0) return '（未添加条件）'
      const sep = step.combinator === 'and' ? ' 且 ' : ' 或 '
      return `必须满足：${step.conditions.map(summarizeCondition).join(sep)}`
    }
    case 'let_random':
      return `从 ${step.min} 到 ${step.max} 随机取一个整数，记作「${step.bind}」`
    case 'let_value':
      return `计算 ${step.expr}，记作「${step.bind}」`
    case 'create_node':
      return `创建新对象（编号 ${displayRawValue(step.idExpr)}），记作「${step.bind}」`
    case 'create_edge':
      return `从「${step.from}」到「${step.to}」建立连线（编号 ${displayRawValue(step.idExpr)}），记作「${step.bind}」`
    case 'set':
      return `把「${step.target}」的 ${step.component}.${step.field} 设为 ${displayRawValue(step.value)}`
    case 'patch':
      return `给「${step.target}」写入卡片「${step.component}」（${step.fields.length} 栏）`
    case 'emit':
      return `发出事件「${step.event}」`
    case 'raw':
      return step.source.split(/\r?\n/)[0].slice(0, 72)
  }
}

export function isBulkInitAction(source: string): boolean {
  const count = (source.match(/^\s*create\s+(?:node|edge)\b/gm) ?? []).length
  return count >= 3
}
