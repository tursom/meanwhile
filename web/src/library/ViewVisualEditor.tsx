import { useMemo, useState } from 'react'
import { ArrowDown, ArrowUp, Code2, Filter, Plus, Table2, Trash2 } from 'lucide-react'
import type { MwDraft } from './mwModel'
import {
  inferColumnType, listIndexNames, nextViewColId, parseViewBlock,
  serializeViewBlock, tryDecodeJsonString, type ViewModel,
} from './mwView'
import { isQuotedString, unquoteValue } from './mwTypedValue'
import { TypeBadge, TypedValueInput } from './TypedValueInput'
import { fieldLabel } from './mwActionView'

function MiniJsonTree({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <span className="muted">无</span>
  if (typeof value === 'boolean') return <span>{value ? '是' : '否'}</span>
  if (typeof value === 'number' || typeof value === 'string') return <span>{String(value)}</span>
  if (Array.isArray(value)) {
    const simple = value.every(v => v === null || ['string', 'number', 'boolean'].includes(typeof v))
    if (simple) return <span>{value.join('、') || '空列表'}</span>
    return <div className="lib-json-list">
      {value.slice(0, 20).map((item, idx) => <div className="lib-json-row" key={idx}>
        <small className="muted">#{idx + 1}</small>
        <div className="lib-json-val"><MiniJsonTree value={item}/></div>
      </div>)}
    </div>
  }
  const entries = Object.entries(value as Record<string, unknown>)
  return <div className="lib-json-tree">
    {entries.map(([k, v]) => <div className="lib-json-row" key={k}>
      <span className="lib-json-key">{fieldLabel(k)}</span>
      <div className="lib-json-val"><MiniJsonTree value={v}/></div>
    </div>)}
  </div>
}

export function ViewVisualEditor({
  source,
  draft,
  onUpdateSource,
}: {
  source: string
  draft: MwDraft
  onUpdateSource: (next: string) => void
}) {
  const model = useMemo(() => parseViewBlock(source), [source])
  const indexes = useMemo(() => listIndexNames(draft), [draft])
  const [showCode, setShowCode] = useState(false)

  if (!model) return <pre>{source}</pre>

  const paramVars = model.params.map(p => ({ name: p.name, type: p.type }))

  function commit(next: ViewModel) {
    onUpdateSource(serializeViewBlock(next))
  }

  function moveColumn(idx: number, delta: -1 | 1) {
    const nextIdx = idx + delta
    if (nextIdx < 0 || nextIdx >= model!.columns.length) return
    const copy = [...model!.columns]
    const [moved] = copy.splice(idx, 1)
    copy.splice(nextIdx, 0, moved)
    commit({ ...model!, columns: copy })
  }

  return <div className="stack" style={{ gap: 12 }}>
    <div className="lib-action-head">
      <div className="row" style={{ flexWrap: 'wrap', gap: 8, flex: 1 }}>
        <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <span className="muted">视图名</span>
          <input value={model.label} placeholder={model.name} style={{ width: 150 }}
            onChange={e => commit({ ...model, label: e.target.value })}/>
        </label>
        {model.params.map(p => (
          <span className="lib-param-chip" key={p.name}>
            <span>{p.name}</span>
            <TypeBadge type={p.type}/>
          </span>
        ))}
      </div>
      <button aria-pressed={showCode} onClick={() => setShowCode(v => !v)}>
        <Code2 size={14}/>{showCode ? '返回可视化' : '查看源码'}
      </button>
    </div>

    {showCode ? <pre>{source}</pre> : <>
      {model.scan && <div className="lib-step-card step-let">
        <div className="row" style={{ gap: 6 }}>
          <Table2 size={14}/>
          <strong>数据来源</strong>
        </div>
        <div className="lib-block-row">
          <span className="muted">索引</span>
          <select value={model.scan.index}
            onChange={e => commit({ ...model, scan: { ...model.scan!, index: e.target.value } })}>
            {!indexes.includes(model.scan.index) && <option value={model.scan.index}>{model.scan.index}</option>}
            {indexes.map(ix => <option key={ix} value={ix}>{ix}</option>)}
          </select>
          <span className="muted">范围前缀</span>
          <input value={model.scan.prefix} style={{ width: 110 }} placeholder="可留空"
            onChange={e => commit({ ...model, scan: { ...model.scan!, prefix: e.target.value } })}/>
          <span className="muted">最多条数</span>
          <TypeBadge type="int"/>
          <input type="number" min={1} max={4096} step={1} value={model.scan.limit} style={{ width: 82 }}
            onChange={e => commit({ ...model, scan: { ...model.scan!, limit: e.target.value } })}/>
        </div>
      </div>}

      <div className="lib-step-card step-guard">
        <div className="between">
          <span className="row" style={{ gap: 6 }}>
            <Filter size={14}/>
            <strong>筛选条件</strong>
          </span>
          {!model.where && (
            <button onClick={() => commit({ ...model, where: 'node has ' + (draft.components[0]?.name ?? 'Component') })}>
              <Plus size={12}/>添加筛选
            </button>
          )}
        </div>
        {model.where ? (
          <div className="lib-block-row">
            <TypeBadge type="bool"/>
            <input value={model.where} style={{ flex: 1 }} placeholder="例如：node has Character"
              onChange={e => commit({ ...model, where: e.target.value })}/>
            <button aria-label="清除筛选条件" onClick={() => commit({ ...model, where: '' })}>
              <Trash2 size={12}/>
            </button>
          </div>
        ) : (
          <small className="muted">不筛选，直接输出全部匹配行。</small>
        )}
      </div>

      <div className="lib-step-card step-write">
        <div className="between">
          <span className="row" style={{ gap: 6 }}>
            <Table2 size={14}/>
            <strong>输出列 · {model.columns.length}</strong>
          </span>
          <button onClick={() => commit({
            ...model,
            columns: [...model.columns, { id: nextViewColId(), key: `col_${model.columns.length + 1}`, expr: '""', label: '' }],
          })}><Plus size={12}/>添加列</button>
        </div>
        <div className="stack" style={{ gap: 8 }}>
          {model.columns.map((col, idx) => {
            const colType = inferColumnType(col.expr, draft)
            const jsonTree = tryDecodeJsonString(col.expr)
            const isStrLit = isQuotedString(col.expr)
            return <div className="lib-entity-patch" key={col.id}>
              <div className="between">
                <span className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <input value={col.key} style={{ width: 120 }} aria-label={`列名 ${idx + 1}`}
                    onChange={e => commit({
                      ...model,
                      columns: model.columns.map((c, j) => (j === idx ? { ...c, key: e.target.value } : c)),
                    })}/>
                  {col.label && <small className="muted">（{col.label}）</small>}
                  <TypeBadge type={colType}/>
                </span>
                <span className="row" style={{ gap: 4 }}>
                  <button aria-label={`上移列 ${idx + 1}`} disabled={idx === 0} onClick={() => moveColumn(idx, -1)}>
                    <ArrowUp size={12}/>
                  </button>
                  <button aria-label={`下移列 ${idx + 1}`} disabled={idx === model.columns.length - 1} onClick={() => moveColumn(idx, 1)}>
                    <ArrowDown size={12}/>
                  </button>
                  <button aria-label={`删除列 ${idx + 1}`} onClick={() => commit({
                    ...model,
                    columns: model.columns.filter((_, j) => j !== idx),
                  })}><Trash2 size={12}/></button>
                </span>
              </div>
              {jsonTree ? (
                <div className="lib-json-box"><MiniJsonTree value={jsonTree}/></div>
              ) : isStrLit ? (
                <TypedValueInput
                  value={col.expr}
                  expectedType="str"
                  vars={paramVars}
                  ariaLabel={`列 ${col.key} 值`}
                  onChange={nextRaw => commit({
                    ...model,
                    columns: model.columns.map((c, j) => (j === idx ? { ...c, expr: nextRaw } : c)),
                  })}
                />
              ) : (
                <input
                  value={col.expr}
                  aria-label={`列 ${col.key} 取值`}
                  placeholder="取值表达式"
                  onChange={e => commit({
                    ...model,
                    columns: model.columns.map((c, j) => (j === idx ? { ...c, expr: e.target.value } : c)),
                  })}
                />
              )}
              {isStrLit && !jsonTree && (
                <small className="muted">当前文字：{unquoteValue(col.expr) || '（空）'}</small>
              )}
            </div>
          })}
        </div>
      </div>

      {model.otherLines.length > 0 && <details>
        <summary className="muted">其他脚本语句（{model.otherLines.length} 条，原样保留）</summary>
        <pre>{model.otherLines.join('\n')}</pre>
      </details>}
    </>}
  </div>
}
