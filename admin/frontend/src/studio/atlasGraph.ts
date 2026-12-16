import { selectionFor } from './objectIndex.ts';

export type RecordData = Record<string, any>;
export type Selection = [string, string];
export type GraphView = '地图' | '关系' | '世界图';
export type AtlasProps = {
  view: GraphView | '视角' | '时间线';
  base: string;
  snapshot: RecordData;
  perceptions: RecordData;
  selection: Selection;
  onSelect: (s: Selection) => void;
  save: string;
  branch: string;
  node: number;
  version: string;
  regenerate: boolean;
  catalog?: RecordData;
  preset?: { nodeTypes?: string[]; edgeTypes?: string[] };
};

type Point = { ref: string; type: string; path: string[] };
type Arc = { source: string; target: string; type: string; enabled: boolean; ref?: string; path?: string[] };
type Topology = { vertices: Point[]; links: Arc[] };
export type GraphResponse = Topology & { version: string; node: number };

export type Vertex = Point & {
  label: string;
  kind: string;
  selection: Selection;
  detail: string;
};

export type Link = Arc & {
  label: string;
  selection?: Selection;
  passage?: string;
  bidirectional?: boolean;
};

export function entries(value: RecordData | null | undefined): [string, any][] {
  return Object.entries(value ?? {});
}

export function nameOf(person: RecordData | undefined, id: string) {
  return String(person?.profile?.identity?.name || person?.name || id);
}

export function doorLabel(door: string) {
  return door === 'open' ? '开启' : door === 'closed' ? '关闭' : door === 'locked' ? '上锁' : door;
}

export function same(a: Selection, b?: Selection) {
  return a[0] === b?.[0] && a[1] === b[1];
}

export function graphUrl({ base, catalog, version, regenerate }: AtlasProps) {
  if (catalog?.format !== 'studio/1') return;
  return `${base}/studio/graph?${new URLSearchParams({ version, regenerate: String(regenerate) })}`;
}

export function checkGraph(data: GraphResponse, version: string, node: number) {
  if (data?.version !== version || data.node !== node) throw new Error('世界图基线不一致，请刷新工作台');
  const valid = (path: string[]) => Array.isArray(path) && path.length > 0 && path.every(key => typeof key === 'string');
  const refs = new Set<string>();
  if (!Array.isArray(data.vertices) || !Array.isArray(data.links)) throw new Error('世界图数据不完整');
  for (const v of data.vertices) {
    if (!v || typeof v.ref !== 'string' || refs.has(v.ref) || typeof v.type !== 'string' || !valid(v.path)) {
      throw new Error('世界图节点无效');
    }
    refs.add(v.ref);
  }
  for (const l of data.links) {
    if (!l || !refs.has(l.source) || !refs.has(l.target) || typeof l.type !== 'string' || typeof l.enabled !== 'boolean'
      || (l.path != null && !valid(l.path))) throw new Error('世界图连接无效');
  }
  return data;
}

// Compatibility only: never supplement an engine response with inferred edges.
function legacyGraph(s: RecordData): Topology {
  const vertices: Point[] = [], links: Arc[] = [];
  const add = (ref: string, type: string, ...path: string[]) => vertices.push({ ref, type, path });
  const link = (source: string, target: string, type: string, path?: string[], enabled = true) =>
    links.push({ source, target, type, path, enabled });
  for (const [id, person] of entries(s.characters)) {
    const room = person.spatial?.scene;
    const ref = `character:${id}`;
    add(ref, 'core.Character', 'characters', id);
    if (room) link(ref, `scene:${room}`, 'core.LocatedIn');
    for (const item of person.inventory ?? []) link(ref, `item:${item}`, 'core.Carries');
    if (person.gaze && room && s.characters[person.gaze]?.spatial?.scene === room) {
      link(ref, `character:${person.gaze}`, 'core.Gaze');
    }
  }
  for (const key of Object.keys(s.relationships ?? {})) {
    const [a, b] = key.split('->');
    link(`character:${a}`, `character:${b}`, 'core.Feelings', ['relationships', key]);
  }
  for (const [id, room] of entries(s.scenes)) {
    const ref = `scene:${id}`;
    add(ref, 'core.Scene', 'scenes', id);
    if (room.parent) link(ref, `scene:${room.parent}`, 'core.PartOf');
    for (const key of Object.keys(room.facilities ?? {})) {
      const fixture = `facility:${id}:${key}`;
      add(fixture, 'core.Facility', 'scenes', id, 'facilities', key);
      link(fixture, ref, 'core.LocatedIn');
    }
  }
  for (const [id, p] of entries(s.passages)) {
    for (const [a, b] of [[p.a, p.b], [p.b, p.a]]) {
      link(`scene:${a}`, `scene:${b}`, 'core.Passage', ['passages', id], p.door === 'open');
    }
  }
  for (const [id, item] of entries(s.items)) {
    const ref = `item:${id}`;
    add(ref, 'core.Item', 'items', id);
    const loc = item.location;
    if (loc?.target) link(ref, `item:${loc.target}`, 'core.Placed');
    else if (loc) link(ref, `scene:${loc.scene}`, 'core.LocatedIn');
  }
  for (const [id, event] of entries(s.graph?.events)) {
    const ref = `event:${id}`;
    add(ref, 'core.Event', 'graph', 'events', id);
    for (const who of event.participants ?? []) link(`character:${who}`, ref, 'core.Participated');
    for (const who of event.witnesses ?? []) link(`character:${who}`, ref, 'core.Witnessed');
  }
  for (const [id, node] of entries(s.graph?.nodes)) add(`node:${id}`, node.type, 'graph', 'nodes', id);
  for (const [id, edge] of entries(s.graph?.edges)) {
    link(edge.source, edge.target, edge.type, ['graph', 'edges', id], edge.enabled !== false);
  }
  return { vertices, links };
}

const kinds = new Map(Object.entries({ characters: '人物', scenes: '场景', items: '物品', facilities: '设施',
  'graph.events': '事件', 'graph.nodes': '图节点' }));
const relations = new Map(Object.entries({ 'core.LocatedIn': '位于', 'core.Carries': '持有', 'core.Gaze': '注视',
  'core.Placed': '放置', 'core.PartOf': '隶属', 'core.Participated': '参与', 'core.Witnessed': '目击' }));

export function graphFor(s: RecordData, view: GraphView, topology: Topology = legacyGraph(s)) {
  const vertices = new Map<string, Vertex>();
  const links: Link[] = [];
  const residents = new Map<string, string[]>();
  const points = new Map(topology.vertices.map(v => [v.ref, v]));
  for (const arc of topology.links) {
    if (arc.type !== 'core.LocatedIn') continue;
    const from = points.get(arc.source)?.path, to = points.get(arc.target)?.path;
    if (from?.[0] !== 'characters' || to?.[0] !== 'scenes') continue;
    if (!residents.has(to[1])) residents.set(to[1], []);
    residents.get(to[1])!.push(from[1]);
  }
  for (const v of topology.vertices) {
    const selection = selectionFor(v.path);
    const [group, id] = selection;
    if ((view === '地图' && group !== 'scenes') || (view === '关系' && group !== 'characters')) continue;
    const value = v.path.reduce((obj, key) => obj != null && Object.hasOwn(obj, key) ? obj[key] : undefined, s);
    const kind = kinds.get(group) ?? v.type;
    let label = String(value?.summary || value?.name || id), detail = kind;
    if (group === 'characters') {
      label = nameOf(value, id);
      const room = value?.spatial?.scene;
      detail = s.scenes?.[room]?.name || room || '无位置';
    } else if (group === 'scenes') {
      detail = residents.get(id)?.map(who => nameOf(s.characters?.[who], who)).join('、') || '无人';
    } else if (group === 'facilities') {
      label = String(value?.name || (typeof value === 'string' && value) || v.path[3]);
      detail = s.scenes?.[v.path[1]]?.name || v.path[1];
    } else if (group.startsWith('graph.') && group !== 'graph.events') detail = v.type;
    vertices.set(v.ref, { ...v, label, kind, selection, detail });
  }
  for (const arc of topology.links) {
    if (!vertices.has(arc.source) || !vertices.has(arc.target)) continue;
    if (view === '地图' && arc.type !== 'core.Passage' && arc.type !== 'core.PartOf') continue;
    if (view === '关系' && arc.type !== 'core.Feelings') continue;
    const selection = arc.path ? selectionFor(arc.path) : undefined;
    let label = relations.get(arc.type) ?? arc.type;
    let passage: string | undefined;
    if (selection?.[0] === 'passages') {
      passage = s.passages?.[selection[1]]?.door;
      label = passage ? doorLabel(passage) : '通道';
    } else if (selection?.[0] === 'relationships') {
      const rel = s.relationships?.[selection[1]];
      label = [rel?.identity || '关系', rel?.affection != null && `好感 ${rel.affection}`].filter(Boolean).join(' · ');
    } else if (arc.type === 'core.Placed') {
      label = s.items?.[vertices.get(arc.source)!.selection[1]]?.location?.relation || label;
    }
    links.push({ ...arc, label, selection, passage });
  }
  return { vertices, residents, links };
}

export type Network = ReturnType<typeof graphFor>;

// Only the diagram and its connection list collapse the engine's two arcs per door.
export function displayLinks(links: Link[]) {
  const result: Link[] = [];
  const pending = new Map<string, number>();
  for (const link of links) {
    const { source, target, ref, path, enabled } = link;
    if (link.type === 'core.Passage' && source !== target && (ref || path?.[0] === 'passages')) {
      const key = (a: string, b: string) => JSON.stringify([a, b, ref, path, enabled]);
      const reverse = key(target, source);
      const index = pending.get(reverse);
      if (index !== undefined) {
        result[index] = { ...result[index], bidirectional: true };
        pending.delete(reverse);
        continue;
      }
      pending.set(key(source, target), result.length);
    }
    result.push(link);
  }
  return result;
}

export function graphFocus(network: Network, selection: Selection, view: GraphView) {
  const { vertices, links, residents } = network;
  const selectedLink = links.find(l => same(selection, l.selection));
  const all = [...vertices.values()];
  const focus = selectedLink ? vertices.get(selectedLink.source) : view === '地图' && selection[0] === 'characters'
    ? all.find(v => residents.get(v.selection[1])?.includes(selection[1]))
    : all.find(v => same(selection, v.selection));
  return { focus, selectedLink };
}

export type LayoutMode = 'focus' | 'full' | 'grouped';
export type Position = { x: number; y: number };
export type VertexCategory = 'character' | 'scene' | 'item' | 'facility' | 'event' | 'node' | 'other';
export type LinkCategory = 'passage' | 'hierarchy' | 'location' | 'possession' | 'feeling' | 'gaze' | 'event' | 'custom';

export function vertexCategory(v: Pick<Vertex, 'selection'>): VertexCategory {
  switch (v.selection[0]) {
    case 'characters': return 'character';
    case 'scenes': return 'scene';
    case 'items': return 'item';
    case 'facilities': return 'facility';
    case 'graph.events': return 'event';
    case 'graph.nodes': return 'node';
    default: return 'other';
  }
}

export function linkCategory(l: Pick<Link, 'type'>): LinkCategory {
  switch (l.type) {
    case 'core.Passage': return 'passage';
    case 'core.PartOf': return 'hierarchy';
    case 'core.LocatedIn': return 'location';
    case 'core.Carries':
    case 'core.Placed': return 'possession';
    case 'core.Feelings': return 'feeling';
    case 'core.Gaze': return 'gaze';
    case 'core.Participated':
    case 'core.Witnessed': return 'event';
    default: return 'custom';
  }
}

export function vertexMatches(v: Vertex, kind: string, keyword: string) {
  if (kind && v.type !== kind) return false;
  if (!keyword) return true;
  return [v.ref, v.label, v.kind, v.type, v.detail, ...v.path].join(' ').toLowerCase().includes(keyword);
}

export function collectNeighborhood(links: Link[], centerRef: string, hops: number) {
  const visited = new Set<string>([centerRef]);
  let frontier = [centerRef];
  for (let step = 0; step < hops; step++) {
    const next: string[] = [];
    for (const l of links) {
      if (frontier.includes(l.source) && !visited.has(l.target)) {
        visited.add(l.target);
        next.push(l.target);
      }
      if (frontier.includes(l.target) && !visited.has(l.source)) {
        visited.add(l.source);
        next.push(l.source);
      }
    }
    if (!next.length) break;
    frontier = next;
  }
  return visited;
}

const CARD_HEIGHT = 56;
const TOP_PAD = 88;
const SIDE_PAD = 32;

function normalizePoints(points: Map<string, Position>, cardWidth: number, minWidth: number, minHeight: number) {
  if (!points.size) return { points, bounds: { width: minWidth, height: minHeight } };
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const p of points.values()) {
    minX = Math.min(minX, p.x);
    minY = Math.min(minY, p.y);
    maxX = Math.max(maxX, p.x);
    maxY = Math.max(maxY, p.y);
  }
  const padX = cardWidth / 2 + SIDE_PAD;
  const padTop = TOP_PAD;
  const padBottom = CARD_HEIGHT / 2 + SIDE_PAD;
  const spanW = maxX - minX + padX * 2;
  const spanH = maxY - minY + padTop + padBottom;
  const width = Math.max(minWidth, Math.ceil(spanW));
  const height = Math.max(minHeight, Math.ceil(spanH));
  const shiftX = (width - (maxX - minX)) / 2 - minX;
  const shiftY = Math.max(padTop - minY, (height - (maxY - minY)) / 2 - minY);
  const shifted = new Map<string, Position>();
  for (const [ref, p] of points) shifted.set(ref, { x: p.x + shiftX, y: p.y + shiftY });
  return { points: shifted, bounds: { width, height } };
}

export function computeFullLayout(vertices: Vertex[], links: Link[], focusRef: string, width: number, height: number) {
  const cardWidth = Math.min(152, Math.max(116, width * 0.22));
  const points = new Map<string, Position>();
  if (!vertices.length) return { points, bounds: { width, height: Math.max(200, height) }, cardWidth };
  if (vertices.length === 1) {
    points.set(vertices[0].ref, { x: width / 2, y: Math.max(120, height / 2) });
    return { points, bounds: { width, height: Math.max(240, height) }, cardWidth };
  }
  const ordered = [...vertices].sort((a, b) => {
    if (a.ref === focusRef) return -1;
    if (b.ref === focusRef) return 1;
    const cat = vertexCategory(a).localeCompare(vertexCategory(b));
    return cat || a.ref.localeCompare(b.ref);
  });
  const coords = new Map<string, Position>();
  const golden = 2.399963229728653;
  ordered.forEach((v, i) => {
    if (i === 0) coords.set(v.ref, { x: 0, y: 0 });
    else {
      const r = 130 * Math.sqrt(i);
      const theta = i * golden;
      coords.set(v.ref, { x: Math.cos(theta) * r * 1.2, y: Math.sin(theta) * r * 0.9 });
    }
  });
  const refs = ordered.map(v => v.ref);
  const uniqueEdges = links.filter(l => l.source !== l.target && coords.has(l.source) && coords.has(l.target));
  const iterations = refs.length <= 50 ? 110 : refs.length <= 120 ? 75 : 45;
  const minSepX = cardWidth + 30;
  const minSepY = CARD_HEIGHT + 38;
  for (let step = 0; step < iterations; step++) {
    const disp = new Map<string, Position>(refs.map(r => [r, { x: 0, y: 0 }]));
    const temp = 44 * (1 - step / (iterations + 4)) + 2;
    for (let i = 0; i < refs.length; i++) {
      const u = refs[i], pu = coords.get(u)!, du = disp.get(u)!;
      for (let j = i + 1; j < refs.length; j++) {
        const v = refs[j], pv = coords.get(v)!, dv = disp.get(v)!;
        let dx = pv.x - pu.x, dy = pv.y - pu.y;
        if (dx === 0 && dy === 0) { dx = 1; dy = 0.5; }
        const dist = Math.hypot(dx, dy) || 1;
        const rep = (240 * 240) / (dist * dist);
        let fx = (dx / dist) * rep;
        let fy = (dy / dist) * rep;
        if (Math.abs(dx) < minSepX && Math.abs(dy) < minSepY) {
          const overlapX = minSepX - Math.abs(dx);
          const overlapY = minSepY - Math.abs(dy);
          if (overlapX < overlapY) fx += (dx >= 0 ? 1 : -1) * overlapX * 0.65;
          else fy += (dy >= 0 ? 1 : -1) * overlapY * 0.65;
        }
        du.x -= fx; du.y -= fy;
        dv.x += fx; dv.y += fy;
      }
      du.x -= pu.x * 0.04;
      du.y -= pu.y * 0.04;
    }
    for (const l of uniqueEdges) {
      const pu = coords.get(l.source)!, pv = coords.get(l.target)!;
      const dx = pv.x - pu.x, dy = pv.y - pu.y;
      const dist = Math.hypot(dx, dy) || 1;
      const ideal = l.type === 'core.LocatedIn' || l.type === 'core.Carries' ? 165 : 205;
      const pull = (dist - ideal) * 0.14;
      const fx = (dx / dist) * pull, fy = (dy / dist) * pull;
      disp.get(l.source)!.x += fx; disp.get(l.source)!.y += fy;
      disp.get(l.target)!.x -= fx; disp.get(l.target)!.y -= fy;
    }
    for (const r of refs) {
      const p = coords.get(r)!, d = disp.get(r)!;
      const mag = Math.hypot(d.x, d.y);
      if (mag > 0) {
        const scale = Math.min(mag, temp) / mag;
        p.x += d.x * scale;
        p.y += d.y * scale;
      }
    }
  }
  for (let pass = 0; pass < 12; pass++) {
    for (let i = 0; i < refs.length; i++) {
      const pu = coords.get(refs[i])!;
      for (let j = i + 1; j < refs.length; j++) {
        const pv = coords.get(refs[j])!;
        const dx = pv.x - pu.x, dy = pv.y - pu.y;
        if (Math.abs(dx) < minSepX && Math.abs(dy) < minSepY) {
          const ox = (minSepX - Math.abs(dx)) * 0.52;
          const oy = (minSepY - Math.abs(dy)) * 0.52;
          if (ox < oy) {
            const sgn = dx >= 0 ? 1 : -1;
            pu.x -= sgn * ox; pv.x += sgn * ox;
          } else {
            const sgn = dy >= 0 ? 1 : -1;
            pu.y -= sgn * oy; pv.y += sgn * oy;
          }
        }
      }
    }
  }
  return { ...normalizePoints(coords, cardWidth, width, Math.max(320, height)), cardWidth };
}

const categoryColumns: VertexCategory[] = ['scene', 'facility', 'character', 'item', 'event', 'node', 'other'];
const categoryTitles: Record<VertexCategory, string> = {
  scene: '场景', facility: '设施', character: '人物', item: '物品', event: '事件', node: '图节点', other: '其他',
};

export function computeGroupedLayout(vertices: Vertex[], links: Link[], width: number, height: number, view: GraphView) {
  const cardWidth = Math.min(152, Math.max(116, width * 0.22));
  const points = new Map<string, Position>();
  if (!vertices.length) return { points, bounds: { width, height: Math.max(200, height) }, cardWidth, groups: [] as { label: string; x: number }[] };
  const degree = new Map<string, number>();
  for (const l of links) {
    degree.set(l.source, (degree.get(l.source) ?? 0) + 1);
    degree.set(l.target, (degree.get(l.target) ?? 0) + 1);
  }
  const buckets = new Map<string, { label: string; items: Vertex[] }>();
  if (view === '世界图') {
    for (const cat of categoryColumns) buckets.set(cat, { label: categoryTitles[cat], items: [] });
    for (const v of vertices) buckets.get(vertexCategory(v))!.items.push(v);
  } else if (view === '地图') {
    const parentOf = new Map<string, string>();
    for (const l of links) if (l.type === 'core.PartOf') parentOf.set(l.source, l.target);
    const depthOf = (ref: string) => {
      let depth = 0, cur = ref;
      const seen = new Set<string>();
      while (parentOf.has(cur) && !seen.has(cur)) {
        seen.add(cur);
        cur = parentOf.get(cur)!;
        depth++;
      }
      return depth;
    };
    for (const v of vertices) {
      const d = depthOf(v.ref);
      const key = String(d);
      if (!buckets.has(key)) buckets.set(key, { label: d === 0 ? '顶层场景' : `子级 ${d}`, items: [] });
      buckets.get(key)!.items.push(v);
    }
  } else {
    for (const v of vertices) {
      const key = v.detail || '未分区';
      if (!buckets.has(key)) buckets.set(key, { label: key, items: [] });
      buckets.get(key)!.items.push(v);
    }
  }
  const columns = [...buckets.values()].filter(b => b.items.length > 0);
  const colGap = Math.max(cardWidth + 84, (width - 80) / Math.max(1, columns.length));
  const rowGap = 86;
  const maxRows = Math.max(...columns.map(c => c.items.length));
  const totalHeight = Math.max(height, maxRows * rowGap + TOP_PAD + 48);
  const rawPoints = new Map<string, Position>();
  const rawGroups: { label: string; x: number }[] = [];
  columns.forEach((col, ci) => {
    col.items.sort((a, b) => (degree.get(b.ref) ?? 0) - (degree.get(a.ref) ?? 0) || a.label.localeCompare(b.label));
    const x = ci * colGap;
    rawGroups.push({ label: `${col.label} (${col.items.length})`, x });
    const colH = (col.items.length - 1) * rowGap;
    const startY = (totalHeight - colH) / 2;
    col.items.forEach((v, ri) => rawPoints.set(v.ref, { x, y: startY + ri * rowGap }));
  });
  const norm = normalizePoints(rawPoints, cardWidth, width, totalHeight);
  const firstRawX = rawGroups[0]?.x ?? 0;
  const firstNormX = columns[0]?.items[0] ? norm.points.get(columns[0].items[0].ref)!.x : firstRawX;
  const dx = firstNormX - firstRawX;
  return { ...norm, cardWidth, groups: rawGroups.map(g => ({ ...g, x: g.x + dx })) };
}

// Only the selected projection enters the search. Keep keys intact, including dotted type names.
export function searchProjection(projection: RecordData, query: string) {
  const hits: { path: string[]; value: unknown }[] = [];
  const term = query.trim().toLowerCase();
  function visit(value: unknown, path: string[]) {
    if (value && typeof value === 'object') {
      const children = Object.entries(value);
      if (children.length) {
        for (const [key, child] of children) visit(child, [...path, key]);
        return;
      }
    }
    if (path.some(key => key.toLowerCase().includes(term)) || String(value).toLowerCase().includes(term)) {
      hits.push({ path, value });
    }
  }
  if (term) visit(projection, []);
  return hits;
}
