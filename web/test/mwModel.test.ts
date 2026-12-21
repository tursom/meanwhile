import assert from 'node:assert/strict'
import test from 'node:test'
import {
  createBlankDraft,
  forkDraft,
  isProtectedPackId,
  parseMwDraft,
  serializeMwDraft,
  suggestForkId,
  validateNewPackId,
} from '../src/library/mwModel.ts'

test('round-trips guide, components, and preserves unknown declarations verbatim', () => {
  const source = `pack story.sample @1
use std.spatial @1

guide {
    title: "雾港测试"
    role: "带领玩家探索。"
    rules: [
        "先描摹环境。",
        "不要替玩家选择。",
    ]
    focus: { actor: node default "player" }
    note when actor lacks std.spatial::Scene: "尚未初始化。"
}

component Card on node requires std.spatial::Spatial {
    name: str = "",
    hp: int = 10,
    check HpRange: hp >= 0 and hp <= 100
    check HasName: len(name) > 0
}

event Arrived(actor: node)
on Arrived {
    set event.actor:Card.name = "已抵达"
}
`
  const draft = parseMwDraft(source)
  assert.equal(draft.packId, 'story.sample')
  assert.equal(draft.version, 1)
  assert.deepEqual(draft.uses, [{ id: 'std.spatial', version: 1 }])
  assert.equal(draft.guide.title, '雾港测试')
  assert.equal(draft.guide.rules.length, 2)
  assert.equal(draft.guide.notes.length, 1)
  assert.deepEqual(draft.guide.rawRest, ['focus: { actor: node default "player" }'])
  assert.equal(draft.components.length, 1)
  assert.equal(draft.components[0].requires, 'std.spatial::Spatial')
  assert.equal(draft.components[0].fields.length, 2)
  assert.equal(draft.components[0].fields[1].defaultVal, '10')
  assert.match(draft.components[0].checks!, /check HpRange: hp >= 0 and hp <= 100/)
  draft.components[0].fields.push({ name: 'active', type: 'bool' })
  assert.equal(draft.rawBlocks.length, 2)
  assert.equal(draft.rawBlocks[0].kind, 'event')
  assert.equal(draft.rawBlocks[1].kind, 'on')

  const serialized = serializeMwDraft(draft)
  assert.match(serialized, /pack story\.sample @1/)
  assert.match(serialized, /active: bool,\s+check HpRange:/)
  assert.equal(parseMwDraft(serialized).components[0].checks, draft.components[0].checks)
  assert.match(serialized, /focus: \{ actor: node default "player" \}/)
  assert.match(serialized, /on Arrived \{/)
  assert.match(serialized, /set event\.actor:Card\.name = "已抵达"/)
})

test('round-trips top-level entity declarations in execution order without a wrapper', () => {
  const source = `pack my.map @1

node start {}

node finish id "room{2}"
{
    Name { label: "Finish" } Next { room: start }
}

edge path from start to finish { Route {} }

node tail {}
`
  const draft = parseMwDraft(source)
  assert.deepEqual(draft.rawBlocks.map(b => [b.kind, b.name]), [
    ['node', 'start'], ['node', 'finish'], ['edge', 'path'], ['node', 'tail'],
  ])
  assert.equal(serializeMwDraft(draft), source)
})

test('forkDraft rewrites pack id and self-references while keeping external deps', () => {
  const draft = parseMwDraft(`pack story.night @2
use std.spatial @1
component Badge on node {}
action Ping(x: node) requires write {
    guide { alias: "ping" label: "打招呼" }
    guard x has story.night::Badge and x has std.spatial::Spatial
}
`)
  const forked = forkDraft(draft, 'my.night', '我的夜车')
  assert.equal(forked.packId, 'my.night')
  assert.equal(forked.version, 1)
  assert.equal(forked.guide.title, '我的夜车')
  assert.deepEqual(forked.uses, [{ id: 'std.spatial', version: 1 }])
  assert.match(forked.rawBlocks[0].source, /my\.night::Badge/)
  assert.match(forked.rawBlocks[0].source, /std\.spatial::Spatial/)
  assert.doesNotMatch(forked.rawBlocks[0].source, /alias:\s*"ping"/)
  assert.match(forked.rawBlocks[0].source, /label:\s*"打招呼"/)
})

test('validates protected prefixes and suggests fork ids', () => {
  assert.equal(isProtectedPackId('std.inventory'), true)
  assert.equal(isProtectedPackId('story.nightbus'), true)
  assert.equal(isProtectedPackId('my.nightbus'), false)
  assert.equal(suggestForkId('story.nightbus'), 'my.nightbus')
  assert.equal(suggestForkId('story.nightbus', new Set(['my.nightbus'])), 'my.nightbus_2')
  assert.match(validateNewPackId('std.hack') ?? '', /保留前缀/)
  assert.equal(validateNewPackId('my.ok_pack', new Set(['my.taken'])), null)
  assert.match(validateNewPackId('my.taken', new Set(['my.taken'])) ?? '', /同名/)
})

test('createBlankDraft serializes cleanly', () => {
  const text = serializeMwDraft(createBlankDraft('my.first', '第一段故事'))
  assert.match(text, /pack my\.first @1/)
  assert.match(text, /title: "第一段故事"/)
  assert.match(text, /component Character on node/)
})
