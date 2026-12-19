import { buildArgs, isObject, isValue, parseJSON, unwrapOptional, type Enums, type Params } from './workbenchValues'

function describe(type: string) {
  switch (type) {
    case 'ref(node)': return '节点 ID'
    case 'ref(edge)': return '边 ID'
    case 'ref': case 'ref(any)': return '节点 ID 或 edge:边 ID'
    case 'int': return '整数'
    case 'float': return '有限浮点数，如 1.25 或 1e-3'
    case 'str': return '文本'
    case 'bool': return '布尔值'
    case 'decimal': return '十进制数，如 -0.25'
    case 'rational': return '分数，如 2/3'
    default: return type.startsWith('list(') ? `JSON 数组 · ${type}` : type
  }
}

export interface FormValues {
  fields: Record<string, unknown>
  json?: string
}

export function newForm(params: Params, defaults: Record<string, unknown> = {}): FormValues {
  const empty = Object.fromEntries(Object.entries(params).filter(([, type]) => type !== unwrapOptional(type)).map(([key]) => [key, null]))
  // Keep the original tagged values, including foreign scopes and exact numbers. Do not
  // discard unexpected keys: buildArgs must reject them before anything can run.
  return { fields: { ...empty, ...structuredClone(defaults) } }
}

export function readForm(params: Params, { fields, json }: FormValues, scope: string, enums: Enums) {
  const input = json !== undefined ? parseJSON(json) : Object.fromEntries(Object.entries(fields).map(([key, value]) => {
    if (typeof value === 'string' && Object.hasOwn(params, key) && unwrapOptional(params[key]).startsWith('list(')) {
      return [key, parseJSON(value)]
    }
    return [key, value]
  }))
  return buildArgs(params, input, scope, enums)
}

// Simple presets remain editable in the form. Complex bindings can be edited in
// advanced mode, never by converting a displayed ID back to a different scope.
function fieldText(value: unknown, scope: string, type: string) {
  if (value === undefined) return ''
  if (value === null) return null
  if (isValue(value)) {
    if (value.t === 'null') return null
    if (value.t === 'list') return JSON.stringify(value.v)
    if (value.t === 'ref' && isObject(value.v) && value.v.origin === 'persistent' && value.v.scope === scope && isObject(value.v.id)) {
      const { id, kind } = value.v.id
      return kind === 'edge' && type !== 'ref(edge)' ? `edge:${id}` : String(id)
    }
    if (typeof value.v === 'object') return undefined
    return String(value.v)
  }
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

function Field({ name, type, value, change, enums, scope, label }: {
  name: string; type: string; value: unknown; change: (value: unknown) => void; enums: Enums; scope: string; label: string
}) {
  const inner = unwrapOptional(type)
  const text = fieldText(value, scope, inner)
  const choices = Object.hasOwn(enums, inner) ? enums[inner].values : undefined
  const props = { 'aria-label': label, value: text ?? '', disabled: text === null && inner !== type }
  return <div className="wb-field">
    <label>
      <span>{label} <small className="muted">{label !== name && `${name} · `}{describe(inner)}</small></span>
      {text === undefined ? <textarea aria-label={label} readOnly value={JSON.stringify(value, null, 2)} rows={4}/> :
        choices ? <select {...props} required onChange={e => change(e.target.value)}>
          <option value="" disabled>请选择</option>
          {choices.map(item => <option key={item} value={item}>{item}</option>)}
        </select> : inner === 'bool' ? <select {...props} required onChange={e => change(e.target.value)}>
          <option value="" disabled>请选择</option>
          <option value="true">是 · true</option><option value="false">否 · false</option>
        </select> : inner.startsWith('list(') ?
          <textarea {...props} rows={3} spellCheck={false} onChange={e => change(e.target.value)}/> :
          <input {...props} type={inner === 'int' || inner === 'float' ? 'number' : 'text'}
            step={inner === 'float' ? 'any' : undefined} required={inner !== 'str'}
            placeholder={describe(inner)} onChange={e => change(e.target.value)}/>}
    </label>
    {text === undefined && <small className="muted">保留原始值，请在高级 JSON 中修改。</small>}
    {type !== inner && <label className="wb-check"><input type="checkbox" checked={text === null}
      onChange={e => change(e.target.checked ? null : '')}/>将 {label} 设为空值</label>}
  </div>
}

export function WorkbenchFields({ params, form, scope, enums, labels, onChange }: {
  params: Params; form: FormValues; scope: string; enums: Enums; labels?: Record<string, string>
  onChange: (next: FormValues) => void
}) {
  const { fields, json } = form
  function toggle() {
    if (json !== undefined) return onChange({ fields })
    let input: unknown
    try { input = readForm(params, form, scope, enums) } catch {
      input = { ...Object.fromEntries(Object.keys(params).map(key => [key, ''])), ...fields }
    }
    onChange({ fields, json: JSON.stringify(input, null, 2) })
  }
  const keys = Object.keys(params)
  return <div className="stack">
    <div className="row">
      <strong>{keys.length ? '操作参数' : '无需参数'}</strong>
      <button type="button" onClick={toggle}>{json === undefined ? '高级 JSON' : '放弃 JSON，返回表单'}</button>
    </div>
    {json === undefined ? <div className="wb-grid">
      {keys.map(key => <Field key={key} name={key} type={params[key]} enums={enums} scope={scope} value={fields[key]}
        label={labels && Object.hasOwn(labels, key) ? labels[key] : key}
        change={value => onChange({ fields: { ...fields, [key]: value } })}/>)}
    </div> : <label>参数 JSON
      <textarea aria-label="参数 JSON" rows={10} spellCheck={false} value={json}
        onChange={e => onChange({ fields, json: e.target.value })}/>
      <small className="muted">只填参数对象，允许普通值或带 t、v 的值。引用可直接填当前作用域的实体 ID，精确小数与分数请用字符串。</small>
    </label>}
  </div>
}
