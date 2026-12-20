import type { components } from '../gen/api'
import { isObject, isValue, parseJSON, unwrapOptional, type Enums, type Value } from './workbenchValues.ts'

type S = components['schemas']
type Summary = S['CompiledSummary']
type ComponentInfo = S['ComponentInfo']
type EntityRef = S['WorldGraphNode']['id']
export type GraphEditOp = S['GraphEditRequest']['ops'][number]

export interface FieldDescriptor {
  name: string
  type: string
  inner: string
  optional: boolean
  min?: number
  max?: number
  defaultValue?: unknown
  hasDefault: boolean
  enumValues?: string[]
  isList: boolean
}

export interface ComponentOption {
  name: string
  label?: string
  target: 'node' | 'edge' | 'any'
  ephemeral: boolean
  role: 'primary' | 'auxiliary'
  requires: number[]
  info: ComponentInfo
}

export function componentTarget(info: ComponentInfo): 'node' | 'edge' | 'any' {
  const t = info.schema.target
  return t === 'node' || t === 'edge' || t === 'any' ? t : 'any'
}

export function componentSupports(info: ComponentInfo, kind: 'node' | 'edge'): boolean {
  const t = componentTarget(info)
  return t === 'any' || t === kind
}

export function componentLabel(schema: Summary, name: string): string | undefined {
  const labels = schema.guide?.labels?.components
  if (labels && Object.hasOwn(labels, name)) return labels[name]
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot + 1) : undefined
}

export function compatibleComponents(
  schema: Summary,
  kind: 'node' | 'edge',
  existing: Iterable<string> = [],
): ComponentOption[] {
  const used = new Set(existing)
  return Object.entries(schema.schemas)
    .filter(([name, info]) => !used.has(name) && !info.schema.ephemeral && componentSupports(info, kind))
    .map(([name, info]) => ({
      name,
      label: componentLabel(schema, name),
      target: componentTarget(info),
      ephemeral: !!info.schema.ephemeral,
      role: (info.schema.role === 'primary' ? 'primary' : 'auxiliary') as 'primary' | 'auxiliary',
      requires: Array.isArray(info.schema.requires)
        ? info.schema.requires.filter((x): x is number => Number.isInteger(x))
        : [],
      info,
    }))
    .sort((a, b) => a.name.localeCompare(b.name))
}

export function componentFields(info: ComponentInfo, enums: Enums = {}): FieldDescriptor[] {
  const raw = info.schema.fields
  if (!isObject(raw)) return []
  return Object.entries(raw).map(([name, entry]) => {
    const spec = isObject(entry) ? entry : { type: entry }
    const type = typeof spec.type === 'string' ? spec.type : 'str'
    const inner = unwrapOptional(type)
    const enumValues = Object.hasOwn(enums, inner) ? enums[inner]!.values : undefined
    return {
      name,
      type,
      inner,
      optional: inner !== type,
      min: typeof spec.min === 'number' ? spec.min : undefined,
      max: typeof spec.max === 'number' ? spec.max : undefined,
      defaultValue: Object.hasOwn(spec, 'default') ? spec.default : undefined,
      hasDefault: Object.hasOwn(spec, 'default'),
      enumValues,
      isList: inner.startsWith('list('),
    }
  })
}

export function typeLabel(type: string, enums: Enums = {}): string {
  const inner = unwrapOptional(type)
  const prefix = inner !== type ? '可选·' : ''
  if (Object.hasOwn(enums, inner)) return `${prefix}枚举`
  if (inner.startsWith('list(')) return `${prefix}列表`
  switch (inner) {
    case 'str': return `${prefix}文字`
    case 'int': return `${prefix}整数`
    case 'float': return `${prefix}小数`
    case 'bool': return `${prefix}开关`
    case 'ref(node)': return `${prefix}节点`
    case 'ref(edge)': return `${prefix}连线`
    case 'ref':
    case 'ref(any)': return `${prefix}引用`
    case 'decimal': return `${prefix}十进制`
    case 'rational': return `${prefix}分数`
    default: return `${prefix}${inner}`
  }
}

export function typeTone(type: string, enums: Enums = {}): string {
  const inner = unwrapOptional(type)
  if (Object.hasOwn(enums, inner)) return 'enum'
  if (inner.startsWith('list(')) return 'list'
  if (inner.startsWith('ref')) return 'ref'
  switch (inner) {
    case 'str': return 'str'
    case 'int':
    case 'float':
    case 'decimal':
    case 'rational': return 'num'
    case 'bool': return 'bool'
    default: return 'other'
  }
}

function limbs(n: bigint): [number, number[]] {
  const digits: number[] = []
  for (let rest = n < 0n ? -n : n; rest; rest >>= 32n) digits.push(Number(rest & 0xffffffffn))
  return [n === 0n ? 0 : n < 0n ? -1 : 1, digits]
}

function formatLimbs(value: unknown): string {
  if (!Array.isArray(value) || value.length !== 2) return '0'
  const [sign, digits] = value
  if (!Array.isArray(digits) || digits.length === 0) return '0'
  let n = 0n
  for (let i = digits.length - 1; i >= 0; i--) {
    n = (n << 32n) | BigInt(digits[i] as number)
  }
  if (sign === -1) n = -n
  return n.toString()
}

export function formatValueForInput(value: Value | undefined, scope: string, type: string): string {
  if (!value || value.t === 'null') return ''
  switch (value.t) {
    case 'str': return typeof value.v === 'string' ? value.v : String(value.v ?? '')
    case 'int':
    case 'float': return String(value.v)
    case 'bool': return value.v ? 'true' : 'false'
    case 'ref': {
      if (isObject(value.v) && value.v.origin === 'persistent' && isObject(value.v.id)) {
        const inner = unwrapOptional(type)
        const id = String(value.v.id.id)
        const kind = value.v.id.kind
        const scopePart = value.v.scope === scope ? '' : `${value.v.scope}:`
        return kind === 'edge' && inner !== 'ref(edge)' ? `${scopePart}edge:${id}` : `${scopePart}${id}`
      }
      return JSON.stringify(value.v)
    }
    case 'list': return JSON.stringify(Array.isArray(value.v) ? (value.v as Value[]).map(unwrapDisplayItem) : [], null, 0)
    case 'map': return JSON.stringify(value.v, null, 2)
    case 'decimal': {
      const d = value.v as { coeff: unknown; scale: number }
      const raw = formatLimbs(d.coeff)
      if (d.scale >= 0) return raw + '0'.repeat(d.scale)
      const neg = raw.startsWith('-')
      const digits = neg ? raw.slice(1) : raw
      const pad = Math.max(0, -d.scale - digits.length + 1)
      const full = '0'.repeat(pad) + digits
      const split = full.length + d.scale
      return `${neg ? '-' : ''}${full.slice(0, split)}.${full.slice(split)}`
    }
    case 'rational': {
      const [num, den] = value.v as [unknown, unknown]
      return `${formatLimbs(num)}/${formatLimbs(den)}`
    }
    default: return ''
  }
}

function unwrapDisplayItem(value: Value): unknown {
  if (value.t === 'null') return null
  if (value.t === 'str' || value.t === 'int' || value.t === 'float' || value.t === 'bool') return value.v
  if (value.t === 'list' && Array.isArray(value.v)) return (value.v as Value[]).map(unwrapDisplayItem)
  return value
}

export function coerceFieldValue(
  type: string,
  input: string | boolean | null | Value,
  scope: string,
  enums: Enums = {},
): Value {
  const inner = unwrapOptional(type)
  if (inner !== type) {
    if (input === null || (isValue(input) && input.t === 'null')) return { t: 'null' }
    return coerceFieldValue(inner, input, scope, enums)
  }
  if (isValue(input)) {
    if (inner === 'str' && input.t === 'str') return input
    if (inner === 'int' && input.t === 'int') return input
    if (inner === 'float' && input.t === 'float') return input
    if (inner === 'bool' && input.t === 'bool') return input
    if (inner.startsWith('ref') && input.t === 'ref') return input
    if (inner.startsWith('list(') && input.t === 'list') return input
    if (Object.hasOwn(enums, inner) && input.t === 'str') return input
    return input
  }
  if (inner === 'str') return { t: 'str', v: String(input ?? '') }
  if (inner === 'bool') {
    if (input === true || input === 'true') return { t: 'bool', v: true }
    if (input === false || input === 'false') return { t: 'bool', v: false }
    throw new Error('请选择是或否')
  }
  if (inner === 'int') {
    const text = String(input ?? '').trim()
    if (!/^[+-]?\d+$/.test(text)) throw new Error('请输入整数')
    const n = Number(text)
    if (!Number.isSafeInteger(n)) throw new Error('整数超出安全范围')
    return { t: 'int', v: n }
  }
  if (inner === 'float') {
    const text = String(input ?? '').trim()
    if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(text)) throw new Error('请输入小数或整数')
    const n = Number(text)
    if (!Number.isFinite(n)) throw new Error('小数必须为有限数值')
    return { t: 'float', v: n === 0 ? 0 : n }
  }
  if (Object.hasOwn(enums, inner)) {
    const text = String(input ?? '')
    if (!enums[inner]!.values.includes(text)) throw new Error(`请选择有效的枚举值（${enums[inner]!.values.join(' / ')}）`)
    return { t: 'str', v: text }
  }
  if (inner === 'decimal') {
    const text = String(input ?? '').trim()
    const parts = /^([+-]?\d+)(?:\.(\d+))?$/.exec(text)
    if (!parts) throw new Error('请输入十进制数，如 -0.25')
    const fraction = parts[2] ?? ''
    return { t: 'decimal', v: { coeff: limbs(BigInt(parts[1]! + fraction)), scale: -fraction.length || 0 } }
  }
  if (inner === 'rational') {
    const text = String(input ?? '').trim()
    const parts = /^([+-]?\d+)(?:\s*\/\s*(\d+))?$/.exec(text)
    if (!parts || BigInt(parts[2] ?? '1') === 0n) throw new Error('请输入分数，如 2/3')
    return { t: 'rational', v: [limbs(BigInt(parts[1]!)), limbs(BigInt(parts[2] ?? '1'))] }
  }
  if (inner.startsWith('ref')) {
    const text = String(input ?? '').trim()
    if (!text) throw new Error('请填写实体 ID')
    const fixed = inner === 'ref(node)' ? 'node' : inner === 'ref(edge)' ? 'edge' : undefined
    let targetScope = scope
    let rest = text
    let kind: 'node' | 'edge' = fixed ?? 'node'
    if (rest.includes(':')) {
      const idx = rest.indexOf(':')
      const prefix = rest.slice(0, idx)
      const tail = rest.slice(idx + 1)
      if (prefix === 'edge' && !fixed) {
        kind = 'edge'
        rest = tail
      } else if (prefix === 'node' && !fixed) {
        kind = 'node'
        rest = tail
      } else {
        targetScope = prefix
        if (tail.startsWith('edge:') && !fixed) {
          kind = 'edge'
          rest = tail.slice(5)
        } else if (tail.startsWith('node:') && !fixed) {
          kind = 'node'
          rest = tail.slice(5)
        } else {
          rest = tail
        }
      }
    }
    if (!rest.trim() || !targetScope.trim()) throw new Error('请填写有效的实体 ID')
    return {
      t: 'ref',
      v: { origin: 'persistent', scope: targetScope.trim(), id: { kind, id: rest.trim() } },
    }
  }
  if (inner.startsWith('list(')) {
    const elemType = inner.slice(5, -1)
    const parsed = parseJSON(String(input ?? '').trim() || '[]')
    if (!Array.isArray(parsed)) throw new Error('请输入 JSON 数组，例如 ["a", "b"]')
    return { t: 'list', v: parsed.map(item => coerceFieldValue(elemType, isValue(item) ? item : (typeof item === 'boolean' || item === null ? item : String(item)), scope, enums)) }
  }
  throw new Error(`暂不支持直接编辑类型 ${inner}`)
}

export function defaultFieldValue(field: FieldDescriptor, scope: string, enums: Enums = {}): Value | null {
  if (field.hasDefault) {
    if (field.defaultValue === null) return { t: 'null' }
    if (isValue(field.defaultValue)) return field.defaultValue
    try {
      const raw = field.isList && Array.isArray(field.defaultValue)
        ? JSON.stringify(field.defaultValue)
        : (typeof field.defaultValue === 'boolean' || field.defaultValue === null ? field.defaultValue : String(field.defaultValue))
      return coerceFieldValue(field.type, raw, scope, enums)
    } catch {
      return null
    }
  }
  if (field.optional) return { t: 'null' }
  if (field.enumValues?.length) return { t: 'str', v: field.enumValues[0]! }
  switch (field.inner) {
    case 'str': return { t: 'str', v: '' }
    case 'int': return { t: 'int', v: field.min ?? 0 }
    case 'float': return { t: 'float', v: field.min ?? 0 }
    case 'bool': return { t: 'bool', v: false }
    case 'decimal': return { t: 'decimal', v: { coeff: [0, []], scale: 0 } }
    case 'rational': return { t: 'rational', v: [[0, []], [1, [1]]] }
    default:
      if (field.isList) return { t: 'list', v: [] }
      return null
  }
}

export function defaultComponentValues(info: ComponentInfo, scope: string, enums: Enums = {}): Record<string, Value> {
  const out: Record<string, Value> = {}
  for (const field of componentFields(info, enums)) {
    const val = defaultFieldValue(field, scope, enums)
    if (val !== null) out[field.name] = val
  }
  return out
}

export function buildComponentEditOps(
  target: EntityRef,
  originalProps: Record<string, Record<string, Value>>,
  draftProps: Record<string, Record<string, Value>>,
  schema: Summary,
): GraphEditOp[] {
  const ops: GraphEditOp[] = []
  const origKeys = new Set(Object.keys(originalProps))
  const draftKeys = new Set(Object.keys(draftProps))

  for (const comp of origKeys) {
    const info = schema.schemas[comp]
    if (info?.schema.ephemeral) continue
    if (!draftKeys.has(comp)) {
      ops.push({ op: 'remove_component', target, comp })
    }
  }

  for (const comp of draftKeys) {
    const info = schema.schemas[comp]
    if (info?.schema.ephemeral) continue
    const nextFields = draftProps[comp] ?? {}
    if (!origKeys.has(comp)) {
      ops.push({ op: 'set_component', target, comp, fields: nextFields })
      continue
    }
    const prevFields = originalProps[comp] ?? {}
    const changed: Record<string, Value> = {}
    for (const [k, v] of Object.entries(nextFields)) {
      if (JSON.stringify(prevFields[k]) !== JSON.stringify(v)) {
        changed[k] = v
      }
    }
    if (Object.keys(changed).length > 0) {
      ops.push({ op: 'set_component', target, comp, fields: changed })
    }
  }

  return ops
}

export function parseJsonStringObject(value: Value | undefined): Record<string, unknown> | null {
  if (!value || value.t !== 'str' || typeof value.v !== 'string') return null
  const trimmed = value.v.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return null
  try {
    const parsed = JSON.parse(trimmed)
    return isObject(parsed) ? parsed : null
  } catch {
    return null
  }
}

export function componentWithRequires(schema: Summary, compName: string, existing: Iterable<string>): string[] {
  const used = new Set(existing)
  const byId = new Map<number, string>()
  for (const [name, info] of Object.entries(schema.schemas)) {
    byId.set(info.id, name)
  }
  const ordered: string[] = []
  const visiting = new Set<string>()
  const visit = (name: string) => {
    if (used.has(name) || ordered.includes(name) || visiting.has(name)) return
    const info = schema.schemas[name]
    if (!info || info.schema.ephemeral) return
    visiting.add(name)
    const reqs = Array.isArray(info.schema.requires) ? info.schema.requires : []
    for (const id of reqs) {
      if (typeof id === 'number') {
        const dep = byId.get(id)
        if (dep) visit(dep)
      }
    }
    visiting.delete(name)
    ordered.push(name)
  }
  visit(compName)
  return ordered
}

export function newGraphRequestId(prefix = 'wg'): string {
  const rand = Math.random().toString(36).slice(2, 10)
  return `${prefix}-${Date.now().toString(36)}-${rand}`
}
