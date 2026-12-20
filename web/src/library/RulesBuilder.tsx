import { useMemo, useState } from 'react'
import { ArrowRight, Plus, Trash2, Wand2 } from 'lucide-react'
import { BLOCK_KIND_LABELS, type BlockKind, type MwDraft } from './mwModel'
import {
  buildActionBlock, buildFlowGraph, conditionToSentence, effectToSentence,
  type BuilderCondition, type BuilderEffect, type SimpleActionSpec,
} from './mwBlocks'
import { ActionVisualView } from './ActionVisualView'
import { LogicFlowEditor } from './LogicFlowEditor'
import { ViewVisualEditor } from './ViewVisualEditor'
import { isBulkInitAction } from './mwLogic'

const EMPTY_COND: BuilderCondition = { kind: 'has', target: 'actor', component: '', field: '', value: '' }
const EMPTY_EFF: BuilderEffect = { kind: 'set_field', target: 'actor', component: '', field: '', value: '', eventName: '' }

export function RulesBuilder({
  draft,
  onChange,
}: {
  draft: MwDraft
  onChange: (updater: (prev: MwDraft) => MwDraft) => void
}) {
  const flow = useMemo(() => buildFlowGraph(draft), [draft])
  const [selectedBlockId, setSelectedBlockId] = useState('')
  const [builderOpen, setBuilderOpen] = useState(false)
  const [viewModeOverrides, setViewModeOverrides] = useState<Record<string, 'cards' | 'logic'>>({})

  const componentNames = useMemo(() => draft.components.map(c => c.name), [draft.components])
  const eventNames = useMemo(() => draft.rawBlocks.filter(b => b.kind === 'event').map(b => b.name), [draft.rawBlocks])

  const [spec, setSpec] = useState<SimpleActionSpec>(() => ({
    name: 'CustomAction',
    label: '新操作',
    summary: '',
    permission: 'write',
    params: [{ name: 'actor', type: 'node' }],
    conditions: [],
    effects: [{ ...EMPTY_EFF, component: componentNames[0] ?? '' }],
  }))

  const groupedBlocks = useMemo(() => {
    const groups = new Map<BlockKind, typeof draft.rawBlocks>()
    for (const block of draft.rawBlocks) {
      const list = groups.get(block.kind) ?? []
      list.push(block)
      groups.set(block.kind, list)
    }
    return [...groups.entries()]
  }, [draft.rawBlocks])

  const flowColumns = useMemo(() => {
    const actions = flow.nodes.filter(n => n.kind === 'action').slice(0, 10)
    const events = flow.nodes.filter(n => n.kind === 'event').slice(0, 10)
    const reactions = flow.nodes.filter(n => n.kind === 'on').slice(0, 10)
    const rows = Math.max(actions.length, events.length, reactions.length, 1)
    const pos = new Map<string, { x: number; y: number }>()
    const put = (list: typeof actions, x: number) => {
      list.forEach((n, idx) => pos.set(n.id, { x, y: 46 + idx * 44 }))
    }
    put(actions, 90)
    put(events, 320)
    put(reactions, 550)
    return { actions, events, reactions, pos, height: Math.max(120, rows * 44 + 44) }
  }, [flow])

  function addBuiltAction() {
    const block = buildActionBlock(spec)
    onChange(prev => ({ ...prev, rawBlocks: [...prev.rawBlocks, block] }))
    setSelectedBlockId(block.id)
    setBuilderOpen(false)
  }

  return <div className="stack">
    <div className="between">
      <div>
        <h2>操作与事件</h2>
        <p className="muted">通过流程图看清“点这个操作会触发什么事件与联动”，或用积木表单直接新建操作。</p>
      </div>
      <button className="primary" aria-pressed={builderOpen} onClick={() => setBuilderOpen(v => !v)}>
        <Wand2 size={14}/>{builderOpen ? '收起积木表单' : '积木式新建操作'}
      </button>
    </div>

    {builderOpen && <div className="lib-field-card lib-builder-panel">
      <h3>积木式新建操作</h3>
      <div className="lib-field-grid">
        <label>中文按钮名
          <input value={spec.label} placeholder="例如：记录线索"
            onChange={e => setSpec(s => ({ ...s, label: e.target.value }))}/>
        </label>
        <label>英文操作标识
          <input value={spec.name} placeholder="例如：LogClue"
            onChange={e => setSpec(s => ({ ...s, name: e.target.value }))}/>
        </label>
        <label>谁可以执行
          <select value={spec.permission}
            onChange={e => setSpec(s => ({ ...s, permission: e.target.value as 'write' | 'author' }))}>
            <option value="write">玩家 / 主持人日常操作</option>
            <option value="author">仅主持人 / 开局设定</option>
          </select>
        </label>
      </div>
      <label>操作说明（可选）
        <input value={spec.summary} placeholder="一句话说明点这个按钮会发生什么"
          onChange={e => setSpec(s => ({ ...s, summary: e.target.value }))}/>
      </label>

      <div className="stack">
        <div className="between">
          <strong>如果满足以下条件（可留空）</strong>
          <button onClick={() => setSpec(s => ({
            ...s,
            conditions: [...s.conditions, { ...EMPTY_COND, target: s.params[0]?.name || 'actor', component: componentNames[0] ?? '' }],
          }))}><Plus size={13}/>添加条件</button>
        </div>
        {spec.conditions.map((cond, idx) => <div className="lib-block-row" key={idx}>
          <input value={cond.target} placeholder="对象如 actor" style={{ width: 92 }}
            onChange={e => setSpec(s => ({ ...s, conditions: s.conditions.map((c, i) => (i === idx ? { ...c, target: e.target.value } : c)) }))}/>
          <select value={cond.kind}
            onChange={e => setSpec(s => ({ ...s, conditions: s.conditions.map((c, i) => (i === idx ? { ...c, kind: e.target.value as BuilderCondition['kind'] } : c)) }))}>
            <option value="has">拥有卡片</option>
            <option value="lacks">缺少卡片</option>
            <option value="eq">属性等于</option>
            <option value="neq">属性不等于</option>
            <option value="nonempty">文字不为空</option>
          </select>
          {cond.kind !== 'nonempty' && <select value={cond.component}
            onChange={e => setSpec(s => ({ ...s, conditions: s.conditions.map((c, i) => (i === idx ? { ...c, component: e.target.value } : c)) }))}>
            <option value="">选择卡片</option>
            {componentNames.map(name => <option key={name} value={name}>{name}</option>)}
          </select>}
          {(cond.kind === 'eq' || cond.kind === 'neq') && <>
            <input value={cond.field} placeholder="属性名" style={{ width: 90 }}
              onChange={e => setSpec(s => ({ ...s, conditions: s.conditions.map((c, i) => (i === idx ? { ...c, field: e.target.value } : c)) }))}/>
            <input value={cond.value} placeholder="值" style={{ width: 90 }}
              onChange={e => setSpec(s => ({ ...s, conditions: s.conditions.map((c, i) => (i === idx ? { ...c, value: e.target.value } : c)) }))}/>
          </>}
          <button aria-label={`删除条件 ${idx + 1}`} onClick={() => setSpec(s => ({
            ...s, conditions: s.conditions.filter((_, i) => i !== idx),
          }))}><Trash2 size={13}/></button>
        </div>)}
      </div>

      <div className="stack">
        <div className="between">
          <strong>就执行以下效果</strong>
          <button onClick={() => setSpec(s => ({
            ...s,
            effects: [...s.effects, { ...EMPTY_EFF, target: s.params[0]?.name || 'actor', component: componentNames[0] ?? '', eventName: eventNames[0] ?? '' }],
          }))}><Plus size={13}/>添加效果</button>
        </div>
        {spec.effects.map((eff, idx) => <div className="lib-block-row" key={idx}>
          <select value={eff.kind}
            onChange={e => setSpec(s => ({ ...s, effects: s.effects.map((x, i) => (i === idx ? { ...x, kind: e.target.value as BuilderEffect['kind'] } : x)) }))}>
            <option value="set_field">修改属性</option>
            <option value="patch_field">写入卡片</option>
            <option value="emit_event">触发事件</option>
          </select>
          {eff.kind === 'emit_event' ? (
            <select value={eff.eventName}
              onChange={e => setSpec(s => ({ ...s, effects: s.effects.map((x, i) => (i === idx ? { ...x, eventName: e.target.value } : x)) }))}>
              <option value="">选择事件</option>
              {eventNames.map(name => <option key={name} value={name}>{name}</option>)}
            </select>
          ) : <>
            <input value={eff.target} placeholder="对象如 actor" style={{ width: 88 }}
              onChange={e => setSpec(s => ({ ...s, effects: s.effects.map((x, i) => (i === idx ? { ...x, target: e.target.value } : x)) }))}/>
            <select value={eff.component}
              onChange={e => setSpec(s => ({ ...s, effects: s.effects.map((x, i) => (i === idx ? { ...x, component: e.target.value } : x)) }))}>
              <option value="">选择卡片</option>
              {componentNames.map(name => <option key={name} value={name}>{name}</option>)}
            </select>
            <input value={eff.field} placeholder="属性名" style={{ width: 88 }}
              onChange={e => setSpec(s => ({ ...s, effects: s.effects.map((x, i) => (i === idx ? { ...x, field: e.target.value } : x)) }))}/>
            <input value={eff.value} placeholder="新值" style={{ width: 96 }}
              onChange={e => setSpec(s => ({ ...s, effects: s.effects.map((x, i) => (i === idx ? { ...x, value: e.target.value } : x)) }))}/>
          </>}
          <button aria-label={`删除效果 ${idx + 1}`} onClick={() => setSpec(s => ({
            ...s, effects: s.effects.filter((_, i) => i !== idx),
          }))}><Trash2 size={13}/></button>
        </div>)}
      </div>

      <div className="lib-banner ok">
        <span className="row" style={{ flexWrap: 'wrap' }}>
          <strong>效果预览：</strong>
          {spec.conditions.length > 0
            ? `当 ${spec.conditions.map(conditionToSentence).join(' 且 ')} 时，`
            : '随时可触发，'}
          <ArrowRight size={13}/>
          {spec.effects.length > 0 ? spec.effects.map(effectToSentence).join('，并 ') : '（请至少添加一条效果）'}
        </span>
      </div>

      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button onClick={() => setBuilderOpen(false)}>取消</button>
        <button className="primary" onClick={addBuiltAction}><Plus size={14}/>加入操作列表</button>
      </div>
    </div>}

    {flow.nodes.length > 0 && <div className="lib-canvas-wrap">
      <div className="between" style={{ padding: '8px 12px 0' }}>
        <small className="muted">联动流程图（点击节点定位下方规则）</small>
        <small className="muted">操作 → 事件 → 联动规则</small>
      </div>
      <svg viewBox={`0 0 640 ${flowColumns.height}`} className="lib-scene-svg" role="img" aria-label="操作与事件联动图">
        <text x={90} y={20} textAnchor="middle" className="lib-flow-col">操作</text>
        <text x={320} y={20} textAnchor="middle" className="lib-flow-col">事件</text>
        <text x={550} y={20} textAnchor="middle" className="lib-flow-col">联动规则</text>
        {flow.edges.map((edge, idx) => {
          const from = flowColumns.pos.get(edge.from)
          const to = flowColumns.pos.get(edge.to)
          if (!from || !to) return null
          return <line key={idx} x1={from.x + 68} y1={from.y} x2={to.x - 68} y2={to.y}
            className={`lib-flow-edge ${edge.kind}`}/>
        })}
        {flow.nodes.map(node => {
          const p = flowColumns.pos.get(node.id)
          if (!p) return null
          const label = node.label.length > 9 ? `${node.label.slice(0, 8)}…` : node.label
          const selected = selectedBlockId === node.blockId
          return <g key={node.id} transform={`translate(${p.x}, ${p.y})`} className="lib-place-node"
            onClick={() => setSelectedBlockId(node.blockId)}>
            <rect x={-68} y={-15} width={136} height={30} rx={7}
              className={`lib-flow-node ${node.kind} ${selected ? 'selected' : ''}`}/>
            <text y={4} textAnchor="middle" className="lib-place-name">{label}</text>
          </g>
        })}
      </svg>
    </div>}

    {groupedBlocks.length === 0 ? <p className="muted">当前包暂无操作或事件规则，可点击右上角「积木式新建操作」。</p> : (
      groupedBlocks.map(([kind, items]) => <div className="lib-group" key={kind}>
        <div className="lib-group-title">{BLOCK_KIND_LABELS[kind]} · {items.length}</div>
        {items.map(block => {
          const labelMatch = (block.kind === 'action' || block.kind === 'view')
            ? block.source.match(/\blabel\s*:\s*"((?:\\.|[^"\\])*)"/)
            : null
          const displayLabel = labelMatch ? labelMatch[1] : ''
          const supportsLogic = block.kind === 'action' || block.kind === 'on'
          const defaultMode: 'cards' | 'logic' = block.kind === 'action' && isBulkInitAction(block.source) ? 'cards' : 'logic'
          const mode = viewModeOverrides[block.id] ?? defaultMode
          const jumpToEvent = (eventName: string) => {
            const target = draft.rawBlocks.find(b => b.kind === 'on' && b.name === eventName)
            if (target) setSelectedBlockId(target.id)
          }
          const updateSource = (nextSource: string) => onChange(prev => ({
            ...prev,
            rawBlocks: prev.rawBlocks.map(b => (b.id === block.id ? { ...b, source: nextSource } : b)),
          }))
          return <details className="lib-block-card" key={block.id} open={selectedBlockId === block.id}>
            <summary className="between">
              <span className="row" style={{ gap: 8 }}>
                <strong>{displayLabel || block.name}</strong>
                {displayLabel && <span className="chip">{block.name}</span>}
              </span>
              <small className="muted">
                {block.kind === 'action'
                  ? (mode === 'cards' ? '实体卡片视图' : '逻辑步骤流')
                  : block.kind === 'on'
                    ? '事件联动步骤流'
                    : block.kind === 'view'
                      ? '可视化视图配置'
                      : block.preview}
              </small>
            </summary>
            {supportsLogic ? (
              <div className="stack" style={{ gap: 10 }}>
                {block.kind === 'action' && isBulkInitAction(block.source) && (
                  <div className="row" style={{ gap: 6 }}>
                    <button className="lib-filter-pill" aria-pressed={mode === 'cards'}
                      onClick={() => setViewModeOverrides(m => ({ ...m, [block.id]: 'cards' }))}>
                      实体卡片视图
                    </button>
                    <button className="lib-filter-pill" aria-pressed={mode === 'logic'}
                      onClick={() => setViewModeOverrides(m => ({ ...m, [block.id]: 'logic' }))}>
                      逻辑步骤流
                    </button>
                  </div>
                )}
                {mode === 'cards' ? (
                  <ActionVisualView source={block.source} onUpdateSource={updateSource}/>
                ) : (
                  <LogicFlowEditor source={block.source} draft={draft} onUpdateSource={updateSource} onJumpToEvent={jumpToEvent}/>
                )}
              </div>
            ) : block.kind === 'view' ? (
              <ViewVisualEditor source={block.source} draft={draft} onUpdateSource={updateSource}/>
            ) : (
              <pre>{block.source}</pre>
            )}
          </details>
        })}
      </div>)
    )}
  </div>
}
