import { useMemo, useRef, useState } from 'react'
import { Link2, Map as MapIcon, Plus, Trash2 } from 'lucide-react'
import type { MwDraft } from './mwModel'
import {
  applySceneMap, enableStarterSceneMap, extractSceneMap, layoutScenePlaces, sanitizeIdent,
  type NodePosition, type SceneMap, type ScenePlace, type SceneRoute,
} from './mwScene'

const SVG_W = 640
const SVG_H = 380

export function SceneCanvas({
  draft,
  onChange,
}: {
  draft: MwDraft
  onChange: (updater: (prev: MwDraft) => MwDraft) => void
}) {
  const sceneMap = useMemo(() => extractSceneMap(draft), [draft])
  const [customPos, setCustomPos] = useState<Record<string, NodePosition>>({})
  const [dragging, setDragging] = useState<string | null>(null)
  const [selectedPlace, setSelectedPlace] = useState<string>('')
  const [selectedRoute, setSelectedRoute] = useState<number>(-1)
  const [newRouteA, setNewRouteA] = useState('')
  const [newRouteB, setNewRouteB] = useState('')
  const svgRef = useRef<SVGSVGElement>(null)

  const positions = useMemo(() => {
    if (!sceneMap) return new Map<string, NodePosition>()
    const auto = layoutScenePlaces(sceneMap.places, SVG_W, SVG_H)
    for (const p of sceneMap.places) {
      if (customPos[p.id]) auto.set(p.id, customPos[p.id])
    }
    return auto
  }, [sceneMap, customPos])

  if (!sceneMap) {
    return <div className="stack">
      <div>
        <h2>开局布置</h2>
        <p className="muted">这个资源包还没有开局地点动作。启用后即可像画地图一样布置起点房间、地点与通道。</p>
      </div>
      <div className="lib-field-card" style={{ alignItems: 'start' }}>
        <p className="muted">
          点击下方按钮将自动引入基础空间规则（<code>std.spatial @1</code>），并创建「起点房间 — 广场」示例地图。
        </p>
        <button className="primary" onClick={() => onChange(enableStarterSceneMap)}>
          <MapIcon size={15}/>启用开局地图
        </button>
      </div>
    </div>
  }

  const activePlace = sceneMap.places.find(p => p.id === selectedPlace) ?? null
  const activeRoute = selectedRoute >= 0 ? sceneMap.routes[selectedRoute] ?? null : null

  function commitMap(next: SceneMap) {
    onChange(prev => applySceneMap(prev, next))
  }

  function addPlace() {
    if (!sceneMap) return
    const existing = new Set(sceneMap.places.map(p => p.id))
    let n = sceneMap.places.length + 1
    let id = `room_${n}`
    while (existing.has(id)) { n += 1; id = `room_${n}` }
    const nextPlace: ScenePlace = { id, name: `新地点 ${n}`, note: '' }
    commitMap({ ...sceneMap, places: [...sceneMap.places, nextPlace] })
    setSelectedPlace(id)
    setSelectedRoute(-1)
  }

  function updatePlace(id: string, patch: Partial<ScenePlace>) {
    if (!sceneMap) return
    const nextPlaces = sceneMap.places.map(p => (p.id === id ? { ...p, ...patch } : p))
    commitMap({ ...sceneMap, places: nextPlaces })
  }

  function removePlace(id: string) {
    if (!sceneMap) return
    const target = sceneMap.places.find(p => p.id === id)
    if (!target || target.isRoot) return
    commitMap({
      ...sceneMap,
      places: sceneMap.places.filter(p => p.id !== id),
      routes: sceneMap.routes.filter(r => r.a !== id && r.b !== id),
    })
    setSelectedPlace('')
  }

  function addRoute() {
    if (!sceneMap) return
    const a = newRouteA || sceneMap.places[0]?.id
    const b = newRouteB || sceneMap.places[1]?.id
    if (!a || !b || a === b) return
    const existing = new Set(sceneMap.routes.map(r => r.routeId))
    let routeId = sanitizeIdent(`${a}_${b}`, 'route')
    let n = 2
    while (existing.has(routeId)) { routeId = `${sanitizeIdent(`${a}_${b}`, 'route')}_${n++}` }
    const nextRoutes: SceneRoute[] = [...sceneMap.routes, {
      a, b, routeId, open: true, linkEvent: sceneMap.linkEvent,
    }]
    commitMap({ ...sceneMap, routes: nextRoutes })
    setSelectedRoute(nextRoutes.length - 1)
    setSelectedPlace('')
  }

  function updateRoute(idx: number, patch: Partial<SceneRoute>) {
    if (!sceneMap) return
    commitMap({
      ...sceneMap,
      routes: sceneMap.routes.map((r, i) => (i === idx ? { ...r, ...patch } : r)),
    })
  }

  function removeRoute(idx: number) {
    if (!sceneMap) return
    commitMap({ ...sceneMap, routes: sceneMap.routes.filter((_, i) => i !== idx) })
    setSelectedRoute(-1)
  }

  function handlePointerMove(e: React.PointerEvent<SVGSVGElement>) {
    if (!dragging || !svgRef.current) return
    const rect = svgRef.current.getBoundingClientRect()
    const x = Math.max(66, Math.min(SVG_W - 66, ((e.clientX - rect.left) / rect.width) * SVG_W))
    const y = Math.max(36, Math.min(SVG_H - 36, ((e.clientY - rect.top) / rect.height) * SVG_H))
    setCustomPos(prev => ({ ...prev, [dragging]: { id: dragging, x: Math.round(x), y: Math.round(y) } }))
  }

  return <div className="stack">
    <div className="between">
      <div>
        <h2>开局布置</h2>
        <p className="muted">
          拖拽调整预览位置；点击地点修改名称与备注；点击连线切换「初始开放 / 关闭」。
          （对应开局动作 <code>{sceneMap.actionName}</code>，其余设施与脚本已自动保留。）
        </p>
      </div>
      <div className="row">
        <button onClick={addPlace}><Plus size={14}/>新增地点</button>
      </div>
    </div>

    <div className="lib-scene-layout">
      <div className="lib-canvas-wrap">
        <svg
          ref={svgRef}
          viewBox={`0 0 ${SVG_W} ${SVG_H}`}
          className="lib-scene-svg"
          role="img"
          aria-label="开局地点与路线画布"
          onPointerMove={handlePointerMove}
          onPointerUp={() => setDragging(null)}
          onPointerLeave={() => setDragging(null)}
        >
          {sceneMap.routes.map((route, idx) => {
            const pa = positions.get(route.a)
            const pb = positions.get(route.b)
            if (!pa || !pb) return null
            const mx = (pa.x + pb.x) / 2
            const my = (pa.y + pb.y) / 2
            const selected = selectedRoute === idx
            return <g key={`${route.routeId}-${idx}`} className="lib-route-group"
              onClick={() => { setSelectedRoute(idx); setSelectedPlace('') }}>
              <line x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y} stroke="transparent" strokeWidth={14}/>
              <line
                x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y}
                className={`lib-route-line ${route.open ? 'open' : 'closed'} ${selected ? 'selected' : ''}`}
              />
              <rect x={mx - 30} y={my - 11} width={60} height={22} rx={11}
                className={`lib-route-pill ${route.open ? 'open' : 'closed'} ${selected ? 'selected' : ''}`}/>
              <text x={mx} y={my + 4} textAnchor="middle" className="lib-route-text">
                {route.open ? '开放' : '关闭'}
              </text>
            </g>
          })}

          {sceneMap.places.map(place => {
            const pos = positions.get(place.id)
            if (!pos) return null
            const selected = selectedPlace === place.id
            const label = place.name.length > 8 ? `${place.name.slice(0, 7)}…` : place.name
            return <g key={place.id} transform={`translate(${pos.x}, ${pos.y})`}
              className="lib-place-node"
              onPointerDown={e => {
                e.stopPropagation()
                setDragging(place.id)
                setSelectedPlace(place.id)
                setSelectedRoute(-1)
              }}>
              <rect x={-60} y={-24} width={120} height={48} rx={9}
                className={`lib-place-rect ${place.isRoot ? 'root' : ''} ${selected ? 'selected' : ''}`}/>
              <text y={-2} textAnchor="middle" className="lib-place-name">{label}</text>
              <text y={14} textAnchor="middle" className="lib-place-id">
                {place.isRoot ? `起点 · ${place.id}` : place.id}
              </text>
            </g>
          })}
        </svg>
        <div className="lib-scene-toolbar">
          <Link2 size={14} className="muted"/>
          <select aria-label="起点地点" value={newRouteA || sceneMap.places[0]?.id || ''}
            onChange={e => setNewRouteA(e.target.value)}>
            {sceneMap.places.map(p => <option key={p.id} value={p.id}>{p.name} ({p.id})</option>)}
          </select>
          <span className="muted">↔</span>
          <select aria-label="终点地点" value={newRouteB || sceneMap.places[1]?.id || ''}
            onChange={e => setNewRouteB(e.target.value)}>
            {sceneMap.places.map(p => <option key={p.id} value={p.id}>{p.name} ({p.id})</option>)}
          </select>
          <button onClick={addRoute} disabled={sceneMap.places.length < 2}>
            <Plus size={14}/>连接路线
          </button>
        </div>
      </div>

      <div className="lib-field-card">
        {activePlace ? <>
          <div className="between">
            <h3>{activePlace.name}</h3>
            {!activePlace.isRoot && <button className="danger" onClick={() => removePlace(activePlace.id)}>
              <Trash2 size={14}/>删除地点
            </button>}
          </div>
          <label>地点编号（不可重复）
            <input value={activePlace.id} disabled/>
          </label>
          <label>地点名称
            <input value={activePlace.name} onChange={e => updatePlace(activePlace.id, { name: e.target.value })}/>
          </label>
          {sceneMap.hasLandmark && <label>地标备注（给主持人看）
            <textarea rows={3} value={activePlace.note}
              onChange={e => updatePlace(activePlace.id, { note: e.target.value })}/>
          </label>}
        </> : activeRoute ? <>
          <div className="between">
            <h3>路线：{activeRoute.routeId}</h3>
            <button className="danger" onClick={() => removeRoute(selectedRoute)}>
              <Trash2 size={14}/>删除路线
            </button>
          </div>
          <small className="muted">{activeRoute.a} ↔ {activeRoute.b}</small>
          <label>路线编号
            <input value={activeRoute.routeId}
              onChange={e => updateRoute(selectedRoute, { routeId: e.target.value })}/>
          </label>
          <label className="row" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={activeRoute.open}
              onChange={e => updateRoute(selectedRoute, { open: e.target.checked })}/>
            开局时通道已开放（未勾选表示初始关闭/需打开）
          </label>
        </> : <>
          <h3>画布说明</h3>
          <p className="muted">
            当前共 <strong>{sceneMap.places.length}</strong> 个初始地点、<strong>{sceneMap.routes.length}</strong> 条路线。
          </p>
          <p className="muted">点击左侧任意地点卡片或路线圆标即可编辑名称、备注和开关状态；也可以在画布下方连接两处地点。</p>
          {sceneMap.extraBodyLines.length > 0 && <details>
            <summary className="muted">已自动保留开局内其他脚本（{sceneMap.extraBodyLines.length} 条）</summary>
            <pre>{sceneMap.extraBodyLines.join('\n')}</pre>
          </details>}
        </>}
      </div>
    </div>
  </div>
}
