import { useEffect, useMemo, useRef, useState, type PointerEvent, type WheelEvent } from 'react'
import {
  Crosshair, GitFork, Maximize2, Plus, RefreshCw, Search, Share2, TriangleAlert, X, ZoomIn, ZoomOut,
} from 'lucide-react'
import type { components } from '../gen/api'
import { useStudio } from './context'
import type { WorldGraphDisplay, WorldGraphFilter, OpenPageAction } from './schema'
import { bindings, canonical, display, own, partialArgs, variableValue, type Row } from './studioData'
import { buildWorldGraphLayout, entityKey, shortComp, type LayoutMode, type PositionedNode } from './worldGraphLayout'
import { GraphCreateModal } from './GraphCreateModal'
import type { Value } from './workbenchValues'
import './worldGraph.css'

type S = components['schemas']
type EntityRef = S['WorldGraphNode']['id']

export interface WorldGraphProps {
  full?: boolean
  presetFilter?: WorldGraphFilter
  presetDisplay?: WorldGraphDisplay
  clickSetVar?: string
  clickOpenPage?: OpenPageAction
  initialSeed?: EntityRef
  initialHops?: number
}

function resolveSeedRef(seed: unknown, studio: ReturnType<typeof useStudio>): EntityRef | undefined {
  if (seed === undefined || seed === null || seed === '') return undefined
  if (typeof seed === 'object' && seed !== null && 't' in seed && (seed as Value).t === 'ref') {
    return (seed as Value).v as EntityRef
  }
  if (typeof seed === 'string' && seed.startsWith('$')) {
    if (seed === '$selection') {
      return studio.selection?.t === 'ref' ? studio.selection.v as EntityRef : undefined
    }
    const name = seed.slice(1)
    const spec = own(studio.config.variables, name)
    if (!spec) return undefined
    const raw = Object.hasOwn(studio.variables, name) ? studio.variables[name] : spec.default
    try {
      const value = variableValue(name, spec, raw, studio.scope)
      return value.t === 'ref' ? value.v as EntityRef : undefined
    } catch {
      return undefined
    }
  }
  if (typeof seed === 'string' && studio.scope) {
    return { origin: 'persistent', scope: studio.scope, id: { kind: 'node', id: seed } }
  }
  return undefined
}

function cycleList(list: string[], item: string, add: boolean): string[] {
  const has = list.includes(item)
  if (add && !has) return [...list, item]
  if (!add && has) return list.filter(x => x !== item)
  return list
}

function rowFromNode(node: S['WorldGraphNode']): Row {
  const idVal: Value = { t: 'ref', v: node.id }
  const scope = node.id.origin === 'persistent' ? node.id.scope : ''
  const row: Row = {
    id: { raw: idVal, display: node.id.id.id, ref: node.id },
    scope: { raw: { t: 'str', v: scope }, display: scope },
  }
  for (const fields of Object.values(node.props)) {
    for (const [k, v] of Object.entries(fields)) {
      if (!Object.hasOwn(row, k)) {
        const val = v as Value
        row[k] = { raw: val, display: display(val), ref: val.t === 'ref' ? val.v as Row[string]['ref'] : undefined }
      }
    }
  }
  return row
}

export function WorldGraphView({
  full = false,
  presetFilter,
  presetDisplay,
  clickSetVar,
  clickOpenPage,
  initialSeed,
  initialHops,
}: WorldGraphProps) {
  const studio = useStudio()
  const lockFilters = presetDisplay?.lock_filters === true
  const showControls = presetDisplay?.show_controls !== false

  const resolvedPresetSeed = useMemo(() => resolveSeedRef(presetFilter?.seed, studio), [
    presetFilter?.seed, studio.variables, studio.selection, studio.scope, studio.config.variables,
  ])

  const [nodeInc, setNodeInc] = useState<string[]>(() => presetFilter?.node_comps ?? [])
  const [nodeExc, setNodeExc] = useState<string[]>(() => presetFilter?.exclude_node_comps ?? [])
  const [edgeInc, setEdgeInc] = useState<string[]>(() => presetFilter?.edge_comps ?? [])
  const [edgeExc, setEdgeExc] = useState<string[]>(() => presetFilter?.exclude_edge_comps ?? [])
  const [includeIsolated, setIncludeIsolated] = useState<boolean>(() => presetFilter?.include_isolated ?? true)
  const [searchInput, setSearchInput] = useState<string>(() => presetFilter?.search ?? '')
  const [search, setSearch] = useState<string>(() => presetFilter?.search ?? '')
  const [hops, setHops] = useState<number>(() => initialHops ?? presetFilter?.hops ?? 0)
  const [manualSeed, setManualSeed] = useState<EntityRef | undefined>(() => initialSeed)
  const [layoutMode, setLayoutMode] = useState<LayoutMode>(() => presetDisplay?.layout ?? 'force')
  const [nonce, setNonce] = useState(0)
  const [createMode, setCreateMode] = useState<'node' | 'edge' | null>(null)

  const [result, setResult] = useState<S['WorldGraphResult']>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [clickError, setClickError] = useState('')
  const [hover, setHover] = useState<string | null>(null)
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const [offsets, setOffsets] = useState<Record<string, { x: number; y: number }>>({})

  const panDrag = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null)
  const nodeDrag = useRef<{ key: string; pointerId: number; captured: boolean; startX: number; startY: number; origX: number; origY: number; moved: boolean } | null>(null)
  const dragMovedRef = useRef(false)
  const svgRef = useRef<SVGSVGElement>(null)

  useEffect(() => {
    const timer = setTimeout(() => setSearch(searchInput.trim()), 250)
    return () => clearTimeout(timer)
  }, [searchInput])

  useEffect(() => {
    if (initialSeed) setManualSeed(initialSeed)
  }, [initialSeed ? canonical(initialSeed) : ''])

  const activeSeed = manualSeed ?? resolvedPresetSeed
  const effectiveHops = activeSeed ? (hops > 0 ? hops : 0) : 0
  const seedList = activeSeed && effectiveHops > 0 ? [activeSeed] : []

  const reqNodeInc = lockFilters ? (presetFilter?.node_comps ?? []) : nodeInc
  const reqNodeExc = lockFilters ? (presetFilter?.exclude_node_comps ?? []) : nodeExc
  const reqEdgeInc = lockFilters ? (presetFilter?.edge_comps ?? []) : edgeInc
  const reqEdgeExc = lockFilters ? (presetFilter?.exclude_edge_comps ?? []) : edgeExc
  const reqIsolated = lockFilters ? (presetFilter?.include_isolated ?? true) : includeIsolated

  useEffect(() => {
    if (!studio.client.graph) {
      setError('当前宿主暂不支持世界图检查接口。')
      return
    }
    const controller = new AbortController()
    setLoading(true)
    setError('')
    const body: S['WorldGraphQuery'] = {
      branch: studio.branch,
      at: studio.revision,
      expected_lock_id: studio.lock,
      scope: studio.scope || null,
      seeds: seedList,
      hops: effectiveHops,
      include_isolated: reqIsolated,
      node_comps: reqNodeInc,
      exclude_node_comps: reqNodeExc,
      edge_comps: reqEdgeInc,
      exclude_edge_comps: reqEdgeExc,
      search: search || null,
      max_nodes: presetFilter?.max_nodes ?? 200,
      max_edges: presetFilter?.max_edges ?? 500,
    }
    studio.client.graph(body, controller.signal).then(data => {
      if (controller.signal.aborted) return
      setResult(data)
      studio.setKnownNodes?.(data.nodes)
      setOffsets({})
      setLoading(false)
    }).catch(err => {
      if (controller.signal.aborted) return
      setError(err instanceof Error ? err.message : String(err))
      setLoading(false)
    })
    return () => controller.abort()
  }, [
    studio.client, studio.branch, studio.revision, studio.lock, studio.scope,
    canonical(seedList), effectiveHops, reqIsolated,
    canonical(reqNodeInc), canonical(reqNodeExc), canonical(reqEdgeInc), canonical(reqEdgeExc),
    search, presetFilter?.max_nodes, presetFilter?.max_edges, nonce, studio.graphNonce,
  ])

  const layout = useMemo(() => buildWorldGraphLayout(result?.nodes ?? [], result?.edges ?? [], {
    mode: layoutMode,
    labelFields: presetDisplay?.label_fields,
    groupBy: presetDisplay?.group_by,
    edgeLabelField: presetDisplay?.edge_label_field,
  }), [result, layoutMode, presetDisplay?.label_fields, presetDisplay?.group_by, presetDisplay?.edge_label_field])

  const positionOf = (node: PositionedNode) => {
    const o = offsets[node.key]
    return o ? { x: node.x + o.x, y: node.y + o.y } : { x: node.x, y: node.y }
  }

  const connected = useMemo(() => {
    if (!hover) return null
    const set = new Set<string>([hover])
    for (const edge of layout.edges) {
      if (edge.source === hover || edge.target === hover) {
        set.add(edge.source)
        set.add(edge.target)
      }
    }
    return set
  }, [hover, layout.edges])

  const seedKey = activeSeed ? entityKey(activeSeed) : ''
  const selectedKey = studio.selection?.t === 'ref' ? canonical(studio.selection.v) : ''

  function toggleCompChip(kind: 'node' | 'edge', comp: string, excludeMode: boolean) {
    if (lockFilters) return
    if (kind === 'node') {
      if (excludeMode) {
        const nextExc = cycleList(nodeExc, comp, !nodeExc.includes(comp))
        setNodeExc(nextExc)
        setNodeInc(cur => cur.filter(x => x !== comp))
      } else {
        const nextInc = cycleList(nodeInc, comp, !nodeInc.includes(comp))
        setNodeInc(nextInc)
        setNodeExc(cur => cur.filter(x => x !== comp))
      }
    } else {
      if (excludeMode) {
        const nextExc = cycleList(edgeExc, comp, !edgeExc.includes(comp))
        setEdgeExc(nextExc)
        setEdgeInc(cur => cur.filter(x => x !== comp))
      } else {
        const nextInc = cycleList(edgeInc, comp, !edgeInc.includes(comp))
        setEdgeInc(nextInc)
        setEdgeExc(cur => cur.filter(x => x !== comp))
      }
    }
  }

  function handleNodeClick(node: PositionedNode) {
    setClickError('')
    const refVal: Value = { t: 'ref', v: node.raw.id }
    try {
      if (clickSetVar) {
        const variable = own(studio.config.variables, clickSetVar)
        if (!variable) throw new Error(`未知变量 ${clickSetVar}`)
        studio.setVariable(clickSetVar, variableValue(clickSetVar, variable, refVal, studio.scope))
        return
      }
      if (clickOpenPage) {
        const page = own(studio.config.workspace.pages, clickOpenPage.page)
        if (!page) throw new Error(`未知页面 ${clickOpenPage.page}`)
        const params = Object.fromEntries(Object.entries(page.params ?? {}).map(([k, v]) => [k, v.type]))
        const args = partialArgs(studio, params, bindings(studio, undefined, undefined, clickOpenPage.bind, rowFromNode(node.raw)))
        studio.openPage(clickOpenPage.page, args)
        return
      }
      studio.select(refVal, {
        kind: 'node',
        id: refVal,
        comps: node.raw.comps,
        props: node.raw.props as Record<string, Record<string, Value>>,
      })
    } catch (err) {
      setClickError(err instanceof Error ? err.message : String(err))
    }
  }

  function handleNodeDoubleClick(node: PositionedNode) {
    if (lockFilters) return
    setManualSeed(node.raw.id)
    setHops(cur => (seedKey === node.key && cur > 0 ? Math.min(3, cur + 1) : 1))
  }

  function handleEdgeClick(edge: S['WorldGraphEdge']) {
    const refVal: Value = { t: 'ref', v: edge.id }
    studio.select(refVal, {
      kind: 'edge',
      id: refVal,
      comps: edge.comps,
      props: edge.props as Record<string, Record<string, Value>>,
      src: { t: 'ref', v: edge.src },
      dst: { t: 'ref', v: edge.dst },
    })
  }

  function svgPointScale(): number {
    const svg = svgRef.current
    if (!svg) return 1
    const rect = svg.getBoundingClientRect()
    if (!rect.width || !rect.height) return 1
    const scaleX = layout.width / rect.width
    const scaleY = layout.height / rect.height
    return Math.max(scaleX, scaleY) / zoom
  }

  function onWheel(e: WheelEvent<SVGSVGElement>) {
    if (!e.ctrlKey && !e.metaKey) return
    e.preventDefault()
    setZoom(z => Math.min(3, Math.max(0.35, +(z * (e.deltaY < 0 ? 1.12 : 0.89)).toFixed(2))))
  }

  function onSvgPointerDown(e: PointerEvent<SVGSVGElement>) {
    if (e.button !== 0 || (e.target as Element).closest('[data-node],[data-edge]')) return
    e.currentTarget.setPointerCapture(e.pointerId)
    panDrag.current = { x: e.clientX, y: e.clientY, panX: pan.x, panY: pan.y }
  }

  function onSvgPointerMove(e: PointerEvent<SVGSVGElement>) {
    if (nodeDrag.current) {
      const drag = nodeDrag.current
      const dist = Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY)
      if (!drag.moved) {
        if (dist <= 4) return
        drag.moved = true
        if (!drag.captured) {
          try { svgRef.current?.setPointerCapture(drag.pointerId); drag.captured = true } catch { /* ignore */ }
        }
      }
      const s = svgPointScale()
      const dx = (e.clientX - drag.startX) * s
      const dy = (e.clientY - drag.startY) * s
      setOffsets(prev => ({ ...prev, [drag.key]: { x: drag.origX + dx, y: drag.origY + dy } }))
      return
    }
    if (panDrag.current) {
      const s = svgPointScale() * zoom
      setPan({
        x: panDrag.current.panX + (e.clientX - panDrag.current.x) * s,
        y: panDrag.current.panY + (e.clientY - panDrag.current.y) * s,
      })
    }
  }

  function onSvgPointerUp(e: PointerEvent<SVGSVGElement>) {
    if (nodeDrag.current) {
      if (nodeDrag.current.moved) dragMovedRef.current = true
      if (nodeDrag.current.captured) {
        try { svgRef.current?.releasePointerCapture(e.pointerId) } catch { /* ignore */ }
      }
    }
    panDrag.current = null
    nodeDrag.current = null
  }

  const allNodeComps = result?.node_comps ?? []
  const allEdgeComps = result?.edge_comps ?? []

  return <div className={`wg-root${full ? ' wg-root-fill' : ''}`}>
    {showControls && <div className="wg-toolbar">
      <div className="wg-toolbar-row">
        <label className="wg-search">
          <Search size={13}/>
          <input type="search" aria-label="搜索世界图" placeholder="搜索实体 ID、组件或字段…"
            value={searchInput} onChange={e => setSearchInput(e.target.value)}/>
          {searchInput && <button type="button" className="wg-clear" aria-label="清除搜索"
            onClick={() => { setSearchInput(''); setSearch('') }}><X size={12}/></button>}
        </label>
        {!lockFilters && <>
          <label className="wg-toggle">
            <input type="checkbox" checked={includeIsolated} onChange={e => setIncludeIsolated(e.target.checked)}/>
            孤立节点
          </label>
          <span className="wg-hops">
            <span>范围</span>
            <select aria-label="邻接跳数" value={hops} onChange={e => setHops(Number(e.target.value))}>
              <option value={0}>全图</option>
              <option value={1}>1 跳</option>
              <option value={2}>2 跳</option>
              <option value={3}>3 跳</option>
            </select>
          </span>
        </>}
        {activeSeed && effectiveHops > 0 && <span className="wg-seed-pill" title={canonical(activeSeed)}>
          <Crosshair size={11}/>{activeSeed.id.id}
          {!lockFilters && <button type="button" className="wg-clear" aria-label="清除种子"
            onClick={() => { setManualSeed(undefined); setHops(0) }}><X size={11}/></button>}
        </span>}
        <div className="wg-tools-right">
          {studio.client.editGraph && !lockFilters && <>
            <button type="button" className="wg-add-btn" title="新建节点" onClick={() => setCreateMode('node')}>
              <Plus size={12}/>节点
            </button>
            <button type="button" className="wg-add-btn" title="新建边" onClick={() => setCreateMode('edge')}>
              <Plus size={12}/>边
            </button>
          </>}
          <button type="button" aria-pressed={layoutMode === 'force'} title="力导向布局（适合环图与路网）"
            onClick={() => { setLayoutMode('force'); setOffsets({}) }}><Share2 size={12}/>力导向</button>
          <button type="button" aria-pressed={layoutMode === 'layered'} title="分层布局（适合树与流程）"
            onClick={() => { setLayoutMode('layered'); setOffsets({}) }}><GitFork size={12}/>分层</button>
          <button type="button" aria-label="缩小" title="缩小" onClick={() => setZoom(z => Math.max(0.35, +(z - 0.15).toFixed(2)))}><ZoomOut size={12}/></button>
          <small className="wg-zoom">{Math.round(zoom * 100)}%</small>
          <button type="button" aria-label="放大" title="放大" onClick={() => setZoom(z => Math.min(3, +(z + 0.15).toFixed(2)))}><ZoomIn size={12}/></button>
          <button type="button" aria-label="重置视角" title="重置视角" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }); setOffsets({}) }}><Maximize2 size={12}/></button>
          <button type="button" aria-label="刷新世界图" title="刷新" disabled={loading} onClick={() => setNonce(n => n + 1)}><RefreshCw size={12}/></button>
        </div>
      </div>

      {lockFilters && (reqNodeInc.length > 0 || reqEdgeInc.length > 0 || reqNodeExc.length > 0 || reqEdgeExc.length > 0) &&
        <div className="wg-chips">
          <span className="wg-chip-label">视图裁剪</span>
          {reqNodeInc.map(c => <span key={`ni-${c}`} className="wg-chip wg-chip-inc wg-chip-static">{shortComp(c)}</span>)}
          {reqNodeExc.map(c => <span key={`ne-${c}`} className="wg-chip wg-chip-exc wg-chip-static">{shortComp(c)}</span>)}
          {reqEdgeInc.map(c => <span key={`ei-${c}`} className="wg-chip wg-chip-inc wg-chip-static">边:{shortComp(c)}</span>)}
          {reqEdgeExc.map(c => <span key={`ee-${c}`} className="wg-chip wg-chip-exc wg-chip-static">边:{shortComp(c)}</span>)}
        </div>}

      {!lockFilters && (allNodeComps.length > 0 || allEdgeComps.length > 0) && <div className="wg-chips" role="group" aria-label="按组件与关系筛选">
        {allNodeComps.length > 0 && <span className="wg-chip-label" title="点击包含，Shift+点击排除">节点</span>}
        {allNodeComps.map(comp => {
          const inc = nodeInc.includes(comp)
          const exc = nodeExc.includes(comp)
          return <button key={`n-${comp}`} type="button" title={`${comp}（点击包含，Shift+点击排除）`}
            className={`wg-chip${inc ? ' wg-chip-inc' : exc ? ' wg-chip-exc' : ''}`}
            aria-pressed={inc || exc}
            onClick={e => toggleCompChip('node', comp, e.shiftKey)}>
            {shortComp(comp)}
          </button>
        })}
        {allEdgeComps.length > 0 && <span className="wg-chip-label" title="点击包含，Shift+点击排除">边</span>}
        {allEdgeComps.map(comp => {
          const inc = edgeInc.includes(comp)
          const exc = edgeExc.includes(comp)
          return <button key={`e-${comp}`} type="button" title={`${comp}（点击包含，Shift+点击排除）`}
            className={`wg-chip${inc ? ' wg-chip-inc' : exc ? ' wg-chip-exc' : ''}`}
            aria-pressed={inc || exc}
            onClick={e => toggleCompChip('edge', comp, e.shiftKey)}>
            {shortComp(comp)}
          </button>
        })}
      </div>}
    </div>}

    <div>
      {result?.truncated && <div className="wg-banner" role="status">
        <TriangleAlert size={13}/>
        <span>图结果已截断（当前权限下省略 {result.omitted_nodes} 个节点 / {result.omitted_edges} 条边），请缩小筛选或指定种子展开。</span>
      </div>}
      {(error || clickError) && <div className="error" role="alert">{error || clickError}</div>}
      <div className="wg-status-bar">
        <span>
          {loading ? '正在加载世界图…' : `${layout.nodes.length} 节点 · ${layout.edges.length} 边`}
          {result ? ` · 修订 ${result.revision}` : ''}
          {studio.client.editGraph ? ' · 点击节点或边可编辑' : ''}
          {!lockFilters && ' · 双击节点展开邻接'}
        </span>
        <div className="wg-legend">
          {layout.groups.slice(0, 8).map(([name, color]) => <span className="wg-legend-item" key={name}>
            <i style={{ background: color }}/>{name}
          </span>)}
        </div>
      </div>
    </div>

    <div className="wg-stage">
      {!loading && !error && layout.nodes.length === 0 ? <div className="wg-empty">
        <Share2 size={24}/>
        <strong>当前筛选下没有可见节点</strong>
        <small>{hops > 0 && !activeSeed ? '请先双击节点或选择一个种子以展开邻接。' : '尝试清除搜索/筛选条件，或确认世界已初始化。'}</small>
      </div> : <svg ref={svgRef} className="wg-svg" viewBox={`0 0 ${layout.width} ${layout.height}`}
        onWheel={onWheel} onPointerDown={onSvgPointerDown} onPointerMove={onSvgPointerMove}
        onPointerUp={onSvgPointerUp} onPointerCancel={onSvgPointerUp}>
        <defs>
          <marker id="wg-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="currentColor"/>
          </marker>
        </defs>
        <g transform={`translate(${layout.width / 2 + pan.x} ${layout.height / 2 + pan.y}) scale(${zoom}) translate(${-layout.width / 2} ${-layout.height / 2})`}>
          {layout.edges.map(edge => {
            const aNode = layout.byKey.get(edge.source)
            const bNode = layout.byKey.get(edge.target)
            if (!aNode || !bNode) return null
            const a = positionOf(aNode)
            const b = positionOf(bNode)
            const active = !connected || edge.source === hover || edge.target === hover
            const isSelected = selectedKey === edge.key
            const selfLoop = edge.source === edge.target
            const dx = b.x - a.x, dy = b.y - a.y
            const dist = Math.hypot(dx, dy) || 1
            const pad = 42
            const x1 = a.x + (dx / dist) * pad, y1 = a.y + (dy / dist) * Math.min(20, pad)
            const x2 = b.x - (dx / dist) * (pad + 4), y2 = b.y - (dy / dist) * Math.min(22, pad + 4)
            const mx = (x1 + x2) / 2, my = (y1 + y2) / 2
            const nx = -dy / dist, ny = dx / dist
            const cx = mx + nx * edge.curve, cy = my + ny * edge.curve
            const d = selfLoop
              ? `M ${a.x + 26} ${a.y - 16} C ${a.x + 68} ${a.y - 58}, ${a.x - 68} ${a.y - 58}, ${a.x - 26} ${a.y - 16}`
              : `M ${x1} ${y1} Q ${cx} ${cy} ${x2} ${y2}`
            const lx = selfLoop ? a.x : (x1 + 2 * cx + x2) / 4
            const ly = selfLoop ? a.y - 46 : (y1 + 2 * cy + y2) / 4 - 4
            return <g key={edge.key} data-edge className={`wg-edge${active || isSelected ? ' wg-active' : ' wg-dim'}`}
              onClick={() => handleEdgeClick(edge.raw)}>
              <title>{edge.raw.id.id.id} ({edge.raw.comps.join(', ')})</title>
              <path d={d} markerEnd="url(#wg-arrow)"/>
              <path d={d} style={{ stroke: 'transparent', strokeWidth: 18, fill: 'none' }}/>
              {edge.label && <text x={lx} y={ly} textAnchor="middle">{edge.label}</text>}
            </g>
          })}
          {layout.nodes.map(node => {
            const p = positionOf(node)
            const active = !connected || connected.has(node.key)
            const selected = selectedKey === node.key
            const isSeed = effectiveHops > 0 && seedKey === node.key
            const text = node.label.length > 14 ? node.label.slice(0, 13) + '…' : node.label
            const sub = node.raw.id.id.id !== node.label
              ? (node.raw.id.id.id.length > 16 ? node.raw.id.id.id.slice(0, 15) + '…' : node.raw.id.id.id)
              : ''
            const boxW = Math.max(92, Math.min(148, text.length * 11 + 24))
            const boxH = sub ? 40 : 30
            return <g key={node.key} data-node
              className={`wg-node${active ? '' : ' wg-dim'}${selected ? ' wg-selected' : ''}${isSeed ? ' wg-seed' : ''}`}
              transform={`translate(${p.x} ${p.y})`}
              onMouseEnter={() => setHover(node.key)}
              onMouseLeave={() => setHover(null)}
              onPointerDown={e => {
                if (e.button !== 0) return
                e.stopPropagation()
                dragMovedRef.current = false
                const cur = offsets[node.key] ?? { x: 0, y: 0 }
                nodeDrag.current = { key: node.key, pointerId: e.pointerId, captured: false, startX: e.clientX, startY: e.clientY, origX: cur.x, origY: cur.y, moved: false }
              }}
              onClick={e => {
                e.stopPropagation()
                if (dragMovedRef.current) { dragMovedRef.current = false; return }
                handleNodeClick(node)
              }}
              onDoubleClick={e => {
                e.stopPropagation()
                handleNodeDoubleClick(node)
              }}>
              <title>{`${node.label} (${node.raw.id.id.id})\n组件: ${node.raw.comps.join(', ') || '无'}`}</title>
              <rect x={-boxW / 2} y={-boxH / 2} width={boxW} height={boxH} rx={8} stroke={node.color}/>
              <text x={0} y={sub ? -2 : 4} textAnchor="middle">{text}</text>
              {sub && <text className="wg-node-sub" x={0} y={12} textAnchor="middle">{sub}</text>}
            </g>
          })}
        </g>
      </svg>}
    </div>
    {createMode && <GraphCreateModal
      mode={createMode}
      initialScope={studio.scope}
      initialSrc={createMode === 'edge' && studio.selection?.t === 'ref' && (studio.selection.v as EntityRef).id.kind === 'node'
        ? (studio.selection.v as EntityRef).id.id
        : ''}
      close={() => setCreateMode(null)}
      created={(rev, ref, details) => {
        studio.select({ t: 'ref', v: ref }, {
          kind: details.kind, id: { t: 'ref', v: ref }, comps: details.comps,
          props: details.props, src: details.src, dst: details.dst,
        })
        setNonce(n => n + 1)
        studio.notifyGraphMutated?.(rev, { t: 'ref', v: ref })
      }}
    />}
  </div>
}
