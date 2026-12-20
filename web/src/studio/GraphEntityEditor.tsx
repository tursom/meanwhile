import { useEffect, useMemo, useState } from 'react'
import { ArrowRight, Braces, Check, Copy, Plus, RotateCcw, Save, Share2, Trash2 } from 'lucide-react'
import type { components } from '../gen/api'
import { useStudio } from './context'
import { display } from './studioData'
import type { Enums, Value } from './workbenchValues'
import {
  buildComponentEditOps,
  coerceFieldValue,
  compatibleComponents,
  componentFields,
  componentLabel,
  componentWithRequires,
  defaultComponentValues,
  formatValueForInput,
  newGraphRequestId,
  parseJsonStringObject,
  typeLabel,
  typeTone,
  type FieldDescriptor,
} from './worldGraphEditModel'

type S = components['schemas']
type EntityRef = S['WorldGraphNode']['id']

function JsonTree({ data }: { data: unknown }) {
  if (data === null || typeof data !== 'object') {
    return <span className="wg-json-leaf">{String(data)}</span>
  }
  if (Array.isArray(data)) {
    if (data.length === 0) return <span className="wg-json-leaf">[]</span>
    return <div className="wg-json-list">
      {data.map((item, i) => <div key={i} className="wg-json-row"><span className="wg-json-key">[{i}]</span><JsonTree data={item}/></div>)}
    </div>
  }
  const entries = Object.entries(data as Record<string, unknown>)
  if (entries.length === 0) return <span className="wg-json-leaf">{'{}'}</span>
  return <div className="wg-json-obj">
    {entries.map(([k, v]) => <div key={k} className="wg-json-row">
      <span className="wg-json-key">{k}</span>
      <JsonTree data={v}/>
    </div>)}
  </div>
}

export function TypedFieldEditor({
  field,
  rawText,
  isNull,
  error,
  enums,
  scope,
  datalistId,
  onChangeText,
  onToggleNull,
}: {
  field: FieldDescriptor
  rawText: string
  isNull: boolean
  error?: string
  enums: Enums
  scope: string
  datalistId?: string
  onChangeText(next: string): void
  onToggleNull(nextNull: boolean): void
}) {
  const [showJson, setShowJson] = useState(false)
  const parsedJson = useMemo(() => {
    if (field.inner !== 'str' || isNull) return null
    const trimmed = rawText.trim()
    if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return null
    try {
      const obj = JSON.parse(trimmed)
      return obj && typeof obj === 'object' ? obj : null
    } catch {
      return null
    }
  }, [field.inner, isNull, rawText])

  const tone = typeTone(field.type, enums)
  const badge = typeLabel(field.type, enums)
  const isLongStr = field.inner === 'str' && (rawText.length > 60 || rawText.includes('\n'))

  return <div className="wg-field-edit">
    <div className="wg-field-head">
      <span className="wg-field-name">{field.name}</span>
      <span className={`wg-type-badge wg-type-${tone}`} title={field.type}>{badge}</span>
      {parsedJson && <button type="button" className="wg-mini-link" onClick={() => setShowJson(v => !v)}>
        <Braces size={11}/>{showJson ? '收起结构' : '预览结构'}
      </button>}
      {field.optional && <label className="wg-null-toggle">
        <input type="checkbox" checked={isNull} onChange={e => onToggleNull(e.target.checked)}/>
        空
      </label>}
    </div>
    {!isNull && (
      field.enumValues ? <select value={rawText} onChange={e => onChangeText(e.target.value)} aria-label={field.name}>
        {field.enumValues.map(opt => <option key={opt} value={opt}>{opt}</option>)}
      </select>
        : field.inner === 'bool' ? <div className="wg-bool-toggle" role="group" aria-label={field.name}>
          <button type="button" aria-pressed={rawText === 'true'} onClick={() => onChangeText('true')}>是</button>
          <button type="button" aria-pressed={rawText === 'false'} onClick={() => onChangeText('false')}>否</button>
        </div>
          : field.isList ? <textarea rows={2} spellCheck={false} aria-label={field.name}
            placeholder='JSON 数组，例如 ["a", "b"]'
            value={rawText} onChange={e => onChangeText(e.target.value)}/>
            : isLongStr ? <textarea rows={3} aria-label={field.name} value={rawText}
              onChange={e => onChangeText(e.target.value)}/>
              : <input
                aria-label={field.name}
                type={field.inner === 'int' || field.inner === 'float' ? 'number' : 'text'}
                step={field.inner === 'float' ? 'any' : undefined}
                list={field.inner.startsWith('ref') && datalistId ? datalistId : undefined}
                placeholder={field.inner === 'str' ? '直接输入文字（无需引号）' : field.inner.startsWith('ref') ? `当前作用域 ${scope} 的 ID` : field.inner}
                value={rawText}
                onChange={e => onChangeText(e.target.value)}
              />
    )}
    {showJson && parsedJson && <div className="wg-json-box"><JsonTree data={parsedJson}/></div>}
    {error && <small className="wg-field-error" role="alert">{error}</small>}
  </div>
}

interface DraftState {
  comps: string[]
  raw: Record<string, Record<string, string>>
  nulls: Record<string, Record<string, boolean>>
  fieldErrors: Record<string, Record<string, string>>
}

function buildDraftFromProps(
  props: Record<string, Record<string, Value>>,
  comps: string[],
  schema: S['CompiledSummary'],
  scope: string,
): DraftState {
  const enums = schema.enums ?? {}
  const raw: Record<string, Record<string, string>> = {}
  const nulls: Record<string, Record<string, boolean>> = {}
  for (const comp of comps) {
    const info = schema.schemas[comp]
    const values = props[comp] ?? {}
    raw[comp] = {}
    nulls[comp] = {}
    if (!info) continue
    for (const field of componentFields(info, enums)) {
      const val = values[field.name]
      const isNull = val?.t === 'null' || (val === undefined && field.optional)
      nulls[comp]![field.name] = isNull
      raw[comp]![field.name] = isNull ? '' : formatValueForInput(val, scope, field.type)
    }
  }
  return { comps: [...comps], raw, nulls, fieldErrors: {} }
}

export function GraphEntityEditor({
  onExpandSeed,
}: {
  onExpandSeed(ref: EntityRef): void
}) {
  const studio = useStudio()
  const selection = studio.selection
  const inspected = studio.inspected
  const enums = studio.schema.enums ?? {}
  const canEdit = !!studio.client.editGraph

  const entityRef = selection?.t === 'ref' ? selection.v as EntityRef : undefined
  const scope = entityRef?.origin === 'persistent' ? entityRef.scope : studio.scope
  const entityKind: 'node' | 'edge' = entityRef?.id.kind === 'edge' ? 'edge' : 'node'
  const entityKey = entityRef ? `${entityRef.origin}:${scope}:${entityKind}:${entityRef.id.id}` : ''

  const [draft, setDraft] = useState<DraftState>(() => buildDraftFromProps(inspected?.props ?? {}, inspected?.comps ?? [], studio.schema, scope))
  const [addComp, setAddComp] = useState('')
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [cascadeEdges, setCascadeEdges] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [copied, setCopied] = useState(false)
  const [fetchingDetails, setFetchingDetails] = useState(false)

  // Reset draft whenever the selected entity or its server-side props change (when not dirty).
  const propsSignature = JSON.stringify({ entityKey, comps: inspected?.comps ?? [], props: inspected?.props ?? {} })
  useEffect(() => {
    setDraft(buildDraftFromProps(inspected?.props ?? {}, inspected?.comps ?? [], studio.schema, scope))
    setDirty(false)
    setConfirmDelete(false)
    setCascadeEdges(false)
    setError('')
  }, [entityKey, inspected ? propsSignature : ''])

  // When a ref is selected from a board chip without inspected details, load it from the graph endpoint.
  useEffect(() => {
    if (!entityRef || entityRef.origin !== 'persistent' || inspected || !studio.client.graph) return
    const controller = new AbortController()
    setFetchingDetails(true)
    studio.client.graph({
      branch: studio.branch,
      at: studio.revision,
      expected_lock_id: studio.lock,
      scope: entityRef.scope,
      seeds: [],
      hops: 0,
      include_isolated: true,
      node_comps: [],
      exclude_node_comps: [],
      edge_comps: [],
      exclude_edge_comps: [],
      max_nodes: 1000,
      max_edges: 2000,
    }, controller.signal).then(res => {
      if (controller.signal.aborted) return
      studio.setKnownNodes?.(res.nodes)
      if (entityKind === 'node') {
        const hit = res.nodes.find(n => n.id.origin === 'persistent' && n.id.scope === entityRef.scope && n.id.id.id === entityRef.id.id)
        if (hit) {
          studio.select({ t: 'ref', v: hit.id }, {
            kind: 'node', id: { t: 'ref', v: hit.id }, comps: hit.comps,
            props: hit.props as Record<string, Record<string, Value>>,
          })
        }
      } else {
        const hit = res.edges.find(e => e.id.origin === 'persistent' && e.id.scope === entityRef.scope && e.id.id.id === entityRef.id.id)
        if (hit) {
          studio.select({ t: 'ref', v: hit.id }, {
            kind: 'edge', id: { t: 'ref', v: hit.id }, comps: hit.comps,
            props: hit.props as Record<string, Record<string, Value>>,
            src: { t: 'ref', v: hit.src }, dst: { t: 'ref', v: hit.dst },
          })
        }
      }
      setFetchingDetails(false)
    }).catch(() => {
      if (!controller.signal.aborted) setFetchingDetails(false)
    })
    return () => controller.abort()
  }, [entityKey, !inspected, studio.revision])

  const addOptions = useMemo(
    () => compatibleComponents(studio.schema, entityKind, draft.comps),
    [studio.schema, entityKind, draft.comps],
  )

  const nodeDatalistId = `wg-nodes-${scope}`
  const scopeNodes = useMemo(
    () => (studio.knownNodes ?? []).filter(n => n.id.origin === 'persistent' && n.id.scope === scope),
    [studio.knownNodes, scope],
  )

  if (!selection) return null

  function updateField(comp: string, field: string, value: string, isNull: boolean) {
    setDirty(true)
    setNotice('')
    setDraft(prev => ({
      ...prev,
      raw: { ...prev.raw, [comp]: { ...(prev.raw[comp] ?? {}), [field]: value } },
      nulls: { ...prev.nulls, [comp]: { ...(prev.nulls[comp] ?? {}), [field]: isNull } },
      fieldErrors: { ...prev.fieldErrors, [comp]: { ...(prev.fieldErrors[comp] ?? {}), [field]: '' } },
    }))
  }

  function handleAddComp(compName: string) {
    if (!compName || draft.comps.includes(compName)) return
    const toAdd = componentWithRequires(studio.schema, compName, draft.comps)
    if (!toAdd.length) return
    setDraft(prev => {
      const nextRaw = { ...prev.raw }
      const nextNulls = { ...prev.nulls }
      for (const name of toAdd) {
        const info = studio.schema.schemas[name]
        if (!info) continue
        const defaults = defaultComponentValues(info, scope, enums)
        const r: Record<string, string> = {}
        const n: Record<string, boolean> = {}
        for (const field of componentFields(info, enums)) {
          const val = defaults[field.name]
          const isNull = val?.t === 'null' || (val === undefined && field.optional)
          n[field.name] = isNull
          r[field.name] = isNull ? '' : formatValueForInput(val, scope, field.type)
        }
        nextRaw[name] = r
        nextNulls[name] = n
      }
      return { ...prev, comps: [...prev.comps, ...toAdd], raw: nextRaw, nulls: nextNulls }
    })
    setAddComp('')
    setDirty(true)
    setNotice(toAdd.length > 1 ? `已同时添加前置组件：${toAdd.slice(0, -1).join('、')}` : '')
  }

  function handleRemoveComp(compName: string) {
    setDraft(prev => ({
      ...prev,
      comps: prev.comps.filter(c => c !== compName),
    }))
    setDirty(true)
    setNotice('')
  }

  async function handleSave() {
    if (!entityRef || !studio.client.editGraph) return
    setError('')
    setNotice('')

    // Parse & validate all active non-ephemeral components.
    const nextProps: Record<string, Record<string, Value>> = {}
    const nextErrors: Record<string, Record<string, string>> = {}
    let hasErrors = false

    for (const comp of draft.comps) {
      const info = studio.schema.schemas[comp]
      if (!info || info.schema.ephemeral) {
        if (inspected?.props[comp]) nextProps[comp] = inspected.props[comp]!
        continue
      }
      const parsedFields: Record<string, Value> = {}
      const compErrs: Record<string, string> = {}
      for (const field of componentFields(info, enums)) {
        const isNull = draft.nulls[comp]?.[field.name] ?? false
        const text = draft.raw[comp]?.[field.name] ?? ''
        try {
          parsedFields[field.name] = isNull
            ? { t: 'null' }
            : coerceFieldValue(field.type, text, scope, enums)
        } catch (err) {
          compErrs[field.name] = err instanceof Error ? err.message : String(err)
          hasErrors = true
        }
      }
      nextProps[comp] = parsedFields
      if (Object.keys(compErrs).length) nextErrors[comp] = compErrs
    }

    if (hasErrors) {
      setDraft(prev => ({ ...prev, fieldErrors: nextErrors }))
      setError('部分字段格式有误，请检查标红项后重试。')
      return
    }

    const ops = buildComponentEditOps(entityRef, inspected?.props ?? {}, nextProps, studio.schema)
    if (ops.length === 0) {
      setDirty(false)
      setNotice('没有需要保存的改动。')
      return
    }

    setSaving(true)
    try {
      const res = await studio.client.editGraph({
        branch: studio.branch,
        expected_rev: studio.revision,
        expected_lock_id: studio.lock,
        request_id: newGraphRequestId('edit'),
        ops,
      })
      studio.select({ t: 'ref', v: entityRef }, {
        kind: entityKind,
        id: { t: 'ref', v: entityRef },
        comps: [...draft.comps].sort(),
        props: nextProps,
        src: inspected?.src,
        dst: inspected?.dst,
      })
      setDirty(false)
      setNotice(`已保存 · 修订 ${res.revision}`)
      studio.notifyGraphMutated?.(res.revision, { t: 'ref', v: entityRef })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  async function handleDelete() {
    if (!entityRef || entityRef.origin !== 'persistent' || !studio.client.editGraph) return
    setError('')
    setDeleting(true)
    try {
      const op = entityKind === 'node'
        ? { op: 'delete_node' as const, scope: entityRef.scope, id: entityRef.id.id, cascade_edges: cascadeEdges }
        : { op: 'delete_edge' as const, scope: entityRef.scope, id: entityRef.id.id }
      const res = await studio.client.editGraph({
        branch: studio.branch,
        expected_rev: studio.revision,
        expected_lock_id: studio.lock,
        request_id: newGraphRequestId('del'),
        ops: [op],
      })
      studio.notifyGraphMutated?.(res.revision)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setDeleting(false)
    }
  }

  function jumpToNode(val: Value) {
    if (val.t !== 'ref') return
    const ref = val.v as EntityRef
    const hit = (studio.knownNodes ?? []).find(n =>
      n.id.origin === 'persistent' && ref.origin === 'persistent' &&
      n.id.scope === ref.scope && n.id.id.id === ref.id.id)
    studio.select(val, hit ? {
      kind: 'node', id: val, comps: hit.comps,
      props: hit.props as Record<string, Record<string, Value>>,
    } : undefined)
  }

  const nonEphemeralComps = draft.comps.filter(c => !studio.schema.schemas[c]?.schema.ephemeral)

  return <div className="sc-entity-inspector stack">
    <div className="between">
      <h3>{entityKind === 'edge' ? '边' : '节点'} · {display(selection)}</h3>
      <button type="button" className="sc-mini-btn" title="复制 JSON" onClick={() => {
        navigator.clipboard?.writeText(JSON.stringify(selection, null, 2))
        setCopied(true); setTimeout(() => setCopied(false), 1500)
      }}>{copied ? <Check size={13}/> : <Copy size={13}/>}{copied ? '已复制' : '复制'}</button>
    </div>

    {entityRef?.origin === 'persistent' && <div className="wg-entity-meta">
      <span className="chip">{entityKind === 'edge' ? '关系边' : '实体节点'}</span>
      <span className="chip">作用域 {entityRef.scope}</span>
      {dirty && <span className="chip wg-chip-dirty">未保存</span>}
    </div>}

    {inspected?.src && inspected?.dst && <div className="wg-edge-endpoints">
      <button type="button" className="wg-endpoint-link" onClick={() => jumpToNode(inspected.src!)}>
        {display(inspected.src)}
      </button>
      <ArrowRight size={12}/>
      <button type="button" className="wg-endpoint-link" onClick={() => jumpToNode(inspected.dst!)}>
        {display(inspected.dst)}
      </button>
    </div>}

    {fetchingDetails && <small className="muted">正在读取实体组件详情…</small>}
    {error && <div className="error" role="alert">{error}</div>}
    {notice && <div className="wg-notice" role="status">{notice}</div>}

    <datalist id={nodeDatalistId}>
      {scopeNodes.map(n => <option key={n.id.id.id} value={n.id.id.id}/>)}
    </datalist>

    {draft.comps.length > 0 && <div className="wg-inspector-comps">
      {draft.comps.map(comp => {
        const info = studio.schema.schemas[comp]
        const label = componentLabel(studio.schema, comp)
        const isEphemeral = !!info?.schema.ephemeral
        const fields = info ? componentFields(info, enums) : []
        const isLastEdgeComp = entityKind === 'edge' && nonEphemeralComps.length <= 1 && !isEphemeral
        return <div className={`wg-comp-card${isEphemeral ? ' wg-comp-readonly' : ''}`} key={comp}>
          <div className="wg-comp-head">
            <div className="wg-comp-title">
              <strong>{label && label !== comp ? `${label}` : comp}</strong>
              {label && label !== comp && <small>{comp}</small>}
              {isEphemeral && <span className="wg-readonly-badge">只读</span>}
            </div>
            {canEdit && !isEphemeral && entityRef?.origin === 'persistent' && <button
              type="button" className="wg-icon-danger"
              disabled={isLastEdgeComp || saving}
              title={isLastEdgeComp ? '边至少需要保留一个组件；如需移除请删除整条边' : `移除组件 ${comp}`}
              aria-label={`移除组件 ${comp}`}
              onClick={() => handleRemoveComp(comp)}>
              <Trash2 size={12}/>
            </button>}
          </div>

          {canEdit && !isEphemeral && info && entityRef?.origin === 'persistent' ? (
            fields.length > 0 ? <div className="wg-comp-fields-edit">
              {fields.map(field => <TypedFieldEditor
                key={field.name}
                field={field}
                rawText={draft.raw[comp]?.[field.name] ?? ''}
                isNull={draft.nulls[comp]?.[field.name] ?? false}
                error={draft.fieldErrors[comp]?.[field.name]}
                enums={enums}
                scope={scope}
                datalistId={nodeDatalistId}
                onChangeText={val => updateField(comp, field.name, val, false)}
                onToggleNull={nextNull => updateField(comp, field.name, '', nextNull)}
              />)}
            </div> : <small className="muted">标记组件（无字段）</small>
          ) : (
            (() => {
              const entries = Object.entries(inspected?.props[comp] ?? {})
              return entries.length > 0 ? <div className="wg-comp-fields">
                {entries.map(([k, v]) => {
                  const jsonObj = parseJsonStringObject(v)
                  return <div className="wg-comp-row" key={k}>
                    <span>{k}</span>
                    {jsonObj ? <div className="wg-json-box"><JsonTree data={jsonObj}/></div> : <code>{display(v)}</code>}
                  </div>
                })}
              </div> : <small className="muted">标记组件（无字段）</small>
            })()
          )}
        </div>
      })}
    </div>}

    {canEdit && entityRef?.origin === 'persistent' && inspected && <>
      {addOptions.length > 0 && <div className="wg-add-comp-row">
        <select aria-label="选择要添加的组件" value={addComp} onChange={e => setAddComp(e.target.value)}>
          <option value="">+ 选择组件添加到此{entityKind === 'edge' ? '边' : '节点'}…</option>
          {addOptions.map(opt => <option key={opt.name} value={opt.name}>
            {opt.label ? `${opt.label} (${opt.name})` : opt.name}
          </option>)}
        </select>
        <button type="button" disabled={!addComp || saving} onClick={() => handleAddComp(addComp)}>
          <Plus size={12}/>添加
        </button>
      </div>}

      <div className="wg-editor-actions">
        <button type="button" className="primary" disabled={!dirty || saving || deleting} onClick={handleSave}>
          <Save size={13}/>{saving ? '保存中…' : '保存修改'}
        </button>
        {dirty && <button type="button" disabled={saving} onClick={() => {
          setDraft(buildDraftFromProps(inspected?.props ?? {}, inspected?.comps ?? [], studio.schema, scope))
          setDirty(false)
          setError('')
        }}><RotateCcw size={13}/>放弃</button>}
      </div>
    </>}

    {entityKind === 'node' && entityRef && <div className="wg-quick-actions">
      <button type="button" onClick={() => onExpandSeed(entityRef)}>
        <Share2 size={13}/>在世界图中以此为种子展开
      </button>
      {canEdit && entityRef.origin === 'persistent' && studio.openCreateEdge && <button type="button"
        onClick={() => studio.openCreateEdge!(entityRef.id.id, entityRef.scope)}>
        <Plus size={13}/>以此为起点新建边
      </button>}
    </div>}

    {canEdit && entityRef?.origin === 'persistent' && inspected && <div className="wg-delete-zone">
      {!confirmDelete ? <button type="button" className="wg-danger-btn" disabled={saving || deleting}
        onClick={() => setConfirmDelete(true)}>
        <Trash2 size={13}/>删除此{entityKind === 'edge' ? '边' : '节点'}
      </button> : <div className="wg-delete-confirm">
        <small>确定要删除 <strong>{entityRef.id.id}</strong> 吗？删除后该 ID 将退役。</small>
        {entityKind === 'node' && <label className="wg-null-toggle">
          <input type="checkbox" checked={cascadeEdges} onChange={e => setCascadeEdges(e.target.checked)}/>
          同时删除所有关联的边
        </label>}
        <div className="row">
          <button type="button" className="wg-danger-btn" disabled={deleting} onClick={handleDelete}>
            {deleting ? '删除中…' : '确认删除'}
          </button>
          <button type="button" disabled={deleting} onClick={() => setConfirmDelete(false)}>取消</button>
        </div>
      </div>}
    </div>}

    <details open={!inspected}>
      <summary><small>原始引用 JSON</small></summary>
      <pre>{JSON.stringify(selection, null, 2)}</pre>
    </details>
  </div>
}
