import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, ChevronDown, ChevronRight, Layers, Network, Search, SearchX } from 'lucide-react';
import type { components } from '../gen/api';
import {
  buildAtlas, categories, focusDefinition, groupDefinitions, searchDefinitions,
  type AtlasModel, type Definition, type Grouping, type Kind,
} from './atlasModel';
import './atlas.css';
import { AtlasGraph, KindIcon } from './AtlasGraph';
import { Inspector } from './Inspector';

export function Atlas({ schema }: { schema: components['schemas']['CompiledSummary'] }) {
  const model = useMemo(() => buildAtlas(schema), [schema]);
  return <Browser key={schema.pack_digest.join('-')} model={model} />;
}

interface Location {
  selected: string;
  kind: Kind | '';
  query: string;
}

const initial: Location = { selected: '', kind: '', query: '' };
const kinds = Object.keys(categories) as Kind[];

function Browser({ model }: { model: AtlasModel }) {
  const [location, setLocation] = useState(initial);
  const [history, setHistory] = useState<Location[]>([]);
  const [grouping, setGrouping] = useState<Grouping>('namespace');
  const { kind, query, selected } = location;
  const matches = useMemo(() => searchDefinitions(model.items, query, kind), [model, query, kind]);
  const focus = focusDefinition(model, matches, selected);
  const graph = useRef<HTMLDivElement>(null);

  function visit(next: Location) {
    if (focus) setHistory(previous => [...previous.slice(-49), { ...location, selected: focus.key }]);
    setLocation(next);
  }

  function choose(item: Definition) {
    if (item !== focus) visit({ ...(matches.includes(item) ? location : initial), selected: item.key });
    if (graph.current && graph.current.getBoundingClientRect().top > window.innerHeight * 0.6) {
      graph.current.scrollIntoView({ block: 'start' });
    }
  }

  function back() {
    const previous = history.at(-1);
    if (previous) {
      setLocation(previous);
      setHistory(history.slice(0, -1));
    }
  }

  return <section className="atlas" aria-label="蓝图图谱">
    <div className="atlas-header">
      <div className="atlas-title"><Network size={20} /><h2>蓝图图谱</h2><span>已编译 · 只读</span></div>
      <div className="atlas-filters" role="group" aria-label="筛选定义类别">
        <button type="button" aria-pressed={!kind} onClick={() => setLocation({ ...location, kind: '' })}>
          全部 <b>{model.items.length}</b>
        </button>
        {kinds.map(k => <button type="button" key={k} aria-pressed={k === kind} disabled={!model.counts[k]}
          onClick={() => setLocation({ ...location, kind: k })}>
          <KindIcon kind={k} />{categories[k]} <b>{model.counts[k]}</b>
        </button>)}
      </div>
    </div>
    {!model.items.length ? <div className="panel atlas-empty">当前蓝图还没有可查看的定义。</div> :
      <div className="atlas-layout">
        <div role="navigation" className="panel atlas-directory" aria-label="蓝图目录">
          <div className="atlas-search">
            <Search size={16} aria-hidden />
            <input type="search" aria-label="搜索蓝图定义" placeholder="名称、字段、参数或类型" value={query}
              onChange={e => setLocation({ ...location, query: e.target.value })} />
          </div>
          <div className="atlas-grouping">
            <span role="status">{matches.length} 项</span>
            <select aria-label="目录分组" value={grouping}
              onChange={e => setGrouping(e.target.value === 'kind' ? 'kind' : 'namespace')}>
              <option value="namespace">按命名空间</option><option value="kind">按类别</option>
            </select>
          </div>
          {focus && <Directory key={grouping} items={matches} grouping={grouping} active={focus} choose={choose} />}
        </div>
        {focus ? <>
          <div ref={graph} className="panel atlas-map">
            <div className="atlas-bar">
              <button type="button" disabled={!history.length} onClick={back} aria-label="返回上一个定义">
                <ArrowLeft size={15} />返回
              </button>
              <span>{model.links.length} 条组件依赖</span>
            </div>
            <AtlasGraph key={focus.key} model={model} item={focus} choose={choose}
              searchType={type => visit({ kind: '', selected: focus.key, query: type })} />
          </div>
          <Inspector key={focus.key} item={focus} />
        </> : <div className="panel atlas-empty">
          <SearchX size={28} /><strong>没有匹配的定义</strong>
          <button type="button" onClick={() => setLocation(initial)}>清除筛选</button>
        </div>}
      </div>}
  </section>;
}

function Directory({ items, grouping, active, choose }: {
  items: Definition[]; grouping: Grouping; active: Definition; choose: (item: Definition) => void;
}) {
  const groups = useMemo(() => groupDefinitions(items, grouping), [items, grouping]);
  const [closed, setClosed] = useState(new Set<string>());
  const tree = useRef<HTMLDivElement>(null);
  const current = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    setClosed(new Set());
  }, [items]);
  useEffect(() => {
    const group = grouping === 'kind' ? categories[active.kind] : active.namespace;
    setClosed(old => {
      if (!old.has(group)) return old;
      const next = new Set(old);
      next.delete(group);
      return next;
    });
  }, [active, grouping]);
  useEffect(() => {
    const list = tree.current;
    const button = current.current;
    if (!list || !button) return;
    const reveal = () => {
      const top = button.offsetTop;
      const header = button.parentElement?.firstElementChild?.clientHeight ?? 0;
      if (top < list.scrollTop + header || top + button.offsetHeight > list.scrollTop + list.clientHeight) {
        list.scrollTop = top - (list.clientHeight - button.offsetHeight - header) / 2;
      }
    };
    const observer = new ResizeObserver(reveal);
    observer.observe(list);
    return () => observer.disconnect();
  }, [active, closed, items]);

  function toggle(group: string) {
    const next = new Set(closed);
    if (next.has(group)) next.delete(group);
    else next.add(group);
    setClosed(next);
  }

  return <div className="atlas-tree" ref={tree}>
    {[...groups].map(([group, members]) => <div key={group}>
      <button type="button" className="atlas-group" aria-expanded={!closed.has(group)} onClick={() => toggle(group)}>
        <ChevronDown size={14} /><Layers size={14} /><span>{group}</span><small>{members.length}</small>
      </button>
      {!closed.has(group) && members.map(item => <button type="button" key={item.key} title={`${categories[item.kind]} · ${item.name}`}
        aria-label={`${categories[item.kind]} ${item.name}`}
        ref={active === item ? current : null} className="atlas-leaf" aria-pressed={active === item} onClick={() => choose(item)}>
        <KindIcon kind={item.kind} /><span>{grouping === 'kind' ? item.name : item.label}</span>
        {active === item && <ChevronRight size={14} />}
      </button>)}
    </div>)}
  </div>;
}
