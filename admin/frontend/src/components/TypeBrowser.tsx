import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpRight, FilterX } from 'lucide-react';
import type { SaveNodeSummary, TypeEntry, TypeReflection } from '../types';

const kinds: Record<TypeEntry['kind'], string> = {
  type: '类型', property: '属性', component: '组件', node: '节点', edge: '边', struct: '结构体',
  capability: '能力', archetype: '原型',
};

export function TypeBrowser({ reflection, nodes, head, pinned, onSelectNode }: {
  reflection?: TypeReflection;
  nodes: SaveNodeSummary[];
  head: number;
  pinned?: number;
  onSelectNode: (id?: number) => void;
}) {
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [capability, setCapability] = useState('');
  const [selected, setSelected] = useState<string>();
  const activeButton = useRef<HTMLButtonElement>(null);
  const entries = reflection?.entries;
  const index = useMemo(() => Object.entries(entries ?? {})
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([id, entry]) => ({
      id, entry, key: id.toLowerCase(), text: `${kinds[entry.kind] ?? entry.kind} ${JSON.stringify(entry)}`.toLowerCase(),
    })), [entries]);
  const categories = new Set(index.map(({ entry }) => entry.kind));
  if (kind) categories.add(kind);
  const capabilities = new Set(index.flatMap(({ entry }) => entry.capabilities));
  if (capability) capabilities.add(capability);
  const term = query.trim().toLowerCase();
  const rank = (key: string) => key === term ? 0 : key.includes(term) ? 1 : 2;
  const matches = index.filter(({ entry, key, text }) => (!kind || entry.kind === kind)
    && (!capability || entry.capabilities.includes(capability)) && (key.includes(term) || text.includes(term)));
  if (term) matches.sort((a, b) => rank(a.key) - rank(b.key));
  const id = selected ?? matches[0]?.id;
  const entry = id && entries && Object.hasOwn(entries, id) ? entries[id] : null;

  useEffect(() => {
    activeButton.current?.scrollIntoView({ block: 'nearest' });
  }, [id, entries]);

  function jump(target?: string) {
    setQuery('');
    setKind('');
    setCapability('');
    setSelected(target);
  }

  function references(label: string, ids: string[]) {
    return (
      <div className="chip-list">
        <span className="muted">{label} ({ids.length})</span>
        {ids.map((ref) => entries && Object.hasOwn(entries, ref) ? (
          <button key={ref} type="button" className="btn btn-sm mono" onClick={() => jump(ref)}>
            {ref} <ArrowUpRight size={13} />
          </button>
        ) : <span key={ref} className="mono">{ref}</span>)}
      </div>
    );
  }

  return (
    <section className="type-browser">
      <div className="toolbar">
        <select className="select" aria-label="节点历史" value={pinned ?? ''}
          onChange={(e) => onSelectNode(e.target.value === '' ? undefined : Number(e.target.value))}>
          <option value="">跟随分支头 #{head}</option>
          {pinned !== undefined && !nodes.some(n => n.id === pinned) &&
            <option value={pinned}>#{pinned} · 已选节点</option>}
          {nodes.map((node) => (
            <option key={node.id} value={node.id}>
              #{node.id} · 步 {node.step} {node.branches.join(', ')} {node.tags.map((t) => `@${t}`).join(' ')}
            </option>
          ))}
        </select>
        <small className="muted mono">{reflection ? `digest: ${reflection.digest}` : '正在读取节点…'}</small>
      </div>
      {reflection && <>
        <div className="toolbar-left">
          <input type="search" className="input" aria-label="搜索类型" placeholder="搜索 ID、定义、依赖或使用项"
            value={query} onChange={(e) => { setQuery(e.target.value); setSelected(undefined); }} />
          <select className="select" aria-label="条目类别" value={kind}
            onChange={(e) => { setKind(e.target.value); setSelected(undefined); }}>
            <option value="">全部类别</option>
            {[...categories].sort().map((key) => <option key={key} value={key}>{kinds[key] ?? key} ({key})</option>)}
          </select>
          <select className="select" aria-label="能力" value={capability}
            onChange={(e) => { setCapability(e.target.value); setSelected(undefined); }}>
            <option value="">全部能力</option>
            {[...capabilities].sort().map((cap) => <option key={cap}>{cap}</option>)}
          </select>
          <button type="button" className="btn" title="清除筛选" aria-label="清除筛选" onClick={() => jump()}>
            <FilterX size={15} />
          </button>
          <span className="muted">{matches.length} / {index.length}</span>
        </div>
        <div className="type-columns">
          <div className="type-list">
            {matches.map(({ id: key, entry: item }) => (
              <button type="button" key={key} className={`list-item ${key === id ? 'active' : ''}`}
                ref={key === id ? activeButton : null} aria-pressed={key === id} onClick={() => setSelected(key)}>
                <span className="mono">{key}</span>
                <span className="list-item-sub">{kinds[item.kind] ?? item.kind} · 依赖 {item.dependencies.length} · 使用 {item.usages.length}</span>
              </button>
            ))}
            {!matches.length && <div className="muted">{index.length ? '无匹配条目' : '此节点没有类型条目'}</div>}
          </div>
          {entry ? (
            <div className="type-detail" key={id}>
              <div className="toolbar-left">
                <strong className="mono">{id}</strong>
                <span className="badge badge-accent">{kinds[entry.kind] ?? entry.kind} ({entry.kind})</span>
              </div>
              <div className="chip-list">
                <span className="muted">能力</span>
                {entry.capabilities.length ? entry.capabilities.map((cap) => (
                  <span className="badge badge-info mono" key={cap}>{cap}</span>
                )) : '无'}
              </div>
              {references('依赖', entry.dependencies)}
              {references('使用', entry.usages)}
              <span className="muted">定义</span>
              <pre className="json-pre">{JSON.stringify(entry.definition, null, 2)}</pre>
            </div>
          ) : selected && <div className="muted">此节点没有条目 <span className="mono">{selected}</span></div>}
        </div>
      </>}
    </section>
  );
}
