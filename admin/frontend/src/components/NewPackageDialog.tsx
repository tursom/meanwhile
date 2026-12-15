import { useState } from 'react';
import { PackagePlus, RefreshCw } from 'lucide-react';
import { api, ApiError } from '../api';
import { playerPackageDraft } from '../resourceForms';
import type { ResourceLibrary } from '../types';
import { Modal } from './FormPrimitives';

export function NewPackageDialog({ library, onRefresh, onCreated, onClose }: {
  library: ResourceLibrary; onRefresh: (next: ResourceLibrary) => void;
  onCreated: (next: ResourceLibrary, id: string) => void; onClose: () => void;
}) {
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const draft = playerPackageDraft(name);

  async function submit(refresh: boolean) {
    if (busy || (!refresh && (!draft.valid || conflict))) return;
    setBusy(true);
    setError('');
    try {
      if (refresh) {
        onRefresh(await api.listResources());
        setConflict(false);
      } else {
        const next = await api.createPackage({ revision: library.revision, name: draft.name });
        if (!next.created_package || !Object.hasOwn(next.manifests, next.created_package)) {
          setConflict(true);
          setError('创建结果缺少新包清单，请刷新核对后再操作。');
          return;
        }
        onCreated(next, next.created_package);
      }
    } catch (ex) {
      setError((ex as Error).message);
      if (ex instanceof ApiError && ex.status === 409) setConflict(true);
    } finally {
      setBusy(false);
    }
  }

  return <Modal title="新建玩家包" onClose={() => { if (!busy) onClose(); }}>
    <form className="new-save" onSubmit={(e) => { e.preventDefault(); submit(false); }}>
      <fieldset className="resource-editor" disabled={busy}>
        <div className="field">
          <label htmlFor="package-name">包名</label>
          <input className="input" id="package-name" required autoFocus placeholder="例如：雾林手记"
            value={name} aria-describedby="package-name-hint" aria-invalid={!!draft.error}
            onChange={(e) => { setName(e.target.value); if (!conflict) setError(''); }} />
          <small className="muted" id="package-name-hint">1–64 个字符 · 本地创建，自动分配包 ID</small>
        </div>
        <small className="muted">保存目录：player_content/（Git 默认忽略）</small>
        {(error || draft.error) && <div role="alert" className="alert alert-error">{error || draft.error}</div>}
        <div className="toolbar-right">
          <button type="button" className="btn" onClick={onClose}>取消</button>
          {conflict && <button type="button" className="btn" onClick={() => submit(true)}>
            <RefreshCw size={14} /> 保留输入并刷新
          </button>}
          <button type="submit" className="btn btn-primary" disabled={!draft.valid || conflict}>
            <PackagePlus size={14} /> 创建并编辑清单
          </button>
        </div>
      </fieldset>
    </form>
  </Modal>;
}
