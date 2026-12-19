import test from 'node:test'
import assert from 'node:assert/strict'
import { choose, confirmation, currentChoices, makeDraft, matchesReceipt, selectionFor } from '../src/blueprints/model.ts'
import { matches } from '../src/cache.ts'

const lock = { revision: 42, lock_id: 'source', supported: true, undo_available: true,
  packages: [{ id: 'demo.food', version: 1, digest: 'old' }], roots: [] }
const add = { id: 'demo.cold', op: 'add', version: 1, digest: 'local', requires: [{ id: 'demo.food', version: 2 }] }
const upgrade = { id: 'demo.food', op: 'upgrade', version: 2, digest: 'new', requires: [] }
const resolve = { status: 'resolved', blockers: [], selection: 'selected', target_lock_id: 'target' }
const report = { status: 'ready', approval: 'proof', blockers: [], revision: lock.revision, effects: {},
  source_lock_id: 'source', target_lock_id: 'target', plan_digest: 'plan', result_digest: 'result', report_digest: 'report' }

test('draft pins the branch, source, linked versions, paths and typed parameters without accepting losses', () => {
  const migration = { ...choose(upgrade), path: '["step"]', migrations: '{"step":{"at":720,"reuse":false,"label":"米"}}' }
  const install = { ...choose(add), mode: 'selected', params: '{"temperature_c":-5}',
    entities: [{ scope: 'kitchen', kind: 'edge', id: 'rice', generation: '2' }] }
  const draft = makeDraft('试装', lock, [migration, install])
  assert.deepEqual(JSON.parse(JSON.stringify(draft)), { branch: '试装', expected_rev: 42, source_lock_id: 'source', request_id: draft.request_id,
    changes: [{ id: 'demo.food', op: 'upgrade', version: 2, candidate_digest: 'new' },
      { id: 'demo.cold', op: 'add', version: 1, candidate_digest: 'local' }],
    paths: { 'demo.food': ['step'] }, migration_params: { 'demo.food': { step: { at: 720, reuse: false, label: '米' } } },
    installation: [{ id: 'demo.cold', mode: 'selected', params: { temperature_c: -5 },
      entities: [{ scope: 'kitchen', kind: 'edge', id: 'rice', generation: 2 }] }], accepted_losses: [] })
  install.entities[0].generation = '4'
  assert.equal(draft.installation[0].entities[0].generation, 2)
  const rules = makeDraft('试装', lock, [{ ...install, mode: 'rules_only' }])
  assert.notEqual(rules.request_id, draft.request_id)
  assert.deepEqual(rules.installation, [{ id: add.id, mode: 'rules_only', params: {}, entities: [] }])
  assert.deepEqual(makeDraft('main', lock, [choose({ ...add, ...lock.packages[0] })]).installation, [])
  assert.deepEqual(makeDraft('main', lock, [{ ...install, mode: 'matching' }]).installation[0].entities, [])
})

test('migration and installation accept finite fractions and normalize negative zero', () => {
  const migration = { ...choose(upgrade), migrations: '{"step":{"scale":1.25,"offset":-0.0}}' }
  const install = { ...choose(add), mode: 'matching', params: '{"temperature_c":-5e-3}' }
  const draft = makeDraft('main', lock, [migration, install])
  assert.deepEqual(draft.migration_params[upgrade.id].step, { scale: 1.25, offset: 0 })
  assert.deepEqual(draft.installation[0].params, { temperature_c: -0.005 })
  assert.throws(() => makeDraft('main', lock, [{ ...install, params: '{"x":1e999}' }]))
})

test('malformed advanced values and duplicate package changes cannot reach a review', () => {
  for (const patch of [{ path: '[]' }, { path: '[1]' }, { migrations: 'null' }, { migrations: '{"x":{"n":9007199254740993}}' },
    { migrations: '{"x":{"n":[]}}' }, { mode: 'matching', params: '{' }, { mode: 'selected' },
    { mode: 'selected', entities: [{ scope: 'a', kind: 'node', id: 'b', generation: '' }] }]) {
    assert.throws(() => makeDraft('main', lock, [{ ...choose(add), ...patch }]))
  }
  assert.throws(() => makeDraft('main', lock, [choose(add), choose(add)]))
  assert.throws(() => makeDraft('main', lock, []))
  assert.throws(() => makeDraft('main', { ...lock, supported: false }, [choose(add)]))
})

test('cross-lock undo uses a single server-selected target, unrelated library edits keep exact selections', () => {
  const draft = makeDraft('side', lock, 'undo')
  assert.deepEqual(draft.changes, [{ op: 'undo_blueprint' }])
  assert.equal('installation' in draft, false)
  assert.throws(() => makeDraft('side', { ...lock, undo_available: false }, 'undo'))
  assert.equal(currentChoices([choose(add)], { candidates: [upgrade, add] }), true)
  const plan = { diff: { dependencies: [{ after: upgrade }] } }
  assert.equal(currentChoices([choose(add)], { candidates: [upgrade, add] }, plan), true)
  assert.equal(currentChoices([choose(add)], { candidates: [add] }, plan), false)
  for (const patch of [{ digest: 'different' }, { version: 2 }, { op: 'replace_same_version' }]) {
    assert.equal(currentChoices([choose(add)], { candidates: [{ ...add, ...patch }] }), false)
  }
})

test('blocked, partial, mismatched or unapproved responses never create a confirmable request', () => {
  const draft = makeDraft('main', lock, [choose(add)])
  for (const patch of [{ status: 'no_change' }, { status: 'blocked' }, { selection: null }, { blockers: ['stop'] }, { target_lock_id: null }]) {
    assert.equal(selectionFor({ ...resolve, ...patch }), undefined)
    assert.equal(confirmation(draft, { ...resolve, ...patch }, report), undefined)
  }
  for (const patch of [{ status: 'blocked' }, { approval: '' }, { revision: 43 }, { source_lock_id: 'other' }, { target_lock_id: 'other' },
    { blockers: ['stop'] }, { effects: null }, { plan_digest: '' }, { result_digest: '' }, { report_digest: '' }]) {
    assert.equal(confirmation(draft, resolve, { ...report, ...patch }), undefined)
  }
  const body = confirmation(draft, resolve, report)
  assert.equal(body.draft, draft)
  assert.deepEqual(body, { draft, selection: resolve.selection, approval: report.approval, confirm: true })
})

test('a replay may skip revision numbers but must match the approved report, locks and original request', () => {
  const draft = makeDraft('main', lock, [choose(add)])
  const approved = { body: confirmation(draft, resolve, report), target: report.target_lock_id, digest: report.report_digest }
  const receipt = { status: 'committed', revision: 63, branch: 'main', request_id: draft.request_id, replayed: true,
    source_lock_id: lock.lock_id, target_lock_id: report.target_lock_id, report_digest: report.report_digest }
  assert.equal(matchesReceipt(approved, receipt), true)
  for (const field of ['branch', 'request_id', 'source_lock_id', 'target_lock_id', 'report_digest']) {
    assert.equal(matchesReceipt(approved, { ...receipt, [field]: 'other' }), false)
  }
})

test('library events refresh candidates across branches, workspace events stay scoped', () => {
  const key = { resource: 'updates', workspace: 'w', branch: 'test', topics: ['library.packs', 'workspace.commit'] }
  assert.equal(matches(key, { topic: 'library.packs', workspace_id: '', branch: 'main' }), true)
  assert.equal(matches(key, { topic: 'workspace.commit', workspace_id: 'w', branch: 'main' }), false)
  assert.equal(matches(key, { topic: 'workspace.commit', workspace_id: 'w', branch: 'test' }), true)
})
