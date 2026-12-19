import type { components } from '../gen/api'

export type Value = components['schemas']['Value']
export type Args = Record<string, Value>
export type Params = Record<string, string>
export type Enums = NonNullable<components['schemas']['CompiledSummary']['enums']>

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function parseJSON(text: string): unknown {
  try {
    return JSON.parse(text)
  } catch {
    throw new Error('JSON 格式有误，请检查引号、逗号和括号。')
  }
}

export function unwrapOptional(type: string) {
  return type.startsWith('optional(') ? type.slice(9, -1) : type
}

// The wire representation of BigInt is a sign and little-endian u32 limbs.
function limbs(n: bigint): [number, number[]] {
  const digits: number[] = []
  for (let rest = n < 0n ? -n : n; rest; rest >>= 32n) digits.push(Number(rest & 0xffffffffn))
  return [n === 0n ? 0 : n < 0n ? -1 : 1, digits]
}

function numeric(type: 'decimal' | 'rational', text: string): Value {
  if (type === 'decimal') {
    const parts = /^([+-]?\d+)(?:\.(\d+))?$/.exec(text)
    if (!parts) throw new Error('请输入十进制数，例如 -0.25')
    const fraction = parts[2] ?? ''
    return { t: type, v: { coeff: limbs(BigInt(parts[1] + fraction)), scale: -fraction.length || 0 } }
  }
  const parts = /^([+-]?\d+)(?:\s*\/\s*(\d+))?$/.exec(text)
  if (!parts || BigInt(parts[2] ?? '1') === 0n) throw new Error('请输入分数，例如 2/3，分母须为正整数')
  return { t: type, v: [limbs(BigInt(parts[1]!)), limbs(BigInt(parts[2] ?? '1'))] }
}

function isRef(v: unknown) {
  if (!isObject(v) || !isObject(v.id) || typeof v.id.id !== 'string' || !v.id.id.trim()) return false
  if (v.id.kind !== 'node' && v.id.kind !== 'edge') return false
  return (v.origin === 'persistent' && typeof v.scope === 'string' && !!v.scope.trim()) ||
    (v.origin === 'ephemeral' && Number.isSafeInteger(v.overlay))
}

function validLimbs(value: unknown, nonzero = false) {
  if (!Array.isArray(value) || value.length !== 2) return false
  const [sign, digits] = value
  if (!Array.isArray(digits) || !digits.every(d => Number.isInteger(d) && d >= 0 && d <= 0xffffffff)) return false
  return digits.some(d => d !== 0) ? sign === 1 || sign === -1 : !nonzero && sign === 0
}

export function isValue(x: unknown): x is Value {
  if (!isObject(x)) return false
  const v = x.v
  switch (x.t) {
    case 'null': return v == null
    case 'bool': return typeof v === 'boolean'
    case 'int': return Number.isSafeInteger(v)
    case 'float': return Object.keys(x).length === 2 && Number.isFinite(v)
    case 'str': return typeof v === 'string'
    case 'ref': return isRef(v)
    case 'list': return Array.isArray(v) && v.every(isValue)
    case 'map': return isObject(v) && Object.values(v).every(isValue)
    case 'decimal': return isObject(v) && validLimbs(v.coeff) && Number.isInteger(v.scale)
    case 'rational': return Array.isArray(v) && v.length === 2 && validLimbs(v[0]) && validLimbs(v[1], true)
    default: return false
  }
}

function typed(type: string, raw: unknown, scope: string, enums: Enums): Value {
  const inner = unwrapOptional(type)
  if (inner !== type) {
    if (raw === null || (isValue(raw) && raw.t === 'null')) return { t: 'null' }
    return typed(inner, raw, scope, enums)
  }
  const tagged = isValue(raw)
  if (type.startsWith('list(')) {
    const items: unknown = tagged && raw.t === 'list' ? raw.v : raw
    if (!Array.isArray(items)) throw new Error('请输入 JSON 数组')
    return { t: 'list', v: items.map(item => typed(type.slice(5, -1), item, scope, enums)) }
  }
  if (Object.hasOwn(enums, type)) {
    const value = tagged && raw.t === 'str' ? raw.v : raw
    if (typeof value !== 'string' || !enums[type]!.values.includes(value)) {
      throw new Error(`不是 ${type} 的有效枚举值`)
    }
    return { t: 'str', v: value }
  }
  if (type === 'ref' || type === 'ref(any)' || type === 'ref(node)' || type === 'ref(edge)') {
    const fixed = type === 'ref(node)' ? 'node' : type === 'ref(edge)' ? 'edge' : undefined
    if (tagged && raw.t === 'ref' && isObject(raw.v) && isObject(raw.v.id)) {
      if (fixed && raw.v.id.kind !== fixed) throw new Error(`需要 ${type} 引用`)
      return raw
    }
    if (typeof raw !== 'string' || !raw.trim() || !scope) throw new Error('请填写实体 ID 并选择作用域')
    const edge = !fixed && raw.startsWith('edge:')
    const id = (edge ? raw.slice(5) : raw).trim()
    if (!id) throw new Error('请填写实体 ID')
    const ref: components['schemas']['Persistent'] = {
      origin: 'persistent', scope, id: { id, kind: fixed ?? (edge ? 'edge' : 'node') },
    }
    return { t: 'ref', v: ref }
  }
  if (type === 'float') {
    // Forms supply decimal text; tagged payloads must already be JSON numbers.
    let n = tagged && raw.t === type ? raw.v : raw
    if (typeof n === 'string' && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(n.trim())) n = Number(n)
    if (typeof n !== 'number' || !Number.isFinite(n)) throw new Error('请输入有限浮点数')
    return { t: type, v: n === 0 ? 0 : n }
  }
  if (tagged && raw.t === type) return raw
  if (type === 'str' && typeof raw === 'string') return { t: type, v: raw }
  if (type === 'bool' && (typeof raw === 'boolean' || raw === 'true' || raw === 'false')) {
    return { t: type, v: raw === true || raw === 'true' }
  }
  if (type === 'int') {
    if ((typeof raw === 'number' || (typeof raw === 'string' && /^[+-]?\d+$/.test(raw))) &&
        Number.isSafeInteger(Number(raw))) return { t: type, v: Number(raw) }
    throw new Error('请输入 JavaScript 可精确表示的安全整数')
  }
  if ((type === 'decimal' || type === 'rational') && typeof raw === 'string') return numeric(type, raw.trim())
  throw new Error(`参数不符合 ${type} 类型`)
}

export function buildArgs(params: Params, input: unknown, scope: string, enums: Enums = {}): Args {
  if (!isObject(input)) throw new Error('参数必须是以参数名为键的 JSON 对象。')
  const extra = Object.keys(input).filter(key => !Object.hasOwn(params, key))
  if (extra.length) throw new Error(`未知参数 ${extra.join('、')}`)
  return Object.fromEntries(Object.entries(params).map(([name, type]) => {
    if (!Object.hasOwn(input, name)) throw new Error(`缺少参数 ${name}`)
    try {
      return [name, typed(type, input[name], scope, enums)]
    } catch (error) {
      throw new Error(`${name} · ${error instanceof Error ? error.message : '无效参数'}`)
    }
  }))
}

type Apply = components['schemas']['Apply']
export type Review = {
  request: Apply
  preview: Record<string, unknown>
  approval?: string
}

// OpenAPI currently returns unknown for author previews. Never accept an
// approval for a partial result or forward its continuation to the resume API.
export function readPreview(request: Apply, result: unknown): Review {
  if (!isObject(result) || !isObject(result.preview)) throw new Error('无法识别创世预演回执。')
  const { approval } = result
  const { continuation, ...preview } = result.preview
  if (preview.status === 'suspended') return { request, preview }
  if (preview.status !== 'committed' || continuation !== undefined || preview.replayed === true ||
      preview.complete === false || preview.degraded || !Array.isArray(preview.view_version) ||
      !isValue(preview.view_data) || !Array.isArray(preview.deliveries)) {
    throw new Error('预演回执不完整，无法确认。')
  }
  if (preview.revision !== request.expected_rev) throw new Error('预演版本不一致，请刷新后重新预演。')
  if (typeof approval !== 'string' || !approval.trim()) return { request, preview }
  return { request, preview, approval }
}
