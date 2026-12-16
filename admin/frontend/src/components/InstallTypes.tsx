import { useContext, useEffect, useRef, useState } from 'react';
import { Check, Eye, PackagePlus, RefreshCw, X } from 'lucide-react';
import { api, ApiError, confirmSubmission, request, submissionPayload } from '../api';
import { ResourceRevision, useSession } from './Session';
import type { SaveDetail } from '../types';

type Preview = {
  save: string; branch: string; node: number; version: string; approval: string;
  installed_types: Record<string, { version: string; declarations: string[] }>;
};

export function InstallTypes({ detail, onInstalled }: { detail: SaveDetail; onInstalled: () => void }) {
  const { name, active_branch: branch, head_detail: head } = detail;
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<string[]>();
  const [selected, setSelected] = useState<string[]>([]);
  const [preview, setPreview] = useState<Preview>();
  const [replay, setReplay] = useState<string>();
  const [password, setPassword] = useState('');
  const needsPassword = useSession().me.login_method === 'password';
  const revision = useContext(ResourceRevision);
  const path = `/saves/${encodeURIComponent(name)}/branches/${encodeURIComponent(branch)}/author`;
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!open || replay) return;
    const ctl = new AbortController();
    setPassword('');
    setPreview(undefined);
    setError('');
    setOptions(undefined);
    api.listResources(ctl.signal).then((library) => {
      if (ctl.signal.aborted) return;
      if (!library.validation.valid) throw new Error(library.validation.errors.join('；'));
      const modules = new Set(Object.values(library.resources)
        .filter((r) => r.type === 'core.TypePackage' || r.type === 'core.Archetype')
        .map((r) => r.id.split('.')[0]));
      setOptions([...modules].filter((id) => !Object.hasOwn(head.snapshot.definitions.modules, id)).sort());
    }).catch((e) => { if (!ctl.signal.aborted) setError(e.message); });
    return () => ctl.abort();
  }, [open, retry, head.version, revision, replay]);

  async function submit() {
    if (busy || !selected.length || (preview && !replay && needsPassword && !password)) return;
    setBusy(true);
    setError('');
    const draft = { intent: `安装类型包：${selected.join('、')}`, operations: [{ op: 'install_types', packages: selected }] };
    let submitted: string | undefined;
    try {
      let body = JSON.stringify({ draft });
      if (preview) {
        const payload = replay ?? submissionPayload(preview.version, { draft, approval: preview.approval });
        setPassword('');
        body = replay ?? await confirmSubmission(`${path}/confirm`, payload, needsPassword ? password : undefined);
        submitted = payload;
      }
      const receipt = await request<Preview>(`${path}/${preview ? 'apply' : 'preview'}`, { method: 'POST', body });
      if (!mounted.current) return;
      if (receipt.save !== name || receipt.branch !== branch) throw new Error('返回的存档或分支不符，请重新读取');
      if (preview) {
        setOpen(false);
        setPreview(undefined);
        setReplay(undefined);
        onInstalled();
      } else {
        // Admin detail uses the local checkout token. Only the preview token binds this branch.
        if (receipt.node !== head.node) throw new Error('分支已变化，请刷新存档');
        if (!receipt.version || !receipt.approval || !receipt.installed_types) throw new Error('服务未返回类型包预览');
        setPreview(receipt);
      }
    } catch (ex) {
      if (submitted && (!(ex instanceof ApiError) || ex.status >= 500)) {
        setReplay(submitted);
        setError('安装结果未明，可用原请求核对回执。');
      } else {
        setReplay(undefined);
        setPreview(undefined);
        setError(replay && ex instanceof ApiError && ex.status === 403 ? '未命中回执，请先核对原分支和在途请求。' : (ex as Error).message);
      }
    } finally {
      setBusy(false);
    }
  }

  if (!open) return <button className="btn btn-sm" type="button" onClick={() => setOpen(true)}>
    <PackagePlus size={14} /> 安装类型包
  </button>;
  return <div className="field">
    <div className="toolbar-left">
      <strong>安装类型包 · {name} / {branch} · #{head.node}</strong>
      <button className="btn btn-sm" type="button" title="取消安装" aria-label="取消安装" disabled={busy}
        onClick={() => { setOpen(false); setPreview(undefined); setReplay(undefined); setSelected([]); }}><X size={14} /></button>
    </div>
    <div className="toolbar-left">
      {!options && !error && <small>正在读取资源库…</small>}
      {options?.length === 0 && <small>没有未安装的类型包</small>}
      {options?.map(id => <label key={id}>
        <input type="checkbox" disabled={busy || !!replay} checked={selected.includes(id)} onChange={() => {
          setPassword('');
          setPreview(undefined);
          setError('');
          setSelected(selected.includes(id) ? selected.filter(x => x !== id) : [...selected, id]);
        }} /> {id}
      </label>)}
    </div>
    {error && <div className="toolbar-left" role="alert">{error}
      {!replay && <button type="button" className="btn btn-sm" title="重新读取类型包" aria-label="重新读取类型包"
        onClick={() => { setSelected([]); setRetry(retry + 1); }}><RefreshCw size={14} /></button>}
    </div>}
    {preview && <div role="status">
      {Object.entries(preview.installed_types).map(([id, pkg]) => <p key={id} style={{ overflowWrap: 'anywhere' }}>
        <strong>{id} {pkg.version}</strong> {selected.includes(id) ? '' : '（依赖）'} · {pkg.declarations.join('、') || '无新增定义'}
      </p>)}
      <small className="muted">仅本分支新增定义，耗时 0 分钟。人物、组件实例和自动规则不变。</small>
    </div>}
    {preview && !replay && needsPassword && <label className="field">当前密码<input className="input" type="password"
      autoComplete="current-password" disabled={busy} value={password} onChange={e => setPassword(e.target.value)} /></label>}
    {(replay || !!options?.length) && <div className="toolbar-left">
      <button className="btn btn-sm btn-primary" type="button" disabled={busy || !selected.length || (!!preview && !replay && needsPassword && !password)} onClick={submit}>
        {preview ? <Check size={14} /> : <Eye size={14} />}{replay ? '核对安装回执' : preview ? '确认安装' : '预览安装'}
      </button>
    </div>}
  </div>;
}
