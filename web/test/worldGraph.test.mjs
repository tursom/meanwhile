import test from 'node:test'
import assert from 'node:assert/strict'
import { composeStudio, exportStudioConfig, parseStudioConfig } from '../src/studio/schema.ts'
import { buildWorldGraphLayout } from '../src/studio/worldGraphLayout.ts'

const summary = {
  pack_digest: Array(32).fill(0),
  schemas: {
    'std.spatial.Scene': { id: 1, schema: { target: 'node', role: 'primary', fields: { name: { type: 'str' } }, requires: [] } },
    'std.spatial.Route': { id: 2, schema: { target: 'edge', role: 'primary', fields: { open: { type: 'bool' } }, requires: [] } },
  },
  ops: { actions: {}, queries: {} },
  views: {},
}

test('world_graph module and builtin.world_graph parse, compose, validate and roundtrip', () => {
  const input = {
    format: 'meanwhile.studio/1',
    id: 'night',
    modules: {
      map: {
        kind: 'world_graph',
        title: '驿站路网',
        filter: { node_comps: ['std.spatial.Scene'], edge_comps: ['std.spatial.Route'], include_isolated: true, max_nodes: 100 },
        display: { label_fields: ['name'], edge_label_field: 'open', layout: 'force', lock_filters: true },
      },
    },
    workspace: {
      pages: {
        sandbox: {
          title: '沙盒',
          layout: { type: 'stack', children: [{ module: 'map' }] },
        },
      },
      default_tabs: [{ page: 'sandbox' }, { page: 'builtin.world_graph' }],
    },
  }
  const parsed = parseStudioConfig(input)
  const { config, warnings } = composeStudio([parsed], summary)
  assert.deepEqual(warnings, [])
  assert.ok(config.workspace.pages['builtin.world_graph'])
  assert.equal(config.workspace.default_tabs.length, 2)
  const exported = exportStudioConfig(config)
  assert.equal(exported.modules.map.kind, 'world_graph')
  assert.equal(exported.modules.map.display.lock_filters, true)

  // Unknown component produces a local compatibility warning, not a crash.
  const badComp = structuredClone(input)
  badComp.modules.map.filter.node_comps = ['missing.Comp']
  const res = composeStudio([parseStudioConfig(badComp)], summary)
  assert.ok(res.warnings.some(w => w.includes('missing.Comp')))

  // Invalid bounds and conflicting click handlers are rejected by parser.
  const badRange = structuredClone(input)
  badRange.modules.map.filter.hops = 9
  assert.throws(() => parseStudioConfig(badRange))
  const badClick = structuredClone(input)
  badClick.modules.map.click_set_var = 'a'
  badClick.modules.map.click_open_page = { page: 'sandbox' }
  assert.throws(() => parseStudioConfig(badClick))
})

test('buildWorldGraphLayout handles cycles, isolated nodes and parallel edges deterministically', () => {
  const ref = (id, kind = 'node') => ({ origin: 'persistent', scope: 'main', id: { kind, id } })
  const nodes = [
    { id: ref('a'), comps: ['std.spatial.Scene'], props: { 'std.spatial.Scene': { name: { t: 'str', v: '东厅' } } }, degree: 2 },
    { id: ref('b'), comps: ['std.spatial.Scene'], props: { 'std.spatial.Scene': { name: { t: 'str', v: '西台' } } }, degree: 2 },
    { id: ref('c'), comps: ['std.spatial.Scene'], props: { 'std.spatial.Scene': { name: { t: 'str', v: '孤岛' } } }, degree: 0 },
  ]
  const edges = [
    { id: ref('e1', 'edge'), src: ref('a'), dst: ref('b'), comps: ['std.spatial.Route'], props: { 'std.spatial.Route': { open: { t: 'bool', v: true } } } },
    { id: ref('e2', 'edge'), src: ref('b'), dst: ref('a'), comps: ['std.spatial.Route'], props: { 'std.spatial.Route': { open: { t: 'bool', v: false } } } },
  ]
  const first = buildWorldGraphLayout(nodes, edges, { mode: 'force', labelFields: ['name'], edgeLabelField: 'open' })
  const second = buildWorldGraphLayout(nodes, edges, { mode: 'force', labelFields: ['name'], edgeLabelField: 'open' })
  assert.equal(first.nodes.length, 3)
  assert.equal(first.byKey.get(JSON.stringify({ id: { id: 'c', kind: 'node' }, origin: 'persistent', scope: 'main' })).label, '孤岛')
  assert.deepEqual(first.nodes.map(n => [n.x, n.y]), second.nodes.map(n => [n.x, n.y]))
  assert.notEqual(first.edges[0].curve, first.edges[1].curve)
  assert.equal(first.edges[0].label, 'open')
  assert.equal(first.edges[1].label, '¬open')

  const layered = buildWorldGraphLayout(nodes, edges, { mode: 'layered', labelFields: ['name'] })
  assert.equal(layered.nodes.length, 3)
  assert.ok(layered.nodes.every(n => Number.isFinite(n.x) && Number.isFinite(n.y)))
})
