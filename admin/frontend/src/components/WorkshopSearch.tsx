import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Plus, RefreshCw, Search } from 'lucide-react';
import { api } from '../api';
import type { WorkshopProfiles, WorkshopSearch } from '../types';
import { parseRoot } from '../workshop';

export function packageSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
}

export function SearchPackages({ source, sources, roots, onChange }: {
  source: string;
  sources: WorkshopProfiles['sources'];
  roots: string[];
  onChange: (next: string[]) => void;
}) {
  const [alias, setAlias] = useState(source);
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<WorkshopSearch>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const active = useRef<AbortController>();
  useEffect(() => () => active.current?.abort(), []);

  function reset() {
    active.current?.abort();
    setBusy(false);
    setResults(undefined);
    setError('');
  }

  async function search(cursor = '') {
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError('');
    if (!cursor) setResults(undefined);
    try {
      const page = await api.workshopSearch(alias, query.trim(), cursor, controller.signal);
      if (controller.signal.aborted) return;
      setResults(cursor && results ? { ...page, items: [...results.items, ...page.items] } : page);
    } catch (ex) {
      if (!controller.signal.aborted) setError((ex as Error).message);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="workshop-stack">
    {sources.length > 1 && <div className="field">
      <label htmlFor="search-source">搜索源</label>
      <select id="search-source" className="select" value={alias} onChange={(e) => { reset(); setAlias(e.target.value); }}>
        {sources.map((s) => <option key={s.name} value={s.name}>{s.name} · {s.url}</option>)}
      </select>
    </div>}
    <form className="toolbar-left workshop-search" onSubmit={(e) => { e.preventDefault(); if (!busy) search(); }}>
      <input className="input" type="search" placeholder="搜索资源包或整合包" aria-label="搜索资源包"
        value={query} onChange={(e) => { reset(); setQuery(e.target.value); }} />
      <button className="btn" disabled={busy}><Search size={14} />{busy ? '搜索中…' : '搜索'}</button>
    </form>
    {results?.items.map((item) => {
      const name = `${item.namespace}/${item.id}`;
      const root = `${alias === source ? '' : `${alias}:`}${name}@${item.version}`;
      const index = roots.findIndex((r) => parseRoot(r, source)?.name === name);
      const current = index < 0 ? undefined : parseRoot(roots[index], source);
      const added = current?.source === alias && current.version === item.version;
      return <div key={root} className="workshop-row">
        <div className="field">
          <strong className="mono">{root}</strong>
          <div className="list-item-sub">
            {item.kind === 'bundle' ? <span className="badge badge-accent">整合包</span> : '资源包'}
            {item.license} · {item.rating} · {packageSize(item.size)}
          </div>
          {item.description && <span>{item.description}</span>}
        </div>
        <button type="button" className="btn btn-sm" disabled={added} onClick={() => {
          onChange(index < 0 ? [...roots, root] : roots.map((r, i) => i === index ? root : r));
        }}>
          {added ? <><Check size={13} />已加入</> : !current ? <><Plus size={13} />加入根包</>
            : <><RefreshCw size={13} />{current.source === alias ? '替换版本' : '替换来源'}</>}
        </button>
      </div>;
    })}
    {results && !results.items.length && <div className="empty-state">未找到资源包</div>}
    {error && <div role="alert" className="alert alert-error">{error}</div>}
    {results?.next_cursor && <div><button type="button" className="btn btn-sm" disabled={busy}
      onClick={() => search(results.next_cursor!)}><ChevronDown size={14} />加载更多</button></div>}
  </section>;
}
