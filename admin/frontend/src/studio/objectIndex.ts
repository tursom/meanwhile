import { at, keys, list, nativeGroups, own, type Data, type Selection } from './inspectorModel.ts';
import { resolveLabels, resolveOutlineRules, studioViews, valueAtPath } from './studioViews.ts';

export type IndexedObject = {
  path: string[];
  selection: Selection;
  label: string;
  hint: string;
  ref?: string;
  type?: string;
  parent?: Selection;
  value: any;
};
type Group = { title: string; entries: IndexedObject[] };
const labels: Record<string, string> = {
  facilities: '设施', details: '场景细节', locals: '当地人物', memory: '叙述者记忆', pending: '场景排程', timers: '定时器',
  statuses: '创世状态', rules: '规则', locks: '属性锁', waiting: '候场人物', visitors: '来客', resources: '档内资源',
  rulesets: '规则包', rewrites: '图变换', evolution: '世界层', view_widgets: '视图组件', definitions: '类型定义',
  tracking: '生命周期', turn: '上轮记录', generations: '实例代次', author: '创世', long_term: '长期', recent: '近期',
  next: '后续', accounts: '账目', graph: '世界图', layers: '层', facets: '形态', clocks: '时钟', actions: '行动',
};
const titleOf = (key: string) => own(labels, key) ? labels[key] : key;
const text = (v: unknown) => ['string', 'boolean', 'number'].includes(typeof v) ? String(v) : '';
const nested = ['facilities', 'details', 'locals'];
const pathKey = (path: string[]) => JSON.stringify(path);

// Selection stays compatible with the specialist editors. Arbitrary keys are never split on punctuation.
export function selectionFor(path: string[]): Selection {
  const [root, id, field, key] = path;
  if (root === 'world' && path.length === 1) return ['world', ''];
  if (path.length === 2 && (nativeGroups.includes(root) || root === 'components')) return [root, id];
  if (root === 'graph' && path.length === 3 && !id.includes('.')) return [`graph.${id}`, field];
  if (root === 'scenes' && path.length === 4 && nested.includes(field)) return [field, pathKey([id, key])];
  return [`data:${pathKey(path.slice(0, -1))}`, pathKey(path)];
}

export function buildIndex(snapshot: Data, catalog?: Data) {
  const groups = new Map<string, Group>();
  const objects = new Map<string, IndexedObject>();
  const references = new Map<string, Selection>();
  const descriptors = new Map<string, Data>();
  const facts = new Map<string, Data>();
  const views = studioViews(catalog);
  const customLabels = resolveLabels(views);
  const outlineRules = resolveOutlineRules(views);
  const resolveTitle = (key: string) => (own(customLabels, key) ? customLabels[key] : titleOf(key));
  if (catalog?.format === 'studio/1') {
    for (const [rows, out] of [[catalog.collections, descriptors], [catalog.objects, facts]] as const) {
      for (const row of list<Data>(rows)) if (Array.isArray(row?.path)) out.set(pathKey(row.path), row);
    }
  }
  function register(path: string[], title: string, fallback: string, hint = '', parent?: Selection) {
    const selection = selectionFor(path);
    const [group] = selection;
    const decl = descriptors.get(pathKey(path.slice(0, -1)));
    const meta = facts.get(pathKey(path));
    const rule = outlineRules.get(group);
    const value = at(snapshot, path);
    const type = text(meta?.type || (decl?.typeField && value?.[decl.typeField]) || value?.type || value?.archetype);
    const ref = text(meta?.ref);
    const ruleTitle = rule?.title_field ? text(valueAtPath(value, rule.title_field)) : '';
    const ruleSub = rule?.subtitle_field ? text(valueAtPath(value, rule.subtitle_field)) : '';
    const label = ruleTitle || text(decl?.titleField && value?.[decl.titleField]) || text(value?.name) || text(value?.label) || text(value?.summary)
      || text(value?.profile?.identity?.name) || (parent ? text(value) : '') || fallback;
    const entry: IndexedObject = { path, selection, label, hint: ruleSub || hint || type, type, ref, parent, value };
    objects.set(pathKey(selection), entry);
    if (ref) references.set(ref, selection);
    if (!groups.has(group)) groups.set(group, { title, entries: [] });
    groups.get(group)!.entries.push(entry);
  }
  function collection(path: string[], value: any) {
    const desc = descriptors.get(pathKey(path));
    const title = (desc?.label && desc.label !== path.at(-1) ? text(desc.label) : '') || path.map(resolveTitle).join(' · ');
    for (const key of keys(value)) {
      const row = value[key];
      const label = Array.isArray(value) ? text(row?.id) || `#${Number(key) + 1}` : resolveTitle(key);
      const hint = row?.due != null ? `第 ${row.due} 分钟` : '';
      register([...path, key], title, label, hint);
    }
  }
  for (const group of [...nativeGroups, 'components']) collection([group], snapshot[group]);
  for (const scene of keys(snapshot.scenes)) {
    const room = snapshot.scenes[scene];
    for (const field of nested) for (const key of keys(room[field])) {
      register(['scenes', scene, field, key], resolveTitle(field), key, room.name || scene, ['scenes', scene]);
    }
  }
  for (const [root, value] of Object.entries(snapshot)) {
    if (nativeGroups.includes(root) || root === 'components') continue;
    if (root === 'world' || !value || typeof value !== 'object') {
      register([root], '其他数据', resolveTitle(root));
    } else if (['graph', 'author', 'resources', 'evolution'].includes(root)) {
      for (const [key, data] of Object.entries(value)) {
        const path = [root, key];
        const desc = descriptors.get(pathKey(path));
        if (data && typeof data === 'object' && key !== 'catalog' && (root === 'graph' || key === 'waiting'
          || desc?.shape === 'map' || desc?.shape === 'list' || root === 'author')) collection(path, data);
        else register(path, resolveTitle(root), resolveTitle(key));
      }
    } else if (!keys(value).length || (descriptors.get(pathKey([root]))?.shape === 'record' && root !== 'memory')) {
      register([root], '其他数据', resolveTitle(root));
    } else collection([root], value);
  }
  const get = (selection: Selection) => objects.get(pathKey(selection));
  function groupLabel(group: string) {
    const ruleLabel = outlineRules.get(group)?.label;
    if (ruleLabel) return ruleLabel;
    if (own(customLabels, group)) return customLabels[group];
    const path = group.startsWith('graph.') ? ['graph', group.slice(6)] : [group];
    const label = descriptors.get(pathKey(path))?.label;
    return label && label !== path.at(-1) ? text(label) : undefined;
  }
  return { groups, get, references, groupLabel };
}

export type ObjectIndex = ReturnType<typeof buildIndex>;

export function matchesEntry(entry: IndexedObject, filter: string) {
  if (!filter) return true;
  if ([...entry.path, entry.ref, entry.type, entry.hint, entry.label].join(' ').toLowerCase().includes(filter)) return true;
  // Never stringify the locked resource catalog or search inside it on each keystroke.
  if (entry.path[0] === 'resources' && entry.path[1] === 'catalog') return false;
  const matches = (value: any): boolean => value && typeof value === 'object'
    ? keys(value).some(key => key.toLowerCase().includes(filter) || matches(value[key]))
    : text(value).toLowerCase().includes(filter);
  return matches(entry.value);
}
