// Structured visual parser for MW `action` blocks.
// Groups node/edge initializers with their `patch` statements, classifies entities
// (地点 / 角色 / 物品 / 记录 / 设定 / 路线), and decodes escaped JSON strings
// (such as `Place.details`) into readable key-value trees so non-programmers
// never have to read raw escaped code.

import { blockStatements, componentRecords, parseEntity } from './mwEntity.ts'
import { skipString, skipWsAndComments } from './mwModel.ts'

export type EntityCategory = 'place' | 'character' | 'item' | 'lore' | 'record' | 'opening' | 'other'

export interface ParsedPatchField {
  key: string
  raw: string
  start: number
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
  if ((t[0] !== '"' && t[0] !== "'") || skipString(t, 0) !== t.length) return undefined
  if (t.length >= 2 && t.startsWith('"') && t.endsWith('"')) {
    try { return String(JSON.parse(t)) } catch { return t.slice(1, -1) }
  }
  if (t.length >= 2 && t.startsWith("'") && t.endsWith("'")) {
    return t.slice(1, -1).replace(/\\'/g, "'").replace(/\\\\/g, '\\')
  }
  return undefined
}

function parsePatchField(key: string, raw: string, start: number): ParsedPatchField {
  const text = unquote(raw)
  let decodedJson: Record<string, unknown> | unknown[] | undefined
  if (text && (text.trim().startsWith('{') || text.trim().startsWith('['))) {
    try {
      const parsed = JSON.parse(text)
      if (parsed && typeof parsed === 'object') decodedJson = parsed as Record<string, unknown> | unknown[]
    } catch { /* Keep as plain text. */ }
  }
  return { key, raw, start, decodedText: text, decodedJson }
}

function classifyEntity(patches: ParsedPatch[]): EntityCategory {
  const comps = patches.map(p => p.component)
  if (comps.some(c => c === 'Place' || c === 'Scene' || c.endsWith('::Scene'))) return 'place'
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

export function parseActionVisual(source: string): ParsedActionVisual | null {
  const headMatch = source.slice(skipWsAndComments(source, 0)).match(/^action\s+([\p{L}_][\p{L}\p{N}_]*)\s*\(([^)]*)\)\s+requires\s+(\w+)\s*\{/u)
  const body = blockStatements(source)
  if (!headMatch || !body) return null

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

  for (const { text, start, lineIndex } of body.statements) {
    if (text.startsWith('//')) continue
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
    const entity = parseEntity(text)
    if (entity) {
      const { bind, idExpr } = entity
      const id = idExpr ? unquote(idExpr) ?? idExpr : bind
      if (entity.kind === 'create_node') {
        entityMap.set(bind, { bind, id, name: id, category: 'other', patches: [] })
        entityOrder.push(bind)
      } else {
        const { from, to } = entity
        edgeMap.set(bind, { bind, id, from, to, fromName: from, toName: to, patches: [] })
        edgeOrder.push(bind)
      }
    }
    const records = componentRecords(text, entity)
    for (const { target, component, fields: entries } of records) {
      const fields = entries.map(f => parsePatchField(f.key, f.value, start + f.start))
      const patch: ParsedPatch = { component, fields, lineIndex }
      if (entityMap.has(target)) {
        entityMap.get(target)!.patches.push(patch)
      } else if (edgeMap.has(target)) {
        const edge = edgeMap.get(target)!
        edge.patches.push(patch)
        const openField = fields.find(f => f.key === 'open')
        if (/(?:^|::)Passage$/.test(component) && openField) {
          edge.open = /^(true|false)$/.test(openField.raw) ? openField.raw === 'true' : undefined
        }
      } else {
        rawStandalone.push({ target, component, fields })
      }
    }
    if (entity || records.length) continue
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
  const body = blockStatements(source)
  if (!body) return source
  const guide = body.statements.find(s => /^guide\s*\{/.test(s.text))
  if (!guide) return source.slice(0, body.open + 1) + `\n    guide { label: ${escaped} }` + source.slice(body.open + 1)
  const label = /\blabel\s*:\s*"(?:\\.|[^"\\])*"/
  const updated = label.test(guide.text)
    ? guide.text.replace(label, () => `label: ${escaped}`)
    : guide.text.replace(/guide\s*\{/, () => `guide { label: ${escaped} `)
  return source.slice(0, guide.start) + updated + source.slice(guide.start + guide.text.length)
}

/** Update only the selected literal, including when a later patch uses the same key. */
export function updateActionPatchStringField(
  source: string,
  bind: string,
  component: string,
  fieldKey: string,
  newValue: string,
  start?: number,
): string {
  for (const stmt of blockStatements(source)?.statements ?? []) {
    for (const record of componentRecords(stmt.text)) {
      if (record.target !== bind || record.component !== component) continue
      const field = record.fields.find(f => f.key === fieldKey)
      if (!field || unquote(field.value) === undefined) continue
      const pos = stmt.start + field.start
      if (start === undefined || start === pos) {
        return source.slice(0, pos) + JSON.stringify(newValue) + source.slice(pos + field.value.length)
      }
    }
  }
  return source
}

/** Toggle `open: true/false` on an edge patch. */
export function updateActionEdgeOpen(source: string, bind: string, open: boolean): string {
  const edge = parseActionVisual(source)?.edges.find(e => e.bind === bind)
  if (edge?.open === undefined) return source
  const field = edge.patches.filter(p => /(?:^|::)Passage$/.test(p.component))
    .flatMap(p => p.fields).filter(f => f.key === 'open').at(-1)!
  return source.slice(0, field.start) + String(open) + source.slice(field.start + field.raw.length)
}
