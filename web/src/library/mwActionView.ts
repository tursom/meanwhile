// Structured visual parser for MW `action` blocks.
// Groups `create node/edge` with their `patch` statements, classifies entities
// (地点 / 角色 / 物品 / 记录 / 设定 / 路线), and decodes escaped JSON strings
// (such as `Place.details`) into readable key-value trees so non-programmers
// never have to read raw escaped code.

export type EntityCategory = 'place' | 'character' | 'item' | 'lore' | 'record' | 'opening' | 'other'

export interface ParsedPatchField {
  key: string
  raw: string
  decodedText?: string
  decodedJson?: Record<string, unknown> | unknown[]
}

export interface ParsedPatch {
  component: string
  fields: ParsedPatchField[]
  lineIndex: number
}

export interface ParsedEntityCard {
  bind: string
  id: string
  name: string
  category: EntityCategory
  patches: ParsedPatch[]
}

export interface ParsedEdgeCard {
  bind: string
  id: string
  from: string
  to: string
  fromName: string
  toName: string
  open?: boolean
  patches: ParsedPatch[]
}

export interface ParsedActionVisual {
  name: string
  label: string
  summary: string
  permission: string
  params: string
  guards: string[]
  entities: ParsedEntityCard[]
  edges: ParsedEdgeCard[]
  standalonePatches: Array<{ target: string; targetName: string; component: string; fields: ParsedPatchField[] }>
  emits: Array<{ event: string; args: string }>
  otherLines: string[]
}

export const ENTITY_CATEGORY_META: Record<EntityCategory, { label: string; badgeClass: string }> = {
  place: { label: '地点', badgeClass: 'cat-place' },
  character: { label: '角色', badgeClass: 'cat-char' },
  item: { label: '物品', badgeClass: 'cat-item' },
  opening: { label: '开局设定', badgeClass: 'cat-opening' },
  lore: { label: '世界书', badgeClass: 'cat-lore' },
  record: { label: '记录', badgeClass: 'cat-record' },
  other: { label: '对象', badgeClass: 'cat-other' },
}

const KEY_LABELS: Record<string, string> = {
  name: '名称',
  title: '标题',
  key: '标识',
  rank: '排序',
  role: '身份',
  profile: '简介',
  initial: '开局状态',
  expression: '神态',
  pose: '姿态',
  card: '角色卡',
  controlled: '玩家控制',
  details: '详情',
  description: '描述',
  parent: '上级地点',
  environment: '环境',
  temperature: '温度',
  humidity: '湿度',
  lighting: '光照',
  weather: '天气',
  noise_range: '听觉范围',
  facilities: '设施',
  content: '内容',
  metadata: '元数据',
  kind: '类型',
  relation: '关系',
  src: '起点',
  dst: '终点',
  open: '开放',
  bidirectional: '双向',
  left: '左手',
  right: '右手',
  at: '位置',
  scene: '所在地点',
  background: '背景',
  clock: '时钟',
  day: '天数',
  accounts: '账号',
  note: '备注',
  summary: '摘要',
  tags: '标签',
  slug: '短名',
  source: '来源',
  speaker: '说话人',
  text: '文本',
  items: '物品',
  slots: '槽位',
  hp: '生命',
  mood: '心情',
  energy: '精力',
}

export function fieldLabel(key: string): string {
  return KEY_LABELS[key] ?? key
}

function unquote(raw: string): string | undefined {
  const t = raw.trim()
  if (t.length >= 2 && t.startsWith('"') && t.endsWith('"')) {
    try { return String(JSON.parse(t)) } catch { return t.slice(1, -1) }
  }
  if (t.length >= 2 && t.startsWith("'") && t.endsWith("'")) {
    return t.slice(1, -1).replace(/\\'/g, "'").replace(/\\\\/g, '\\')
  }
  return undefined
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

function parsePatchFields(inner: string): ParsedPatchField[] {
  const trimmed = inner.trim()
  if (!trimmed) return []
  const fields: ParsedPatchField[] = []
  for (const part of splitTopLevel(trimmed, ',')) {
    const item = part.trim()
    if (!item) continue
    const colon = item.indexOf(':')
    if (colon === -1) {
      fields.push({ key: item, raw: item })
      continue
    }
    const key = item.slice(0, colon).trim()
    const raw = item.slice(colon + 1).trim()
    const text = unquote(raw)
    let decodedJson: Record<string, unknown> | unknown[] | undefined
    if (text && (text.trim().startsWith('{') || text.trim().startsWith('['))) {
      try {
        const parsed = JSON.parse(text)
        if (parsed && typeof parsed === 'object') decodedJson = parsed as Record<string, unknown> | unknown[]
      } catch { /* Keep as plain text. */ }
    }
    fields.push({ key, raw, decodedText: text, decodedJson })
  }
  return fields
}

function classifyEntity(patches: ParsedPatch[]): EntityCategory {
  const comps = patches.map(p => p.component)
  if (comps.some(c => c === 'Place' || c.endsWith('::Scene'))) return 'place'
  if (comps.some(c => c === 'Character' || c.endsWith('::Speaker'))) return 'character'
  if (comps.some(c => c === 'Object' || c.endsWith('::Item') || c.endsWith('::Placement'))) return 'item'
  if (comps.some(c => c === 'Opening')) return 'opening'
  if (comps.some(c => c === 'LoreEntry')) return 'lore'
  if (comps.some(c => c === 'Record')) return 'record'
  return 'other'
}

function inferEntityName(id: string, patches: ParsedPatch[]): string {
  for (const wanted of ['name', 'title', 'label', 'key']) {
    for (const p of patches) {
      const f = p.fields.find(x => x.key === wanted)
      if (f?.decodedText && f.decodedText.trim()) return f.decodedText.trim()
    }
  }
  return id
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
    if (ch === '"' || ch === "'") { quote = ch; continue }
    if (ch === '{') depth += 1
    else if (ch === '}') {
      depth -= 1
      if (depth === 0) return i
    }
  }
  return -1
}

export function parseActionVisual(source: string): ParsedActionVisual | null {
  const headMatch = source.match(/^action\s+([\p{L}_][\p{L}\p{N}_]*)\s*\(([^)]*)\)\s+requires\s+(\w+)\s*\{/u)
  if (!headMatch) return null
  const openIdx = source.indexOf('{')
  const closeIdx = findMatchingBrace(source, openIdx)
  if (closeIdx === -1) return null

  const inner = source.slice(openIdx + 1, closeIdx)
  const rawLines = inner.split(/\r?\n/)

  let label = ''
  let summary = ''
  const guards: string[] = []
  const entityMap = new Map<string, ParsedEntityCard>()
  const entityOrder: string[] = []
  const edgeMap = new Map<string, ParsedEdgeCard>()
  const edgeOrder: string[] = []
  const rawStandalone: Array<{ target: string; component: string; fields: ParsedPatchField[] }> = []
  const emits: Array<{ event: string; args: string }> = []
  const otherLines: string[] = []

  // Group multi-line statements cleanly.
  const stmts: Array<{ text: string; lineIndex: number }> = []
  let buf = ''
  let bufLine = 0
  let depth = 0
  for (let idx = 0; idx < rawLines.length; idx += 1) {
    const line = rawLines[idx]
    const t = line.trim()
    if (!buf) {
      if (!t || t.startsWith('//')) continue
      buf = t
      bufLine = idx
      depth = (t.match(/\{/g) ?? []).length - (t.match(/\}/g) ?? []).length
      if (depth <= 0) { stmts.push({ text: buf, lineIndex: bufLine }); buf = '' }
    } else {
      buf += ' ' + t
      depth += (t.match(/\{/g) ?? []).length - (t.match(/\}/g) ?? []).length
      if (depth <= 0) { stmts.push({ text: buf, lineIndex: bufLine }); buf = '' }
    }
  }
  if (buf) stmts.push({ text: buf, lineIndex: bufLine })

  for (const { text, lineIndex } of stmts) {
    if (/^guide\s*\{/.test(text)) {
      const lm = text.match(/\blabel\s*:\s*"((?:\\.|[^"\\])*)"/)
      const sm = text.match(/\bsummary\s*:\s*"((?:\\.|[^"\\])*)"/)
      if (lm) label = unquote(`"${lm[1]}"`) ?? lm[1]
      if (sm) summary = unquote(`"${sm[1]}"`) ?? sm[1]
      continue
    }
    if (/^guard\s+/.test(text)) {
      guards.push(text.replace(/^guard\s+/, '').trim())
      continue
    }
    const createNode = text.match(/^create\s+node\s+as\s+([\p{L}_][\p{L}\p{N}_]*)\s+id\s+(.+)$/u)
    if (createNode) {
      const bind = createNode[1]
      const id = unquote(createNode[2]) ?? createNode[2].trim()
      entityMap.set(bind, { bind, id, name: id, category: 'other', patches: [] })
      entityOrder.push(bind)
      continue
    }
    const createEdge = text.match(/^create\s+edge\s+from\s+([\p{L}_][\p{L}\p{N}_]*)\s+to\s+([\p{L}_][\p{L}\p{N}_]*)\s+as\s+([\p{L}_][\p{L}\p{N}_]*)\s+id\s+(.+)$/u)
    if (createEdge) {
      const [, from, to, bind, rawId] = createEdge
      const id = unquote(rawId) ?? rawId.trim()
      edgeMap.set(bind, { bind, id, from, to, fromName: from, toName: to, patches: [] })
      edgeOrder.push(bind)
      continue
    }
    const patchMatch = text.match(/^patch\s+([\p{L}_][\p{L}\p{N}_]*):([A-Za-z0-9_.:]+)\s*\{([\s\S]*)\}$/u)
    if (patchMatch) {
      const [, target, component, body] = patchMatch
      const fields = parsePatchFields(body)
      const patch: ParsedPatch = { component, fields, lineIndex }
      if (entityMap.has(target)) {
        entityMap.get(target)!.patches.push(patch)
      } else if (edgeMap.has(target)) {
        const edge = edgeMap.get(target)!
        edge.patches.push(patch)
        const openField = fields.find(f => f.key === 'open')
        if (openField) edge.open = openField.raw === 'true'
      } else {
        rawStandalone.push({ target, component, fields })
      }
      continue
    }
    const emitMatch = text.match(/^emit\s+([\p{L}_][\p{L}\p{N}_]*)\s*\{([\s\S]*)\}$/u)
    if (emitMatch) {
      emits.push({ event: emitMatch[1], args: emitMatch[2].trim() })
      continue
    }
    otherLines.push(text)
  }

  const entities = entityOrder.map(bind => {
    const card = entityMap.get(bind)!
    card.category = classifyEntity(card.patches)
    card.name = inferEntityName(card.id, card.patches)
    return card
  })
  const nameOf = (bind: string) => entityMap.get(bind)?.name ?? bind
  const edges = edgeOrder.map(bind => {
    const edge = edgeMap.get(bind)!
    edge.fromName = nameOf(edge.from)
    edge.toName = nameOf(edge.to)
    return edge
  })
  const standalonePatches = rawStandalone.map(p => ({
    ...p,
    targetName: nameOf(p.target),
  }))

  return {
    name: headMatch[1],
    label,
    summary,
    permission: headMatch[3],
    params: headMatch[2].trim(),
    guards,
    entities,
    edges,
    standalonePatches,
    emits,
    otherLines,
  }
}

/** Update the `guide { label: "..." }` of an action block without touching other statements. */
export function updateActionGuideLabel(source: string, newLabel: string): string {
  const escaped = JSON.stringify(newLabel)
  if (/\blabel\s*:\s*"(?:\\.|[^"\\])*"/.test(source)) {
    return source.replace(/\blabel\s*:\s*"(?:\\.|[^"\\])*"/, `label: ${escaped}`)
  }
  if (/guide\s*\{/.test(source)) {
    return source.replace(/guide\s*\{/, `guide { label: ${escaped} `)
  }
  return source.replace(/\{/, `{\n    guide { label: ${escaped} }`)
}

/** Update a single top-level string field value inside `patch <bind>:<component> { ... }`. */
export function updateActionPatchStringField(
  source: string,
  bind: string,
  component: string,
  fieldKey: string,
  newValue: string,
): string {
  const lines = source.split(/\r?\n/)
  const prefix = `patch ${bind}:${component} {`
  for (let i = 0; i < lines.length; i += 1) {
    if (!lines[i].trim().startsWith(prefix)) continue
    const keyRe = new RegExp(`(\\b${fieldKey}\\s*:\\s*)"(?:\\\\.|[^"\\\\])*"`)
    if (keyRe.test(lines[i])) {
      lines[i] = lines[i].replace(keyRe, `$1${JSON.stringify(newValue)}`)
      return lines.join('\n')
    }
  }
  return source
}

/** Toggle `open: true/false` on an edge patch. */
export function updateActionEdgeOpen(source: string, bind: string, open: boolean): string {
  const lines = source.split(/\r?\n/)
  const prefix = `patch ${bind}:`
  for (let i = 0; i < lines.length; i += 1) {
    if (!lines[i].trim().startsWith(prefix) || !lines[i].includes('Passage')) continue
    if (/\bopen\s*:\s*(?:true|false)\b/.test(lines[i])) {
      lines[i] = lines[i].replace(/\bopen\s*:\s*(?:true|false)\b/, `open: ${open ? 'true' : 'false'}`)
      return lines.join('\n')
    }
  }
  return source
}
