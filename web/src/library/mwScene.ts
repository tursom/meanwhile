import type { MwDraft, MwRawBlock } from './mwModel.ts'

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
  /** Header / guard / guide / extra statements kept verbatim on save. */
  headerLines: string[]
  extraBodyLines: string[]
}

const CREATE_NODE_RE = /^create\s+node\s+as\s+([\p{L}_][\p{L}\p{N}_]*)\s+id\s+"([^"]+)"$/u
const PATCH_SCENE_RE = /^patch\s+([\p{L}_][\p{L}\p{N}_]*):(?:[A-Za-z0-9_.]+::)?Scene\s*\{\s*name\s*:\s*"((?:\\.|[^"\\])*)"\s*,?\s*\}$/u
const PATCH_LANDMARK_RE = /^patch\s+([\p{L}_][\p{L}\p{N}_]*):Landmark\s*\{\s*root\s*:\s*([\p{L}_][\p{L}\p{N}_]*)\s*,\s*note\s*:\s*"((?:\\.|[^"\\])*)"\s*,?\s*\}$/u
const EMIT_ROUTE_RE = /^emit\s+([\p{L}_][\p{L}\p{N}_]*)\s*\{\s*a\s*:\s*([\p{L}_][\p{L}\p{N}_]*)\s*,\s*b\s*:\s*([\p{L}_][\p{L}\p{N}_]*)\s*,\s*route_id\s*:\s*"((?:\\.|[^"\\])*)"\s*,\s*open\s*:\s*(true|false)\s*,?\s*\}$/u

function unesc(s: string): string {
  try { return JSON.parse(`"${s}"`) as string } catch { return s }
}

function esc(s: string): string {
  return JSON.stringify(s)
}

function splitActionLines(source: string): { header: string[]; body: string[]; trailingComments: string[] } | null {
  const openIdx = source.indexOf('{')
  const closeIdx = source.lastIndexOf('}')
  if (openIdx === -1 || closeIdx <= openIdx) return null
  const headPart = source.slice(0, openIdx + 1)
  const inner = source.slice(openIdx + 1, closeIdx)
  const lines = inner.split(/\r?\n/)
  const headerLines = headPart.split(/\r?\n/)
  const body: string[] = []
  let i = 0
  // Keep leading guide { ... } and guard lines in header verbatim.
  let inGuide = false
  let guideDepth = 0
  while (i < lines.length) {
    const raw = lines[i]
    const trimmed = raw.trim()
    if (!trimmed) { i += 1; continue }
    if (inGuide) {
      headerLines.push(raw)
      guideDepth += (trimmed.match(/\{/g) ?? []).length
      guideDepth -= (trimmed.match(/\}/g) ?? []).length
      if (guideDepth <= 0) inGuide = false
      i += 1
      continue
    }
    if (/^guide\s*\{/.test(trimmed)) {
      inGuide = true
      guideDepth = (trimmed.match(/\{/g) ?? []).length - (trimmed.match(/\}/g) ?? []).length
      headerLines.push(raw)
      if (guideDepth <= 0) inGuide = false
      i += 1
      continue
    }
    if (/^guard\b/.test(trimmed)) {
      headerLines.push(raw)
      i += 1
      continue
    }
    break
  }
  for (; i < lines.length; i += 1) body.push(lines[i])
  return { header: headerLines, body, trailingComments: [] }
}

/** Collect multi-line statements cleanly while keeping comment/blank lines as extra lines. */
function groupStatements(lines: string[]): string[] {
  const out: string[] = []
  let buf = ''
  let depth = 0
  for (const line of lines) {
    const trimmed = line.trim()
    if (!buf) {
      if (!trimmed) continue
      if (trimmed.startsWith('//')) { out.push(line); continue }
      buf = line
      depth = (trimmed.match(/\{/g) ?? []).length - (trimmed.match(/\}/g) ?? []).length
      if (depth <= 0) { out.push(buf); buf = '' }
    } else {
      buf += '\n' + line
      depth += (trimmed.match(/\{/g) ?? []).length - (trimmed.match(/\}/g) ?? []).length
      if (depth <= 0) { out.push(buf); buf = '' }
    }
  }
  if (buf) out.push(buf)
  return out
}

export function extractSceneMap(draft: MwDraft): SceneMap | null {
  const hasSpatialUse = draft.uses.some(u => u.id === 'std.spatial')
  const hasLandmark = draft.components.some(c => c.name === 'Landmark')
  const candidate = draft.rawBlocks.find(b =>
    b.kind === 'action'
    && /requires\s+author\b/.test(b.source)
    && (PATCH_SCENE_RE.test(b.source.split(/\r?\n/).map(l => l.trim()).join('\n'))
      || /:.*Scene\s*\{/.test(b.source)),
  )
  if (!candidate) return null

  const split = splitActionLines(candidate.source)
  if (!split) return null

  const paramMatch = candidate.source.match(/action\s+[\p{L}_][\p{L}\p{N}_]*\s*\(\s*([\p{L}_][\p{L}\p{N}_]*)\s*:\s*node/u)
  const rootParam = paramMatch ? paramMatch[1] : 'root'

  const placeMap = new Map<string, ScenePlace>()
  const placeOrder: string[] = []
  const routes: SceneRoute[] = []
  const extraBodyLines: string[] = []
  let linkEvent = 'LinkScenes'

  const ensurePlace = (id: string, isRoot = false): ScenePlace => {
    let existing = placeMap.get(id)
    if (!existing) {
      existing = { id, name: id, note: '', isRoot }
      placeMap.set(id, existing)
      placeOrder.push(id)
    }
    if (isRoot) existing.isRoot = true
    return existing
  }

  for (const stmt of groupStatements(split.body)) {
    const t = stmt.trim()
    const createM = t.match(CREATE_NODE_RE)
    if (createM && createM[1] === createM[2]) {
      ensurePlace(createM[1], false)
      continue
    }
    const sceneM = t.match(PATCH_SCENE_RE)
    if (sceneM) {
      const p = ensurePlace(sceneM[1], sceneM[1] === rootParam)
      p.name = unesc(sceneM[2])
      continue
    }
    const landM = t.match(PATCH_LANDMARK_RE)
    if (landM) {
      const p = ensurePlace(landM[1], landM[1] === rootParam)
      p.note = unesc(landM[3])
      continue
    }
    const emitM = t.match(EMIT_ROUTE_RE)
    if (emitM) {
      linkEvent = emitM[1]
      routes.push({
        linkEvent: emitM[1],
        a: emitM[2],
        b: emitM[3],
        routeId: unesc(emitM[4]),
        open: emitM[5] === 'true',
      })
      continue
    }
    extraBodyLines.push(stmt)
  }

  // Drop orphan create nodes that never got a Scene patch (e.g. signal pulses kept elsewhere).
  const sceneIds = new Set<string>()
  for (const stmt of groupStatements(split.body)) {
    const m = stmt.trim().match(PATCH_SCENE_RE)
    if (m) sceneIds.add(m[1])
  }
  const places: ScenePlace[] = []
  for (const id of placeOrder) {
    if (sceneIds.has(id)) places.push(placeMap.get(id)!)
    else {
      extraBodyLines.unshift(`    create node as ${id} id ${esc(id)}`)
    }
  }
  if (places.length === 0) return null

  return {
    blockId: candidate.id,
    actionName: candidate.name,
    rootParam,
    hasLandmark,
    hasSpatialUse,
    linkEvent,
    places,
    routes,
    headerLines: split.header,
    extraBodyLines,
  }
}

export function applySceneMap(draft: MwDraft, map: SceneMap): MwDraft {
  const lines: string[] = [...map.headerLines]
  for (const place of map.places) {
    if (!place.isRoot && place.id !== map.rootParam) {
      lines.push(`    create node as ${place.id} id ${esc(place.id)}`)
    }
    lines.push(`    patch ${place.id}:std.spatial::Scene { name: ${esc(place.name)} }`)
  }
  if (map.hasLandmark) {
    for (const place of map.places) {
      lines.push(`    patch ${place.id}:Landmark { root: ${map.rootParam}, note: ${esc(place.note)} }`)
    }
  }
  if (map.extraBodyLines.length > 0) {
    lines.push('')
    for (const extra of map.extraBodyLines) lines.push(extra)
  }
  if (map.routes.length > 0) {
    lines.push('')
    for (const r of map.routes) {
      lines.push(`    emit ${r.linkEvent || map.linkEvent} { a: ${r.a}, b: ${r.b}, route_id: ${esc(r.routeId)}, open: ${r.open ? 'true' : 'false'} }`)
    }
  }
  lines.push('}')
  const updatedSource = lines.join('\n')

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
    create edge from event.a to event.b as door id event.route_id
    patch door:std.spatial::Passage { open: event.open }
    patch door:std.spatial::Route { a: event.a, b: event.b, bidirectional: true }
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
        when: root lacks std.spatial::Scene
    }
    guard root lacks std.spatial::Scene
    patch root:std.spatial::Scene { name: "起点房间" }
    create node as plaza id "plaza"
    patch plaza:std.spatial::Scene { name: "广场" }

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
