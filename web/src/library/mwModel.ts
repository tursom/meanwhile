// Structured authoring model for non-programmer visual MW editing.
// Unknown declarations and complex guide/field lines are preserved verbatim
// so opening and saving a complex story pack never drops existing logic.

export const PROTECTED_PREFIXES = ['std.', 'rpg.', 'km.', 'rules.', 'story.'] as const

const PACK_ID_RE = /^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$/
const IDENT_RE = /^[\p{L}_][\p{L}\p{N}_]*$/u

export type BlockKind = 'index' | 'enum' | 'fn' | 'event' | 'action' | 'view' | 'on' | 'node' | 'edge' | 'other'

export interface MwUse {
  id: string
  version: number
}

export interface MwGuideNote {
  when: string
  text: string
}

export interface MwGuide {
  present: boolean
  title: string
  role: string
  rules: string[]
  notes: MwGuideNote[]
  rawRest: string[]
}

export interface MwField {
  name: string
  type: string
  min?: string
  max?: string
  defaultVal?: string
  raw?: string
}

export interface MwComponent {
  name: string
  target: 'node' | 'edge'
  requires?: string
  fields: MwField[]
  comments?: string[]
  raw?: string
}

export interface MwRawBlock {
  id: string
  kind: BlockKind
  name: string
  preview: string
  source: string
}

export interface MwDraft {
  packId: string
  version: number
  uses: MwUse[]
  guide: MwGuide
  components: MwComponent[]
  rawBlocks: MwRawBlock[]
  preambleComments: string[]
}

export const FIELD_TYPE_OPTIONS = [
  { value: 'str', label: '文字' },
  { value: 'int', label: '整数' },
  { value: 'float', label: '小数' },
  { value: 'bool', label: '是/否开关' },
  { value: 'node', label: '引用对象（节点）' },
  { value: 'edge', label: '引用关系（连线）' },
] as const

export const BLOCK_KIND_LABELS: Record<BlockKind, string> = {
  action: '操作',
  event: '事件',
  on: '联动规则',
  view: '视图',
  index: '索引',
  enum: '选项枚举',
  fn: '计算公式',
  node: '节点',
  edge: '连线',
  other: '其他声明',
}

export function isProtectedPackId(id: string): boolean {
  return PROTECTED_PREFIXES.some(prefix => id.startsWith(prefix))
}

export function validateNewPackId(id: string, existingIds: Set<string> = new Set()): string | null {
  const trimmed = id.trim()
  if (!trimmed) return '请填写新资源包编号'
  if (!PACK_ID_RE.test(trimmed)) return '编号只支持英文字母、数字、下划线，并用点号分组，例如 my.story_demo'
  if (isProtectedPackId(trimmed)) return 'std.、rpg.、km.、rules.、story. 为内置保留前缀，请改用 my. 开头'
  if (existingIds.has(trimmed)) return '已存在同名资源包，请换一个编号'
  return null
}

export function suggestForkId(sourceId: string, existingIds: Set<string> = new Set()): string {
  const short = sourceId.includes('.') ? sourceId.slice(sourceId.lastIndexOf('.') + 1) : sourceId
  const base = sourceId.startsWith('my.') ? `${sourceId}_copy` : `my.${short}`
  if (!existingIds.has(base) && !isProtectedPackId(base)) return base
  let n = 2
  while (existingIds.has(`${base}_${n}`)) n += 1
  return `${base}_${n}`
}

export function emptyGuide(): MwGuide {
  return { present: false, title: '', role: '', rules: [], notes: [], rawRest: [] }
}

export function createBlankDraft(packId: string, title = '我的新故事'): MwDraft {
  return {
    packId,
    version: 1,
    uses: [],
    guide: {
      present: true,
      title,
      role: '带领玩家探索这个世界，先描述眼前细节，再等待玩家回应。',
      rules: ['尊重玩家的选择，不替玩家做决定。'],
      notes: [],
      rawRest: [],
    },
    components: [
      {
        name: 'Character',
        target: 'node',
        fields: [
          { name: 'name', type: 'str', defaultVal: '""' },
          { name: 'bio', type: 'str', defaultVal: '""' },
        ],
      },
    ],
    rawBlocks: [],
    preambleComments: [],
  }
}

function unquoteString(raw: string): string {
  const trimmed = raw.trim()
  if (trimmed.length >= 2 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
    try { return JSON.parse(trimmed) as string } catch { return trimmed.slice(1, -1) }
  }
  if (trimmed.length >= 2 && trimmed.startsWith("'") && trimmed.endsWith("'")) {
    return trimmed.slice(1, -1).replace(/\\'/g, "'").replace(/\\\\/g, '\\')
  }
  return trimmed
}

function quoteString(value: string): string {
  return JSON.stringify(value)
}

/** Find matching closing brace/bracket starting at openIndex, ignoring strings and // comments. */
export function findMatching(source: string, openIndex: number, openChar: string, closeChar: string): number {
  let depth = 0
  let i = openIndex
  while (i < source.length) {
    const ch = source[i]
    if (ch === '/' && source[i + 1] === '/') {
      while (i < source.length && source[i] !== '\n') i += 1
      continue
    }
    if (ch === '"' || ch === "'") {
      i = skipString(source, i)
      continue
    }
    if (ch === openChar) depth += 1
    else if (ch === closeChar) {
      depth -= 1
      if (depth === 0) return i
    }
    i += 1
  }
  return -1
}

export function skipString(source: string, start: number): number {
  const quote = source[start]
  let i = start + 1
  while (i < source.length) {
    if (source[i] === '\\') { i += 2; continue }
    if (source[i] === quote) return i + 1
    i += 1
  }
  return source.length
}

/** Split a string by separator at top-level depth (not inside quotes, comments, parens, brackets, braces). */
export function splitTopLevel(source: string, separator: string): string[] {
  const parts: string[] = []
  let start = 0
  let p = 0, b = 0, c = 0
  let i = 0
  while (i < source.length) {
    const ch = source[i]
    if (ch === '/' && source[i + 1] === '/') {
      while (i < source.length && source[i] !== '\n') i += 1
      continue
    }
    if (ch === '"' || ch === "'") {
      i = skipString(source, i)
      continue
    }
    if (ch === '(') p += 1
    else if (ch === ')') p = Math.max(0, p - 1)
    else if (ch === '[') b += 1
    else if (ch === ']') b = Math.max(0, b - 1)
    else if (ch === '{') c += 1
    else if (ch === '}') c = Math.max(0, c - 1)
    else if (ch === separator && p === 0 && b === 0 && c === 0) {
      parts.push(source.slice(start, i))
      start = i + 1
    }
    i += 1
  }
  parts.push(source.slice(start))
  return parts
}

export function skipWsAndComments(source: string, pos: number): number {
  let i = pos
  while (i < source.length) {
    if (/\s/.test(source[i])) { i += 1; continue }
    if (source[i] === '/' && source[i + 1] === '/') {
      while (i < source.length && source[i] !== '\n') i += 1
      continue
    }
    break
  }
  return i
}

function extractLeadingComments(segment: string): { comments: string[]; body: string } {
  const lines = segment.split(/\r?\n/)
  const comments: string[] = []
  let idx = 0
  while (idx < lines.length) {
    const t = lines[idx].trim()
    if (!t) { idx += 1; continue }
    if (t.startsWith('//')) { comments.push(t); idx += 1; continue }
    break
  }
  return { comments, body: lines.slice(idx).join('\n').trim() }
}

export function readTopLevelStatementEnd(source: string, start: number): number {
  const entity = /^(?:node|edge)\s/.test(source.slice(start))
  let i = start
  while (i < source.length) {
    const ch = source[i]
    if (ch === '/' && source[i + 1] === '/') {
      while (i < source.length && source[i] !== '\n') i += 1
      if (!entity) return i
      continue
    }
    if (ch === '"' || ch === "'") {
      i = skipString(source, i)
      continue
    }
    if (ch === '{') {
      const close = findMatching(source, i, '{', '}')
      return close === -1 ? source.length : close + 1
    }
    if (ch === '(') {
      const close = findMatching(source, i, '(', ')')
      i = close === -1 ? source.length : close + 1
      continue
    }
    if (ch === '\n' && !entity) return i
    i += 1
  }
  return source.length
}

function parseGuideBody(body: string): MwGuide {
  const guide = emptyGuide()
  guide.present = true
  let i = 0
  while (i < body.length) {
    i = skipWsAndComments(body, i)
    if (i >= body.length) break
    const rest = body.slice(i)
    const titleMatch = rest.match(/^title\s*:\s*/)
    if (titleMatch) {
      const valStart = i + titleMatch[0].length
      if (body[valStart] === '"' || body[valStart] === "'") {
        const valEnd = skipString(body, valStart)
        guide.title = unquoteString(body.slice(valStart, valEnd))
        i = valEnd
        continue
      }
    }
    const roleMatch = rest.match(/^role\s*:\s*/)
    if (roleMatch) {
      const valStart = i + roleMatch[0].length
      if (body[valStart] === '"' || body[valStart] === "'") {
        const valEnd = skipString(body, valStart)
        guide.role = unquoteString(body.slice(valStart, valEnd))
        i = valEnd
        continue
      }
    }
    const rulesMatch = rest.match(/^rules\s*:\s*\[/)
    if (rulesMatch) {
      const openBracket = i + rulesMatch[0].length - 1
      const closeBracket = findMatching(body, openBracket, '[', ']')
      if (closeBracket !== -1) {
        const inner = body.slice(openBracket + 1, closeBracket)
        guide.rules = splitTopLevel(inner, ',')
          .map(item => item.trim())
          .filter(Boolean)
          .map(unquoteString)
        i = closeBracket + 1
        continue
      }
    }
    const noteMatch = rest.match(/^note\s+when\s+/)
    if (noteMatch) {
      const condStart = i + noteMatch[0].length
      // Scan until top-level ':' outside quotes/parens.
      let j = condStart
      let paren = 0
      let colon = -1
      while (j < body.length) {
        const ch = body[j]
        if (ch === '"' || ch === "'") { j = skipString(body, j); continue }
        if (ch === '(') paren += 1
        else if (ch === ')') paren = Math.max(0, paren - 1)
        else if (ch === ':' && paren === 0) {
          if (body[j + 1] === ':') { j += 2; continue }
          colon = j; break
        }
        else if (ch === '\n') break
        j += 1
      }
      if (colon !== -1) {
        const valStart = skipWsAndComments(body, colon + 1)
        if (body[valStart] === '"' || body[valStart] === "'") {
          const valEnd = skipString(body, valStart)
          guide.notes.push({
            when: body.slice(condStart, colon).trim(),
            text: unquoteString(body.slice(valStart, valEnd)),
          })
          i = valEnd
          continue
        }
      }
    }
    // Preserve any other guide entry (focus, entry, lenses, etc.) verbatim.
    const entryEnd = readGuideEntryEnd(body, i)
    const raw = body.slice(i, entryEnd).trim()
    if (raw) guide.rawRest.push(raw)
    i = entryEnd
  }
  return guide
}

function readGuideEntryEnd(source: string, start: number): number {
  let i = start
  let seenToken = false
  while (i < source.length) {
    const ch = source[i]
    if (ch === '/' && source[i + 1] === '/') {
      while (i < source.length && source[i] !== '\n') i += 1
      continue
    }
    if (ch === '"' || ch === "'") { i = skipString(source, i); seenToken = true; continue }
    if (ch === '{') {
      const close = findMatching(source, i, '{', '}')
      return close === -1 ? source.length : close + 1
    }
    if (ch === '[') {
      const close = findMatching(source, i, '[', ']')
      return close === -1 ? source.length : close + 1
    }
    if (ch === '\n' && seenToken) return i
    if (!/\s/.test(ch)) seenToken = true
    i += 1
  }
  return source.length
}

function parseComponentField(entry: string): MwField | null {
  const cleaned = entry
    .split(/\r?\n/)
    .filter(line => !line.trim().startsWith('//'))
    .join(' ')
    .trim()
  if (!cleaned) return null
  const colon = cleaned.indexOf(':')
  if (colon === -1) return { name: cleaned, type: 'str', raw: entry.trim() }
  const name = cleaned.slice(0, colon).trim()
  if (!IDENT_RE.test(name)) return { name, type: 'str', raw: entry.trim() }
  const rest = cleaned.slice(colon + 1).trim()
  const match = rest.match(/^([A-Za-z_][A-Za-z0-9_]*)(.*)$/)
  if (!match) return { name, type: rest, raw: entry.trim() }
  const type = match[1]
  let tail = match[2].trim()
  let min: string | undefined
  let max: string | undefined
  let defaultVal: string | undefined

  while (tail.length > 0) {
    const minMatch = tail.match(/^min\s+(-?\d+(?:\.\d+)?)\b/)
    if (minMatch) { min = minMatch[1]; tail = tail.slice(minMatch[0].length).trim(); continue }
    const maxMatch = tail.match(/^max\s+(-?\d+(?:\.\d+)?)\b/)
    if (maxMatch) { max = maxMatch[1]; tail = tail.slice(maxMatch[0].length).trim(); continue }
    const eqMatch = tail.match(/^=\s*(.+)$/)
    if (eqMatch) { defaultVal = eqMatch[1].trim(); tail = ''; continue }
    // Unrecognized modifier (e.g. enum/constraint syntax): preserve verbatim.
    return { name, type, raw: entry.trim() }
  }
  return { name, type, min, max, defaultVal }
}

function parseComponent(stmt: string, comments: string[]): MwComponent | null {
  const header = stmt.match(/^component\s+([\p{L}_][\p{L}\p{N}_]*)\s+on\s+(node|edge)(?:\s+requires\s+([^\s{]+))?\s*\{/u)
  if (!header) return null
  const openBrace = stmt.indexOf('{')
  const closeBrace = findMatching(stmt, openBrace, '{', '}')
  if (closeBrace === -1) return null
  const body = stmt.slice(openBrace + 1, closeBrace)
  // If component contains nested member declarations (action/fn/on), preserve raw block verbatim.
  if (/\b(?:action|fn|event|on|view)\s+[\p{L}_]/u.test(body)) {
    return {
      name: header[1],
      target: header[2] as 'node' | 'edge',
      requires: header[3],
      fields: [],
      comments: comments.length ? comments : undefined,
      raw: stmt,
    }
  }
  const fields: MwField[] = []
  for (const part of splitTopLevel(body, ',')) {
    const parsed = parseComponentField(part)
    if (parsed) fields.push(parsed)
  }
  return {
    name: header[1],
    target: header[2] as 'node' | 'edge',
    requires: header[3],
    fields,
    comments: comments.length ? comments : undefined,
  }
}

function classifyRawBlock(stmt: string): { kind: BlockKind; name: string } {
  const match = stmt.match(/^(index|enum|fn|event|action|view|on|node|edge)\s+([\p{L}_][\p{L}\p{N}_.:]*)/u)
  if (!match) return { kind: 'other', name: stmt.split(/\s+/)[0] || '声明' }
  return { kind: match[1] as BlockKind, name: match[2] }
}

export function parseMwDraft(source: string): MwDraft {
  const draft: MwDraft = {
    packId: '',
    version: 1,
    uses: [],
    guide: emptyGuide(),
    components: [],
    rawBlocks: [],
    preambleComments: [],
  }
  let pos = 0
  let blockIdx = 0
  while (pos < source.length) {
    const wsEnd = skipWsAndComments(source, pos)
    const leading = source.slice(pos, wsEnd)
    pos = wsEnd
    if (pos >= source.length) break
    const end = readTopLevelStatementEnd(source, pos)
    const stmt = source.slice(pos, end).trim()
    const { comments } = extractLeadingComments(leading)
    pos = end
    if (!stmt) continue

    const packMatch = stmt.match(/^pack\s+([^\s@]+)\s+@(\d+)$/)
    if (packMatch) {
      draft.packId = packMatch[1]
      draft.version = Number(packMatch[2])
      if (comments.length) draft.preambleComments.push(...comments)
      continue
    }
    const useMatch = stmt.match(/^use\s+([^\s@]+)\s+@(\d+)$/)
    if (useMatch) {
      draft.uses.push({ id: useMatch[1], version: Number(useMatch[2]) })
      continue
    }
    if (/^guide\s*\{/.test(stmt)) {
      const open = stmt.indexOf('{')
      const close = findMatching(stmt, open, '{', '}')
      if (close !== -1) {
        draft.guide = parseGuideBody(stmt.slice(open + 1, close))
        continue
      }
    }
    if (/^component\s+/.test(stmt)) {
      const comp = parseComponent(stmt, comments)
      if (comp) {
        draft.components.push(comp)
        continue
      }
    }
    const { kind, name } = classifyRawBlock(stmt)
    const firstLine = stmt.split(/\r?\n/)[0].trim()
    const full = comments.length ? `${comments.join('\n')}\n${stmt}` : stmt
    draft.rawBlocks.push({
      id: `${kind}:${name}:${blockIdx++}`,
      kind,
      name,
      preview: firstLine.length > 90 ? `${firstLine.slice(0, 87)}…` : firstLine,
      source: full,
    })
  }
  return draft
}

function serializeGuide(guide: MwGuide): string | null {
  const hasContent = guide.present || guide.title.trim() || guide.role.trim()
    || guide.rules.some(r => r.trim()) || guide.notes.length > 0 || guide.rawRest.length > 0
  if (!hasContent) return null
  const lines: string[] = ['guide {']
  if (guide.title.trim()) lines.push(`    title: ${quoteString(guide.title.trim())}`)
  if (guide.role.trim()) lines.push(`    role: ${quoteString(guide.role.trim())}`)
  const rules = guide.rules.map(r => r.trim()).filter(Boolean)
  if (rules.length > 0) {
    lines.push('    rules: [')
    for (const rule of rules) lines.push(`        ${quoteString(rule)},`)
    lines.push('    ]')
  }
  for (const extra of guide.rawRest) {
    for (const line of extra.split(/\r?\n/)) lines.push(`    ${line}`)
  }
  for (const note of guide.notes) {
    if (!note.when.trim() || !note.text.trim()) continue
    lines.push(`    note when ${note.when.trim()}: ${quoteString(note.text.trim())}`)
  }
  lines.push('}')
  return lines.join('\n')
}

function serializeField(field: MwField): string {
  if (field.raw) return field.raw
  const parts = [`${field.name}: ${field.type}`]
  if (field.min !== undefined && field.min.trim() !== '') parts.push(`min ${field.min.trim()}`)
  if (field.max !== undefined && field.max.trim() !== '') parts.push(`max ${field.max.trim()}`)
  if (field.defaultVal !== undefined && field.defaultVal.trim() !== '') parts.push(`= ${field.defaultVal.trim()}`)
  return parts.join(' ')
}

function serializeComponent(comp: MwComponent): string {
  const prefix = comp.comments?.length ? `${comp.comments.join('\n')}\n` : ''
  if (comp.raw) return `${prefix}${comp.raw}`
  const req = comp.requires?.trim() ? ` requires ${comp.requires.trim()}` : ''
  if (comp.fields.length === 0) return `${prefix}component ${comp.name} on ${comp.target}${req} {}`
  const lines = [`${prefix}component ${comp.name} on ${comp.target}${req} {`]
  for (const field of comp.fields) {
    if (!field.name.trim()) continue
    lines.push(`    ${serializeField(field)},`)
  }
  lines.push('}')
  return lines.join('\n')
}

export function serializeMwDraft(draft: MwDraft): string {
  const sections: string[] = []
  const header: string[] = []
  if (draft.preambleComments.length) header.push(...draft.preambleComments)
  header.push(`pack ${draft.packId.trim()} @${draft.version}`)
  for (const use of draft.uses) {
    header.push(`use ${use.id} @${use.version}`)
  }
  sections.push(header.join('\n'))

  const guideText = serializeGuide(draft.guide)
  if (guideText) sections.push(guideText)

  for (const comp of draft.components) {
    sections.push(serializeComponent(comp))
  }
  for (const block of draft.rawBlocks) {
    sections.push(block.source)
  }
  return sections.join('\n\n') + '\n'
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Drop guide alias shortcuts when forking so the copy never collides with the original pack in the library. */
function stripGuideAliases(source: string): string {
  let result = ''
  let i = 0
  while (i < source.length) {
    if (source[i] === '/' && source[i + 1] === '/') {
      const nl = source.indexOf('\n', i)
      const end = nl === -1 ? source.length : nl + 1
      result += source.slice(i, end)
      i = end
      continue
    }
    if (source[i] === '"' || source[i] === "'") {
      const end = skipString(source, i)
      result += source.slice(i, end)
      i = end
      continue
    }
    const match = source.slice(i).match(/^guide\s*\{/)
    if (match && (i === 0 || !/[\p{L}\p{N}_]/u.test(source[i - 1]))) {
      const open = i + match[0].length - 1
      const close = findMatching(source, open, '{', '}')
      if (close !== -1) {
        const inner = source.slice(open + 1, close)
          .replace(/\balias\s*:\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')\s*,?\s*/g, '')
        result += source.slice(i, open + 1) + inner + '}'
        i = close + 1
        continue
      }
    }
    result += source[i]
    i += 1
  }
  return result
}

export function forkDraft(draft: MwDraft, newPackId: string, newTitle?: string): MwDraft {
  const oldId = draft.packId.trim()
  const selfRefRe = oldId ? new RegExp(`${escapeRegExp(oldId)}::`, 'g') : null
  const rewrite = (text: string) => (selfRefRe ? text.replace(selfRefRe, `${newPackId}::`) : text)
  return {
    packId: newPackId.trim(),
    version: 1,
    uses: draft.uses.map(u => ({ ...u })),
    guide: {
      present: draft.guide.present || Boolean(newTitle?.trim()),
      title: newTitle !== undefined ? newTitle : draft.guide.title,
      role: draft.guide.role,
      rules: [...draft.guide.rules],
      notes: draft.guide.notes.map(n => ({ when: rewrite(n.when), text: n.text })),
      rawRest: draft.guide.rawRest.map(rewrite),
    },
    components: draft.components.map(comp => ({
      ...comp,
      requires: comp.requires ? rewrite(comp.requires) : undefined,
      fields: comp.fields.map(f => ({ ...f, raw: f.raw ? rewrite(f.raw) : undefined })),
      comments: comp.comments ? [...comp.comments] : undefined,
      raw: comp.raw ? rewrite(comp.raw) : undefined,
    })),
    rawBlocks: draft.rawBlocks.map(b => ({ ...b, source: stripGuideAliases(rewrite(b.source)) })),
    preambleComments: [...draft.preambleComments],
  }
}

export function formatFieldSummary(field: MwField): string {
  const typeLabel = FIELD_TYPE_OPTIONS.find(o => o.value === field.type)?.label ?? field.type
  const bits = [typeLabel]
  if (field.min !== undefined && field.min !== '') bits.push(`≥ ${field.min}`)
  if (field.max !== undefined && field.max !== '') bits.push(`≤ ${field.max}`)
  if (field.defaultVal !== undefined && field.defaultVal !== '') bits.push(`默认 ${field.defaultVal}`)
  return bits.join(' · ')
}
