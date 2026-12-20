import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'
import { parseMwDraft } from '../src/library/mwModel.ts'
import {
  inferColumnType,
  listIndexNames,
  parseViewBlock,
  serializeViewBlock,
} from '../src/library/mwView.ts'

test('parses and round-trips real nightbus views including guide labels and scan prefix', () => {
  const src = fs.readFileSync(new URL('../../packs/story/nightbus/blueprint.mw', import.meta.url), 'utf8')
  const draft = parseMwDraft(src)
  const indexes = listIndexNames(draft)
  assert.ok(indexes.includes('all_landmarks'))

  const worldMap = draft.rawBlocks.find(b => b.kind === 'view' && b.name === 'WorldMap')!
  const model = parseViewBlock(worldMap.source)
  assert.ok(model)
  assert.equal(model.name, 'WorldMap')
  assert.equal(model.label, '地标')
  assert.deepEqual(model.params, [{ name: 'ward', type: 'node' }])
  assert.deepEqual(model.scan, { index: 'all_landmarks', prefix: 'ward', limit: '256' })
  assert.equal(model.where, 'node has std.spatial::Scene')
  assert.ok(model.columns.length >= 2)
  assert.equal(model.columns[0].label, '节点')

  model.label = '驿站地标'
  const serialized = serializeViewBlock(model)
  assert.match(serialized, /label: "驿站地标"/)
  assert.match(serialized, /scan all_landmarks prefix \(ward\) limit 256/)
  assert.match(serialized, /project where node has std\.spatial::Scene/)
})

test('infers strong column types from expressions and local components', () => {
  const draft = parseMwDraft(`pack my.v @1\ncomponent Character on node { role: str, hp: int }\n`)
  assert.equal(inferColumnType('"你好"', draft), 'str')
  assert.equal(inferColumnType('node:Character.role', draft), 'str')
  assert.equal(inferColumnType('node:Character.hp', draft), 'int')
  assert.equal(inferColumnType('node:std.spatial::Passage.open', draft), 'bool')
  assert.equal(inferColumnType('node has Character', draft), 'bool')
  assert.equal(inferColumnType('node', draft), 'node')
})
