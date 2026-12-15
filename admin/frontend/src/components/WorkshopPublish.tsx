import { useEffect, useState } from 'react';
import { Eye, RefreshCw } from 'lucide-react';
import { api } from '../api';
import type { PublishInput, PublishPreview, ResourceLibrary } from '../types';

export function PublishForm({ source, onPreview }: {
  source: string;
  onPreview: (input: PublishInput) => void;
}) {
  const [packages, setPackages] = useState<ResourceLibrary['packages']>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [id, setId] = useState('');
  const [namespace, setNamespace] = useState('');
  const [license, setLicense] = useState('');
  const [rating, setRating] = useState<PublishInput['rating']>('general');
  const [description, setDescription] = useState('');
  const [bindings, setBindings] = useState<Record<string, string>>({});

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    api.listResources(controller.signal).then((library) => {
      if (!controller.signal.aborted) setPackages(library.packages);
    }).catch((ex) => { if (!controller.signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [retry]);

  if (error) return <div className="toolbar-left" role="alert">{error}
    <button type="button" className="btn btn-sm" onClick={() => setRetry(retry + 1)}><RefreshCw size={14} />重试</button>
  </div>;
  if (!packages) return <span className="muted">正在读取本地资源包…</span>;
  if (!Object.keys(packages).length) return <div className="empty-state">暂无本地资源包</div>;

  const dependencies = Object.entries(packages[id]?.requires ?? {});
  return <form className="workshop-stack" onSubmit={(e) => {
    e.preventDefault();
    const overrides = Object.entries(bindings).map(([dep, author]) => [dep, author.trim()]).filter(([, author]) => author);
    onPreview({
      source, id, namespace: namespace.trim(), license: license.trim(), rating, description: description.trim(),
      bindings: overrides.length ? Object.fromEntries(overrides) : undefined,
    });
  }}>
    <div className="grid-2">
      <div className="field">
        <label htmlFor="publish-package">本地资源包</label>
        <select className="select" id="publish-package" required value={id}
          onChange={(e) => { setId(e.target.value); setBindings({}); }}>
          <option value="">选择资源包</option>
          {Object.entries(packages).map(([name, pkg]) => <option key={name} value={name}>{name} · {pkg.version}</option>)}
        </select>
      </div>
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
      <button className="btn btn-primary" disabled={!id || !namespace.trim() || !license.trim()}><Eye size={14} />发布预览</button>
    </div>
  </form>;
}

export function PublishDetails({ input, preview }: { input: PublishInput; preview: PublishPreview }) {
  const dependencies = Object.entries(preview.requires);
  return <>
    <div className="field">
      <strong className="mono">{input.source} · {input.namespace}/{input.id}@{preview.version}</strong>
      <span className="muted">{input.license} · {input.rating}</span>
      <span>{input.description}</span>
    </div>
    <strong>直接依赖 · {dependencies.length}</strong>
    {dependencies.map(([dep, item]) => <div className="field" key={dep}>
      <span>{item.namespace}/{dep}@{item.version}</span>
      <small className="mono muted">SHA-256 {item.sha256}</small>
    </div>)}
    <strong>发布原文 · package.yaml</strong>
    <pre className="json-pre workshop-raw">{preview.raw}</pre>
    <span className="casting-warning">完整原文将提交至「{input.source}」，包括注释、隐藏资料和剧情内容。请核对发布权限和敏感信息。</span>
  </>;
}
