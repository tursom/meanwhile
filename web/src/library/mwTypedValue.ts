// Helpers for strongly-typed MW values in the visual editor.
// Strings are edited without surrounding quotes and serialized back as valid MW literals.

export type ValueKind = 'str' | 'int' | 'float' | 'bool' | 'node' | 'edge' | 'expr'

export interface TypedVar {
  name: string
  type: string
}

export const TYPE_LABELS: Record<string, string> = {
  str: '文字',
  int: '整数',
  float: '小数',
  bool: '开关',
  node: '对象',
  edge: '连线',
  expr: '表达式',
}

export function typeLabel(type?: string): string {
  if (!type) return '值'
  return TYPE_LABELS[type] ?? type
}

export function normalizeKind(type?: string): ValueKind | undefined {
  if (!type) return undefined
  if (type === 'ref(node)' || type === 'node') return 'node'
  if (type === 'ref(edge)' || type === 'edge') return 'edge'
  if (type === 'str' || type === 'int' || type === 'float' || type === 'bool') return type
  return undefined
}

export function isQuotedString(raw: string): boolean {
  const t = raw.trim()
  return t.length >= 2 && ((t.startsWith('"') && t.endsWith('"')) || (t.startsWith("'") && t.endsWith("'")))
}

export function unquoteValue(raw: string): string {
  const t = raw.trim()
  if (t.length >= 2 && t.startsWith('"') && t.endsWith('"')) {
    try { return String(JSON.parse(t)) } catch { return t.slice(1, -1) }
  }
  if (t.length >= 2 && t.startsWith("'") && t.endsWith("'")) {
    return t.slice(1, -1).replace(/\\'/g, "'").replace(/\\\\/g, '\\')
  }
  return t
}

export function isVarReference(raw: string, varNames: Set<string>): boolean {
  const t = raw.trim()
  if (!t || isQuotedString(t) || t === 'true' || t === 'false' || /^-?\d+(?:\.\d+)?$/.test(t)) return false
  if (varNames.has(t)) return true
  if (t.includes(':') || t.includes('(') || /\s/.test(t)) return true
  const root = t.split('.')[0]
  return varNames.has(root)
}

export function inferValueKind(raw: string, expectedType?: string, knownVars: TypedVar[] = []): ValueKind {
  const varSet = new Set(knownVars.map(v => v.name))
  const t = raw.trim()
  if (isVarReference(t, varSet)) return 'expr'
  const expected = normalizeKind(expectedType)
  if (expected) return expected
  if (t === 'true' || t === 'false') return 'bool'
  if (isQuotedString(t)) return 'str'
  if (/^-?\d+$/.test(t)) return 'int'
  if (/^-?\d+\.\d+$/.test(t)) return 'float'
  return 'str'
}

export function decodeValueForInput(raw: string, kind: ValueKind): string {
  if (kind === 'str') {
    return isQuotedString(raw) ? unquoteValue(raw) : raw
  }
  return raw.trim()
}

export function encodeValueFromInput(input: string, kind: ValueKind): string {
  switch (kind) {
    case 'str':
      return JSON.stringify(input)
    case 'bool':
      return input === 'true' ? 'true' : 'false'
    case 'int': {
      const t = input.trim()
      return t || '0'
    }
    case 'float': {
      const t = input.trim()
      if (!t) return '0.0'
      return t.includes('.') || t.includes('e') || t.includes('E') ? t : `${t}.0`
    }
    case 'node':
    case 'edge':
    case 'expr':
      return input.trim()
  }
}

export function displayRawValue(raw: string): string {
  if (isQuotedString(raw)) {
    const text = unquoteValue(raw)
    return text === '' ? '（空）' : text
  }
  if (raw === 'true') return '是'
  if (raw === 'false') return '否'
  return raw
}
