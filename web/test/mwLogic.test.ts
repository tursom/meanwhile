import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'
import { parseMwDraft } from '../src/library/mwModel.ts'
import {
  checkStepOrderWarnings,
  collectAvailableVars,
  isBulkInitAction,
  parseLogicBlock,
  serializeLogicBlock,
  summarizeLogicStep,
} from '../src/library/mwLogic.ts'

test('parses and round-trips action with guard, let random, set, patch, emit, and order warnings', () => {
  const source = `action RollCheck(actor: node) requires write {
    guide { label: "掷骰检定" summary: "随机决定结果。" }
    guard actor has Character and len(actor) > 0
    let roll = random(1, 100)
    set actor:Character.bio = "已检定"
    patch actor:Character { role: "勇者" }
    emit Checked { actor: actor, score: roll }
}`
  const block = parseLogicBlock(source)
  assert.ok(block)
  assert.equal(block.blockKind, 'action')
  assert.equal(block.name, 'RollCheck')
  assert.equal(block.label, '掷骰检定')
  assert.equal(block.steps.length, 5)
  assert.equal(block.steps[0].kind, 'guard')
  assert.equal(block.steps[1].kind, 'let_random')
  assert.equal(block.steps[2].kind, 'set')
  assert.equal(block.steps[3].kind, 'patch')
  assert.equal(block.steps[4].kind, 'emit')
  assert.match(summarizeLogicStep(block.steps[1]), /从 1 到 100 随机/)

  const draft = parseMwDraft(`pack my.test @1\ncomponent Character on node { bio: str, role: str }\nevent Checked(actor: node, score: int)\n${source}\n`)
  const varsBeforeEmit = collectAvailableVars(block, draft, 4)
  assert.deepEqual(varsBeforeEmit, ['actor', 'roll'])
  assert.equal(checkStepOrderWarnings(block).size, 0)

  // Move emit before let_random and verify gentle Chinese warning fires.
  const swapped = {
    ...block,
    steps: [block.steps[0], block.steps[4], block.steps[1], block.steps[2], block.steps[3]],
  }
  const warnings = checkStepOrderWarnings(swapped)
  assert.equal(warnings.size, 1)
  assert.match([...warnings.values()][0], /roll/)

  const roundtrip = serializeLogicBlock(block)
  assert.match(roundtrip, /let roll = random\(1, 100\)/)
  assert.match(roundtrip, /guard actor has Character and len\(actor\) > 0/)
  assert.match(roundtrip, /emit Checked \{ actor, score: roll \}/)
})

test('parses real nightbus WakePassenger and LinkScenes reaction, and detects bulk init', () => {
  const src = fs.readFileSync(new URL('../../packs/story/nightbus/blueprint.mw', import.meta.url), 'utf8')
  const draft = parseMwDraft(src)
  const init = draft.rawBlocks.find(b => b.name === 'InitStation')!
  assert.equal(isBulkInitAction(init.source), true)

  const wake = draft.rawBlocks.find(b => b.name === 'WakePassenger')!
  assert.equal(isBulkInitAction(wake.source), false)
  const wakeBlock = parseLogicBlock(wake.source)
  assert.ok(wakeBlock)
  assert.equal(wakeBlock.label, '登记乘客')
  assert.ok(wakeBlock.steps.some(s => s.kind === 'guard'))
  assert.ok(wakeBlock.steps.some(s => s.kind === 'patch'))

  const linkOn = draft.rawBlocks.find(b => b.kind === 'on' && b.name === 'LinkScenes')!
  const linkBlock = parseLogicBlock(linkOn.source)
  assert.ok(linkBlock)
  assert.equal(linkBlock.blockKind, 'on')
  assert.equal(linkBlock.steps[0].kind, 'create_edge')
  assert.deepEqual(collectAvailableVars(linkBlock, draft, 1), ['event.a', 'event.b', 'event.route_id', 'event.open', 'door'])
  assert.match(serializeLogicBlock(linkBlock), /edge door from event\.a to event\.b id event\.route_id \{\s+std\.spatial::Passage \{ open: event\.open \}/)

  const expand = draft.rawBlocks.find(b => b.name === 'ExpandPlace')!
  const expandBlock = parseLogicBlock(expand.source)!
  assert.ok(expandBlock.steps.some(s => s.kind === 'create_node'))
  const cnIdx = expandBlock.steps.findIndex(s => s.kind === 'create_node')
  assert.ok(collectAvailableVars(expandBlock, draft, cnIdx + 1).includes('place'))
  assert.match(serializeLogicBlock(expandBlock), /node place id place_id \{ std\.spatial::Scene \{ name \} \}/)
})

test('keeps entity initializers atomic, with implicit IDs and independent writes', () => {
  const source = `action Build(origin: node, key: str) requires write {
    node empty {}
    node room id make_id(key, "{ to id ") {
        // Keep } in comments and strings.
        Name { label: format(key, "}") } Flag {}
    }
    edge door from origin:Owner.room to resolve(room, " id ") { E {} }
    patch empty:Name { label: key }
    set door:E.open = true
}`
  const block = parseLogicBlock(source)!
  assert.deepEqual(block.steps.map(s => s.kind), ['create_node', 'create_node', 'create_edge', 'patch', 'set'])
  assert.match(summarizeLogicStep(block.steps[0]), /编号 empty/)
  assert.equal(isBulkInitAction(source), true)
  assert.equal(serializeLogicBlock(block), source)
  const edge = block.steps[2]
  assert.equal(edge.kind, 'create_edge')
  assert.equal(edge.from, 'origin:Owner.room')
  assert.equal(edge.to, 'resolve(room, " id ")')
  edge.bind = 'exit'
  assert.match(summarizeLogicStep(edge), /编号 exit/)
  assert.equal(collectAvailableVars(block, parseMwDraft('pack demo @1'), 3).at(-1), 'exit')
  assert.equal(parseLogicBlock('on Go { edge door from event.a to event.b {} }')!.steps[0].kind, 'raw')
})

test('preserves reaction conditions and comments around entity and patch records', () => {
  const source = `// Build links
on Link when event.tag == "{" {
    node room id event.key { Name { label: event.tag } }
    edge door from event.origin to room { Passage { open: event.open } }
    patch room:Name {
        label: "Room" // keep this note
    }
}`
  const block = parseLogicBlock(source)!
  assert.equal(block.steps[0].kind, 'create_node')
  assert.equal(block.steps[1].kind, 'create_edge')
  assert.equal(serializeLogicBlock(block), source)
})
