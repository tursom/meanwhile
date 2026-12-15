import { useEffect, useState } from 'react';
import { Check, Eye, Play, Plus, RefreshCw, RotateCcw, Trash2, Upload } from 'lucide-react';
import { api } from '../api';
import type { PlanInput, ProfileLock, PublishInput, PublishPreview, WorkshopPlan, WorkshopProfile, WorkshopProfiles } from '../types';
import { Modal } from './FormPrimitives';
import { NewSaveDialog } from './NewSaveDialog';
import { PublishDetails, PublishForm } from './WorkshopPublish';
import { packageSize, SearchPackages } from './WorkshopSearch';

type Selection = { mode: 'new' | 'publish' } | { mode: 'installed'; id: string };
type Review = { kind: 'profile'; plan: WorkshopPlan } | { kind: 'publish'; input: PublishInput; preview: PublishPreview };

function PlanDetails({ plan, profile }: { plan: WorkshopPlan; profile?: WorkshopProfile }) {
  const download = plan.packages.filter((p) => !p.cached);
  return <>
    <div className="field">
      <strong>组合「{plan.profile_id}」 · {plan.source}</strong>
      {profile && <small className="mono muted">当前锁 {profile.lock_id}</small>}
      {plan.action === 'rollback' && <small className="mono muted">上一锁 {profile?.previous_lock_id}</small>}
    </div>
    {plan.action === 'remove' && <div className="alert alert-error">将卸载此组合，已有存档不受影响。</div>}
    {profile && plan.action === 'install' && <div className="field">
      <span className="muted">当前根包</span>
      <div className="chip-list">{profile.roots.map((root) => <span key={root} className="chip mono">{root}</span>)}</div>
    </div>}
    <div className="field">
      <span className="muted">{plan.action === 'remove' ? '卸载根包' : '目标根包'}</span>
      <div className="chip-list">{plan.roots.map((root) => <span key={root} className="chip mono">{root}</span>)}</div>
    </div>
    {plan.action === 'install' && <strong>下载 {download.length} 包 · {packageSize(download.reduce((sum, p) => sum + p.size, 0))}，复用 {plan.packages.length - download.length} 包</strong>}
    {plan.packages.map((pkg) => <div key={pkg.id} className="field">
      <div className="toolbar-left">
        <strong className="mono">{pkg.namespace}/{pkg.id}@{pkg.version}</strong>
        <small>{pkg.rating} · {packageSize(pkg.size)}</small>
        <span className={`badge ${pkg.cached ? 'badge-ok' : 'badge-info'}`}>{pkg.cached ? '已缓存' : plan.action === 'install' ? '需下载' : '未缓存'}</span>
      </div>
      <small className="mono muted">SHA-256 {pkg.sha256}</small>
    </div>)}
  </>;
}

function ProfileEditor({ profile, profiles, source, onPlan }: {
  profile?: WorkshopProfile;
  profiles: WorkshopProfiles;
  source: string;
  onPlan: (input: PlanInput) => void;
}) {
  const [name, setName] = useState(profile?.profile_id ?? '');
  const [text, setText] = useState(profile?.roots.join('\n') ?? '');
  const roots = text.split('\n').map((line) => line.trim()).filter(Boolean);
  const duplicate = !profile && profiles.items.some((p) => p.profile_id === name.trim());
  const invalid = roots.some((root) => !/^[^\s/@]+\/[^\s/@]+@[^\s/@]+$/.test(root));
  return <>
    <div className="workshop-stack">
      {!profile && <div className="field">
        <label htmlFor="profile-name">组合 ID</label>
        <input id="profile-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
        {duplicate && <small role="alert" className="casting-warning">组合已存在，请从已安装组合中选择更新。</small>}
      </div>}
      <div className="field">
        <label htmlFor="profile-roots">全部目标根包 · 每行一个 <span>{roots.length} 项</span></label>
        <textarea id="profile-roots" className="textarea mono" value={text} placeholder="alice/magic@1.0.0"
          rows={Math.min(8, Math.max(3, roots.length))} onChange={(e) => setText(e.target.value)} />
        {invalid && <small className="casting-warning">根包格式：作者/包名@版本</small>}
      </div>
      <div className="toolbar-right">
        {profile && <button type="button" className="btn" onClick={() => setText(profile.roots.join('\n'))}><RotateCcw size={14} />重置根包</button>}
        <button type="button" className="btn btn-primary" disabled={!name.trim() || duplicate || !roots.length || invalid}
          onClick={() => onPlan({ action: 'install', source, profile_id: name.trim(), roots })}>
          <Eye size={14} />{profile ? '预览更新' : '预览安装'}
        </button>
      </div>
    </div>
    <SearchPackages source={source} roots={roots} onChange={(next) => setText(next.join('\n'))} />
  </>;
}

export default function WorkshopPage({ onNotify, onCreated, onGuard }: {
  onNotify: (msg: string) => void;
  onCreated: (name: string) => void;
  onGuard: (guard: 'busy' | null) => void;
}) {
  const [profiles, setProfiles] = useState<WorkshopProfiles>();
  const [selection, setSelection] = useState<Selection>({ mode: 'new' });
  const [alias, setAlias] = useState('');
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState<Review>();
  const [lock, setLock] = useState<ProfileLock>();
  const profile = selection.mode === 'installed' ? profiles?.items.find((p) => p.profile_id === selection.id) : undefined;
  const publishing = selection.mode === 'publish';
  const source = profiles?.sources.find((s) => s.name === (profile?.source ?? alias));
  const blocked = busy || !!review || !!lock;

  useEffect(() => {
    onGuard(blocked ? 'busy' : null);
    return () => onGuard(null);
  }, [blocked, onGuard]);

  useEffect(() => {
    const controller = new AbortController();
    api.workshopProfiles(controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setProfiles(result);
      setAlias((current) => result.sources.some((s) => s.name === current) ? current : result.sources[0]?.name ?? '');
      setSelection((current) => current.mode === 'installed' && !result.items.some((p) => p.profile_id === current.id)
        ? { mode: 'new' } : current);
    }).catch((ex) => { if (!controller.signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [revision]);

  function select(next: Selection) {
    setSelection(next);
    setError('');
  }

  function refresh() {
    setProfiles(undefined);
    setError('');
    setRevision((n) => n + 1);
  }

  async function preview(input: PlanInput | PublishInput) {
    if (blocked) return;
    setBusy(true);
    setError('');
    try {
      if ('action' in input) {
        const plan = await api.workshopPlan(input);
        setReview({ kind: 'profile', plan });
      } else {
        const result = await api.previewPublish(input);
        setReview({ kind: 'publish', input, preview: result });
      }
    } catch (ex) {
      setError((ex as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const action = review?.kind === 'profile' ? review.plan.action : undefined;
  const label = action === 'install' ? (profile ? '更新' : '安装') : action === 'rollback' ? '回滚' : action === 'remove' ? '卸载' : '发布';
  async function confirm() {
    if (busy || !review || error) return;
    setBusy(true);
    try {
      if (review.kind === 'profile') {
        const { plan } = review;
        await api.applyWorkshopPlan(plan.plan_id);
        onNotify(`已${label}组合「${plan.profile_id}」`);
        select(plan.action === 'remove' ? { mode: 'new' } : { mode: 'installed', id: plan.profile_id });
        refresh();
      } else {
        const result = await api.confirmPublish(review.preview.plan_id);
        onNotify(`发布状态：${result.status}`);
      }
      setReview(undefined);
    } catch (ex) {
      setError(`${(ex as Error).message}。请核对${review.kind === 'profile' ? '组合' : '发布'}状态，重新预览后再操作。`);
    } finally {
      setBusy(false);
    }
  }

  function cancel() {
    if (busy) return;
    setReview(undefined);
    setError('');
  }

  return <div className="workspace workshop">
    <aside className="sidebar">
      <div className="sidebar-header">
        <div className="list-item-row">
          <strong>创意工坊</strong>
          <button type="button" className="btn btn-sm" disabled={blocked} onClick={refresh}><RefreshCw size={13} />刷新</button>
        </div>
        <div className="toolbar-left">
          <button type="button" disabled={blocked || !profiles} className={`btn ${selection.mode === 'new' ? 'btn-primary' : ''}`}
            onClick={() => select({ mode: 'new' })}><Plus size={14} />新建组合</button>
          <button type="button" disabled={blocked || !profiles} className={`btn ${publishing ? 'btn-primary' : ''}`}
            onClick={() => select({ mode: 'publish' })}><Upload size={14} />发布本地包</button>
        </div>
        <small className="muted">已安装组合 · {profiles?.items.length ?? '…'}</small>
      </div>
      <div className="sidebar-list">
        {profiles?.items.map((item) => <button type="button" key={item.profile_id} disabled={blocked}
          className={`list-item ${profile === item ? 'active' : ''}`} onClick={() => select({ mode: 'installed', id: item.profile_id })}>
          <span className="list-item-title">{item.profile_id}</span>
          <span className="list-item-sub">{item.source} · {item.roots.length} 个根包</span>
        </button>)}
      </div>
    </aside>
    <main className="main-pane">
      {!profiles ? error ? <div role="alert" className="alert alert-error">{error}</div> : <span className="muted">正在加载工坊…</span> :
        <fieldset className="page-container workshop-body" disabled={blocked}>
          <div className="toolbar">
            <strong>{publishing ? '发布本地包' : profile ? `组合 · ${profile.profile_id}` : '新建组合'}</strong>
            {profile && <div className="toolbar-right">
              <button type="button" className="btn btn-primary" onClick={() => setLock({ profile_id: profile.profile_id, lock_id: profile.lock_id })}>
                <Play size={14} />组合开局
              </button>
              <button type="button" className="btn" disabled={!profile.previous_lock_id} onClick={() => preview({ action: 'rollback', profile_id: profile.profile_id })}>
                <RotateCcw size={14} />回滚
              </button>
              <button type="button" className="btn btn-danger" onClick={() => preview({ action: 'remove', profile_id: profile.profile_id })}>
                <Trash2 size={14} />卸载
              </button>
            </div>}
          </div>
          {profile && <div className="field">
            <small className="mono muted">当前锁 {profile.lock_id}</small>
            {profile.previous_lock_id && <small className="mono muted">上一锁 {profile.previous_lock_id}</small>}
          </div>}
          {profiles.sources.length > 0 && !profile ? <div className="field">
            <label htmlFor="workshop-source">工坊源</label>
            <select className="select" id="workshop-source" value={alias} onChange={(e) => { setAlias(e.target.value); setError(''); }}>
              {profiles.sources.map((s) => <option key={s.name} value={s.name}>{s.name} · {s.url}</option>)}
            </select>
          </div> : profile && <span className="muted">来源 · {profile.source} {source?.url}</span>}
          {busy && !review && <span role="status" className="muted">正在生成预览…</span>}
          {error && !review && <div role="alert" className="alert alert-error">{error}</div>}
          {!source ? <div className="field">
            <span className="muted">{profile ? '此组合的源未配置' : '本机尚未配置工坊源'}</span>
            {profile?.roots.map((root) => <span className="mono" key={root}>{root}</span>)}
          </div> : publishing ? <PublishForm key={source.name} source={source.name} onPreview={preview} /> :
            <div key={JSON.stringify([profile?.profile_id, source.name])} className="grid-2 workshop-columns">
              <ProfileEditor profile={profile} profiles={profiles} source={source.name} onPlan={preview} />
            </div>}
        </fieldset>}
    </main>
    {review && <Modal title={`${label}预览`} onClose={cancel} large>
      {review.kind === 'profile' ? <PlanDetails plan={review.plan} profile={profile} /> : <PublishDetails input={review.input} preview={review.preview} />}
      {error && <div role="alert" className="alert alert-error">{error}</div>}
      <div className="toolbar-right">
        <button type="button" className="btn" disabled={busy} onClick={cancel}>{error ? '返回' : '取消'}</button>
        <button type="button" className={`btn ${action === 'remove' ? 'btn-danger' : 'btn-primary'}`} disabled={busy || !!error} onClick={confirm}>
          <Check size={14} />{busy ? '提交中…' : `确认${label}`}
        </button>
      </div>
    </Modal>}
    {lock && <NewSaveDialog lock={lock} onClose={() => setLock(undefined)} onCreated={onCreated} />}
  </div>;
}
