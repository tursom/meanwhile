import { useEffect, useState } from 'react';
import { Check, Eye, FileInput, HardDrive, Play, Plus, RefreshCw, RotateCcw, Server, Trash2, Upload } from 'lucide-react';
import { api } from '../api';
import type { BundleInput, ImportInput, PlanInput, ProfileLock, PublishInput, PublishPreview, WorkshopPlan, WorkshopProfile, WorkshopProfiles } from '../types';
import { parseOverrides, parseRoot } from '../workshop';
import { Modal } from './FormPrimitives';
import { NewSaveDialog } from './NewSaveDialog';
import { ImportForm, LockActions } from './WorkshopLocks';
import { LocalWorkshop } from './LocalWorkshop';
import { PublishDetails, PublishForm, readAttestations } from './WorkshopPublish';
import { packageSize, SearchPackages } from './WorkshopSearch';
import { InstalledSecurity, SecurityDetails, type TrustAction } from './WorkshopSecurity';
import { WorkshopSources } from './WorkshopSources';

type Selection = { mode: 'start' | 'new' | 'local' | 'publish' | 'import' | 'sources' } | { mode: 'installed'; id: string };
type Review = { kind: 'profile'; input: PlanInput | ImportInput; plan: WorkshopPlan }
  | { kind: 'publish'; input: PublishInput | BundleInput; preview: PublishPreview; fileError?: string };

function previewPlan(input: PlanInput | ImportInput) {
  return 'document' in input ? api.previewImport(input) : api.workshopPlan(input);
}

function PlanDetails({ plan, profile, onTrust }: { plan: WorkshopPlan; profile?: WorkshopProfile; onTrust?: TrustAction }) {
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
    {plan.action === 'transfer' && download.length > 0 && <small className="casting-warning">{plan.source === '@peer'
      ? '确认后向获准节点发送所需摘要，节点会获知本机 IP。不会做种。' : `确认后从镜像 ${plan.source} 下载。`}</small>}
    {(plan.action === 'install' || plan.action === 'transfer') && <strong>下载 {download.length} 包 · {packageSize(download.reduce((sum, p) => sum + p.size, 0))}，复用 {plan.packages.length - download.length} 包</strong>}
    {plan.packages.map((pkg) => <div key={pkg.id} className="field">
      <div className="toolbar-left">
        <strong className="mono">{pkg.namespace}/{pkg.id}@{pkg.version}</strong>
        <span className="badge badge-muted">来源 · {pkg.source ?? plan.source}</span>
        {pkg.kind === 'bundle' && <span className="badge badge-accent">整合包</span>}
        <small>{pkg.rating} · {packageSize(pkg.size)}</small>
        <span className={`badge ${pkg.cached ? 'badge-ok' : 'badge-info'}`}>{pkg.cached ? '已缓存' : plan.action === 'install' ? '需下载' : '未缓存'}</span>
      </div>
      <small className="mono muted">SHA-256 {pkg.sha256}</small>
      <SecurityDetails pkg={pkg} onTrust={plan.action !== 'remove' ? onTrust : undefined} />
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
  const original = Object.entries(profile?.overrides ?? {}).map(([id, alias]) => `${id}=${alias}`).join('\n');
  const [bindings, setBindings] = useState(original);
  const aliases = profiles.sources.map((s) => s.name);
  const { overrides, error } = parseOverrides(bindings, aliases);
  const roots = text.split('\n').map((line) => line.trim()).filter(Boolean);
  const duplicate = !profile && profiles.items.some((p) => p.profile_id === name.trim());
  const invalid = roots.some((root) => !aliases.includes(parseRoot(root, source)?.source ?? ''));
  return <>
    <div className="workshop-stack">
      {!profile && <div className="field">
        <label htmlFor="profile-name">组合 ID</label>
        <input id="profile-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
        {duplicate && <small role="alert" className="casting-warning">组合已存在，请从已安装组合中选择更新。</small>}
      </div>}
      <div className="field">
        <label htmlFor="profile-roots">全部目标根包 · 每行一个 <span>{roots.length} 项</span></label>
        <textarea id="profile-roots" className="textarea mono" value={text} placeholder={'alice/magic@1.0.0\ncommunity:alice/story@1.0.0'}
          rows={Math.min(8, Math.max(3, roots.length))} onChange={(e) => setText(e.target.value)} />
        <small className={invalid ? 'casting-warning' : 'muted'}>{invalid && '格式错误或源未配置 · '}[源别名:]作者/包名@版本</small>
      </div>
      <div className="field">
        <label htmlFor="profile-overrides">依赖源 · 每行一个包 ID=源别名</label>
        <textarea id="profile-overrides" className="textarea mono" value={bindings} placeholder={`core=${aliases.find((s) => s !== source) ?? source}`}
          rows={2} onChange={(e) => setBindings(e.target.value)} />
        {error && <small className="casting-warning" role="alert">{error}</small>}
      </div>
      <div className="toolbar-right">
        {profile && <button type="button" className="btn" onClick={() => { setText(profile.roots.join('\n')); setBindings(original); }}>
          <RotateCcw size={14} />重置修改
        </button>}
        <button type="button" className="btn btn-primary" disabled={!name.trim() || duplicate || !roots.length || invalid || !!error}
          onClick={() => onPlan({ action: 'install', source, profile_id: name.trim(), roots, overrides })}>
          <Eye size={14} />{profile ? '预览更新' : '预览安装'}
        </button>
      </div>
    </div>
    <SearchPackages source={source} sources={profiles.sources} roots={roots} onChange={(next) => setText(next.join('\n'))} />
  </>;
}

export default function WorkshopPage({ onNotify, onCreated, onGuard }: {
  onNotify: (msg: string) => void;
  onCreated: (name: string) => void;
  onGuard: (guard: 'busy' | 'dirty' | null) => void;
}) {
  const [profiles, setProfiles] = useState<WorkshopProfiles>();
  const [selection, setSelection] = useState<Selection>({ mode: 'start' });
  const [localBusy, setLocalBusy] = useState(false);
  const [sourceDialog, setSourceDialog] = useState(false);
  const [localDirty, setLocalDirty] = useState(false);
  const [localSession, setLocalSession] = useState(0);
  const [alias, setAlias] = useState('');
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState('');
  const [pending, setPending] = useState('');
  const busy = !!pending;
  const [review, setReview] = useState<Review>();
  const [lock, setLock] = useState<ProfileLock>();
  const profile = selection.mode === 'installed' ? profiles?.items.find((p) => p.profile_id === selection.id) : undefined;
  const publishing = selection.mode === 'publish';
  const importing = selection.mode === 'import';
  const managing = selection.mode === 'sources';
  const local = selection.mode === 'local' || profile?.source === '@local';
  const source = profiles?.sources.find((s) => s.name === (profile?.source ?? alias));
  const blocked = busy || localBusy || sourceDialog || !!review || !!lock;

  useEffect(() => {
    onGuard(blocked ? 'busy' : localDirty ? 'dirty' : null);
    return () => onGuard(null);
  }, [blocked, localDirty, onGuard]);

  useEffect(() => {
    const controller = new AbortController();
    api.workshopProfiles(controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setProfiles(result);
      setAlias((current) => result.sources.some((s) => s.name === current) ? current : result.sources[0]?.name ?? '');
      setSelection((current) => current.mode === 'start' || (current.mode === 'installed' && !result.items.some((p) => p.profile_id === current.id))
        ? { mode: result.sources.length ? 'new' : 'local' } : current);
    }).catch((ex) => { if (!controller.signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [revision]);

  function discardDraft() {
    return !localDirty || window.confirm('未提交的离线方案将丢失，确定离开吗？');
  }

  function select(next: Selection) {
    if (!discardDraft()) return;
    setLocalSession((n) => n + 1);
    setSelection(next);
    setError('');
  }

  function refresh() {
    setProfiles(undefined);
    setError('');
    setRevision((n) => n + 1);
  }

  async function preview(input: PlanInput | PublishInput | BundleInput | ImportInput) {
    if (blocked) return;
    if ('document' in input && profiles?.items.some((p) => p.source === '@local' && p.profile_id === input.profile_id)) {
      setError('不能用工坊锁替换离线组合，请使用离线组合入口或更换目标 ID。');
      return;
    }
    setPending('正在生成预览…');
    setError('');
    try {
      if ('action' in input || 'document' in input) {
        setReview({ kind: 'profile', input, plan: await previewPlan(input) });
      } else {
        const result = 'lock_id' in input ? await api.previewBundle(input) : await api.previewPublish(input);
        setReview({ kind: 'publish', input, preview: result });
      }
    } catch (ex) {
      setError((ex as Error).message);
    } finally {
      setPending('');
    }
  }

  async function trust(packageId: string, issuer: string, basis: string) {
    if (busy || localBusy || review?.kind === 'publish' || !basis.trim()) return;
    setPending('正在绑定签发者…');
    setError('');
    try {
      await api.trustWorkshop(packageId, issuer, basis);
      setPending('正在刷新信任状态…');
      onNotify('已绑定签发者，请重新核对信任状态。');
      if (review) setReview({ ...review, plan: await previewPlan(review.input) });
      setProfiles(await api.workshopProfiles());
    } catch (ex) {
      setError(`${(ex as Error).message}。请刷新核对绑定状态，重新预览后再操作。`);
    } finally {
      setPending('');
    }
  }

  async function repair() {
    if (blocked || !profile || local || profile.peer_enabled !== true) return;
    if (!window.confirm(`将发起网络请求，恢复已安装组合「${profile.profile_id}」当前锁缺失的缓存，不会做种。确认联网恢复吗？`)) return;
    setPending('正在联网恢复缺失缓存…');
    setError('');
    try {
      const result = await api.repairWorkshop(profile);
      onNotify(`组合「${profile.profile_id}」缓存恢复完成${result?.restored != null ? ` · ${result.restored} 包` : ''}`);
      setProfiles(await api.workshopProfiles());
    } catch (ex) {
      setError((ex as Error).message);
    } finally {
      setPending('');
    }
  }

  async function attest(file: File) {
    if (busy || review?.kind !== 'publish' || error) return;
    setPending('正在核验公开声明…');
    let attestations;
    try {
      attestations = await readAttestations(file);
      const { plan_id, security } = await api.attestPublish(review.preview.plan_id, attestations);
      if (!plan_id || !security) throw new Error('未收到有效的签名计划');
      setReview({ ...review, fileError: undefined, preview: { ...review.preview, plan_id, security } });
    } catch (ex) {
      if (!attestations) setReview({ ...review, fileError: (ex as Error).message });
      else setError(`${(ex as Error).message}。请重新预览后再提交声明。`);
    } finally {
      setPending('');
    }
  }

  const action = review?.kind === 'profile' ? review.plan.action : undefined;
  const unsafe = review?.kind === 'profile' && action !== 'remove' && review.plan.packages.some((pkg) => pkg.security?.status === 'blocked');
  const cannotConfirm = busy || !!error || unsafe || (review?.kind === 'publish' && !!review.fileError);
  const target = review?.kind === 'profile' ? profiles?.items.find((p) => p.profile_id === review.plan.profile_id) : undefined;
  const label = action === 'install' || action === 'transfer' ? (target ? '更新' : '安装') : action === 'rollback' ? '回滚' : action === 'remove' ? '卸载' : '发布';
  async function confirm() {
    if (!review || cannotConfirm) return;
    setPending('提交中…');
    try {
      if (review.kind === 'profile') {
        const { plan } = review;
        await api.applyWorkshopPlan(plan.plan_id);
        onNotify(`已${label}组合「${plan.profile_id}」`);
        setSelection(plan.action === 'remove' ? { mode: 'start' } : { mode: 'installed', id: plan.profile_id });
        refresh();
      } else {
        const result = await api.confirmPublish(review.preview.plan_id);
        onNotify(`发布状态：${result.status}`);
      }
      setReview(undefined);
    } catch (ex) {
      setError(`${(ex as Error).message}。请核对${review.kind === 'profile' ? '组合' : '发布'}状态，重新预览后再操作。`);
    } finally {
      setPending('');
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
          <button type="button" className="btn btn-sm" disabled={blocked} onClick={() => { if (discardDraft()) refresh(); }}><RefreshCw size={13} />刷新</button>
        </div>
        <div className="toolbar-left workshop-modes">
          <button type="button" disabled={blocked || !profiles} className={`btn ${local ? 'btn-primary' : ''}`}
            onClick={() => select({ mode: 'local' })}><HardDrive size={14} />离线组合</button>
          <button type="button" disabled={blocked || !profiles} className={`btn ${selection.mode === 'new' ? 'btn-primary' : ''}`}
            onClick={() => select({ mode: 'new' })}><Plus size={14} />新建组合</button>
          <button type="button" disabled={blocked || !profiles} className={`btn ${importing ? 'btn-primary' : ''}`}
            onClick={() => select({ mode: 'import' })}><FileInput size={14} />导入组合</button>
          <button type="button" disabled={blocked || !profiles} className={`btn ${publishing ? 'btn-primary' : ''}`}
            onClick={() => select({ mode: 'publish' })}><Upload size={14} />发布本地包</button>
          <button type="button" disabled={blocked || !profiles} className={`btn sources-mode ${managing ? 'btn-primary' : ''}`}
            onClick={() => select({ mode: 'sources' })}><Server size={14} />上游管理</button>
        </div>
        <small className="muted">已安装组合 · {profiles?.items.length ?? '…'}</small>
      </div>
      <div className="sidebar-list">
        {profiles?.items.map((item) => <button type="button" key={item.profile_id} disabled={blocked}
          className={`list-item ${profile === item ? 'active' : ''}`} onClick={() => select({ mode: 'installed', id: item.profile_id })}>
          <span className="list-item-title">{item.profile_id}</span>
          <span className="list-item-sub">{item.source === '@local' ? '离线' : item.source} · {item.roots.length} 个根包</span>
        </button>)}
      </div>
    </aside>
    <main className="main-pane">
      {!profiles ? error ? <div role="alert" className="alert alert-error">{error}</div> : <span className="muted">正在加载工坊…</span> :
        managing ? <WorkshopSources profiles={profiles} onDialog={setSourceDialog} onNotify={onNotify}
          onUse={(name) => { setAlias(name); select({ mode: 'new' }); }}
          onChange={(next) => {
            setProfiles(next);
            setAlias((current) => next.sources.some((s) => s.name === current) ? current : next.sources[0]?.name ?? '');
          }} /> : <fieldset className="page-container workshop-body" disabled={busy || !!review || !!lock}>
          <div className="toolbar">
            <strong>{publishing ? '发布本地包' : importing ? '导入组合' : profile ? `组合 · ${profile.profile_id}` : local ? '离线组合' : '新建组合'}</strong>
            {profile && <div className="toolbar-right">
              <button type="button" className="btn btn-primary" disabled={localBusy} onClick={() => setLock({ profile_id: profile.profile_id, lock_id: profile.lock_id })}>
                <Play size={14} />组合开局
              </button>
              <button type="button" className="btn" disabled={localBusy || !profile.previous_lock_id} onClick={() => preview({ action: 'rollback', profile_id: profile.profile_id })}>
                <RotateCcw size={14} />回滚
              </button>
              <button type="button" className="btn btn-danger" disabled={localBusy} onClick={() => preview({ action: 'remove', profile_id: profile.profile_id })}>
                <Trash2 size={14} />卸载
              </button>
            </div>}
          </div>
          {profile && <div className="field">
            <small className="mono muted">当前锁 {profile.lock_id}</small>
            {profile.previous_lock_id && <small className="mono muted">上一锁 {profile.previous_lock_id}</small>}
          </div>}
          {profiles.sources.length > 0 && !profile && !importing && !local ? <div className="field">
            <label htmlFor="workshop-source">工坊源</label>
            <select className="select" id="workshop-source" value={alias} onChange={(e) => { setAlias(e.target.value); setError(''); }}>
              {profiles.sources.map((s) => <option key={s.name} value={s.name}>{s.name} · {s.url}</option>)}
            </select>
          </div> : profile && !local && <span className="muted">来源 · {profile.source} {source?.url}</span>}
          {busy && !review && <span role="status" className="muted">{pending}</span>}
          {error && !review && <div role="alert" className="alert alert-error">{error}</div>}
          {profile && !local && <LockActions key={profile.profile_id} profile={profile} sources={profiles.sources}
            onPreview={preview} onRepair={repair} />}
          {profile && <InstalledSecurity key={profile.lock_id} profile={profile} onTrust={localBusy || error ? undefined : trust} />}
          {local ? <LocalWorkshop key={localSession} profile={profile} items={profiles.items} sources={profiles.sources} onBusy={setLocalBusy} onDirty={setLocalDirty}
            onTarget={(id) => { setError(''); setSelection(id ? { mode: 'installed', id } : { mode: 'local' }); }}
            onApplied={(id) => {
              onNotify(`已${profile ? '更新' : '安装'}离线组合「${id}」`);
              setSelection({ mode: 'installed', id });
              refresh();
            }} /> : importing ? <ImportForm items={profiles.items} sources={profiles.sources} onPreview={preview} /> : profile?.source === '@peer' ? null : !source ? <div className="field">
            <span className="muted">{profile ? '此组合的源未配置' : '本机尚未配置工坊源'}</span>
            <div><button className="btn" type="button" onClick={() => select({ mode: 'sources' })}><Server size={14} />管理工坊源</button></div>
            {profile?.roots.map((root) => <span className="mono" key={root}>{root}</span>)}
          </div> : publishing ? <PublishForm key={source.name} source={source.name} onPreview={preview} /> :
            <div key={JSON.stringify([profile?.profile_id, source.name])} className="grid-2 workshop-columns">
              <ProfileEditor profile={profile} profiles={profiles} source={source.name} onPlan={preview} />
            </div>}
        </fieldset>}
    </main>
    {review && <Modal title={`${label}预览`} onClose={cancel} large>
      {review.kind === 'profile' ? <PlanDetails key={review.plan.plan_id} plan={review.plan} profile={target}
        onTrust={!busy && !error ? trust : undefined} /> : <PublishDetails input={review.input} preview={review.preview}
        disabled={busy || !!error} onAttest={attest} fileError={review.fileError} />}
      {unsafe && <div role="alert" className="alert alert-error">组合中有被阻止的包，无法{label}。</div>}
      {error && <div role="alert" className="alert alert-error">{error}</div>}
      <div className="toolbar-right">
        <button type="button" className="btn" disabled={busy} onClick={cancel}>{error ? '返回' : '取消'}</button>
        <button type="button" className={`btn ${action === 'remove' ? 'btn-danger' : 'btn-primary'}`} disabled={cannotConfirm} onClick={confirm}>
          <Check size={14} />{pending || `确认${label}`}
        </button>
      </div>
    </Modal>}
    {lock && <NewSaveDialog lock={lock} onClose={() => setLock(undefined)} onCreated={onCreated} />}
  </div>;
}
