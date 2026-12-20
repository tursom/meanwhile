import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'
import { parseMwDraft } from '../src/library/mwModel.ts'
import { buildActionBlock, buildFlowGraph, conditionToSentence, effectToSentence } from '../src/library/mwBlocks.ts'

test('builds deterministic event/action/reaction flow graph from nightbus', () => {
  const src = fs.readFileSync(new URL('../../packs/story/nightbus/blueprint.mw', import.meta.url), 'utf8')
  const draft = parseMwDraft(src)
  const graph = buildFlowGraph(draft)
  assert.ok(graph.nodes.some(n => n.kind === 'action' && n.name === 'InitStation'))
  assert.ok(graph.nodes.some(n => n.kind === 'event' && n.name === 'LinkScenes'))
  assert.ok(graph.nodes.some(n => n.kind === 'on' && n.name === 'LinkScenes'))
  assert.deepEqual(graph.nodes.find(n => n.kind === 'on' && n.name === 'LinkScenes')?.touches,
    ['std.spatial::Passage', 'std.spatial::Route'])
  assert.ok(graph.edges.some(e => e.kind === 'emit'))
  assert.ok(graph.edges.some(e => e.kind === 'trigger'))
})

test('buildActionBlock produces clean MW syntax and Chinese preview sentences', () => {
  const cond = { kind: 'has' as const, target: 'actor', component: 'Character', field: '', value: '' }
  const eff = { kind: 'set_field' as const, target: 'actor', component: 'Character', field: 'bio', value: '已出发', eventName: '' }
  assert.match(conditionToSentence(cond), /拥有卡片/)
  assert.match(effectToSentence(eff), /更新/)

  const block = buildActionBlock({
    name: 'MarkReady',
    label: '标记出发',
    summary: '把角色状态改为已出发。',
    permission: 'write',
    params: [{ name: 'actor', type: 'node' }],
    conditions: [cond],
    effects: [eff],
  })
  assert.equal(block.kind, 'action')
  assert.match(block.source, /action MarkReady\(actor: node\) requires write/)
  assert.match(block.source, /label: "标记出发"/)
  assert.match(block.source, /guard actor has Character/)
  assert.match(block.source, /set actor:Character\.bio = "已出发"/)
})
