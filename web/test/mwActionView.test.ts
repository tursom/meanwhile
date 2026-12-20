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
    node n0 id "scene_gate" {
        Place { details: "{\\"name\\":\\"山门\\",\\"environment\\":{\\"temperature\\":-1,\\"humidity\\":55}}", name: "山门", rank: 0 }
        std.spatial::Scene { name: "山门" }
    }
    node n1 { std.spatial::Scene { name: "峰顶" } }
    node n2 id "char_lin" { std.narrative::Speaker { name: "林晚" } }
    patch n2:Character { role: "弟子" }
    edge e0 from n0 to n1 id "route_gate_peak" {
        std.spatial::Passage { open: false }
        std.spatial::Route { a: n0, b: n1, bidirectional: true }
    }
    emit Ready { target: n0 }
}`

  const parsed = parseActionVisual(source)
  assert.ok(parsed)
  assert.equal(parsed.name, 'Start')
  assert.equal(parsed.label, '照壁初遇')
  assert.equal(parsed.entities.length, 3)
  assert.equal(parsed.entities[0].id, 'scene_gate')
  assert.equal(parsed.entities[1].id, 'n1')
  assert.equal(parsed.entities[0].category, 'place')
  assert.equal(parsed.entities[0].name, '山门')
  assert.equal(parsed.entities[2].category, 'character')
  assert.equal(parsed.entities[2].name, '林晚')
  assert.equal(parsed.entities[2].patches[1].component, 'Character')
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
  assert.match(renamedPlace, /std\.spatial::Scene \{ name: "傲雪山门" \}/)
  const opened = updateActionEdgeOpen(renamedPlace, 'e0', true)
  assert.match(opened, /std\.spatial::Passage \{ open: true \}/)
})

test('limits edits to the selected initial or patched field', () => {
  const source = `action Build() requires write {
    node a { Name { label: "A" } Other { label: "}" } }
    node b {}
    edge door from a to b { Passage { open: true } }
    patch a:Name {
        label: "B" // keep the comment, including }
    }
    patch door:Passage { open: false }
}`
  const parsed = parseActionVisual(source)!
  assert.equal(parsed.entities[1].id, 'b')
  assert.equal(parsed.edges[0].id, 'door')
  assert.equal(parsed.edges[0].open, false)
  const field = parsed.entities[0].patches[2].fields[0]
  assert.equal(updateActionPatchStringField(source, 'a', 'Name', 'label', '$1', field.start), source.replace('"B"', '"$1"'))
  assert.equal(updateActionEdgeOpen(source, 'door', true), source.replace('open: false', 'open: true'))
  assert.equal(updateActionGuideLabel(source, 'Start'), source.replace('write {', 'write {\n    guide { label: "Start" }'))
})
