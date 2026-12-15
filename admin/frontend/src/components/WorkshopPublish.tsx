import { useEffect, useState } from 'react';
import { Download, Eye, RefreshCw } from 'lucide-react';
import { api } from '../api';
import type { BundleInput, PublishInput, PublishPreview, ResourceLibrary, WorkshopProfile } from '../types';
import { publicKey, SecurityDetails } from './WorkshopSecurity';

function download(name: string, body: string, type: string) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([body], { type }));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

// Only forward public fields of meanwhile.attestation/1. Signatures, scope and
// authority are verified by the server; never forward the file or parser errors.
function publicEnvelope(value: unknown): value is Record<string, unknown> {
  const signature = (v: unknown) => typeof v === 'string' && /^[A-Za-z0-9_-]{86}$/.test(v);
  const key = (v: unknown) => typeof v === 'string' && publicKey.test(v);
  if (!object(value) || !object(value.statement) || !signature(value.signature)
    || !Object.keys(value).every((k) => ['statement', 'signature', 'cosignatures'].includes(k))
    || ('cosignatures' in value && !(Array.isArray(value.cosignatures) && value.cosignatures.every(signature)))) return false;
  const s = value.statement;
  if (s.format !== 'meanwhile.attestation/1' || !key(s.issuer) || !key(s.key_id)) return false;
  return Object.entries(s).every(([field, v]) => {
    switch (field) {
      case 'format': case 'issuer': case 'key_id': return true;
      case 'type': return typeof v === 'string' && /^[a-z_]+$/.test(v);
      case 'result': return v === 'approved' || v === 'rejected';
      case 'subject': case 'policy': {
        const fields = field === 'subject' ? ['package_id', 'version', 'release_digest'] : ['id', 'jurisdiction', 'version'];
        return object(v) && Object.entries(v).every(([k, text]) => fields.includes(k) && typeof text === 'string');
      }
      case 'expires_at': return v === null || Number.isSafeInteger(v);
      case 'issued_at': case 'until': case 'sequence': case 'threshold': return Number.isSafeInteger(v);
      case 'new_key': case 'delegate': return key(v);
      case 'cosigners': case 'keys': return Array.isArray(v) && v.every(key);
      case 'target': case 'previous': return typeof v === 'string' && /^[a-f0-9]{64}$/.test(v);
      case 'package_id': return typeof v === 'string' && /^[a-f0-9-]{36}$/.test(v);
      default: return false;
    }
  });
}

export async function readAttestations(file: File) {
  if (file.size > 1024 * 1024) throw new Error('声明文件过大');
  let data: unknown;
  try {
    data = JSON.parse(await file.text());
  } catch {
    throw new Error('只能上传公开声明 JSON，禁止上传私钥。');
  }
  const list: unknown[] = Array.isArray(data) ? data : [data];
  if (!list.length || list.length > 128 || !list.every(publicEnvelope) || /private[ _-]*key|私钥/i.test(JSON.stringify(list))) {
    throw new Error('仅接受公开签名声明对象或数组，禁止上传私钥或附加字段。');
  }
  return list;
}

export function PublishForm({ source, profile, onPreview }: {
  source: string;
  profile?: WorkshopProfile;
  onPreview: (input: PublishInput | BundleInput) => void;
}) {
  const [packages, setPackages] = useState<ResourceLibrary['packages']>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [id, setId] = useState('');
  const [version, setVersion] = useState('');
  const [namespace, setNamespace] = useState('');
  const [license, setLicense] = useState('');
  const [rating, setRating] = useState<PublishInput['rating']>('general');
  const [description, setDescription] = useState('');
  const [bindings, setBindings] = useState<Record<string, string>>({});

  useEffect(() => {
    if (profile) return;
    const controller = new AbortController();
    setError('');
    api.listResources(controller.signal).then((library) => {
      if (!controller.signal.aborted) setPackages(library.packages);
    }).catch((ex) => { if (!controller.signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [retry, profile]);

  if (error) return <div className="toolbar-left" role="alert">{error}
    <button type="button" className="btn btn-sm" onClick={() => setRetry(retry + 1)}><RefreshCw size={14} />重试</button>
  </div>;
  if (!profile && !packages) return <span className="muted">正在读取本地资源包…</span>;
  if (packages && !Object.keys(packages).length) return <div className="empty-state">暂无本地资源包</div>;

  const dependencies = Object.entries(packages?.[id]?.requires ?? {});
  return <form className="workshop-stack" onSubmit={(e) => {
    e.preventDefault();
    const fields = { source, id: id.trim(), namespace: namespace.trim(), license: license.trim(), rating, description: description.trim() };
    if (profile) {
      onPreview({ ...fields, profile_id: profile.profile_id, lock_id: profile.lock_id, version: version.trim() });
      return;
    }
    const overrides = Object.entries(bindings).map(([dep, author]) => [dep, author.trim()]).filter(([, author]) => author);
    onPreview({ ...fields, bindings: overrides.length ? Object.fromEntries(overrides) : undefined });
  }}>
    {profile && <div className="field">
      <strong>发布整合包 · {source}</strong>
      <small className="muted">当前锁 · {profile.roots.length} 个根包，不含未安装的修改</small>
      <div className="chip-list">{profile.roots.map((root) => <span key={root} className="chip mono">{root}</span>)}</div>
    </div>}
    <div className="grid-2">
      {profile && <>
        <div className="field">
          <label htmlFor="bundle-id">整合包 ID</label>
          <input className="input" id="bundle-id" required value={id} onChange={(e) => setId(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="bundle-version">整合包版本</label>
          <input className="input" id="bundle-version" required placeholder="1.0.0" value={version} onChange={(e) => setVersion(e.target.value)} />
        </div>
      </>}
      {packages && <div className="field">
        <label htmlFor="publish-package">本地资源包</label>
        <select className="select" id="publish-package" required value={id}
          onChange={(e) => { setId(e.target.value); setBindings({}); }}>
          <option value="">选择资源包</option>
          {Object.entries(packages).map(([name, pkg]) => <option key={name} value={name}>{name} · {pkg.version}</option>)}
        </select>
      </div>}
      <div className="field">
        <label htmlFor="publish-namespace">作者命名空间</label>
        <input className="input" id="publish-namespace" required value={namespace} onChange={(e) => setNamespace(e.target.value)} />
      </div>
      <div className="field">
        <label htmlFor="publish-license">许可证</label>
        <input className="input" id="publish-license" required placeholder="如 CC-BY-4.0" value={license} onChange={(e) => setLicense(e.target.value)} />
      </div>
      <div className="field">
        <label htmlFor="publish-rating">内容分级</label>
        <select className="select" id="publish-rating" value={rating} onChange={(e) => setRating(e.target.value as PublishInput['rating'])}>
          <option value="general">全年龄 · general</option>
          <option value="teen">青少年 · teen</option>
          <option value="mature">成人 · mature</option>
        </select>
      </div>
    </div>
    <div className="field">
      <label htmlFor="publish-description">公开简介</label>
      <textarea className="textarea" id="publish-description" value={description} onChange={(e) => setDescription(e.target.value)} />
    </div>
    {!!dependencies.length && <>
      <strong>依赖作者 <small className="muted">· 留空默认同作者</small></strong>
      <div className="grid-2">{dependencies.map(([dep, version]) => <div key={dep} className="field">
        <label htmlFor={`binding-${dep}`}>{dep}@{version}</label>
        <input className="input" id={`binding-${dep}`} value={Object.hasOwn(bindings, dep) ? bindings[dep] : ''} placeholder={namespace.trim() || '同作者'}
          onChange={(e) => setBindings({ ...bindings, [dep]: e.target.value })} />
      </div>)}</div>
    </>}
    <div className="toolbar-right">
      <button className="btn btn-primary" disabled={!id.trim() || (!!profile && !version.trim()) || !namespace.trim() || !license.trim()}>
        <Eye size={14} />发布预览
      </button>
    </div>
  </form>;
}

export function PublishDetails({ input, preview, disabled, onAttest, fileError }: {
  input: PublishInput | BundleInput;
  preview: PublishPreview;
  disabled: boolean;
  onAttest: (file: File) => void;
  fileError?: string;
}) {
  const dependencies = Object.entries(preview.requires);
  const { release, security } = preview;
  return <>
    <div className="field">
      <strong className="mono">{input.source} · {input.namespace}/{input.id}@{preview.version}</strong>
      {'lock_id' in input && <small className="mono muted">整合包 · {input.profile_id} · 当前锁 {input.lock_id}</small>}
      <span className="muted">{input.license} · {input.rating}</span>
      <span>{input.description}</span>
    </div>
    <strong>直接依赖 · {dependencies.length}</strong>
    {dependencies.map(([dep, item]) => <div className="field" key={dep}>
      <span>{item.namespace}/{dep}@{item.version}</span>
      <small className="mono muted">SHA-256 {item.sha256}</small>
    </div>)}
    <strong>{'lock_id' in input ? '整合包清单' : '发布原文 · package.yaml'}</strong>
    <pre className="json-pre workshop-raw">{preview.raw}</pre>
    {release && <section className="workshop-stack workshop-signing">
      <div className="toolbar-left">
        <strong>离线签名</strong>
        <button type="button" className="btn btn-sm" onClick={() => download('release.json', JSON.stringify(release, null, 2), 'application/json')}>
          <Download size={14} />下载 release.json
        </button>
        <button type="button" className="btn btn-sm" onClick={() => download('package.yaml', preview.raw, 'application/yaml')}>
          <Download size={14} />下载原文
        </button>
      </div>
      <div className="field">
        <small className="mono muted">原文 SHA-256 {release.sha256} · {release.size} 字节</small>
        <SecurityDetails pkg={{ ...release, security }} />
      </div>
      {security ? <small role="status">公开声明已附加，请核对后确认发布。</small> : <div className="field">
        <label htmlFor="publish-attestations">上传公开声明 JSON（可选）</label>
        <small className="casting-warning">私钥仅用于离线签名，切勿上传。选择文件后将提交声明对象或数组进行核验；不选文件可直接无签名发布。</small>
        <input id="publish-attestations" className="input" type="file" accept=".json,application/json" disabled={disabled}
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = '';
            if (file) onAttest(file);
          }} />
        {fileError && <small className="casting-warning" role="alert">{fileError} 请重新选择文件。</small>}
      </div>}
    </section>}
    <span className="casting-warning">{'lock_id' in input
      ? `将向「${input.source}」提交生成的整合包清单，请核对依赖及发布权限。`
      : `完整原文将提交至「${input.source}」，包括注释、隐藏资料和剧情内容。请核对发布权限和敏感信息。`}</span>
  </>;
}
