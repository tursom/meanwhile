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
