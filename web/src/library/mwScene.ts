import type { MwDraft, MwRawBlock } from './mwModel.ts'
import { blockStatements, componentRecords, parseEntity } from './mwEntity.ts'

export interface ScenePlace {
  /** Local MW variable / entity id (e.g. "ward", "hall"). */
  id: string
  /** Display name stored in std.spatial::Scene.name. */
  name: string
  /** Optional landmark note stored in Landmark.note. */
  note: string
  isRoot?: boolean
}

export interface SceneRoute {
  a: string
  b: string
  routeId: string
  open: boolean
  /** Event name used when emitting the route (defaults to "LinkScenes"). */
  linkEvent: string
  sourceIndex?: number
}

export interface SceneMap {
  blockId: string
  actionName: string
  rootParam: string
  hasLandmark: boolean
  hasSpatialUse: boolean
  linkEvent: string
  places: ScenePlace[]
  routes: SceneRoute[]
  /** Other statements shown in the map's source preview. */
  extraBodyLines: string[]
}

const EMIT_ROUTE_RE = /^emit\s+([\p{L}_][\p{L}\p{N}_]*)\s*\{\s*a\s*:\s*([\p{L}_][\p{L}\p{N}_]*)\s*,\s*b\s*:\s*([\p{L}_][\p{L}\p{N}_]*)\s*,\s*route_id\s*:\s*"((?:\\.|[^"\\])*)"\s*,\s*open\s*:\s*(true|false)\s*,?\s*\}$/u

function unesc(s: string): string {
  try { return JSON.parse(`"${s}"`) as string } catch { return s }
}

function esc(s: string): string {
  return JSON.stringify(s)
}

function scanScene(source: string) {
  const body = blockStatements(source)
  if (!body) return null
  const names = new Map<string, { value: string; start: number }>()
  const notes = new Map<string, { value: string; start: number }>()
  const routes: SceneRoute[] = []
  const routeIndices = new Map<number, number>()
  const owned = new Map<number, string>()
  for (const { text, start } of body.statements) {
    const entity = parseEntity(text)
    if (entity?.kind === 'create_node') owned.set(start, entity.bind)
    for (const record of componentRecords(text, entity)) {
      const scene = /^(?:std\.spatial::)?Scene$/.test(record.component)
      if (!scene && record.component !== 'Landmark') continue
      const field = record.fields.find(f => f.key === (scene ? 'name' : 'note'))
      if (!field || !/^"(?:\\.|[^"\\])*"$/.test(field.value)) continue
      const fields = scene ? names : notes
      fields.set(record.target, { value: field.value, start: start + field.start })
      owned.set(start, record.target)
    }
    const emitM = text.match(EMIT_ROUTE_RE)
    if (emitM) {
      routeIndices.set(start, routes.length)
      routes.push({
        sourceIndex: routes.length,
        linkEvent: emitM[1],
        a: emitM[2],
        b: emitM[3],
        routeId: unesc(emitM[4]),
        open: emitM[5] === 'true',
      })
    }
  }
  const extraBodyLines = body.statements.filter(({ text, start }) => {
    const id = owned.get(start)
    return !(id && names.has(id)) && !routeIndices.has(start) && !/^(guide|guard)\b/.test(text)
  }).map(s => s.text)
  return { ...body, owned, names, notes, routes, routeIndices, extraBodyLines }
}

export function extractSceneMap(draft: MwDraft): SceneMap | null {
  for (const block of draft.rawBlocks) {
    if (block.kind !== 'action' || !/requires\s+author\b/.test(block.source)) continue
    const scene = scanScene(block.source)
    if (!scene?.names.size) continue
    const rootParam = block.source.match(/action\s+[\p{L}_][\p{L}\p{N}_]*\s*\(\s*([\p{L}_][\p{L}\p{N}_]*)\s*:\s*node/u)?.[1] ?? 'root'
    return {
      blockId: block.id,
      actionName: block.name,
      rootParam,
      hasLandmark: draft.components.some(c => c.name === 'Landmark'),
      hasSpatialUse: draft.uses.some(u => u.id === 'std.spatial'),
      linkEvent: scene.routes[0]?.linkEvent ?? 'LinkScenes',
      places: [...scene.names].map(([id, field]) => ({
        id, isRoot: id === rootParam, name: unesc(field.value.slice(1, -1)),
        note: unesc(scene.notes.get(id)?.value.slice(1, -1) ?? ''),
      })),
      routes: scene.routes,
      extraBodyLines: scene.extraBodyLines,
    }
  }
  return null
}

export function applySceneMap(draft: MwDraft, map: SceneMap): MwDraft {
  const source = draft.rawBlocks.find(b => b.id === map.blockId)?.source
  const scene = source && scanScene(source)
  if (!scene) return draft
  // Edit literals in place: moving a creation can break references in IDs or initializers.
  const edits: Array<{ start: number; length: number; text: string }> = []
  const additions: string[] = []
  const update = (field: { start: number; value: string }, value: string) => {
    if (unesc(field.value.slice(1, -1)) !== value) edits.push({ start: field.start, length: field.value.length, text: esc(value) })
  }
  for (const place of map.places) {
    const name = scene.names.get(place.id)
    const note = scene.notes.get(place.id)
    const landmark = `Landmark { root: ${map.rootParam}, note: ${esc(place.note)} }`
    if (name) {
      update(name, place.name)
      if (note) update(note, place.note)
      else if (map.hasLandmark && place.note) additions.push(`patch ${place.id}:${landmark}`)
    } else {
      additions.push(`node ${place.id} { std.spatial::Scene { name: ${esc(place.name)} }${map.hasLandmark ? ` ${landmark}` : ''} }`)
    }
  }
  const routeText = (r: SceneRoute) => `emit ${r.linkEvent || map.linkEvent} { a: ${r.a}, b: ${r.b}, route_id: ${esc(r.routeId)}, open: ${r.open} }`
  const places = new Set(map.places.map(p => p.id))
  const routes = new Map(map.routes.map(r => [r.sourceIndex, r]))
  for (const { start, text } of scene.statements) {
    const id = scene.owned.get(start)
    if (id && scene.names.has(id) && !places.has(id)) edits.push({ start, length: text.length, text: '' })
    const index = scene.routeIndices.get(start)
    if (index !== undefined) {
      const original = scene.routes[index]
      const route = routes.get(index)
      if (!route || routeText(original) !== routeText(route)) {
        edits.push({ start, length: text.length, text: route ? routeText(route) : '' })
      }
    }
  }
  for (const route of map.routes) {
    if (route.sourceIndex === undefined) additions.push(routeText(route))
  }
  if (additions.length) edits.push({ start: scene.close, length: 0, text: `\n    ${additions.join('\n    ')}\n` })
  let updatedSource = source
  for (const { start, length, text } of edits.sort((a, b) => b.start - a.start)) {
    updatedSource = updatedSource.slice(0, start) + text + updatedSource.slice(start + length)
  }

  return {
    ...draft,
    rawBlocks: draft.rawBlocks.map(b => (b.id === map.blockId ? { ...b, source: updatedSource } : b)),
  }
}

/** Enable a starter spatial map on a blank pack that doesn't have one yet. */
export function enableStarterSceneMap(draft: MwDraft): MwDraft {
  const uses = draft.uses.some(u => u.id === 'std.spatial')
    ? draft.uses
    : [...draft.uses, { id: 'std.spatial', version: 1 }]

  const hasLinkEvent = draft.rawBlocks.some(b => b.kind === 'event' && b.name === 'LinkScenes')
  const hasLinkOn = draft.rawBlocks.some(b => b.kind === 'on' && b.name === 'LinkScenes')

  const extraBlocks: MwRawBlock[] = []
  if (!hasLinkEvent) {
    extraBlocks.push({
      id: `event:LinkScenes:${Date.now()}`,
      kind: 'event',
      name: 'LinkScenes',
      preview: 'event LinkScenes(a: node, b: node, route_id: str, open: bool)',
      source: 'event LinkScenes(a: node, b: node, route_id: str, open: bool)',
    })
  }
  if (!hasLinkOn) {
    extraBlocks.push({
      id: `on:LinkScenes:${Date.now() + 1}`,
      kind: 'on',
      name: 'LinkScenes',
      preview: 'on LinkScenes { ... }',
      source: `on LinkScenes {
    edge door from event.a to event.b id event.route_id {
        std.spatial::Passage { open: event.open }
        std.spatial::Route { a: event.a, b: event.b, bidirectional: true }
    }
}`,
    })
  }

  const initAction: MwRawBlock = {
    id: `action:InitWorld:${Date.now() + 2}`,
    kind: 'action',
    name: 'InitWorld',
    preview: 'action InitWorld(root: node) requires author { ... }',
    source: `action InitWorld(root: node) requires author {
    guide {
        label: "开局布置"
        summary: "建立初始地点与通路。"
    }
    guard root lacks std.spatial::Scene
    patch root:std.spatial::Scene { name: "起点房间" }
    node plaza { std.spatial::Scene { name: "广场" } }

    emit LinkScenes { a: root, b: plaza, route_id: "front_door", open: true }
}`,
  }

  return {
    ...draft,
    uses,
    rawBlocks: [...extraBlocks, initAction, ...draft.rawBlocks],
  }
}

export interface NodePosition {
  id: string
  x: number
  y: number
}

/** Deterministic, readable SVG layout placing root centrally or in a balanced ring. */
export function layoutScenePlaces(places: ScenePlace[], width = 620, height = 360): Map<string, NodePosition> {
  const positions = new Map<string, NodePosition>()
  if (places.length === 0) return positions
  const cx = width / 2
  const cy = height / 2
  if (places.length === 1) {
    positions.set(places[0].id, { id: places[0].id, x: cx, y: cy })
    return positions
  }
  const rx = Math.max(120, Math.min(220, width * 0.36))
  const ry = Math.max(85, Math.min(130, height * 0.34))
  places.forEach((place, idx) => {
    const angle = -Math.PI / 2 + (idx / places.length) * Math.PI * 2
    positions.set(place.id, {
      id: place.id,
      x: Math.round(cx + Math.cos(angle) * rx),
      y: Math.round(cy + Math.sin(angle) * ry),
    })
  })
  return positions
}

export function sanitizeIdent(raw: string, fallback = 'place'): string {
  const cleaned = raw.trim().toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '')
  if (!cleaned) return fallback
  return /^[a-z_]/.test(cleaned) ? cleaned : `p_${cleaned}`
}
