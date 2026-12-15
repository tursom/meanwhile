import { at, keys, list, own, put, type Data, type Selection } from './inspectorModel.ts';

export interface GraphContext {
  snapshot: Data;
  types: any;
  catalog?: Data;
  draft: Data;
  selection: Selection;
}

const operations = ['set', 'increase', 'decrease'] as const;
export type Operation = typeof operations[number];
const keyPattern = /^[a-z][a-z0-9_-]{0,47}$/;
const qualified = /^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$/;
const record = (v: any): v is Data => v !== null && typeof v === 'object' && !Array.isArray(v);
const integer = (spec: Data) => spec.type === 'Integer' || spec.type === 'Bounded';
const text = (v: any): v is string => typeof v === 'string' && /\S/.test(v) && [...v].length <= 256;

function bound(catalog: Data | undefined, collection: string) {
  if (catalog?.format !== 'studio/1') return false;
  const matches = list<Data>(catalog.bindings).filter(b => b?.collection === collection &&
    Array.isArray(b.fieldPath) && b.fieldPath[0] === 'properties');
  return matches.length === 1 && matches[0].fieldPath.length === 1 &&
    matches[0].mode === 'turn' && matches[0].adapter === 'graph.property_edits';
}

function scalarError(spec: Data, value: any, targets: string[]) {
  if (integer(spec)) {
    if (!Number.isSafeInteger(value)) return '需要安全整数';
  } else if (spec.type === 'Decimal') {
    const places = spec.places ?? 2;
    if (!Number.isInteger(places) || places < 1 || places > 12 || !text(value) ||
        !/^-?(0|[1-9]\d*)(\.\d+)?$/.test(value) || (value.split('.')[1]?.length ?? 0) > places)
      return `需要十进制字符串，小数最多 ${places} 位`;
    // Bounds in the registry are integers. Do not round a fractional overflow through Number.
    const scale = 10n ** BigInt(places);
    const [whole, fraction = ''] = value.split('.');
    const exact = BigInt(whole + fraction.padEnd(places, '0'));
    if (spec.min != null && exact < BigInt(spec.min) * scale || spec.max != null && exact > BigInt(spec.max) * scale)
      return '超出类型范围';
    return;
  } else {
    switch (spec.type) {
      case 'Boolean': return typeof value === 'boolean' ? undefined : '需要布尔值';
      case 'Text': return text(value) ? undefined : '需要非空文字，最多 256 字';
      case 'Enum': return text(value) && list(spec.values).includes(value) ? undefined : '不在枚举范围内';
      case 'Reference': return text(value) && targets.includes(value) ? undefined : '引用目标不存在';
      default: return '未知或非图标量类型';
    }
  }
  if (spec.min != null && value < spec.min || spec.max != null && value > spec.max) return '超出类型范围';
}

function conflict({ snapshot, draft }: GraphContext, ref: string, type: string, field: string) {
  const locks = snapshot.author?.locks;
  if (locks !== undefined && !record(locks)) return '无法确认属性锁';
  const lock = Object.values<Data>(locks ?? {}).find(l => l?.target === ref && l.field === field);
  if (lock) return `创世锁定 · ${lock.policy}`;
  const end = snapshot.world?.elapsed_minutes + (draft.minutes ?? 0);
  for (const [id, timer] of Object.entries<Data>(snapshot.timers ?? {})) {
    if (timer?.owner === ref && !timer.component && timer.field === field && timer.due <= end &&
        !(own(draft.timers, id) && draft.timers[id] === null)) return `与到期任务 ${id} 冲突`;
  }
  // Rule-pack writes conflict with manual writes, unlike graph adjust rules. Never run rule expressions here.
  if (draft.minutes > 0) {
    for (const pack of list<Data>(snapshot.rulesets)) {
      const rule = list<Data>(pack?.rules).find(r => r?.on === 'time_elapsed' && r.select?.type === type &&
        r.select.kind === ref.split(':')[0] && list<Data>(r.effects).some(e => e?.field === field));
      if (rule) return `本轮规则 ${rule.id} 可能写入此属性`;
    }
  }
}

export function graphProperties(ctx: GraphContext) {
  const { snapshot, types, catalog, draft, selection: [group, id] } = ctx;
  if (group !== 'graph.nodes' && group !== 'graph.edges') return null;
  const collection = group === 'graph.nodes' ? 'nodes' : 'edges';
  const kind = collection === 'nodes' ? 'node' : 'edge';
  const ref = `${kind}:${id}`;
  const fact = at(snapshot, ['graph', collection, id]);
  const type = typeof fact?.type === 'string' ? fact.type : '';
  const schema = `${kind}_types`;
  const fields = at(snapshot, ['graph', schema, type, 'fields']);
  const entries = types?.entries ?? {};
  const owner = at(entries, [type]);
  const props = record(fact?.properties) ? fact.properties : {};
  const graph = draft.graph;
  const edits = graph?.property_edits;
  const patch = at(draft, ['graph', 'property_edits', ref]);
  const reason = (() => {
    if (!keyPattern.test(id) || !fact) return '只能编辑基线中已有的图对象';
    if (own(graph?.[collection], id)) return graph[collection][id] === null ? '待移除，请先撤回删除' : '请先撤回整条声明';
    if (own(graph?.[schema], type)) return '请先撤回图类型变更';
    if ([graph, graph?.[collection], graph?.[schema], edits, patch].some(v => v !== undefined && !record(v)))
      return '图草稿结构有误';
    if (!bound(catalog, collection)) return '缺少唯一有效的普通回合属性绑定';
    if (type === 'composition.HasPart' || owner?.definition?.intrinsic) return '内置关系须通过专用动作修改';
    if (!qualified.test(type) || !record(fields) || (owner && owner.kind !== kind)) return '缺少匹配的图类型声明';
    if (kind === 'edge' && Object.values<Data>(snapshot.rewrites?.ledgers ?? {}).some(b => list(b?.relations).includes(type)))
      return '受管存量只能通过守恒转移变更';
    if (!own(edits, ref) && keys(edits).length >= 10240) return '图属性草稿已达对象上限';
  })();

  const rows = [...new Set([...keys(props), ...keys(record(patch) ? patch : {})])].map(name => {
    const path = ['graph', 'property_edits', ref, name];
    const dirty = record(patch) && own(patch, name);
    const edit = dirty ? patch[name] : undefined;
    const base = at(props, [name]);
    // Package types reflect aliases to registered properties. Local graph types reflect fields inline.
    const declaration = at(fields, [name]);
    const alias = at(owner?.definition?.properties, [name]);
    const property = typeof alias === 'string' ? at(entries, [alias]) : undefined;
    const reflected = property?.kind === 'property' ? property.definition : at(owner?.definition?.fields, [name]);
    const typeId = typeof declaration?.type === 'string' ? declaration.type : '';
    const entry = at(entries, [typeId]);
    const spec: Data = record(entry?.definition) ? entry.definition : {};
    const pinned = at(snapshot, ['definitions', 'types', typeId]);
    const targets = spec.type === 'Reference' && ['characters', 'items', 'scenes'].includes(spec.target)
      ? keys(snapshot[spec.target]).filter(k => at(draft, ['changes', spec.target, k]) !== null) : [];
    const allowed = operations.filter(op => list(entry?.capabilities).includes(op) &&
      list(spec.operations === undefined ? ['set'] : spec.operations).includes(op) && (op === 'set' || integer(spec)));
    const blocked = reason || conflict(ctx, ref, type, name) || (() => {
      if (!keyPattern.test(name) || !own(props, name)) return '基线中没有此属性';
      if (!dirty && keys(patch).length >= 24) return '该对象的属性草稿已达上限';
      if (!qualified.test(typeId) || entry?.kind !== 'type' || (owner && reflected?.type !== typeId))
        return '属性声明与类型反射缺失或不一致';
      if (pinned && ['type', 'operations', 'target', 'values', 'min', 'max', 'places'].some(k =>
        JSON.stringify(pinned[k]) !== JSON.stringify(spec[k]))) return '类型反射与档内定义不一致';
      if ([spec.min, spec.max].some(v => v != null && !Number.isSafeInteger(v))) return '类型范围无效';
      if (!allowed.length) return '类型未授权普通回合写入';
      return scalarError(spec, base, targets);
    })();
    const mayAdjust = draft.minutes > 0 && Object.values<Data>(snapshot.graph?.rules ?? {}).some(r =>
      r?.kind === 'adjust' && r.target === type && r.field === name);

    function error(value: any) {
      if (blocked) return blocked;
      if (!record(value)) return allowed.includes('set') ? scalarError(spec, value, targets) : '不允许直接赋值';
      const [op] = keys(value);
      if (keys(value).length !== 1 || (op !== 'increase' && op !== 'decrease') || !allowed.includes(op))
        return '不允许此增减操作';
      const n = value[op];
      if (!Number.isSafeInteger(n) || n <= 0) return '增减量必须是正整数';
      // An adjust rule may change the starting point before the engine applies this delta.
      if (!mayAdjust) return scalarError(spec, base + (op === 'increase' ? n : -n), targets);
      if (spec.min != null && spec.max != null && n > spec.max - spec.min) return '增减量超出类型范围';
    }
    return {
      name, typeId, spec, targets, base, edit, dirty, blocked,
      label: text(declaration?.label) ? declaration.label : name,
      unit: text(declaration?.unit) ? declaration.unit : '',
      operations: blocked ? [] : allowed, error,
      write: (value: unknown) => error(value) ? draft : put(draft, path, value),
      retract: () => dirty ? put(draft, path, undefined) : draft,
    };
  });
  return { ref, reason, rows };
}

export type GraphRow = NonNullable<ReturnType<typeof graphProperties>>['rows'][number];
