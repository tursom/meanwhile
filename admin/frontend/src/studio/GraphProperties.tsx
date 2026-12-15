import { useState } from 'react';
import { Check, Undo2 } from 'lucide-react';
import { graphProperties, type GraphContext, type GraphRow, type Operation } from './graphPropertiesModel';

type Props = GraphContext & { onDraft: (d: Record<string, any>) => void };
const labels = { set: '赋值', increase: '增加', decrease: '减少' };

function Editor({ row, snapshot, onDraft }: Pick<Props, 'snapshot' | 'onDraft'> & { row: GraphRow }) {
  const { spec, operations, edit, dirty, base, label } = row;
  const valid = dirty && !row.error(edit);
  const initial = valid && typeof edit === 'object' ? Object.keys(edit)[0] as Operation : operations[0];
  const start = (op: Operation) => String(valid && op === initial ? (op === 'set' ? edit : edit[op]) : op === 'set' ? base : 1);
  const [op, setOp] = useState(initial);
  const [raw, setRaw] = useState(() => start(initial));
  const delta = op !== 'set';
  const number = delta || spec.type === 'Integer' || spec.type === 'Bounded';
  const value = number ? (/^-?\d+$/.test(raw) ? Number(raw) : NaN) : spec.type === 'Boolean' ? raw === 'true' : raw;
  const candidate = delta ? { [op]: value } : value;
  const error = row.error(candidate);
  const unchanged = dirty && JSON.stringify(candidate) === JSON.stringify(edit);
  const apply = () => {
    if (!error && !unchanged) onDraft(row.write(candidate));
  };
  const input = { 'aria-label': `${label} · ${labels[op]}`, 'aria-invalid': !!error, value: raw,
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => setRaw(e.target.value) };
  return <>
    <div className="mi-row">
      <div className="mi-grow">
        {operations.length === 1 ? <small>{labels[op]}</small> :
          <select aria-label={`${label} · 操作`} value={op} onChange={e => {
            const next = e.target.value as Operation;
            setOp(next);
            setRaw(start(next));
          }}>{operations.map(k => <option key={k} value={k}>{labels[k]}</option>)}</select>}
      </div>
      <div className="mi-grow">
        {spec.type === 'Boolean' ? <select {...input}><option value="true">是</option><option value="false">否</option></select> :
          spec.type === 'Enum' ? <select {...input}>{spec.values.filter((v: unknown) => typeof v === 'string').map((v: string) =>
            <option key={v} value={v}>{typeof spec.labels?.[v] === 'string' ? spec.labels[v] : v}</option>)}</select> :
          spec.type === 'Reference' ? <select {...input}>{row.targets.map(id => {
            const name = snapshot[spec.target][id]?.name;
            return <option key={id} value={id}>{typeof name === 'string' ? `${name} · ${id}` : id}</option>;
          })}</select> : spec.type === 'Text' ? <textarea {...input} rows={2} /> :
          <input {...input} type={number ? 'number' : 'text'} min={delta ? 1 : spec.min} max={delta ? undefined : spec.max}
            onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); apply(); } }} />}
      </div>
      <button type="button" className="mi-tool" disabled={!!error || unchanged} title="写入草稿" aria-label={`写入草稿 · ${label}`}
        onClick={apply}><Check size={15} /></button>
    </div>
    {error && <span className="mi-error" role="alert">{error}</span>}
    {delta && <small>相对步前结算后的值，结果以预演为准</small>}
  </>;
}

export function GraphProperties(props: Props) {
  const model = graphProperties(props);
  if (!model) return null;
  const { ref, reason, rows } = model;
  return <section className="mi-section" aria-label="图属性">
    <div className="mi-stack">
      <div className="mi-row"><strong>图属性</strong><code>{ref}</code></div>
      {reason && <span className="mi-note">只读 · {reason}</span>}
      {!reason && !rows.length && <span className="mi-note">没有已声明的属性值</span>}
      {rows.map(row => {
        const { name, typeId, label, spec, unit, blocked, dirty, edit, base } = row;
        const range = spec.min != null || spec.max != null ? `${spec.min ?? '−∞'} 至 ${spec.max ?? '∞'}` : '';
        return <div className="mi-stack mi-record" key={name}>
          <div className="mi-row"><strong className="mi-grow">{label}{unit && ` · ${unit}`}</strong>
            {dirty && <button type="button" className="mi-tool" title="撤回属性草稿" aria-label={`撤回 · ${label}`}
              onClick={() => props.onDraft(row.retract())}><Undo2 size={14} /></button>}
          </div>
          <code>{[name, typeId, range].filter(Boolean).join(' · ')}</code>
          <small>原值 {JSON.stringify(base) ?? '不存在'}</small>
          {dirty && <div>草稿 <code>{JSON.stringify(edit)}</code></div>}
          {blocked ? !reason && <span className="mi-note">只读 · {blocked}</span> : <>
            {dirty && row.error(edit) && <span className="mi-error">草稿：{row.error(edit)}</span>}
            <Editor key={JSON.stringify([ref, name, typeId, base, edit, row.operations])} row={row}
              snapshot={props.snapshot} onDraft={props.onDraft} />
          </>}
        </div>;
      })}
    </div>
  </section>;
}
