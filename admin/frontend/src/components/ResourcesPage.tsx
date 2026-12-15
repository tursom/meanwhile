import { useEffect, useMemo, useState } from 'react';
import { ArrowUpRight, FileCode2, FilterX, Pencil, Plus, RefreshCw } from 'lucide-react';
import { api } from '../api';
import { customSchemas, newResource, visibleResources } from '../resourceForms';
import type { ResourceLibrary } from '../types';
import { ValidationBanner } from './FormPrimitives';
import { ResourceEditor, type EditorTarget } from './ResourceEditor';
import { CatalogTools } from './CatalogTools';

export function ResourcesPage({ onNotify }: { onNotify: (msg: string) => void }) {
  const [library, setLibrary] = useState<ResourceLibrary>();
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [target, setTarget] = useState<EditorTarget>();
  const [filter, setFilter] = useState({ pkg: '', type: '', tag: '', query: '' });
  const [selected, setSelected] = useState<string>();
  useEffect(() => {
    const controller = new AbortController();
    api.listResources(controller.signal).then(setLibrary).catch((ex) => {
      if (!controller.signal.aborted) setError(ex.message);
    });
    return () => controller.abort();
  }, [refresh]);
  const index = useMemo(() => Object.values(library?.resources ?? {})
    .sort((a, b) => a.id.localeCompare(b.id))
    .map((item) => ({ item, text: JSON.stringify(item).toLowerCase() })), [library]);
  function reload() {
    setLibrary(undefined);
    setError('');
    jump();
    setRefresh((n) => n + 1);
  }
  function jump(id?: string, pkg = '') {
    setSelected(id);
    setFilter({ pkg, type: '', tag: '', query: '' });
  }
  if (!library) return <div className="empty-state">{error || '正在加载资源库…'} {error &&
    <button className="btn" onClick={reload}><RefreshCw size={14} /> 重试</button>}</div>;

  const { resources, packages, manifests, references, referenced_by } = library;
  const terms = filter.query.toLowerCase().trim().split(/\s+/);
  const matches = index.filter(({ item, text }) => (!filter.pkg || item.id.startsWith(filter.pkg + '.'))
    && (!filter.type || item.type === filter.type) && (!filter.tag || item.metadata?.tags?.includes(filter.tag))
    && terms.every((word) => text.includes(word)));
  const current = matches.find(({ item }) => item.id === selected)?.item ?? matches[0]?.item;
  const pkg = filter.pkg || current?.id.split('.')[0] || Object.keys(manifests)[0];
  const info = packages[pkg];
  const schemas = customSchemas(visibleResources(library, pkg));
  const source = manifests[pkg]?.data?.resources.find((item) => item.id === current?.id);
  const type = [current?.id, current?.type, filter.type].find((key) => key && schemas[key]) ?? Object.keys(schemas)[0];
  const filters = [
    ['pkg', '全部包', Object.keys(manifests)],
    ['type', '全部类型', [...new Set(index.map(({ item }) => item.type))].sort()],
    ['tag', '全部标签', [...new Set(index.flatMap(({ item }) => item.metadata?.tags ?? []))].sort()],
  ] as const;
  function links(title: string, ids: string[] = []) {
    return <div className="chip-list">
      <span className="muted">{title} ({ids.length})</span>
      {ids.map((id) => resources[id]
        ? <button key={id} className="btn btn-sm mono" onClick={() => jump(id)}>{id}<ArrowUpRight size={13} /></button>
        : <span key={id} className="mono">{id}</span>)}
    </div>;
  }
  return <div className="workspace resources-workspace">
    <aside className="sidebar">
      <div className="sidebar-header">
        <div className="list-item-row">
          <strong>资源库 · {matches.length} / {index.length}</strong>
          <div className="toolbar-right">
            <button className="btn btn-sm" title="清除筛选" onClick={() => jump()}><FilterX size={14} /></button>
            <button className="btn btn-sm" title="刷新资源库" onClick={reload}><RefreshCw size={14} /></button>
          </div>
        </div>
        <input type="search" className="input" aria-label="搜索资源" placeholder="搜索 ID、名称或内容" value={filter.query}
          onChange={(e) => { setFilter({ ...filter, query: e.target.value }); setSelected(undefined); }} />
        {filters.map(([key, label, options]) => <select key={key} className="select" aria-label={label} value={filter[key]}
          onChange={(e) => { setFilter({ ...filter, [key]: e.target.value }); setSelected(undefined); }}>
          <option value="">{label}</option>
          {options.map((value) => <option key={value}>{value}</option>)}
        </select>)}
      </div>
      <div className="sidebar-list">
        {matches.map(({ item }) => <button key={item.id} className={`list-item ${item === current ? 'active' : ''}`}
          onClick={() => setSelected(item.id)}>
          <strong>{item.metadata?.name || item.id}</strong>
          {item.metadata?.name && <small className="mono">{item.id}</small>}
          <span className="list-item-sub">{item.type}</span>
        </button>)}
      </div>
    </aside>
    <main className="main-pane">
      <div className="page-container">
        {!library.validation.valid && <ValidationBanner status={library.validation} />}
        {pkg && (
          <div className="toolbar">
            <div className="toolbar-left">
              <strong>{pkg}</strong>
              {info && <span className="badge badge-info" title={info.digest}>{info.version}</span>}
              <span className="muted">依赖</span>
              {Object.entries(info?.requires ?? {}).map(([name, version]) =>
                <button className="btn btn-sm" key={name} disabled={!manifests[name]} onClick={() => jump(undefined, name)}>
                  {name} {version}<ArrowUpRight size={13} />
                </button>)}
              {info && !Object.keys(info.requires).length && '无'}
            </div>
            <div className="toolbar-right">
              <CatalogTools library={library} />
              <button className="btn" onClick={() => setTarget({ mode: 'source', pkg })}><FileCode2 size={14} /> 源清单</button>
              <button className="btn btn-primary" disabled={!type} title={type ? undefined : '本包和直接依赖中没有自定义类型'}
                onClick={() => setTarget({ mode: 'create', pkg, initial: newResource(pkg, type, schemas[type]) })}>
                <Plus size={14} /> 新建资源
              </button>
            </div>
          </div>
        )}
        {current ? <>
          <div className="toolbar-left">
            <strong className="mono">{current.id}</strong>
            <span className="badge badge-accent">{current.type}</span>
            {source && schemas[source.type] && <button className="btn btn-sm"
              onClick={() => setTarget({ mode: 'edit', pkg, initial: source })}><Pencil size={13} /> 编辑资源</button>}
          </div>
          {current.metadata?.description && <span>{current.metadata.description}</span>}
          {!!current.metadata?.tags?.length && <div className="chip-list">
            {current.metadata.tags.map((tag) => <span className="chip" key={tag}>{tag}</span>)}
          </div>}
          {source?.extends && links('继承', [source.extends])}
          {links('直接引用', references[current.id])}
          {links('被引用', referenced_by[current.id])}
          <pre className="json-pre">{JSON.stringify(current, null, 2)}</pre>
        </> : <div className="empty-state">{pkg ? '无匹配资源' : '资源库为空'}</div>}
      </div>
    </main>
    {target && <ResourceEditor target={target} library={library} schemas={schemas} onClose={() => setTarget(undefined)}
      onSaved={(next, id) => {
        setLibrary(next);
        setTarget(undefined);
        jump(id ?? current?.id, pkg);
        onNotify('资源包已保存');
      }} />}
  </div>;
}
