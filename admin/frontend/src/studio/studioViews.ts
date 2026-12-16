import type { IndexedObject, ObjectIndex } from './objectIndex.ts';

type Data = Record<string, any>;

export type ModeId = '游戏' | '导演' | '创世';
export type ModeWire = 'play' | 'director' | 'author';
export type BuiltinTabId =
  | 'composer'
  | 'map'
  | 'relations'
  | 'graph'
  | 'perspective'
  | 'timeline'
  | 'operations'
  | 'simulation'
  | 'assistant'
  | 'query'
  | 'json'
  | 'maintenance';
export type BuiltinTabKey =
  | '剧情'
  | '地图'
  | '关系'
  | '世界图'
  | '视角'
  | '时间线'
  | '操作'
  | '模拟'
  | 'AI 助手'
  | '查询'
  | 'JSON'
  | '维护';

const MODE_MAP: Record<ModeWire, ModeId> = {
  play: '游戏',
  director: '导演',
  author: '创世',
};

const DEFAULT_MODES: { id: ModeId; key: ModeWire; label: string }[] = [
  { id: '游戏', key: 'play', label: '游戏' },
  { id: '导演', key: 'director', label: '导演' },
  { id: '创世', key: 'author', label: '创世' },
];

const TAB_KEY: Record<BuiltinTabId, BuiltinTabKey> = {
  composer: '剧情',
  map: '地图',
  relations: '关系',
  graph: '世界图',
  perspective: '视角',
  timeline: '时间线',
  operations: '操作',
  simulation: '模拟',
  assistant: 'AI 助手',
  query: '查询',
  json: 'JSON',
  maintenance: '维护',
};

const DEFAULT_BUILTIN_ORDER: BuiltinTabId[] = [
  'composer',
  'map',
  'relations',
  'graph',
  'perspective',
  'timeline',
  'operations',
  'simulation',
  'assistant',
  'query',
  'json',
  'maintenance',
];

export type ResolvedTab = {
  id: string;
  label: string;
  builtin?: BuiltinTabKey;
  panel?: Data;
};

export type OutlineRule = {
  group: string;
  label?: string;
  order?: number;
  collapsed?: boolean;
  hidden?: boolean;
  title_field?: string;
  subtitle_field?: string;
};

export type ComposerConfig = {
  kind: 'narrative' | 'proposal' | 'readonly';
  tabLabel: string;
  inputLabel: string;
  bodyLabel: string;
  showHeader: boolean;
  showPanel: boolean;
  showMinutes: boolean;
};

export function studioViews(catalog?: Data): Data | undefined {
  const views = catalog?.format === 'studio/1' ? catalog.views : undefined;
  return views?.format === 'studio.views/1' && !views.error ? views : undefined;
}

export function resolveModeMenu(views?: Data) {
  const specs = Array.isArray(views?.workspace?.modes) ? views.workspace.modes : [];
  if (!specs.length) return { items: DEFAULT_MODES, defaultMode: '导演' as ModeId };
  const items: { id: ModeId; key: ModeWire; label: string }[] = [];
  for (const row of specs) {
    const key = row?.id as ModeWire;
    if (!Object.hasOwn(MODE_MAP, key) || row.enabled === false) continue;
    const id = MODE_MAP[key];
    items.push({ id, key, label: typeof row.label === 'string' && row.label ? row.label : id });
  }
  if (!items.length) return { items: DEFAULT_MODES, defaultMode: '导演' as ModeId };
  const rawDefault = views?.workspace?.default_mode as ModeWire | undefined;
  const preferred = rawDefault && Object.hasOwn(MODE_MAP, rawDefault) ? MODE_MAP[rawDefault] : undefined;
  const defaultMode =
    (preferred && items.some((m) => m.id === preferred) && preferred) ||
    (items.some((m) => m.id === '导演') && '导演') ||
    items[0].id;
  return { items, defaultMode };
}

export function resolveComposer(views?: Data): ComposerConfig {
  const raw = views?.workspace?.composer;
  const kind = raw?.kind === 'proposal' || raw?.kind === 'readonly' ? raw.kind : 'narrative';
  const isProposal = kind === 'proposal';
  return {
    kind,
    tabLabel: typeof raw?.tab_label === 'string' && raw.tab_label ? raw.tab_label : isProposal ? '变更与记录' : '剧情',
    inputLabel: typeof raw?.input_label === 'string' && raw.input_label ? raw.input_label : isProposal ? '变更说明' : '玩家输入',
    bodyLabel: typeof raw?.body_label === 'string' && raw.body_label ? raw.body_label : isProposal ? '详情与正文' : '回合正文',
    showHeader: typeof raw?.show_header === 'boolean' ? raw.show_header : !isProposal,
    showPanel: typeof raw?.show_panel === 'boolean' ? raw.show_panel : !isProposal,
    showMinutes: typeof raw?.show_minutes === 'boolean' ? raw.show_minutes : !isProposal,
  };
}

export function resolveTabs(views: Data | undefined, { author, player }: { author: boolean; player: boolean }) {
  const composer = resolveComposer(views);
  if (author) {
    const tabs: ResolvedTab[] = [
      { id: '创世', label: '创世', builtin: '剧情' },
      { id: '查询', label: '查询', builtin: '查询' },
      { id: 'JSON', label: 'JSON', builtin: 'JSON' },
    ];
    return { tabs, defaultTab: '创世' };
  }
  if (player) {
    const tabs: ResolvedTab[] = [{ id: '剧情', label: composer.tabLabel, builtin: '剧情' }];
    return { tabs, defaultTab: '剧情' };
  }
  const workspace = views?.workspace;
  const rawIds: BuiltinTabId[] =
    Array.isArray(workspace?.tabs) && workspace.tabs.length ? workspace.tabs : DEFAULT_BUILTIN_ORDER;
  const tabIds: BuiltinTabId[] = [...new Set(rawIds.filter((t): t is BuiltinTabId => Object.hasOwn(TAB_KEY, t)))];
  if (!tabIds.includes('json')) tabIds.push('json');
  const labels: Data = workspace?.tab_labels ?? {};
  const builtinTabs: ResolvedTab[] = tabIds.map((tid) => {
    const builtin = TAB_KEY[tid];
    const custom = typeof labels[tid] === 'string' && labels[tid] ? labels[tid] : undefined;
    const label = custom || (tid === 'composer' ? composer.tabLabel : builtin);
    return { id: builtin, label, builtin };
  });
  const panels: Data[] = Array.isArray(views?.panels) ? views.panels : [];
  const earlyPanels: ResolvedTab[] = [];
  const latePanels: ResolvedTab[] = [];
  for (const panel of panels) {
    if (!panel || typeof panel.id !== 'string' || typeof panel.label !== 'string') continue;
    const tab: ResolvedTab = { id: `panel:${panel.id}`, label: panel.label, panel };
    if ((panel.order ?? 0) <= 0) earlyPanels.push(tab);
    else latePanels.push(tab);
  }
  const composerIdx = builtinTabs.findIndex((t) => t.id === '剧情');
  const insertEarlyAt = composerIdx >= 0 ? composerIdx + 1 : 0;
  const withEarly = [
    ...builtinTabs.slice(0, insertEarlyAt),
    ...earlyPanels,
    ...builtinTabs.slice(insertEarlyAt),
  ];
  const opsIdx = withEarly.findIndex((t) => t.id === '操作');
  const insertLateAt = opsIdx >= 0 ? opsIdx : withEarly.length;
  const tabs = [...withEarly.slice(0, insertLateAt), ...latePanels, ...withEarly.slice(insertLateAt)];
  return { tabs, defaultTab: tabs[0]?.id ?? '剧情' };
}

export function resolveOutlineRules(views?: Data): Map<string, OutlineRule> {
  const map = new Map<string, OutlineRule>();
  const rows = Array.isArray(views?.outline) ? views.outline : [];
  for (const row of rows) {
    if (row && typeof row.group === 'string') map.set(row.group, row as OutlineRule);
  }
  return map;
}

export function resolveLabels(views?: Data): Record<string, string> {
  return views?.labels && typeof views.labels === 'object' ? views.labels : {};
}

export function valueAtPath(obj: any, path?: string): any {
  if (!obj || typeof obj !== 'object' || !path) return undefined;
  let current = obj;
  for (const seg of path.split('.')) {
    if (!current || typeof current !== 'object' || !Object.hasOwn(current, seg)) return undefined;
    current = current[seg];
  }
  return current;
}

export function collectionEntries(index: ObjectIndex, collection: string, types?: string[]): IndexedObject[] {
  const candidates = [collection, `graph.${collection}`];
  let rows: IndexedObject[] = [];
  for (const key of candidates) {
    const group = index.groups.get(key);
    if (group) {
      rows = group.entries;
      break;
    }
  }
  if (!rows.length) {
    for (const group of index.groups.values()) {
      const matched = group.entries.filter((entry) => entry.path.join('.') === collection);
      if (matched.length) {
        rows = matched;
        break;
      }
    }
  }
  if (!types?.length) return rows;
  const allowed = new Set(types);
  return rows.filter((entry) => entry.type && allowed.has(entry.type));
}

export function matchInspectors(
  views: Data | undefined,
  { group, type, capabilities }: { group: string; type?: string; capabilities?: string[] },
): Data[] {
  const rows = Array.isArray(views?.inspectors) ? views.inspectors : [];
  const caps = new Set(capabilities ?? []);
  return rows.filter((item) => {
    const match = item?.match;
    if (!match || typeof match !== 'object') return false;
    if (match.group && match.group !== group && `graph.${match.group}` !== group) return false;
    if (match.type && match.type !== type) return false;
    if (match.capability && !caps.has(match.capability)) return false;
    return true;
  });
}
