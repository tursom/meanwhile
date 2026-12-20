import { useMemo, useState } from 'react'
import { ArrowRight, Code2, Lock, Unlock } from 'lucide-react'
import {
  ENTITY_CATEGORY_META, fieldLabel, parseActionVisual,
  updateActionEdgeOpen, updateActionGuideLabel, updateActionPatchStringField,
  type EntityCategory, type ParsedEntityCard, type ParsedPatchField,
} from './mwActionView'

function JsonTree({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <span className="muted">无</span>
  if (typeof value === 'boolean') return <span>{value ? '是' : '否'}</span>
  if (typeof value === 'number' || typeof value === 'string') return <span>{String(value)}</span>
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="muted">空列表</span>
    const allSimple = value.every(v => v === null || ['string', 'number', 'boolean'].includes(typeof v))
    if (allSimple) return <span>{value.join('、')}</span>
    return <div className="lib-json-list">
      {value.map((item, idx) => <div className="lib-json-row" key={idx}>
        <small className="muted">#{idx + 1}</small>
        <div><JsonTree value={item}/></div>
      </div>)}
    </div>
  }
  const entries = Object.entries(value as Record<string, unknown>)
  if (entries.length === 0) return <span className="muted">空</span>
  return <div className="lib-json-tree">
    {entries.map(([k, v]) => <div className="lib-json-row" key={k}>
      <span className="lib-json-key">{fieldLabel(k)}</span>
      <div className="lib-json-val"><JsonTree value={v}/></div>
    </div>)}
  </div>
}

function EntityCardView({
  card,
  onPatchString,
}: {
  card: ParsedEntityCard
  onPatchString: (bind: string, component: string, field: ParsedPatchField, value: string) => void
}) {
  const meta = ENTITY_CATEGORY_META[card.category]
  return <details className="lib-entity-card">
    <summary className="between">
      <span className="row" style={{ gap: 8 }}>
        <span className={`lib-cat-badge ${meta.badgeClass}`}>{meta.label}</span>
        <strong>{card.name}</strong>
      </span>
      <small className="muted">{card.id}</small>
    </summary>
    <div className="stack" style={{ gap: 10, paddingTop: 10 }}>
      {card.patches.map((patch, pIdx) => <div className="lib-entity-patch" key={`${patch.component}-${pIdx}`}>
        <small className="lib-patch-comp">{patch.component}</small>
        {patch.fields.map((field: ParsedPatchField) => {
          if (field.decodedJson) {
            return <div className="stack" style={{ gap: 4 }} key={field.key}>
              <small className="muted">{fieldLabel(field.key)}</small>
              <div className="lib-json-box"><JsonTree value={field.decodedJson}/></div>
            </div>
          }
          if (field.decodedText !== undefined) {
            const long = field.decodedText.length > 42 || field.decodedText.includes('\n')
            return <label key={field.key} style={{ gap: 4 }}>{fieldLabel(field.key)}
              {long ? (
                <textarea rows={2} value={field.decodedText}
                  onChange={e => onPatchString(card.bind, patch.component, field, e.target.value)}/>
              ) : (
                <input value={field.decodedText}
                  onChange={e => onPatchString(card.bind, patch.component, field, e.target.value)}/>
              )}
            </label>
          }
          return <div className="lib-json-row" key={field.key}>
            <span className="lib-json-key">{fieldLabel(field.key)}</span>
            <code className="lib-json-val">{field.raw}</code>
          </div>
        })}
      </div>)}
    </div>
  </details>
}

export function ActionVisualView({
  source,
  onUpdateSource,
}: {
  source: string
  onUpdateSource: (next: string) => void
}) {
  const parsed = useMemo(() => parseActionVisual(source), [source])
  const [showCode, setShowCode] = useState(false)
  const [filter, setFilter] = useState<'all' | EntityCategory | 'edges'>('all')

  if (!parsed) return <pre>{source}</pre>

  const counts = new Map<EntityCategory, number>()
  for (const e of parsed.entities) counts.set(e.category, (counts.get(e.category) ?? 0) + 1)

  const visibleEntities = filter === 'all'
    ? parsed.entities
    : filter === 'edges'
      ? []
      : parsed.entities.filter(e => e.category === filter)
  const showEdges = filter === 'all' || filter === 'edges'

  return <div className="stack" style={{ gap: 12 }}>
    <div className="lib-action-head">
      <div className="row" style={{ flexWrap: 'wrap', gap: 8, flex: 1 }}>
        <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <span className="muted">按钮名</span>
          <input value={parsed.label} placeholder={parsed.name} style={{ width: 160 }}
            onChange={e => onUpdateSource(updateActionGuideLabel(source, e.target.value))}/>
        </label>
        <span className="lib-badge">{parsed.permission === 'author' ? '仅主持人' : '玩家 / 主持人'}</span>
        {parsed.params && <small className="muted">参数：{parsed.params}</small>}
      </div>
      <button aria-pressed={showCode} onClick={() => setShowCode(v => !v)}>
        <Code2 size={14}/>{showCode ? '返回可视化' : '查看源码'}
      </button>
    </div>

    {parsed.summary && <p className="muted">{parsed.summary}</p>}

    {showCode ? <pre>{source}</pre> : <>
      {parsed.guards.length > 0 && <div className="lib-action-section">
        <small className="lib-section-label">执行条件</small>
        <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
          {parsed.guards.map((g, i) => <code className="chip" key={i}>{g}</code>)}
        </div>
      </div>}

      {(parsed.entities.length > 0 || parsed.edges.length > 0) && (
        <div className="row" style={{ flexWrap: 'wrap', gap: 6 }} role="group" aria-label="内容筛选">
          <button className="lib-filter-pill" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>
            全部 ({parsed.entities.length + parsed.edges.length})
          </button>
          {[...counts.entries()].map(([cat, count]) => (
            <button key={cat} className="lib-filter-pill" aria-pressed={filter === cat} onClick={() => setFilter(cat)}>
              {ENTITY_CATEGORY_META[cat].label} ({count})
            </button>
          ))}
          {parsed.edges.length > 0 && (
            <button className="lib-filter-pill" aria-pressed={filter === 'edges'} onClick={() => setFilter('edges')}>
              路线 ({parsed.edges.length})
            </button>
          )}
        </div>
      )}

      {visibleEntities.length > 0 && <div className="lib-entity-list">
        {visibleEntities.map(card => (
          <EntityCardView key={card.bind} card={card}
            onPatchString={(bind, comp, field, value) =>
              onUpdateSource(updateActionPatchStringField(source, bind, comp, field.key, value, field.start))
            }/>
        ))}
      </div>}

      {showEdges && parsed.edges.length > 0 && <div className="lib-action-section">
        <small className="lib-section-label">路线与连接 · {parsed.edges.length}</small>
        <div className="lib-edge-grid">
          {parsed.edges.map(edge => <div className="lib-edge-card" key={edge.bind}>
            <span className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
              <strong>{edge.fromName}</strong>
              <ArrowRight size={13} className="muted"/>
              <strong>{edge.toName}</strong>
            </span>
            {edge.open !== undefined && (
              <button className={`lib-edge-toggle ${edge.open ? 'open' : 'closed'}`}
                onClick={() => onUpdateSource(updateActionEdgeOpen(source, edge.bind, !edge.open))}>
                {edge.open ? <><Unlock size={12}/>开放</> : <><Lock size={12}/>关闭</>}
              </button>
            )}
          </div>)}
        </div>
      </div>}

      {parsed.standalonePatches.length > 0 && <div className="lib-action-section">
        <small className="lib-section-label">初始关联配置 · {parsed.standalonePatches.length}</small>
        <div className="lib-edge-grid">
          {parsed.standalonePatches.map((p, idx) => <div className="lib-edge-card" key={idx}>
            <span><strong>{p.targetName}</strong> · <small className="muted">{p.component}</small></span>
            <small className="muted">{p.fields.map(f => `${fieldLabel(f.key)}=${f.decodedText ?? f.raw}`).join('，')}</small>
          </div>)}
        </div>
      </div>}

      {parsed.emits.length > 0 && <div className="lib-action-section">
        <small className="lib-section-label">触发事件</small>
        <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
          {parsed.emits.map((em, i) => <span className="lib-badge user" key={i}>{em.event}</span>)}
        </div>
      </div>}

      {parsed.otherLines.length > 0 && <details>
        <summary className="muted">其他脚本语句（{parsed.otherLines.length} 条，原样保留）</summary>
        <pre>{parsed.otherLines.join('\n')}</pre>
      </details>}
    </>}
  </div>
}
