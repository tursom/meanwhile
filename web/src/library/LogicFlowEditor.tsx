import { useMemo, useState } from 'react'
import {
  AlertTriangle, ArrowDown, ArrowRight, ArrowUp, Bell, Calculator, Code2,
  Dices, GitCommitHorizontal, PencilLine, Plus, PlusSquare, ShieldCheck, Trash2,
} from 'lucide-react'
import { componentRecords } from './mwEntity'
import type { MwDraft } from './mwModel'
import {
  buildCardCatalog, checkStepOrderWarnings, collectTypedVars, getEventParamTypes, nextStepId,
  parseLogicBlock, serializeLogicBlock, summarizeLogicStep,
  type LogicBlock, type LogicCondition, type LogicOp, type LogicStep,
} from './mwLogic'
import { TypeBadge, TypedValueInput } from './TypedValueInput'

const OP_OPTIONS: Array<{ value: LogicOp; label: string }> = [
  { value: '==', label: '等于' },
  { value: '!=', label: '不等于' },
  { value: '>', label: '大于' },
  { value: '>=', label: '不小于' },
  { value: '<', label: '小于' },
  { value: '<=', label: '不大于' },
]

const STEP_META: Record<LogicStep['kind'], { title: string; cls: string }> = {
  guard: { title: '条件检查', cls: 'step-guard' },
  let_random: { title: '掷骰 / 随机', cls: 'step-random' },
  let_value: { title: '记住临时值', cls: 'step-let' },
  create_node: { title: '创建对象', cls: 'step-create' },
  create_edge: { title: '建立连线', cls: 'step-create' },
  set: { title: '修改属性', cls: 'step-write' },
  patch: { title: '写入卡片', cls: 'step-write' },
  emit: { title: '发出事件', cls: 'step-emit' },
  raw: { title: '高级逻辑块', cls: 'step-raw' },
}

function StepIcon({ kind }: { kind: LogicStep['kind'] }) {
  switch (kind) {
    case 'guard': return <ShieldCheck size={14}/>
    case 'let_random': return <Dices size={14}/>
    case 'let_value': return <Calculator size={14}/>
    case 'create_node': return <PlusSquare size={14}/>
    case 'create_edge': return <GitCommitHorizontal size={14}/>
    case 'set':
    case 'patch': return <PencilLine size={14}/>
    case 'emit': return <Bell size={14}/>
    case 'raw': return <Code2 size={14}/>
  }
}

export function LogicFlowEditor({
  source,
  draft,
  onUpdateSource,
  onJumpToEvent,
}: {
  source: string
  draft: MwDraft
  onUpdateSource: (next: string) => void
  onJumpToEvent?: (eventName: string) => void
}) {
  const block = useMemo(() => parseLogicBlock(source), [source])
  const catalog = useMemo(() => buildCardCatalog(draft), [draft])
  const eventNames = useMemo(() => draft.rawBlocks.filter(b => b.kind === 'event').map(b => b.name), [draft.rawBlocks])
  const reactionNames = useMemo(() => new Set(draft.rawBlocks.filter(b => b.kind === 'on').map(b => b.name)), [draft.rawBlocks])
  const [showCode, setShowCode] = useState(false)

  if (!block) return <pre>{source}</pre>

  const warnings = checkStepOrderWarnings(block)
  const cardNames = catalog.map(c => c.name)

  function commit(next: LogicBlock) {
    onUpdateSource(serializeLogicBlock(next))
  }

  function updateStep(idx: number, updater: (step: LogicStep) => LogicStep) {
    commit({
      ...block!,
      steps: block!.steps.map((s, i) => (i === idx ? updater(s) : s)),
    })
  }

  function moveStep(idx: number, delta: -1 | 1) {
    const nextIdx = idx + delta
    if (nextIdx < 0 || nextIdx >= block!.steps.length) return
    const copy = [...block!.steps]
    const [moved] = copy.splice(idx, 1)
    copy.splice(nextIdx, 0, moved)
    commit({ ...block!, steps: copy })
  }

  function removeStep(idx: number) {
    commit({ ...block!, steps: block!.steps.filter((_, i) => i !== idx) })
  }

  function addStep(kind: Exclude<LogicStep['kind'], 'raw'>) {
    const typedVars = collectTypedVars(block!, draft, block!.steps.length)
    const vars = typedVars.map(v => v.name)
    const defaultTarget = vars[0] || 'actor'
    const defaultCard = catalog[0]?.name || ''
    const defaultField = catalog[0]?.fields[0]?.name || ''
    let step: LogicStep
    switch (kind) {
      case 'guard':
        step = { id: nextStepId('g'), kind: 'guard', combinator: 'and', conditions: [{ kind: 'has', target: defaultTarget, component: defaultCard }] }
        break
      case 'let_random':
        step = { id: nextStepId('r'), kind: 'let_random', bind: 'roll', min: '1', max: '100' }
        break
      case 'let_value':
        step = { id: nextStepId('l'), kind: 'let_value', bind: 'temp', expr: '0' }
        break
      case 'create_node':
        step = { id: nextStepId('cn'), kind: 'create_node', bind: 'obj', idExpr: '', body: '{}' }
        break
      case 'create_edge': {
        const nodes = typedVars.filter(v => v.type === 'node')
        const local = draft.components.find(c => c.target === 'edge')
        const component = local?.name ?? (draft.uses.some(u => u.id === 'std.spatial')
          ? 'std.spatial::Passage' : window.prompt('连线卡片名')?.trim())
        if (!component) return
        const fields = component === 'std.spatial::Passage' ? '{ open: true }' : '{}'
        step = {
          id: nextStepId('ce'),
          kind: 'create_edge',
          from: nodes[0]?.name ?? defaultTarget,
          to: nodes[1]?.name ?? nodes[0]?.name ?? defaultTarget,
          bind: 'link',
          idExpr: '',
          body: `{ ${component} ${fields} }`,
        }
        break
      }
      case 'set':
        step = { id: nextStepId('s'), kind: 'set', target: defaultTarget, component: defaultCard, field: defaultField, value: '""' }
        break
      case 'patch':
        step = { id: nextStepId('p'), kind: 'patch', target: defaultTarget, component: defaultCard, fields: defaultField ? [{ key: defaultField, value: '""' }] : [] }
        break
      case 'emit':
        step = { id: nextStepId('e'), kind: 'emit', event: eventNames[0] || '', args: [] }
        break
    }
    commit({ ...block!, steps: [...block!.steps, step] })
  }

  function fieldsOf(componentName: string): string[] {
    const local = catalog.find(c => c.name === componentName)
    return local ? local.fields.map(f => f.name) : []
  }

  function fieldTypeOf(componentName: string, fieldName: string): string | undefined {
    const local = catalog.find(c => c.name === componentName)
    return local?.fields.find(f => f.name === fieldName)?.type
  }

  return <div className="stack" style={{ gap: 12 }}>
    <div className="lib-action-head">
      <div className="row" style={{ flexWrap: 'wrap', gap: 8, flex: 1 }}>
        {block.blockKind === 'action' ? <>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span className="muted">按钮名</span>
            <input value={block.label} placeholder={block.name} style={{ width: 150 }}
              onChange={e => commit({ ...block, label: e.target.value })}/>
          </label>
          <select aria-label="执行权限" value={block.permission}
            onChange={e => commit({ ...block, permission: e.target.value })}>
            <option value="write">玩家 / 主持人可点</option>
            <option value="author">仅主持人 / 开局</option>
            {block.permission === 'system_sync' && <option value="system_sync">系统同步</option>}
          </select>
        </> : (
          <span className="lib-badge user">触发源：当事件「{block.name}」发生时{block.when && <code> when {block.when}</code>}</span>
        )}
        {block.params.length > 0 && (
          <span className="row" style={{ gap: 5, flexWrap: 'wrap' }}>
            {block.params.map(p => (
              <span className="lib-param-chip" key={p.name}>
                <span>{p.name}</span>
                <TypeBadge type={p.type}/>
              </span>
            ))}
          </span>
        )}
      </div>
      <button aria-pressed={showCode} onClick={() => setShowCode(v => !v)}>
        <Code2 size={14}/>{showCode ? '返回步骤流' : '查看源码'}
      </button>
    </div>

    {showCode ? <pre>{source}</pre> : <>
      <div className="lib-flow-steps">
        {block.steps.length === 0 && <p className="muted">还没有逻辑步骤，点击下方按钮添加。</p>}
        {block.steps.map((step, idx) => {
          const meta = STEP_META[step.kind]
          const typedVars = collectTypedVars(block, draft, idx)
          const vars = typedVars.map(v => v.name)
          const warning = warnings.get(step.id)
          const targetListId = `vars-${step.id}`
          return <div className="lib-step-wrap" key={`${idx}:${step.kind}`}>
            {idx > 0 && <div className="lib-step-connector" aria-hidden="true"/>}
            <div className={`lib-step-card ${meta.cls}`}>
              <div className="between">
                <span className="row" style={{ gap: 6 }}>
                  <span className="lib-step-num">{idx + 1}</span>
                  <StepIcon kind={step.kind}/>
                  <strong>{meta.title}</strong>
                </span>
                <span className="row" style={{ gap: 4 }}>
                  <button aria-label={`上移步骤 ${idx + 1}`} disabled={idx === 0} onClick={() => moveStep(idx, -1)}>
                    <ArrowUp size={13}/>
                  </button>
                  <button aria-label={`下移步骤 ${idx + 1}`} disabled={idx === block.steps.length - 1} onClick={() => moveStep(idx, 1)}>
                    <ArrowDown size={13}/>
                  </button>
                  <button aria-label={`删除步骤 ${idx + 1}`} onClick={() => removeStep(idx)}>
                    <Trash2 size={13}/>
                  </button>
                </span>
              </div>

              <datalist id={targetListId}>
                {vars.map(v => <option key={v} value={v}/>)}
              </datalist>

              {step.kind === 'guard' && <div className="stack" style={{ gap: 8 }}>
                <div className="row" style={{ gap: 8 }}>
                  <select aria-label="条件组合方式" value={step.combinator}
                    onChange={e => updateStep(idx, s => (s.kind === 'guard' ? { ...s, combinator: e.target.value as 'and' | 'or' } : s))}>
                    <option value="and">全部满足（且）</option>
                    <option value="or">任一满足（或）</option>
                  </select>
                  <button onClick={() => updateStep(idx, s => (s.kind === 'guard' ? {
                    ...s, conditions: [...s.conditions, { kind: 'has', target: vars[0] || 'actor', component: cardNames[0] || '' }],
                  } : s))}><Plus size={12}/>加一条条件</button>
                </div>
                {step.conditions.map((cond, cIdx) => {
                  const setCond = (next: LogicCondition) => updateStep(idx, s => (s.kind === 'guard' ? {
                    ...s, conditions: s.conditions.map((c, j) => (j === cIdx ? next : c)),
                  } : s))
                  return <div className="lib-block-row" key={cIdx}>
                    <select value={cond.kind} onChange={e => {
                      const nextKind = e.target.value as LogicCondition['kind']
                      if (nextKind === 'has') setCond({ kind: 'has', target: vars[0] || 'actor', component: cardNames[0] || '' })
                      else if (nextKind === 'lacks') setCond({ kind: 'lacks', target: vars[0] || 'actor', component: cardNames[0] || '' })
                      else if (nextKind === 'nonempty') setCond({ kind: 'nonempty', target: vars[0] || 'text' })
                      else if (nextKind === 'compare') setCond({ kind: 'compare', target: vars[0] || 'actor', component: cardNames[0] || '', field: fieldsOf(cardNames[0] || '')[0] || '', op: '==', value: '""' })
                      else if (nextKind === 'var_compare') setCond({ kind: 'var_compare', left: vars[0] || 'roll', op: '<=', right: '50' })
                      else setCond({ kind: 'raw', source: '' })
                    }}>
                      <option value="has">拥有卡片</option>
                      <option value="lacks">缺少卡片</option>
                      <option value="compare">卡片属性比较</option>
                      <option value="var_compare">数值 / 变量比较</option>
                      <option value="nonempty">文字不为空</option>
                      <option value="raw">高级条件表达式</option>
                    </select>
                    {(cond.kind === 'has' || cond.kind === 'lacks') && <>
                      <input list={targetListId} value={cond.target} style={{ width: 92 }} placeholder="对象"
                        onChange={e => setCond({ ...cond, target: e.target.value })}/>
                      <input value={cond.component} style={{ width: 140 }} placeholder="卡片名"
                        onChange={e => setCond({ ...cond, component: e.target.value })}/>
                    </>}
                    {cond.kind === 'nonempty' && (
                      <input list={targetListId} value={cond.target} style={{ width: 120 }} placeholder="变量"
                        onChange={e => setCond({ ...cond, target: e.target.value })}/>
                    )}
                    {cond.kind === 'compare' && <>
                      <input list={targetListId} value={cond.target} style={{ width: 88 }} placeholder="对象"
                        onChange={e => setCond({ ...cond, target: e.target.value })}/>
                      <input value={cond.component} style={{ width: 118 }} placeholder="卡片"
                        onChange={e => setCond({ ...cond, component: e.target.value })}/>
                      <input value={cond.field} style={{ width: 88 }} placeholder="属性"
                        onChange={e => setCond({ ...cond, field: e.target.value })}/>
                      <select value={cond.op} onChange={e => setCond({ ...cond, op: e.target.value as LogicOp })}>
                        {OP_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                      <TypedValueInput
                        value={cond.value}
                        expectedType={fieldTypeOf(cond.component, cond.field)}
                        vars={typedVars}
                        ariaLabel="条件对比值"
                        onChange={nextVal => setCond({ ...cond, value: nextVal })}
                      />
                    </>}
                    {cond.kind === 'var_compare' && <>
                      <input list={targetListId} value={cond.left} style={{ width: 96 }} placeholder="左侧"
                        onChange={e => setCond({ ...cond, left: e.target.value })}/>
                      <select value={cond.op} onChange={e => setCond({ ...cond, op: e.target.value as LogicOp })}>
                        {OP_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                      </select>
                      <TypedValueInput
                        value={cond.right}
                        expectedType={typedVars.find(v => v.name === cond.left)?.type}
                        vars={typedVars}
                        ariaLabel="右侧对比值"
                        onChange={nextVal => setCond({ ...cond, right: nextVal })}
                      />
                    </>}
                    {cond.kind === 'raw' && (
                      <input value={cond.source} style={{ flex: 1 }} placeholder="原样保留的高级条件"
                        onChange={e => setCond({ kind: 'raw', source: e.target.value })}/>
                    )}
                    <button aria-label={`删除条件 ${cIdx + 1}`} onClick={() => updateStep(idx, s => (s.kind === 'guard' ? {
                      ...s, conditions: s.conditions.filter((_, j) => j !== cIdx),
                    } : s))}><Trash2 size={12}/></button>
                  </div>
                })}
              </div>}

              {step.kind === 'let_random' && <div className="lib-block-row">
                <span className="muted">从</span>
                <TypeBadge type="int"/>
                <input type="number" step={1} value={step.min} style={{ width: 70 }} aria-label="最小值"
                  onChange={e => updateStep(idx, s => (s.kind === 'let_random' ? { ...s, min: e.target.value } : s))}/>
                <span className="muted">到</span>
                <input type="number" step={1} value={step.max} style={{ width: 70 }} aria-label="最大值"
                  onChange={e => updateStep(idx, s => (s.kind === 'let_random' ? { ...s, max: e.target.value } : s))}/>
                <span className="muted">随机取整数，记作</span>
                <input value={step.bind} style={{ width: 96 }} aria-label="随机变量名"
                  onChange={e => updateStep(idx, s => (s.kind === 'let_random' ? { ...s, bind: e.target.value } : s))}/>
                <TypeBadge type="int"/>
              </div>}

              {step.kind === 'let_value' && <div className="lib-block-row">
                <span className="muted">记作</span>
                <input value={step.bind} style={{ width: 96 }} placeholder="变量名"
                  onChange={e => updateStep(idx, s => (s.kind === 'let_value' ? { ...s, bind: e.target.value } : s))}/>
                <span className="muted">=</span>
                <input list={targetListId} value={step.expr} style={{ flex: 1 }} placeholder="计算表达式"
                  onChange={e => updateStep(idx, s => (s.kind === 'let_value' ? { ...s, expr: e.target.value } : s))}/>
              </div>}

              {step.kind === 'create_node' && <div className="lib-block-row">
                <span className="muted">对象编号</span>
                <TypedValueInput
                  value={step.idExpr}
                  expectedType="str"
                  vars={typedVars}
                  ariaLabel="创建对象编号"
                  placeholder={step.bind}
                  minWidth={170}
                  onChange={nextRaw => updateStep(idx, s => (s.kind === 'create_node' ? { ...s, idExpr: nextRaw === '""' ? '' : nextRaw } : s))}
                />
                <span className="muted">记作</span>
                <input value={step.bind} style={{ width: 96 }} placeholder="引用名"
                  aria-label="对象引用名"
                  onChange={e => updateStep(idx, s => (s.kind === 'create_node' ? { ...s, bind: e.target.value } : s))}/>
                <TypeBadge type="node"/>
              </div>}

              {step.kind === 'create_edge' && <div className="lib-block-row">
                <span className="muted">从</span>
                <TypedValueInput
                  value={step.from}
                  expectedType="node"
                  vars={typedVars}
                  ariaLabel="连线起点"
                  allowVarToggle={false}
                  minWidth={120}
                  onChange={nextRaw => updateStep(idx, s => (s.kind === 'create_edge' ? { ...s, from: nextRaw } : s))}
                />
                <span className="muted">到</span>
                <TypedValueInput
                  value={step.to}
                  expectedType="node"
                  vars={typedVars}
                  ariaLabel="连线终点"
                  allowVarToggle={false}
                  minWidth={120}
                  onChange={nextRaw => updateStep(idx, s => (s.kind === 'create_edge' ? { ...s, to: nextRaw } : s))}
                />
                <span className="muted">编号</span>
                <TypedValueInput
                  value={step.idExpr}
                  expectedType="str"
                  vars={typedVars}
                  ariaLabel="连线编号"
                  placeholder={step.bind}
                  minWidth={155}
                  onChange={nextRaw => updateStep(idx, s => (s.kind === 'create_edge' ? { ...s, idExpr: nextRaw === '""' ? '' : nextRaw } : s))}
                />
                <span className="muted">记作</span>
                <input value={step.bind} style={{ width: 88 }} placeholder="引用名"
                  aria-label="连线引用名"
                  onChange={e => updateStep(idx, s => (s.kind === 'create_edge' ? { ...s, bind: e.target.value } : s))}/>
                <TypeBadge type="edge"/>
              </div>}

              {(step.kind === 'create_node' || step.kind === 'create_edge') && <>
                {componentRecords(step.body, step).map(record => <div className="lib-block-row" key={record.start}>
                  <span className="muted">{record.component}</span>
                  {record.fields.map(field => <label key={field.key}>{field.key}
                    <TypedValueInput value={field.value} vars={typedVars}
                      expectedType={fieldTypeOf(record.component, field.key)}
                      ariaLabel={`${record.component}.${field.key}`}
                      onChange={value => {
                        const prefix = field.shorthand ? `${field.key}: ` : ''
                        const body = step.body.slice(0, field.start) + prefix + value + step.body.slice(field.start + field.value.length)
                        updateStep(idx, () => ({ ...step, body }))
                      }}/>
                  </label>)}
                </div>)}
                <details>
                  <summary>初始卡片</summary>
                  <textarea key={step.body} spellCheck={false} defaultValue={step.body.slice(1, -1)}
                    placeholder="Component { field: value }" onBlur={e => {
                      const inner = e.target.value
                      const next = { ...step, body: `{${inner}}` }
                      if (step.kind === 'create_edge' && !componentRecords(next.body, next).length) {
                        e.target.value = step.body.slice(1, -1)
                        return
                      }
                      if (next.body !== step.body) updateStep(idx, () => next)
                    }}/>
                </details>
              </>}

              {step.kind === 'set' && <div className="lib-block-row">
                <input list={targetListId} value={step.target} style={{ width: 92 }} placeholder="对象"
                  onChange={e => updateStep(idx, s => (s.kind === 'set' ? { ...s, target: e.target.value } : s))}/>
                <span className="muted">的</span>
                <input value={step.component} style={{ width: 120 }} placeholder="卡片名"
                  onChange={e => updateStep(idx, s => (s.kind === 'set' ? { ...s, component: e.target.value } : s))}/>
                <span className="muted">.</span>
                <input value={step.field} style={{ width: 92 }} placeholder="属性"
                  onChange={e => updateStep(idx, s => (s.kind === 'set' ? { ...s, field: e.target.value } : s))}/>
                <span className="muted">设为</span>
                <TypedValueInput
                  value={step.value}
                  expectedType={fieldTypeOf(step.component, step.field)}
                  vars={typedVars}
                  ariaLabel="新值"
                  minWidth={160}
                  onChange={nextVal => updateStep(idx, s => (s.kind === 'set' ? { ...s, value: nextVal } : s))}
                />
              </div>}

              {step.kind === 'patch' && <div className="stack" style={{ gap: 6 }}>
                <div className="lib-block-row">
                  <span className="muted">对象</span>
                  <input list={targetListId} value={step.target} style={{ width: 96 }}
                    onChange={e => updateStep(idx, s => (s.kind === 'patch' ? { ...s, target: e.target.value } : s))}/>
                  <span className="muted">卡片</span>
                  <input value={step.component} style={{ width: 140 }}
                    onChange={e => updateStep(idx, s => (s.kind === 'patch' ? { ...s, component: e.target.value } : s))}/>
                  <button onClick={() => updateStep(idx, s => (s.kind === 'patch' ? {
                    ...s, fields: [...s.fields, { key: fieldsOf(s.component)[0] || 'field', value: '""' }],
                  } : s))}><Plus size={12}/>加字段</button>
                </div>
                {step.fields.map((f, fIdx) => <div className="lib-block-row" key={fIdx}>
                  <input value={f.key} style={{ width: 100 }} placeholder="字段"
                    onChange={e => updateStep(idx, s => (s.kind === 'patch' ? {
                      ...s, fields: s.fields.map((x, j) => (j === fIdx ? { ...x, key: e.target.value } : x)),
                    } : s))}/>
                  <span className="muted">=</span>
                  <TypedValueInput
                    value={f.value}
                    expectedType={fieldTypeOf(step.component, f.key)}
                    vars={typedVars}
                    ariaLabel={`字段 ${f.key} 的值`}
                    minWidth={165}
                    onChange={nextVal => updateStep(idx, s => (s.kind === 'patch' ? {
                      ...s, fields: s.fields.map((x, j) => (j === fIdx ? { ...x, value: nextVal } : x)),
                    } : s))}
                  />
                  <button aria-label={`删除字段 ${fIdx + 1}`} onClick={() => updateStep(idx, s => (s.kind === 'patch' ? {
                    ...s, fields: s.fields.filter((_, j) => j !== fIdx),
                  } : s))}><Trash2 size={12}/></button>
                </div>)}
              </div>}

              {step.kind === 'emit' && (() => {
                const evTypes = getEventParamTypes(draft, step.event)
                return <div className="stack" style={{ gap: 6 }}>
                  <div className="lib-block-row">
                    <span className="muted">触发事件</span>
                    <select value={step.event}
                      onChange={e => updateStep(idx, s => (s.kind === 'emit' ? { ...s, event: e.target.value } : s))}>
                      {!eventNames.includes(step.event) && step.event && <option value={step.event}>{step.event}</option>}
                      {eventNames.map(ev => <option key={ev} value={ev}>{ev}</option>)}
                    </select>
                    <button onClick={() => updateStep(idx, s => (s.kind === 'emit' ? {
                      ...s, args: [...s.args, { key: 'arg', value: vars[0] || '""' }],
                    } : s))}><Plus size={12}/>加参数</button>
                    {onJumpToEvent && reactionNames.has(step.event) && (
                      <button onClick={() => onJumpToEvent(step.event)}>
                        查看响应联动 <ArrowRight size={12}/>
                      </button>
                    )}
                  </div>
                  {step.args.map((a, aIdx) => <div className="lib-block-row" key={aIdx}>
                    <input value={a.key} style={{ width: 100 }} placeholder="参数名"
                      onChange={e => updateStep(idx, s => (s.kind === 'emit' ? {
                        ...s, args: s.args.map((x, j) => (j === aIdx ? { ...x, key: e.target.value } : x)),
                      } : s))}/>
                    <span className="muted">=</span>
                    <TypedValueInput
                      value={a.value}
                      expectedType={evTypes.get(a.key)}
                      vars={typedVars}
                      ariaLabel={`参数 ${a.key} 的值`}
                      minWidth={165}
                      onChange={nextVal => updateStep(idx, s => (s.kind === 'emit' ? {
                        ...s, args: s.args.map((x, j) => (j === aIdx ? { ...x, value: nextVal } : x)),
                      } : s))}
                    />
                    <button aria-label={`删除参数 ${aIdx + 1}`} onClick={() => updateStep(idx, s => (s.kind === 'emit' ? {
                      ...s, args: s.args.filter((_, j) => j !== aIdx),
                    } : s))}><Trash2 size={12}/></button>
                  </div>)}
                </div>
              })()}

              {step.kind === 'raw' && (
                <textarea rows={Math.min(6, step.source.split('\n').length + 1)} value={step.source} spellCheck={false}
                  onChange={e => updateStep(idx, () => ({ ...step, source: e.target.value }))}/>
              )}

              <small className="muted">{summarizeLogicStep(step)}</small>
              {warning && <small className="lib-step-warn"><AlertTriangle size={12}/>{warning}</small>}
            </div>
          </div>
        })}
      </div>

      <div className="lib-add-step-bar" role="group" aria-label="添加逻辑步骤">
        <span className="muted" style={{ fontSize: 12 }}>+ 添加步骤：</span>
        <button onClick={() => addStep('guard')}><ShieldCheck size={13}/>条件检查</button>
        <button onClick={() => addStep('let_random')}><Dices size={13}/>掷骰随机</button>
        <button onClick={() => addStep('let_value')}><Calculator size={13}/>临时值</button>
        <button onClick={() => addStep('create_node')}><PlusSquare size={13}/>创建对象</button>
        <button onClick={() => addStep('create_edge')}><GitCommitHorizontal size={13}/>建立连线</button>
        <button onClick={() => addStep('set')}><PencilLine size={13}/>修改属性</button>
        <button onClick={() => addStep('patch')}><PencilLine size={13}/>写入卡片</button>
        <button onClick={() => addStep('emit')}><Bell size={13}/>发出事件</button>
      </div>
    </>}
  </div>
}
