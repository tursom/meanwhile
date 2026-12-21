import { useMemo, useState } from 'react'
import {
  ArrowLeft, BookOpen, Code2, Copy, CopyPlus, LayoutDashboard, Lock, Map as MapIcon,
  Play, Plus, Redo2, Save, ScrollText, ShieldAlert, Sparkles, Trash2, Undo2,
} from 'lucide-react'
import { routes } from '../gen/client'
import { ApiError, unwrap, useSession } from '../session'
import {
  FIELD_TYPE_OPTIONS, forkDraft, formatFieldSummary,
  parseMwDraft, serializeMwDraft, suggestForkId, validateNewPackId,
  type MwComponent, type MwDraft, type MwField,
} from './mwModel'
import { SceneCanvas } from './SceneCanvas'
import { RulesBuilder } from './RulesBuilder'
import { StudioPreviewTab } from './StudioPreviewTab'
import { forkStudioYaml, suggestFocusNodes } from './mwStudio'
import { TypeBadge, TypedValueInput } from './TypedValueInput'
import './library.css'

export interface EditorTarget {
  id: string
  origin: 'builtin' | 'user'
  editable: boolean
  isNew?: boolean
  studioYaml: string | null
  initialDraft: MwDraft
}

type EditorTab = 'guide' | 'components' | 'scene' | 'blocks' | 'studio'

function friendlyError(err: unknown): string {
  if (err instanceof ApiError) {
    const info = err.detail
    const reason = typeof info.context?.reason === 'string' ? info.context.reason : ''
    if (reason === 'builtin_read_only') return '内置标准包为只读，请点击「另存为我的资源包」保存副本。'
    if (reason === 'protected_namespace') return 'std.、rpg.、km.、rules.、story. 为保留前缀，请改用 my. 开头的新编号。'
    if (info.code === 'VERSION_CONFLICT') return '资源库已在其他地方更新，请返回目录刷新后再保存。'
    if (info.code === 'COMPILE_ERROR') {
      const line = typeof info.context?.line === 'number' ? `（第 ${info.context.line} 行）` : ''
      return `规则校验未通过${line}：${info.detail}`
    }
    return info.detail || info.code
  }
  return String(err)
}

export function LibraryEditor({
  target,
  libraryRevision,
  existingIds,
  initialNotice = '',
  onBack,
  onSaved,
  onOpenWorkspace,
}: {
  target: EditorTarget
  libraryRevision: string
  existingIds: Set<string>
  initialNotice?: string
  onBack: () => void
  onSaved: (nextTarget: EditorTarget, message: string) => void
  onOpenWorkspace?: (workspaceId: string) => void
}) {
  const { sdk, cache } = useSession()
  const [draft, setDraft] = useState<MwDraft>(target.initialDraft)
  const [studioYaml, setStudioYaml] = useState<string | null>(target.studioYaml)
  const [past, setPast] = useState<MwDraft[]>([])
  const [future, setFuture] = useState<MwDraft[]>([])
  const [tab, setTab] = useState<EditorTab>('guide')
  const [selectedComp, setSelectedComp] = useState<number>(0)
  const [showSource, setShowSource] = useState(false)
  const [dirty, setDirty] = useState(Boolean(target.isNew))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState(initialNotice)
  const [forkOpen, setForkOpen] = useState(false)
  const [forkId, setForkId] = useState('')
  const [forkTitle, setForkTitle] = useState('')
  const [playtestOpen, setPlaytestOpen] = useState(false)
  const [playtestName, setPlaytestName] = useState('')
  const [playtestScope, setPlaytestScope] = useState('main')
  const [playtestNodes, setPlaytestNodes] = useState('')

  const isBuiltin = target.origin === 'builtin'
  const sourceText = useMemo(() => serializeMwDraft(draft), [draft])
  const forkError = useMemo(() => validateNewPackId(forkId, existingIds), [forkId, existingIds])

  function updateDraft(updater: (prev: MwDraft) => MwDraft) {
    setDraft(prev => {
      const next = updater(prev)
      setPast(history => [...history.slice(-39), prev])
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
    setFuture(h => [draft, ...h.slice(0, 39)])
    setDraft(prev)
    setDirty(true)
  }

  function redo() {
    if (!future.length) return
    const next = future[0]
    setFuture(h => h.slice(1))
    setPast(h => [...h.slice(-39), draft])
    setDraft(next)
    setDirty(true)
  }

  function openForkDialog() {
    setForkId(suggestForkId(draft.packId, existingIds))
    setForkTitle(draft.guide.title || '')
    setError('')
    setForkOpen(true)
  }

  async function saveDirect() {
    if (isBuiltin || busy) return
    setBusy(true); setError(''); setNotice('')
    try {
      await unwrap(sdk.PUT(routes.LibraryPacksPkg, {
        params: { path: { pkg: target.id } },
        body: {
          expected_revision: libraryRevision,
          mw_source: sourceText,
          studio_yaml: studioYaml,
        },
      }))
      cache.invalidate({ topic: 'library.packs', workspace_id: '', branch: 'main' })
      setDirty(false)
      const msg = `${target.id} 已通过编译并保存`
      setNotice(msg)
      onSaved({ ...target, isNew: false, studioYaml, initialDraft: draft }, msg)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  async function saveFork() {
    if (forkError || busy) return
    const newId = forkId.trim()
    const forked = forkDraft(draft, newId, forkTitle.trim() || draft.guide.title)
    const forkedSource = serializeMwDraft(forked)
    const forkedStudio = forkStudioYaml(studioYaml, draft.packId, newId)
    setBusy(true); setError(''); setNotice('')
    try {
      await unwrap(sdk.PUT(routes.LibraryPacksPkg, {
        params: { path: { pkg: newId } },
        body: {
          expected_revision: libraryRevision,
          mw_source: forkedSource,
          studio_yaml: forkedStudio,
        },
      }))
      cache.invalidate({ topic: 'library.packs', workspace_id: '', branch: 'main' })
      const savedDraft = parseMwDraft(forkedSource)
      setDraft(savedDraft)
      setStudioYaml(forkedStudio)
      setPast([])
      setFuture([])
      setDirty(false)
      setForkOpen(false)
      const msg = `已另存为你的资源包 ${newId}`
      setNotice(msg)
      onSaved({
        id: newId,
        origin: 'user',
        editable: true,
        isNew: false,
        studioYaml: forkedStudio,
        initialDraft: savedDraft,
      }, msg)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  function openPlaytestDialog() {
    const short = target.id.includes('.') ? target.id.slice(target.id.lastIndexOf('.') + 1) : target.id
    const tag = Math.random().toString(36).slice(2, 6)
    setPlaytestName(`试玩-${short}-${tag}`)
    setPlaytestScope('main')
    setPlaytestNodes(suggestFocusNodes(draft).join(', '))
    setError('')
    setPlaytestOpen(true)
  }

  async function launchPlaytest() {
    if (busy) return
    const id = playtestName.trim()
    const scope = playtestScope.trim() || 'main'
    const nodes = playtestNodes.split(/[\n,，]/).map(s => s.trim()).filter(Boolean)
    if (!id || /[/\\]/.test(id) || ['.', '..'].includes(id) || new Set(nodes).size !== nodes.length) {
      setError('请填写有效的临时工作区名称和不重复的初始节点。')
      return
    }
    setBusy(true); setError('')
    try {
      await unwrap(sdk.POST(routes.Workspaces, {
        body: {
          id,
          initial_nodes: { [scope]: nodes },
          packs: [target.id],
          revision: libraryRevision,
        },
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

  function handlePrimarySave() {
    if (isBuiltin) openForkDialog()
    else saveDirect()
  }

  function addComponent() {
    const base = 'NewCard'
    let name = base
    let n = 1
    const names = new Set(draft.components.map(c => c.name))
    while (names.has(name)) { name = `${base}${n++}` }
    updateDraft(prev => ({
      ...prev,
      components: [...prev.components, {
        name,
        target: 'node',
        fields: [{ name: 'label', type: 'str', defaultVal: '""' }],
      }],
    }))
    setSelectedComp(draft.components.length)
  }

  function patchComponent(index: number, patch: Partial<MwComponent>) {
    updateDraft(prev => ({
      ...prev,
      components: prev.components.map((comp, i) => (i === index ? { ...comp, ...patch } : comp)),
    }))
  }

  function removeComponent(index: number) {
    updateDraft(prev => ({
      ...prev,
      components: prev.components.filter((_, i) => i !== index),
    }))
    setSelectedComp(i => Math.max(0, Math.min(i, draft.components.length - 2)))
  }

  function patchField(compIdx: number, fieldIdx: number, patch: Partial<MwField>) {
    updateDraft(prev => ({
      ...prev,
      components: prev.components.map((comp, i) => {
        if (i !== compIdx) return comp
        return {
          ...comp,
          fields: comp.fields.map((f, j) => (j === fieldIdx ? { ...f, ...patch, raw: undefined } : f)),
        }
      }),
    }))
  }

  function addField(compIdx: number) {
    updateDraft(prev => ({
      ...prev,
      components: prev.components.map((comp, i) => {
        if (i !== compIdx) return comp
        const names = new Set(comp.fields.map(f => f.name))
        let name = 'note'
        let n = 1
        while (names.has(name)) name = `field_${n++}`
        return { ...comp, fields: [...comp.fields, { name, type: 'str', defaultVal: '""' }] }
      }),
    }))
  }

  function removeField(compIdx: number, fieldIdx: number) {
    updateDraft(prev => ({
      ...prev,
      components: prev.components.map((comp, i) => (
        i === compIdx ? { ...comp, fields: comp.fields.filter((_, j) => j !== fieldIdx) } : comp
      )),
    }))
  }

  const activeComp = draft.components[selectedComp]
  const isBaseLibrary = isBuiltin && !target.id.startsWith('story.')

  return <div className="lib-editor-shell">
    <div className="lib-editor-bar">
      <div className="row">
        <button onClick={() => {
          if (dirty && !confirm('有未保存的修改，确定返回目录？')) return
          onBack()
        }}><ArrowLeft size={15}/>返回目录</button>
        <div>
          <div className="lib-pack-title">
            <strong>{draft.guide.title || target.id}</strong>
            <span className="chip">{target.id} @{draft.version}</span>
            <span className={`lib-badge ${isBuiltin ? 'readonly' : 'user'}`}>
              {isBuiltin ? <><Lock size={11}/>标准库只读</> : '我的资源包'}
            </span>
            {dirty && <span className="lib-badge">未保存更改</span>}
          </div>
          {draft.uses.length > 0 && <small className="muted">
            依赖：{draft.uses.map(u => `${u.id}@${u.version}`).join('、')}
          </small>}
        </div>
      </div>
      <div className="row">
        <button aria-label="撤销" disabled={!past.length || busy} onClick={undo}><Undo2 size={15}/></button>
        <button aria-label="重做" disabled={!future.length || busy} onClick={redo}><Redo2 size={15}/></button>
        <button aria-pressed={showSource} onClick={() => setShowSource(v => !v)}>
          <Code2 size={15}/>{showSource ? '收起源码' : '查看源码'}
        </button>
        {onOpenWorkspace && !isBuiltin && !target.isNew && (
          <button disabled={busy || dirty} title={dirty ? '请先保存修改后再试运行' : '创建临时工作区并立即进入世界工作台'}
            onClick={openPlaytestDialog}>
            <Play size={15}/>试运行
          </button>
        )}
        {!isBuiltin && <button disabled={busy} onClick={openForkDialog}><CopyPlus size={15}/>另存副本</button>}
        <button className="primary" disabled={busy} onClick={handlePrimarySave}>
          {isBuiltin ? <><CopyPlus size={15}/>另存为我的资源包</> : <><Save size={15}/>保存</>}
        </button>
      </div>
    </div>

    {isBuiltin && <div className="lib-banner" role="note">
      <span className="row"><ShieldAlert size={16}/>
        这是内置只读资源包。你可以自由修改预览，点击保存时会自动另存为你自己的资源包（不会改动原标准库）。
      </span>
    </div>}
    {error && <p className="error" role="alert">{error}</p>}
    {notice && <div className="lib-banner ok" role="status">{notice}</div>}

    <div className="lib-tabs" role="tablist" aria-label="创作分区">
      <button role="tab" aria-selected={tab === 'guide'} onClick={() => setTab('guide')}>
        <BookOpen size={14}/>简介与主持手册
      </button>
      <button role="tab" aria-selected={tab === 'components'} onClick={() => setTab('components')}>
        <Sparkles size={14}/>设定卡片 ({draft.components.length})
      </button>
      <button role="tab" aria-selected={tab === 'scene'} onClick={() => setTab('scene')}>
        <MapIcon size={14}/>开局布置
      </button>
      <button role="tab" aria-selected={tab === 'blocks'} onClick={() => setTab('blocks')}>
        <ScrollText size={14}/>操作与事件 ({draft.rawBlocks.length})
      </button>
      <button role="tab" aria-selected={tab === 'studio'} onClick={() => setTab('studio')}>
        <LayoutDashboard size={14}/>看板预览
      </button>
    </div>

    <div className={`lib-editor-grid ${showSource ? 'with-source' : ''}`}>
      <div className="panel stack">
        {tab === 'guide' && <>
          <div>
            <h2>简介与主持手册</h2>
            <p className="muted">告诉主持人这个世界是什么氛围、有哪些开局规则和情境提示。</p>
          </div>
          <label>故事 / 资源包中文标题
            <input value={draft.guide.title} placeholder="例如：雾港夜航"
              onChange={e => updateDraft(p => ({ ...p, guide: { ...p.guide, present: true, title: e.target.value } }))}/>
          </label>
          <label>主持人角色与叙事风格
            <textarea rows={3} value={draft.guide.role}
              placeholder="例如：主持一座海边小镇的悬疑调查，从环境声音与细节切入。"
              onChange={e => updateDraft(p => ({ ...p, guide: { ...p.guide, present: true, role: e.target.value } }))}/>
          </label>
          <div className="stack">
            <div className="between">
              <h3>主持规则</h3>
              <button onClick={() => updateDraft(p => ({
                ...p, guide: { ...p.guide, present: true, rules: [...p.guide.rules, ''] },
              }))}><Plus size={14}/>添加规则</button>
            </div>
            {draft.guide.rules.length === 0 && <p className="muted">暂无规则，可点击右上角添加。</p>}
            {draft.guide.rules.map((rule, idx) => <div className="lib-list-row" key={idx}>
              <input value={rule} placeholder="写一条给主持人的提醒…"
                onChange={e => updateDraft(p => ({
                  ...p,
                  guide: {
                    ...p.guide,
                    present: true,
                    rules: p.guide.rules.map((r, i) => (i === idx ? e.target.value : r)),
                  },
                }))}/>
              <button aria-label={`删除规则 ${idx + 1}`} onClick={() => updateDraft(p => ({
                ...p, guide: { ...p.guide, rules: p.guide.rules.filter((_, i) => i !== idx) },
              }))}><Trash2 size={14}/></button>
            </div>)}
          </div>

          <div className="stack">
            <div className="between">
              <h3>情境提示</h3>
              <button onClick={() => updateDraft(p => ({
                ...p, guide: { ...p.guide, present: true, notes: [...p.guide.notes, { when: '', text: '' }] },
              }))}><Plus size={14}/>添加提示</button>
            </div>
            {draft.guide.notes.length === 0 && <p className="muted">当满足某个条件时，自动提醒主持人注意什么。</p>}
            {draft.guide.notes.map((note, idx) => <div className="lib-field-card" key={idx}>
              <div className="between">
                <small className="muted">提示 #{idx + 1}</small>
                <button aria-label={`删除提示 ${idx + 1}`} onClick={() => updateDraft(p => ({
                  ...p, guide: { ...p.guide, notes: p.guide.notes.filter((_, i) => i !== idx) },
                }))}><Trash2 size={14}/></button>
              </div>
              <label>触发条件（保留原条件表达式）
                <input value={note.when} placeholder="例如：actor lacks std.spatial::Scene"
                  onChange={e => updateDraft(p => ({
                    ...p,
                    guide: {
                      ...p.guide,
                      notes: p.guide.notes.map((n, i) => (i === idx ? { ...n, when: e.target.value } : n)),
                    },
                  }))}/>
              </label>
              <label>显示给主持人的提示语
                <input value={note.text} placeholder="写下想提醒的话…"
                  onChange={e => updateDraft(p => ({
                    ...p,
                    guide: {
                      ...p.guide,
                      notes: p.guide.notes.map((n, i) => (i === idx ? { ...n, text: e.target.value } : n)),
                    },
                  }))}/>
              </label>
            </div>)}
          </div>

          {draft.guide.rawRest.length > 0 && <details>
            <summary className="muted">已保留的进阶引导配置（{draft.guide.rawRest.length} 项，保存时原样保留）</summary>
            <pre>{draft.guide.rawRest.join('\n')}</pre>
          </details>}
        </>}

        {tab === 'components' && <>
          <div className="between">
            <div>
              <h2>设定卡片</h2>
              <p className="muted">定义角色、地点、物品或通道需要记录哪些属性。</p>
            </div>
            <button onClick={addComponent}><Plus size={14}/>新增卡片</button>
          </div>
          {draft.components.length === 0 ? <p className="muted">当前包还没有设定卡片，可点击右上角新增。</p> : (
            <div className="lib-comp-layout">
              <div className="lib-comp-list" aria-label="卡片列表">
                {draft.components.map((comp, idx) => <button key={idx} className="lib-comp-item"
                  aria-pressed={selectedComp === idx} onClick={() => setSelectedComp(idx)}>
                  <span><strong>{comp.name}</strong></span>
                  <small>{comp.target === 'node' ? '对象' : '连线'} · {comp.raw ? '原样保留' : `${comp.fields.length} 栏`}</small>
                </button>)}
              </div>
              {activeComp && <div className="lib-field-card">
                <div className="between">
                  <h3>{activeComp.name}</h3>
                  <button className="danger" onClick={() => removeComponent(selectedComp)}>
                    <Trash2 size={14}/>删除卡片
                  </button>
                </div>
                {activeComp.raw ? <>
                  <p className="muted">这张卡片包含进阶内嵌规则，当前以只读方式原样保留，保存时不会丢失任何内容。</p>
                  <pre>{activeComp.raw}</pre>
                </> : <>
                  <div className="lib-field-grid">
                    <label>卡片标识（英文/中文）
                      <input value={activeComp.name}
                        onChange={e => patchComponent(selectedComp, { name: e.target.value })}/>
                    </label>
                    <label>挂载在
                      <select value={activeComp.target}
                        onChange={e => patchComponent(selectedComp, { target: e.target.value as 'node' | 'edge' })}>
                        <option value="node">角色 / 地点 / 物品（节点）</option>
                        <option value="edge">路线 / 关系（连线）</option>
                      </select>
                    </label>
                    <label>前置依赖卡片（可选）
                      <input value={activeComp.requires ?? ''} placeholder="如 std.spatial::Spatial"
                        onChange={e => patchComponent(selectedComp, { requires: e.target.value || undefined })}/>
                    </label>
                  </div>
                  <div className="between">
                    <h4>属性栏</h4>
                    <button onClick={() => addField(selectedComp)}><Plus size={14}/>添加属性</button>
                  </div>
                  {activeComp.fields.length === 0 && <p className="muted">无属性（作为纯标签标记使用）。</p>}
                  {activeComp.fields.map((field, fIdx) => field.raw ? (
                    <div className="lib-field-card" key={fIdx}>
                      <div className="between">
                        <small className="muted">进阶字段（原样保留）</small>
                        <button aria-label={`删除属性 ${field.name}`} onClick={() => removeField(selectedComp, fIdx)}>
                          <Trash2 size={14}/>
                        </button>
                      </div>
                      <pre>{field.raw}</pre>
                    </div>
                  ) : (
                    <div className="lib-field-card" key={fIdx}>
                      <div className="between">
                        <span className="row" style={{ gap: 6 }}>
                          <small className="muted">{field.name || '未命名'}</small>
                          <TypeBadge type={field.type}/>
                          <small className="muted">{formatFieldSummary(field)}</small>
                        </span>
                        <button aria-label={`删除属性 ${field.name}`} onClick={() => removeField(selectedComp, fIdx)}>
                          <Trash2 size={14}/>
                        </button>
                      </div>
                      <div className="lib-field-grid">
                        <label>属性名
                          <input value={field.name}
                            onChange={e => patchField(selectedComp, fIdx, { name: e.target.value })}/>
                        </label>
                        <label>类型
                          <select value={field.type}
                            onChange={e => patchField(selectedComp, fIdx, { type: e.target.value })}>
                            {!FIELD_TYPE_OPTIONS.some(o => o.value === field.type) &&
                              <option value={field.type}>{field.type}</option>}
                            {FIELD_TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                          </select>
                        </label>
                        <label>默认值（可选）
                          <TypedValueInput
                            value={field.defaultVal ?? ''}
                            expectedType={field.type}
                            allowVarToggle={false}
                            ariaLabel={`${field.name} 默认值`}
                            placeholder={field.type === 'str' ? '直接输入默认文字' : '默认数值'}
                            onChange={nextRaw => patchField(selectedComp, fIdx, { defaultVal: nextRaw || undefined })}
                          />
                        </label>
                      </div>
                    </div>
                  ))}
                  <label>组件约束（可选）
                    <textarea rows={3} spellCheck={false} value={activeComp.checks ?? ''}
                      placeholder="check HpRange: hp >= 0 and hp <= 100"
                      onChange={e => patchComponent(selectedComp, { checks: e.target.value })}/>
                  </label>
                </>}
              </div>}
            </div>
          )}
        </>}

        {tab === 'scene' && <SceneCanvas draft={draft} onChange={updateDraft}/>}

        {tab === 'blocks' && <RulesBuilder draft={draft} onChange={updateDraft}/>}

        {tab === 'studio' && <StudioPreviewTab
          draft={draft}
          studioYaml={studioYaml}
          onChangeYaml={next => { setStudioYaml(next); setDirty(true); setError(''); setNotice('') }}
        />}
      </div>

      {showSource && <aside className="panel lib-source-pane" aria-label="源码预览">
        <div className="between">
          <h3>源码预览 (.mw)</h3>
          <button onClick={() => navigator.clipboard?.writeText(sourceText).then(() => setNotice('已复制源码'))}>
            <Copy size={14}/>复制
          </button>
        </div>
        <small className="muted">保存时会自动编译校验此源码，并同步生成标准蓝图。</small>
        <pre>{sourceText}</pre>
      </aside>}
    </div>

    {forkOpen && <div className="lib-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="fork-dialog-title">
      <div className="lib-modal">
        <h2 id="fork-dialog-title">另存为我的资源包</h2>
        <p className="muted">
          将当前内容保存为你自己的独立副本（版本从 @1 开始），外部标准库依赖保持不变。
        </p>
        {isBaseLibrary && <div className="lib-banner">
          <span>副本不会替换原标准包；新建存档时勾选你的副本即可生效。</span>
        </div>}
        <label>新资源包编号（英文，建议 my. 开头）
          <input value={forkId} onChange={e => setForkId(e.target.value)} placeholder="my.story_copy" autoFocus/>
        </label>
        {forkError && <small className="error">{forkError}</small>}
        <label>中文名称（可选）
          <input value={forkTitle} onChange={e => setForkTitle(e.target.value)} placeholder="例如：我的改编剧本"/>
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

    {playtestOpen && <div className="lib-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="playtest-dialog-title">
      <div className="lib-modal">
        <h2 id="playtest-dialog-title">启动试运行沙盒</h2>
        <p className="muted">
          使用当前已保存的 <strong>{target.id}</strong> 创建一个临时工作区，并立即跳转至「世界工作台」体验效果。
        </p>
        <label>临时工作区名称
          <input value={playtestName} onChange={e => setPlaytestName(e.target.value)} autoFocus/>
        </label>
        <label>作用域
          <input value={playtestScope} onChange={e => setPlaytestScope(e.target.value)}/>
        </label>
        <label>初始节点（用逗号分隔）
          <input value={playtestNodes} onChange={e => setPlaytestNodes(e.target.value)} placeholder="ward, passenger"/>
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
