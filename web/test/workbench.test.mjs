import test from 'node:test'
import assert from 'node:assert/strict'
import { buildArgs, isValue, parseJSON, readPreview } from '../src/studio/workbenchValues.ts'

const request = {
  branch: 'side', expected_rev: 17,
  batch: { request_id: 'fixed', commands: [{ action: 'std.time_stepped.Initialize', scope: 's' }] },
}
const preview = { status: 'committed', revision: 17, deliveries: [], view_data: { t: 'null' }, view_version: [] }

test('同一作用域内的节点与边按参数类型编码，嵌套列表和可选字段保留类型', () => {
  const args = buildArgs({ clock: 'ref(node)', link: 'ref(edge)', due: 'optional(int)', flags: 'list(optional(bool))' },
    { clock: 'clock', link: 'path', due: null, flags: [false, null, true] }, 's')
  assert.deepEqual(args.clock, { t: 'ref', v: { origin: 'persistent', scope: 's', id: { kind: 'node', id: 'clock' } } })
  assert.equal(args.link.v.id.kind, 'edge')
  assert.deepEqual(args.due, { t: 'null' })
  assert.deepEqual(args.flags, { t: 'list', v: [{ t: 'bool', v: false }, { t: 'null' }, { t: 'bool', v: true }] })
})

test('具名枚举只接受当前编译表的成员，嵌套和高级输入均使用 str', () => {
  const enums = { 'ref.tasks.Status': { open: true, values: ['done', 'more', 'pending'] } }
  const params = { state: 'ref.tasks.Status', history: 'optional(list(optional(ref.tasks.Status)))' }
  const input = { state: 'more', history: [null, { t: 'str', v: 'done' }] }
  const args = buildArgs(params, input, '', enums)
  assert.deepEqual(args, { state: { t: 'str', v: 'more' },
    history: { t: 'list', v: [{ t: 'null' }, { t: 'str', v: 'done' }] } })
  assert.deepEqual(buildArgs(params, args, '', enums), args)
  for (const invalid of ['unknown', { t: 'str', v: 'unknown' }, 1, { t: 'bool', v: true }]) {
    assert.throws(() => buildArgs(params, { ...input, history: [invalid] }, '', enums), /history.*ref.tasks.Status/)
  }
  assert.throws(() => buildArgs(params, input, 's'), /state.*ref.tasks.Status/)
})

test('高级输入接受自然值和带类型的值，保留跨作用域引用及空字符串', () => {
  const clock = buildArgs({ clock: 'ref(node)' }, { clock: 'clock' }, 'remote').clock
  const params = { clock: 'ref(node)', now: 'int', unit: 'str', note: 'optional(str)' }
  const args = buildArgs(params, { clock, now: '0', unit: 'minute', note: '' }, 's')
  assert.deepEqual(args, { clock, now: { t: 'int', v: 0 }, unit: { t: 'str', v: 'minute' }, note: { t: 'str', v: '' } })
  assert.deepEqual(buildArgs(params, parseJSON(JSON.stringify(args)), 's'), args)
  assert.throws(() => buildArgs({ clock: 'ref(edge)' }, { clock }, 's'), /clock/)
})

test('浮点参数接受有限数值和十进制表单输入，规范化零并保留类型', () => {
  const params = { x: 'list(optional(float))' }
  const raw = ['1.25', '-.5e+2', null, '-0', { t: 'float', v: -0 }, Number.MIN_VALUE, Number.MAX_VALUE]
  const args = buildArgs(params, { x: raw }, 's')
  assert.deepEqual(args.x.v, [1.25, -50, null, 0, 0, Number.MIN_VALUE, Number.MAX_VALUE].map(v =>
    v === null ? { t: 'null' } : { t: 'float', v }))
  assert.deepEqual(buildArgs(params, args, 's'), args)
  const view_data = { t: 'map', v: args }
  assert.equal(readPreview(request, { preview: { ...preview, view_data }, approval: 'ok' }).approval, 'ok')
  assert.equal(isValue({ t: 'float', v: 1.25, extra: true }), false)
  for (const v of [NaN, Infinity, -Infinity, true, null, '1.25', {}, []]) {
    const x = { t: 'float', v }
    assert.equal(isValue(x), false)
    assert.throws(() => buildArgs({ x: 'float' }, { x }, 's'), /x/)
  }
  for (const x of [NaN, Infinity, true, '', ' ', '0x10', 'NaN', 'Infinity', '1e999', { t: 'int', v: 1 }]) {
    assert.throws(() => buildArgs({ x: 'float' }, { x }, 's'), /x/)
  }
  assert.throws(() => buildArgs({ x: 'int' }, { x: { t: 'float', v: 1 } }, 's'), /x/)
})

test('精确数值使用有符号小端整数和十进制指数', () => {
  const params = { x: 'decimal', y: 'rational' }
  const args = buildArgs(params, { x: '-42949672.97', y: '0/5' }, 's')
  assert.deepEqual(args.x, { t: 'decimal', v: { coeff: [-1, [1, 1]], scale: -2 } })
  assert.deepEqual(args.y, { t: 'rational', v: [[0, []], [1, [5]]] })
  assert.deepEqual(buildArgs(params, args, 's'), args)
  assert.throws(() => buildArgs(params, { x: '0', y: '1/0' }, 's'), /分母/)
  assert.equal(isValue({ t: 'rational', v: [[1, [1]], [0, []]] }), false)
})

test('拒绝多余字段、缺失参数、精度丢失及无效嵌套值', () => {
  const params = { delta: 'int' }
  assert.throws(() => parseJSON('{'), /JSON/)
  assert.throws(() => buildArgs(params, { delta: 1, confirm: true }, 's'), /confirm/)
  assert.throws(() => buildArgs(params, {}, 's'), /delta/)
  for (const delta of ['1.5', '9007199254740993', '', { t: 'bool', v: true }]) {
    assert.throws(() => buildArgs(params, { delta }, 's'), /delta/)
  }
  assert.equal(isValue({ t: 'map', v: { item: { t: 'list', v: [false] } } }), false)
})

test('完整预演绑定原始草稿，拒绝版本不一致或缺失的结果', () => {
  const review = readPreview(request, { preview, approval: 'signed' })
  assert.equal(review.request, request)
  assert.equal(review.approval, 'signed')
  assert.throws(() => readPreview(request, { preview: { ...preview, revision: 18 }, approval: 'signed' }), /版本/)
  assert.throws(() => readPreview(request, { preview: { status: 'committed' } }), /不完整/)
  assert.throws(() => readPreview(request, null), /回执/)
})

test('挂起的创世预演不可续算或确认，缺少审批时不开放应用', () => {
  const partial = { status: 'suspended', barriers: [{ reason: 'checkpoint' }], continuation: 'private' }
  const review = readPreview(request, { preview: partial, approval: 'unexpected' })
  assert.equal(review.approval, undefined)
  assert.equal(review.preview.continuation, undefined)
  assert.deepEqual(review.preview.barriers, partial.barriers)
  for (const approval of [null, '', ' ', undefined]) {
    assert.equal(readPreview(request, { preview, approval }).approval, undefined)
  }
})
