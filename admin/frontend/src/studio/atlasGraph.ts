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
};

export type Vertex = {
  ref: string;
  label: string;
  kind: string;
  selection: Selection;
  detail: string;
};

export type Link = {
  source: string;
  target: string;
  label: string;
  selection?: Selection;
  passage?: string;
  disabled?: boolean;
};

export function entries(value: RecordData | null | undefined): [string, any][] {
  return Object.entries(value ?? {});
}

export function nameOf(person: RecordData | undefined, id: string) {
  return String(person?.profile?.identity?.name || person?.name || id);
}

export function doorLabel(door: string) {
  return ({ open: '开启', closed: '关闭', locked: '上锁' } as Record<string, string>)[door] ?? door;
}

export function same(a: Selection, b?: Selection) {
  return a[0] === b?.[0] && a[1] === b[1];
}

// Native links follow WorldGraph._native. Projection and propagation stay server-side.
export function graphFor(s: RecordData, view: GraphView) {
  const vertices = new Map<string, Vertex>();
  const links: Link[] = [];
  const residents = new Map<string, string[]>();
  const world = view === '世界图';
  const add = (ref: string, label: string, kind: string, selection: Selection, detail = kind) => {
    vertices.set(ref, { ref, label, kind, selection, detail });
  };
  const link = (source: string, target: string, label: string, extra: Partial<Link> = {}) => {
    links.push({ source, target, label, ...extra });
  };
  for (const [id, person] of entries(s.characters)) {
    const room = person.spatial?.scene;
    const ref = `character:${id}`;
    if (room) {
      if (!residents.has(room)) residents.set(room, []);
      residents.get(room)!.push(id);
      if (world) link(ref, `scene:${room}`, '位于');
    }
    if (view !== '地图') {
      add(ref, nameOf(person, id), '人物', ['characters', id], s.scenes?.[room]?.name || room || '无位置');
    }
    if (world) {
      for (const item of person.inventory ?? []) link(ref, `item:${item}`, '持有');
      if (person.gaze && room && s.characters[person.gaze]?.spatial?.scene === room) {
        link(ref, `character:${person.gaze}`, '注视');
      }
    }
  }
  if (view !== '地图') {
    for (const [key, rel] of entries(s.relationships)) {
      const [a, b] = key.split('->');
      const label = [rel.identity || '关系', rel.affection != null && `好感 ${rel.affection}`].filter(Boolean).join(' · ');
      link(`character:${a}`, `character:${b}`, label, { selection: ['relationships', key] });
    }
  }
  if (view !== '关系') {
    for (const [id, room] of entries(s.scenes)) {
      const ref = `scene:${id}`;
      const people = residents.get(id) ?? [];
      add(ref, room.name || id, '场景', ['scenes', id], people.length
        ? people.map(who => nameOf(s.characters[who], who)).join('、') : '无人');
      if (room.parent) link(ref, `scene:${room.parent}`, '隶属');
      if (world) {
        for (const [key, text] of entries(room.facilities)) {
          const fixture = `facility:${id}:${key}`;
          add(fixture, String(text || key), '设施', ['scenes', id], room.name || id);
          link(fixture, ref, '位于');
        }
      }
    }
    for (const [id, p] of entries(s.passages)) {
      link(`scene:${p.a}`, `scene:${p.b}`, doorLabel(p.door), {
        selection: ['passages', id], passage: p.door, disabled: p.door !== 'open',
      });
    }
  }
  if (world) {
    for (const [id, item] of entries(s.items)) {
      const ref = `item:${id}`;
      add(ref, item.name || id, '物品', ['items', id]);
      const loc = item.location;
      if (loc) link(ref, loc.target ? `item:${loc.target}` : `scene:${loc.scene}`, loc.relation || '放置');
    }
    for (const [id, event] of entries(s.graph?.events)) {
      const ref = `event:${id}`;
      add(ref, event.summary || id, '事件', ['graph.events', id]);
      for (const who of event.participants ?? []) link(`character:${who}`, ref, '参与');
      for (const who of event.witnesses ?? []) link(`character:${who}`, ref, '目击');
    }
    for (const [id, node] of entries(s.graph?.nodes)) {
      add(`node:${id}`, id, '图节点', ['graph.nodes', id], node.type);
    }
    for (const [id, edge] of entries(s.graph?.edges)) {
      link(edge.source, edge.target, edge.type, { selection: ['graph.edges', id], disabled: edge.enabled === false });
    }
  }
  return { vertices, residents, links: links.filter(l => vertices.has(l.source) && vertices.has(l.target)) };
}

export type Network = ReturnType<typeof graphFor>;

export function memoriesOf(snapshot: RecordData, who: string) {
  return entries(snapshot.graph?.events).flatMap(([id, event]) => {
    const role = event.participants?.includes(who) ? '参与' : event.witnesses?.includes(who) ? '目击' : '';
    if (!role) return [];
    return [{ id, role, summary: event.perspectives?.[who] ?? event.summary }];
  }).reverse();
}
