import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  ArrowLeftRight, ArrowRight, BookOpen, Box, ChevronLeft, ChevronRight, Eye, GitBranch,
  MapPin, Network as NetworkIcon, RefreshCw, Search, Users, Volume2,
} from 'lucide-react';
import { api, request } from '../api';
import type { SaveDetail, SaveNodeSummary } from '../types';
import {
  checkGraph, displayLinks, doorLabel, entries, graphFocus, graphFor, graphUrl, nameOf, searchProjection,
  type AtlasProps, type GraphResponse, type GraphView, type Link, type Network, type RecordData, type Vertex,
} from './atlasGraph';
import './atlas.css';

export function Atlas(props: AtlasProps) {
  const { view, base, node } = props;
  return <div className="atlas" key={JSON.stringify([props.save, props.branch, base, node, view, props.version, props.regenerate])}>
    {view === '视角' ? <Perspectives perceptions={props.perceptions} /> : view === '时间线' ? <Timeline {...props} />
      : <GraphPanel key={props.catalog?.format === 'studio/1' ? 'server' : 'legacy'} {...props} view={view} />}
  </div>;
}

function Empty({ children }: { children: ReactNode }) {
  return <div className="at-empty">{children}</div>;
}

function Pages({ page, pages, change }: { page: number; pages: number; change: (page: number) => void }) {
  if (pages <= 1) return null;
  return <span className="at-row at-pages">
    <button className="btn btn-sm" title="上一页" disabled={!page} onClick={() => change(page - 1)}><ChevronLeft size={15} /></button>
    {page + 1} / {pages}
    <button className="btn btn-sm" title="下一页" disabled={page + 1 === pages} onClick={() => change(page + 1)}><ChevronRight size={15} /></button>
  </span>;
}

function Data({ value }: { value: unknown }) {
  return <pre className="at-data">{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre>;
}

function Picker({ label, options, value, onChange }: {
  label: string; options: Vertex[]; value: string; onChange: (ref: string) => void;
}) {
  return <select className="select" aria-label={label} value={value} onChange={e => onChange(e.target.value)}>
    {!options.length && <option value="">无可选节点</option>}
    {options.map(v => <option key={v.ref} value={v.ref}>{v.label} · {v.ref}</option>)}
  </select>;
}

type GraphProps = AtlasProps & { view: GraphView };

function GraphPanel(props: GraphProps) {
  const { version, node } = props;
  const url = graphUrl(props);
  const [graph, setGraph] = useState<GraphResponse>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    const { signal } = controller;
    request<GraphResponse>(url, { signal }).then(data => {
      if (!signal.aborted) setGraph(checkGraph(data, version, node));
    }).catch(err => { if (!signal.aborted) setError(String(err)); });
    return () => controller.abort();
  }, [url, version, node, retry]);
  if (error) return <div className="alert alert-error at-row">无法读取世界图：{error}
    <button className="btn btn-sm" onClick={() => { setError(''); setRetry(retry + 1); }}><RefreshCw size={14} />重试</button>
  </div>;
  if (url && !graph) return <Empty>读取世界图…</Empty>;
  return <GraphContent {...props} topology={graph} />;
}

function GraphContent(props: GraphProps & { topology?: GraphResponse }) {
  const { snapshot: s, view, onSelect, selection } = props;
  const network = useMemo(() => {
    const graph = graphFor(s, view, props.topology);
    return { ...graph, links: displayLinks(graph.links) };
  }, [s, view, props.topology]);
  const { vertices, links, residents } = network;
  const [filter, setFilter] = useState('');
  const [kind, setKind] = useState('');
  const [relation, setRelation] = useState('');
  const all = [...vertices.values()];
  const { focus, selectedLink } = graphFocus(network, selection, view);
  const visible = relation ? { ...network, links: links.filter(l => l.type === relation) } : network;
  const local = visible.links.filter(l => l.source === focus?.ref || l.target === focus?.ref);
  const keyword = filter.trim().toLowerCase();
  const options = all.filter(v => (!kind || v.type === kind) &&
    [v.ref, v.label, v.kind, v.type, v.detail, ...v.path].join(' ').toLowerCase().includes(keyword));
  const choose = (ref: string) => {
    const v = vertices.get(ref);
    if (!v) return;
    setFilter('');
    setKind('');
    onSelect(v.selection);
  };
  const people = focus ? residents.get(focus.selection[1]) ?? [] : [];
  const graph = s.graph;
  const fact = focus?.selection[0] === 'graph.nodes' ? graph?.nodes?.[focus.selection[1]]
    : focus?.selection[0] === 'graph.events' ? graph?.events?.[focus.selection[1]] : null;
  const passages = new Set(links.filter(l => l.type === 'core.Passage').map(l => l.selection?.[1] ?? l.ref ?? l));
  return <>
    <div className="at-row">
      {view === '地图' ? <MapPin size={16} /> : view === '关系' ? <Users size={16} /> : <NetworkIcon size={16} />}
      <strong>{view === '地图' ? `${all.length} 个场景` : view === '关系' ? `${all.length} 位人物` : `${all.length} 个节点`}</strong>
      <span className="at-muted">{view === '地图' ? `${passages.size} 条通道` : `${visible.links.length} 条${view === '关系' ? '有向关系' : '连接'}`}</span>
      <span className="at-end at-muted">#{props.node} · {props.topology ? '已提交基线' : '兼容视图，连接由快照推算'} · 草稿未入图</span>
    </div>
    <div className="at-row at-filter">
      {view === '世界图' && <select className="select" aria-label="节点类型" value={kind} onChange={e => setKind(e.target.value)}>
        <option value="">全部节点类型</option>
        {[...new Map(all.map(v => [v.type, v.kind]))].map(([type, label]) =>
          <option key={type} value={type}>{label === type ? type : `${label} · ${type}`}</option>)}
      </select>}
      {view === '世界图' && <select className="select" aria-label="连接类型" value={relation} onChange={e => setRelation(e.target.value)}>
        <option value="">全部连接类型</option>
        {[...new Set(links.map(l => l.type))].map(type => <option key={type}>{type}</option>)}
      </select>}
      <input className="input" type="search" aria-label="查找节点" placeholder="名称、ID 或类型" value={filter} onChange={e => setFilter(e.target.value)} />
      <select className="select" aria-label="图中心" value={filter || kind ? '' : focus?.ref ?? ''} onChange={e => choose(e.target.value)}>
        {(filter || kind || !focus) && <option value="" disabled>{filter || kind ? `${options.length} 个匹配` : '选择图中心'}</option>}
        {options.map(v => <option key={v.ref} value={v.ref}>{v.label} · {v.ref}</option>)}
      </select>
    </div>
    {!focus ? <Empty>{all.length ? '所选对象不在当前图中' : `当前基线没有${view === '地图' ? '场景' : '图节点'}`}</Empty> : <>
    <Diagram key={focus.ref} network={visible} focus={focus} selected={selectedLink} choose={choose} onSelect={onSelect} />
    <div className="at-stack">
      <div className="at-row"><strong>{focus.label}</strong><code>{focus.ref}</code><span className="badge badge-muted">{focus.kind}</span><code>{focus.type}</code></div>
      {focus.kind === '场景' && !!people.length && <div className="at-row">
        <Users size={15} />{people.map(who => <button key={who} className="btn btn-sm" onClick={() => onSelect(['characters', who])}>
          {nameOf(s.characters[who], who)}{s.controlled_id === who && ' · 受控'}</button>)}
      </div>}
      {fact && <Data value={fact} />}
      {selectedLink?.selection?.[0] === 'graph.edges' && <Data value={graph?.edges?.[selectedLink.selection[1]]} />}
      <Connections key={JSON.stringify([focus.ref, relation, selection])} network={network} links={local} choose={choose} selected={selectedLink} onSelect={onSelect} />
    </div>
    {view !== '关系' && <QueryPanel {...props} network={network} focus={focus} choose={choose} />}
    </>}
  </>;
}

type DiagramProps = {
  network: Network; choose: (ref: string) => void; onSelect: AtlasProps['onSelect']; selected?: Link;
};

type Position = { x: number; y: number };

function linkPath(a: Position, b: Position, lane: number, count: number, directed: boolean) {
  if (a === b) {
    const radius = 36 + lane * 9;
    return `M${a.x} ${a.y} q-${radius} -${radius} 0 -${radius} q${radius} 0 0 ${radius}`;
  }
  // Shift the whole line, keeping both ends under the node cards and the arrow collinear.
  const dx = b.x - a.x, dy = b.y - a.y;
  const spacing = Math.min(16, 40 / Math.max(1, count - 1));
  const offset = (lane - (count - 1) / 2) * spacing / (Math.hypot(dx, dy) || 1);
  const x = a.x - dy * offset, y = a.y + dx * offset;
  const mid = directed ? `L${x + dx / 2} ${y + dy / 2}` : '';
  return `M${x} ${y}${mid}L${x + dx} ${y + dy}`;
}

function Diagram({ network, focus, selected, choose, onSelect }: DiagramProps & { focus: Vertex }) {
  const canvas = useRef<HTMLDivElement>(null);
  const marker = useId().replaceAll(':', '');
  const [width, setWidth] = useState(400);
  const [page, setPage] = useState(0);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(canvas.current!);
    return () => observer.disconnect();
  }, []);
  const { vertices, links } = network;
  const neighbors = new Set<string>();
  for (const l of links) {
    if (l.source === focus.ref) neighbors.add(l.target);
    if (l.target === focus.ref) neighbors.add(l.source);
  }
  neighbors.delete(focus.ref);
  const size = width >= 580 ? 8 : 6;
  const overview = vertices.size <= size + 1;
  if (overview) for (const ref of vertices.keys()) if (ref !== focus.ref) neighbors.add(ref);
  const pages = Math.ceil(neighbors.size / size);
  const current = Math.max(0, Math.min(page, pages - 1));
  const refs = [...neighbors].slice(current * size, (current + 1) * size);
  const height = refs.length <= 2 && width > 370 ? 176 : refs.length <= 4 ? 248 : 344;
  const w = Math.min(148, width * 0.275);
  const cx = width / 2, cy = height / 2;
  const points = new Map([[focus.ref, { x: cx, y: cy }]]);
  refs.forEach((ref, i) => {
    const count = refs.length;
    const angle = 2 * Math.PI * i / count + (count <= 2 && width > 370 || count === 8 ? 0 : -Math.PI / 2);
    points.set(ref, { x: cx + Math.cos(angle) * (cx - w / 2 - 9), y: cy + Math.sin(angle) * (cy - 38) });
  });
  const shown = links.filter(l => points.has(l.source) && points.has(l.target));
  const lanes = new Map<string, Link[]>();
  for (const link of shown) {
    const pair = JSON.stringify([link.source, link.target].sort());
    if (!lanes.has(pair)) lanes.set(pair, []);
    lanes.get(pair)!.push(link);
  }
  return <div className="at-plot">
    <div ref={canvas} className="at-canvas" style={{ height }}>
      <svg width="100%" height={height} aria-hidden="true">
        <defs><marker id={marker} viewBox="0 0 8 8" refX="4" refY="4" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 0L8 4L0 8Z" fill="var(--info)" />
        </marker></defs>
        {[...lanes].map(([pair, group]) => group.map((l, i) => {
          const a = points.get(l.source)!, b = points.get(l.target)!;
          const lane = l.source > l.target ? group.length - 1 - i : i;
          const d = linkPath(a, b, lane, group.length, !l.bidirectional);
          return <g key={`${pair}:${i}`} className="at-arc" data-active={l === selected} data-off={!l.enabled} data-door={l.passage}>
            <title>{l.label} · {l.ref || l.type}</title>
            <path d={d} markerMid={l.bidirectional ? undefined : `url(#${marker})`} />
            {l.selection && <path className="at-hit" d={d} onClick={() => onSelect(l.selection!)} />}
          </g>;
        }))}
      </svg>
      {[...points].map(([ref, { x, y }]) => {
        const v = vertices.get(ref)!;
        const Icon = v.kind === '人物' ? Users : v.kind === '场景' ? MapPin : v.kind === '事件' ? BookOpen : Box;
        return <button key={ref} className="at-vertex" aria-pressed={v === focus} title={`${v.label} · ${ref}\n${v.detail}`}
          style={{ left: x, top: y, width: w }} onClick={() => choose(ref)}>
          <span><Icon size={13} />{v.label}</span><small>{v.detail}</small>
        </button>;
      })}
    </div>
    <div className="at-row at-legend">
      <span>{overview ? '全图' : `直接相邻 ${neighbors.size}`}</span>
      {shown.some(l => l.bidirectional) && <span className="at-open">双向通道</span>}
      {shown.some(l => !l.enabled) && <span className="at-closed">停用</span>}
      {shown.some(l => !l.bidirectional) && <span><ArrowRight size={14} /> 有向连接</span>}
      <Pages page={current} pages={pages} change={setPage} />
    </div>
  </div>;
}

function Connections({ links, network, selected, choose, onSelect }: DiagramProps & { links: Link[] }) {
  const [page, setPage] = useState(() => selected ? Math.max(0, Math.floor(links.indexOf(selected) / 8)) : 0);
  if (!links.length) return <Empty>暂无直接连接</Empty>;
  return <div>
    {links.slice(page * 8, page * 8 + 8).map((l, i) => {
      const entry = (ref: string) => <button className="at-text" title={ref} onClick={() => choose(ref)}>{network.vertices.get(ref)!.label}</button>;
      const label = <>{!l.enabled && '停用 · '}{l.label}</>;
      return <div key={i} className="at-link" data-active={selected === l}>
        {entry(l.source)}{l.bidirectional ? <ArrowLeftRight size={14} aria-label="双向通道" /> : <ArrowRight size={14} />}{entry(l.target)}
        {l.selection ? <button className="btn btn-sm" title={l.ref || l.selection[1]} onClick={() => onSelect(l.selection!)}>{label}</button> : <span>{label}</span>}
      </div>;
    })}
    <Pages page={page} pages={Math.ceil(links.length / 8)} change={setPage} />
  </div>;
}

const queries = {
  path: '路径', neighbors: '邻接', memories: '记忆', properties: '属性', parts: '部件', effects: '规则命中', outcomes: '变换结果',
};
const projections = { sound: '声音传播', smell: '气味传播', movement: '移动路径' };
type Query = keyof typeof queries;

function QueryPanel({ network, focus, view, snapshot, base, node, choose }: GraphProps & {
  network: Network; focus: Vertex; choose: (ref: string) => void;
}) {
  const [query, setQuery] = useState<Query>(view === '地图' ? 'path' : 'neighbors');
  const [projection, setProjection] = useState(view === '地图' ? 'sound' : 'all');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const path = query === 'path';
  const projected = path || query === 'neighbors';
  const spatial = projected && Object.hasOwn(projections, projection);
  const options = [...network.vertices.values()].filter(v => spatial ? v.kind === '场景' : query !== 'memories' || v.kind === '人物');
  const source = options.find(v => v.ref === from)?.ref ?? options.find(v => v === focus)?.ref ?? options[0]?.ref ?? '';
  const target = options.find(v => v.ref === to)?.ref ?? options.find(v => v.ref !== source)?.ref ?? source;
  const args = ['--node', String(node), query];
  if (query === 'memories') args.push(network.vertices.get(source)?.selection[1] ?? '', '--limit', '50');
  else if (query === 'outcomes') args.push('--ref', source);
  else if (query !== 'effects') args.push(source);
  if (path) args.push(target);
  if (projected) args.push('--projection', projection);
  return <section className="at-stack at-section">
    <div className="at-row"><Search size={15} /><strong>图查询</strong><span className="at-muted">存档节点 #{node}</span></div>
    <div className="at-row at-controls">
      <select aria-label="查询类型" className="select" value={query} onChange={e => {
        const next = e.target.value as Query;
        setQuery(next);
        setFrom(''); setTo('');
        if (next === 'path' && projection === 'all') setProjection('sound');
        if (next === 'neighbors') setProjection('all');
      }}>
        {entries(queries).filter(([k]) => view !== '地图' || k !== 'memories').map(([k, label]) => <option key={k} value={k}>{label}</option>)}
      </select>
      {projected && <select className="select" aria-label="投影" value={projection} onChange={e => setProjection(e.target.value)}>
        {!path && <option value="all">全部连接</option>}
        {entries(projections).map(([k, label]) => <option value={k} key={k}>{label}</option>)}
        {view === '世界图' && Object.keys(snapshot.graph?.projections ?? {}).map(k => <option key={k}>{k}</option>)}
      </select>}
    </div>
    {query !== 'effects' && <div className="at-row at-controls">
      <Picker label="起点" value={source} options={options} onChange={setFrom} />
      {path && <><button className="btn" title="交换起终点" onClick={() => { setFrom(target); setTo(source); }}><ArrowLeftRight size={15} /></button>
        <Picker label="终点" value={target} options={options} onChange={setTo} /></>}
    </div>}
    <QueryResult key={JSON.stringify(args)} base={base} args={args} enabled={!!source || query === 'effects'} network={network} choose={choose} />
  </section>;
}

function QueryResult({ base, args, enabled, network, choose }: {
  base: string; args: string[]; enabled: boolean; network: Network; choose: (ref: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<{ data?: any; text: string }>();
  const pending = useRef<AbortController>();
  useEffect(() => () => pending.current?.abort(), []);
  async function run() {
    pending.current?.abort();
    const controller = pending.current = new AbortController();
    const { signal } = controller;
    setBusy(true); setError(''); setResult(undefined);
    try {
      const res = await request<{ data?: any; text: string }>(`${base}/query`, {
        method: 'POST', signal, body: JSON.stringify({ command: 'graph', args, structured: true }),
      });
      if (!signal.aborted) setResult(res);
    } catch (err) {
      if (!signal.aborted) setError(String(err));
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }
  const data = result?.data;
  const route: string[] | undefined = data?.path;
  return <div className="at-stack" aria-live="polite">
    <div className="at-row">
      <button className="btn btn-primary" disabled={busy || !enabled} onClick={run}><Search size={14} />{busy ? '查询中…' : '查询'}</button>
      {args[2] === 'path' && ['sound', 'smell'].includes(args.at(-1)!) && <span className="at-muted">传播路径 · 不含环境源范围限制</span>}
    </div>
    {error && <div className="alert alert-error">{error}</div>}
    {Array.isArray(route) ? route.length ? <>
      <div className="at-row">
        {route.map((ref, i) => <span key={i} className="at-row">{i > 0 && <ArrowRight size={14} />}
          <button className="at-text" onClick={() => choose(ref)} title={ref}>{network.vertices.get(ref)?.label ?? ref}</button>
        </span>)}
      </div>
      <div className="at-row"><span>代价 {data.cost}</span><span className="at-end">剩余强度 {+(data.intensity * 100).toFixed(2)}%</span></div>
      <meter min={0} max={1} value={data.intensity} aria-label="剩余强度" />
    </> : <Empty>此投影下不可达</Empty> : result && <QueryRows query={args[2]} data={data ?? result.text} network={network} choose={choose} />}
  </div>;
}

function QueryRows({ query, data, network, choose }: Pick<DiagramProps, 'network' | 'choose'> & { query: string; data: any }) {
  const [page, setPage] = useState(0);
  const rows: { ref: string; label: string; text: string }[] = [];
  if (query === 'neighbors' && Array.isArray(data.incoming) && Array.isArray(data.outgoing)) {
    for (const edge of [...data.outgoing, ...data.incoming]) {
      const text = [edge.type, edge.door && doorLabel(edge.door), edge.enabled === false && '停用',
        edge.cost != null && `代价 ${edge.cost}`, edge.transmittance != null && `透过率 ${+(edge.transmittance * 100).toFixed(2)}%`];
      rows.push({ ref: edge.target ?? edge.source, label: edge.target ? '出' : '入', text: text.filter(Boolean).join(' · ') });
    }
  } else if (query === 'memories' && Array.isArray(data)) {
    return <Memories records={data} />;
  } else if (query === 'effects' && Array.isArray(data)) {
    for (const effect of data) {
      rows.push({ ref: effect.target, label: effect.rule, text: effect.message ?? `${effect.field} · ${effect.per_minute}/分` });
    }
  } else return <Data value={data} />;
  return <>
    <div className="at-row at-muted">{rows.length} 条结果<Pages page={page} pages={Math.ceil(rows.length / 10)} change={setPage} /></div>
    {rows.slice(page * 10, page * 10 + 10).map(({ ref, label, text }, i) => <div className="at-row" key={i}>
      <span className="badge badge-info">{label}</span>
      {network.vertices.has(ref) ? <button className="at-text" onClick={() => choose(ref)}>{ref}</button> : <code>{ref}</code>}
      <span>{text}</span>
    </div>)}
    <details><summary>原始数据</summary><Data value={data} /></details>
  </>;
}

function Perspectives({ perceptions }: Pick<AtlasProps, 'perceptions'>) {
  const people = Object.keys(perceptions);
  const [observer, setObserver] = useState(() => people.find(id => perceptions[id]?.evolution) ?? people[0]);
  const who = people.includes(observer) ? observer : people[0];
  if (!who) return <Empty>暂无观察者</Empty>;
  return <>
    <div className="at-row at-controls"><Eye size={16} /><strong>观察者</strong>
      <select className="select" aria-label="观察者" value={who} onChange={e => setObserver(e.target.value)}>
        {people.map(id => <option value={id} key={id}>{id}</option>)}
      </select>
    </div>
    {perceptions[who] ? <Projection key={who} local={perceptions[who]} /> : <Empty>暂无感知记录</Empty>}
  </>;
}

function Projection({ local }: { local: RecordData }) {
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const hits = useMemo(() => searchProjection(local, query), [local, query]);
  const { sources, cognition, observer, error, ...room } = local;
  return <>
    <div className="at-row at-controls"><Search size={15} />
      <input className="input" type="search" aria-label="搜索当前视角" placeholder="搜索当前视角" value={query}
        onChange={e => { setQuery(e.target.value); setPage(0); }} />
    </div>
    {query.trim() ? <section className="at-stack" aria-live="polite">
      <div className="at-row at-muted">当前视角 · {hits.length} 个匹配<Pages page={page} pages={Math.ceil(hits.length / 12)} change={setPage} /></div>
      {hits.slice(page * 12, page * 12 + 12).map(({ path, value }) => <div className="at-result" key={JSON.stringify(path)}>
        <code>{path.join(' / ')}</code><Data value={value} />
      </div>)}
    </section> : <>
      {error && <div className="alert alert-error"><Data value={error} /></div>}
      {!!Object.keys(room).length && <Room title={observer ? `本地 · ${observer}` : '本地'} room={room} />}
      {entries(sources).map(([source, feed]) => <Room key={source} title={`授权来源 · ${source}`} room={feed} />)}
      {cognition && <Cognition data={cognition} />}
    </>}
  </>;
}

function Cognition({ data }: { data: RecordData }) {
  const { memories, scope, ...extra } = data;
  return <>
    {Array.isArray(memories) ? <Memories records={memories} scope={scope} />
      : <section className="at-section"><strong>主观认知</strong><Data value={{ memories, scope }} /></section>}
    <OtherFields fields={extra} />
  </>;
}

function OtherFields({ fields }: { fields: RecordData }) {
  const [open, setOpen] = useState(false);
  const keys = Object.keys(fields);
  if (!keys.length) return null;
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>其他感知字段 · {keys.length}</summary>{open && <Data value={fields} />}
  </details>;
}

const roomLabels: Record<string, string> = {
  environment: '环境', facilities: '设施', positions: '位置', locals: '当地信息', menu: '菜单',
  extensions: '扩展', statuses: '状态', signals: '信号',
};

function Exits({ exits, native }: { exits: RecordData; native: boolean }) {
  if (!entries(exits).length) return null;
  return <div className="at-row">出口{entries(exits).map(([dest, exit]) => {
    if (native && typeof exit?.door === 'string') {
      const { passage, door, ...extra } = exit;
      return <div key={dest} className="at-row"><span className="badge badge-muted">{dest} · {doorLabel(door)}</span>
        <code>{passage}</code><OtherFields fields={extra} /></div>;
    }
    return <div key={dest} className="at-row"><code>{dest}</code>{typeof exit === 'string' ? exit : <Data value={exit} />}</div>;
  })}</div>;
}

function Evolution({ data }: { data: RecordData }) {
  const { space, layer, actor, facet, position, name, exits, clock, clocks, actions, pending, inbox, ...extra } = data;
  return <div className="at-stack at-layer">
    <div className="at-row"><strong>世界层</strong><code>{layer}</code><span className="badge badge-muted">{space}</span>
      <span>当前形态</span><code>{facet}</code><code>{actor}</code></div>
    {(position || name) && <div className="at-row"><MapPin size={15} /><strong>{name}</strong><code>{position}</code></div>}
    <Exits exits={exits} native={false} />
    {(clock || entries(clocks).length > 0) && <div className="at-row">时钟 <code>{clock}</code>
      {entries(clocks).map(([key, value]) => <span key={key}>{key === clock ? '' : `${key} · `}{String(value)}</span>)}</div>}
    {!!entries(inbox).length && <div><strong>消息</strong><Data value={inbox} /></div>}
    {!!entries(pending).length && <div><strong>待决选择</strong><Data value={pending} /></div>}
    {Array.isArray(actions) && <div className="at-row">可用行动{actions.length ? actions.map(action =>
      <code className="badge badge-info" key={action}>{action}</code>) : ' · 无'}</div>}
    <OtherFields fields={extra} />
  </div>;
}

function Room({ room, title }: { room: RecordData; title: string }) {
  const { evolution, scene, name, exits, people, items, details, heard, smelled, ...rest } = room;
  const native = (evolution?.space ?? 'native') === 'native';
  const extra = Object.fromEntries(entries(rest).filter(([key]) => !Object.hasOwn(roomLabels, key)));
  return <section className="at-stack at-section">
    <div className="at-row"><span className="badge badge-info">{title}</span>
      {native && (scene || name) && <><MapPin size={15} /><strong>{name}</strong><code>{scene}</code></>}
    </div>
    {evolution && <Evolution data={native ? evolution : { position: scene, name, exits, ...evolution }} />}
    {entries(people).map(([id, pose]) => <div key={id} className="at-row"><Users size={14} /><code>{id}</code>{typeof pose === 'string' ? pose : <Data value={pose} />}</div>)}
    {entries(items).map(([id, label]) => <div key={id} className="at-row"><Box size={14} /><code>{id}</code>{typeof label === 'string' ? label : <Data value={label} />}</div>)}
    {entries(details).map(([key, text]) => <div key={key}>{typeof text === 'string' ? text : <Data value={text} />}</div>)}
    {heard?.map((text: string, i: number) => <div className="at-row" key={i}><Volume2 size={14} />听见 · {text}</div>)}
    {smelled?.map((text: string, i: number) => <div key={i}>闻到 · {text}</div>)}
    {native && <Exits exits={exits} native />}
    <div className="at-folds">{entries(roomLabels).map(([key, label]) => {
      const value = rest[key];
      if (value == null || (typeof value === 'object' && !Object.keys(value).length)) return null;
      return <details key={key} open={key === 'signals' || key === 'environment'}><summary>{label}</summary><Data value={value} /></details>;
    })}</div>
    <OtherFields fields={extra} />
  </section>;
}

function Memories({ records, scope }: { records: RecordData[]; scope?: RecordData }) {
  const memories = [...records].reverse();
  const [page, setPage] = useState(0);
  return <section className="at-stack at-section">
    <div className="at-row"><BookOpen size={15} /><strong>个人记忆</strong><span className="at-muted">{memories.length} 条</span>
      <Pages page={page} pages={Math.ceil(memories.length / 10)} change={setPage} /></div>
    {!memories.length && <Empty>暂无个人记忆</Empty>}
    {memories.slice(page * 10, page * 10 + 10).map(({ role, event, summary, ...extra }, i) => <div key={i} className="at-row">
      <span className="badge badge-accent">{role === 'core.Witnessed' ? '目击' : role === 'core.Participated' ? '参与' : role || '回忆'}</span>
      <code>{event}</code>
      <span>{summary}</span><OtherFields fields={extra} />
    </div>)}
    {!!entries(scope).length && <details><summary>主观认知</summary><Data value={scope} /></details>}
  </section>;
}

function Timeline({ save, node, branch }: AtlasProps) {
  const [detail, setDetail] = useState<SaveDetail>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [whole, setWhole] = useState(false);
  const [page, setPage] = useState(0);
  const [filter, setFilter] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    api.getSave(save, controller.signal).then(value => {
      if (!controller.signal.aborted) setDetail(value);
    }).catch(err => { if (!controller.signal.aborted) setError(String(err)); });
    return () => controller.abort();
  }, [save, retry]);
  if (error) return <div className="alert alert-error">{error}<button className="btn" onClick={() => setRetry(retry + 1)}>重试</button></div>;
  if (!detail) return <Empty>读取时间线…</Empty>;
  const index = new Map(detail.nodes.map(n => [n.id, n]));
  const ancestors = new Set<number>();
  let cursor = index.get(node);
  while (cursor && !ancestors.has(cursor.id)) {
    ancestors.add(cursor.id);
    cursor = cursor.parent_id == null ? undefined : index.get(cursor.parent_id);
  }
  const keyword = filter.trim().toLowerCase();
  const rows = (whole ? [...detail.nodes].sort((a, b) => b.id - a.id) : [...ancestors].map(id => index.get(id)!))
    .filter(n => [`#${n.id}`, n.input, n.narration_preview, n.location, n.time_label, ...n.tags, ...n.branches].join(' ').toLowerCase().includes(keyword));
  return <>
    <div className="at-row"><GitBranch size={16} /><strong>{branch}</strong><code>#{node}</code><span className="at-muted">{rows.length} 个节点</span>
      <Pages page={page} pages={Math.ceil(rows.length / 15)} change={setPage} /></div>
    <div className="at-row at-controls">
      <select className="select" aria-label="时间线范围" value={whole ? 'all' : 'line'} onChange={e => { setWhole(e.target.value === 'all'); setPage(0); }}>
        <option value="line">当前节点及祖先</option><option value="all">全部分支</option>
      </select>
      <input type="search" className="input" placeholder="搜索输入、摘要或标签" aria-label="搜索时间线" value={filter} onChange={e => { setFilter(e.target.value); setPage(0); }} />
    </div>
    {!rows.length && <Empty>没有匹配的历史节点</Empty>}
    <div>{rows.slice(page * 15, page * 15 + 15).map(row =>
      <HistoryRow key={row.id} row={row} current={row.id === node} save={save} />)}</div>
  </>;
}

function HistoryRow({ row, current, save }: { row: SaveNodeSummary; current: boolean; save: string }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState<string>();
  const [error, setError] = useState('');
  useEffect(() => {
    if (!open || text != null) return;
    const controller = new AbortController();
    setError('');
    request<{ narration_plain: string }>(`/saves/${encodeURIComponent(save)}/nodes/${row.id}`, { signal: controller.signal })
      .then(value => { if (!controller.signal.aborted) setText(value.narration_plain); })
      .catch(err => { if (!controller.signal.aborted) setError(String(err)); });
    return () => controller.abort();
  }, [open, row.id, save, text]);
  return <article className="at-history" aria-current={current ? 'step' : undefined}>
    <div className="at-row"><strong>#{row.id}</strong><span className="at-muted">{row.parent_id == null ? '起点' : `← #${row.parent_id}`} · 第 {row.step} 步</span>
      {row.branches.map(b => <span key={b} className="badge badge-info"><GitBranch size={12} />{b}</span>)}
      {row.tags.map(t => <span key={t} className="badge badge-accent">{t}</span>)}
    </div>
    <div className="at-muted">{row.time_label} {row.location}</div>
    {row.input && <div className="at-input">{row.input}</div>}
    <button className="at-text" aria-expanded={open} onClick={() => setOpen(!open)}><ChevronRight size={14} />{open ? '收起正文' : '查看正文'}</button>
    <div className="at-prose">{open ? error || (text == null ? '读取中…' : text || '无正文') : row.narration_preview}</div>
  </article>;
}
