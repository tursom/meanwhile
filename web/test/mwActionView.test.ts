import assert from 'node:assert/strict'
import test from 'node:test'
import {
  parseActionVisual,
  updateActionEdgeOpen,
  updateActionGuideLabel,
  updateActionPatchStringField,
} from '../src/library/mwActionView.ts'

test('parses MW action with escaped JSON details, entities, edges, and emits', () => {
  const source = `action Start() requires write {
    guide { label: "照壁初遇" }
    create node as n0 id "scene_gate"
    patch n0:Place { details: "{\\"name\\":\\"山门\\",\\"environment\\":{\\"temperature\\":-1,\\"humidity\\":55}}", name: "山门", rank: 0 }
    patch n0:std.spatial::Scene { name: "山门" }
    create node as n1 id "scene_peak"
    patch n1:std.spatial::Scene { name: "峰顶" }
    create node as n2 id "char_lin"
    patch n2:std.narrative::Speaker { name: "林晚" }
    patch n2:Character { role: "弟子" }
    create edge from n0 to n1 as e0 id "route_gate_peak"
    patch e0:std.spatial::Passage { open: false }
    patch e0:std.spatial::Route { a: n0, b: n1, bidirectional: true }
    emit Ready { target: n0 }
}`

  const parsed = parseActionVisual(source)
  assert.ok(parsed)
  assert.equal(parsed.name, 'Start')
  assert.equal(parsed.label, '照壁初遇')
  assert.equal(parsed.entities.length, 3)
  assert.equal(parsed.entities[0].category, 'place')
  assert.equal(parsed.entities[0].name, '山门')
  assert.equal(parsed.entities[2].category, 'character')
  assert.equal(parsed.entities[2].name, '林晚')
  const detailsField = parsed.entities[0].patches[0].fields.find(f => f.key === 'details')
  assert.ok(detailsField?.decodedJson)
  assert.equal((detailsField.decodedJson as { environment: { temperature: number } }).environment.temperature, -1)
  assert.equal(parsed.edges.length, 1)
  assert.equal(parsed.edges[0].fromName, '山门')
  assert.equal(parsed.edges[0].toName, '峰顶')
  assert.equal(parsed.edges[0].open, false)
  assert.equal(parsed.emits.length, 1)

  const renamed = updateActionGuideLabel(source, '山门开局')
  assert.match(renamed, /label: "山门开局"/)
  const renamedPlace = updateActionPatchStringField(renamed, 'n0', 'std.spatial::Scene', 'name', '傲雪山门')
  assert.match(renamedPlace, /patch n0:std\.spatial::Scene \{ name: "傲雪山门" \}/)
  const opened = updateActionEdgeOpen(renamedPlace, 'e0', true)
  assert.match(opened, /patch e0:std\.spatial::Passage \{ open: true \}/)
})
