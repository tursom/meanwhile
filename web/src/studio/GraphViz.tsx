import { useMemo, useRef, useState, type PointerEvent, type WheelEvent } from 'react'
import { Maximize2, ZoomIn, ZoomOut } from 'lucide-react'
import type { StudioState } from './context'
import type { GraphViz as GraphVizSpec, TabInstance } from './schema'
import { bindings, canonical, own, partialArgs, variableValue, type Row } from './studioData'
import type { Value } from './workbenchValues'

export interface GraphNode {
  id: string
  label: string
  raw: Value
  ref?: unknown
  group?: string
  row: Row
  x: number
  y: number
  color: string
}

export interface GraphEdge {
  id: string
  source: string
  target: string
  label?: string
  curve: number
  row: Row
}

const PALETTE = ['#d4a36a', '#6ea8fe', '#52c48c', '#c792ea', '#f78c6c', '#7fdbca']

export function buildEntityGraph(rows: Row[], viz: Pick<GraphVizSpec, 'source_field' | 'target_field' | 'label_field' | 'group_field'>) {
  const nodeMap = new Map<string, Omit<GraphNode, 'x' | 'y' | 'color'>>()
  const rawEdges: Array<{ source: string; target: string; label?: string; row: Row }> = []

  for (const row of rows) {
    const src = own(row, viz.source_field)
    const dst = own(row, viz.target_field)
    if (!src || !dst) continue
    const srcKey = canonical(src.raw)
    const dstKey = canonical(dst.raw)
    const group = viz.group_field ? own(row, viz.group_field)?.display : undefined
    if (!nodeMap.has(srcKey)) {
      nodeMap.set(srcKey, { id: srcKey, label: src.display || srcKey, raw: src.raw, ref: src.ref, group, row })
    }
    if (!nodeMap.has(dstKey)) {
      nodeMap.set(dstKey, { id: dstKey, label: dst.display || dstKey, raw: dst.raw, ref: dst.ref, row })
    }
    const label = viz.label_field ? own(row, viz.label_field)?.display : undefined
    rawEdges.push({ source: srcKey, target: dstKey, label, row })
  }

  const groupColors = new Map<string, string>()
  const colorFor = (group?: string) => {
    const key = group ?? ''
    if (!groupColors.has(key)) groupColors.set(key, PALETTE[groupColors.size % PALETTE.length])
    return groupColors.get(key)!
  }

  // Deterministic topological layering (cycle-safe) for readable left-to-right layout.
  const ids = [...nodeMap.keys()]
  const incoming = new Map<string, number>(ids.map(id => [id, 0]))
  const outgoing = new Map<string, string[]>(ids.map(id => [id, []]))
  for (const edge of rawEdges) {
    if (edge.source === edge.target) continue
    outgoing.get(edge.source)?.push(edge.target)
    incoming.set(edge.target, (incoming.get(edge.target) ?? 0) + 1)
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
  // Assign any cycle members deterministically.
  for (const id of ids) {
    if (!visited.has(id)) layer.set(id, layer.get(id) ?? 0)
  }

  const columns = new Map<number, string[]>()
  for (const id of ids) {
    const col = layer.get(id) ?? 0
    const bucket = columns.get(col) ?? []
    bucket.push(id)
    columns.set(col, bucket)
  }

  const COL_GAP = 196
  const ROW_GAP = 68
  const PAD_X = 96
  const PAD_Y = 48
  const maxRows = Math.max(1, ...[...columns.values()].map(b => b.length))
  const totalHeight = Math.max(220, maxRows * ROW_GAP + PAD_Y * 2)
  const totalWidth = Math.max(420, columns.size * COL_GAP + PAD_X * 2 - (COL_GAP - 140))

  const nodes: GraphNode[] = []
  const byId = new Map<string, GraphNode>()
  const sortedCols = [...columns.keys()].sort((a, b) => a - b)
  sortedCols.forEach((col, colIdx) => {
    const bucket = columns.get(col)!
    const colHeight = (bucket.length - 1) * ROW_GAP
    const startY = (totalHeight - colHeight) / 2
    bucket.forEach((id, rowIdx) => {
      const base = nodeMap.get(id)!
      const node: GraphNode = {
        ...base,
        x: PAD_X + colIdx * COL_GAP,
        y: startY + rowIdx * ROW_GAP,
        color: colorFor(base.group),
      }
      nodes.push(node)
      byId.set(id, node)
    })
  })

  // Spread parallel edges between the same pair of nodes.
  const pairTotals = new Map<string, number>()
  const pairSeen = new Map<string, number>()
  for (const e of rawEdges) {
    const key = e.source < e.target ? `${e.source}|${e.target}` : `${e.target}|${e.source}`
    pairTotals.set(key, (pairTotals.get(key) ?? 0) + 1)
  }
  const edges: GraphEdge[] = rawEdges.map((e, i) => {
    const key = e.source < e.target ? `${e.source}|${e.target}` : `${e.target}|${e.source}`
    const total = pairTotals.get(key) ?? 1
    const idx = pairSeen.get(key) ?? 0
    pairSeen.set(key, idx + 1)
    const curve = total === 1 ? 0 : (idx - (total - 1) / 2) * 28
    return { id: `${e.source}->${e.target}#${i}`, ...e, curve }
  })

  const groups = [...groupColors.entries()].filter(([name]) => !!name)
  return { nodes, edges, byId, groups, width: totalWidth, height: totalHeight }
}

export function GraphViz({ viz, rows, studio, tab }: {
  viz: GraphVizSpec; rows: Row[]; studio: StudioState; tab?: TabInstance
}) {
  const graph = useMemo(() => buildEntityGraph(rows, viz), [rows, viz])
  const [hover, setHover] = useState<string | null>(null)
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const [clickError, setClickError] = useState('')
  const drag = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null)

  const focusId = hover
  const connected = useMemo(() => {
    if (!focusId) return null
    const set = new Set<string>([focusId])
    for (const edge of graph.edges) {
      if (edge.source === focusId || edge.target === focusId) {
        set.add(edge.source)
        set.add(edge.target)
      }
    }
    return set
  }, [focusId, graph.edges])

  if (!graph.nodes.length) {
    return <p className="sw-hint">{viz.empty_text || '暂无可展示的关系节点'}</p>
  }

  function onNodeClick(node: GraphNode) {
    setClickError('')
    try {
      if (viz.click_set_var) {
        const variable = own(studio.config.variables, viz.click_set_var)
        if (!variable) throw new Error(`未知变量 ${viz.click_set_var}`)
        studio.setVariable(viz.click_set_var, variableValue(viz.click_set_var, variable, node.raw, studio.scope))
        return
      }
      if (viz.click_open_page) {
        const page = own(studio.config.workspace.pages, viz.click_open_page.page)
        if (!page) throw new Error(`未知页面 ${viz.click_open_page.page}`)
        const params = Object.fromEntries(Object.entries(page.params ?? {}).map(([k, v]) => [k, v.type]))
        const args = partialArgs(studio, params, bindings(studio, tab, undefined, viz.click_open_page.bind, node.row))
        studio.openPage(viz.click_open_page.page, args)
        return
      }
      if (node.ref) studio.select(node.raw)
    } catch (err) {
      setClickError(err instanceof Error ? err.message : String(err))
    }
  }

  function onWheel(e: WheelEvent<SVGSVGElement>) {
    if (!e.ctrlKey && !e.metaKey) return
    e.preventDefault()
    setZoom(z => Math.min(2.4, Math.max(0.4, +(z * (e.deltaY < 0 ? 1.12 : 0.89)).toFixed(2))))
  }

  function onPointerDown(e: PointerEvent<SVGSVGElement>) {
    if (e.button !== 0 || (e.target as Element).closest('[data-node]')) return
    e.currentTarget.setPointerCapture(e.pointerId)
    drag.current = { x: e.clientX, y: e.clientY, panX: pan.x, panY: pan.y }
  }

  function onPointerMove(e: PointerEvent<SVGSVGElement>) {
    if (!drag.current) return
    setPan({
      x: drag.current.panX + (e.clientX - drag.current.x),
      y: drag.current.panY + (e.clientY - drag.current.y),
    })
  }

  return <div className="sw-graph">
    <div className="sw-graph-bar">
      <div className="sw-graph-meta">
        <span>{graph.nodes.length} 节点 · {graph.edges.length} 关系</span>
        {graph.groups.map(([name, color]) => <span className="sw-legend-item" key={name}>
          <i style={{ background: color }}/>{name}
        </span>)}
      </div>
      <div className="sw-graph-tools">
        <button type="button" aria-label="缩小" title="缩小" onClick={() => setZoom(z => Math.max(0.4, +(z - 0.15).toFixed(2)))}><ZoomOut size={12}/></button>
        <small>{Math.round(zoom * 100)}%</small>
        <button type="button" aria-label="放大" title="放大" onClick={() => setZoom(z => Math.min(2.4, +(z + 0.15).toFixed(2)))}><ZoomIn size={12}/></button>
        <button type="button" aria-label="重置视角" title="重置视角" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }) }}><Maximize2 size={12}/></button>
      </div>
    </div>
    {clickError && <div role="alert" className="error sw-alert">{clickError}</div>}
    <div className="sw-graph-stage">
      <svg className="sw-graph-svg" viewBox={`0 0 ${graph.width} ${graph.height}`}
        onWheel={onWheel} onPointerDown={onPointerDown} onPointerMove={onPointerMove}
        onPointerUp={() => { drag.current = null }} onPointerCancel={() => { drag.current = null }}>
        <defs>
          <marker id="sw-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="currentColor"/>
          </marker>
        </defs>
        <g transform={`translate(${pan.x} ${pan.y}) scale(${zoom})`}>
          {graph.edges.map(edge => {
            const a = graph.byId.get(edge.source), b = graph.byId.get(edge.target)
            if (!a || !b) return null
            const active = !connected || (edge.source === focusId || edge.target === focusId)
            const selfLoop = edge.source === edge.target
            const dx = b.x - a.x, dy = b.y - a.y
            const dist = Math.hypot(dx, dy) || 1
            const padA = 54, padB = 58
            const x1 = a.x + (dx / dist) * padA, y1 = a.y + (dy / dist) * Math.min(20, padA)
            const x2 = b.x - (dx / dist) * padB, y2 = b.y - (dy / dist) * Math.min(20, padB)
            const mx = (x1 + x2) / 2, my = (y1 + y2) / 2
            const nx = -dy / dist, ny = dx / dist
            const cx = mx + nx * edge.curve, cy = my + ny * edge.curve
            const d = selfLoop
              ? `M ${a.x + 28} ${a.y - 14} C ${a.x + 68} ${a.y - 54}, ${a.x - 68} ${a.y - 54}, ${a.x - 28} ${a.y - 14}`
              : `M ${x1} ${y1} Q ${cx} ${cy} ${x2} ${y2}`
            const lx = selfLoop ? a.x : (x1 + 2 * cx + x2) / 4
            const ly = selfLoop ? a.y - 48 : (y1 + 2 * cy + y2) / 4 - 4
            return <g key={edge.id} className={`sw-edge${active ? ' sw-active' : ' sw-dim'}`}>
              <path d={d} markerEnd="url(#sw-arrow)"/>
              {edge.label && <text x={lx} y={ly} textAnchor="middle">{edge.label}</text>}
            </g>
          })}
          {graph.nodes.map(node => {
            const active = !connected || connected.has(node.id)
            const selected = canonical(studio.selection) === node.id
            const text = node.label.length > 16 ? node.label.slice(0, 15) + '…' : node.label
            return <g key={node.id} data-node className={`sw-node${active ? '' : ' sw-dim'}${selected ? ' sw-selected' : ''}`}
              transform={`translate(${node.x} ${node.y})`}
              onMouseEnter={() => setHover(node.id)} onMouseLeave={() => setHover(null)}
              onClick={() => onNodeClick(node)}>
              <title>{node.label}{node.group ? ` (${node.group})` : ''}</title>
              <rect x={-56} y={-16} width={112} height={32} rx={7} stroke={node.color}/>
              <text x={0} y={4} textAnchor="middle">{text}</text>
            </g>
          })}
        </g>
      </svg>
    </div>
  </div>
}
