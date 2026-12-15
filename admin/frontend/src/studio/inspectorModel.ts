export type Data = Record<string, any>;
export type Selection = [string, string];
export interface InspectorProps {
  snapshot: Data;
  catalog?: Data;
  types: any;
  schema: Data;
  draft: Data;
  onDraft: (d: Data) => void;
  selection: Selection;
  onSelect: (s: Selection) => void;
}

export const own = (obj: any, key: string) => obj != null && Object.hasOwn(obj, key);
export const keys = (obj: any) => Object.keys(obj ?? {});
export const list = <T = string>(v: any): T[] => Array.isArray(v) ? v : [];
export const at = (obj: Data, path: string[]) => path.reduce((v, k) => own(v, k) ? v[k] : undefined, obj as any);

// undefined retracts a draft edit. null and [] are both meaningful engine writes.
export function put(root: Data, path: string[], value: any): Data {
  const [key, ...tail] = path;
  const result = { ...root };
  const next = tail.length ? put(own(root, key) ? root[key] : {}, tail, value) : value;
  if (next === undefined || (tail.length && !keys(next).length)) delete result[key];
  else return { ...result, [key]: next };
  return result;
}

export function ownerOf([group, id]: Selection) {
  return group === 'world' ? group : `${group.replace(/^graph\./, '').slice(0, -1)}:${id}`;
}

export function subject(ref: string): Selection {
  if (ref === 'world') return ['world', ''];
  const split = ref.indexOf(':');
  const kind = ref.slice(0, split);
  const prefix = ['node', 'edge', 'event'].includes(kind) ? 'graph.' : '';
  return [`${prefix}${kind}s`, ref.slice(split + 1)];
}

export function objectPath([group, id]: Selection) {
  if (group === 'world') return ['world'];
  return group.startsWith('graph.') ? ['graph', group.slice(6), id] : [group, id];
}

export function extensionPath(ref: string) {
  if (ref.startsWith('intimacy:')) return ['characters', subject(ref)[1], 'intimacy', 'extensions'];
  return [...objectPath(subject(ref)), 'extensions'];
}

export const nativeGroups = ['characters', 'scenes', 'passages', 'items', 'relationships'];
export const doorNames: Record<string, string> = { open: '开启', closed: '关闭', locked: '上锁' };

export function inspect({ snapshot, draft, schema, types }: Pick<InspectorProps, 'snapshot' | 'draft' | 'schema' | 'types'>) {
  const changes = draft.changes ?? {};
  const entries: Data = types?.entries ?? {};
  const definition = (key: string): Data => entries[key]?.definition ?? {};
  // Only snapshot collections represent objects. Turn-only commands such as recall are not collections.
  const graphGroups = keys(snapshot.graph).filter(key => {
    const value = snapshot.graph[key];
    return !key.includes('.') && value && typeof value === 'object' && !Array.isArray(value);
  }).map(key => `graph.${key}`);
  const outlineGroups = ['world', ...nativeGroups, ...graphGroups.filter(g => g !== 'graph.events'), 'extensions', 'components'];
  if (graphGroups.includes('graph.events')) outlineGroups.splice(2, 0, 'graph.events');
  function ids(group: string) {
    if (group === 'characters') return keys(snapshot.characters);
    if (group.startsWith('graph.')) {
      const key = group.slice(6);
      return keys({ ...snapshot.graph?.[key], ...draft.graph?.[key] });
    }
    return keys({ ...snapshot[group], ...changes[group] });
  }
  const base = (group: string, id: string) => at(snapshot, objectPath([group, id]));
  const edit = (group: string, id: string) => at(group.startsWith('graph.') ? draft : changes, objectPath([group, id]));
  const object = (group: string, id: string): Data => ({ ...base(group, id), ...edit(group, id) });
  const actor = (id: string) => object('characters', id);
  const people = keys(snapshot.characters);
  const rooms = ids('scenes');
  const items = ids('items');
  const route = (who: string) => list(draft.routes?.[who]).filter(v => typeof v === 'string');
  const here = (who: string): string | undefined => {
    const origin = snapshot.characters?.[who]?.spatial?.scene;
    return origin ? route(who).at(-1) ?? origin : undefined;
  };
  const carriers = people.filter(id => Array.isArray(snapshot.characters[id].inventory));
  const wallets = people.filter(id => Number.isInteger(snapshot.characters[id].cash));
  const social = people.filter(id => list(snapshot.characters[id].capabilities).includes('social.Relations'));
  const payments = list<Data>(draft.payments);
  const balance = (id: string): number => payments.reduce((n, p) =>
    n + (p?.to === id ? +p.amount : 0) - (p?.from === id ? +p.amount : 0), snapshot.characters[id]?.cash);
  const inventory = (id: string) => list(actor(id).inventory).filter(v => typeof v === 'string');
  const hands = (id: string): Data => ({ ...snapshot.characters[id]?.hands, ...changes.characters?.[id]?.hands });
  const holders = new Map<string, string>();
  const previous = new Map<string, string>();
  for (const id of carriers) {
    for (const item of inventory(id)) holders.set(item, id);
    for (const item of snapshot.characters[id].inventory) previous.set(item, id);
  }

  // The engine moves carriers first, then resolves nested contents and handoffs.
  function roomOf(id: string, beforeTransfer = false): string | undefined {
    const visited = new Set<string>();
    while (id && !visited.has(id)) {
      visited.add(id);
      if (!beforeTransfer && holders.has(id)) return here(holders.get(id)!);
      const item = edit('items', id);
      if (beforeTransfer || !own(item, 'location')) {
        if (previous.has(id)) return here(previous.get(id)!);
        if (!base('items', id)) return here(snapshot.controlled_id);
      }
      const loc = (beforeTransfer ? base('items', id) : object('items', id))?.location;
      if (loc?.scene) return loc.scene;
      id = loc?.target;
    }
  }

  const misplaced = (id: string) => !!base('items', id) && roomOf(id, true) !== roomOf(id);
  function transfer(item: string, recipient?: string) {
    const source = holders.get(item);
    const room = roomOf(item);
    if (!room || misplaced(item) || (recipient && (!carriers.includes(recipient) || here(recipient) !== room))) return draft;
    let next = draft;
    if (source && source !== recipient) {
      const path = ['changes', 'characters', source];
      next = put(next, [...path, 'inventory'], inventory(source).filter(id => id !== item));
      for (const [hand, id] of Object.entries(hands(source))) {
        if (id === item) next = put(next, [...path, 'hands', hand], null);
      }
    }
    if (recipient && recipient !== source) {
      next = put(next, ['changes', 'characters', recipient, 'inventory'], [...inventory(recipient), item]);
    }
    return put(next, ['changes', 'items', item, 'location'], recipient ? undefined : { scene: room, relation: 'at' });
  }

  // Graph declarations replace the entire record; null marks a pending removal.
  function graphRecord(group: string, id: string) {
    const patch = edit(group, id);
    const value = patch ?? base(group, id) ?? {};
    const members = [...list(value.participants), ...list(value.witnesses)].filter(who => typeof who === 'string');
    const label = String(value.summary || value.name || value.label || id);
    const hint = patch === null ? '待移除' : String(value.type || value.kind || '');
    const search = [ownerOf([group, id]), value.source, value.target, ...members, ...members.map(who => name('characters', who))];
    return { label, hint, search, changed: patch !== undefined || own(draft.graph?.property_edits, ownerOf([group, id])) };
  }

  function name(group: string, id: string): string {
    if (group === 'world') return snapshot.world_id ?? '世界';
    if (group.startsWith('graph.')) return graphRecord(group, id).label;
    if (group === 'relationships') return id.split('->').map(who => name('characters', who)).join(' → ');
    const obj = object(group, id);
    if (group === 'passages' && obj.a && obj.b) return `${name('scenes', obj.a)} ↔ ${name('scenes', obj.b)}`;
    return String(obj.profile?.identity?.name || obj.name || id);
  }
  const ownerName = (ref: string) => ref.startsWith('intimacy:') ? `${name('characters', subject(ref)[1])} · 私密` : name(...subject(ref));
  const extensions = (ref: string) => ({ ...at(snapshot, extensionPath(ref)), ...at(changes, extensionPath(ref)) });
  const components = (ref: string) => ({ ...snapshot.components?.[ref], ...draft.components?.[ref] });
  const owners = ['world', ...nativeGroups.flatMap(group => ids(group).map(id => ownerOf([group, id])))];
  const extensionOwners = [...owners, ...people.map(id => `intimacy:${id}`)].filter(ref => keys(extensions(ref)).length);
  const componentOwners = keys({ ...snapshot.components, ...draft.components });
  const fields = schema.$defs?.SnapshotChanges?.properties;
  const enabled = (group: string) => fields ? own(fields, group) :
    group === 'relationships' ? !!social.length : ['scenes', 'passages'].includes(group)
      ? !!(rooms.length || snapshot.definitions?.stdlib?.spatial) : true;

  return { entries, definition, ids, base, edit, object, actor, people, rooms, items, route, here, carriers, wallets,
    social, payments, balance, inventory, hands, holders, roomOf, misplaced, transfer, name, ownerName, extensions, components,
    extensionOwners, componentOwners, enabled, outlineGroups, graphRecord };
}

export type Model = ReturnType<typeof inspect>;

export function forObject(schema: Data, group: string, base?: Data) {
  const defs = schema.$defs;
  const ref = defs?.SnapshotChanges?.properties?.[group]?.additionalProperties?.$ref?.split('/').at(-1)
    ?? (group === 'world' ? 'WorldChanges' : '');
  const original = defs?.[ref];
  if (!original?.properties || !base) return schema;
  const fields = { ...original.properties };
  if (group === 'characters') for (const key of keys(fields)) {
    if (!own(base, key)) delete fields[key];
  }
  if (group === 'items') delete fields.name;
  if (group === 'passages') { delete fields.a; delete fields.b; }
  if (group === 'world' && base.weekday != null) delete fields.weekday;
  return { ...schema, $defs: { ...defs, [ref]: { ...original, properties: fields } } };
}

export function allowedAudience(ref: string, audience: string) {
  if (ref.startsWith('intimacy:')) return ['self', 'hidden'].includes(audience);
  if (audience === 'self') return /^(item|character|node):/.test(ref);
  if (['source', 'target', 'endpoints'].includes(audience)) return /^(relationship|edge):/.test(ref);
  return true;
}

export function valueSpec(m: Model, entry: Data) {
  const prop = entry.property ? m.definition(entry.property) : entry;
  const spec: Data = { type: String(prop.type).split('.').at(-1), ...m.definition(prop.type), unit: prop.unit };
  if (entry.type === 'std.Resource') return { type: 'Bounded', min: 0, max: entry.capacity };
  if (entry.type === 'std.Bounded') return { ...spec, min: entry.min, max: entry.max };
  if (entry.type === 'core.Enum') return { ...spec, values: entry.values };
  return spec;
}

export function validValue(spec: Data, value: any): boolean {
  const range = (n: number) => (spec.min == null || n >= spec.min) && (spec.max == null || n <= spec.max);
  switch (spec.type) {
    case 'Boolean': return typeof value === 'boolean';
    case 'Resource': return Number.isSafeInteger(value?.capacity) && value.capacity > (spec.min ?? 0) &&
      Number.isSafeInteger(value.current) && value.current >= (spec.min ?? 0) && value.current <= value.capacity;
    case 'Integer': case 'Bounded': return Number.isSafeInteger(value) && range(value);
    case 'Decimal': return typeof value === 'string' && /^-?(0|[1-9]\d*)(\.\d+)?$/.test(value) &&
      (value.split('.')[1]?.length ?? 0) <= (spec.places ?? 2) && range(+value);
    case 'Enum': return list(spec.values).includes(value);
    default: return typeof value === 'string' && !!value.trim() && value.length <= 256;
  }
}
