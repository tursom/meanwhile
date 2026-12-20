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
  assert.ok(linkBlock.steps.some(s => s.kind === 'patch'))

  const expand = draft.rawBlocks.find(b => b.name === 'ExpandPlace')!
  const expandBlock = parseLogicBlock(expand.source)!
  assert.ok(expandBlock.steps.some(s => s.kind === 'create_node'))
  const cnIdx = expandBlock.steps.findIndex(s => s.kind === 'create_node')
  assert.ok(collectAvailableVars(expandBlock, draft, cnIdx + 1).includes('place'))
  assert.match(serializeLogicBlock(expandBlock), /create node as place id place_id/)
})
