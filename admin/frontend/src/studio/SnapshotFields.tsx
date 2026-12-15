import { useState } from 'react';
import { Pencil, RotateCcw } from 'lucide-react';
import { at, forObject, keys, objectPath, own, ownerOf, put, type Data, type InspectorProps, type Model } from './inspectorModel';
import { fieldLabel, SchemaForm } from './SchemaForm';

export function FieldTree({ value }: { value: any }) {
  const [limit, more] = useState(40);
  const [expanded, toggle] = useState<Record<string, boolean>>({});
  if (value === null) return <code>null</code>;
  if (typeof value !== 'object') return <span className="mi-value">{value === '' ? '""' : String(value)}</span>;
  const fields = keys(value);
  if (!fields.length) return <code>{Array.isArray(value) ? '[]' : '{}'}</code>;
  return <div className="mi-stack mi-record">{fields.slice(0, limit).map(key => {
    const v = value[key];
    const label = Array.isArray(value) ? `#${Number(key) + 1}` : fieldLabel(key);
    return v && typeof v === 'object' ? <details key={key} onToggle={e => {
      const open = e.currentTarget.open;
      toggle(old => ({ ...old, [key]: open }));
    }}><summary>{label} <small>{keys(v).length}</small></summary>
      {expanded[key] && <FieldTree value={v} />}</details>
      : <div key={key}><small title={key}>{label} · </small><FieldTree value={v} /></div>;
  })}{fields.length > limit && <button className="btn btn-sm" onClick={() => more(limit + 40)}>更多 · {fields.length - limit}</button>}</div>;
}

// Only skip paths actually handled by the dedicated controls. Nested siblings remain discoverable.
const covered: Record<string, string[]> = {
  world: ['day', 'weekday', 'clock', 'weather', 'occasion', 'location', 'elapsed_minutes'],
  characters: ['pose', 'pose_brief', 'posture', 'expression', 'gaze', 'gaze_scene', 'capabilities', 'archetype',
    'spatial.scene', 'spatial.anchor', 'spatial.facing', 'spatial.covered_by', 'hands.left', 'hands.right', 'inventory', 'cash'],
  scenes: ['name', 'environment.temperature', 'environment.humidity', 'environment.lighting', 'environment.privacy',
    'environment.noise', 'environment.smell', 'facilities', 'details', 'locals'],
  items: ['name', 'temperature'],
  passages: ['a', 'b', 'door'],
  relationships: ['identity', 'affection', 'trust', 'familiarity', 'closeness'],
};
const structs: Record<string, string> = { characters: 'core.Character', scenes: 'spatial.Scene', items: 'core.Item',
  passages: 'spatial.Passage', relationships: 'social.Relationship', world: 'core.World' };

type Props = InspectorProps & { model: Model };
export function RemainingFields(props: Props) {
  const { model, selection, schema, snapshot } = props;
  const [group, id] = selection;
  const base = model.base(group, id);
  const scoped = forObject(schema, group, base);
  const target = scoped.$defs?.SnapshotChanges?.properties?.[group];
  const ref = (target?.additionalProperties ?? target)?.$ref;
  const fields = scoped.$defs?.[ref?.split('/').at(-1)]?.properties;
  const skip = new Set([...covered[group], 'extensions', 'intimacy.extensions']);
  const locks = Object.values<Data>(snapshot.author?.locks ?? {}).filter(lock => lock.target === ownerOf(selection));
  function render(value: Data, specs: Data, struct: string, path: string[]): React.ReactNode[] {
    const definition = model.definition(struct);
    return keys(value).flatMap(key => {
      const segment = [...path, key];
      const full = segment.join('.');
      if (skip.has(full)) return [];
      const spec = own(specs, key) ? specs[key] : undefined;
      const prop = model.definition(definition.properties?.[key]);
      const type = definition.fields?.[key]?.replace(/^Optional<(.+)>$/, '$1');
      const label = prop.label || fieldLabel(key);
      const choices: Data[] = spec?.anyOf ?? (spec ? [spec] : []);
      const nested = choices.map(v => scoped.$defs?.[v.$ref?.split('/').at(-1)]).find(v => v?.properties);
      const locked = locks.some(lock => lock.field === full || lock.field.startsWith(`${full}.`) || full.startsWith(`${lock.field}.`));
      const val = value[key];
      if (val && typeof val === 'object' && nested && !Array.isArray(val) && path.length < 8) {
        const rows = render(val, nested.properties, type, segment);
        if (!rows.length) return [];
        return [<details key={key}><summary title={type}>{label} <small>{rows.length}</small></summary>
          <div className="mi-stack mi-record">{rows}</div></details>];
      }
      const writable = choices.some(v => ['integer', 'number', 'string', 'boolean', 'array'].includes(v.type)
        && (!v['x-operations'] || v['x-operations'].includes('set')));
      return [<SnapshotField key={key} {...props} label={label} field={segment} unit={prop.unit} schema={scoped}
        reason={locked ? '属性已锁定' : writable ? '' : '快照只读'} value={val} />];
    });
  }
  const rows = render(base, fields, structs[group], []);
  return rows.length ? <details className="mi-section mi-fields"><summary>其他属性 · {rows.length}</summary>
    <div className="mi-stack">{rows}</div></details> : null;
}

function SnapshotField({ label, field, reason, value, unit, selection, schema, snapshot, draft, onDraft }: Props & {
  label: string; field: string[]; reason: string; value: any; unit?: string;
}) {
  const [show, setShow] = useState(false);
  const path = ['changes', ...objectPath(selection), ...field];
  const patch = at(draft, path);
  const changed = patch !== undefined;
  return <div className="mi-field">
    <div className="mi-row"><span className="mi-grow" title={field.join('.')}>{label}{unit && ` · ${unit}`}</span>
      {reason ? <small>{reason}</small> : <button type="button" className="mi-tool" title={`编辑${label}`} aria-expanded={show}
        onClick={() => setShow(!show)}><Pencil size={13} /></button>}
      {changed && <button type="button" className="mi-tool" title={`撤回${label}`} onClick={() => {
        onDraft(put(draft, path, undefined)); setShow(false);
      }}><RotateCcw size={13} /></button>}
    </div>
    <FieldTree value={value} />
    {changed && <small>草稿 · {JSON.stringify(patch)}</small>}
    {show && !reason && <SchemaForm schema={schema} path={path} snapshot={snapshot} value={changed ? patch : value}
      onChange={next => onDraft(put(draft, path, next))} />}
  </div>;
}
