import { useEffect, useState } from 'react';
import { ArrowRight, FolderOpen, Plus, Save, Trash2, UserMinus, UserPlus, UserRoundCog, X } from 'lucide-react';
import { api } from '../api';
import { castIds, castingDraft, prepareCasting, type CastingDraft, type CastRow } from '../casting';
import type { Casting, CastingCatalog, CastingEntry } from '../types';

const actions = { add: '添加', replace: '替换', remove: '移除' };

function Presets({ draft, catalog, onChange }: EditorProps) {
  const [presets, setPresets] = useState<Record<string, Casting>>({});
  const [selected, setSelected] = useState('');
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setBusy(true);
    setError('');
    api.castingPresets(signal).then(({ presets }) => {
      if (signal.aborted) return;
      setPresets(presets);
      setSelected((name) => Object.hasOwn(presets, name) ? name : '');
    }).catch((ex) => { if (!signal.aborted) setError(ex.message); })
      .finally(() => { if (!signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [retry]);

  async function update(remove: boolean) {
    setError('');
    try {
      const casting = remove ? undefined : prepareCasting(draft, catalog);
      const name = remove ? selected : window.prompt('选角预设名称', selected)?.trim();
      if (!name) return;
      const exists = Object.hasOwn(presets, name);
      if (exists && !window.confirm(`确定${remove ? '删除' : '覆盖'}选角预设「${name}」？`)) return;
      setBusy(true);
      const result = casting ? await api.saveCastingPreset(name, casting, exists || undefined)
        : await api.deleteCastingPreset(name);
      setPresets(result.presets);
      setSelected(remove ? '' : name);
    } catch (ex) {
      setError((ex as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <div className="toolbar-left">
    <select className="select" aria-label="选角预设" value={selected} disabled={busy}
      onChange={(e) => setSelected(e.target.value)}>
      <option value="">{busy ? '正在同步预设…' : '所有故事的预设'}</option>
      {Object.keys(presets).map((name) => <option key={name}>{name}</option>)}
    </select>
    <button type="button" className="btn btn-sm" disabled={!selected || busy} onClick={() => {
      setError('');
      onChange(castingDraft(presets[selected]), selected);
    }}><FolderOpen size={14} /> 加载</button>
    <button type="button" className="btn btn-sm" disabled={busy} onClick={() => update(false)}>
      <Save size={14} /> 保存为…
    </button>
    <button type="button" className="btn btn-sm btn-danger" title="删除预设" aria-label="删除预设"
      disabled={!selected || busy} onClick={() => update(true)}><Trash2 size={14} /></button>
    {error && <span role="alert">{error} <button type="button" className="btn btn-sm"
      onClick={() => setRetry(retry + 1)}>刷新预设</button></span>}
  </div>;
}

function missingOption(id: string | undefined, choices: object) {
  return id && !Object.hasOwn(choices, id) && <option value={id}>{id}（当前故事未列出）</option>;
}

function EntryFields({ row, catalog, onChange }: {
  row: CastRow; catalog: CastingCatalog; onChange: (entry: CastingEntry) => void;
}) {
  const { entry } = row;
  const { pool, card } = entry;
  const patch = (fields: Partial<CastingEntry>) => onChange({ ...entry, ...fields });
  const text = (key: 'name' | 'occupation' | 'relation' | 'supplement' | 'trigger', label: string) =>
    <label>{label}<input className="input" value={entry[key] ?? ''}
      onChange={(e) => patch({ [key]: e.target.value })} /></label>;

  return <>
    <div className="toolbar-left">
      <select className="select" aria-label={pool ? '加入随机池' : '人物卡'} value={card ?? ''}
        onChange={({ target }) => pool ? patch({ pool: [...pool, target.value] }) : patch({ card: target.value })}>
        <option value="" disabled>{pool ? '加入随机池…' : '选择人物卡'}</option>
        {missingOption(card, catalog.cards)}
        {Object.entries(catalog.cards).map(([id, info]) => <option key={id} value={id} disabled={pool?.includes(id)}>
          {[info.name, info.age_years == null ? null : `${info.age_years}岁`, info.occupation, id].filter(Boolean).join(' · ')}
        </option>)}
      </select>
      <label><input type="checkbox" checked={!!pool} onChange={({ target }) => patch(target.checked
        ? { pool: card ? [card] : [], card: undefined } : { pool: undefined, card: pool?.[0] })} /> 随机池</label>
    </div>
    {pool && pool.length > 0 && <div className="chip-list">
      {pool.map((id) => <span key={id} className="chip" title={id}>
        {catalog.cards[id]?.name ?? `${id}（未列出）`}
        <button type="button" aria-label={`移出 ${id}`} title="移出随机池"
          onClick={() => patch({ pool: pool.filter((item) => item !== id) })}><X size={12} /></button>
      </span>)}
    </div>}
    <details>
      <summary>身份、场景与关系{row.kind === 'add' && ' · 登场时机'}</summary>
      <div className="casting-fields">
        <label>适配方式<select className="select" aria-label="适配方式" value={entry.adaptation ?? ''}
          onChange={(e) => patch({ adaptation: e.target.value as CastingEntry['adaptation'] })}>
          <option value="">默认适配</option><option value="original">保留原设</option>
          <option value="role">适配角色</option><option value="custom">自定义</option>
        </select></label>
        {text('name', '姓名')}{text('occupation', '职业')}
        <label>所在场景<select className="select" aria-label="所在场景" value={entry.scene ?? ''} onChange={(e) => patch({ scene: e.target.value })}>
          <option value="">默认场景</option>
          {missingOption(entry.scene, catalog.scenes)}
          {Object.entries(catalog.scenes).map(([id, name]) => <option key={id} value={id}>{name} · {id}</option>)}
        </select></label>
        {row.id !== catalog.initial_control && text('relation', '与创角人物的关系')}{text('supplement', '补充设定')}
        {row.kind === 'add' && <>
          <label>登场时机<select className="select" aria-label="登场时机" value={entry.arrival ?? 'immediate'}
            onChange={(e) => patch({ arrival: e.target.value as CastingEntry['arrival'] })}>
            <option value="immediate">立即登场</option><option value="delayed">延迟登场</option>
            <option value="trigger">条件触发</option><option value="natural">自然登场</option>
          </select></label>
          {entry.arrival === 'delayed' && <label>延迟时间（分钟）<input className="input" type="number" step="1" min="1" max="525600"
            value={entry.after ?? ''} onChange={({ target }) => patch({ after: target.value ? target.valueAsNumber : undefined })} /></label>}
          {entry.arrival === 'trigger' && text('trigger', '触发条件')}
        </>}
      </div>
    </details>
  </>;
}

type EditorProps = { draft: CastingDraft; catalog: CastingCatalog; onChange: (draft: CastingDraft, preset?: string) => void };

export function CastingEditor({ draft, catalog, onChange }: EditorProps) {
  const { rows, links } = draft;
  const ids = castIds(Object.keys(catalog.slots), draft);
  const add = (kind: CastRow['kind']) => onChange({ ...draft, rows: [...rows, { kind, id: '', entry: {} }] });
  return <>
    <Presets draft={draft} catalog={catalog} onChange={onChange} />
    <details>
      <summary>资源包 · 额外选择 {draft.packages.length} 项</summary>
      <div className="casting-fields">
        {[...new Set([...Object.keys(catalog.packages ?? {}), ...draft.packages])].sort().map((id) => {
          const pkg = catalog.packages?.[id];
          const selected = draft.packages.includes(id);
          const deps = Object.keys(pkg?.requires ?? {});
          return <label key={id} title={pkg?.types.join('、')}>
            <span><input type="checkbox" checked={selected || !!pkg?.included} disabled={pkg?.included && !selected}
              onChange={() => onChange({ ...draft, packages: selected ? draft.packages.filter((name) => name !== id) : [...draft.packages, id] })} />
              {' '}{id} {pkg?.version}</span>
            <small className="muted">{!pkg ? '未安装' : pkg.included ? '故事自带' : deps.length ? `依赖：${deps.join('、')}` : '独立包'}</small>
          </label>;
        })}
      </div>
    </details>
    {rows.map((row, i) => {
      const change = (fields: Partial<CastRow>) => onChange({ ...draft,
        rows: rows.map((item) => item === row ? { ...row, ...fields } : item) });
      return <div key={i} className="casting-row">
        <div className="toolbar-left">
          <span className="badge badge-accent">{actions[row.kind]}</span>
          {row.kind === 'add' ? <input className="input" aria-label="实例 ID" placeholder="新角色实例 ID" value={row.id}
            onChange={(e) => change({ id: e.target.value })} />
            : <select className="select" aria-label={`${actions[row.kind]}角色`} value={row.id}
              onChange={(e) => change({ id: e.target.value })}>
              <option value="">选择角色</option>
              {missingOption(row.id, catalog.slots)}
              {Object.entries(catalog.slots).map(([id, slot]) => <option value={id} key={id}
                disabled={row.kind === 'remove' && slot.required}>
                {slot.name} · {id} · {slot.card}{id === catalog.initial_control ? '（创角位）' : slot.required && '（必需）'}
                {slot.min_age && ` · ≥${slot.min_age}岁`}{slot.max_age && ` · ≤${slot.max_age}岁`}
              </option>)}
            </select>}
          <button type="button" className="btn btn-sm" aria-label="撤销变更" title="撤销变更"
            onClick={() => onChange({ ...draft, rows: rows.filter((item) => item !== row) })}><X size={14} /></button>
        </div>
        {row.kind !== 'remove' && <EntryFields row={row} catalog={catalog} onChange={(entry) => change({ entry })} />}
      </div>;
    })}
    {links.map((link, i) => {
      const change = (key: keyof typeof link, value: string) => onChange({ ...draft,
        links: links.map((item) => item === link ? { ...link, [key]: value } : item) });
      const side = (key: 'from' | 'to') => <select className="select" aria-label={key === 'from' ? '关系主体' : '关系对象'}
        value={link[key]} onChange={(e) => change(key, e.target.value)}>
        <option value="">选择角色</option>
        {link[key] && !ids.includes(link[key]) && <option value={link[key]}>{link[key]}（已缺席）</option>}
        {ids.map((id) => <option key={id} value={id}>{id}</option>)}
      </select>;
      return <div key={i} className="toolbar-left">
        {side('from')}<ArrowRight size={14} />{side('to')}
        <input className="input" placeholder="关系" aria-label="人物关系" value={link.text} onChange={(e) => change('text', e.target.value)} />
        <button type="button" className="btn btn-sm" aria-label="删除关系" title="删除关系"
          onClick={() => onChange({ ...draft, links: links.filter((item) => item !== link) })}><X size={14} /></button>
      </div>;
    })}
    <div className="toolbar-left">
      <button type="button" className="btn btn-sm" onClick={() => add('add')}><UserPlus size={14} /> 添加</button>
      <button type="button" className="btn btn-sm" onClick={() => add('replace')}><UserRoundCog size={14} /> 替换</button>
      <button type="button" className="btn btn-sm" onClick={() => add('remove')}><UserMinus size={14} /> 移除</button>
      <button type="button" className="btn btn-sm" onClick={() => onChange({ ...draft,
        links: [...links, { from: '', to: '', text: '' }] })}><Plus size={14} /> 人物关系</button>
    </div>
  </>;
}
