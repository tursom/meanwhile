import type { components } from '../gen/api';

type Summary = components['schemas']['CompiledSummary'];
type Permission = components['schemas']['ActionInfo']['required_perm'];

export const categories = {
  component: '组件', relation: '关系', action: '动作', query: '查询', view: '视图',
};
export type Kind = keyof typeof categories;
export type Grouping = 'namespace' | 'kind';

export const permissions: Record<Permission, string> = {
  read: '读取', write: '写入', approve: '审批', author: '创作', export: '导出', system_sync: '系统同步',
};

export interface Field {
  name: string;
  type: string;
  min?: number;
  max?: number;
  defaultValue?: string;
}

interface Component {
  id: number;
  target: string;
  role: string;
  ephemeral?: boolean;
  edgeIndex?: boolean;
  requires: number[];
}

export interface Definition {
  key: string;
  name: string;
  namespace: string;
  label: string;
  kind: Kind;
  fields: Field[];
  component?: Component;
  permission?: Permission;
  raw: unknown;
  search: string;
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function fieldsOf(fields: unknown): Field[] {
  if (!record(fields)) return [];
  return Object.entries(fields).map(([name, value]) => {
    const spec = record(value) ? value : { type: value };
    const field: Field = { name, type: typeof spec.type === 'string' ? spec.type : '类型未知' };
    if (typeof spec.min === 'number') field.min = spec.min;
    if (typeof spec.max === 'number') field.max = spec.max;
    if (Object.hasOwn(spec, 'default')) field.defaultValue = JSON.stringify(spec.default);
    return field;
  });
}

function componentOf({ id, schema }: components['schemas']['ComponentInfo']): Component {
  const { target, role, ephemeral, edge_index, requires } = schema;
  const result: Component = {
    id,
    target: target === 'node' ? '节点' : target === 'edge' ? '关系' : target === 'any' ? '节点或关系' : '未知',
    role: role === 'primary' ? '主组件' : role === 'auxiliary' ? '辅助组件' : '未知',
    requires: Array.isArray(requires) ? [...new Set(requires.filter((x): x is number => Number.isInteger(x)))] : [],
  };
  if (typeof ephemeral === 'boolean') result.ephemeral = ephemeral;
  if (typeof edge_index === 'boolean') result.edgeIndex = edge_index;
  return result;
}

function definition(kind: Kind, name: string, raw: unknown, fields: unknown, component?: Component, permission?: Permission): Definition {
  const split = name.lastIndexOf('.');
  const namespace = split < 0 ? '未分组' : name.slice(0, split);
  const label = name.slice(split + 1);
  const result: Definition = {
    kind, key: `${kind}:${name}`, name, namespace, label, raw, fields: fieldsOf(fields), search: '',
  };
  const terms = [name, categories[kind], kind, ...result.fields.flatMap(f => [f.name, f.type])];
  if (component) {
    result.component = component;
    terms.push(`#${component.id}`, component.target, component.role);
    if (component.ephemeral) terms.push('临时');
    if (component.edgeIndex) terms.push('关系索引');
  }
  if (permission) {
    result.permission = permission;
    terms.push(permission, permissions[permission]);
  }
  result.search = terms.join(' ').toLowerCase();
  return result;
}

export function buildAtlas(schema: Summary) {
  const items: Definition[] = [];
  const ids = new Map<number, Definition>();
  for (const [name, info] of Object.entries(schema.schemas)) {
    const kind = info.schema.target === 'edge' ? 'relation' : 'component';
    const item = definition(kind, name, info, info.schema.fields, componentOf(info));
    ids.set(info.id, item);
    items.push(item);
  }
  for (const [name, action] of Object.entries(schema.ops.actions)) {
    items.push(definition('action', name, action, action.params, undefined, action.required_perm));
  }
  for (const [name, params] of Object.entries(schema.ops.queries)) items.push(definition('query', name, params, params));
  for (const [name, params] of Object.entries(schema.views)) items.push(definition('view', name, params, params));

  // The compiler replaces qualified requires names with component IDs, including ID 0.
  // Parameter types such as ref(edge) do not identify a specific component.
  const links: { source: Definition; target: Definition }[] = [];
  const counts: Record<Kind, number> = { component: 0, relation: 0, action: 0, query: 0, view: 0 };
  const adjacent = new Map(items.map(item => [item.key, {
    dependencies: [] as Definition[], dependents: [] as Definition[], missing: [] as number[],
  }]));
  for (const item of items) {
    counts[item.kind]++;
    for (const id of item.component?.requires ?? []) {
      const target = ids.get(id);
      const neighbors = adjacent.get(item.key)!;
      if (!target) {
        neighbors.missing.push(id);
        continue;
      }
      links.push({ source: item, target });
      neighbors.dependencies.push(target);
      adjacent.get(target.key)!.dependents.push(item);
    }
  }
  return { items, counts, adjacent, links };
}

export type AtlasModel = ReturnType<typeof buildAtlas>;

export function searchDefinitions(items: Definition[], query: string, kind: Kind | '') {
  const words = query.toLowerCase().trim().split(/\s+/);
  return items.filter(item => (!kind || item.kind === kind) && words.every(word => item.search.includes(word)));
}

export function groupDefinitions(items: Definition[], by: Grouping) {
  const groups = new Map<string, Definition[]>();
  for (const item of items) {
    const group = by === 'kind' ? categories[item.kind] : item.namespace;
    const list = groups.get(group) ?? [];
    list.push(item);
    groups.set(group, list);
  }
  return groups;
}

export function focusDefinition(model: AtlasModel, matches: Definition[], selected: string) {
  const degree = (item: Definition) => {
    const edges = model.adjacent.get(item.key)!;
    return edges.dependencies.length + edges.dependents.length;
  };
  return matches.find(item => item.key === selected) ?? matches.reduce<Definition | undefined>(
    (best, item) => !best || degree(item) > degree(best) ? item : best, undefined,
  );
}
