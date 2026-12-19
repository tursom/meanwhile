import type { Entry, Key, QueryCache } from '../cache'
import type { components } from '../gen/api'
import type { QueryOutcome, StudioClient } from './client'
import type { StudioState } from './context'
import type { TabInstance, VariableSpec } from './schema'
import { buildArgs, isObject, isValue, type Args, type Params, type Value } from './workbenchValues.ts'

type S = components['schemas']
type Input = Record<string, unknown>
export type Cell = { raw: Value; display: string; ref?: S['Persistent'] | S['Ephemeral'] }
export type Row = Record<string, Cell>

export function own<T>(record: Record<string, T> | undefined, key: string): T | undefined {
  return record && Object.hasOwn(record, key) ? record[key] : undefined
}

// JSON identities never use display strings, including for references and exact numbers.
export function canonical(value: unknown): string {
  return JSON.stringify(value, (_, item) => isObject(item)
    ? Object.fromEntries(Object.keys(item).sort().map(k => [k, item[k]])) : item) ?? 'undefined'
}

function integer([sign, limbs]: [number, number[]]) {
  return BigInt(sign) * limbs.reduceRight((n, digit) => (n << 32n) + BigInt(digit), 0n)
}

export function display(value: unknown): string {
  if (!isValue(value)) return typeof value === 'object' ? JSON.stringify(value) : String(value ?? '')
  const { t, v } = value
  if (t === 'ref') return (v as S['Persistent'] | S['Ephemeral']).id.id
  if (t === 'rational') return (v as [number, number[]][]).map(integer).join('/')
  if (t === 'decimal') {
    const { coeff, scale } = v as { coeff: [number, number[]]; scale: number }
    const n = integer(coeff)
    if (Math.abs(scale) > 1000) return `${n}e${scale}`
    if (scale >= 0) return String(n * 10n ** BigInt(scale))
    const digits = String(n < 0n ? -n : n).padStart(1 - scale, '0')
    return `${n < 0n ? '-' : ''}${digits.slice(0, scale)}.${digits.slice(scale)}`
  }
  if (t === 'map' || t === 'list') return JSON.stringify(v)
  return t === 'null' ? 'null' : String(v)
}

export function toRows(data: Value): Row[] {
  if (!isValue(data)) throw new Error('无效的协议值，请查看原始数据')
  const items = data.t === 'list' ? data.v as Value[] : [data]
  const records = items.every(item => item.t === 'map')
  return items.map(item => {
    const fields = records ? item.v as Args : { value: item }
    return Object.fromEntries(Object.entries(fields).map(([name, raw]) => {
      const cell: Cell = { raw, display: display(raw) }
      if (raw.t === 'ref') cell.ref = raw.v as Cell['ref']
      return [name, cell]
    }))
  })
}

export function warning(done: S['Done']) {
  return [done.complete === false && '结果不完整', done.degraded && `降级：${done.degraded}`].filter(Boolean).join(' · ')
}

type Environment = Pick<StudioState, 'branch' | 'scope' | 'revision' | 'config' | 'schema' | 'variables' | 'selection'>
export class MissingInput extends Error {}

export function variableValue(name: string, spec: VariableSpec, input: unknown, scope: string) {
  if (input === undefined || input === null || (input === '' && spec.type !== 'str')) throw new MissingInput(`待输入 $${name}`)
  return buildArgs({ [name]: spec.type }, { [name]: input }, scope)[name]
}

function resolve(value: unknown, env: Environment, tab?: TabInstance, row?: Row): unknown {
  if (typeof value !== 'string' || !value.includes('$')) return value
  if (!/^\$(?:row\.)?[A-Za-z_]\w*$/.test(value) || value === '$row') throw new Error(`无效引用 ${value}`)
  if (value === '$scope' || value === '$branch') {
    const v = value === '$scope' ? env.scope : env.branch
    if (!v) throw new MissingInput(`待输入 ${value}`)
    return { t: 'str', v }
  }
  if (value === '$revision') return { t: 'int', v: env.revision }
  if (value === '$selection') {
    if (env.selection?.t !== 'ref') throw new MissingInput('请先选中实体')
    return env.selection
  }
  if (value.startsWith('$row.')) {
    if (!row) throw new Error('此处不能引用行字段')
    const field = own(row, value.slice(5))
    if (!field) throw new Error(`缺少字段 ${value}`)
    return field.raw
  }
  const name = value.slice(1)
  const param = tab && own(own(env.config.workspace.pages, tab.page)?.params, name)
  if (param) return variableValue(name, param, own(tab.params, name), env.scope)
  const spec = own(env.config.variables, name)
  if (!spec) throw new Error(`未知变量 ${value}`)
  const input = Object.hasOwn(env.variables, name) ? env.variables[name] : spec.default
  return variableValue(name, spec, input, env.scope)
}

// Merge before resolving: an overridden default may itself be unavailable. Only
// explicitly bound fields see $row; values returned by resolve are never re-parsed.
export function bindings(env: Environment, tab?: TabInstance, defaults?: Input, bind?: Input, row?: Row): Input {
  return Object.fromEntries(Object.entries({ ...defaults, ...bind }).map(([key, value]) =>
    [key, resolve(value, env, tab, bind && Object.hasOwn(bind, key) ? row : undefined)]))
}

export function partialArgs(env: Environment, params: Params, input: Input) {
  const provided = Object.fromEntries(Object.entries(params).filter(([k]) => Object.hasOwn(input, k)))
  return buildArgs(provided, input, env.scope, env.schema.enums)
}

export function checkOptions(variables: Record<string, VariableSpec>, name: string) {
  const active = new Set<string>(), seen = new Set<string>()
  function visit(key: string) {
    if (active.has(key)) throw new Error(`候选循环依赖：$${key}`)
    if (seen.has(key)) return
    active.add(key)
    for (const value of Object.values(own(variables, key)?.options_from?.params ?? {})) {
      if (typeof value === 'string' && value.startsWith('$')) visit(value.slice(1))
    }
    active.delete(key)
    seen.add(key)
  }
  visit(name)
}

export type Source = { op: string; params?: Input; auto_run?: boolean }
export type ReadRequest = { body: S['Query'] & { branch: string; at: number }; scope: string; lock: string; mode: 'query' | 'view' }

export function prepareQuery(env: Environment & { lock: string }, source: Source, tab?: TabInstance): ReadRequest {
  const { schema, branch, revision: at, scope, lock } = env
  const { op } = source
  const query = own(schema.ops.queries, op), view = own(schema.views, op)
  const params = query ?? view
  if (!params || (query && view) || own(schema.ops.actions, op)) throw new Error(`${op} 不是可用查询或视图`)
  const input = bindings(env, tab, source.params)
  const missing = Object.keys(params).filter(k => !Object.hasOwn(input, k))
  if (missing.length) throw new MissingInput(`待输入参数：${missing.join('、')}`)
  const args = buildArgs(params, input, scope, schema.enums)
  return { scope, lock, mode: query ? 'query' : 'view', body: { branch, at, query: op, params: args, expected_lock_id: lock } }
}

export function queryKey(workspace: string, { body, scope, lock, mode }: ReadRequest): Key {
  const { branch, at: revision, query, params, ...options } = body
  // Commits refresh the head, not immutable snapshots. Reconnect also calls
  // Entry.refresh directly, so the entry loader below shares its promise.
  return { workspace, branch, revision, lock, topics: [], resource: canonical([mode, query, params, scope, options]) }
}

type Pending = Exclude<QueryOutcome, S['Done']>
type Result = S['Done'] | { status: Pending['status'] }
export interface ReadTask {
  read: ReadResource
  pending: Pending
  busy?: boolean
  error?: string
  stopped?: boolean
}
export interface ReadResource {
  errorCode?: string
  id: number
  request: ReadRequest
  entry: Entry<Result>
  retry(): void
  finish(outcome: Result | Error): void
}

function checked(done: S['Done'], request: ReadRequest) {
  if (done.revision !== request.body.at) throw new Error('查询返回的修订与请求不一致')
  return done
}

let nextSession = 0

/** Owned by the provider, never by a widget. Only the pending registry holds
 * handles. Pin in-flight and suspended entries through cache eviction. */
export class ReadQueries {
  private nextRead = 0
  readonly session = ++nextSession
  private client: Pick<StudioClient, 'id' | 'query' | 'resume'>
  private cache: QueryCache
  private reads = new WeakMap<Entry<Result>, ReadResource>()
  private tasks: ReadTask[] = []
  private listeners = new Set<() => void>()
  private pins = new Map<() => void, AbortController>()
  constructor(client: ReadQueries['client'], cache: QueryCache) {
    this.client = client
    this.cache = cache
  }
  snapshot = () => this.tasks
  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => { this.listeners.delete(fn) }
  }
  private update(read: ReadResource, task?: ReadTask) {
    const current = this.tasks.find(t => t.read === read)
    if (!task) this.tasks = this.tasks.filter(t => t !== current)
    else if (current) this.tasks = this.tasks.map(t => t === current ? task : t)
    else this.tasks = [...this.tasks, task]
    this.listeners.forEach(fn => fn())
  }
  dispose() {
    this.pins.forEach((controller, release) => { release(); controller.abort() })
    this.pins.clear()
    this.tasks = []
    this.listeners.clear()
  }
  resource(request: ReadRequest): ReadResource {
    const key = queryKey(this.client.id, request)
    let result: Promise<Result> | undefined
    // A fresh provider must never inherit an old loader or its continuations.
    const entry = this.cache.entry<Result>({ ...key, cursor: String(this.session) }, () => result ??= start())
    const cached = this.reads.get(entry)
    if (cached) return cached
    let unpin: () => void
    const release = () => { unpin(); this.pins.delete(unpin) }
    const start = async (): Promise<Result> => {
      unpin = entry.subscribe(() => {})
      // The cache's refresh signal also fires on reconnect, while this
      // immutable request should only be aborted when its owner goes away.
      const controller = new AbortController()
      this.pins.set(unpin, controller)
      try {
        const outcome = await this.client.query(request.body, controller.signal)
        if (outcome.status === 'done') return checked(outcome, request)
        if (this.pins.has(unpin)) this.update(read, { read, pending: outcome })
        return { status: outcome.status }
      } catch (error) {
        if (isObject(error) && isObject(error.detail) && typeof error.detail.code === 'string') read.errorCode = error.detail.code
        throw error
      } finally {
        if (!this.tasks.some(task => task.read === read)) release()
      }
    }
    const read: ReadResource = {
      id: ++this.nextRead, request, entry,
      retry: () => {
        if (entry.snapshot().loading || this.tasks.some(t => t.read === read)) return
        read.errorCode = undefined
        result = undefined
        entry.refresh()
      },
      finish: outcome => {
        result = outcome instanceof Error ? Promise.reject(outcome) : Promise.resolve(outcome)
        // Publish before releasing the pin, even if the source page was closed.
        entry.refresh()
        if (outcome instanceof Error || outcome.status === 'done') {
          release()
          this.update(read)
        }
      },
    }
    this.reads.set(entry, read)
    return read
  }
  discard(task: ReadTask) {
    if (!task.busy && this.tasks.includes(task)) task.read.finish(new Error('已放弃查询续算'))
  }
  async resume(task: ReadTask, body: S['Resume']) {
    const { read, pending } = task
    if (!this.tasks.includes(task) || task.busy || task.stopped || pending.continuation !== body.continuation) return
    if (body.payload.kind !== (pending.status === 'needs_overlay' ? 'overlays' : 'search')) return
    const busy = { ...task, busy: true, error: undefined }
    this.update(read, busy)
    try {
      const outcome = await this.client.resume(body)
      if (!this.tasks.includes(busy)) return
      if (outcome.status === 'needs_search' || outcome.status === 'needs_overlay') {
        this.update(read, { read, pending: outcome })
        read.finish({ status: outcome.status })
      } else if (outcome.status === 'done') {
        read.finish(checked(outcome, read.request))
        return outcome
      } else throw new Error('只读查询收到非查询回执')
    } catch (error) {
      if (!this.tasks.includes(busy)) return
      const detail = isObject(error) && isObject(error.detail) ? error.detail : error
      const retryable = isObject(detail) && isObject(detail.context) && detail.context.retryable === true
      this.update(read, { ...task, error: String(error), stopped: !retryable })
    }
  }
}
