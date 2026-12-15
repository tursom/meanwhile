import { useId, useState } from 'react';
import { ChevronDown, ChevronUp, Plus, X } from 'lucide-react';

type Obj = Record<string, any>;
type Field = { schema: Obj; value: any; onChange: (value: any) => void; snapshot: Obj; path?: string[] };
const names: Record<string, string> = {
  input: '玩家输入',
  narration: '正文',
  minutes: '经过分钟',
  start_clock: '起始时刻',
  changes: '状态变化',
  characters: '人物',
  items: '物品',
  scenes: '场景',
  passages: '通道',
  relationships: '关系',
  world: '世界',
  routes: '路线',
  payments: '交易',
  actions: '图变换',
  invoke: '资源动作',
  simulation: '场外模拟',
  timers: '定时器',
  schedule: '排程',
  components: '组件',
  definitions: '类型定义',
  status_values: '可编辑创世状态',
  graph: '世界图',
  touch: '关注对象',
  end_scopes: '结束作用域',
  arrivals: '候场入场',
  view_widgets: '视图组件',
  memory: '叙述者摘要',
  long_term: '长期',
  recent: '近期',
  next: '后续',
  accounts: '账目',
  events: '事件',
  noise_range: '声音范围',
  smell_range: '气味范围',
  environment: '环境',
  parent: '所属场景',
  body: '身体',
  mind: '心理',
  outfit: '穿戴',
  skills: '技能',
  knowledge: '知识',
  intentions: '计划',
  profile: '档案',
  intimacy: '亲密',
  promises: '约定',
  impressions: '印象',
  last_updated: '最近更新',
  sound_transmission: '声音透过率',
  smell_transmission: '气味透过率',
  summary: '摘要',
  participants: '参与者',
  witnesses: '目击者',
  perspectives: '个人视角',
  recall: '回想（人物 → 记忆标签）',
  node_types: '节点类型',
  edge_types: '边类型',
  nodes: '节点',
  edges: '边',
  projections: '投影',
  rules: '规则',
  property_edits: '属性变化',
  field_types: '场类型',
  fields: '宏观场',
  profiles: '画像',
  director_config: '导演设置',
  director_replies: '导演答复',
  from: '付款人',
  to: '收款人',
  reason: '原因',
  amount: '金额',
  label: '名称',
  type: '类型',
  audience: '可见范围',
  value: '值',
  note: '备注',
  actor: '执行者',
  action: '动作',
  kind: '种类',
  after: '延时',
  target: '目标',
  scene: '场景',
  extensions: '扩展',
};
export function fieldLabel(key: string) {
  return Object.hasOwn(names, key) ? names[key] : key;
}

const primitives = {
  string: '文本',
  integer: '整数',
  number: '数值',
  boolean: '布尔',
  object: '对象',
  array: '列表',
  null: '空值',
};
const dynamic = Object.keys(primitives)
  .filter((t) => t !== 'integer')
  .map((type) => ({ type }));
function variants(root: Obj, field: Obj): Obj[] {
  const ref = field.$ref?.split('/').at(-1);
  const resolved = ref ? root.$defs?.[ref] || {} : field;
  const union = resolved.anyOf || resolved.oneOf;
  if (union) return union.flatMap((s: Obj) => variants(root, s));
  if (!resolved.type && !resolved.enum && !('const' in resolved) && !resolved.properties) return dynamic;
  return [resolved];
}

function matches(s: Obj, v: any) {
  if (v === null) return s.type === 'null';
  if (Array.isArray(v)) return s.type === 'array';
  if (typeof v !== 'object') return s.type === typeof v || (s.type === 'integer' && Number.isInteger(v));
  if (s.type !== 'object' && !s.properties) return false;
  return (
    Object.entries<Obj>(s.properties || {}).every(([k, p]) => !('const' in p) || p.const === v[k]) &&
    (s.additionalProperties !== false ||
      Object.keys(v).every((k) => Object.hasOwn(s.properties || {}, k) || s.patternProperties))
  );
}

function child(schema: Obj, key: string): Obj {
  if (schema.type === 'array') return schema.items || {};
  if (Object.hasOwn(schema.properties || {}, key)) return schema.properties[key];
  return Object.values<Obj>(schema.patternProperties || {})[0] || schema.additionalProperties || {};
}

function initial(root: Obj, s: Obj, depth = 0): any {
  if ('const' in s) return s.const;
  if (s.enum) return s.enum[0];
  if (s.type === 'array') return [];
  if (s.type === 'object' || s.properties) {
    return Object.fromEntries(
      (depth > 5 ? [] : s.required || []).map((k: string) => [
        k,
        initial(root, variants(root, child(s, k))[0], depth + 1),
      ]),
    );
  }
  if (s.type === 'null') return null;
  if (s.type === 'integer' || s.type === 'number') return s.minimum ?? (s.exclusiveMinimum ?? -1) + 1;
  return s.type === 'boolean' ? false : '';
}

export function SchemaForm({ schema, value, snapshot, path = [], onChange }: Field) {
  const field = path.reduce((s, key) => child(variants(schema, s)[0], key), schema);
  return (
    <NodeEditor schema={schema} field={field} path={path} value={value} snapshot={snapshot} onChange={onChange} />
  );
}

function NodeEditor({ schema, field, path, value, snapshot, onChange }: Required<Field> & { field: Obj }) {
  const [key, setKey] = useState('');
  const list = useId();
  const options = variants(schema, field);
  const index = Math.max(
    0,
    options.findIndex((s) => matches(s, value)),
  );
  const s = options[index];
  const kind = s.type;
  const array = kind === 'array';
  const entries = value && typeof value === 'object' ? Object.entries(value) : [];
  const keyName = path.at(-1) || '';
  const keys = Object.keys(s.properties || {}).filter((k) => !Object.hasOwn(value || {}, k));
  const free = s.patternProperties || s.additionalProperties !== false;
  const targets = (target: unknown) => {
    const parts = typeof target === 'string' ? [target] : Array.isArray(target) ? target : [];
    if (!parts.length) return [];
    const collection = parts.reduce((obj, k) => typeof k === 'string' && obj && Object.hasOwn(obj, k) ? obj[k] : undefined, snapshot);
    return Object.keys(collection ?? {});
  };
  const refs = targets(s['x-target'] ?? field['x-target']);
  const suggestions = targets(s['x-key-target'] ?? field['x-key-target']);
  const add = (k: string) => {
    if (!k || Object.hasOwn(value || {}, k)) return;
    const next = initial(schema, variants(schema, child(s, k))[0]);
    onChange(array ? [...(value || []), next] : { ...value, [k]: next });
    setKey('');
  };
  const move = (at: number, to: number) => {
    const next = [...value];
    next.splice(to, 0, ...next.splice(at, 1));
    onChange(next);
  };
  if (path.length > 36) return <span>嵌套过深</span>;
  return (
    <div className="sf-node">
      {options.length > 1 && (
        <select
          className="select"
          aria-label={`${keyName} 值类型`}
          value={index}
          onChange={(e) => onChange(initial(schema, options[+e.target.value]))}
        >
          {options.map((o, i) => (
            <option key={i} value={i}>
              {o.properties?.type?.const ?? o.title ?? primitives[o.type as keyof typeof primitives] ?? o.type}
            </option>
          ))}
        </select>
      )}
      {kind === 'null' ? null : kind === 'array' || kind === 'object' || s.properties ? (
        <>
          {entries.map(([k, v]) => (
            <div key={k} className="sf-line">
              <div className="sf-row">
                <span title={k}>
                  {array ? `#${+k + 1}` : fieldLabel(k)}
                  {s.required?.includes(k) && ' *'}
                </span>
                {array && (
                  <>
                    <button className="btn btn-sm" title="上移" disabled={!+k} onClick={() => move(+k, +k - 1)}>
                      <ChevronUp size={13} />
                    </button>
                    <button
                      className="btn btn-sm"
                      title="下移"
                      disabled={+k === value.length - 1}
                      onClick={() => move(+k, +k + 1)}
                    >
                      <ChevronDown size={13} />
                    </button>
                  </>
                )}
                <button
                  className="btn btn-sm"
                  title={`从草稿移除 ${k}`}
                  onClick={() =>
                    onChange(
                      array
                        ? value.filter((_: any, i: number) => i !== +k)
                        : Object.fromEntries(entries.filter(([name]) => name !== k)),
                    )
                  }
                >
                  <X size={13} />
                </button>
              </div>
              <NodeEditor
                schema={schema}
                field={child(s, k)}
                path={[...path, k]}
                value={v}
                snapshot={snapshot}
                onChange={(x) => {
                  if (array) {
                    const next = [...value];
                    next[+k] = x;
                    onChange(next);
                  } else onChange({ ...value, [k]: x });
                }}
              />
            </div>
          ))}
          {array ? (
            <button
              className="btn btn-sm"
              disabled={entries.length >= s.maxItems}
              onClick={() => add(String(entries.length))}
            >
              <Plus size={13} />
              新增条目
            </button>
          ) : (
            <>
              {keys.length > 0 && (
                <select
                  className="select"
                  aria-label={`新增 ${keyName} 字段`}
                  value=""
                  onChange={(e) => add(e.target.value)}
                >
                  <option value="">＋ 添加字段</option>
                  {keys.map((k) => (
                    <option key={k} value={k}>
                      {fieldLabel(k)}
                      {k !== fieldLabel(k) ? ` · ${k}` : ''}
                      {s.required?.includes(k) && ' *'}
                    </option>
                  ))}
                </select>
              )}
              {free && (
                <div className="sf-row">
                  <input
                    className="input"
                    list={list}
                    placeholder="字段名或对象 ID"
                    value={key}
                    onChange={(e) => setKey(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        add(key.trim());
                      }
                    }}
                  />
                  <datalist id={list}>
                    {(s.propertyNames?.enum || suggestions).map((k: string) => (
                      <option key={k}>{k}</option>
                    ))}
                  </datalist>
                  <button
                    className="btn btn-sm"
                    title="新增字段"
                    disabled={!key.trim() || Object.hasOwn(value || {}, key.trim())}
                    onClick={() => add(key.trim())}
                  >
                    <Plus size={14} />
                  </button>
                </div>
              )}
            </>
          )}
        </>
      ) : 'const' in s ? (
        <code>{String(s.const)}</code>
      ) : s.enum ? (
        <select
          className="select"
          value={s.enum.indexOf(value)}
          onChange={(e) => onChange(s.enum[+e.target.value])}
        >
          {s.enum.map((x: any, i: number) => (
            <option key={i} value={i}>
              {String(x)}
            </option>
          ))}
        </select>
      ) : kind === 'boolean' ? (
        <label>
          <input type="checkbox" checked={!!value} onChange={(e) => onChange(e.target.checked)} />{' '}
          {value ? '是' : '否'}
        </label>
      ) : kind === 'number' || kind === 'integer' ? (
        <div className="sf-row">
          {s.minimum === 0 && s.maximum === 100 && (
            <input type="range" min={0} max={100} value={value} onChange={(e) => onChange(+e.target.value)} />
          )}
          <input
            aria-label={keyName}
            className="input"
            type="number"
            min={s.minimum}
            max={s.maximum}
            step={kind === 'integer' ? 1 : 'any'}
            value={value ?? ''}
            onChange={(e) => onChange(e.target.value === '' ? '' : +e.target.value)}
          />
        </div>
      ) : refs.length ? (
        <>
          <input
            className="input"
            aria-label={keyName}
            list={list}
            value={value ?? ''}
            onChange={(e) => onChange(e.target.value)}
          />
          <datalist id={list}>
            {refs.map((k) => (
              <option key={k}>{k}</option>
            ))}
          </datalist>
        </>
      ) : (
        <textarea
          className="input"
          aria-label={keyName}
          rows={String(value || '').length > 40 ? 3 : 1}
          value={value ?? ''}
          maxLength={s.maxLength}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </div>
  );
}
