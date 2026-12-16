import { useState } from 'react';
import { CheckCheck, RotateCcw, Save } from 'lucide-react';
import { api } from '../api';
import { useSession } from './Session';
import { fieldGroups, newResource, prepareResource, visibleResources } from '../resourceForms';
import type { PackageEdit, Resource, ResourceDraft, ResourceField, ResourceLibrary, ResourceSchema, ValidationStatus } from '../types';
import { Modal, StringListEditor, TagChipInput, ValidationBanner } from './FormPrimitives';
import { CopyId, PackageIdentity } from './ResourceIdentity';

function FieldInput({ field, label, value, resources, change }: {
  field: ResourceField; label: string; value: unknown; resources: Resource[]; change: (value: unknown) => void;
}) {
  const choices = field.options ?? (field.type === 'boolean' ? [true, false] : undefined);
  if (choices) {
    const selected = choices.findIndex((option) => JSON.stringify(option) === JSON.stringify(value));
    return <select className="select" aria-label={label} value={selected}
      onChange={(e) => change(choices[Number(e.target.value)])}>
      <option value={-1}>未设置</option>
      {choices.map((option, index) => <option key={index} value={index}>
        {typeof option === 'boolean' ? (option ? '是' : '否') : typeof option === 'string' ? option : JSON.stringify(option)}
      </option>)}
    </select>;
  }
  const text = String(value ?? '');
  switch (field.type) {
    case 'integer':
      return <input className="input" type="number" aria-label={label} min={field.min} max={field.max} step={1}
        value={text} onChange={(e) => change(e.target.value === '' ? undefined : e.target.valueAsNumber)} />;
    case 'ref':
      return <select className="select" aria-label={label} value={text} onChange={(e) => change(e.target.value || undefined)}>
        <option value="">未设置</option>
        {resources.filter((item) => !field.target || item.type === field.target).map((item) => (
          <option key={item.id} value={item.id}>{item.id} {item.metadata?.name}</option>
        ))}
      </select>;
    case 'texts':
      return <StringListEditor label={label} values={Array.isArray(value) ? value : []} onChange={change} multiline />;
    case 'refs':
    case 'object':
    case 'objects':
      return <textarea className="textarea mono" aria-label={label} spellCheck={false} rows={6}
        placeholder={field.type === 'objects' ? '[]' : '{}'}
        value={typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? ''}
        onChange={(e) => change(e.target.value)} />;
    default:
      return <textarea className="textarea" aria-label={label} value={text} onChange={(e) => change(e.target.value)} />;
  }
}

function ResourceForm({ draft, schema, resources, change }: {
  draft: ResourceDraft; schema: ResourceSchema; resources: Resource[]; change: (next: ResourceDraft) => void;
}) {
  const meta = draft.metadata ?? {};
  function update(key: string, value: unknown) {
    const data = { ...draft.data, [key]: value };
    if (value === undefined) delete data[key];
    change({ ...draft, data });
  }
  return <>
    <div className="grid-2">
      <div className="field"><label htmlFor="resource-name">名称</label>
        <input id="resource-name" className="input" value={meta.name ?? ''}
          onChange={(e) => change({ ...draft, metadata: { ...meta, name: e.target.value || undefined } })} />
      </div>
      <div className="field"><label htmlFor="resource-parent">继承自</label>
        <select id="resource-parent" className="select" value={draft.extends ?? ''}
          onChange={(e) => change({ ...draft, extends: e.target.value || undefined })}>
          <option value="">无</option>
          {resources.filter((item) => item.type === draft.type && item.id !== draft.id)
            .map((item) => <option key={item.id}>{item.id}</option>)}
        </select>
      </div>
      <div className="field"><label htmlFor="resource-description">描述</label>
        <textarea id="resource-description" className="textarea" value={meta.description ?? ''}
          onChange={(e) => change({ ...draft, metadata: { ...meta, description: e.target.value || undefined } })} />
      </div>
      <TagChipInput label="标签" values={meta.tags ?? []}
        onChange={(tags) => change({ ...draft, metadata: { ...meta, tags } })} />
    </div>
    {fieldGroups(schema).map((group, index) => <section key={index}>
      <h3 className="card-title">{group.title}</h3>
      <div className="grid-2">
        {group.fields.map((key) => {
          const field = schema.fields[key];
          const label = `${field.label ?? key}${field.required ? ' *' : ''}`;
          const value = Object.hasOwn(draft.data, key) ? draft.data[key] : undefined;
          return <div className="field" key={key}>
            <div className="list-item-row">
              <small>{field.type === 'texts' && !field.options ? key : label} · <span className="muted mono">
                {field.type}{field.target && ` → ${field.target}`}
                {(field.min != null || field.max != null) && ` [${field.min ?? '−∞'}, ${field.max ?? '∞'}]`}
              </span></small>
              <button className="btn btn-sm" title="移除本地值" aria-label={`移除 ${key}`} disabled={value === undefined}
                onClick={() => update(key, undefined)}><RotateCcw size={12} /></button>
            </div>
            <FieldInput field={field} label={label} value={value} resources={resources} change={(v) => update(key, v)} />
            {value === undefined && field.default !== undefined && <small className="muted">默认：{JSON.stringify(field.default)}</small>}
          </div>;
        })}
      </div>
    </section>)}
  </>;
}

export type EditorTarget = { pkg: string; mode: 'source'; created?: boolean }
  | { pkg: string; mode: 'edit' | 'create'; initial: ResourceDraft };

export function ResourceEditor({ library: latest, schemas: latestSchemas, target, onClose, onSaved }: {
  library: ResourceLibrary; schemas: Record<string, ResourceSchema>; target: EditorTarget;
  onClose: () => void; onSaved: (next: ResourceLibrary, id?: string) => void;
}) {
  const { pkg, mode } = target;
  const { config, me } = useSession();
  const [{ library, schemas }] = useState({ library: latest, schemas: latestSchemas });
  const stale = latest.revision !== library.revision;
  const source = library.manifests[pkg];
  const player = source.origin === 'player';
  const readOnly = !player && !(me.role === 'admin' && config.features.includes('public_edit'));
  const path = `${player ? 'player_content' : 'content'}/${pkg}/package.yaml`;
  const [raw, setRaw] = useState(source.raw);
  const [draft, setDraft] = useState(target.mode === 'source' ? null : target.initial);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<ValidationStatus | null>(null);
  function changed() {
    setDirty(true);
    setStatus(null);
  }
  function close() {
    if (!busy && (!dirty || window.confirm('放弃未保存的修改？'))) onClose();
  }
  async function submit(save: boolean) {
    setBusy(true);
    try {
      const revision = player ? library.revision : library.public_revision ?? library.revision;
      const edit: PackageEdit = draft
        ? { revision, resource: prepareResource(draft, schemas[draft.type]), create: mode === 'create' }
        : { revision, raw };
      if (save) onSaved(await api.savePackage(pkg, edit), draft?.id);
      else setStatus(await api.validatePackage(pkg, edit));
    } catch (error) {
      setStatus({ valid: false, errors: [(error as Error).message] });
    } finally {
      setBusy(false);
    }
  }
  const title = mode === 'source' ? (target.created ? '已创建玩家包 · 源清单' : '源清单')
    : mode === 'create' ? '新建资源' : '编辑资源';
  return <Modal large title={`${title} · ${path}`} onClose={close}>
    <PackageIdentity id={pkg} manifest={source} />
    {stale && <div className="alert alert-error" role="alert">资源库已变化。草稿已保留，请核对后重新打开。</div>}
    {readOnly && <small className="muted">公共包只读</small>}
    <fieldset className="resource-editor" disabled={busy}>
      {draft ? <>
        {draft.resource_id ? <CopyId label="资源 UUID" value={draft.resource_id} />
          : <small className="muted">资源 UUID 将在保存时自动分配</small>}
        <div className="grid-2">
          <div className="field"><label htmlFor="resource-id">资源运行时 ID</label>
            <input className="input mono" id="resource-id" value={draft.id} disabled={mode === 'edit'}
              onChange={(e) => { changed(); setDraft({ ...draft, id: e.target.value }); }} />
          </div>
          <div className="field"><label htmlFor="resource-type">类型</label>
            <select className="select" id="resource-type" value={draft.type} disabled={mode === 'edit'}
              onChange={(e) => {
                if (dirty && !window.confirm('切换类型将重置字段，继续？')) return;
                const type = e.target.value;
                changed();
                setDraft({ ...draft, type, data: newResource(pkg, type, schemas[type]).data, extends: undefined });
              }}>
              {Object.keys(schemas).map((type) => <option key={type}>{type}</option>)}
            </select>
          </div>
          <div className="field"><label htmlFor="resource-version">资源版本</label>
            <input className="input mono" id="resource-version" value={draft.resource_version} placeholder="1.0.0"
              onChange={(e) => { changed(); setDraft({ ...draft, resource_version: e.target.value }); }} />
          </div>
          <div className="field"><label htmlFor="resource-coexistence">共存策略</label>
            <select className="select" id="resource-coexistence" value={draft.coexistence ?? ''}
              onChange={(e) => {
                changed();
                setDraft({ ...draft, coexistence: (e.target.value || undefined) as ResourceDraft['coexistence'] });
              }}>
              <option value="">默认</option>
              <option value="parallel">并存 · parallel</option>
              <option value="singleton">单例 · singleton</option>
            </select>
          </div>
        </div>
        <ResourceForm key={draft.type} draft={draft} schema={schemas[draft.type]} resources={visibleResources(library, pkg)}
          change={(next) => { changed(); setDraft(next); }} />
        <small className="muted">表单保存会重新排版整份 YAML，不保留注释。</small>
      </> : <>
        <div className="toolbar-left">
          <span className="muted">YAML / JSON</span>
          <button className="btn btn-sm" disabled={readOnly || !source.data || dirty} onClick={() => {
            changed(); setRaw(JSON.stringify(source.data, null, 2) + '\n');
          }}>转为 JSON</button>
          <button className="btn btn-sm" disabled={!dirty} onClick={() => {
            setRaw(source.raw); setDirty(false); setStatus(null);
          }}><RotateCcw size={13} /> 恢复原文</button>
        </div>
        <textarea className="code-editor" aria-label="源清单" readOnly={readOnly} spellCheck={false} value={raw}
          onChange={(e) => { changed(); setRaw(e.target.value); }} />
      </>}
    </fieldset>
    {!stale && <ValidationBanner status={status} okText="资源目录和行为校验通过" />}
    <div className="toolbar-right">
      <button className="btn" disabled={busy} onClick={close}>取消</button>
      <button className="btn" disabled={busy || readOnly || stale} onClick={() => submit(false)}><CheckCheck size={14} /> 校验</button>
      <button className="btn btn-primary" disabled={busy || readOnly || stale || !dirty} onClick={() => submit(true)}><Save size={14} /> 保存</button>
    </div>
  </Modal>;
}
