import { useRef, useState } from 'react';
import { Copy, Download } from 'lucide-react';
import { packageName } from '../resourceForms';
import type { ResourceManifest } from '../types';
import './resourceIdentity.css';

export function CopyId({ label, value }: { label: string; value: string }) {
  const text = useRef<HTMLElement>(null);
  const [status, setStatus] = useState('');
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setStatus('已复制');
    } catch {
      // Non-secure local origins may not have a Clipboard API.
      if (text.current) window.getSelection()?.selectAllChildren(text.current);
      setStatus('请手动复制');
    }
  }
  return <div className="resource-id-row">
    <span className="muted">{label}</span>
    <code ref={text} className="mono">{value}</code>
    <button className="btn btn-sm" type="button" title={`复制${label}`} aria-label={`复制${label}`}
      onClick={copy} onBlur={() => setStatus('')}><Copy size={13} /></button>
    <small role="status">{status}</small>
  </div>;
}

export function PackageIdentity({ id, manifest }: { id: string; manifest: ResourceManifest }) {
  const { origin, data } = manifest;
  const player = origin === 'player';
  return <div className="package-identity">
    <div className="toolbar-left">
      <span className={`badge ${player ? 'badge-ok' : 'badge-accent'}`}>{player ? '玩家' : '内置'}</span>
      <strong>{packageName(id, manifest)}</strong>
      {data?.version && <span className="badge badge-info">{data.version}</span>}
      <small className={player ? 'muted' : 'builtin-warning'}>
        {player ? '玩家包 · Git 默认忽略' : '内置包 · 保存会修改 Git 工作区'}
      </small>
    </div>
    <CopyId key={id} label="包运行时 ID" value={id} />
    {data?.package_id && <CopyId key={data.package_id} label="包 UUID" value={data.package_id} />}
  </div>;
}

export function DownloadManifest({ raw }: { raw: string }) {
  function download() {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([raw], { type: 'application/yaml;charset=utf-8' }));
    link.download = 'package.yaml';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
  return <button className="btn" type="button" onClick={download}><Download size={14} /> 下载 package.yaml</button>;
}
