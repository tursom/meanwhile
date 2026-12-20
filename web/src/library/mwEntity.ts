// Shared by the step editor, entity cards and spatial map. Offsets refer to the
// original source so a visual edit need not rewrite other initializers.
import { findMatching, readTopLevelStatementEnd, skipString, skipWsAndComments, splitTopLevel } from './mwModel.ts'

export type EntityDeclaration = {
  bind: string
  /** Empty means the implicit string ID follows the binding. */
  idExpr: string
  body: string
} & ({ kind: 'create_node' } | { kind: 'create_edge'; from: string; to: string })

export function blockStatements(source: string) {
  const open = expressionEnd(source, skipWsAndComments(source, 0))
  const close = findMatching(source, open, '{', '}')
  if (close < 0) return null
  const statements: Array<{ text: string; start: number; lineIndex: number }> = []
  let lineIndex = 0
  let pos = open + 1
  while (pos < close) {
    let start = pos
    while (start < close && /\s/.test(source[start])) start++
    if (start >= close) break
    const end = Math.min(close, readTopLevelStatementEnd(source, start))
    lineIndex += source.slice(pos, start).split('\n').length - 1
    const text = source.slice(start, end).trimEnd()
    statements.push({ text, start, lineIndex })
    lineIndex += text.split('\n').length - 1
    pos = end
  }
  return { open, close, statements }
}

// Delimiters inside calls, strings and field accesses are part of the expression.
function expressionEnd(text: string, start: number, keyword?: string): number {
  for (let i = start; i < text.length; i++) {
    const ch = text[i]
    if (ch === '{') return i
    if (keyword && i > start && /\s/.test(text[i - 1]) && text.startsWith(keyword, i) && /\s/.test(text[i + keyword.length])) return i
    if (ch === '"' || ch === "'") i = skipString(text, i) - 1
    else if (ch === '(' || ch === '[') {
      i = findMatching(text, i, ch, ch === '(' ? ')' : ']')
      if (i < 0) return text.length
    } else if (text.startsWith('//', i)) return text.length // Keep commented headers raw.
  }
  return text.length
}

export function parseEntity(text: string): EntityDeclaration | null {
  const head = text.match(/^(node|edge)\s+([\p{L}_][\p{L}\p{N}_]*)\s*/u)
  if (!head || !text.endsWith('}')) return null
  const [, kind, bind] = head
  let pos = head[0].length
  let from = '', to = '', idExpr = ''
  if (kind === 'edge') {
    if (!text.startsWith('from', pos)) return null
    pos += 4
    while (/\s/.test(text[pos])) pos++
    const sep = expressionEnd(text, pos, 'to')
    if (!text.startsWith('to', sep)) return null
    from = text.slice(pos, sep).trim()
    pos = sep + 2
    while (/\s/.test(text[pos])) pos++
    const end = expressionEnd(text, pos, 'id')
    to = text.slice(pos, end).trim()
    if (!from || !to) return null
    pos = end
  }
  if (text.startsWith('id', pos)) {
    const end = expressionEnd(text, pos + 2)
    idExpr = text.slice(pos + 2, end).trim()
    if (!idExpr) return null
    pos = end
  }
  if (text[pos] !== '{') return null
  const body = text.slice(pos)
  if (kind === 'edge' && skipWsAndComments(body, 1) >= body.length - 1) return null
  return kind === 'node' ? { kind: 'create_node', bind, idExpr, body } : { kind: 'create_edge', bind, from, to, idExpr, body }
}

export function serializeEntity(entity: EntityDeclaration): string {
  const head = entity.kind === 'create_node'
    ? `node ${entity.bind || 'obj'}`
    : `edge ${entity.bind || 'link'} from ${entity.from || 'a'} to ${entity.to || 'b'}`
  return `${head}${entity.idExpr ? ` id ${entity.idExpr}` : ''} ${entity.body}`
}

function recordFields(body: string, offset: number) {
  const fields: Array<{ key: string; value: string; start: number; shorthand: boolean }> = []
  let pos = 0
  for (const part of splitTopLevel(body, ',')) {
    const first = skipWsAndComments(part, 0)
    const key = part.slice(first).match(/^[\p{L}_][\p{L}\p{N}_]*/u)?.[0]
    if (key) {
      const colon = skipWsAndComments(part, first + key.length)
      const shorthand = part[colon] !== ':'
      const start = shorthand ? first : skipWsAndComments(part, colon + 1)
      let end = part.length
      // Leave trailing comments outside the replacement span.
      for (let i = start; i < end; i++) {
        if (part[i] === '"' || part[i] === "'") i = skipString(part, i) - 1
        else if (part.startsWith('//', i)) {
          const next = skipWsAndComments(part, i)
          if (next === part.length) end = i
          i = next - 1
        }
      }
      fields.push({ key, value: part.slice(start, end).trimEnd(), start: offset + pos + start, shorthand })
    }
    pos += part.length + 1
  }
  return fields
}

/** Read inline components or a standalone patch. Field offsets are relative to text. */
export function componentRecords(text: string, entity = parseEntity(text)) {
  const patch = text.match(/^patch\s+([\p{L}_][\p{L}\p{N}_.]*):/u)
  if (!entity && !patch) return []
  const target = entity?.bind ?? patch![1]
  const records = []
  let pos = entity ? text.length - entity.body.length + 1 : patch![0].length
  while ((pos = skipWsAndComments(text, pos)) < text.length - 1) {
    const match = text.slice(pos).match(/^([\p{L}\p{N}_.:]+)\s*\{/u)
    if (!match) break
    const open = pos + match[0].length - 1
    const close = findMatching(text, open, '{', '}')
    if (close < 0) break
    const fields = recordFields(text.slice(open + 1, close), open + 1)
    records.push({ target, component: match[1], fields, start: pos })
    pos = close + 1
  }
  return records
}
