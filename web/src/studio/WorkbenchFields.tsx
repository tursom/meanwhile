import { useState } from 'react'
import { buildArgs, parseJSON, unwrapOptional, type Enums, type Params } from './workbenchValues'

const labels = new Map(Object.entries({
  clock: '时钟节点', item: '事项节点', now: '初始时间', unit: '时间单位', delta: '推进量',
  at: '触发时间', through: '截止时间', delay: '延迟时间', message: '消息', text: '文本',
  actor: '行动者', source: '来源', target: '目标', owner: '持有者', amount: '数量',
  reason: '原因', name: '名称', status: '状态', title: '标题', content: '内容',
}))

function describe(type: string) {
  switch (type) {
    case 'ref(node)': return '节点 ID'
    case 'ref(edge)': return '边 ID'
    case 'ref': case 'ref(any)': return '节点 ID 或 edge:边 ID'
    case 'int': return '整数'
    case 'str': return '文本'
    case 'bool': return '布尔值'
    case 'decimal': return '十进制数，如 -0.25'
    case 'rational': return '分数，如 2/3'
    default: return type.startsWith('list(') ? `JSON 数组 · ${type}` : type
  }
}

function initial(type: string, name: string) {
  if (type === 'bool') return 'false'
  if (type.startsWith('list(')) return '[]'
  if (type === 'str' && name === 'unit') return 'minute'
  if (type === 'int' && name === 'now') return '0'
  return ''
}

type Fields = Record<string, string | null>

function formInput(params: Params, fields: Fields) {
  return Object.fromEntries(Object.entries(params).map(([name, type]) => {
    const value = fields[name]
    return [name, value && unwrapOptional(type).startsWith('list(') ? parseJSON(value) : value]
  }))
}

function Field({ name, type, value, change, enums }: {
  name: string; type: string; value: string | null; change: (value: string | null) => void; enums: Enums
}) {
  const inner = unwrapOptional(type)
  const choices = Object.hasOwn(enums, inner) ? enums[inner]!.values : undefined
  const label = labels.get(name) ?? name
  const props = { 'aria-label': label, value: value ?? '', disabled: value === null }
  return <div className="wb-field">
    <label>
      <span>{label} <small className="muted">{label !== name && `${name} · `}{describe(inner)}</small></span>
      {choices ? <select {...props} required onChange={e => change(e.target.value)}>
        <option value="" disabled>请选择</option>
        {choices.map(item => <option key={item} value={item}>{item}</option>)}
      </select> : inner === 'bool' ? <select {...props} onChange={e => change(e.target.value)}>
        <option value="true">是 · true</option><option value="false">否 · false</option>
      </select> : inner.startsWith('list(') ?
        <textarea {...props} rows={3} spellCheck={false} onChange={e => change(e.target.value)}/> :
        <input {...props} type={inner === 'int' ? 'number' : 'text'} required={inner !== 'str'}
          placeholder={name === 'clock' ? '如 clock' : name === 'item' ? '如 alarm' : describe(inner)}
          onChange={e => change(e.target.value)}/>}
    </label>
    {type !== inner && <label className="wb-check"><input type="checkbox" checked={value === null}
      onChange={e => change(e.target.checked ? null : initial(inner, name))}/>将 {label} 设为空值</label>}
  </div>
}

export function useWorkbenchFields(params: Params, scope: string, enums: Enums, invalidate: () => void) {
  const [fields, setFields] = useState<Fields>(() => Object.fromEntries(
    Object.entries(params).map(([key, type]) => [key, type === unwrapOptional(type) ? initial(type, key) : null]),
  ))
  const [json, setJSON] = useState<string>()

  function read() {
    const input = json === undefined ? formInput(params, fields) : parseJSON(json)
    return buildArgs(params, input, scope, enums)
  }
  function toggle() {
    invalidate()
    if (json !== undefined) return setJSON(undefined)
    try {
      setJSON(JSON.stringify(read(), null, 2))
    } catch {
      // Empty fields are useful as a template before all required values are set.
      setJSON(JSON.stringify(fields, null, 2))
    }
  }
  const keys = Object.keys(params)
  const editor = <div className="stack">
    <div className="row">
      <strong>{keys.length ? '操作参数' : '无需参数'}</strong>
      <button type="button" onClick={toggle}>{json === undefined ? '高级 JSON' : '放弃 JSON，返回表单'}</button>
    </div>
    {json === undefined ? <div className="wb-grid">
      {keys.map(key => <Field key={key} name={key} type={params[key]!} enums={enums} value={fields[key] ?? null}
        change={value => { invalidate(); setFields({ ...fields, [key]: value }) }}/>) }
    </div> : <label>参数 JSON
      <textarea aria-label="参数 JSON" rows={10} spellCheck={false} value={json}
        onChange={e => { invalidate(); setJSON(e.target.value) }}/>
      <small className="muted">只填参数对象，允许普通值或带 t、v 的值。引用可直接填当前作用域的实体 ID，精确小数与分数请用字符串。</small>
    </label>}
  </div>
  return { editor, read }
}
