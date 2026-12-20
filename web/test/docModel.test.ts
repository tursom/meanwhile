import assert from 'node:assert/strict'
import test from 'node:test'
import {
  addDocPlace,
  addDocRoute,
  extractDocScene,
  forkBlueprintDoc,
  listInitActions,
  removeDocNode,
  setDocGuide,
  updateDocEntityField,
  updateDocPlace,
  updateDocRouteOpen,
} from '../src/library/docModel.ts'

test('extracts and losslessly edits blueprint/2 scene, routes, entities, and guide', () => {
  const doc = {
    format: 'meanwhile.blueprint/2',
    pack: { id: 'story.legacy', version: 1 },
    requires: [{ id: 'std.narrative', version: 1 }],
    components: {
      Place: { target: 'node', fields: { key: { type: 'str' }, name: { type: 'str' } } },
      Character: { target: 'node', fields: { role: { type: 'str' } } },
    },
    actions: {
      Start: {
        required_perm: 'write',
        body: [
          {
            op: 'create_node',
            bind: 'n0',
            id: '"scene_gate"',
            components: { 'std.spatial.Scene': { name: '"山门"' }, Place: { key: '"gate"', name: '"山门"' } },
          },
          {
            op: 'create_node',
            bind: 'n1',
            id: '"scene_hall"',
            components: { 'std.spatial.Scene': { name: '"大殿"' }, Place: { key: '"hall"', name: '"大殿"' } },
          },
          {
            op: 'create_node',
            bind: 'n2',
            id: '"char_lin"',
            components: { 'std.narrative.Speaker': { name: '"林晚"' }, Character: { role: '"弟子"' } },
          },
          {
            op: 'create_edge',
            bind: 'e0',
            id: '"route_gate_hall"',
            from: 'n0',
            to: 'n1',
            components: { 'std.spatial.Passage': { open: 'true' }, 'std.spatial.Route': { a: 'n0', b: 'n1', bidirectional: 'true' } },
          },
        ],
      },
    },
  }

  assert.deepEqual(listInitActions(doc), ['Start'])
  const scene = extractDocScene(doc, 'Start')
  assert.equal(scene.places.length, 2)
  assert.equal(scene.routes.length, 1)
  assert.equal(scene.entities.length, 1)
  assert.equal(scene.entities[0].label, '林晚')

  let next = setDocGuide(doc, { title: '山门旧事', rules: ['尊重选择'] })
  next = updateDocPlace(next, 'Start', 'n0', '傲雪山门')
  next = updateDocRouteOpen(next, 'Start', 'e0', false)
  next = addDocPlace(next, 'Start', '后山茶寮', 'tea')
  next = addDocRoute(next, 'Start', 'n1', 'n3', true)
  next = updateDocEntityField(next, 'Start', 'n2', 'Character', 'role', '内门弟子', 'str')

  const updated = extractDocScene(next, 'Start')
  assert.equal(updated.places.length, 3)
  assert.equal(updated.places[0].name, '傲雪山门')
  assert.equal(updated.routes.length, 2)
  assert.equal(updated.routes[0].open, false)
  assert.equal(updated.entities[0].components.Character.role, '"内门弟子"')

  const afterRemove = extractDocScene(removeDocNode(next, 'Start', 'n3'), 'Start')
  assert.equal(afterRemove.places.length, 2)
  assert.equal(afterRemove.routes.length, 1)

  const forked = forkBlueprintDoc(next, 'my.legacy', '我的改编')
  assert.deepEqual(forked.pack, { id: 'my.legacy', version: 1 })
  assert.equal((forked.guide as { title: string }).title, '我的改编')
})
