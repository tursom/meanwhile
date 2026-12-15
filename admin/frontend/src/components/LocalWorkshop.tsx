import { useEffect, useRef, useState } from 'react';
import { Check, CopyPlus, Download, Eye, Plus, RefreshCw, RotateCcw, Trash2, X } from 'lucide-react';
import { api, request } from '../api';
import type { WorkshopProfile, WorkshopProfiles } from '../types';
import { parseRoot } from '../workshop';
import { LocalPreview, type Choices, type LocalPlan } from './LocalPreview';
import './local-workshop.css';

type SharedLock = { format: 'meanwhile.lock/2'; source: string; roots: string[] };
type Draft = Choices & {
  profile_id: string; base_lock?: string; workspace: string[]; manifests: string[];
  remote_roots?: string[]; shared_locks?: SharedLock[];
};
type Manifest = { name?: string; raw: string };
const initial: Choices = { decisions: {}, exclude: [] };

function downloadDraft(draft: Draft) {
  const file = new Blob([JSON.stringify(draft, null, 2)], { type: 'application/json' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(file);
  link.download = `${draft.profile_id || 'local'}.draft.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

const strings = (value: unknown) => Array.isArray(value) && value.every((s) => typeof s === 'string');

function sharedLock(data: Partial<SharedLock> | null): data is SharedLock {
  return data?.format === 'meanwhile.lock/2' && typeof data.source === 'string' && strings(data.roots);
}

function parseDraft(raw: string): Draft {
  const data = JSON.parse(raw);
  if (typeof data?.profile_id !== 'string' || (data.base_lock !== undefined && typeof data.base_lock !== 'string')
    || !strings(data.manifests) || !strings(data.workspace) || !strings(data.exclude)
    || (data.remote_roots !== undefined && !strings(data.remote_roots))
    || (data.shared_locks !== undefined && !(Array.isArray(data.shared_locks) && data.shared_locks.every(sharedLock)))
    || !data.decisions || typeof data.decisions !== 'object' || Array.isArray(data.decisions)
    || !strings(Object.values(data.decisions))) throw new Error('无效的离线方案');
  return data;
}

function WorkspacePackages({ selected, onChange }: { selected: string[]; onChange: (next: string[]) => void }) {
  const [packages, setPackages] = useState<Record<string, string>>();
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    api.listResources(controller.signal).then(({ packages }) => {
      if (!controller.signal.aborted) setPackages(Object.fromEntries(Object.entries(packages).map(([id, pkg]) => [id, pkg.version])));
    }).catch((ex) => { if (!controller.signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, []);

  const ids = new Set([...Object.keys(packages ?? {}), ...selected]);
  return <div className="field">
    <strong>本机运行时包 · 已选 {selected.length}</strong>
    <small className="muted">自动包含依赖</small>
    {error && <small role="alert" className="casting-warning">本机包列表不可用：{error}</small>}
    {!error && !ids.size && <small className="muted">{packages ? '没有本机包' : '正在加载…'}</small>}
    <div className="local-packages">
      {[...ids].map((id) => <label key={id} className="local-option">
        <input type="checkbox" checked={selected.includes(id)} onChange={(e) => onChange(e.target.checked
          ? [...selected, id] : selected.filter((name) => name !== id))} />
        <span className="mono">{id} <small className="muted">{packages && (Object.hasOwn(packages, id) ? packages[id] : '本机未找到')}</small></span>
      </label>)}
    </div>
  </div>;
}

export function LocalWorkshop({ items, profile, sources, onTarget, onBusy, onDirty, onApplied }: {
  items: WorkshopProfile[];
  sources?: WorkshopProfiles['sources'];
  profile?: WorkshopProfile;
  onTarget: (id: string) => void;
  onBusy: (busy: boolean) => void;
  onDirty: (dirty: boolean) => void;
  onApplied: (id: string) => void;
}) {
  const [name, setName] = useState('');
  const [workspace, setWorkspace] = useState<string[]>([]);
  const [files, setFiles] = useState<Manifest[]>([{ raw: '' }]);
  const [loadedSites, setSites] = useState<WorkshopProfiles['sources']>();
  const sites = sources ?? loadedSites;
  const [alias, setAlias] = useState('');
  const [coordinates, setCoordinates] = useState('');
  const [documents, setDocuments] = useState<SharedLock[]>([]);
  const [prefetch, setPrefetch] = useState<string>();
  const [history, setHistory] = useState<Choices[]>([initial]);
  const [plan, setPlan] = useState<LocalPlan>();
  const [busy, setBusy] = useState<'reading' | 'preview' | 'apply'>();
  const [error, setError] = useState('');
  const active = useRef<AbortController>();
  const targets = items.filter((p) => p.source === '@local');
  const id = profile?.profile_id ?? name.trim();
  const duplicate = !profile && items.some((p) => p.profile_id === id);
  const choices = history[history.length - 1];
  const manifests = files.filter((file) => file.name || file.raw.trim()).map((file) => file.raw);
  const source = alias || sites?.[0]?.name || '';
  const roots = coordinates.split('\n').map((line) => line.trim()).filter(Boolean)
    .map((line) => line.includes(':') ? line : `${source}:${line}`);
  const invalid = roots.some((root) => !sites?.some((s) => s.name === parseRoot(root, source)?.source));
  const remote = !!(roots.length || documents.length);
  const dirty = !!(name || remote || manifests.length || workspace.length || history.length > 1 || choices !== initial);
  const valid = !!id && !invalid && !duplicate && !!(profile || workspace.length || manifests.length || remote);
  const readyPlanId = valid && plan?.ready && !plan.errors.length && plan.profile_id === id ? plan.plan_id : null;

  useEffect(() => {
    if (sources) return;
    const controller = new AbortController();
    api.workshopProfiles(controller.signal).then((result) => {
      if (!controller.signal.aborted) setSites(result.sources);
    }).catch((ex) => { if (!controller.signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [sources]);
  useEffect(() => { onDirty(dirty); }, [dirty, onDirty]);
  useEffect(() => { onBusy(!!busy); }, [busy, onBusy]);
  useEffect(() => () => {
    active.current?.abort();
    onBusy(false);
    onDirty(false);
  }, [onBusy, onDirty]);

  function draft(selection: Choices): Draft {
    return { profile_id: id, ...(profile && { base_lock: profile.lock_id }), manifests, workspace, ...selection,
      ...(roots.length && { remote_roots: roots }), ...(documents.length && { shared_locks: documents }) };
  }

  // Decisions and excluded roots have content-based keys. Recheck them when adding dependencies.
  function invalidate() {
    setError('');
    setPlan(undefined);
  }

  function remoteChanged() {
    invalidate();
    setPrefetch(undefined);
  }

  function changeTarget(target: string) {
    invalidate();
    setHistory([initial]);
    setName('');
    onTarget(target);
  }

  function cancel() {
    active.current?.abort();
    setBusy(undefined);
    remoteChanged();
    setCoordinates('');
    setAlias('');
    setDocuments([]);
    setHistory([initial]);
    setFiles([{ raw: '' }]);
    setWorkspace([]);
    setName('');
  }

  async function readFiles(list: File[], kind: 'draft' | 'lock' | 'manifest' = 'manifest') {
    if (!list.length) return;
    setBusy('reading');
    invalidate();
    try {
      if (kind === 'lock') {
        const added = await Promise.all(list.map(async (file) => {
          const doc = JSON.parse(await file.text());
          if (!sharedLock(doc)) throw new Error(`${file.name} 不是 meanwhile.lock/2 分享锁`);
          return doc;
        }));
        remoteChanged();
        setDocuments([...documents, ...added]);
      } else if (kind === 'draft') {
        const saved = parseDraft(await list[0].text());
        const base = targets.find((p) => p.profile_id === saved.profile_id);
        if (saved.base_lock !== undefined && (!base || base.lock_id !== saved.base_lock)) {
          throw new Error('方案的原组合不存在或锁已变化，请刷新并核对组合。');
        }
        if (dirty && !window.confirm('载入方案将替换当前未提交的输入，继续吗？')) return;
        changeTarget(saved.base_lock !== undefined ? saved.profile_id : '');
        if (saved.base_lock === undefined) setName(saved.profile_id);
        setWorkspace(saved.workspace);
        setPrefetch(undefined);
        setCoordinates(saved.remote_roots?.join('\n') ?? '');
        setDocuments(saved.shared_locks ?? []);
        setFiles(saved.manifests.length ? saved.manifests.map((raw) => ({ raw })) : [{ raw: '' }]);
        setHistory([{ decisions: saved.decisions, exclude: saved.exclude }]);
      } else {
        const added = await Promise.all(list.map(async (file) => {
          const bytes = await file.arrayBuffer();
          // The backend hashes the original UTF-8, including any BOM and CRLF.
          const raw = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
          return { name: file.name, raw };
        }));
        setFiles([...files.filter((file) => file.name || file.raw), ...added]);
      }
    } catch (ex) {
      setError(ex instanceof SyntaxError ? `${kind === 'lock' ? '分享锁' : '离线方案'}不是有效的 JSON` : (ex as Error).message);
    } finally {
      setBusy(undefined);
    }
  }

  async function preview(next = history, refresh = false) {
    if (busy || !valid) return;
    const controller = new AbortController();
    active.current = controller;
    setHistory(next);
    if (refresh) setPrefetch(undefined);
    setError('');
    setBusy('preview');
    try {
      const result = await request<LocalPlan>('/workshop/local/preview', {
        method: 'POST', signal: controller.signal,
        body: JSON.stringify({ ...draft(next[next.length - 1]), prefetch_id: refresh ? undefined : prefetch }),
      });
      if (result.profile_id !== id) throw new Error('预览返回的组合与目标不符');
      if (!controller.signal.aborted) {
        setPrefetch(result.prefetch_id ?? undefined);
        setPlan(result);
      }
    } catch (ex) {
      if (!controller.signal.aborted) {
        setPlan(undefined);
        setError((ex as Error).message);
      }
    } finally {
      if (!controller.signal.aborted) setBusy(undefined);
    }
  }

  async function apply() {
    if (busy || !readyPlanId) return;
    setBusy('apply');
    try {
      await api.applyWorkshopPlan(readyPlanId);
      onApplied(id);
    } catch (ex) {
      setPlan(undefined);
      setPrefetch(undefined);
      setError(`${(ex as Error).message}。请核对组合状态，重新预览后再操作。`);
    } finally {
      setBusy(undefined);
    }
  }

  return <section className="workshop-stack local-workshop">
    <fieldset className="workshop-stack" disabled={!!busy}>
      <div className="grid-2">
        <div className="field">
          <label htmlFor="local-target">目标组合</label>
          <select className="select" id="local-target" value={profile?.profile_id ?? ''} onChange={(e) => changeTarget(e.target.value)}>
            <option value="">新建离线组合</option>
            {targets.map((p) => <option key={p.profile_id} value={p.profile_id}>合并更新 · {p.profile_id}</option>)}
          </select>
        </div>
        {profile ? <div className="field">
          <div><button type="button" className="btn" onClick={() => changeTarget('')}><CopyPlus size={14} />另存为新组合</button></div>
          <small className="muted">另存只带入本次输入，不继承原锁及其根包。</small>
        </div> : <div className="field">
          <label htmlFor="local-name">离线组合 ID</label>
          <input id="local-name" className="input" value={name} autoComplete="off"
            onChange={(e) => { invalidate(); setName(e.target.value); }} />
          {duplicate && <small role="alert" className="casting-warning">组合 ID 已存在，请更换或选择合并更新。</small>}
        </div>}
      </div>
      {profile && <div className="chip-list"><span className="muted">当前根包</span>
        {profile.roots.map((root) => <span className="chip mono" key={root}>{root}</span>)}
      </div>}
      {(!!sites?.length || remote) && <div className="grid-2 workshop-columns local-remote">
        <div className="field">
          <label htmlFor="local-source">默认工坊源</label>
          <select className="select" id="local-source" value={source} onChange={(e) => { remoteChanged(); setAlias(e.target.value); }}>
            {sites?.map((s) => <option value={s.name} key={s.name}>{s.name} · {s.url}</option>)}
          </select>
          <label htmlFor="local-coordinates">远程根包 · 每行一个 [源别名:]作者/包名@版本</label>
          <textarea id="local-coordinates" className="textarea mono" rows={3} spellCheck={false} value={coordinates}
            placeholder={`alice/magic@1.0.0\n${sites?.[1]?.name ?? source}:alice/magic@2.0.0`}
            onChange={(e) => { remoteChanged(); setCoordinates(e.target.value); }} />
          {invalid && <small role="alert" className="casting-warning">坐标格式错误或工坊源未配置</small>}
        </div>
        <div className="field">
          <label htmlFor="local-locks">分享锁 JSON（可多选）</label>
          <input type="file" multiple className="input" id="local-locks" accept=".json,application/json" onChange={(e) => {
            readFiles(Array.from(e.target.files ?? []), 'lock');
            e.target.value = '';
          }} />
          {documents.map((doc, i) => <div className="list-item-row" key={i}>
            <span className="mono">{doc.source} · {doc.roots.join('、')}</span>
            <button type="button" className="btn btn-sm" title="移除分享锁" aria-label={`移除分享锁 ${i + 1}`} onClick={() => {
              remoteChanged(); setDocuments(documents.filter((_, j) => j !== i));
            }}><Trash2 size={13} /></button>
          </div>)}
          <small className="muted">{prefetch ? '已预取 · 试选沿用本次原文，提交前联网复核。' : '预览时从本机配置的站点获取原文及精确依赖。'}</small>
          {prefetch && <div><button type="button" className="btn btn-sm" disabled={!valid} onClick={() => preview(history, true)}>
            <RefreshCw size={13} />重新预取
          </button></div>}
        </div>
      </div>}
      <div className="grid-2 workshop-columns">
        <div className="workshop-stack">
          <div className="field">
            <label htmlFor="local-files">整包 YAML 文件（可多选）</label>
            <input type="file" multiple className="input" id="local-files" accept=".yaml,.yml" onChange={(e) => {
              readFiles(Array.from(e.target.files ?? []));
              e.target.value = '';
            }} />
          </div>
          {files.map((file, i) => <div key={i} className="field">
            <div className="list-item-row">
              <label htmlFor={`local-yaml-${i}`}>{file.name || `粘贴整包 YAML ${i + 1}`}</label>
              <button type="button" className="btn btn-sm" title="移除整包" aria-label={`移除整包 ${i + 1}`} onClick={() => {
                invalidate(); setFiles(files.filter((_, j) => j !== i));
              }}><Trash2 size={13} /></button>
            </div>
            <textarea className="textarea mono" rows={file.name ? 3 : 5} spellCheck={false} autoComplete="off"
              id={`local-yaml-${i}`} value={file.raw} placeholder="每框一个完整的 package.yaml" onChange={(e) => {
                invalidate(); setFiles(files.map((item, j) => i === j ? { ...item, raw: e.target.value } : item));
              }} />
          </div>)}
          <div><button type="button" className="btn btn-sm" onClick={() => setFiles([...files, { raw: '' }])}>
            <Plus size={13} />添加粘贴框
          </button></div>
        </div>
        <WorkspacePackages selected={workspace} onChange={(next) => { invalidate(); setWorkspace(next); }} />
      </div>
      <div className="toolbar">
        <div className="toolbar-left">
          <button type="button" className="btn btn-primary" disabled={!valid} onClick={() => preview()}>
            <Eye size={14} />{remote && !prefetch ? '预取并预览' : plan || error || history.length > 1 ? '重新预览' : '预览离线组合'}
          </button>
          <button type="button" className="btn" disabled={history.length < 2 || !valid} onClick={() => preview(history.slice(0, -1))}>
            <RotateCcw size={14} />撤销试选
          </button>
        </div>
        <small className="muted">预览会把整包原文发送到当前管理台服务，不发布到资源站。</small>
      </div>
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {plan && <LocalPreview plan={plan} choices={choices} pending={busy === 'preview'} onChoose={(next) => preview([...history, next])} />}
      {plan && <div className="toolbar-right">
        <small className="muted">仅更改组合「{id}」，已有存档不受影响。</small>
        <button type="button" className="btn btn-primary" disabled={!readyPlanId} onClick={apply}>
          <Check size={14} />{profile ? '确认合并更新' : '确认安装'}
        </button>
      </div>}
    </fieldset>
    <div className="toolbar-left">
      <button type="button" className="btn" disabled={busy === 'apply' || busy === 'reading'} onClick={cancel}><X size={14} />取消</button>
      {busy && <span role="status" className="muted">{busy === 'apply' ? '提交中…' : busy === 'reading' ? '读取中…' : '正在重新计算…'}</span>}
    </div>
    <div className="field local-draft">
      <small className="casting-warning">隐私提示：方案文件含明文整包、包名和选择，可能包含私人设定。请妥善保管，不自动存入浏览器。</small>
      <div className="toolbar-left">
        <button type="button" className="btn" disabled={!!busy || !dirty} onClick={() => downloadDraft(draft(choices))}>
          <Download size={14} />保存方案到本地
        </button>
        <label htmlFor="local-draft">载入方案</label>
        <input type="file" className="input" id="local-draft" accept=".json,application/json" disabled={!!busy} onChange={(e) => {
          readFiles(Array.from(e.target.files ?? []), 'draft');
          e.target.value = '';
        }} />
      </div>
    </div>
  </section>;
}
