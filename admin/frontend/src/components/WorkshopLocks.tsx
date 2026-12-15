import { useEffect, useRef, useState } from 'react';
import { CloudDownload, Download, Eye, PackagePlus, RefreshCw, X } from 'lucide-react';
import { api } from '../api';
import type { BundleInput, ImportInput, PlanInput, PublishInput, WorkshopProfile, WorkshopProfiles, WorkshopUpdates } from '../types';
import { bundleTarget } from '../workshop';
import { PublishForm } from './WorkshopPublish';

export function ImportForm({ items, sources, onPreview }: {
  items: WorkshopProfile[];
  sources: WorkshopProfiles['sources'];
  onPreview: (input: ImportInput) => void;
}) {
  const [name, setName] = useState('');
  const [text, setText] = useState('');
  const [reading, setReading] = useState(false);
  const [mirror, setMirror] = useState('');
  let portable = false;
  try { portable = JSON.parse(text)?.format === 'meanwhile.transfer/1'; } catch { /* Incomplete paste. */ }
  const [error, setError] = useState('');

  async function readFile(file: File) {
    setReading(true);
    setError('');
    setText('');
    try {
      setText(await file.text());
    } catch {
      setError('无法读取锁文件');
    } finally {
      setReading(false);
    }
  }

  function preview() {
    let document;
    try {
      document = JSON.parse(text);
    } catch {
      setError('锁文件不是有效的 JSON');
      return;
    }
    if (!document || typeof document !== 'object' || Array.isArray(document)) {
      setError('锁文件必须是 JSON 对象');
      return;
    }
    onPreview({ profile_id: name.trim(), document, ...(portable && mirror ? { mirror } : {}) });
  }

  return <form className="workshop-stack" onSubmit={(e) => { e.preventDefault(); preview(); }}>
    <div className="grid-2">
      <div className="field">
        <label htmlFor="import-name">目标组合 ID</label>
        <input className="input" id="import-name" required value={name} onChange={(e) => setName(e.target.value)} />
        {items.some((item) => item.profile_id === name.trim()) &&
          <small className="casting-warning">{portable ? '便携清单需要新的组合 ID。' : '组合已存在，确认更新将替换当前组合。'}</small>}
      </div>
      <div className="field">
        <label htmlFor="import-file">锁文件</label>
        <input id="import-file" className="input" type="file" accept=".json,application/json" disabled={reading}
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) readFile(file);
            e.target.value = '';
          }} />
      </div>
    </div>
    <div className="field">
      <label htmlFor="import-text">锁文件 JSON</label>
      <textarea className="textarea mono" id="import-text" rows={8} placeholder="粘贴 JSON 或选择锁文件" spellCheck={false}
        value={text} disabled={reading} onChange={(e) => { setText(e.target.value); setError(''); }} />
      {error && <small role="alert" className="casting-warning">{error}</small>}
    </div>
    {portable && <div className="field">
      <label htmlFor="transfer-mirror">便携清单 · 取件来源</label>
      <select className="select" id="transfer-mirror" value={mirror} onChange={(e) => setMirror(e.target.value)}>
        <option value="">本机缓存及获准的私网节点</option>
        {sources.map((s) => <option key={s.name} value={s.name}>{s.name} · {s.url}</option>)}
      </select>
    </div>}
    <div className="toolbar-right">
      <button className="btn btn-primary" disabled={reading || !name.trim() || !text.trim()}>
        <Eye size={14} />{reading ? '读取中…' : '预览导入'}
      </button>
    </div>
  </form>;
}

export function LockActions({ profile, sources, onPreview, onRepair }: {
  profile: WorkshopProfile;
  sources: WorkshopProfiles['sources'];
  onPreview: (input: PlanInput | BundleInput | PublishInput) => void;
  onRepair: () => void;
}) {
  const [publishing, setPublishing] = useState(false);
  const [updates, setUpdates] = useState<WorkshopUpdates>();
  const [busy, setBusy] = useState<'export' | 'transfer' | 'updates'>();
  const [error, setError] = useState('');
  const active = useRef<AbortController>();
  useEffect(() => () => active.current?.abort(), []);
  const target = bundleTarget(profile, sources);
  const { profile_id, source, overrides } = profile;

  async function run(action: 'export' | 'transfer' | 'updates') {
    const controller = new AbortController();
    active.current = controller;
    setBusy(action);
    setError('');
    try {
      if (action === 'updates') {
        setUpdates(undefined);
        const result = await api.workshopUpdates(profile, controller.signal);
        if (!controller.signal.aborted) setUpdates(result);
      } else {
        const data = await api.workshopExport(profile, controller.signal, action);
        if (controller.signal.aborted) return;
        const link = document.createElement('a');
        link.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
        link.download = `${profile_id}.${action === 'transfer' ? 'transfer' : 'lock'}.json`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      }
    } catch (ex) {
      if (!controller.signal.aborted) setError((ex as Error).message);
    } finally {
      if (!controller.signal.aborted) setBusy(undefined);
    }
  }

  return <section className="workshop-stack workshop-lock">
    <div className="toolbar-left">
      {source !== '@peer' && <button type="button" className="btn" disabled={!sources.some((s) => s.name === source) || !!busy} onClick={() => run('updates')}>
        <RefreshCw size={14} />{busy === 'updates' ? '检查中…' : '检查更新'}
      </button>}
      {source !== '@peer' && <button type="button" className="btn" disabled={!!busy} onClick={() => run('export')}>
        <Download size={14} />{busy === 'export' ? '导出中…' : '导出锁文件'}
      </button>}
      <button type="button" className="btn" disabled={!!busy} onClick={() => run('transfer')}>
        <Download size={14} />{busy === 'transfer' ? '导出中…' : '导出便携清单'}
      </button>
      {source !== '@local' && profile.peer_enabled === true && <button type="button" className="btn" disabled={!!busy} onClick={onRepair}>
        <CloudDownload size={14} />联网恢复缺失缓存
      </button>}
      {source !== '@peer' && <button type="button" className="btn" disabled={!target.source} aria-expanded={publishing}
        onClick={() => setPublishing(!publishing)}>
        {publishing ? <><X size={14} />收起发布</> : <><PackagePlus size={14} />发布整合包</>}
      </button>}
    </div>
    {source !== '@peer' && target.error && <small className="muted">{target.error}，请导出锁文件分享。</small>}
    {error && <div role="alert" className="alert alert-error">{error}</div>}
    {updates && <div className="field" role="status">
      {!updates.items.length ? <span className="muted">当前组合已是最新版本</span> : <>
        <strong>可用更新 · {updates.items.length} 项</strong>
        {updates.items.map(({ current, latest }) => <span className="mono" key={current}>{current} → {latest}</span>)}
        <div className="toolbar-left">
          <button type="button" className="btn btn-primary" disabled={!updates.roots.length}
            onClick={() => onPreview({ action: 'install', profile_id, source, roots: updates.roots, overrides })}>
            <Eye size={14} />预览建议更新
          </button>
          <small className="muted">基于当前锁 · 全部 {updates.roots.length} 个根包</small>
        </div>
      </>}
    </div>}
    {publishing && target.source && <PublishForm source={target.source} profile={profile} onPreview={onPreview} />}
  </section>;
}
