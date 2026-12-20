import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'
import { createBlankDraft, parseMwDraft, serializeMwDraft } from '../src/library/mwModel.ts'
import { applySceneMap, enableStarterSceneMap, extractSceneMap, layoutScenePlaces } from '../src/library/mwScene.ts'

test('extracts and updates places and routes on real story.nightbus without losing extra statements', () => {
  const src = fs.readFileSync(new URL('../../packs/story/nightbus/blueprint.mw', import.meta.url), 'utf8')
  const draft = parseMwDraft(src)
  const map = extractSceneMap(draft)
  assert.ok(map)
  assert.equal(map.actionName, 'InitStation')
  assert.equal(map.rootParam, 'ward')
  assert.equal(map.places.length, 7)
  assert.equal(map.routes.length, 7)
  assert.equal(map.routes[0].routeId, 'sliding')
  assert.equal(map.routes[0].open, false)

  // Toggle the sliding door open and add a new room.
  map.routes[0].open = true
  map.places.push({ id: 'tea_room', name: '山茶歇室', note: '靠窗有热茶' })
  map.routes.push({ a: 'hall', b: 'tea_room', routeId: 'tea_door', open: true, linkEvent: 'LinkScenes' })

  const updated = applySceneMap(draft, map)
  const text = serializeMwDraft(updated)
  assert.match(text, /create node as tea_room id "tea_room"/)
  assert.match(text, /patch tea_room:std\.spatial::Scene \{ name: "山茶歇室" \}/)
  assert.match(text, /emit LinkScenes \{ a: ward, b: hall, route_id: "sliding", open: true \}/)
  assert.match(text, /patch nursery:SeedTray \{\}/)
  assert.match(text, /create node as beacon_violet id "beacon_violet"/)

  const layout = layoutScenePlaces(map.places)
  assert.equal(layout.size, 8)
})

test('enableStarterSceneMap adds std.spatial, LinkScenes and InitWorld to a blank draft', () => {
  const blank = createBlankDraft('my.town', '小镇')
  assert.equal(extractSceneMap(blank), null)
  const withMap = enableStarterSceneMap(blank)
  assert.ok(withMap.uses.some(u => u.id === 'std.spatial'))
  const map = extractSceneMap(withMap)
  assert.ok(map)
  assert.equal(map.places.length, 2)
  assert.equal(map.routes.length, 1)
})
