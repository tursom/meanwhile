import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, Copy, History, ListOrdered, Plus, RefreshCw, Trash2, X } from 'lucide-react';
import { request } from '../api';
import { SchemaForm } from './SchemaForm';
import './author.css';

type Row = Record<string, any>;
type Options = Record<string, string>;
type Edit = (value: Row) => void;
type Props = { base: string; snapshot: Row; draft: Row; onDraft: Edit; operations?: Row };

const operations: Options = {
  status: '添加状态', set: '设置属性', policy: '修改状态权限', remove_status: '解除状态',
  rule: '声明规则', remove_rule: '移除规则', lock: '锁定属性', unlock: '解除锁定',
  embody: '创建化身', capability: '调整能力与感知', control: '切换控制',
  define: '声明本线类型', install_types: '安装类型包', component: '挂载或编辑组件', mode: '创世模式',
};
const locks = { rule_only: '规则及创作者', author_only: '仅创作者', immutable: '冻结，须先解锁' };
const policies = { normal: '普通剧情、规则及创作者', ...locks };
const audiences = { hidden: '隐藏', self: '本人或持有人', observable: '可观察', public: '公开',
  source: '关系起点', target: '关系终点', endpoints: '关系两端' };
const importance = { critical: '关键', high: '高', normal: '普通', low: '仅详情', none: '不展示' };
const triggers = { turn: '每个普通回合', every: '每隔一段时间', action: '成功动作回执', event: '图事件新增' };
const comparisons = { eq: '等于', ne: '不等于', lt: '小于', le: '小于等于', gt: '大于', ge: '大于等于' };
const conditions = { has_status: '存在状态', missing_status: '不存在状态', ...comparisons };
const effects = { add: '整数增减', set: '设置属性', prevent_decrease: '防止下降', status: '授予状态', remove_status: '解除状态' };
const stackingOptions = { reject: '拒绝', refresh: '刷新', stack: '叠加一层' };

function object(value: any): value is Row {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function list(value: any): any[] {
  return Array.isArray(value) ? value : [];
}

function omit(row: Row, ...keys: string[]) {
  const next = { ...row };
  for (const key of keys) delete next[key];
  return next;
}

export function authorOptions(source?: Row) {
  const legacy = source === undefined;
  const spec = source?.author;
  const schemas = spec?.operations;
  const allowed = (labels: Options, keys: unknown) => Object.fromEntries(Object.entries(labels)
    .filter(([key]) => legacy || list(keys).includes(key)));
  const names = Object.keys(operations).filter(key => {
    const fields = schemas?.[key]?.properties;
    if (fields?.op?.const !== key) return false;
    if (key === 'define') return fields.definitions?.type === 'object' && object(fields.definitions.properties);
    if (key === 'install_types') return fields.packages?.type === 'array' && fields.packages.items?.type === 'string' &&
      Number.isSafeInteger(fields.packages.maxItems) && fields.packages.maxItems > 0;
    if (key === 'capability') return object(spec?.capabilities) && fields.add?.type === 'array' && fields.remove?.type === 'array';
    return true;
  });
  const kinds = legacy ? omit(operations, 'install_types') as Options : allowed(operations, names);
  const rule = schemas?.rule?.properties;
  const variants = (field: Row) => Object.keys(list(field?.anyOf).find(s => s?.discriminator)?.discriminator.mapping ?? {});
  const status = schemas?.status?.properties ?? schemas?.rule?.$defs?.Attach?.properties;
  const max = (n: unknown, fallback: number) => legacy ? fallback : typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 ? n : 0;
  const capabilities: Row = object(spec?.capabilities) ? spec.capabilities : {};
  return {
    legacy, kinds, schemas, capabilities,
    triggers: allowed(triggers, variants(rule?.when)), effects: allowed(effects, variants(rule?.effect)),
    conditions: allowed(conditions, Object.keys(rule?.conditions?.items?.discriminator?.mapping ?? {})),
    locks: allowed(locks, schemas?.lock?.properties?.policy?.enum),
    policies: allowed(policies, schemas?.policy?.properties?.policy?.enum),
    statusPolicies: allowed(policies, status?.policy?.enum), audiences: allowed(audiences, status?.audience?.enum),
    importance: allowed(importance, status?.importance?.enum), stacking: allowed(stackingOptions, status?.stacking?.enum),
    maxOperations: max(spec?.maxOperations, 64), maxIntent: max(spec?.maxIntent, 2048),
    maxConditions: max(rule?.conditions?.maxItems, 8), maxRoles: max(schemas?.rule?.$defs?._Action?.properties?.roles?.maxProperties, 16),
    receipts: list(spec?.receipts).filter((t): t is string => typeof t === 'string'),
  };
}

type Menu = ReturnType<typeof authorOptions>;

function supported(row: Row, menu: Menu) {
  if (!object(row) || typeof row.op !== 'string' || !Object.hasOwn(menu.kinds, row.op)) return false;
  if (!menu.legacy && row.op === 'capability') return [...list(row.add), ...list(row.remove)].every(id =>
    typeof id === 'string' && Object.hasOwn(menu.capabilities, id) && Array.isArray(menu.capabilities[id]?.requires));
  if (row.op === 'rule') return (!row.when || Object.hasOwn(menu.triggers, row.when.kind)) &&
    (!row.effect || Object.hasOwn(menu.effects, row.effect.op)) && list(row.conditions).every(c => Object.hasOwn(menu.conditions, c?.op));
  return true;
}

function blank(op: string, menu?: Menu): Row {
  switch (op) {
    case 'mode': return { op, enabled: true };
    case 'status': return { op, id: '', target: 'world', label: '', value: true };
    case 'policy': return { op, id: '', policy: 'author_only' };
    case 'rule': return { op, id: '', text: '' };
    case 'lock': return { op, id: '', target: '', field: '', policy: 'immutable' };
    case 'set': case 'add': return { op, target: '', field: '', value: op === 'add' ? 1 : 0 };
    case 'prevent_decrease': return { op, target: '', field: '' };
    case 'embody': return { op, id: '', target: '' };
    case 'capability': case 'control': return menu?.schemas?.[op]?.properties?.who ? { op, who: '' } : { op, target: '' };
    case 'component': return { op, target: '', component: '', values: {} };
    case 'define': return { op, definitions: {} };
    case 'install_types': return { op, packages: [] };
    default: return { op, id: '' };
  }
}

function summary(row: Row) {
  const name = Object.hasOwn(operations, row.op) ? operations[row.op] : String(row.op ?? '未知操作');
  const target = row.target ?? row.who ?? row.ref;
  return [name, row.id, row.label || row.name, target, row.field || row.component,
    row.op === 'mode' && (row.enabled ? '开启' : '关闭')].filter(Boolean).join(' · ');
}

function Select({ label, value, options, change }: {
  label: string; value: string; options: Options; change: (value: string) => void;
}) {
  return <label className="au-field">{label}
    <select className="select" aria-label={label} value={value ?? ''} onChange={e => change(e.target.value)}>
      {!Object.hasOwn(options, value) && <option disabled value={value ?? ''}>{String(value ?? '请选择')}</option>}
      {Object.entries(options).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
    </select>
  </label>;
}

function Text({ label, value, change, options, hint, max, multiline }: {
  label: string; value: string; change: (value: string) => void; options?: Options; hint?: string; max?: number; multiline?: boolean;
}) {
  const id = useId();
  const props = { 'aria-label': label, value: value ?? '', placeholder: hint, maxLength: max ?? 2048 };
  return <label className="au-field">{label}
    {multiline ? <textarea className="textarea" {...props} rows={2} onChange={e => change(e.target.value)} />
      : <input className="input" {...props} list={options ? id : undefined} onChange={e => change(e.target.value)} />}
    {options && <datalist id={id}>{Object.entries(options).map(([key, text]) =>
      <option key={key} value={key} label={text || key} />)}</datalist>}
  </label>;
}

function Integer({ label, value, change, min }: {
  label: string; value: number | undefined; change: (n: number | undefined) => void; min?: number;
}) {
  return <label className="au-field">{label}
    <input type="number" className="input" step={1} min={min} value={value ?? ''}
      onChange={e => change(e.target.value === '' ? undefined : e.target.valueAsNumber)} />
  </label>;
}

function Check({ label, checked, change }: { label: string; checked: boolean; change: (b: boolean) => void }) {
  return <label className="au-check"><input type="checkbox" checked={checked} onChange={e => change(e.target.checked)} />{label}</label>;
}

// Candidates only. Existence, generations and permissions are checked by the engine at preview.
function catalog(snapshot: Row, before: Row[], menu: Menu) {
  const refs: Options = { world: '世界' };
  const entities = new Map<string, Row>([['world', snapshot.world]]);
  const statuses: Record<string, Row> = { ...snapshot.author?.statuses };
  const rules: Record<string, Row> = { ...snapshot.author?.rules };
  const locked: Record<string, Row> = { ...snapshot.author?.locks };
  const characters = { ...snapshot.characters };
  let components = { ...snapshot.definitions?.components };
  for (const row of before) {
    if (!supported(row, menu)) continue;
    const id = row.id;
    if (row.op === 'define') components = { ...components, ...row.definitions?.components };
    if (row.op === 'capability') {
      const who = String(row.target ?? row.who).replace(/^character:/, '');
      const actor = characters[who];
      if (actor) characters[who] = { ...actor, observation_sources: row.sources ?? row.observation_sources ?? actor.observation_sources,
        capabilities: [...list(actor.capabilities).filter(c => !list(row.remove).includes(c)), ...list(row.add)] };
    }
    if (typeof id !== 'string' || !/^[a-z][a-z0-9_-]{0,47}$/.test(id)) continue;
    if (row.op === 'status') statuses[id] = row;
    if (row.op === 'remove_status') delete statuses[id];
    if (row.op === 'rule') rules[id] = row;
    if (row.op === 'remove_rule') delete rules[id];
    if (row.op === 'lock') locked[id] = row;
    if (row.op === 'unlock') delete locked[id];
    if (row.op === 'embody') characters[id] = { name: row.name || id };
  }
  const groups: Row = { character: characters, scene: snapshot.scenes, passage: snapshot.passages,
    item: snapshot.items, relationship: snapshot.relationships, node: snapshot.graph?.nodes, edge: snapshot.graph?.edges,
    event: snapshot.graph?.events, status: statuses };
  for (const [kind, rows] of Object.entries(groups)) {
    for (const [id, data] of Object.entries<Row>(rows ?? {})) {
      const ref = `${kind}:${id}`;
      refs[ref] = data.profile?.identity?.name || data.name || data.label || data.type || '';
      entities.set(ref, data);
      if (kind === 'scene') for (const [prefix, entries] of Object.entries({ facility: data.facilities, local: data.locals, detail: data.details })) {
        for (const [key, item] of Object.entries<any>(entries ?? {})) refs[`${prefix}:${id}:${key}`] = item?.name ?? String(item);
      }
    }
  }
  function filter(pattern: RegExp) {
    return Object.fromEntries(Object.entries(refs).filter(([ref]) => pattern.test(ref)));
  }
  const native = filter(/^(world$|(?:character|scene|passage|item|relationship|node|edge):)/);
  const statusIds = Object.fromEntries(Object.entries(statuses).map(([id, row]) => [id, row.label || id]));
  return { snapshot, refs, entities, characters, statusIds, rules, locked, components, native, menu,
    slots: { ...native, ...filter(/^status:/) }, actors: filter(/^character:/), stable: filter(/^(?!(local|detail):)/) };
}

type Context = ReturnType<typeof catalog>;
type EditorProps = { row: Row; edit: Edit; ctx: Context };

function scalarFields(ctx: Context, ref: string) {
  const values = new Map<string, any>();
  const entity = ctx.entities.get(ref);
  if (ref.startsWith('status:')) {
    values.set('value', entity ? entity.value ?? true : undefined);
    return values;
  }
  function collect(data: Row, prefix: string, nested: boolean) {
    for (const [key, value] of Object.entries(data ?? {})) {
      if (!prefix && nested && ['profile', 'archetype', 'capabilities'].includes(key)) continue;
      if (value === null || ['string', 'boolean', 'number'].includes(typeof value)) values.set(prefix + key, value);
      else if (nested && object(value)) collect(value, prefix + key + '.', true);
    }
  }
  if (entity) {
    const graph = /^(node|edge):/.test(ref);
    collect(graph ? entity.properties : entity, '', !graph);
  }
  for (const [name, data] of Object.entries<Row>(ctx.snapshot.components?.[ref] ?? {})) collect(data, `${name}.`, false);
  return values;
}

function Scalar({ row, edit, integer = false }: Omit<EditorProps, 'ctx'> & { integer?: boolean }) {
  const status = row.op === 'status';
  const value = status && !Object.hasOwn(row, 'value') ? true : row.value;
  const kind = integer || value == null ? 'number' : typeof value;
  return <>
    {!integer && <Select label="值类型" value={kind} options={{ boolean: '布尔', number: '整数', string: '文本' }}
      change={type => edit({ ...omit(row, 'min', 'max'), value: type === 'boolean' ? true : type === 'number' ? 0 : '' })} />}
    {kind === 'boolean' ? <Check label="值为真" checked={value} change={v => edit({ ...row, value: v })} />
      : kind === 'string' ? <Text label="文本值" value={value} change={v => edit({ ...row, value: v })} />
      : <Integer label={row.op === 'add' ? '每次增量（可为负）' : '整数值'} value={value}
        change={v => edit({ ...row, value: v ?? null })} />}
    {status && kind === 'number' && ['min', 'max'].map(key => <Integer key={key} label={key === 'min' ? '下限' : '上限'} value={row[key]}
      change={v => edit(v == null ? omit(row, key) : { ...row, [key]: v })} />)}
  </>;
}

function Slot({ row, edit, ctx }: EditorProps) {
  const lock = row.op === 'lock';
  const integer = ['lt', 'le', 'gt', 'ge', 'add', 'prevent_decrease'].includes(row.op);
  const fields = scalarFields(ctx, String(row.target ?? ''));
  const options = Object.fromEntries([...fields].filter(([, v]) => !integer || v == null || typeof v === 'number')
    .map(([key, v]) => [key, v == null ? '未定' : String(v).slice(0, 48)]));
  function address(target: string, field: string) {
    if (target.startsWith('status:')) field = 'value';
    const current = scalarFields(ctx, target).get(field);
    const next = { ...row, target, field };
    if (!lock && !integer && current != null && typeof current !== typeof row.value) edit({ ...next, value: current });
    else edit(next);
  }
  return <>
    <Text label="属性主体" value={row.target} options={lock ? ctx.native : ctx.slots} hint="character:…"
      change={target => address(target, row.field)} />
    <Text label="属性路径" value={row.field} options={options} hint="body.satiety" change={field => address(row.target ?? '', field)} />
    {!lock && row.op !== 'prevent_decrease' && <Scalar row={row} edit={edit} integer={integer} />}
    {fields.has(row.field) && <small className="au-wide">参考值：{String(fields.get(row.field) ?? '未定')}</small>}
  </>;
}

function Status({ row, edit, ctx, rule = false }: EditorProps & { rule?: boolean }) {
  const duration = row.minutes != null ? 'minutes' : row.turns != null ? 'turns' : 'permanent';
  return <>
    <Text label="状态 ID" value={row.id} options={ctx.statusIds} max={48} change={id => edit({ ...row, id })} />
    <Text label="状态名称" value={row.label} max={32} change={label => edit({ ...row, label })} />
    <Text label="附着主体" value={row.target} options={rule ? ctx.stable : ctx.refs} change={target => edit({ ...row, target })} />
    <Select label="重名处理" value={row.stacking ?? 'reject'} options={ctx.menu.stacking}
      change={stacking => edit({ ...row, stacking })} />
    <Scalar row={row} edit={edit} />
    <Select label="期限" value={duration} options={{ permanent: '无固定期限', minutes: '游戏分钟', turns: '剧情回合' }}
      change={key => { const next = omit(row, 'minutes', 'turns'); edit(key === 'permanent' ? next : { ...next, [key]: 1 }); }} />
    {duration !== 'permanent' && <Integer label={duration === 'minutes' ? '持续分钟' : '持续回合'} min={1} value={row[duration]}
      change={n => edit({ ...row, [duration]: n ?? '' })} />}
    <Select label="修改权" value={row.policy ?? 'author_only'} options={ctx.menu.statusPolicies} change={policy => edit({ ...row, policy })} />
    <Select label="可见性" value={row.audience ?? 'hidden'} options={ctx.menu.audiences} change={audience => edit({ ...row, audience })} />
    <Select label="重要性" value={row.importance ?? 'normal'} options={ctx.menu.importance} change={v => edit({ ...row, importance: v })} />
    <Text label="备注（叙述依据）" value={row.note} change={note => edit(note ? { ...row, note } : omit(row, 'note'))} />
  </>;
}

function trigger(kind: string, menu: Menu) {
  const type = menu.legacy || menu.receipts.includes('economy.Paid') ? 'economy.Paid' : menu.receipts[0];
  const defaults: Row = { turn: {}, every: { minutes: 10 }, action: { type }, event: { id: '' } };
  return { kind, ...defaults[kind] };
}

function Trigger({ row, edit, ctx }: EditorProps) {
  const receipts = ctx.menu.legacy ? ['economy.Paid', ...Object.values<Row>(ctx.snapshot.rewrites?.transforms ?? {}).map(t => t.record?.type),
    ...list(ctx.snapshot.turn?.outcomes).map(outcome => outcome.type)].filter(Boolean) : ctx.menu.receipts;
  const receiptNames = Object.fromEntries(receipts.map(t => [t, t]));
  return <>
    <Select label="触发时机" options={ctx.menu.triggers} value={row.kind} change={kind => edit(trigger(kind, ctx.menu))} />
    {row.kind === 'every' && <Integer label="间隔分钟" min={1} value={row.minutes} change={minutes => edit({ ...row, minutes })} />}
    {row.kind === 'event' && <Text label="事件 ID" max={48} value={row.id} change={id => edit({ ...row, id })} />}
    {row.kind === 'action' && <>
      {ctx.menu.legacy ? <Text label="回执类型" value={row.type} options={receiptNames} change={type => edit({ ...row, type })} />
        : <Select label="回执类型" value={row.type} options={receiptNames} change={type => edit({ ...row, type })} />}
      <div className="au-wide au-stack"><small>角色匹配 · {Object.keys(row.roles ?? {}).length} / {ctx.menu.maxRoles}</small>
        <SchemaForm schema={{ type: 'object', propertyNames: ctx.menu.legacy ? { enum: ['actor', 'target', 'recipient'] } : {},
          additionalProperties: { type: 'string', 'x-target': 'roleRefs' } }}
          snapshot={{ ...ctx.snapshot, roleRefs: { ...omit(ctx.stable, ...Object.keys(ctx.statusIds).map(k => `status:${k}`)), external: '' } }}
          value={row.roles ?? {}} onChange={roles => { if (Object.keys(roles).length <= ctx.menu.maxRoles) edit({ ...row, roles }); }} />
      </div>
    </>}
  </>;
}

function Rule({ row, edit, ctx }: EditorProps) {
  const menu = ctx.menu;
  const firstTrigger = Object.keys(menu.triggers)[0], firstEffect = Object.keys(menu.effects)[0];
  const firstCondition = Object.keys(menu.conditions)[0];
  const items = list(row.conditions);
  const executable = !!(row.when || row.effect || items.length);
  const effect = object(row.effect) ? row.effect : {};
  const setEffect = (value: Row) => edit({ ...row, effect: value });
  return <>
    <Text label="规则 ID" value={row.id} max={48} change={id => edit({ ...row, id })} />
    <Text label="规则名称" value={row.label} max={32} change={label => edit(label ? { ...row, label } : omit(row, 'label'))} />
    {Object.hasOwn(ctx.rules, row.id) && <small className="au-wide au-warning">同 ID 将整体替换，清空余数与故障。</small>}
    <Select label="规则类型" value={executable ? 'auto' : 'story'} options={firstTrigger && firstEffect ? { story: '纯叙事', auto: '自动执行' } : { story: '纯叙事' }}
      change={type => edit(type === 'auto' ? { ...omit(row, ...(!row.text ? ['text'] : [])), when: trigger(firstTrigger, menu), effect: blank(firstEffect) }
        : { ...omit(row, 'when', 'conditions', 'effect'), text: row.text ?? '' })} />
    <Text label={executable ? '叙事说明（可选）' : '叙事法则'} multiline value={row.text}
      change={text => edit(!text && executable ? omit(row, 'text') : { ...row, text })} />
    {executable && <>
      <Trigger ctx={ctx} row={row.when ?? {}} edit={when => edit({ ...row, when })} />
      <div className="au-wide au-bar au-divider">
        <strong>条件 · 全部满足</strong><small>{items.length} / {menu.maxConditions}</small>
        <button type="button" className="btn btn-sm" disabled={!firstCondition || items.length >= menu.maxConditions}
          onClick={() => edit({ ...row, conditions: [...items, Object.hasOwn(comparisons, firstCondition)
            ? { ...blank('set'), op: firstCondition } : blank(firstCondition)] })}><Plus size={14} />条件</button>
      </div>
      {items.map((item, i) => {
        const condition = object(item) ? item : {};
        const replace = (next: Row) => edit({ ...row, conditions: items.map((v, j) => j === i ? next : v) });
        const compare = Object.hasOwn(comparisons, condition.op);
        function change(op: string) {
          if (!Object.hasOwn(comparisons, op)) replace({ op, id: condition.id ?? '' });
          else if (!compare) replace({ ...blank('set'), op });
          else replace({ ...condition, op, value: ['eq', 'ne'].includes(op) || typeof condition.value === 'number' ? condition.value : 0 });
        }
        return <div key={i} className="au-wide au-grid au-condition">
          <div className="au-bar"><Select label={`条件 ${i + 1}`} value={condition.op} options={menu.conditions} change={change} />
            <button type="button" title="移除条件" className="btn btn-sm" onClick={() =>
              edit({ ...row, conditions: items.filter((_, j) => i !== j) })}><X size={14} /></button></div>
          {compare ? <Slot row={condition} edit={replace} ctx={ctx} />
            : <Text label="状态 ID" value={condition.id} options={ctx.statusIds} change={id => replace({ ...condition, id })} />}
        </div>;
      })}
      <div className="au-wide au-divider"><strong>执行效果</strong></div>
      <Select label="效果类型" options={menu.effects} value={effect.op} change={op => setEffect(op === 'status'
        ? { ...blank(op), policy: 'rule_only', stacking: 'refresh' } : blank(op))} />
      {effect.op === 'status' ? <Status rule ctx={ctx} row={effect} edit={setEffect} />
        : effect.op === 'remove_status' ? <Text label="解除状态 ID" options={ctx.statusIds} value={effect.id} change={id => setEffect({ ...effect, id })} />
        : <Slot ctx={ctx} row={effect} edit={setEffect} />}
    </>}
  </>;
}

const abilities: Options = {
  'spatial.Located': '位置', 'perception.Local': '本地感知', 'perception.Network': '网络感知',
  'biology.Body': '身体', 'psychology.Mind': '心理', 'cognition.Memory': '记忆', 'cognition.Planner': '计划',
  'cognition.Skills': '技能', 'social.Relations': '关系', 'social.Intimacy': '亲密', 'economy.Wallet': '钱包',
  'inventory.Carrier': '背包', 'equipment.Wearable': '穿戴', 'anatomy.Hands': '双手', 'anatomy.Expression': '表情', 'anatomy.Pose': '动作',
};

function Actor({ row, edit, ctx }: EditorProps) {
  const target = row.target ?? row.who ?? '';
  const who = String(target).replace(/^character:/, '');
  const actor = ctx.characters[who];
  const current = list(actor?.capabilities);
  const added = list(row.add), removed = list(row.remove);
  const available = ctx.snapshot.definitions?.stdlib;
  const choices = ctx.menu.legacy ? new Set([...Object.keys(abilities).filter(id => !available || Object.hasOwn(available, id.split('.')[0])),
    ...current, ...added, ...removed]) : new Set(Object.keys(ctx.menu.capabilities)
      .filter(id => /^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$/.test(id) && Array.isArray(ctx.menu.capabilities[id]?.requires)));
  const sources = row.sources ?? row.observation_sources;
  const network = 'perception.Network';
  const active = (id: string) => added.includes(id) || (current.includes(id) && !removed.includes(id));
  function toggle(id: string, enabled: boolean) {
    const add = added.filter(key => key !== id), remove = removed.filter(key => key !== id);
    if (enabled && !current.includes(id)) add.push(id);
    if (!enabled && current.includes(id)) remove.push(id);
    const next = omit(row, 'add', 'remove');
    if (add.length) next.add = add;
    if (remove.length) next.remove = remove;
    if (!add.includes('spatial.Located')) delete next.scene;
    edit(id === network && !enabled ? omit(next, 'sources', 'observation_sources') : next);
  }
  const updateSources = (ids?: string[]) => {
    const next = omit(row, 'sources', 'observation_sources');
    edit(ids ? { ...next, sources: ids } : next);
  };
  const sites = new Set([...Object.keys(ctx.characters).filter(id => id !== who &&
    list(ctx.characters[id]?.capabilities).includes('perception.Local')), ...list(sources)]);
  return <>
    <Text label="人物实例" value={target} options={ctx.actors} hint="character:…" change={v => edit({
      ...omit(row, 'who', 'target'), [ctx.menu.schemas?.[row.op]?.properties?.who ? 'who' : 'target']: v })} />
    <small>当前受控：{String(ctx.snapshot.controlled_id ?? '无')}</small>
    {row.op === 'capability' && <>
      <div className="au-wide au-divider"><strong>调整后能力</strong></div>
      {[...choices].map(id => <Check key={id} label={`${added.includes(id) ? '＋' : removed.includes(id) ? '−' : ''}${abilities[id] ?? ''} ${id}`}
        checked={active(id)} change={enabled => toggle(id, enabled)} />)}
      {ctx.menu.legacy ? <>
        {active('perception.Local') && !active('spatial.Located') && <small className="au-wide au-warning">本地感知需要位置。</small>}
        {active('anatomy.Hands') && !active('inventory.Carrier') && <small className="au-wide au-warning">双手需要背包。</small>}
      </> : [...choices].filter(active).map(id => {
        const missing = list(ctx.menu.capabilities[id].requires).filter(k => typeof k === 'string' && !active(k));
        return missing.length > 0 && <small key={id} className="au-wide au-warning">{id} 需要 {missing.join('、')}</small>;
      })}
      {added.includes('spatial.Located') && <Text label="初始场景 ID" value={row.scene}
        options={Object.fromEntries(Object.entries<Row>(ctx.snapshot.scenes ?? {}).map(([id, s]) => [id, s.name]))}
        change={scene => edit({ ...row, scene })} />}
      {(active(network) || sources != null) && <div className="au-wide au-stack au-divider">
        <Check label="替换感知授权（空列表撤销全部）" checked={sources != null}
          change={v => updateSources(v ? list(actor?.observation_sources) : undefined)} />
        {sources != null && <div className="au-grid">{[...sites].map(id => <Check key={id} label={`${id} ${ctx.actors[`character:${id}`] ?? ''}`}
          checked={list(sources).includes(id)} change={v => updateSources(v ? [...list(sources), id] : list(sources).filter(k => k !== id))} />)}
          {!sites.size && <small>暂无本地感知站点</small>}</div>}
      </div>}
    </>}
  </>;
}

const string = { type: 'string' }, integer = { type: 'integer' }, boolean = { type: 'boolean' };
const dictionary = (additionalProperties: Row) => ({ type: 'object', additionalProperties });
const record = (properties: Row, ...required: string[]) => ({ type: 'object', properties, required, additionalProperties: false });
const props = dictionary(string);
const definitions = record({
  types: dictionary(record({ base: string, min: integer, max: integer, places: integer, capacity: integer,
    values: { type: 'array', items: string }, operations: { type: 'array', items: { enum: ['set', 'increase', 'decrease'] } } }, 'base')),
  properties: dictionary(record({ type: string, label: string, unit: string, audience: { enum: Object.keys(audiences) },
    importance: { enum: Object.keys(importance) }, lifecycle: dictionary({}) }, 'type', 'label')),
  components: dictionary(record({ properties: props }, 'properties')),
  structs: dictionary(record({ properties: props }, 'properties')),
  nodes: dictionary(record({ properties: props, role: { enum: ['part'] }, slots: dictionary({}) })),
  edges: dictionary(record({ properties: props, source: string, target: string, unique: boolean, allow_self: boolean }, 'source', 'target')),
  archetypes: dictionary(record({ capabilities: { type: 'array', items: string }, components: dictionary(dictionary({})), slots: dictionary({}) })),
});

function Operation({ row, edit, ctx }: EditorProps) {
  const id = (label: string, options?: Options) => <Text label={label} max={48} value={row.id} options={options}
    hint="小写字母开头，最多 48 字符" change={v => edit({ ...row, id: v })} />;
  switch (row.op) {
    case 'status': return <Status ctx={ctx} row={row} edit={edit} />;
    case 'set': return <Slot ctx={ctx} row={row} edit={edit} />;
    case 'policy': return <>{id('状态 ID', ctx.statusIds)}
      <Select label="修改权" options={ctx.menu.policies} value={row.policy} change={policy => edit({ ...row, policy })} /></>;
    case 'remove_status': return <>{id('状态 ID', ctx.statusIds)}<small>同时解除子状态。</small></>;
    case 'rule': return <Rule ctx={ctx} row={row} edit={edit} />;
    case 'remove_rule': return id('规则 ID', Object.fromEntries(Object.entries(ctx.rules).map(([k, r]) => [k, r.label || r.text || k])));
    case 'lock': return <>{id('锁 ID')}
      <Select label="锁定权限" options={ctx.menu.locks} value={row.policy} change={policy => edit({ ...row, policy })} />
      <Slot ctx={ctx} row={row} edit={edit} /></>;
    case 'unlock': return id('锁 ID', Object.fromEntries(Object.entries(ctx.locked).map(([k, r]) => [k, `${r.target} · ${r.field}`])));
    case 'embody': return <>{id('新人物实例 ID')}
      <Text label="化身名称" value={row.name} change={name => edit(name ? { ...row, name } : omit(row, 'name'))} />
      <Text label="绑定主体" value={row.target ?? row.ref} options={ctx.refs} change={target => edit({ ...omit(row, 'ref'), target })} />
      <Check label="立即接管" checked={!!row.control} change={control => edit({ ...row, control })} /></>;
    case 'control': case 'capability': return <Actor row={row} ctx={ctx} edit={edit} />;
    case 'mode': return <Check label="开启本线创世模式" checked={!!row.enabled} change={enabled => edit({ ...row, enabled })} />;
    case 'define': return <div className="au-wide au-stack"><small>本线限定名 · local.*</small>
      <SchemaForm schema={ctx.menu.legacy ? definitions : ctx.menu.schemas.define.properties.definitions} value={row.definitions ?? {}} snapshot={ctx.snapshot}
        onChange={value => edit({ ...row, definitions: value })} /></div>;
    case 'install_types': {
      const schema = ctx.menu.schemas.install_types.properties.packages;
      return <div className="au-wide au-stack"><small>类型包命名空间 · 最多 {schema.maxItems} 个</small>
        <SchemaForm schema={schema} value={row.packages ?? []} snapshot={ctx.snapshot}
          onChange={packages => { if (packages.length <= schema.maxItems) edit({ ...row, packages }); }} /></div>;
    }
    case 'component': {
      const fields = ctx.components[row.component]?.properties ?? {};
      const mounted = ctx.snapshot.components?.[row.target]?.[row.component];
      return <>
        <Text label="组件主体" value={row.target} options={ctx.native} change={target => edit({ ...row, target })} />
        <Text label="组件限定名" value={row.component} options={Object.fromEntries(Object.keys(ctx.components).map(k => [k, k]))}
          change={component => edit({ ...row, component })} />
        <Check label="卸载组件" checked={row.values === null} change={v => edit({ ...row, values: v ? null : {} })} />
        {row.values !== null && <div className="au-stack au-wide">
          {mounted && <button type="button" className="btn btn-sm" onClick={() => edit({ ...row, values: { ...mounted, ...row.values } })}>
            <Copy size={14} />补入现有值</button>}
          <SchemaForm schema={{ type: 'object', properties: Object.fromEntries(Object.keys(fields).map(k => [k, {}])) }}
            snapshot={ctx.snapshot} value={row.values ?? {}} onChange={values => edit({ ...row, values })} />
        </div>}
      </>;
    }
    default: return null;
  }
}

function DraftEditor({ draft, snapshot, onDraft, operations: source }: Omit<Props, 'base'>) {
  const menu = useMemo(() => authorOptions(source), [source]);
  const [selected, select] = useState(0);
  const [requested, setKind] = useState('status');
  const kind = Object.hasOwn(menu.kinds, requested) ? requested : Object.keys(menu.kinds)[0];
  const rows = list(draft.operations);
  const index = Math.min(selected, rows.length - 1);
  const row = rows[index];
  const order = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const container = order.current;
    const item = container?.children[index];
    if (!container || !item) return;
    const bounds = container.getBoundingClientRect(), active = item.getBoundingClientRect();
    container.scrollTop += Math.min(0, active.top - bounds.top) || Math.max(0, active.bottom - bounds.bottom);
  }, [index]);
  const ctx = useMemo(() => catalog(snapshot, rows.slice(0, index), menu), [snapshot, rows, index, menu]);
  const full = !kind || rows.length >= menu.maxOperations;
  function update(next: Row[], at: number) {
    select(Math.max(0, at));
    onDraft({ ...draft, intent: draft.intent ?? '', operations: next });
  }
  function append(next: Row) {
    if (!full && supported(next, menu)) update([...rows, next], rows.length);
  }
  function move(to: number) {
    const next = [...rows];
    next.splice(to, 0, ...next.splice(index, 1));
    update(next, to);
  }
  const existing = kind === 'rule' ? Object.entries<Row>(snapshot.author?.rules ?? {}).filter(([, r]) => supported({ ...r, op: 'rule' }, menu))
    : kind === 'status' && menu.stacking.refresh ? Object.entries<Row>(snapshot.author?.statuses ?? {}).filter(([, s]) => s.source === 'author') : [];
  const reuseLabel = kind === 'rule' ? '从现有规则起草' : '从现有状态起草刷新';
  function reuse(id: string) {
    if (!id) return;
    if (kind === 'rule') {
      append({ op: 'rule', id, ...omit(snapshot.author.rules[id], 'bindings', 'remainder', 'fault') });
      return;
    }
    const status = snapshot.author.statuses[id];
    const spec = omit(status, 'source', 'generation', 'stacks', 'until_minute', 'until_turn');
    if (status.until_minute != null) spec.minutes = status.until_minute - snapshot.world.elapsed_minutes;
    if (status.until_turn != null) spec.turns = status.until_turn - snapshot.tracking.turn;
    append({ op: 'status', id, ...spec, stacking: 'refresh' });
  }
  return <div className="au-stack">
    <Text label="创世意图" max={menu.maxIntent} value={draft.intent} multiline hint="本批设定的目的" change={intent => onDraft({ ...draft, intent, operations: rows })} />
    <div className="au-bar">
      {kind ? <Select label="新增操作" options={menu.kinds} value={kind} change={setKind} /> : <small>没有可用的创世操作</small>}
      <button type="button" className="btn btn-sm btn-primary" disabled={full} onClick={() => append(blank(kind, menu))}><Plus size={15} />添加</button>
      <small>{rows.length} / {menu.maxOperations}</small>
    </div>
    {existing.length > 0 && <select className="select" aria-label={reuseLabel} disabled={full} value="" onChange={e => reuse(e.target.value)}>
      <option value="">{reuseLabel}…</option>
      {existing.map(([id, spec]) => <option value={id} key={id}>{id} · {spec.label || spec.text || spec.when?.kind} {spec.fault}</option>)}
    </select>}
    {rows.length > 0 && <>
      <div className="au-order" ref={order} aria-label="操作顺序">
        {rows.map((value, i) => <button type="button" key={i} aria-pressed={index === i} onClick={() => select(i)}>
          <span>{i + 1}</span>{object(value) ? summary(value) : '无效操作'}</button>)}
      </div>
      <div className="au-bar">
        <strong>操作 {index + 1}</strong>
        <button type="button" className="btn btn-sm" title="上移" disabled={!index} onClick={() => move(index - 1)}><ArrowUp size={14} /></button>
        <button type="button" className="btn btn-sm" title="下移" disabled={index === rows.length - 1} onClick={() => move(index + 1)}><ArrowDown size={14} /></button>
        <button type="button" className="btn btn-sm" title="复制操作" disabled={full || !supported(row, menu)} onClick={() => append(structuredClone(row))}><Copy size={14} /></button>
        <button type="button" className="btn btn-sm btn-danger" title="删除操作" onClick={() => update(rows.filter((_, i) => index !== i), index)}><Trash2 size={14} /></button>
      </div>
      {supported(row, menu) ? <div className="au-grid" key={`${index}:${row.op}`}>
        <Operation row={row} ctx={ctx} edit={value => update(rows.map((v, i) => index === i ? value : v), index)} />
      </div> : <><small role="alert">无法识别或不支持该操作，仅供查看。</small><pre>{JSON.stringify(row, null, 2)}</pre></>}
    </>}
  </div>;
}

type Entry = { node: number; step: number; intent: string; operations: Row[] };

function HistoryView({ base }: { base: string }) {
  const [limit, setLimit] = useState(20);
  const [revision, refresh] = useState(0);
  const [entries, setEntries] = useState<Entry[]>();
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setEntries(undefined);
    setError('');
    request<{ text: string }>(`${base}/author/history?limit=${limit}`, { signal }).then(result => {
      if (signal.aborted) return;
      const records = JSON.parse(result.text)?.history;
      if (!Array.isArray(records) || !records.every(r => object(r) && typeof r.intent === 'string' &&
        Array.isArray(r.operations) && r.operations.every(object))) throw new Error('创世历史格式异常');
      setEntries(records);
    }).catch(reason => { if (!signal.aborted) setError(String(reason)); });
    return () => controller.abort();
  }, [base, limit, revision]);
  return <div className="au-stack">
    <div className="au-bar"><Select label="本线历史" value={String(limit)} options={{ 20: '最近 20 条', 50: '最近 50 条', 100: '最近 100 条' }}
      change={v => setLimit(Number(v))} />
      <button type="button" className="btn btn-sm" title="刷新历史" onClick={() => refresh(v => v + 1)}><RefreshCw size={15} /></button></div>
    {error ? <small role="alert">{error}</small> : !entries ? <small role="status">读取历史中…</small>
      : !entries.length ? <small>本线暂无创世记录</small> : entries.map(entry => <details className="au-record" key={entry.node}>
        <summary><small>第 {entry.step} 步 · 节点 {entry.node} · {entry.operations.length} 项</small><div>{entry.intent}</div></summary>
        {entry.operations.map((op, index) => <details key={index}>
          <summary>{index + 1}. {summary(op)}</summary><pre>{JSON.stringify(op, null, 2)}</pre>
        </details>)}
      </details>)}
  </div>;
}

export function Author({ base, snapshot, draft, onDraft, operations }: Props) {
  const [history, setHistory] = useState(false);
  return <div className="studio-author au-stack">
    <div className="au-bar">
      <button type="button" className="nav-tab" aria-pressed={!history} onClick={() => setHistory(false)}><ListOrdered size={16} />操作草稿</button>
      <button type="button" className="nav-tab" aria-pressed={history} onClick={() => setHistory(true)}><History size={16} />创世历史</button>
      <span className={`badge ${snapshot.author?.mode ? 'badge-accent' : 'badge-muted'}`}>创世模式 · {snapshot.author?.mode ? '开' : '关'}</span>
    </div>
    <div hidden={history}><DraftEditor key={base} draft={draft} snapshot={snapshot} onDraft={onDraft} operations={operations} /></div>
    {history && <HistoryView key={`${base}:${snapshot.step}`} base={base} />}
  </div>;
}
