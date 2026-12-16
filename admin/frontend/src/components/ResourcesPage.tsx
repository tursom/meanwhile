import { useEffect, useMemo, useState } from 'react';
import { ArrowUpRight, FileCode2, FilterX, PackagePlus, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useSession } from './Session';
import { api } from '../api';
import { customSchemas, newResource, packageName, visibleResources } from '../resourceForms';
import type { ResourceLibrary } from '../types';
import { ValidationBanner } from './FormPrimitives';
import { NewPackageDialog } from './NewPackageDialog';
import { ResourceEditor, type EditorTarget } from './ResourceEditor';
import { CopyId, DownloadManifest, PackageIdentity } from './ResourceIdentity';
import { CatalogTools } from './CatalogTools';

export function ResourcesPage({ revision, onNotify }: { revision: number; onNotify: (msg: string, type?: 'error') => void }) {
  const { config, me } = useSession();
  const [library, setLibrary] = useState<ResourceLibrary>();
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [target, setTarget] = useState<EditorTarget>();
  const [creating, setCreating] = useState(false);
  const [filter, setFilter] = useState({ pkg: '', type: '', tag: '', query: '' });
  const [selected, setSelected] = useState<string>();
  useEffect(() => {
    const controller = new AbortController();
    api.listResources(controller.signal).then(next => {
      setLibrary(next);
      setError('');
      setFilter(prev => prev.pkg && !next.manifests[prev.pkg] ? { ...prev, pkg: '' } : prev);
    }).catch((ex) => {
      if (!controller.signal.aborted) setError(ex.message);
    });
    return () => controller.abort();
  }, [refresh, revision]);
  const { packageText, index } = useMemo(() => {
    const manifests = Object.entries(library?.manifests ?? {});
    const packageText = Object.fromEntries(manifests.map(([id, { data }]) =>
      [id, [id, data?.name, data?.package_id, data?.version].join(' ').toLowerCase()]));
    const index = Object.values(library?.resources ?? {}).sort((a, b) => a.id.localeCompare(b.id))
      .map((item) => ({ item, pkg: item.id.split('.')[0], text: JSON.stringify(item).toLowerCase() }));
    return { packageText, index };
  }, [library]);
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
  const packageIds = Object.keys(manifests);
  const query = filter.query.toLowerCase().trim();
  const terms = query.split(/\s+/);
  const matches = index.filter(({ item, pkg, text }) => (!filter.pkg || pkg === filter.pkg)
    && (!filter.type || item.type === filter.type) && (!filter.tag || item.metadata?.tags?.includes(filter.tag))
    && terms.every((word) => text.includes(word) || packageText[pkg]?.includes(word)));
  const match = matches.find(({ item }) => item.id === selected) ?? matches[0];
  const current = match?.item;
  // A newly created or invalid manifest may have no resolved catalog entries.
  const emptyPackages = filter.type || filter.tag ? [] : packageIds.filter((id) => (!filter.pkg || filter.pkg === id)
    && (!packages[id] || !manifests[id].data?.resources.length) && terms.every((word) => packageText[id].includes(word)));
  const pkg = filter.pkg || match?.pkg || emptyPackages[0] || '';
  const info = packages[pkg];
  const manifest = manifests[pkg];
  const privatePackage = manifest?.origin === 'player';
  const editable = privatePackage || (me.role === 'admin' && config.features.includes('public_edit'));
  async function remove() {
    if (!library || !privatePackage || deleting || !confirm(`永久删除玩家包「${packageName(pkg, manifest)}」(${pkg})？已冻结的存档不受影响。`)) return;
    setDeleting(true);
    try {
      await api.deletePackage(pkg, library.revision);
      onNotify('玩家包已删除');
      reload();
    } catch (ex) { onNotify((ex as Error).message, 'error'); }
    finally { setDeleting(false); }
  }
  const source = manifest?.data?.resources.find((item) => item.id === current?.id);
  const dependencies = Object.entries(manifest?.data?.requires ?? info?.requires ?? {});
  const schemas = customSchemas(visibleResources(library, pkg));
  const type = [current?.id, current?.type, filter.type].find((key) => key && schemas[key]) ?? Object.keys(schemas)[0];
  const filters = [
    ['pkg', '全部包', packageIds],
    ['type', '全部类型', [...new Set(index.map(({ item }) => item.type))].sort()],
    ['tag', '全部标签', [...new Set(index.flatMap(({ item }) => item.metadata?.tags ?? []))].sort()],
  ] as const;
  function packageLabel(id: string) {
    const source = manifests[id];
    const name = packageName(id, source);
    return [source.origin === 'builtin' ? '内置' : '玩家', name, source.data?.version, name === id ? '' : id].filter(Boolean).join(' · ');
  }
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
        <button className="btn new-package" onClick={() => setCreating(true)}><PackagePlus size={15} /> 新建玩家包</button>
        <input type="search" className="input" aria-label="搜索资源" placeholder="搜索名称、ID、版本或内容" value={filter.query}
          onChange={(e) => { setFilter({ ...filter, query: e.target.value }); setSelected(undefined); }} />
        {filters.map(([key, label, options]) => <select key={key} className="select" aria-label={label} value={filter[key]}
          onChange={(e) => { setFilter({ ...filter, [key]: e.target.value }); setSelected(undefined); }}>
          <option value="">{label}</option>
          {options.map((value) => <option value={value} key={value}>{key === 'pkg' ? packageLabel(value) : value}</option>)}
        </select>)}
      </div>
      <div className="sidebar-list">
        {matches.map(({ item }) => <button key={item.id} className={`list-item ${item === current ? 'active' : ''}`}
          onClick={() => setSelected(item.id)}>
          <strong>{item.metadata?.name || item.id}</strong>
          {item.metadata?.name && <small className="mono">{item.id}</small>}
          <span className="list-item-sub">{item.type} · {item.resource_version}</span>
        </button>)}
        {emptyPackages.map((id) => <button key={id} className={`list-item ${id === pkg ? 'active' : ''}`}
          onClick={() => jump(undefined, id)}>
          <strong>{packageName(id, manifests[id])}</strong>
          <span className="list-item-sub">{manifests[id].data?.resources.length === 0 ? '空包' : '源清单'} · {id}</span>
        </button>)}
      </div>
    </aside>
    <main className="main-pane">
      <div className="page-container">
        {error && <div className="alert alert-error" role="alert">{error}</div>}
        {!library.validation.valid && <ValidationBanner status={library.validation} />}
        {manifest && (
          <div className="toolbar">
            <PackageIdentity id={pkg} manifest={manifest} />
            <div className="resource-dependencies">
              {manifest.data && <small className="muted">依赖 · {dependencies.length || '无'}</small>}
              {dependencies.map(([name, version]) => {
                const uuid = manifest.data?.dependency_ids?.[name];
                return <div key={name} className="toolbar-left">
                  <button className="btn btn-sm" disabled={!manifests[name]} onClick={() => jump(undefined, name)}>
                    {name} {version}<ArrowUpRight size={13} />
                  </button>
                  {uuid && <CopyId label="依赖 UUID" value={uuid} />}
                </div>;
              })}
            </div>
            <div className="toolbar-right">
              <CatalogTools library={library} />
              <DownloadManifest raw={manifest.raw} />
              <button className="btn" onClick={() => setTarget({ mode: 'source', pkg })}><FileCode2 size={14} /> 源清单</button>
              {privatePackage && <button className="btn btn-danger" disabled={deleting} onClick={remove}><Trash2 size={14} />删除玩家包</button>}
              <button className="btn btn-primary" disabled={!type || !editable} title={!editable ? '公共包只读' : type ? undefined : '本包和直接依赖中没有自定义类型'}
                onClick={() => setTarget({ mode: 'create', pkg, initial: newResource(pkg, type, schemas[type]) })}>
                <Plus size={14} /> 新建资源
              </button>
            </div>
          </div>
        )}
        {current ? <>
          <div className="resource-summary" key={current.id}>
            <div className="toolbar-left">
              <strong>{current.metadata?.name || current.id}</strong>
              <span className="badge badge-accent">{current.type}</span>
              <span className="badge badge-info">{current.resource_version}</span>
              {current.coexistence && <span className="badge badge-muted">{current.coexistence === 'parallel' ? '并存' : '单例'}</span>}
              {editable && source && schemas[source.type] && <button className="btn btn-sm"
                onClick={() => setTarget({ mode: 'edit', pkg, initial: source })}><Pencil size={13} /> 编辑资源</button>}
            </div>
            <CopyId label="资源运行时 ID" value={current.id} />
            <CopyId label="资源 UUID" value={current.resource_id} />
          </div>
          {current.metadata?.description && <span>{current.metadata.description}</span>}
          {!!current.metadata?.tags?.length && <div className="chip-list">
            {current.metadata.tags.map((tag) => <span className="chip" key={tag}>{tag}</span>)}
          </div>}
          {source?.extends && links('继承', [source.extends])}
          {links('直接引用', references[current.id])}
          {links('被引用', referenced_by[current.id])}
          <pre className="json-pre">{JSON.stringify(current, null, 2)}</pre>
        </> : <div className="empty-state">{!packageIds.length ? '资源库为空'
          : manifest?.data?.resources.length === 0 ? '包内暂无资源' : '无匹配资源'}</div>}
      </div>
    </main>
    {creating && <NewPackageDialog library={library} onClose={() => setCreating(false)}
      onRefresh={(next) => {
        setLibrary(next);
        if (filter.pkg && !next.manifests[filter.pkg]) jump();
      }}
      onCreated={(next, id) => {
        setLibrary(next);
        jump(undefined, id);
        setCreating(false);
        setTarget({ mode: 'source', pkg: id, created: true });
      }} />}
    {target && <ResourceEditor target={target} library={library} schemas={schemas} onClose={() => setTarget(undefined)}
      onSaved={(next, id) => {
        if (privatePackage) setLibrary(next);
        else setRefresh(n => n + 1); // Public writes return only the public catalog.
        setTarget(undefined);
        jump(id ?? current?.id, pkg);
        onNotify('资源包已保存');
      }} />}
  </div>;
}
