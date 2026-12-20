import { useMemo, useRef, useState } from 'react'
import { dump, load, JSON_SCHEMA } from 'js-yaml'
import {
  ArrowLeft, BookOpen, Code2, CopyPlus, Link2, Map as MapIcon, Play, Plus, Redo2,
  Save, ScrollText, Sparkles, Trash2, Undo2, Users,
} from 'lucide-react'
import { routes } from '../gen/client'
import { ApiError, unwrap, useSession } from '../session'
import { FIELD_TYPE_OPTIONS, suggestForkId, validateNewPackId } from './mwModel'
import { layoutScenePlaces, type NodePosition } from './mwScene'
import {
  addDocPlace, addDocRoute, decodeDocLiteral, extractDocScene, forkBlueprintDoc,
  getDocComponents, getDocGuide, getDocMeta, listInitActions, removeDocNode,
  removeDocRoute, setDocComponent, setDocGuide, updateDocEntityField, updateDocPlace,
  updateDocRouteOpen, type BlueprintDoc, type DocFieldDef,
} from './docModel'
import './library.css'

export interface DocEditorTarget {
  id: string
  origin: 'builtin' | 'user'
  editable: boolean
  initialDoc: BlueprintDoc
}

type DocTab = 'guide' | 'components' | 'scene' | 'entities' | 'overview'

const SVG_W = 640
const SVG_H = 380

function friendlyError(err: unknown): string {
  if (err instanceof ApiError) {
    const info = err.detail
    const reason = typeof info.context?.reason === 'string' ? info.context.reason : ''
    if (reason === 'builtin_read_only') return '内置标准包为只读，请点击「另存为我的资源包」保存副本。'
    if (reason === 'protected_namespace') return 'std.、rpg.、km.、rules.、story. 为保留前缀，请改用 my. 开头的新编号。'
    if (info.code === 'VERSION_CONFLICT') return '资源库已在其他地方更新，请返回目录刷新后再保存。'
    return info.detail || info.code
  }
  return String(err)
}

export function DocumentEditor({
  target,
  libraryRevision,
  existingIds,
  initialNotice = '',
  onBack,
  onSaved,
  onOpenWorkspace,
}: {
  target: DocEditorTarget
  libraryRevision: string
  existingIds: Set<string>
  initialNotice?: string
  onBack: () => void
  onSaved: (nextTarget: DocEditorTarget, message: string) => void
  onOpenWorkspace?: (workspaceId: string) => void
}) {
  const { sdk, cache } = useSession()
  const [doc, setDoc] = useState<BlueprintDoc>(target.initialDoc)
  const [past, setPast] = useState<BlueprintDoc[]>([])
  const [future, setFuture] = useState<BlueprintDoc[]>([])
  const [tab, setTab] = useState<DocTab>('scene')
  const [selectedComp, setSelectedComp] = useState(0)
  const [selectedEntity, setSelectedEntity] = useState(0)
  const [showYaml, setShowYaml] = useState(false)
  const [rawYaml, setRawYaml] = useState('')
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState(initialNotice)

  // Scene state
  const initActions = useMemo(() => listInitActions(doc), [doc])
  const [activeAction, setActiveAction] = useState<string>(() => listInitActions(target.initialDoc)[0] ?? '')
  const currentAction = initActions.includes(activeAction) ? activeAction : (initActions[0] ?? '')
  const scene = useMemo(() => (currentAction ? extractDocScene(doc, currentAction) : { places: [], routes: [], entities: [] }), [doc, currentAction])
  const [selectedPlace, setSelectedPlace] = useState('')
  const [selectedRoute, setSelectedRoute] = useState('')
  const [newRouteA, setNewRouteA] = useState('')
  const [newRouteB, setNewRouteB] = useState('')
  const [customPos, setCustomPos] = useState<Record<string, NodePosition>>({})
  const [dragging, setDragging] = useState<string | null>(null)
  const svgRef = useRef<SVGSVGElement>(null)

  // Fork / Playtest dialogs
  const [forkOpen, setForkOpen] = useState(false)
  const [forkId, setForkId] = useState('')
  const [forkTitle, setForkTitle] = useState('')
  const [playtestOpen, setPlaytestOpen] = useState(false)
  const [playtestName, setPlaytestName] = useState('')
  const [playtestScope, setPlaytestScope] = useState('main')
  const [playtestNodes, setPlaytestNodes] = useState('')

  const meta = useMemo(() => getDocMeta(doc), [doc])
  const guide = useMemo(() => getDocGuide(doc), [doc])
  const components = useMemo(() => getDocComponents(doc), [doc])
  const isBuiltin = target.origin === 'builtin'
  const forkError = useMemo(() => validateNewPackId(forkId, existingIds), [forkId, existingIds])

  const positions = useMemo(() => {
    const auto = layoutScenePlaces(scene.places.map(p => ({ id: p.bind, name: p.name, note: '' })), SVG_W, SVG_H)
    for (const p of scene.places) {
      if (customPos[p.bind]) auto.set(p.bind, customPos[p.bind])
    }
    return auto
  }, [scene.places, customPos])

  const yamlText = useMemo(() => dump(doc, { noRefs: true, lineWidth: 120 }), [doc])

  function updateDoc(updater: (prev: BlueprintDoc) => BlueprintDoc) {
    setDoc(prev => {
      const next = updater(prev)
      setPast(h => [...h.slice(-39), prev])
      setFuture([])
      return next
    })
    setDirty(true)
    setError('')
    setNotice('')
  }

  function undo() {
    if (!past.length) return
    const prev = past[past.length - 1]
    setPast(h => h.slice(0, -1))
    setFuture(h => [doc, ...h.slice(0, 39)])
    setDoc(prev)
    setDirty(true)
  }

  function redo() {
    if (!future.length) return
    const next = future[0]
    setFuture(h => h.slice(1))
    setPast(h => [...h.slice(-39), doc])
    setDoc(next)
    setDirty(true)
  }

  function toggleYaml() {
    if (!showYaml) setRawYaml(yamlText)
    setShowYaml(v => !v)
  }

  function applyYaml() {
    try {
      const parsed = load(rawYaml, { schema: JSON_SCHEMA })
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        throw new Error('YAML 根节点必须是对象')
      }
      updateDoc(() => parsed as BlueprintDoc)
      setNotice('已应用 YAML 修改，记得点击「保存」提交到资源库。')
    } catch (e) {
      setError(`YAML 解析失败：${String(e)}`)
    }
  }

  async function saveDirect() {
    if (isBuiltin || busy) return
    setBusy(true); setError(''); setNotice('')
    try {
      await unwrap(sdk.PUT(routes.LibraryPacksPkg, {
        params: { path: { pkg: target.id } },
        body: { expected_revision: libraryRevision, document: doc },
      }))
      cache.invalidate({ topic: 'library.packs', workspace_id: '', branch: 'main' })
      setDirty(false)
      const msg = `${target.id} 已通过编译并保存`
      setNotice(msg)
      onSaved({ ...target, initialDoc: doc }, msg)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  function openFork() {
    setForkId(suggestForkId(meta.id || target.id, existingIds))
    setForkTitle(guide.title || '')
    setError('')
    setForkOpen(true)
  }

  async function saveFork() {
    if (forkError || busy) return
    const newId = forkId.trim()
    const forked = forkBlueprintDoc(doc, newId, forkTitle.trim() || undefined)
    setBusy(true); setError(''); setNotice('')
    try {
      await unwrap(sdk.PUT(routes.LibraryPacksPkg, {
        params: { path: { pkg: newId } },
        body: { expected_revision: libraryRevision, document: forked },
      }))
      cache.invalidate({ topic: 'library.packs', workspace_id: '', branch: 'main' })
      setDoc(forked)
      setPast([])
      setFuture([])
      setDirty(false)
      setForkOpen(false)
      const msg = `已另存为你的资源包 ${newId}`
      setNotice(msg)
      onSaved({ id: newId, origin: 'user', editable: true, initialDoc: forked }, msg)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  async function launchPlaytest() {
    if (busy) return
    const id = playtestName.trim()
    const scope = playtestScope.trim() || 'main'
    const nodes = playtestNodes.split(/[\n,，]/).map(s => s.trim()).filter(Boolean)
    if (!id || /[/\\]/.test(id) || ['.', '..'].includes(id)) {
      setError('请填写有效的临时工作区名称。'); return
    }
    setBusy(true); setError('')
    try {
      await unwrap(sdk.POST(routes.Workspaces, {
        body: { id, initial_nodes: { [scope]: nodes }, packs: [target.id], revision: libraryRevision },
      }))
      cache.invalidate({ topic: 'workspace.created', workspace_id: id, branch: 'main' })
      setPlaytestOpen(false)
      onOpenWorkspace?.(id)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  const activeCompEntry = components[selectedComp]
  const activePlace = scene.places.find(p => p.bind === selectedPlace) ?? null
  const activeRoute = scene.routes.find(r => r.bind === selectedRoute) ?? null
  const activeEntity = scene.entities[selectedEntity] ?? null

  const actionKeys = Object.keys((doc.actions && typeof doc.actions === 'object' ? doc.actions : {}) as Record<string, unknown>)
  const viewKeys = Object.keys((doc.views && typeof doc.views === 'object' ? doc.views : {}) as Record<string, unknown>)
  const indexKeys = Object.keys((doc.indexes && typeof doc.indexes === 'object' ? doc.indexes : {}) as Record<string, unknown>)

  return <div className="lib-editor-shell">
    <div className="lib-editor-bar">
      <div className="row">
        <button onClick={() => {
          if (dirty && !confirm('有未保存的修改，确定返回目录？')) return
          onBack()
        }}><ArrowLeft size={15}/>返回目录</button>
        <div>
          <div className="lib-pack-title">
            <strong>{guide.title || target.id}</strong>
            <span className="chip">{target.id} v{meta.version}</span>
            <span className={`lib-badge ${isBuiltin ? 'readonly' : 'user'}`}>
              {isBuiltin ? '标准库只读' : '我的资源包'}
            </span>
            {dirty && <span className="lib-badge">未保存更改</span>}
          </div>
          {meta.requires.length > 0 && <small className="muted">
            依赖：{meta.requires.map(u => `${u.id}@${u.version}`).join('、')}
          </small>}
        </div>
      </div>
      <div className="row">
        <button aria-label="撤销" disabled={!past.length || busy} onClick={undo}><Undo2 size={15}/></button>
        <button aria-label="重做" disabled={!future.length || busy} onClick={redo}><Redo2 size={15}/></button>
        <button aria-pressed={showYaml} onClick={toggleYaml}><Code2 size={15}/>{showYaml ? '收起 YAML' : '查看/改 YAML'}</button>
        {onOpenWorkspace && !isBuiltin && (
          <button disabled={busy || dirty} title={dirty ? '请先保存修改后再试运行' : '创建临时工作区并立即进入世界工作台'}
            onClick={() => {
              const short = target.id.includes('.') ? target.id.slice(target.id.lastIndexOf('.') + 1) : target.id
              setPlaytestName(`试玩-${short}-${Math.random().toString(36).slice(2, 6)}`)
              setPlaytestScope('main')
              setPlaytestNodes('')
              setPlaytestOpen(true)
            }}><Play size={15}/>试运行</button>
        )}
        {!isBuiltin && <button disabled={busy} onClick={openFork}><CopyPlus size={15}/>另存副本</button>}
        <button className="primary" disabled={busy} onClick={() => (isBuiltin ? openFork() : saveDirect())}>
          {isBuiltin ? <><CopyPlus size={15}/>另存为我的资源包</> : <><Save size={15}/>保存</>}
        </button>
      </div>
    </div>

    {error && <p className="error" role="alert">{error}</p>}
    {notice && <div className="lib-banner ok" role="status">{notice}</div>}

    <div className="lib-tabs" role="tablist" aria-label="创作分区">
      <button role="tab" aria-selected={tab === 'scene'} onClick={() => setTab('scene')}>
        <MapIcon size={14}/>开局地图 ({scene.places.length})
      </button>
      <button role="tab" aria-selected={tab === 'entities'} onClick={() => setTab('entities')}>
        <Users size={14}/>角色与物品 ({scene.entities.length})
      </button>
      <button role="tab" aria-selected={tab === 'components'} onClick={() => setTab('components')}>
        <Sparkles size={14}/>设定卡片 ({components.length})
      </button>
      <button role="tab" aria-selected={tab === 'guide'} onClick={() => setTab('guide')}>
        <BookOpen size={14}/>简介与主持手册
      </button>
      <button role="tab" aria-selected={tab === 'overview'} onClick={() => setTab('overview')}>
        <ScrollText size={14}/>操作与视图 ({actionKeys.length + viewKeys.length})
      </button>
    </div>

    <div className={`lib-editor-grid ${showYaml ? 'with-source' : ''}`}>
      <div className="panel stack">
        {tab === 'guide' && <>
          <div>
            <h2>简介与主持手册</h2>
            <p className="muted">为你的故事补充中文标题、主持人人设和规则提示。</p>
          </div>
          <label>故事中文标题
            <input value={guide.title} placeholder="例如：傲雪峰奇遇"
              onChange={e => updateDoc(d => setDocGuide(d, { title: e.target.value }))}/>
          </label>
          <label>主持人角色与叙事风格
            <textarea rows={3} value={guide.role}
              onChange={e => updateDoc(d => setDocGuide(d, { role: e.target.value }))}/>
          </label>
          <div className="stack">
            <div className="between">
              <h3>主持规则</h3>
              <button onClick={() => updateDoc(d => setDocGuide(d, { rules: [...guide.rules, ''] }))}>
                <Plus size={14}/>添加规则
              </button>
            </div>
            {guide.rules.map((rule, idx) => <div className="lib-list-row" key={idx}>
              <input value={rule} onChange={e => updateDoc(d => setDocGuide(d, {
                rules: guide.rules.map((r, i) => (i === idx ? e.target.value : r)),
              }))}/>
              <button aria-label={`删除规则 ${idx + 1}`} onClick={() => updateDoc(d => setDocGuide(d, {
                rules: guide.rules.filter((_, i) => i !== idx),
              }))}><Trash2 size={14}/></button>
            </div>)}
          </div>
        </>}

        {tab === 'scene' && <>
          <div className="between">
            <div>
              <h2>开局地图</h2>
              <p className="muted">拖拽调整位置，点击地点改名或删除，点击连线切换「开放 / 关闭」。</p>
            </div>
            <div className="row">
              {initActions.length > 1 && (
                <select aria-label="选择开局剧本分支" value={currentAction} onChange={e => setActiveAction(e.target.value)}>
                  {initActions.map(name => <option key={name} value={name}>开局：{name}</option>)}
                </select>
              )}
              {currentAction && <button onClick={() => {
                updateDoc(d => addDocPlace(d, currentAction, `新地点 ${scene.places.length + 1}`))
              }}><Plus size={14}/>新增地点</button>}
            </div>
          </div>

          {!currentAction || scene.places.length === 0 ? (
            <p className="muted">这个资源包的开局动作里还没有地点节点。</p>
          ) : (
            <div className="lib-scene-layout">
              <div className="lib-canvas-wrap">
                <svg ref={svgRef} viewBox={`0 0 ${SVG_W} ${SVG_H}`} className="lib-scene-svg"
                  role="img" aria-label="开局地点与路线画布"
                  onPointerMove={e => {
                    if (!dragging || !svgRef.current) return
                    const rect = svgRef.current.getBoundingClientRect()
                    const x = Math.max(66, Math.min(SVG_W - 66, ((e.clientX - rect.left) / rect.width) * SVG_W))
                    const y = Math.max(36, Math.min(SVG_H - 36, ((e.clientY - rect.top) / rect.height) * SVG_H))
                    setCustomPos(prev => ({ ...prev, [dragging]: { id: dragging, x: Math.round(x), y: Math.round(y) } }))
                  }}
                  onPointerUp={() => setDragging(null)}
                  onPointerLeave={() => setDragging(null)}>
                  {scene.routes.map(route => {
                    const pa = positions.get(route.from)
                    const pb = positions.get(route.to)
                    if (!pa || !pb) return null
                    const mx = (pa.x + pb.x) / 2
                    const my = (pa.y + pb.y) / 2
                    const selected = selectedRoute === route.bind
                    return <g key={route.bind} className="lib-route-group"
                      onClick={() => { setSelectedRoute(route.bind); setSelectedPlace('') }}>
                      <line x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y} stroke="transparent" strokeWidth={14}/>
                      <line x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y}
                        className={`lib-route-line ${route.open ? 'open' : 'closed'} ${selected ? 'selected' : ''}`}/>
                      <rect x={mx - 30} y={my - 11} width={60} height={22} rx={11}
                        className={`lib-route-pill ${route.open ? 'open' : 'closed'} ${selected ? 'selected' : ''}`}/>
                      <text x={mx} y={my + 4} textAnchor="middle" className="lib-route-text">
                        {route.open ? '开放' : '关闭'}
                      </text>
                    </g>
                  })}
                  {scene.places.map(place => {
                    const pos = positions.get(place.bind)
                    if (!pos) return null
                    const label = place.name.length > 8 ? `${place.name.slice(0, 7)}…` : place.name
                    const selected = selectedPlace === place.bind
                    return <g key={place.bind} transform={`translate(${pos.x}, ${pos.y})`}
                      className="lib-place-node"
                      onPointerDown={e => {
                        e.stopPropagation()
                        setDragging(place.bind)
                        setSelectedPlace(place.bind)
                        setSelectedRoute('')
                      }}>
                      <rect x={-60} y={-24} width={120} height={48} rx={9}
                        className={`lib-place-rect ${selected ? 'selected' : ''}`}/>
                      <text y={-2} textAnchor="middle" className="lib-place-name">{label}</text>
                      <text y={14} textAnchor="middle" className="lib-place-id">{place.key}</text>
                    </g>
                  })}
                </svg>
                <div className="lib-scene-toolbar">
                  <Link2 size={14} className="muted"/>
                  <select aria-label="起点地点" value={newRouteA || scene.places[0]?.bind || ''}
                    onChange={e => setNewRouteA(e.target.value)}>
                    {scene.places.map(p => <option key={p.bind} value={p.bind}>{p.name}</option>)}
                  </select>
                  <span className="muted">↔</span>
                  <select aria-label="终点地点" value={newRouteB || scene.places[1]?.bind || ''}
                    onChange={e => setNewRouteB(e.target.value)}>
                    {scene.places.map(p => <option key={p.bind} value={p.bind}>{p.name}</option>)}
                  </select>
                  <button disabled={scene.places.length < 2} onClick={() => {
                    const a = newRouteA || scene.places[0]?.bind
                    const b = newRouteB || scene.places[1]?.bind
                    if (!a || !b || a === b) return
                    updateDoc(d => addDocRoute(d, currentAction, a, b, true))
                  }}><Plus size={14}/>连接路线</button>
                </div>
              </div>

              <div className="lib-field-card">
                {activePlace ? <>
                  <div className="between">
                    <h3>{activePlace.name}</h3>
                    <button className="danger" onClick={() => {
                      updateDoc(d => removeDocNode(d, currentAction, activePlace.bind))
                      setSelectedPlace('')
                    }}><Trash2 size={14}/>删除地点</button>
                  </div>
                  <label>地点标识
                    <input value={activePlace.id} disabled/>
                  </label>
                  <label>地点名称
                    <input value={activePlace.name}
                      onChange={e => updateDoc(d => updateDocPlace(d, currentAction, activePlace.bind, e.target.value))}/>
                  </label>
                </> : activeRoute ? <>
                  <div className="between">
                    <h3>路线：{activeRoute.id}</h3>
                    <button className="danger" onClick={() => {
                      updateDoc(d => removeDocRoute(d, currentAction, activeRoute.bind))
                      setSelectedRoute('')
                    }}><Trash2 size={14}/>删除路线</button>
                  </div>
                  <label className="row" style={{ cursor: 'pointer' }}>
                    <input type="checkbox" checked={activeRoute.open}
                      onChange={e => updateDoc(d => updateDocRouteOpen(d, currentAction, activeRoute.bind, e.target.checked))}/>
                    开局时通道已开放
                  </label>
                </> : <>
                  <h3>地图概览</h3>
                  <p className="muted">共 {scene.places.length} 个地点、{scene.routes.length} 条路线。</p>
                  <p className="muted">点击任意节点或连线即可直接修改。</p>
                </>}
              </div>
            </div>
          )}
        </>}

        {tab === 'entities' && <>
          <div className="between">
            <div>
              <h2>角色与物品</h2>
              <p className="muted">直接修改开局角色、道具、设定文本和初始属性。</p>
            </div>
            {initActions.length > 1 && (
              <select aria-label="选择开局剧本分支" value={currentAction} onChange={e => setActiveAction(e.target.value)}>
                {initActions.map(name => <option key={name} value={name}>开局：{name}</option>)}
              </select>
            )}
          </div>
          {scene.entities.length === 0 ? <p className="muted">当前开局没有其他角色或物品节点。</p> : (
            <div className="lib-comp-layout">
              <div className="lib-comp-list">
                {scene.entities.map((ent, idx) => <button key={ent.bind} className="lib-comp-item"
                  aria-pressed={selectedEntity === idx} onClick={() => setSelectedEntity(idx)}>
                  <strong>{ent.label}</strong>
                  <small>{Object.keys(ent.components).length} 张卡</small>
                </button>)}
              </div>
              {activeEntity && <div className="stack">
                <div className="between">
                  <h3>{activeEntity.label}</h3>
                  <small className="muted">{activeEntity.id}</small>
                </div>
                {Object.entries(activeEntity.components).map(([compName, fields]) => (
                  <div className="lib-field-card" key={compName}>
                    <strong>{compName}</strong>
                    {Object.entries(fields).map(([fieldName, rawVal]) => {
                      const compDef = components.find(([n]) => n === compName)?.[1]
                      const fieldType = compDef?.fields?.[fieldName]?.type ?? 'str'
                      const decoded = decodeDocLiteral(rawVal)
                      if (fieldType === 'bool') {
                        return <label className="row" key={fieldName} style={{ cursor: 'pointer' }}>
                          <input type="checkbox" checked={decoded === 'true'}
                            onChange={e => updateDoc(d => updateDocEntityField(d, currentAction, activeEntity.bind, compName, fieldName, e.target.checked ? 'true' : 'false', 'bool'))}/>
                          {fieldName}
                        </label>
                      }
                      const long = decoded.length > 48
                      return <label key={fieldName}>{fieldName}
                        {long ? (
                          <textarea rows={3} value={decoded}
                            onChange={e => updateDoc(d => updateDocEntityField(d, currentAction, activeEntity.bind, compName, fieldName, e.target.value, fieldType))}/>
                        ) : (
                          <input value={decoded}
                            onChange={e => updateDoc(d => updateDocEntityField(d, currentAction, activeEntity.bind, compName, fieldName, e.target.value, fieldType))}/>
                        )}
                      </label>
                    })}
                  </div>
                ))}
              </div>}
            </div>
          )}
        </>}

        {tab === 'components' && <>
          <div className="between">
            <div>
              <h2>设定卡片</h2>
              <p className="muted">管理角色、地点、物品或连线的属性结构。</p>
            </div>
            <button onClick={() => {
              const names = new Set(components.map(([n]) => n))
              let name = 'NewCard'
              let i = 1
              while (names.has(name)) name = `NewCard${i++}`
              updateDoc(d => setDocComponent(d, name, { target: 'node', fields: { label: { type: 'str' } } }))
              setSelectedComp(components.length)
            }}><Plus size={14}/>新增卡片</button>
          </div>
          <div className="lib-comp-layout">
            <div className="lib-comp-list">
              {components.map(([name, def], idx) => <button key={name} className="lib-comp-item"
                aria-pressed={selectedComp === idx} onClick={() => setSelectedComp(idx)}>
                <strong>{name}</strong>
                <small>{def.target === 'edge' ? '连线' : '对象'} · {Object.keys(def.fields ?? {}).length} 栏</small>
              </button>)}
            </div>
            {activeCompEntry && (() => {
              const [compName, compDef] = activeCompEntry
              const fields = Object.entries(compDef.fields ?? {})
              return <div className="lib-field-card">
                <div className="between">
                  <h3>{compName}</h3>
                  <button className="danger" onClick={() => {
                    updateDoc(d => setDocComponent(d, compName, null))
                    setSelectedComp(0)
                  }}><Trash2 size={14}/>删除卡片</button>
                </div>
                <label>挂载在
                  <select value={compDef.target} onChange={e => updateDoc(d => setDocComponent(d, compName, {
                    ...compDef, target: e.target.value as 'node' | 'edge',
                  }))}>
                    <option value="node">角色 / 地点 / 物品（节点）</option>
                    <option value="edge">路线 / 关系（连线）</option>
                  </select>
                </label>
                <div className="between">
                  <h4>属性栏</h4>
                  <button onClick={() => {
                    const existing = new Set(fields.map(([k]) => k))
                    let fname = 'note'
                    let i = 1
                    while (existing.has(fname)) fname = `field_${i++}`
                    updateDoc(d => setDocComponent(d, compName, {
                      ...compDef, fields: { ...(compDef.fields ?? {}), [fname]: { type: 'str' } },
                    }))
                  }}><Plus size={14}/>添加属性</button>
                </div>
                {fields.map(([fname, fdef]) => <div className="lib-field-grid" key={fname}>
                  <label>属性名
                    <input value={fname} disabled/>
                  </label>
                  <label>类型
                    <select value={fdef.type} onChange={e => updateDoc(d => setDocComponent(d, compName, {
                      ...compDef,
                      fields: { ...(compDef.fields ?? {}), [fname]: { ...fdef, type: e.target.value } as DocFieldDef },
                    }))}>
                      {!FIELD_TYPE_OPTIONS.some(o => o.value === fdef.type) &&
                        <option value={fdef.type}>{fdef.type}</option>}
                      {FIELD_TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                    </select>
                  </label>
                  <button style={{ alignSelf: 'end' }} aria-label={`删除属性 ${fname}`} onClick={() => {
                    const nextFields = { ...(compDef.fields ?? {}) }
                    delete nextFields[fname]
                    updateDoc(d => setDocComponent(d, compName, { ...compDef, fields: nextFields }))
                  }}><Trash2 size={14}/></button>
                </div>)}
              </div>
            })()}
          </div>
        </>}

        {tab === 'overview' && <>
          <h2>操作与视图概览</h2>
          <p className="muted">这个资源包以标准蓝图文档格式保存，以下操作、视图与索引在保存时会被完整保留。</p>
          <div className="lib-group">
            <div className="lib-group-title">开局与操作 · {actionKeys.length}</div>
            <div className="row" style={{ flexWrap: 'wrap' }}>
              {actionKeys.map(k => <span className="chip" key={k}>{k}</span>)}
            </div>
          </div>
          <div className="lib-group">
            <div className="lib-group-title">视图 · {viewKeys.length}</div>
            <div className="row" style={{ flexWrap: 'wrap' }}>
              {viewKeys.map(k => <span className="lib-badge" key={k}>{k}</span>)}
            </div>
          </div>
          <div className="lib-group">
            <div className="lib-group-title">索引 · {indexKeys.length}</div>
            <div className="row" style={{ flexWrap: 'wrap' }}>
              {indexKeys.map(k => <span className="lib-badge" key={k}>{k}</span>)}
            </div>
          </div>
        </>}
      </div>

      {showYaml && <aside className="panel lib-source-pane" aria-label="YAML 源码">
        <div className="between">
          <h3>YAML 定义</h3>
          <button onClick={applyYaml}>应用文本修改</button>
        </div>
        <textarea rows={24} spellCheck={false} value={rawYaml} onChange={e => setRawYaml(e.target.value)}/>
      </aside>}
    </div>

    {forkOpen && <div className="lib-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="doc-fork-title">
      <div className="lib-modal">
        <h2 id="doc-fork-title">另存为我的资源包</h2>
        <label>新资源包编号（建议 my. 开头）
          <input value={forkId} onChange={e => setForkId(e.target.value)} autoFocus/>
        </label>
        {forkError && <small className="error">{forkError}</small>}
        <label>中文名称（可选）
          <input value={forkTitle} onChange={e => setForkTitle(e.target.value)}/>
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button disabled={busy} onClick={() => setForkOpen(false)}>取消</button>
          <button className="primary" disabled={busy || Boolean(forkError)} onClick={saveFork}>
            <CopyPlus size={15}/>编译并另存
          </button>
        </div>
      </div>
    </div>}

    {playtestOpen && <div className="lib-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="doc-playtest-title">
      <div className="lib-modal">
        <h2 id="doc-playtest-title">启动试运行沙盒</h2>
        <p className="muted">使用 <strong>{target.id}</strong> 创建临时工作区并立即进入「世界工作台」。</p>
        <label>临时工作区名称
          <input value={playtestName} onChange={e => setPlaytestName(e.target.value)} autoFocus/>
        </label>
        <label>作用域
          <input value={playtestScope} onChange={e => setPlaytestScope(e.target.value)}/>
        </label>
        <label>初始节点（可选，用逗号分隔）
          <input value={playtestNodes} onChange={e => setPlaytestNodes(e.target.value)}/>
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button disabled={busy} onClick={() => setPlaytestOpen(false)}>取消</button>
          <button className="primary" disabled={busy} onClick={launchPlaytest}>
            <Play size={15}/>立即启动试运行
          </button>
        </div>
      </div>
    </div>}
  </div>
}
