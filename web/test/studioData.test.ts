import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as tick } from 'node:timers/promises'
import { QueryCache } from '../src/cache.ts'
import type { components } from '../src/gen/api'
import type { StudioConfig, VariableSpec } from '../src/studio/schema.ts'
import {
  bindings, canonical, checkOptions, display, MissingInput, partialArgs, prepareQuery, queryKey,
  ReadQueries, toRows, variableValue, warning,
} from '../src/studio/studioData.ts'
import { buildArgs, type Value } from '../src/studio/workbenchValues.ts'

type S = components['schemas']
const actor: VariableSpec = { type: 'ref(node)', label: '角色' }
const config: StudioConfig = {
  id: 'test', format: 'meanwhile.studio/1', variables: { actor, count: { type: 'int', label: '数量' } },
  workspace: { default_tabs: [], pages: { detail: { title: '详情', params: { actor }, layout: { type: 'stack', children: [] } } } },
}
const env = {
  scope: 'home', branch: 'side', revision: 3, lock: 'lock', variables: { actor: 'global', count: 0 }, config,
  schema: {
    pack_digest: [], schemas: {}, views: { Summary: {} }, ops: {
      queries: { Lookup: { actor: actor.type } }, actions: { Peek: { params: {}, required_perm: 'read' as const } },
    },
  },
}
const source = { op: 'Lookup', params: { actor: '$actor' } }
const node = (scope: string) => variableValue('actor', actor, 'same', scope)
const tab = { page: 'detail', id: 'one', pinned: false, params: { actor: node('other') } }
const list = (...v: Value[]): Value => ({ t: 'list', v })
const map = (v: Record<string, Value>): Value => ({ t: 'map', v })
const done = (revision: number): S['Done'] => ({ status: 'done', revision, data: list(), complete: true, degraded: null, view_version: [] })

test('canonical preserves wire identity and display decodes exact signed little-endian values', () => {
  const { x, y, small } = buildArgs({ x: 'decimal', y: 'rational', small: 'decimal' },
    { x: '-9007199254740993.23', y: '-4294967297/11', small: '0.00001' }, '')
  const rate = variableValue('rate', { label: 'Rate', type: 'float' }, '1.25', '')
  assert.deepEqual(toRows(map({ rate }))[0].rate, { raw: { t: 'float', v: 1.25 }, display: '1.25' })
  assert.equal(display(x), '-9007199254740993.23')
  assert.equal(display(y), '-4294967297/11')
  assert.equal(display(small), '0.00001')
  assert.equal(display({ t: 'decimal', v: { coeff: [1, [25]], scale: 2 } }), '2500')
  assert.equal(display(node('a')), 'same')
  assert.notEqual(canonical(node('a')), canonical(node('b')))
  assert.notEqual(canonical([x, y]), canonical([y, x]))
  assert.notEqual(canonical(y), canonical(display(y)))
  assert.equal(canonical([{ a: { x, y }, b: 0 }]), canonical([{ b: 0, a: { y, x } }]))
})

test('lists of maps, mixed lists, nested fields and scalars retain raw values', () => {
  const item = node('away'), inner = list(item), record = map({ item, inner })
  const rows = toRows(list(record, map({})))
  assert.equal(rows.length, 2)
  assert.equal(rows[0].item.ref, item.v)
  assert.equal(rows[0].item.raw, item)
  assert.equal(rows[0].inner.raw, inner)
  assert.deepEqual(toRows(record), [rows[0]])
  assert.deepEqual(toRows(list()), [])
  assert.deepEqual(toRows(list(record, item, inner)).map(r => r.value.raw), [record, item, inner])
  assert.equal(toRows({ t: 'bool', v: false })[0].value.display, 'false')
  assert.throws(() => toRows({ t: 'map', v: { broken: 1 } }), /协议值/)
  assert.equal(warning(done(1)), '')
  assert.match(warning({ ...done(1), degraded: 'missing' }), /missing/)
  assert.match(warning({ ...done(1), complete: false }), /不完整/)
})

test('page declarations shadow globals even when not bound; dock, built-ins and selection are explicit', () => {
  assert.equal(prepareQuery(env, source, tab).body.params?.actor, tab.params.actor)
  assert.equal(display(prepareQuery(env, source).body.params?.actor), 'global')
  assert.throws(() => prepareQuery(env, source, { ...tab, params: {} }), MissingInput)
  assert.throws(() => prepareQuery({ ...env, variables: {} }, source), MissingInput)
  assert.throws(() => prepareQuery(env, { op: 'Lookup' }), MissingInput)
  assert.throws(() => prepareQuery(env, { op: 'Peek' }), /不是可用/)
  assert.throws(() => prepareQuery(env, { op: 'Summary', params: { x: 1 } }), /未知参数/)
  assert.equal(prepareQuery(env, { op: 'Summary' }).mode, 'view')
  assert.throws(() => bindings(env, tab, { a: '$selection' }), MissingInput)
  assert.deepEqual(bindings({ ...env, selection: tab.params.actor }, tab,
    { x: '$scope', y: '$branch', z: '$revision', c: '$count', who: '$selection' }),
  { x: { t: 'str', v: 'home' }, y: { t: 'str', v: 'side' }, z: { t: 'int', v: 3 }, c: { t: 'int', v: 0 }, who: tab.params.actor })
  assert.throws(() => bindings(env, tab, { x: 'a$actor' }), /无效引用/)
  assert.throws(() => prepareQuery(env, { op: 'Lookup', params: { actor: '$scope' } }), /actor/)
})

test('row overrides happen before resolution and type checks, never through text or inherited fields', () => {
  const params = { actor: actor.type, amount: 'rational' }
  const raw = buildArgs(params, { actor: 'n', amount: '1/3' }, 'foreign')
  const [row] = toRows(map(raw))
  const input = bindings(env, tab, { actor: '$selection', amount: false }, { actor: '$row.actor', amount: '$row.amount' }, row)
  assert.deepEqual(partialArgs(env, params, input), raw)
  assert.throws(() => partialArgs(env, { ...params, actor: 'ref(edge)' }, input), /ref\(edge\)/)
  assert.throws(() => bindings(env, tab, { actor: '$row.actor' }, {}, row), /不能引用/)
  assert.throws(() => bindings(env, tab, {}, { actor: '$row.constructor' }, row), /缺少字段/)
  assert.throws(() => bindings(env, tab, { a: '$constructor' }), /未知变量/)
  assert.throws(() => variableValue('actor', actor, raw.amount, 'local'), /actor/)
  const option = (name: string) => ({ ...actor, options_from: { op: 'Lookup', value_field: 'actor', params: { actor: `$${name}` } } })
  assert.throws(() => checkOptions({ x: option('y'), y: option('x') }, 'x'), /循环/)
  checkOptions({ x: option('y'), y: actor }, 'x')
})

test('immutable snapshots share one request across reconnects, late old answers never replace new heads', async () => {
  const cache = new QueryCache()
  const loads: Array<(d: S['Done']) => void> = []
  const reads = new ReadQueries({ id: 'test', query: () => new Promise(resolve => loads.push(resolve)), resume: async () => assert.fail() }, cache)
  const request = prepareQuery(env, source)
  assert.equal(request.body.expected_lock_id, env.lock)
  const first = reads.resource(request)
  assert.equal(reads.resource(structuredClone(request)), first)
  assert.notEqual(reads.resource(prepareQuery(env, source, tab)), first)
  assert.notEqual(reads.resource({ ...request, scope: 'elsewhere' }), first)
  assert.notEqual(reads.resource({ ...request, lock: 'changed' }), first)
  assert.notDeepEqual(queryKey('test', request), queryKey('test', { ...request, body: { ...request.body, overlays: [] } }))
  assert.equal(loads.length, 0)
  const unmount = first.entry.subscribe(() => {})
  cache.invalidate({ workspace_id: 'test', branch: 'side', topic: 'workspace.commit' })
  cache.reconnect()
  unmount()
  const next = reads.resource(prepareQuery({ ...env, revision: 4 }, source))
  next.entry.subscribe(() => {})
  loads[1](done(4)); loads[0](done(3))
  await tick()
  cache.reconnect()
  first.entry.subscribe(() => {})
  await tick()
  assert.deepEqual(next.entry.snapshot().data, done(4))
  assert.deepEqual(first.entry.snapshot().data, done(3))
  assert.equal(loads.length, 2)
})

const search: S['NeedsSearch'] = { status: 'needs_search', continuation: 'first', requests: [
  { query_text: 'q', search_index: 'idx', authorized_scopes: [], limit: 1, snapshot_rev: 3 },
] }
const overlay: S['NeedsOverlay'] = { status: 'needs_overlay', continuation: 'second', requests: [
  { authority_scope: 'a', evidence_ref: 'ref', required_comps: [] },
] }
const reply: S['Resume'] = { continuation: 'first', payload: { kind: 'search', chunks: [{ kind: 'unavailable', search_index: 'idx', reason: 'missing' }] } }
const more: S['Resume'] = { continuation: 'second', payload: { kind: 'overlays', chunks: [{ kind: 'unavailable', evidence_ref: 'ref', reason: 'missing' }] } }

test('two independent tasks survive unmount, eviction and reconnect; single-flight resume rotates the handle', async () => {
  const cache = new QueryCache()
  let calls = 0, resumes = 0
  const reads = new ReadQueries({ id: 'test', query: async () => ++calls === 1 ? search : { ...overlay, continuation: 'other' },
    resume: async () => ++resumes === 1 ? overlay : { ...done(3), complete: false } }, cache)
  const request = prepareQuery(env, source)
  const read = reads.resource(request), another = reads.resource(prepareQuery(env, source, tab))
  read.entry.subscribe(() => {})()
  another.entry.subscribe(() => {})()
  await tick()
  for (let i = 0; i < 150; i++) cache.entry({ resource: String(i), topics: [] }, async () => i)
  cache.reconnect()
  assert.equal(reads.resource(request), read)
  assert.equal(calls, 2)
  const [task, other] = reads.snapshot()
  assert.equal(task.pending, search)
  assert.equal(resumes, 0)
  await Promise.all([reads.resume(task, reply), reads.resume(task, reply)])
  const latest = reads.snapshot().find(t => t.read === read)!
  assert.equal(latest.pending, overlay)
  await reads.resume(task, reply)
  await reads.resume(latest, reply)
  assert.equal(resumes, 1)
  await reads.resume(latest, more)
  await tick()
  assert.deepEqual(read.entry.snapshot().data, { ...done(3), complete: false })
  assert.deepEqual(reads.snapshot(), [other])
  reads.discard(other)
  await tick()
  assert.match(another.entry.snapshot().error!, /放弃/)
  assert.deepEqual(reads.snapshot(), [])
})

test('failed replies require explicit retryable=true; old credentials cannot resume after disposal', async () => {
  let attempts = 0
  const reads = new ReadQueries({ id: 'test', query: async () => search, resume: async () => {
    throw { detail: { context: { retryable: ++attempts === 1 } } }
  } }, new QueryCache())
  reads.resource(prepareQuery(env, source)).entry.subscribe(() => {})
  await tick()
  await reads.resume(reads.snapshot()[0], reply)
  assert.equal(reads.snapshot()[0].stopped, false)
  await reads.resume(reads.snapshot()[0], reply)
  const task = reads.snapshot()[0]
  assert.equal(task.stopped, true)
  await reads.resume(task, reply)
  reads.dispose()
  await reads.resume(task, reply)
  assert.equal(attempts, 2)
})

test('reject mismatched revision before using data, retry only on request', async () => {
  let calls = 0
  const reads = new ReadQueries({ id: 'test', query: async () => done(++calls === 1 ? 2 : 3), resume: async () => assert.fail() }, new QueryCache())
  const read = reads.resource(prepareQuery(env, source))
  read.entry.subscribe(() => {})
  await tick()
  assert.match(read.entry.snapshot().error!, /修订/)
  assert.equal(read.entry.snapshot().data, undefined)
  read.retry()
  await tick()
  assert.deepEqual(read.entry.snapshot().data, done(3))
})

test('only session disposal cancels a shared read; a late handle cannot cross providers', async () => {
  const cache = new QueryCache()
  const pending = Promise.withResolvers<typeof search>()
  let signal: AbortSignal | undefined
  const old = new ReadQueries({ id: 'test', query: (_, s) => { signal = s; return pending.promise },
    resume: async () => assert.fail() }, cache)
  const request = prepareQuery(env, source)
  old.resource(request).entry.subscribe(() => {})()
  cache.reconnect()
  assert.equal(signal?.aborted, false)
  old.dispose()
  assert.equal(signal?.aborted, true)
  const current = new ReadQueries({ id: 'test', query: async () => done(3), resume: async () => assert.fail() }, cache)
  const read = current.resource(request)
  read.entry.subscribe(() => {})
  pending.resolve(search)
  await tick()
  assert.deepEqual(read.entry.snapshot().data, done(3))
  assert.deepEqual(old.snapshot(), [])
  assert.deepEqual(current.snapshot(), [])
})
