import assert from 'node:assert/strict'
import test from 'node:test'
import type { components } from '../src/gen/api.ts'
import {
  buildComponentEditOps,
  coerceFieldValue,
  compatibleComponents,
  formatValueForInput,
  parseJsonStringObject,
  typeLabel,
} from '../src/studio/worldGraphEditModel.ts'

const mockSchema: components['schemas']['CompiledSummary'] = {
  pack_digest: 'sha256:' + '0'.repeat(64),
  enums: {
    'demo.Mood': { open: false, values: ['calm', 'tense'] },
  },
  schemas: {
    'std.spatial.Scene': {
      id: 1,
      schema: {
        target: 'node',
        role: 'primary',
        ephemeral: false,
        fields: {
          name: { type: 'str', default: '' },
          rank: { type: 'int', default: 1 },
        },
      },
    },
    'std.spatial.Route': {
      id: 2,
      schema: {
        target: 'edge',
        role: 'primary',
        ephemeral: false,
        fields: {
          open: { type: 'bool', default: true },
        },
      },
    },
    'demo.Tag': {
      id: 3,
      schema: {
        target: 'any',
        role: 'auxiliary',
        ephemeral: false,
        fields: {
          mood: { type: 'demo.Mood', default: 'calm' },
          note: { type: 'optional(str)', default: null },
        },
      },
    },
    'demo.ReadOnly': {
      id: 4,
      schema: {
        target: 'node',
        role: 'auxiliary',
        ephemeral: true,
        fields: {},
      },
    },
  },
  ops: { actions: {}, queries: {} },
  views: {},
}

test('compatibleComponents filters by target, existing, and ephemeral', () => {
  const nodeOpts = compatibleComponents(mockSchema, 'node', ['std.spatial.Scene']).map(c => c.name)
  assert.deepEqual(nodeOpts, ['demo.Tag'])

  const edgeOpts = compatibleComponents(mockSchema, 'edge', []).map(c => c.name)
  assert.deepEqual(edgeOpts, ['demo.Tag', 'std.spatial.Route'])
})

test('coerceFieldValue parses quote-free strong types cleanly', () => {
  const enums = mockSchema.enums ?? {}
  assert.deepEqual(coerceFieldValue('str', '夜班茶室', 'main', enums), { t: 'str', v: '夜班茶室' })
  assert.deepEqual(coerceFieldValue('int', '42', 'main', enums), { t: 'int', v: 42 })
  assert.deepEqual(coerceFieldValue('float', '1.25', 'main', enums), { t: 'float', v: 1.25 })
  assert.deepEqual(coerceFieldValue('bool', 'false', 'main', enums), { t: 'bool', v: false })
  assert.deepEqual(coerceFieldValue('demo.Mood', 'tense', 'main', enums), { t: 'str', v: 'tense' })
  assert.deepEqual(coerceFieldValue('optional(str)', null, 'main', enums), { t: 'null' })
  assert.deepEqual(coerceFieldValue('ref(node)', 'hall', 'main', enums), {
    t: 'ref',
    v: { origin: 'persistent', scope: 'main', id: { kind: 'node', id: 'hall' } },
  })
  assert.deepEqual(coerceFieldValue('list(str)', '["茶","灯"]', 'main', enums), {
    t: 'list',
    v: [{ t: 'str', v: '茶' }, { t: 'str', v: '灯' }],
  })
  assert.throws(() => coerceFieldValue('int', 'abc', 'main', enums))
  assert.throws(() => coerceFieldValue('demo.Mood', 'angry', 'main', enums))
})

test('formatValueForInput omits quotes on strings and formats refs', () => {
  assert.equal(formatValueForInput({ t: 'str', v: '山茶歇室' }, 'main', 'str'), '山茶歇室')
  assert.equal(formatValueForInput({
    t: 'ref',
    v: { origin: 'persistent', scope: 'main', id: { kind: 'edge', id: 'r1' } },
  }, 'main', 'ref(any)'), 'edge:r1')
  assert.equal(formatValueForInput({
    t: 'ref',
    v: { origin: 'persistent', scope: 'main', id: { kind: 'edge', id: 'r1' } },
  }, 'main', 'ref(edge)'), 'r1')
})

test('typeLabel returns Chinese labels', () => {
  const enums = mockSchema.enums ?? {}
  assert.equal(typeLabel('str', enums), '文字')
  assert.equal(typeLabel('int', enums), '整数')
  assert.equal(typeLabel('bool', enums), '开关')
  assert.equal(typeLabel('optional(str)', enums), '可选·文字')
  assert.equal(typeLabel('demo.Mood', enums), '枚举')
})

test('buildComponentEditOps computes minimal diff and skips ephemeral', () => {
  const target: components['schemas']['EntityRef'] = {
    origin: 'persistent',
    scope: 'main',
    id: { kind: 'node', id: 'ward' },
  }
  const orig = {
    'std.spatial.Scene': { name: { t: 'str', v: '病房' }, rank: { t: 'int', v: 1 } },
    'demo.Tag': { mood: { t: 'str', v: 'calm' }, note: { t: 'null' } },
    'demo.ReadOnly': {},
  }
  const next = {
    'std.spatial.Scene': { name: { t: 'str', v: '夜班病房' }, rank: { t: 'int', v: 1 } },
  }
  const ops = buildComponentEditOps(target, orig, next, mockSchema)
  assert.deepEqual(ops, [
    { op: 'remove_component', target, comp: 'demo.Tag' },
    { op: 'set_component', target, comp: 'std.spatial.Scene', fields: { name: { t: 'str', v: '夜班病房' } } },
  ])
})

test('parseJsonStringObject detects embedded JSON strings', () => {
  assert.deepEqual(parseJsonStringObject({ t: 'str', v: '{"name":"照壁"}' }), { name: '照壁' })
  assert.equal(parseJsonStringObject({ t: 'str', v: '普通文字' }), null)
})
