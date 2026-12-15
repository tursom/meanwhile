import { useEffect, useRef, useState } from 'react';
import { Activity, ArrowRight, Pencil, Plus, Save, Trash2 } from 'lucide-react';
import { api } from '../api';
import type { WorkshopProfiles, WorkshopSite, WorkshopSource } from '../types';
import { Modal } from './FormPrimitives';

type Binding = WorkshopSite & { profile: string };
type Draft = { name: string; url: string; original?: WorkshopSource; remove?: boolean };

function SourceRow({ source, bindings, onEdit, onUse }: {
  source: WorkshopSource;
  bindings: Binding[];
  onEdit: (draft: Draft) => void;
  onUse: (name: string) => void;
}) {
  const { name, url, managed } = source;
  const [site, setSite] = useState<WorkshopSite>();
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);

  async function check() {
    const controller = new AbortController();
    request.current = controller;
    setChecking(true);
    setSite(undefined);
    setError('');
    try {
      const result = await api.checkSource(name, controller.signal);
      if (result.url !== url) throw new Error('地址已变化，请刷新上游列表');
      setSite(result);
    } catch (ex) {
      if (!controller.signal.aborted) setError((ex as Error).message);
    } finally {
      if (!controller.signal.aborted) setChecking(false);
    }
  }

  return <section className="source-row" aria-label={name}>
    <div className="field">
      <div className="toolbar-left">
        <strong className="mono">{name}</strong>
        <span className="badge badge-muted">{managed ? '本机' : '环境变量 · 只读'}</span>
        <small className="muted">{source.authenticated ? '已配置令牌' : '匿名'}</small>
      </div>
      <span className="mono">{url}</span>
      <div aria-live="polite" className="toolbar-left">
        {error ? <small role="alert" className="casting-warning">连接失败 · {error}</small> : site ? <>
          <span className="badge badge-ok">连接成功</span><small>站点 ID · {site.site_id}</small>
        </> : <small className="muted">{checking ? '连接中…' : '尚未测试'}</small>}
        <small className="muted">关联组合 · {bindings.length}</small>
      </div>
      {bindings.map((b) => <small key={b.profile}>{b.profile}
        {b.url !== url ? <span className="casting-warning"> · 锁定地址不同：{b.url}</span> :
          site && site.site_id !== b.site_id && <span className="casting-warning"> · 站点身份不符，锁定 ID：{b.site_id}</span>}
      </small>)}
    </div>
    <div className="toolbar-right">
      <button type="button" className="btn btn-sm" disabled={checking} onClick={check}><Activity size={14} />测试连接</button>
      <button type="button" className="btn btn-sm" onClick={() => onUse(name)}><ArrowRight size={14} />用此源新建</button>
      {managed && <>
        <button type="button" className="btn btn-sm" title="编辑地址" aria-label="编辑地址" onClick={() => onEdit({ name, url, original: source })}><Pencil size={14} /></button>
        <button type="button" className="btn btn-sm btn-danger" title="移除上游" aria-label="移除上游" onClick={() => onEdit({ name, url, original: source, remove: true })}><Trash2 size={14} /></button>
      </>}
    </div>
  </section>;
}

export function WorkshopSources({ profiles, onChange, onDialog, onUse, onNotify }: {
  profiles: WorkshopProfiles;
  onChange: (result: WorkshopProfiles) => void;
  onDialog: (open: boolean) => void;
  onUse: (name: string) => void;
  onNotify: (message: string) => void;
}) {
  const [draft, setDraft] = useState<Draft>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const { sources, items } = profiles;
  const bindings = new Map<string, Binding[]>();
  for (const item of items) {
    for (const [alias, site] of Object.entries(item.registries ?? {})) {
      if (!bindings.has(alias)) bindings.set(alias, []);
      bindings.get(alias)!.push({ profile: item.profile_id, ...site });
    }
  }
  const missing = [...bindings].filter(([alias]) => !sources.some((s) => s.name === alias));
  const name = draft?.name.trim() ?? '';
  const url = draft?.url.trim().replace(/\/+$/, '') ?? '';
  const affected = bindings.get(name) ?? [];
  const invalid = name && !/^[a-z][a-z0-9_]{0,63}$/.test(name) ? '以小写字母开头，仅限小写字母、数字和下划线，最长 64 字符' :
    !draft?.original && sources.some((s) => s.name === name) ? '这个别名已存在' : '';

  function edit(next?: Draft) {
    setError('');
    setDraft(next);
    onDialog(!!next);
  }

  async function submit() {
    if (!draft || saving || invalid || !name || !url) return;
    setSaving(true);
    setError('');
    try {
      const result = draft.remove ? await api.removeSource(name, url) : await api.saveSource(name, url, draft.original?.url);
      onChange(result);
      edit();
      onNotify(`已${draft.remove ? '移除' : '保存'}上游「${name}」`);
    } catch (ex) {
      setError((ex as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return <div className="page-container workshop-sources">
    <div className="toolbar">
      <strong>上游管理 · {sources.length}</strong>
      <button className="btn btn-primary" type="button" disabled={!!draft} onClick={() => edit({ name: '', url: '' })}><Plus size={14} />添加上游</button>
    </div>
    {!sources.length && <span className="muted">本机尚未配置工坊源</span>}
    {missing.map(([alias, refs]) => <section className="source-row" key={alias}>
      <div className="field"><strong className="casting-warning">缺少上游 · {alias}</strong>
        {refs.map((b) => <small key={b.profile}>{b.profile} · {b.url}</small>)}
      </div>
      <button className="btn btn-sm" type="button" disabled={!!draft} onClick={() => edit({ name: alias,
        url: refs.every((b) => b.url === refs[0].url) ? refs[0].url : '' })}><Plus size={14} />补回上游</button>
    </section>)}
    {sources.map((source) => <SourceRow key={`${source.name}:${source.url}`} source={source}
      bindings={bindings.get(source.name) ?? []} onEdit={edit} onUse={onUse} />)}
    {draft && <Modal title={draft.remove ? '移除上游' : draft.original ? '编辑上游' : '添加上游'} onClose={() => { if (!saving) edit(); }}>
      <form className="workshop-stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        {draft.remove ? <div className="field"><strong>{name}</strong><span className="mono">{url}</span>
          <small>仅移除本机配置，保留已安装组合、缓存和存档。</small></div> : <>
          <div className="field">
            <label htmlFor="source-name">上游别名</label>
            <input id="source-name" required autoFocus={!draft.original} disabled={saving || !!draft.original} className="input mono"
              placeholder="community" value={draft.name} onChange={(e) => edit({ ...draft, name: e.target.value })} />
            {invalid && <small className="casting-warning" role="alert">{invalid}</small>}
          </div>
          <div className="field">
            <label htmlFor="source-url">站点基址</label>
            <input id="source-url" type="url" required maxLength={2048} autoFocus={!!draft.original} disabled={saving} className="input mono"
              placeholder="https://packages.example.org" value={draft.url} onChange={(e) => edit({ ...draft, url: e.target.value })} />
            <small className="muted">匿名访问 · 不含 /v1 或凭据，仅回环地址允许 HTTP</small>
          </div>
        </>}
        {affected.length > 0 && (draft.remove || affected.some((b) => b.url !== url)) && <div className="alert alert-error">
          组合「{affected.map((b) => b.profile).join('」「')}」的锁定地址不会更改，可能无法在线更新。
        </div>}
        {error && <div className="alert alert-error" role="alert">{error}</div>}
        <div className="toolbar-right">
          <button className="btn" type="button" disabled={saving} onClick={() => edit()}>取消</button>
          <button className={`btn ${draft.remove ? 'btn-danger' : 'btn-primary'}`} type="submit"
            disabled={saving || !!invalid || !name || !url || (!draft.remove && url === draft.original?.url)}>
            {draft.remove ? <Trash2 size={14} /> : <Save size={14} />}{saving ? '提交中…' : draft.remove ? '确认移除' : '保存上游'}
          </button>
        </div>
      </form>
    </Modal>}
  </div>;
}
