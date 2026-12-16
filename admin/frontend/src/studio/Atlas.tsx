import { useEffect, useId, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode, type WheelEvent as ReactWheelEvent } from 'react';
import {
  ArrowLeftRight, ArrowRight, BookOpen, Box, ChevronLeft, ChevronRight, CircleUserRound, Eye, GitBranch,
  Landmark, Layers, LocateFixed, MapPin, Maximize2, Minimize2, Network as NetworkIcon, Package, RefreshCw,
  RotateCcw, Search, Share2, Tag, Users, Volume2, ZoomIn, ZoomOut,
} from 'lucide-react';
import { api, request } from '../api';
import type { SaveDetail, SaveNodeSummary } from '../types';
import {
  checkGraph, collectNeighborhood, computeFullLayout, computeGroupedLayout, displayLinks, doorLabel, entries,
  graphFocus, graphFor, graphUrl, linkCategory, nameOf, searchProjection, vertexCategory, vertexMatches,
  type AtlasProps, type GraphResponse, type GraphView, type LayoutMode, type Link, type LinkCategory, type Network,
  type Position, type RecordData, type Vertex, type VertexCategory,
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
  const { snapshot: s, view, onSelect, selection, preset } = props;
  const network = useMemo(() => {
    const graph = graphFor(s, view, props.topology);
    const allLinks = displayLinks(graph.links);
    const nodeTypes = preset?.nodeTypes?.length ? new Set(preset.nodeTypes) : null;
    const edgeTypes = preset?.edgeTypes?.length ? new Set(preset.edgeTypes) : null;
    if (!nodeTypes && !edgeTypes) return { ...graph, links: allLinks };
    const filteredLinks = allLinks.filter((l) => !edgeTypes || edgeTypes.has(l.type));
    const endpoints = new Set<string>();
    if (edgeTypes && filteredLinks.length) {
      for (const l of filteredLinks) {
        endpoints.add(l.source);
        endpoints.add(l.target);
      }
    }
    const vertices = new Map(
      [...graph.vertices.entries()].filter(([, v]) => (!nodeTypes || nodeTypes.has(v.type)) || endpoints.has(v.ref)),
    );
    const links = filteredLinks.filter((l) => vertices.has(l.source) && vertices.has(l.target));
    return { ...graph, vertices, links };
  }, [s, view, props.topology, preset]);
  const { vertices, links, residents } = network;
  const [filter, setFilter] = useState('');
  const [kind, setKind] = useState('');
  const [relation, setRelation] = useState('');
  const [onlyMatched, setOnlyMatched] = useState(false);
  const all = [...vertices.values()];
  const { focus, selectedLink } = graphFocus(network, selection, view);
  const visible = relation ? { ...network, links: links.filter(l => l.type === relation) } : network;
  const local = visible.links.filter(l => l.source === focus?.ref || l.target === focus?.ref);
  const keyword = filter.trim().toLowerCase();
  const hasFilter = Boolean(kind || keyword);
  const options = all.filter(v => vertexMatches(v, kind, keyword));
  const matchedRefs = useMemo(() => hasFilter ? new Set(options.map(v => v.ref)) : undefined, [hasFilter, options]);
  const choose = (ref: string) => {
    const v = vertices.get(ref);
    if (!v) return;
    if (filter && !vertexMatches(v, '', keyword)) setFilter('');
    if (kind && v.type !== kind) setKind('');
    onSelect(v.selection);
  };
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
      <select className="select" aria-label="图中心" value={hasFilter ? '' : focus?.ref ?? ''} onChange={e => choose(e.target.value)}>
        {(hasFilter || !focus) && <option value="" disabled>{hasFilter ? `${options.length} 个匹配` : '选择图中心'}</option>}
        {options.map(v => <option key={v.ref} value={v.ref}>{v.label} · {v.ref}</option>)}
      </select>
    </div>
    {hasFilter && <div className="at-row at-matchbar">
      <span className="at-muted">匹配 {options.length} / {all.length} 个节点</span>
      <button type="button" className="btn btn-sm" aria-pressed={onlyMatched} onClick={() => setOnlyMatched(!onlyMatched)}>
        {onlyMatched ? '显示全图高亮' : '仅看匹配节点'}
      </button>
      {!!options.length && (!focus || !matchedRefs?.has(focus.ref)) && <button type="button" className="btn btn-sm" onClick={() => choose(options[0].ref)}>
        聚焦首个匹配
      </button>}
      <button type="button" className="btn btn-sm" onClick={() => { setFilter(''); setKind(''); setOnlyMatched(false); }}>清除筛选</button>
      {options.slice(0, 6).map(v => <button key={v.ref} type="button" className="btn btn-sm at-chip"
        aria-pressed={v === focus} onClick={() => choose(v.ref)}>{v.label}</button>)}
    </div>}
    {!focus ? <Empty>{all.length ? '所选对象不在当前图中' : `当前基线没有${view === '地图' ? '场景' : '图节点'}`}</Empty> : <>
    <Diagram view={view} network={visible} focus={focus} selected={selectedLink} choose={choose} onSelect={onSelect}
      matchedRefs={matchedRefs} isolateMatches={hasFilter && onlyMatched} />
    <FocusDetails snapshot={s} network={network} focus={focus} selectedLink={selectedLink} residents={residents}
      links={local} choose={choose} onSelect={onSelect} />
    <Connections key={JSON.stringify([focus.ref, relation, selection])} network={network} links={local} focusRef={focus.ref}
      choose={choose} selected={selectedLink} onSelect={onSelect} />
    {view !== '关系' && <QueryPanel {...props} network={network} focus={focus} choose={choose} />}
    </>}
  </>;
}

type DiagramProps = {
  network: Network; choose: (ref: string) => void; onSelect: AtlasProps['onSelect']; selected?: Link;
};

const iconOf: Record<VertexCategory, typeof Box> = {
  character: CircleUserRound, scene: MapPin, item: Package, facility: Landmark, event: BookOpen, node: Box, other: Box,
};

const arcColors: Record<LinkCategory | 'active' | 'off', string> = {
  active: 'var(--accent)', off: 'var(--danger)', passage: 'var(--ok)', hierarchy: '#34d399',
  location: '#60a5fa', possession: '#f59e0b', feeling: '#f472b6', gaze: '#38bdf8', event: '#a78bfa', custom: 'var(--info)',
};

const layoutModes: { id: LayoutMode; label: string; icon: typeof Share2 }[] = [
  { id: 'focus', label: '中心辐射', icon: LocateFixed },
  { id: 'full', label: '全局拓扑', icon: Share2 },
  { id: 'grouped', label: '分类分层', icon: Layers },
];

function linkPath(a: Position, b: Position, lane: number, count: number, directed: boolean) {
  if (a === b) {
    const rx = 34 + lane * 11;
    const ry = 56 + lane * 14;
    return `M${a.x - 16} ${a.y - 24} Q${a.x - rx} ${a.y - ry} ${a.x} ${a.y - ry} Q${a.x + rx} ${a.y - ry} ${a.x + 16} ${a.y - 24}`;
  }
  // Shift the whole line, keeping both ends under the node cards and the arrow collinear.
  const dx = b.x - a.x, dy = b.y - a.y;
  const spacing = Math.min(16, 40 / Math.max(1, count - 1));
  const offset = (lane - (count - 1) / 2) * spacing / (Math.hypot(dx, dy) || 1);
  const x = a.x - dy * offset, y = a.y + dx * offset;
  const mid = directed ? `L${x + dx / 2} ${y + dy / 2}` : '';
  return `M${x} ${y}${mid}L${x + dx} ${y + dy}`;
}

function linkLabelPos(a: Position, b: Position, lane: number, count: number): Position {
  if (a === b) return { x: a.x, y: a.y - (58 + lane * 14) };
  const dx = b.x - a.x, dy = b.y - a.y;
  const dist = Math.hypot(dx, dy) || 1;
  const spacing = Math.min(16, 40 / Math.max(1, count - 1));
  const offset = (lane - (count - 1) / 2) * spacing / dist;
  const x = a.x - dy * offset + dx / 2;
  const y = a.y + dx * offset + dy / 2;
  const along = count > 1 ? Math.max(-24, Math.min(24, (lane - (count - 1) / 2) * 18)) : 0;
  return { x: x + (dx / dist) * along, y: y + (dy / dist) * along };
}

function shortLabel(text: string, max = 14) {
  return text.length > max ? text.slice(0, max - 1) + '…' : text;
}

function Diagram({
  view, network, focus, selected, choose, onSelect, matchedRefs, isolateMatches,
}: DiagramProps & { view: GraphView; focus: Vertex; matchedRefs?: Set<string>; isolateMatches?: boolean }) {
  const canvas = useRef<HTMLDivElement>(null);
  const marker = useId().replaceAll(':', '');
  const [width, setWidth] = useState(400);
  const [page, setPage] = useState(0);
  const [mode, setMode] = useState<LayoutMode>('focus');
  const [hops, setHops] = useState<1 | 2>(1);
  const [showLabels, setShowLabels] = useState(true);
  const [expanded, setExpanded] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState<Position>({ x: 0, y: 0 });
  const [offsets, setOffsets] = useState<Record<string, Position>>({});
  const dragRef = useRef<{
    kind: 'pan' | 'node'; ref?: string; startX: number; startY: number; origX: number; origY: number; moved: boolean;
  } | null>(null);
  const suppressClick = useRef(false);

  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(canvas.current!);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    setPage(0);
  }, [focus.ref]);

  const { vertices, links } = network;
  const allVertices = useMemo(() => [...vertices.values()], [vertices]);
  const poolVertices = useMemo(() => {
    if (!isolateMatches || !matchedRefs) return allVertices;
    return allVertices.filter(v => matchedRefs.has(v.ref));
  }, [allVertices, isolateMatches, matchedRefs]);
  const poolSet = useMemo(() => new Set(poolVertices.map(v => v.ref)), [poolVertices]);
  const poolLinks = useMemo(() => links.filter(l => poolSet.has(l.source) && poolSet.has(l.target)), [links, poolSet]);
  const anchor = poolSet.has(focus.ref) ? focus : poolVertices[0];

  const size = width >= 580 ? 8 : 6;
  const neighbors = useMemo(() => {
    const set = new Set<string>();
    if (!anchor) return set;
    for (const l of poolLinks) {
      if (l.source === anchor.ref) set.add(l.target);
      if (l.target === anchor.ref) set.add(l.source);
    }
    set.delete(anchor.ref);
    return set;
  }, [poolLinks, anchor]);
  const overview = mode === 'focus' && hops === 1 && poolVertices.length <= size + 1;

  const layout = useMemo(() => {
    const minH = expanded ? 520 : 344;
    if (!anchor) {
      return {
        points: new Map<string, Position>(),
        bounds: { width, height: 220 },
        cardWidth: Math.min(148, width * 0.275),
        pages: 0,
        current: 0,
        groups: [] as { label: string; x: number }[],
      };
    }
    if (mode === 'focus' && hops === 1) {
      const ring = new Set(neighbors);
      if (overview) for (const v of poolVertices) if (v.ref !== anchor.ref) ring.add(v.ref);
      const pages = Math.ceil(ring.size / size);
      const current = Math.max(0, Math.min(page, pages - 1));
      const refs = [...ring].slice(current * size, (current + 1) * size);
      const baseH = refs.length <= 2 && width > 370 ? 176 : refs.length <= 4 ? 248 : 344;
      const height = expanded ? Math.max(460, baseH) : baseH;
      const cardWidth = Math.min(148, width * 0.275);
      const cx = width / 2, cy = height / 2;
      const points = new Map([[anchor.ref, { x: cx, y: cy }]]);
      refs.forEach((ref, i) => {
        const count = refs.length;
        const angle = 2 * Math.PI * i / count + (count <= 2 && width > 370 || count === 8 ? 0 : -Math.PI / 2);
        points.set(ref, { x: cx + Math.cos(angle) * (cx - cardWidth / 2 - 9), y: cy + Math.sin(angle) * (cy - 38) });
      });
      return { points, bounds: { width, height }, cardWidth, pages, current, groups: [] as { label: string; x: number }[] };
    }
    if (mode === 'focus' && hops === 2) {
      const twoHop = collectNeighborhood(poolLinks, anchor.ref, 2);
      const subVertices = poolVertices.filter(v => twoHop.has(v.ref));
      const subLinks = poolLinks.filter(l => twoHop.has(l.source) && twoHop.has(l.target));
      const res = computeFullLayout(subVertices, subLinks, anchor.ref, width, minH);
      return { ...res, pages: 0, current: 0, groups: [] as { label: string; x: number }[] };
    }
    if (mode === 'grouped') {
      const res = computeGroupedLayout(poolVertices, poolLinks, width, minH, view);
      return { ...res, pages: 0, current: 0 };
    }
    const res = computeFullLayout(poolVertices, poolLinks, anchor.ref, width, minH);
    return { ...res, pages: 0, current: 0, groups: [] as { label: string; x: number }[] };
  }, [anchor, mode, hops, neighbors, overview, poolVertices, poolLinks, size, page, width, expanded, view]);

  const viewHeight = mode === 'focus' && hops === 1 ? layout.bounds.height : expanded ? 520 : Math.min(440, Math.max(300, layout.bounds.height));

  const fitView = (nextBounds = layout.bounds, nextH = viewHeight) => {
    if (mode === 'focus' && hops === 1) {
      setZoom(1);
      setPan({ x: 0, y: 0 });
      return;
    }
    const z = Math.max(0.35, Math.min(1, width / nextBounds.width, nextH / nextBounds.height));
    const tx = (width - nextBounds.width * z) / 2;
    const ty = (nextH - nextBounds.height * z) / 2;
    setZoom(Number(z.toFixed(3)));
    setPan({ x: Math.round(tx), y: Math.round(ty) });
  };

  useEffect(() => {
    setOffsets({});
    fitView(layout.bounds, viewHeight);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, hops, view, width, expanded, isolateMatches, poolVertices.length]);

  const points = useMemo(() => {
    const merged = new Map<string, Position>();
    for (const [ref, pt] of layout.points) {
      const off = offsets[ref];
      merged.set(ref, off ? { x: pt.x + off.x, y: pt.y + off.y } : pt);
    }
    return merged;
  }, [layout.points, offsets]);

  const shown = poolLinks.filter(l => points.has(l.source) && points.has(l.target));
  const lanes = new Map<string, Link[]>();
  for (const link of shown) {
    const pair = JSON.stringify([link.source, link.target].sort());
    if (!lanes.has(pair)) lanes.set(pair, []);
    lanes.get(pair)!.push(link);
  }
  const hasManualOffsets = Object.keys(offsets).length > 0;
  const transformed = zoom !== 1 || pan.x !== 0 || pan.y !== 0;
  const showAllLabels = showLabels && (mode === 'focus' && hops === 1 || shown.length <= 36);

  function startPan(e: ReactPointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    if ((e.target as HTMLElement).closest('.at-vertex, .at-hit')) return;
    dragRef.current = { kind: 'pan', startX: e.clientX, startY: e.clientY, origX: pan.x, origY: pan.y, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function startNodeDrag(e: ReactPointerEvent<HTMLButtonElement>, ref: string) {
    if (e.button !== 0) return;
    e.stopPropagation();
    const cur = offsets[ref] ?? { x: 0, y: 0 };
    dragRef.current = { kind: 'node', ref, startX: e.clientX, startY: e.clientY, origX: cur.x, origY: cur.y, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function onPointerMove(e: ReactPointerEvent<HTMLElement>) {
    const d = dragRef.current;
    if (!d) return;
    const dx = e.clientX - d.startX, dy = e.clientY - d.startY;
    if (!d.moved && Math.hypot(dx, dy) < 4) return;
    d.moved = true;
    if (d.kind === 'pan') {
      setPan({ x: d.origX + dx, y: d.origY + dy });
    } else if (d.ref) {
      setOffsets(prev => ({ ...prev, [d.ref!]: { x: d.origX + dx / zoom, y: d.origY + dy / zoom } }));
    }
  }
  function onPointerEnd(e: ReactPointerEvent<HTMLElement>) {
    const d = dragRef.current;
    if (!d) return;
    if (d.moved && d.kind === 'node') suppressClick.current = true;
    dragRef.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
  }
  function onWheel(e: ReactWheelEvent<HTMLDivElement>) {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    const rect = canvas.current?.getBoundingClientRect();
    if (!rect) return;
    const factor = e.deltaY < 0 ? 1.12 : 0.89;
    const nextZoom = Math.max(0.35, Math.min(2.2, Number((zoom * factor).toFixed(3))));
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const ratio = nextZoom / zoom;
    setPan({ x: mx - (mx - pan.x) * ratio, y: my - (my - pan.y) * ratio });
    setZoom(nextZoom);
  }
  function zoomStep(factor: number) {
    const nextZoom = Math.max(0.35, Math.min(2.2, Number((zoom * factor).toFixed(2))));
    const cx = width / 2, cy = viewHeight / 2;
    const ratio = nextZoom / zoom;
    setPan({ x: cx - (cx - pan.x) * ratio, y: cy - (cy - pan.y) * ratio });
    setZoom(nextZoom);
  }

  return <div className="at-plot">
    <div className="at-row at-toolbar">
      <div className="at-seg" role="group" aria-label="图布局">
        {layoutModes.map(({ id, label, icon: Icon }) => (
          <button key={id} type="button" className="btn btn-sm" aria-pressed={mode === id} onClick={() => setMode(id)}>
            <Icon size={13} />{label}
          </button>
        ))}
      </div>
      {mode === 'focus' && !overview && <div className="at-seg" role="group" aria-label="邻域深度">
        <button type="button" className="btn btn-sm" aria-pressed={hops === 1} onClick={() => setHops(1)}>1跳</button>
        <button type="button" className="btn btn-sm" aria-pressed={hops === 2} onClick={() => setHops(2)}>2跳</button>
      </div>}
      <button type="button" className="btn btn-sm" aria-pressed={showLabels} onClick={() => setShowLabels(!showLabels)} title="切换画布连线文字标签">
        <Tag size={13} />边标签
      </button>
      <div className="at-row at-end at-zoom">
        <button type="button" className="btn btn-sm" title="缩小" onClick={() => zoomStep(0.85)}><ZoomOut size={13} /></button>
        <button type="button" className="btn btn-sm" title="适应画布" onClick={() => fitView()}>{Math.round(zoom * 100)}%</button>
        <button type="button" className="btn btn-sm" title="放大" onClick={() => zoomStep(1.18)}><ZoomIn size={13} /></button>
        {hasManualOffsets && <button type="button" className="btn btn-sm" title="重置节点拖拽" onClick={() => setOffsets({})}><RotateCcw size={13} /></button>}
        <button type="button" className="btn btn-sm" title={expanded ? '收起画布' : '展开画布'} onClick={() => setExpanded(!expanded)}>
          {expanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
        </button>
      </div>
    </div>
    {!points.size ? <Empty>没有符合当前筛选的节点</Empty> : <div ref={canvas} className="at-canvas"
      style={{ height: viewHeight }} data-pannable="true"
      onPointerDown={startPan} onPointerMove={onPointerMove} onPointerUp={onPointerEnd} onPointerCancel={onPointerEnd}
      onWheel={onWheel}>
      <div className="at-stage" style={{
        width: layout.bounds.width,
        height: layout.bounds.height,
        transform: transformed ? `translate(${pan.x}px, ${pan.y}px) scale(${zoom})` : undefined,
      }}>
        {mode === 'grouped' && layout.groups.map(g => (
          <div key={g.label} className="at-col-title" style={{ left: g.x, width: layout.cardWidth }}>{g.label}</div>
        ))}
        <svg width={layout.bounds.width} height={layout.bounds.height} aria-hidden="true">
          <defs>
            {entries(arcColors).map(([key, color]) => (
              <marker key={key} id={`${marker}-${key}`} viewBox="0 0 8 8" refX="4" refY="4" markerWidth="6" markerHeight="6" orient="auto">
                <path d="M0 0L8 4L0 8Z" fill={color} />
              </marker>
            ))}
          </defs>
          {[...lanes].map(([pair, group]) => group.map((l, i) => {
            const a = points.get(l.source)!, b = points.get(l.target)!;
            const lane = l.source > l.target ? group.length - 1 - i : i;
            const d = linkPath(a, b, lane, group.length, !l.bidirectional);
            const cat = linkCategory(l);
            const isSelected = l === selected;
            const tone: keyof typeof arcColors = isSelected ? 'active' : !l.enabled ? 'off' : cat;
            const isDimmed = Boolean(matchedRefs && !matchedRefs.has(l.source) && !matchedRefs.has(l.target) && !isSelected);
            const labelPos = linkLabelPos(a, b, lane, group.length);
            const showThisLabel = showAllLabels || isSelected || l.source === anchor?.ref || l.target === anchor?.ref;
            return <g key={`${pair}:${i}`} className="at-arc" data-active={isSelected} data-off={!l.enabled}
              data-door={l.passage} data-kind={cat} data-dim={isDimmed || undefined}>
              <title>{`${l.label} · ${l.ref || l.type}`}</title>
              <path d={d} markerMid={l.bidirectional ? undefined : `url(#${marker}-${tone})`} />
              {l.selection && <path className="at-hit" d={d} onClick={() => onSelect(l.selection!)} />}
              {showThisLabel && l.label && <text className="at-arc-label" x={labelPos.x} y={labelPos.y}>{shortLabel(l.label)}</text>}
            </g>;
          }))}
        </svg>
        {[...points].map(([ref, { x, y }]) => {
          const v = vertices.get(ref)!;
          const cat = vertexCategory(v);
          const Icon = iconOf[cat];
          const isMatched = matchedRefs ? matchedRefs.has(ref) : false;
          const isDimmed = Boolean(matchedRefs && !isMatched && v !== focus);
          return <button key={ref} className="at-vertex" aria-pressed={v === focus}
            data-kind={cat} data-match={isMatched || undefined} data-dim={isDimmed || undefined}
            title={`${v.label} · ${ref}\n${v.detail}`}
            style={{ left: x, top: y, width: layout.cardWidth }}
            onPointerDown={e => startNodeDrag(e, ref)}
            onClick={() => {
              if (suppressClick.current) { suppressClick.current = false; return; }
              choose(ref);
            }}>
            <span><Icon size={13} />{v.label}</span><small>{v.detail}</small>
          </button>;
        })}
      </div>
    </div>}
    <div className="at-row at-legend">
      <span>{mode === 'full' ? `全局 ${points.size} 节点` : mode === 'grouped' ? `分层 ${points.size} 节点`
        : hops === 2 ? `2跳邻域 ${points.size} 节点` : overview ? '全图' : `直接相邻 ${neighbors.size}`}</span>
      {view === '世界图' && <>
        <span className="at-dot" data-kind="scene">场景</span>
        <span className="at-dot" data-kind="character">人物</span>
        <span className="at-dot" data-kind="item">物品</span>
        <span className="at-dot" data-kind="event">事件</span>
        <span className="at-dot" data-kind="node">图节点</span>
      </>}
      {shown.some(l => l.bidirectional) && <span className="at-open">双向通道</span>}
      {shown.some(l => !l.enabled) && <span className="at-closed">停用</span>}
      {shown.some(l => !l.bidirectional) && <span><ArrowRight size={14} /> 有向连接</span>}
      <span className="at-muted">拖拽节点或画布 · Ctrl+滚轮缩放</span>
      <Pages page={layout.current} pages={layout.pages} change={setPage} />
    </div>
  </div>;
}

function FocusDetails({ snapshot: s, network, focus, selectedLink, residents, links, choose, onSelect }: {
  snapshot: RecordData; network: Network; focus: Vertex; selectedLink?: Link;
  residents: Map<string, string[]>; links: Link[]; choose: (ref: string) => void; onSelect: AtlasProps['onSelect'];
}) {
  const [group, id] = focus.selection;
  const people = residents.get(id) ?? [];
  const graph = s.graph;
  const rawObject = focus.path.reduce((obj: any, key: string) => (obj != null ? obj[key] : undefined), s);
  const outCount = links.filter(l => l.source === focus.ref).length;
  const inCount = links.filter(l => l.target === focus.ref).length;
  const person = group === 'characters' ? s.characters?.[id] : undefined;
  const scene = group === 'scenes' ? s.scenes?.[id] : undefined;
  const item = group === 'items' ? s.items?.[id] : undefined;
  const event = group === 'graph.events' ? graph?.events?.[id] : undefined;
  const gnode = group === 'graph.nodes' ? graph?.nodes?.[id] : undefined;
  const facilityOwner = group === 'facilities' ? focus.path[1] : undefined;
  const selectedData = selectedLink?.selection?.[0] === 'passages' ? s.passages?.[selectedLink.selection[1]]
    : selectedLink?.selection?.[0] === 'relationships' ? s.relationships?.[selectedLink.selection[1]]
      : selectedLink?.selection?.[0] === 'graph.edges' ? graph?.edges?.[selectedLink.selection[1]] : undefined;
  const jumpRef = (ref: string, fallbackSelection?: [string, string]) => {
    if (network.vertices.has(ref)) return choose(ref);
    if (fallbackSelection) onSelect(fallbackSelection);
  };
  return <div className="at-stack at-focus-card">
    <div className="at-row">
      <strong>{focus.label}</strong>
      <code>{focus.ref}</code>
      <span className="badge badge-muted" data-kind={vertexCategory(focus)}>{focus.kind}</span>
      <code>{focus.type}</code>
      <span className="at-end at-muted">出 {outCount} · 入 {inCount}</span>
    </div>
    {person && <div className="at-row at-meta">
      {s.controlled_id === id && <span className="badge badge-accent">受控角色</span>}
      {person.spatial?.scene && <button type="button" className="btn btn-sm"
        onClick={() => jumpRef(`scene:${person.spatial.scene}`, ['scenes', person.spatial.scene])}>
        <MapPin size={13} />所在：{s.scenes?.[person.spatial.scene]?.name || person.spatial.scene}
      </button>}
      {person.spatial?.pose && <span className="at-muted">姿态：{String(person.spatial.pose)}</span>}
      {person.gaze && <button type="button" className="btn btn-sm"
        onClick={() => jumpRef(`character:${person.gaze}`, ['characters', person.gaze])}>
        注视：{nameOf(s.characters?.[person.gaze], person.gaze)}
      </button>}
      {Array.isArray(person.inventory) && person.inventory.map((itemId: string) => (
        <button key={itemId} type="button" className="btn btn-sm" onClick={() => jumpRef(`item:${itemId}`, ['items', itemId])}>
          <Package size={13} />{s.items?.[itemId]?.name || itemId}
        </button>
      ))}
    </div>}
    {scene && <>
      <div className="at-row at-meta">
        {scene.parent && <button type="button" className="btn btn-sm"
          onClick={() => jumpRef(`scene:${scene.parent}`, ['scenes', scene.parent])}>
          <MapPin size={13} />上级：{s.scenes?.[scene.parent]?.name || scene.parent}
        </button>}
        {Object.keys(scene.facilities ?? {}).map(fkey => (
          <button key={fkey} type="button" className="btn btn-sm"
            onClick={() => jumpRef(`facility:${id}:${fkey}`, ['facilities', JSON.stringify([id, fkey])])}>
            <Landmark size={13} />{scene.facilities[fkey]?.name || (typeof scene.facilities[fkey] === 'string' ? scene.facilities[fkey] : fkey)}
          </button>
        ))}
      </div>
      {!!people.length && <div className="at-row">
        <Users size={15} />{people.map(who => <button key={who} className="btn btn-sm" onClick={() => onSelect(['characters', who])}>
          {nameOf(s.characters[who], who)}{s.controlled_id === who && ' · 受控'}</button>)}
      </div>}
    </>}
    {item && <div className="at-row at-meta">
      {item.location?.scene && <button type="button" className="btn btn-sm"
        onClick={() => jumpRef(`scene:${item.location.scene}`, ['scenes', item.location.scene])}>
        <MapPin size={13} />位置：{s.scenes?.[item.location.scene]?.name || item.location.scene}
      </button>}
      {item.location?.target && <button type="button" className="btn btn-sm"
        onClick={() => jumpRef(`item:${item.location.target}`, ['items', item.location.target])}>
        <Package size={13} />置于：{s.items?.[item.location.target]?.name || item.location.target}
      </button>}
      {item.description && <span className="at-muted">{String(item.description)}</span>}
    </div>}
    {facilityOwner && <div className="at-row at-meta">
      <button type="button" className="btn btn-sm" onClick={() => jumpRef(`scene:${facilityOwner}`, ['scenes', facilityOwner])}>
        <MapPin size={13} />所属场景：{s.scenes?.[facilityOwner]?.name || facilityOwner}
      </button>
      {typeof rawObject === 'object' && rawObject?.description && <span className="at-muted">{String(rawObject.description)}</span>}
    </div>}
    {event && <div className="at-stack at-meta">
      <div className="at-row">
        {Array.isArray(event.participants) && event.participants.map((who: string) => (
          <button key={`p:${who}`} type="button" className="btn btn-sm" onClick={() => jumpRef(`character:${who}`, ['characters', who])}>
            参与 · {nameOf(s.characters?.[who], who)}
          </button>
        ))}
        {Array.isArray(event.witnesses) && event.witnesses.map((who: string) => (
          <button key={`w:${who}`} type="button" className="btn btn-sm" onClick={() => jumpRef(`character:${who}`, ['characters', who])}>
            目击 · {nameOf(s.characters?.[who], who)}
          </button>
        ))}
      </div>
      {event.perspectives && <div className="at-stack">
        {entries(event.perspectives).map(([who, text]) => (
          <div key={who} className="at-row"><span className="badge badge-accent">{nameOf(s.characters?.[who], who)}</span><span>{String(text)}</span></div>
        ))}
      </div>}
    </div>}
    {gnode && <div className="at-row at-meta">
      {entries(gnode.properties).map(([k, v]) => (
        <span key={k} className="badge badge-muted">{k}: {typeof v === 'object' ? JSON.stringify(v) : String(v)}</span>
      ))}
      {gnode.lifecycle?.kind && <span className="badge badge-info">生命周期 · {String(gnode.lifecycle.kind)}</span>}
    </div>}
    {selectedLink && <div className="at-stack at-selected-link">
      <div className="at-row">
        <span className="badge badge-accent">选中连接</span>
        <strong>{network.vertices.get(selectedLink.source)?.label ?? selectedLink.source}</strong>
        {selectedLink.bidirectional ? <ArrowLeftRight size={14} /> : <ArrowRight size={14} />}
        <strong>{network.vertices.get(selectedLink.target)?.label ?? selectedLink.target}</strong>
        <code>{selectedLink.type}</code>
        <span className={`badge ${selectedLink.enabled ? 'badge-info' : 'badge-muted'}`}>
          {selectedLink.passage ? `门状态：${doorLabel(selectedLink.passage)}` : selectedLink.enabled ? '启用' : '已停用'}
        </span>
      </div>
      {selectedData && <details><summary>连接完整字段</summary><Data value={selectedData} /></details>}
    </div>}
    {rawObject != null && <details><summary>节点完整字段 JSON</summary><Data value={rawObject} /></details>}
  </div>;
}

function Connections({ links, network, focusRef, selected, choose, onSelect }: DiagramProps & { links: Link[]; focusRef: string }) {
  const [dir, setDir] = useState<'all' | 'out' | 'in'>('all');
  const filtered = dir === 'all' ? links : dir === 'out' ? links.filter(l => l.source === focusRef) : links.filter(l => l.target === focusRef);
  const [page, setPage] = useState(() => selected ? Math.max(0, Math.floor(filtered.indexOf(selected) / 8)) : 0);
  if (!links.length) return <Empty>暂无直接连接</Empty>;
  const safePage = Math.max(0, Math.min(page, Math.max(0, Math.ceil(filtered.length / 8) - 1)));
  return <div>
    {links.length > 4 && <div className="at-row at-conn-bar">
      <span className="at-muted">连接列表 ({filtered.length})</span>
      <div className="at-seg">
        {([['all', '全部'], ['out', '出边'], ['in', '入边']] as const).map(([key, label]) => (
          <button key={key} type="button" className="btn btn-sm" aria-pressed={dir === key}
            onClick={() => { setDir(key); setPage(0); }}>{label}</button>
        ))}
      </div>
    </div>}
    {filtered.slice(safePage * 8, safePage * 8 + 8).map((l, i) => {
      const entry = (ref: string) => <button className="at-text" title={ref} onClick={() => choose(ref)}>{network.vertices.get(ref)!.label}</button>;
      const label = <>{!l.enabled && '停用 · '}{l.label}</>;
      return <div key={i} className="at-link" data-active={selected === l} data-kind={linkCategory(l)}>
        {entry(l.source)}{l.bidirectional ? <ArrowLeftRight size={14} aria-label="双向通道" /> : <ArrowRight size={14} />}{entry(l.target)}
        {l.selection ? <button className="btn btn-sm" title={l.ref || l.selection[1]} onClick={() => onSelect(l.selection!)}>{label}</button> : <span>{label}</span>}
      </div>;
    })}
    <Pages page={safePage} pages={Math.ceil(filtered.length / 8)} change={setPage} />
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
    {rows.slice(page * 10, page * 10 + 10).map(({ ref, label, text }, i) => {
      const target = network.vertices.get(ref);
      return <div className="at-row" key={i}>
        <span className="badge badge-info">{label}</span>
        {target ? <button className="at-text" title={ref} onClick={() => choose(ref)}>{target.label}</button> : <code>{ref}</code>}
        {target && target.label !== ref && <code>{ref}</code>}
        <span>{text}</span>
      </div>;
    })}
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
