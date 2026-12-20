import { useMemo, useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import type { components } from '../gen/api'
import { Dialog } from './Canvas'
import { useStudio } from './context'
import { TypedFieldEditor } from './GraphEntityEditor'
import type { Value } from './workbenchValues'
import {
  coerceFieldValue,
  compatibleComponents,
  componentFields,
  componentLabel,
  componentWithRequires,
  defaultComponentValues,
  formatValueForInput,
  newGraphRequestId,
} from './worldGraphEditModel'

type S = components['schemas']

export interface CreateEntityModalProps {
  mode: 'node' | 'edge'
  initialScope?: string
  initialSrc?: string
  initialDst?: string
  close(): void
  created(revision: number, ref: S['WorldGraphNode']['id'], details: {
    kind: 'node' | 'edge'
    comps: string[]
    props: Record<string, Record<string, Value>>
    src?: Value
    dst?: Value
  }): void
}

export function GraphCreateModal({
  mode,
  initialScope,
  initialSrc = '',
  initialDst = '',
  close,
  created,
}: CreateEntityModalProps) {
  const studio = useStudio()
  const scopes = studio.scopes?.length ? studio.scopes : (studio.scope ? [studio.scope] : ['main'])
  const enums = studio.schema.enums ?? {}

  const [scope, setScope] = useState(initialScope && scopes.includes(initialScope) ? initialScope : scopes[0]!)
  const [entityId, setEntityId] = useState('')
  const [src, setSrc] = useState(initialSrc)
  const [dst, setDst] = useState(initialDst)
  const [selectedComps, setSelectedComps] = useState<string[]>([])
  const [addComp, setAddComp] = useState('')
  const [raw, setRaw] = useState<Record<string, Record<string, string>>>({})
  const [nulls, setNulls] = useState<Record<string, Record<string, boolean>>>({})
  const [fieldErrors, setFieldErrors] = useState<Record<string, Record<string, string>>>({})
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const compOptions = useMemo(
    () => compatibleComponents(studio.schema, mode, selectedComps),
    [studio.schema, mode, selectedComps],
  )
  const scopeNodes = useMemo(
    () => (studio.knownNodes ?? []).filter(n => n.id.origin === 'persistent' && n.id.scope === scope),
    [studio.knownNodes, scope],
  )
  const datalistId = `wg-create-nodes-${scope}`

  function handleAddComp(compName: string) {
    if (!compName || selectedComps.includes(compName)) return
    const toAdd = componentWithRequires(studio.schema, compName, selectedComps)
    if (!toAdd.length) return
    const addedRaw: Record<string, Record<string, string>> = {}
    const addedNulls: Record<string, Record<string, boolean>> = {}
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
      addedRaw[name] = r
      addedNulls[name] = n
    }
    setSelectedComps(prev => [...prev, ...toAdd])
    setRaw(prev => ({ ...prev, ...addedRaw }))
    setNulls(prev => ({ ...prev, ...addedNulls }))
    setAddComp('')
    setError('')
  }

  function handleRemoveComp(compName: string) {
    setSelectedComps(prev => prev.filter(c => c !== compName))
  }

  async function submit() {
    if (!studio.client.editGraph) return
    setError('')
    const trimmedId = entityId.trim()
    if (!trimmedId) {
      setError(`请填写${mode === 'node' ? '节点' : '边'} ID。`)
      return
    }
    if (mode === 'edge') {
      if (!src.trim() || !dst.trim()) {
        setError('请填写起点和终点节点 ID。')
        return
      }
      if (selectedComps.length === 0) {
        setError('创建边时至少需要添加一个组件。')
        return
      }
    }

    const componentsPayload: Record<string, Record<string, Value>> = {}
    const nextErrors: Record<string, Record<string, string>> = {}
    let hasErr = false
    for (const comp of selectedComps) {
      const info = studio.schema.schemas[comp]
      if (!info) continue
      const parsed: Record<string, Value> = {}
      const errs: Record<string, string> = {}
      for (const field of componentFields(info, enums)) {
        const isNull = nulls[comp]?.[field.name] ?? false
        const text = raw[comp]?.[field.name] ?? ''
        try {
          parsed[field.name] = isNull ? { t: 'null' } : coerceFieldValue(field.type, text, scope, enums)
        } catch (err) {
          errs[field.name] = err instanceof Error ? err.message : String(err)
          hasErr = true
        }
      }
      componentsPayload[comp] = parsed
      if (Object.keys(errs).length) nextErrors[comp] = errs
    }
    if (hasErr) {
      setFieldErrors(nextErrors)
      setError('部分组件字段有误，请检查标红项。')
      return
    }

    setSubmitting(true)
    try {
      const op = mode === 'node'
        ? { op: 'create_node' as const, scope, id: trimmedId, components: componentsPayload }
        : {
          op: 'create_edge' as const, scope, id: trimmedId,
          src: src.trim(), dst: dst.trim(), components: componentsPayload,
        }
      const res = await studio.client.editGraph({
        branch: studio.branch,
        expected_rev: studio.revision,
        expected_lock_id: studio.lock,
        request_id: newGraphRequestId(mode === 'node' ? 'node' : 'edge'),
        ops: [op],
      })
      const ref: S['WorldGraphNode']['id'] = {
        origin: 'persistent',
        scope,
        id: { kind: mode, id: trimmedId },
      }
      created(res.revision, ref, {
        kind: mode,
        comps: [...selectedComps].sort(),
        props: componentsPayload,
        src: mode === 'edge' ? { t: 'ref', v: { origin: 'persistent', scope, id: { kind: 'node', id: src.trim() } } } : undefined,
        dst: mode === 'edge' ? { t: 'ref', v: { origin: 'persistent', scope, id: { kind: 'node', id: dst.trim() } } } : undefined,
      })
      close()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSubmitting(false)
    }
  }

  return <Dialog title={mode === 'node' ? '新建节点' : '新建边'} close={close}>
    <div className="wg-create-form stack">
      {error && <div className="error" role="alert">{error}</div>}
      <datalist id={datalistId}>
        {scopeNodes.map(n => <option key={n.id.id.id} value={n.id.id.id}/>)}
      </datalist>

      <div className="wg-create-grid">
        {scopes.length > 1 && <label>
          <span>作用域</span>
          <select value={scope} onChange={e => setScope(e.target.value)}>
            {scopes.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>}
        <label>
          <span>{mode === 'node' ? '节点 ID' : '边 ID'}</span>
          <input autoFocus value={entityId} onChange={e => setEntityId(e.target.value)}
            placeholder={mode === 'node' ? '例如：tea_house' : '例如：route_hall_tea'}/>
        </label>
      </div>

      {mode === 'edge' && <div className="wg-create-grid">
        <label>
          <span>起点节点</span>
          <input list={datalistId} value={src} onChange={e => setSrc(e.target.value)} placeholder="输入或选择节点 ID"/>
        </label>
        <label>
          <span>终点节点</span>
          <input list={datalistId} value={dst} onChange={e => setDst(e.target.value)} placeholder="输入或选择节点 ID"/>
        </label>
      </div>}

      <div className="wg-add-comp-row">
        <select aria-label="添加组件" value={addComp} onChange={e => setAddComp(e.target.value)}>
          <option value="">{mode === 'edge' ? '选择边组件（至少一个）…' : '选择要挂载的组件（可选）…'}</option>
          {compOptions.map(opt => <option key={opt.name} value={opt.name}>
            {opt.label ? `${opt.label} (${opt.name})` : opt.name}
          </option>)}
        </select>
        <button type="button" disabled={!addComp} onClick={() => handleAddComp(addComp)}>
          <Plus size={12}/>添加组件
        </button>
      </div>

      {selectedComps.length > 0 && <div className="wg-inspector-comps">
        {selectedComps.map(comp => {
          const info = studio.schema.schemas[comp]
          const label = componentLabel(studio.schema, comp)
          const fields = info ? componentFields(info, enums) : []
          return <div className="wg-comp-card" key={comp}>
            <div className="wg-comp-head">
              <div className="wg-comp-title">
                <strong>{label || comp}</strong>
                {label && label !== comp && <small>{comp}</small>}
              </div>
              <button type="button" className="wg-icon-danger" aria-label={`移除 ${comp}`}
                onClick={() => handleRemoveComp(comp)}><Trash2 size={12}/></button>
            </div>
            {fields.length > 0 ? <div className="wg-comp-fields-edit">
              {fields.map(field => <TypedFieldEditor
                key={field.name}
                field={field}
                rawText={raw[comp]?.[field.name] ?? ''}
                isNull={nulls[comp]?.[field.name] ?? false}
                error={fieldErrors[comp]?.[field.name]}
                enums={enums}
                scope={scope}
                datalistId={datalistId}
                onChangeText={val => {
                  setRaw(p => ({ ...p, [comp]: { ...(p[comp] ?? {}), [field.name]: val } }))
                  setNulls(p => ({ ...p, [comp]: { ...(p[comp] ?? {}), [field.name]: false } }))
                  setFieldErrors(p => ({ ...p, [comp]: { ...(p[comp] ?? {}), [field.name]: '' } }))
                }}
                onToggleNull={nextNull => {
                  setNulls(p => ({ ...p, [comp]: { ...(p[comp] ?? {}), [field.name]: nextNull } }))
                  setRaw(p => ({ ...p, [comp]: { ...(p[comp] ?? {}), [field.name]: '' } }))
                }}
              />)}
            </div> : <small className="muted">标记组件（无字段）</small>}
          </div>
        })}
      </div>}

      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button type="button" disabled={submitting} onClick={close}>取消</button>
        <button type="button" className="primary" disabled={submitting} onClick={submit}>
          {submitting ? '创建中…' : mode === 'node' ? '创建节点' : '创建边'}
        </button>
      </div>
    </div>
  </Dialog>
}
