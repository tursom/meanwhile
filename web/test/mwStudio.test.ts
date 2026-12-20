import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'
import { createBlankDraft, parseMwDraft } from '../src/library/mwModel.ts'
import {
  createStarterStudioYaml,
  forkStudioYaml,
  parseStudioPreview,
  suggestFocusNodes,
} from '../src/library/mwStudio.ts'

test('parses real nightbus studio.yaml and cross-checks references', () => {
  const mw = fs.readFileSync(new URL('../../packs/story/nightbus/blueprint.mw', import.meta.url), 'utf8')
  const yaml = fs.readFileSync(new URL('../../packs/story/nightbus/studio.yaml', import.meta.url), 'utf8')
  const draft = parseMwDraft(mw)
  const preview = parseStudioPreview(yaml, draft)
  assert.ok(preview)
  assert.equal(preview.parseError, undefined)
  assert.equal(preview.id, 'story.nightbus')
  assert.equal(preview.pages.length, 3)
  assert.deepEqual(preview.warnings, [])
  assert.deepEqual(suggestFocusNodes(draft), ['ward', 'passenger'])
})

test('top-level entities expose one Initialize operation in Studio', () => {
  const draft = parseMwDraft(`pack my.map @1
node room {}
edge loop from room to room { Route {} }
action Build() requires write { node extra { Name { label: "Extra" } } }
`)
  const preview = parseStudioPreview(createStarterStudioYaml(draft), draft)!
  assert.deepEqual(preview.warnings, [])
  assert.deepEqual(preview.pages[0].toolbar.map(b => [b.op, b.label]), [
    ['my.map.Initialize', 'Initialize'], ['my.map.Build', 'Build'],
  ])
})

test('forkStudioYaml rewrites package id and self-ops while preserving std.spatial ops', () => {
  const yaml = fs.readFileSync(new URL('../../packs/story/nightbus/studio.yaml', import.meta.url), 'utf8')
  const forked = forkStudioYaml(yaml, 'story.nightbus', 'my.nightbus')
  assert.ok(forked)
  assert.match(forked, /^id: my\.nightbus$/m)
  assert.match(forked, /match_packs: \[my\.nightbus\]/)
  assert.match(forked, /op: my\.nightbus\.InitStation/)
  assert.match(forked, /op: std\.spatial\.Open/)
  assert.doesNotMatch(forked, /story\.nightbus/)
})

test('createStarterStudioYaml generates valid previewable YAML for a blank pack', () => {
  const draft = createBlankDraft('my.demo', '演示世界')
  draft.rawBlocks.push({
    id: 'action:Start:0',
    kind: 'action',
    name: 'Start',
    preview: 'action Start()',
    source: 'action Start() requires write { guide { label: "开始" } }',
  })
  const yaml = createStarterStudioYaml(draft)
  const preview = parseStudioPreview(yaml, draft)
  assert.ok(preview)
  assert.equal(preview.parseError, undefined)
  assert.equal(preview.pages[0].title, '演示世界')
  assert.equal(preview.pages[0].toolbar[0].label, '开始')
  assert.deepEqual(preview.warnings, [])
})
