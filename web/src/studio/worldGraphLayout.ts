import type { components } from '../gen/api'
import { canonical, display } from './studioData.ts'
import type { Value } from './workbenchValues.ts'

export type RawWorldNode = components['schemas']['WorldGraphNode']
export type RawWorldEdge = components['schemas']['WorldGraphEdge']
export type LayoutMode = 'force' | 'layered'

export interface PositionedNode {
  key: string
  raw: RawWorldNode
  label: string
  group: string
  color: string
  x: number
  y: number
}

export interface PositionedEdge {
  key: string
  raw: RawWorldEdge
  source: string
  target: string
  label?: string
  curve: number
}

export interface WorldGraphLayout {
  nodes: PositionedNode[]
  edges: PositionedEdge[]
  byKey: Map<string, PositionedNode>
  groups: Array<[string, string]>
  width: number
  height: number
}

const PALETTE = ['#d4a36a', '#6ea8fe', '#52c48c', '#c792ea', '#f78c6c', '#7fdbca', '#f0a6ca', '#a3c9a8']

export function entityKey(ref: RawWorldNode['id']): string {
  return canonical(ref)
}

export function shortComp(name: string): string {
  const idx = name.lastIndexOf('.')
  return idx >= 0 ? name.slice(idx + 1) : name
}

export function entityShortId(ref: RawWorldNode['id']): string {
  return ref.id.id
}

export function pickNodeLabel(node: RawWorldNode, labelFields?: string[]): string {
  const candidates = labelFields?.length ? labelFields : ['name', 'title', 'label']
  for (const field of candidates) {
    for (const fields of Object.values(node.props)) {
      if (Object.hasOwn(fields, field)) {
        const text = display(fields[field]).trim()
        if (text) return text
      }
    }
  }
  return entityShortId(node.id)
}

export function pickNodeGroup(node: RawWorldNode, groupBy?: string): string {
  if (!groupBy || groupBy === 'comp') {
    return node.comps[0] ? shortComp(node.comps[0]) : '未分类'
  }
  if (groupBy === 'scope') {
    return node.id.origin === 'persistent' ? node.id.scope : `overlay:${node.id.overlay}`
  }
  for (const fields of Object.values(node.props)) {
    if (Object.hasOwn(fields, groupBy)) {
      const text = display(fields[groupBy]).trim()
      if (text) return text
    }
  }
  return '其他'
}

export function pickEdgeLabel(edge: RawWorldEdge, labelField?: string): string | undefined {
  if (labelField) {
    for (const fields of Object.values(edge.props)) {
      if (Object.hasOwn(fields, labelField)) {
        const raw = fields[labelField] as Value
        if (raw.t === 'bool') return raw.v ? labelField : `¬${labelField}`
        const text = display(raw).trim()
        if (text) return text
      }
    }
  }
  if (edge.comps.length) return shortComp(edge.comps[0])
  return undefined
}

function layoutForce(
  ids: string[],
  edgePairs: Array<[string, string]>,
  width: number,
  height: number,
): Map<string, { x: number; y: number }> {
  const n = ids.length
  const cx = width / 2
  const cy = height / 2
  const pos = new Map<string, { x: number; y: number }>()
  if (n === 0) return pos
  if (n === 1) {
    pos.set(ids[0], { x: cx, y: cy })
    return pos
  }

  // Deterministic circular initialization sorted by canonical entity key.
  const radius = Math.min(width, height) * 0.34
  ids.forEach((id, i) => {
    const angle = (2 * Math.PI * i) / n - Math.PI / 2
    pos.set(id, {
      x: cx + Math.cos(angle) * radius,
      y: cy + Math.sin(angle) * radius,
    })
  })

  const area = width * height
  const k = Math.max(95, Math.sqrt(area / n) * 0.85)
  const iterations = n <= 100 ? 110 : n <= 300 ? 60 : 30
  const disp = ids.map(() => ({ x: 0, y: 0 }))
  const indexOf = new Map(ids.map((id, i) => [id, i]))
  const xs = ids.map(id => pos.get(id)!.x)
  const ys = ids.map(id => pos.get(id)!.y)
  const edgesIdx = edgePairs
    .map(([a, b]) => [indexOf.get(a), indexOf.get(b)] as const)
    .filter((pair): pair is [number, number] => pair[0] !== undefined && pair[1] !== undefined && pair[0] !== pair[1])

  const padX = 90
  const padY = 56
  for (let step = 0; step < iterations; step++) {
    for (let i = 0; i < n; i++) { disp[i].x = 0; disp[i].y = 0 }
    // Repulsion
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        let dx = xs[i] - xs[j]
        let dy = ys[i] - ys[j]
        let dist = Math.hypot(dx, dy)
        if (dist < 0.01) {
          dx = (j - i) * 0.1
          dy = 0.1
          dist = Math.hypot(dx, dy)
        }
        const force = (k * k) / dist
        const fx = (dx / dist) * force
        const fy = (dy / dist) * force
        disp[i].x += fx; disp[i].y += fy
        disp[j].x -= fx; disp[j].y -= fy
      }
    }
    // Attraction along edges
    for (const [a, b] of edgesIdx) {
      const dx = xs[a] - xs[b]
      const dy = ys[a] - ys[b]
      const dist = Math.hypot(dx, dy) || 0.01
      const force = (dist * dist) / (k * 1.1)
      const fx = (dx / dist) * force
      const fy = (dy / dist) * force
      disp[a].x -= fx; disp[a].y -= fy
      disp[b].x += fx; disp[b].y += fy
    }
    // Gentle centering gravity keeps isolated nodes from drifting out of view.
    for (let i = 0; i < n; i++) {
      disp[i].x += (cx - xs[i]) * 0.08
      disp[i].y += (cy - ys[i]) * 0.08
    }
    const temp = Math.max(2, (1 - step / iterations) * (Math.min(width, height) * 0.14))
    for (let i = 0; i < n; i++) {
      const mag = Math.hypot(disp[i].x, disp[i].y) || 1
      const clamped = Math.min(mag, temp)
      xs[i] = Math.min(width - padX, Math.max(padX, xs[i] + (disp[i].x / mag) * clamped))
      ys[i] = Math.min(height - padY, Math.max(padY, ys[i] + (disp[i].y / mag) * clamped))
    }
  }

  ids.forEach((id, i) => pos.set(id, { x: Math.round(xs[i]), y: Math.round(ys[i]) }))
  return pos
}

function layoutLayered(
  ids: string[],
  edgePairs: Array<[string, string]>,
): { pos: Map<string, { x: number; y: number }>; width: number; height: number } {
  const incoming = new Map<string, number>(ids.map(id => [id, 0]))
  const outgoing = new Map<string, string[]>(ids.map(id => [id, []]))
  for (const [src, dst] of edgePairs) {
    if (src === dst) continue
    outgoing.get(src)?.push(dst)
    incoming.set(dst, (incoming.get(dst) ?? 0) + 1)
  }

  const layer = new Map<string, number>()
  const queue = ids.filter(id => (incoming.get(id) ?? 0) === 0)
  const visited = new Set<string>()
  for (const id of queue) layer.set(id, 0)

  let head = 0
  while (head < queue.length) {
    const cur = queue[head++]
    visited.add(cur)
    const curLayer = layer.get(cur) ?? 0
    for (const next of outgoing.get(cur) ?? []) {
      const candidate = curLayer + 1
      if ((layer.get(next) ?? -1) < candidate) layer.set(next, candidate)
      const deg = (incoming.get(next) ?? 1) - 1
      incoming.set(next, deg)
      if (deg === 0) queue.push(next)
    }
  }
  // Spread any remaining cycle members across columns instead of piling all into column 0.
  let cycleCol = 0
  for (const id of ids) {
    if (!visited.has(id)) {
      layer.set(id, cycleCol++ % Math.max(2, Math.ceil(Math.sqrt(ids.length))))
    }
  }

  const columns = new Map<number, string[]>()
  for (const id of ids) {
    const col = layer.get(id) ?? 0
    const bucket = columns.get(col) ?? []
    bucket.push(id)
    columns.set(col, bucket)
  }
  const COL_GAP = 190
  const ROW_GAP = 68
  const PAD_X = 96
  const PAD_Y = 56
  const maxRows = Math.max(1, ...[...columns.values()].map(b => b.length))
  const height = Math.max(300, maxRows * ROW_GAP + PAD_Y * 2)
  const width = Math.max(520, columns.size * COL_GAP + PAD_X * 2 - 40)
  const pos = new Map<string, { x: number; y: number }>()
  const sortedCols = [...columns.keys()].sort((a, b) => a - b)
  sortedCols.forEach((col, colIdx) => {
    const bucket = columns.get(col)!
    const colHeight = (bucket.length - 1) * ROW_GAP
    const startY = (height - colHeight) / 2
    bucket.forEach((id, rowIdx) => {
      pos.set(id, { x: PAD_X + colIdx * COL_GAP, y: startY + rowIdx * ROW_GAP })
    })
  })
  return { pos, width, height }
}

export function buildWorldGraphLayout(
  rawNodes: RawWorldNode[],
  rawEdges: RawWorldEdge[],
  options: {
    mode?: LayoutMode
    labelFields?: string[]
    groupBy?: string
    edgeLabelField?: string
  } = {},
): WorldGraphLayout {
  const mode = options.mode ?? 'force'
  const sortedNodes = rawNodes.map(raw => ({ key: entityKey(raw.id), raw }))
    .sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0))
  const ids = sortedNodes.map(n => n.key)
  const nodeKeySet = new Set(ids)

  const groupColors = new Map<string, string>()
  const colorFor = (group: string) => {
    if (!groupColors.has(group)) groupColors.set(group, PALETTE[groupColors.size % PALETTE.length])
    return groupColors.get(group)!
  }

  const edgePairs: Array<[string, string]> = []
  const validEdges = rawEdges.filter(e => {
    const s = entityKey(e.src)
    const t = entityKey(e.dst)
    if (!nodeKeySet.has(s) || !nodeKeySet.has(t)) return false
    edgePairs.push([s, t])
    return true
  })

  let width: number
  let height: number
  let pos: Map<string, { x: number; y: number }>
  if (mode === 'layered') {
    const layered = layoutLayered(ids, edgePairs)
    pos = layered.pos
    width = layered.width
    height = layered.height
  } else {
    const side = Math.max(520, Math.min(1800, Math.round(Math.sqrt(Math.max(1, ids.length)) * 220)))
    width = Math.round(side * 1.25)
    height = Math.round(side * 0.82)
    pos = layoutForce(ids, edgePairs, width, height)
  }

  const nodes: PositionedNode[] = []
  const byKey = new Map<string, PositionedNode>()
  for (const item of sortedNodes) {
    const group = pickNodeGroup(item.raw, options.groupBy)
    const p = pos.get(item.key) ?? { x: width / 2, y: height / 2 }
    const node: PositionedNode = {
      key: item.key,
      raw: item.raw,
      label: pickNodeLabel(item.raw, options.labelFields),
      group,
      color: colorFor(group),
      x: p.x,
      y: p.y,
    }
    nodes.push(node)
    byKey.set(item.key, node)
  }

  // Spread parallel & bidirectional edges cleanly between each unordered pair.
  const pairTotals = new Map<string, number>()
  const pairSeen = new Map<string, number>()
  for (const e of validEdges) {
    const s = entityKey(e.src)
    const t = entityKey(e.dst)
    const pairKey = s < t ? `${s}|${t}` : `${t}|${s}`
    pairTotals.set(pairKey, (pairTotals.get(pairKey) ?? 0) + 1)
  }
  const edges: PositionedEdge[] = validEdges.map(raw => {
    const source = entityKey(raw.src)
    const target = entityKey(raw.dst)
    const pairKey = source < target ? `${source}|${target}` : `${target}|${source}`
    const total = pairTotals.get(pairKey) ?? 1
    const idx = pairSeen.get(pairKey) ?? 0
    pairSeen.set(pairKey, idx + 1)
    const curve = total === 1 ? 0 : (idx - (total - 1) / 2) * 32
    return {
      key: entityKey(raw.id),
      raw,
      source,
      target,
      label: pickEdgeLabel(raw, options.edgeLabelField),
      curve,
    }
  })

  return {
    nodes,
    edges,
    byKey,
    groups: [...groupColors.entries()],
    width,
    height,
  }
}
