import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  ArrowRight, ArrowRightLeft, BookOpen, Box, ChevronRight, CircleUserRound, Component, DoorOpen, Globe2, Network,
  ChevronLeft, Database, Landmark, MapPin, Package, Plus, RotateCcw, Search, Tags, Trash2, Users, X, type LucideIcon,
} from 'lucide-react';
import { fieldLabel, SchemaForm } from './SchemaForm';
import { GraphProperties } from './GraphProperties';
import { matchesEntry, type ObjectIndex } from './objectIndex';
import { FieldTree, RemainingFields } from './SnapshotFields';
import { DeclarativeInspector } from './DeclarativeViews';
import { resolveOutlineRules, studioViews } from './studioViews';
import {
  allowedAudience, at, doorNames, extensionPath, forObject, keys, list, nativeGroups, objectPath, own, ownerOf, put,
  subject, validValue, valueSpec, type Data, type InspectorProps, type Model, type Selection,
} from './inspectorModel';
import './inspector.css';

const icons: Record<string, LucideIcon> = {
  world: Globe2, characters: CircleUserRound, scenes: MapPin, passages: DoorOpen, items: Package,
  relationships: Users, extensions: Tags, components: Component, 'graph.events': BookOpen, 'graph.nodes': Box, facilities: Landmark,
};
const groupTitle = (group: string) => fieldLabel(group.replace(/^graph\./, ''));
const creatable = ['scenes', 'passages', 'items', 'relationships'];
type IndexedProps = InspectorProps & { index: ObjectIndex; model: Model };
const Context = createContext<(IndexedProps & { m: Model }) | null>(null);
const useInspector = () => useContext(Context)!;

function Tool({ title, icon: Icon, run }: { title: string; icon: LucideIcon; run: () => void }) {
  return <button type="button" className="mi-tool" title={title} aria-label={title} onClick={run}><Icon size={14} /></button>;
}

export function Outline(props: IndexedProps) {
  const { snapshot, draft, selection: [selected, key], onSelect, index, model: m, catalog } = props;
  const views = studioViews(catalog);
  const outlineRules = resolveOutlineRules(views);
  const [query, search] = useState('');
  const [folded, fold] = useState<Record<string, boolean>>({});
  const [pages, setPages] = useState<Record<string, number>>({});
  const tree = useRef<HTMLDivElement>(null);
  const size = 60;
  const filter = query.trim().toLowerCase();
  useEffect(() => {
    fold(old => ({ ...old, [selected]: false }));
    setPages(old => {
      const next = { ...old };
      delete next[selected];
      return next;
    });
    const id = requestAnimationFrame(() => {
      const leaf = tree.current?.querySelector('.mi-leaf[aria-pressed=true]');
      if (!leaf && tree.current?.querySelector('input')?.value) search('');
      else leaf?.scrollIntoView({ block: 'nearest' });
    });
    return () => cancelAnimationFrame(id);
  }, [selected, key]);
  const rawGroups = [...new Set([...m.outlineGroups, ...index.groups.keys()])];
  const orderedGroups = rawGroups
    .map((group, idx) => ({ group, idx, order: outlineRules.get(group)?.order }))
    .sort((a, b) => {
      if (a.order != null && b.order != null) return a.order - b.order || a.idx - b.idx;
      if (a.order != null) return -1;
      if (b.order != null) return 1;
      return a.idx - b.idx;
    })
    .map(item => item.group);
  const sections = orderedGroups.map(group => {
    const rule = outlineRules.get(group);
    if (rule?.hidden && !filter && selected !== group) return null;
    const indexed = index.groups.get(group);
    const general = !m.outlineGroups.includes(group);
    const title = rule?.label || (general ? indexed!.title : index.groupLabel(group) ?? groupTitle(group));
    const Icon = icons[group] ?? (general ? Database : Network);
    const graph = group.startsWith('graph.');
    const ids = general ? indexed!.entries.map(row => row.selection[1]) : group === 'world' ? [''] : group === 'extensions' ? m.extensionOwners :
      group === 'components' ? m.componentOwners : m.ids(group);
    if (graph && !ids.length && group !== 'graph.events') return null;
    const defaultCollapsed = rule?.collapsed ?? ((general || ids.length > 40) && selected !== group);
    const collapsed = !filter && (folded[group] ?? defaultCollapsed);
    const rows = collapsed ? [] : ids.map(id => {
      const entry = index.get([group, id]);
      if (general) {
        const { label, hint, path, ref } = entry!;
        return { id, label, hint, changed: false, controlled: false, details: [title, label, hint, ref, ...path].join(' ') };
      }
      if (graph) {
        const row = m.graphRecord(group, id);
        const label = rule?.title_field && entry?.label ? entry.label : (row.label === id ? entry?.label ?? id : row.label);
        const hint = rule?.subtitle_field && entry?.hint ? entry.hint : row.hint;
        const details = [title, label, id, hint, ...row.search].join(' ');
        return { id, label, hint, changed: row.changed, details, controlled: false };
      }
      const extra = group === 'extensions' ? m.extensions(id) : group === 'components' ? m.components(id) : null;
      const label = extra ? m.ownerName(id) : (rule?.title_field && entry?.label) || m.name(group, id);
      const actor = group === 'characters';
      const room = actor ? m.here(id) : group === 'items' ? m.roomOf(id) : undefined;
      const hint = (rule?.subtitle_field && entry?.hint) || (extra ? `${keys(extra).length}` : group === 'passages' ? doorNames[m.object(group, id).door] :
        room ? m.name('scenes', room) : actor ? '无位置' : group === 'relationships' ? m.object(group, id).identity : '');
      const changed = group === 'extensions' ? at(draft.changes, extensionPath(id)) : group === 'components'
        ? draft.components?.[id] : m.edit(group, id) || (actor && (m.route(id).length || m.payments.some(p => p?.from === id || p?.to === id)));
      const details = [title, label, id, hint, entry?.ref, entry?.type, ...keys(extra), ...Object.values(extra ?? {}).map((e: any) => e?.label)].join(' ');
      return { id, label, hint, changed, details, controlled: actor && id === snapshot.controlled_id };
    }).filter(row => {
      if (!filter || row.details.toLowerCase().includes(filter)) return true;
      const entry = index.get([group, row.id]);
      return entry && matchesEntry(entry, filter);
    });
    if (filter && !rows.length) return null;
    const last = Math.ceil(rows.length / size) - 1;
    const active = group === selected ? rows.findIndex(row => row.id === key) : -1;
    const page = Math.max(0, Math.min(last, pages[group] ?? Math.floor(active / size)));
    const canCreate = creatable.includes(group) && m.enabled(group);
    return <section key={group}>
      {group !== 'world' && <div className="mi-row mi-group">
        <button type="button" aria-expanded={!collapsed} disabled={!!filter} onClick={() => fold({ ...folded, [group]: !collapsed })}>
          <ChevronRight size={13} /><Icon size={14} />{title}<small>{collapsed ? ids.length : rows.length}</small>
        </button>
        {canCreate && <Tool icon={Plus} title={`新建${title}`} run={() => onSelect(['create', group])} />}
      </div>}
      {!collapsed && last > 0 && <div className="mi-row mi-pages">
        <button type="button" className="mi-tool" title="上一批" disabled={!page} onClick={() => setPages({ ...pages, [group]: page - 1 })}><ChevronLeft size={14} /></button>
        <small>{page + 1} / {last + 1}</small>
        <button type="button" className="mi-tool" title="下一批" disabled={page === last} onClick={() => setPages({ ...pages, [group]: page + 1 })}><ChevronRight size={14} /></button>
      </div>}
      {rows.slice(page * size, (page + 1) * size).map(({ id, label, hint, changed, controlled, details }) =>
        <button type="button" className="mi-leaf" key={id} title={details} aria-pressed={selected === group && id === key}
          onClick={() => onSelect([group, id])}>
          {group === 'world' && <Globe2 size={15} />}
          {controlled && <span className="mi-player" title="受控人物">主</span>}
          <span>{label}</span>{hint && <small>{String(hint)}</small>}{changed && <i title="草稿已更改" />}
        </button>)}
    </section>;
  });
  return <div className="mi-tree" ref={tree}>
    <div className="mi-search mi-row"><Search size={14} /><input aria-label="搜索世界大纲" placeholder="搜索名称、摘要或 ID" value={query}
      onChange={e => { search(e.target.value); setPages({}); }} />{query && <Tool icon={X} title="清空搜索" run={() => { search(''); setPages({}); }} />}</div>
    {filter && <small>搜索当前节点 · 不含锁定资源目录正文</small>}
    {sections.some(Boolean) ? sections : <p className="mi-note">没有匹配的对象</p>}
  </div>;
}

function Field({ label, children, dirty, reset }: { label: string; children: ReactNode; dirty?: boolean; reset?: () => void }) {
  return <div className="mi-field"><div className="mi-row"><span>{label}</span>{dirty && reset &&
    <Tool title={`撤回${label}`} icon={RotateCcw} run={reset} />}</div>{children}</div>;
}

function Link({ to, children }: { to: Selection; children?: ReactNode }) {
  const { m, onSelect } = useInspector();
  return <button type="button" className="mi-link" title={to[1]} onClick={() => onSelect(to)}>
    {children ?? m.name(...to)}<ArrowRight size={12} /></button>;
}

function Options({ group, ids }: { group: string; ids: string[] }) {
  const { m } = useInspector();
  return ids.map(id => <option key={id} value={id}>{m.name(group, id)} · {id}</option>);
}

function Create({ group }: { group: string }) {
  const { draft, snapshot, m, onDraft, onSelect } = useInspector();
  const [id, setId] = useState('');
  const [name, setName] = useState('');
  const relation = group === 'relationships';
  const passage = group === 'passages';
  const endpoints = relation ? m.social : m.rooms;
  const [a, setA] = useState(endpoints[0] ?? '');
  const [b, setB] = useState(endpoints[1] ?? '');
  const [door, setDoor] = useState('open');
  const [room, setRoom] = useState(m.here(snapshot.controlled_id) ?? m.rooms[0] ?? '');
  if (!creatable.includes(group) || !m.enabled(group)) return <p>当前世界不支持此操作。</p>;
  const key = relation ? `${a}->${b}` : id;
  const item = group === 'items';
  const duplicate = passage && m.ids('passages').some(edge => {
    const p = m.object('passages', edge);
    return (p.a === a && p.b === b) || (p.b === a && p.a === b);
  });
  const error = (passage || relation) && endpoints.length < 2 ? (relation ? '需要两位具有社交能力的实体' : '需要至少两个场景') :
    item && !m.rooms.includes(room) ? '需要明确的放置场景' : (relation || passage) &&
      (a === b || !endpoints.includes(a) || !endpoints.includes(b)) ? '请选择不同端点' :
      duplicate ? '场景间已有通道' : m.ids(group).includes(key) ? '已存在相同 ID' :
        id && !/^[a-z][a-z0-9_-]{0,47}$/.test(id) ? '使用小写字母开头，可含数字、下划线和短横线' : '';
  function create() {
    const data = passage ? { a, b, door } : relation ? { identity: name.trim(), impressions: [], promises: [] } :
      item ? { name: name.trim(), location: { scene: room, relation: 'at' } } : { name: name.trim() };
    onDraft(put(draft, ['changes', group, key], data));
    onSelect([group, key]);
  }
  return <div className="mi-stack">
    <strong>新建{groupTitle(group)}</strong>
    {!relation && <Field label="实例 ID"><input aria-label="实例 ID" maxLength={48} value={id} onChange={e => setId(e.target.value)} /></Field>}
    {(passage || relation) && <div className="mi-grid">{[a, b].map((v, i) => {
      const label = (passage ? ['场景 A', '场景 B'] : ['发起者', '对象'])[i];
      return <Field key={i} label={label}><select aria-label={label} value={v} onChange={e => (i ? setB : setA)(e.target.value)}>
        <Options group={relation ? 'characters' : 'scenes'} ids={endpoints} /></select></Field>;
    })}</div>}
    {passage ? <Field label="门状态"><select aria-label="门状态" value={door} onChange={e => setDoor(e.target.value)}>
      {keys(doorNames).map(k => <option key={k} value={k}>{doorNames[k]}</option>)}</select></Field> :
      <Field label={relation ? '关系身份' : '名称'}><input aria-label={relation ? '关系身份' : '名称'} value={name} onChange={e => setName(e.target.value)} /></Field>}
    {item && <Field label="放置场景"><select aria-label="放置场景" value={room} onChange={e => setRoom(e.target.value)}>
      <Options group="scenes" ids={m.rooms} /></select></Field>}
    {error && <span className="mi-error">{error}</span>}
    <button type="button" className="btn btn-sm btn-primary" disabled={!!error || !key || (!passage && !name.trim())} onClick={create}>
      <Plus size={14} />加入草稿</button>
  </div>;
}

function Section({ title, children, open = true }: { title: string; children: ReactNode; open?: boolean }) {
  const [shown, setShown] = useState(open);
  return <section className="mi-section">
    <button className="mi-summary" type="button" aria-expanded={shown} onClick={() => setShown(!shown)}>
      <ChevronRight size={14} />{title}</button>
    {shown && <div className="mi-stack">{children}</div>}
  </section>;
}

type InputProps = { label: string; field: string; options?: Record<string, string>; numeric?: boolean; multiline?: boolean;
  required?: boolean; min?: number; max?: number; clears?: string; fallback?: any };

function Input({ label, field, options, numeric, multiline, required, min, max, clears, fallback }: InputProps) {
  const { draft, onDraft, snapshot, selection } = useInspector();
  const parent = objectPath(selection);
  const path = [...parent, ...field.split('.')];
  const change = at(draft.changes, path);
  const old = fallback === undefined ? at(snapshot, path) : fallback;
  const value = change === undefined ? old : change;
  const delta = value?.increase ?? value?.decrease;
  const display = delta != null ? Number(old) + (value.increase ? delta : -delta) : value;
  function update(v: any) {
    let next = put(draft, ['changes', ...path], v);
    if (clears && v) next = put(next, ['changes', ...parent, clears], null);
    onDraft(next);
  }
  const props = { 'aria-label': label, value: display ?? '', onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => {
    const v = e.target.value;
    update(!v && !required ? field === 'weekday' ? undefined : null : numeric ? Number(v) : v);
  } };
  return <Field label={label} dirty={change !== undefined} reset={() => update(undefined)}>
    {options ? <select {...props}>{!required && <option value="">未设定</option>}
      {keys(options).map(k => <option key={k} value={k}>{String(options[k])}</option>)}</select> :
      multiline ? <textarea rows={2} {...props} /> : <input type={numeric ? 'number' : 'text'} min={min} max={max} {...props} />}
  </Field>;
}

function Connections({ room, who }: { room: string; who?: string }) {
  const { m, draft, onDraft } = useInspector();
  const edges = m.ids('passages').filter(key => {
    const { a, b } = m.object('passages', key);
    return room === a || room === b;
  });
  const route = who ? m.route(who) : [];
  const move = (steps: string[]) => onDraft(put(draft, ['routes', who!], steps.length ? steps : undefined));
  return <Section title={who ? '移动路线' : '相邻场景'}>
    {who && <div className="mi-row"><div className="mi-grow">
      {[m.base('characters', who).spatial.scene, ...route].map(id => m.name('scenes', id)).join(' → ')}
    </div>{!!route.length && <><Tool title="撤回一步" icon={RotateCcw} run={() => move(route.slice(0, -1))} />
      <Tool title="清空路线" icon={X} run={() => move([])} /></>}</div>}
    {!edges.length && <span className="mi-note">没有相邻通道</span>}
    {edges.map(key => {
      const { a, b, door } = m.object('passages', key);
      const dest = a === room ? b : a;
      return <div key={key} className="mi-row">
        <div className="mi-grow"><Link to={['scenes', dest]} /></div>
        <Link to={['passages', key]}>{doorNames[door] || key}</Link>
        {who && <button className="btn btn-sm" type="button" disabled={door !== 'open'} onClick={() => move([...route, dest])}>
          <Plus size={13} />途经</button>}
      </div>;
    })}
  </Section>;
}

function Payment({ who }: { who: string }) {
  const { m, draft, onDraft } = useInspector();
  const [out, setOut] = useState(true);
  const [other, setOther] = useState('external');
  const [amount, setAmount] = useState('');
  const [reason, setReason] = useState('');
  const from = out ? who : other;
  const to = out ? other : who;
  const tooMuch = from !== 'external' && +amount > m.balance(from);
  const update = (next: Data[]) => onDraft(put(draft, ['payments'], next.length ? next : undefined));
  return <Section title={`收支 · 余额 ${m.balance(who)}`} open={false}>
    {m.payments.map((p, i) => (p?.from === who || p?.to === who) && <div className="mi-row" key={i}>
      <span className="mi-grow">{p.from === who ? '−' : '+'}{String(p.amount)} · {String(p.reason)}</span>
      <Tool icon={Trash2} title="移除支付" run={() => update(m.payments.filter((_, index) => index !== i))} /></div>)}
    <div className="mi-row"><button type="button" className="btn btn-sm" onClick={() => setOut(!out)}>
      <ArrowRightLeft size={13} />{out ? '付给' : '收自'}</button>
      <select aria-label="交易对方" value={other} onChange={e => setOther(e.target.value)}><option value="external">外部</option>
        <Options group="characters" ids={m.wallets.filter(id => id !== who)} /></select></div>
    <div className="mi-grid"><Field label="金额"><input aria-label="金额" type="number" min={1} value={amount} onChange={e => setAmount(e.target.value)} /></Field>
      <Field label="事由"><input aria-label="事由" value={reason} onChange={e => setReason(e.target.value)} /></Field></div>
    {tooMuch && <span className="mi-error">付款方余额不足</span>}
    <button type="button" className="btn btn-sm" disabled={!reason.trim() || !Number.isSafeInteger(+amount) || +amount <= 0 || tooMuch}
      onClick={() => {
        update([...m.payments, { from, to, amount: +amount, reason: reason.trim() }]);
        setAmount(''); setReason('');
      }}><Plus size={14} />添加支付</button>
  </Section>;
}

function Transfer({ id }: { id: string }) {
  const { m, onDraft } = useInspector();
  const room = m.roomOf(id);
  const holder = m.holders.get(id);
  return <div className="mi-row">
    <div className="mi-grow"><Link to={['items', id]} /></div>
    {m.misplaced(id) ? <span className="mi-error">跨场景取放</span> : room ? <select aria-label={`转移 ${id}`} className="mi-transfer" value={holder ?? ''}
      onChange={e => onDraft(m.transfer(id, e.target.value || undefined))}>
      <option value="">{holder ? '放下' : '在场景'}</option>
      <Options group="characters" ids={m.carriers.filter(who => m.here(who) === room)} /></select> : <span>无位置</span>}
  </div>;
}

function Inventory({ who }: { who: string }) {
  const { m } = useInspector();
  const items = m.inventory(who);
  const hands = m.hands(who);
  const room = m.here(who);
  return <Section title={`随身物品 · ${items.length}`}>
    {m.base('characters', who).hands && <div className="mi-grid">{['left', 'right'].map(side => {
      const other = side === 'left' ? 'right' : 'left';
      const options = Object.fromEntries(items.filter(id => id !== hands[other]).map(id => [id, m.name('items', id)]));
      return <Input key={side} label={side === 'left' ? '左手' : '右手'} field={`hands.${side}`} options={options} />;
    })}</div>}
    {items.map(id => <Transfer key={id} id={id} />)}
    {room && <Pickup who={who} room={room} />}
  </Section>;
}

function Pickup({ who, room }: { who: string; room: string }) {
  const { m, onDraft } = useInspector();
  const ids = m.items.filter(id => !m.holders.has(id) && m.roomOf(id) === room && !m.misplaced(id));
  return <select value="" aria-label="拾取物品" disabled={!ids.length} onChange={e => onDraft(m.transfer(e.target.value, who))}>
    <option value="" disabled>{ids.length ? '拾取同场物品…' : '同场无可拾取物品'}</option><Options group="items" ids={ids} />
  </select>;
}

const postures: Record<string, string> = { standing: '站立', sitting: '坐着', lying: '躺卧', crouching: '蹲下', bending: '弯腰', kneeling: '跪姿', other: '其他' };

function Actor({ id }: { id: string }) {
  const { m, schema } = useInspector();
  const base = m.base('characters', id);
  const room = m.here(id);
  const moved = m.route(id).length > 0;
  const poseEdited = own(m.edit('characters', id), 'pose');
  const options = schema.$defs?.CharacterChanges?.properties?.posture?.anyOf?.find((s: Data) => s.enum)?.enum;
  const poses = list(options ?? keys(postures));
  const neighbours = m.people.filter(who => who !== id && m.here(who) === room);
  const facilities = room ? { ...m.base('scenes', room)?.facilities, ...m.edit('scenes', room)?.facilities } : {};
  return <>
    <div className="mi-row"><MapPin size={13} />{room ? <Link to={['scenes', room]} /> : '无位置'}
      <small>{base.archetype}</small></div>
    {('pose' in base || 'expression' in base) && <Section title="动作与姿势">
      {'pose' in base && <Input label="动作" field="pose" multiline required fallback={moved ? '刚刚抵达。' : base.pose} />}
      <div className="mi-grid">
        {'pose_brief' in base && <Input label="动作摘要" field="pose_brief" fallback={moved || poseEdited ? null : base.pose_brief} />}
        {'posture' in base && <Input label="姿势" field="posture" fallback={moved ? null : base.posture}
          options={Object.fromEntries(poses.map(v => [v, postures[v] ?? v]))} />}
        {'expression' in base && <Input label="表情" field="expression" />}
        {room && 'gaze' in base && <Input label="注视人物" field="gaze" clears="gaze_scene"
          options={Object.fromEntries(neighbours.map(who => [who, m.name('characters', who)]))} />}
      </div>
      {'gaze_scene' in base && <Input label="注视景物" field="gaze_scene" clears="gaze" fallback={moved ? null : base.gaze_scene} />}
    </Section>}
    {room && <><Connections room={room} who={id} /><Section title="场内位置" open={false}>
      <Input field="spatial.facing" label="朝向" fallback={moved ? null : base.spatial.facing} />
      <div className="mi-grid"><Input field="spatial.anchor" label="锚点" options={facilities} fallback={moved ? null : base.spatial.anchor} />
        <Input field="spatial.covered_by" label="覆盖物" options={facilities} fallback={moved ? null : base.spatial.covered_by} /></div>
    </Section></>}
    {m.carriers.includes(id) && <Inventory who={id} />}
    {m.wallets.includes(id) && <Payment who={id} />}
    <Section title={`能力 · ${list(base.capabilities).length}`} open={false}>
      {list(base.capabilities).map(cap => <code key={cap}>{cap}</code>)}
    </Section>
  </>;
}

function Native({ group, id }: { group: string; id: string }) {
  const { m, snapshot, index } = useInspector();
  const obj = m.object(group, id);
  const base = m.base(group, id);
  switch (group) {
    case 'characters': return <Actor id={id} />;
    case 'world': return <Section title={`第 ${obj.day} 天 · ${obj.clock ?? '时刻未定'}`}>
      <div className="mi-row"><MapPin size={14} />{obj.location ?? '无位置'}<small>累计 {obj.elapsed_minutes} 分钟</small></div>
      <div className="mi-grid"><Input field="weather" label="天气" /><Input field="occasion" label="场合" /></div>
      {base?.weekday ? <span>星期{base.weekday}</span> : <Input field="weekday" label="星期" options={Object.fromEntries('一二三四五六日'.split('').map(v => [v, v]))} />}
      {snapshot.controlled_id && <Link to={['characters', snapshot.controlled_id]} />}
    </Section>;
    case 'scenes': return <>
      <Section title="环境"><Input field="name" label="场景名" required />
        <div className="mi-grid">
          <Input field="environment.temperature" label="温度 °C" numeric /><Input field="environment.humidity" label="湿度 %" numeric min={0} max={100} />
          <Input field="environment.lighting" label="光照" /><Input field="environment.privacy" label="私密程度" options={{ public: '公共', shared: '共用', private: '私密' }} />
          <Input field="environment.noise" label="声音" /><Input field="environment.smell" label="气味" />
        </div>
      </Section>
      <Connections room={id} />
      {['facilities', 'details', 'locals'].map(key => {
        const section = index.groups.get(key);
        const rows = section?.entries.filter(entry => entry.parent?.[1] === id);
        return section && rows?.length ? <Section key={key} title={`${section.title} · ${rows.length}`}>
          {rows.map(row => <Link key={row.selection[1]} to={row.selection}>{row.label}</Link>)}
        </Section> : null;
      })}
      <Section title="场内对象">
        {m.people.filter(who => m.here(who) === id).map(who => <Link key={who} to={['characters', who]} />)}
        {m.items.filter(item => m.roomOf(item) === id && !m.holders.has(item)).map(item => <Transfer key={item} id={item} />)}
      </Section>
    </>;
    case 'passages': return <Section title="双向通道">
      <div className="mi-row"><Link to={['scenes', obj.a]} /><ArrowRightLeft size={14} /><Link to={['scenes', obj.b]} /></div>
      <Input label="门状态" field="door" required options={base?.door === 'locked' ? { closed: '解锁并关闭', locked: '上锁' } : doorNames} />
    </Section>;
    case 'items': {
      const room = m.roomOf(id);
      return <Section title="物品状态">
        {!base && <Input field="name" label="名称" required />}
        <Input numeric label="温度 °C" field="temperature" />
        {room && <Link to={['scenes', room]} />}
        {!m.holders.has(id) && obj.location?.target && <Link to={['items', obj.location.target]} />}
        <Transfer id={id} />
      </Section>;
    }
    case 'relationships': return <Section title="单向关系">
      <div className="mi-row"><Link to={['characters', id.split('->')[0]]} /><ArrowRight size={14} /><Link to={['characters', id.split('->')[1]]} /></div>
      <Input field="identity" label="关系身份" required />
      <div className="mi-grid">{['affection', 'trust', 'familiarity', 'closeness'].map((field, index) => {
        const prop = m.definition(`social.${field}`);
        const spec = m.definition(prop.type);
        return <Input key={field} field={field} label={prop.label ?? ['好感', '信任', '熟悉度', '亲近感'][index]}
          numeric min={spec.min ?? (field === 'affection' ? -100 : 0)} max={spec.max ?? 100} />;
      })}</div>
    </Section>;
  }
}

type ValueProps = { spec: Data; label: string; value: any; change: (v: any) => void; reset?: () => void };

function Value({ spec, label, value, change, reset }: ValueProps) {
  const { m } = useInspector();
  const number = ['Integer', 'Bounded'].includes(spec.type);
  const ref = spec.type === 'Reference';
  const boolean = spec.type === 'Boolean';
  const invalid = value !== undefined && !validValue(spec, value);
  const title = spec.unit ? `${label} · ${spec.unit}` : label;
  return <Field label={title} dirty={!!reset} reset={reset}>
    {spec.type === 'Resource' ? <div className="mi-grid">
      <Value label="当前" spec={{ type: 'Integer', min: spec.min ?? 0, max: value?.capacity }} value={value?.current}
        change={current => change({ capacity: spec.capacity, ...value, current })} />
      <Value label="容量" spec={{ type: 'Integer', min: (spec.min ?? 0) + 1 }} value={value?.capacity ?? spec.capacity}
        change={capacity => change({ ...value, capacity })} />
    </div> : ref || boolean || spec.type === 'Enum' ? <select aria-label={label} value={String(value ?? '')}
      onChange={e => change(boolean ? e.target.value === 'true' : e.target.value)}>
      <option disabled value="">请选择</option>
      {ref ? <Options group={spec.target} ids={m.ids(spec.target)} /> : boolean ?
        <><option value="true">是</option><option value="false">否</option></> :
        list(spec.values).map(v => <option key={v} value={v}>{spec.labels?.[v] ?? v}</option>)}
    </select> : <input aria-label={label} type={number ? 'number' : 'text'} min={spec.min} max={spec.max} maxLength={spec.maxLength}
      value={value ?? ''} aria-invalid={invalid} onChange={e => change(number && e.target.value !== '' ? +e.target.value : e.target.value)} />}
  </Field>;
}

function PropertyValue({ path, spec, label, base, extension }: { path: string[]; spec: Data; label: string; base: any; extension?: boolean }) {
  const { draft, onDraft } = useInspector();
  const patch = at(draft, path);
  const current = base?.current ?? base;
  const value = patch?.increase || patch?.decrease ? (current + (patch.increase || -patch.decrease)) :
    extension ? patch?.value ?? base : patch ?? base;
  const update = (v: any) => onDraft(put(draft, path, v));
  const allow = list(spec.operations ?? ['set']);
  const isResource = spec.type === 'Resource';
  const shown = isResource && typeof value === 'number' ? { ...base, current: value } : value;
  const reset = patch !== undefined ? () => update(undefined) : undefined;
  if (base !== undefined && !allow.includes('set')) {
    return <Field label={label} dirty={!!reset} reset={reset}><div className="mi-row">
      <code className="mi-grow">{JSON.stringify(shown)}</code>
      {['increase', 'decrease'].filter(op => allow.includes(op)).map(op => <button className="btn btn-sm" type="button" key={op}
        onClick={() => update({ [op]: (patch?.[op] ?? 0) + 1 })}>{op === 'increase' ? '+1' : '−1'}</button>)}
    </div></Field>;
  }
  return <Value label={label} spec={spec} value={shown} reset={base !== undefined ? reset : undefined}
    change={v => update(extension ? base === undefined ? { ...patch, value: v } : { value: v } : v)} />;
}

function Components({ owner }: { owner: string }) {
  const { draft, snapshot, m, onDraft } = useInspector();
  const [choice, choose] = useState('');
  const [values, setValues] = useState<Data>({});
  const attached = m.components(owner);
  const fields = (key: string) => m.definition(key).properties ?? {};
  const prop = (key: string, alias: string) => m.definition(fields(key)[alias]);
  const available = keys(m.entries).filter(key => m.entries[key].kind === 'component' && !own(attached, key) &&
    keys(fields(key)).every(alias => allowedAudience(owner, prop(key, alias).audience)));
  const selected = available.includes(choice) ? choice : '';
  const valid = keys(fields(selected)).every(alias => validValue(valueSpec(m, { property: fields(selected)[alias] }), values[alias]));
  return <>
    {keys(attached).map(key => {
      const base = snapshot.components?.[owner]?.[key];
      const path = ['components', owner, key];
      const removed = attached[key] === null;
      return <div className="mi-stack mi-record" key={key}>
        <div className="mi-row"><code className="mi-grow">{key}</code>
          {removed && <span className="mi-note">待卸载</span>}
          {at(draft, path) !== undefined && <Tool icon={RotateCcw} title="撤回组件变更" run={() => onDraft(put(draft, path, undefined))} />}
          {base && !removed && <Tool icon={Trash2} title="卸载组件" run={() => onDraft(put(draft, path, null))} />}
        </div>
        {!removed && keys(fields(key)).map(alias => <PropertyValue key={alias} label={prop(key, alias).label || alias}
          spec={valueSpec(m, { property: fields(key)[alias] })} path={[...path, alias]} base={base?.[alias]} />)}
      </div>;
    })}
    <select aria-label="挂载组件" value={selected} disabled={!available.length} onChange={e => { choose(e.target.value); setValues({}); }}>
      <option value="">{available.length ? '＋ 挂载组件…' : '没有可挂载的组件'}</option>
      {available.map(key => <option key={key}>{key}</option>)}
    </select>
    {selected && <>
      {keys(fields(selected)).map(alias => <Value key={alias} label={prop(selected, alias).label || alias}
        spec={valueSpec(m, { property: fields(selected)[alias] })} value={values[alias]} change={v => setValues({ ...values, [alias]: v })} />)}
      <button className="btn btn-sm" type="button" disabled={!valid} onClick={() => {
        onDraft(put(draft, ['components', owner, selected], values)); choose(''); setValues({});
      }}><Plus size={14} />挂载</button>
    </>}
  </>;
}

const inline: Record<string, string> = {
  'core.Text': '文本', 'core.Boolean': '布尔', 'core.Integer': '整数', 'std.Percentage': '百分比',
  'std.Resource': '资源', 'std.Bounded': '有界整数', 'core.Enum': '枚举', 'core.ItemRef': '物品引用', 'core.CharacterRef': '人物引用',
};
const audiences: Record<string, string> = { hidden: '隐藏', self: '本人', public: '公开', observable: '可观察', source: '来源', target: '目标', endpoints: '两端' };
const structs: Record<string, string> = { world: 'core.World', character: 'core.Character', scene: 'spatial.Scene',
  item: 'core.Item', relationship: 'social.Relationship', intimacy: 'social.Intimacy' };

function AddExtension({ owner, close }: { owner: string; close: () => void }) {
  const { m, draft, onDraft } = useInspector();
  const [key, setKey] = useState('');
  const [entry, set] = useState<Data>({ type: 'core.Text', audience: 'hidden' });
  const patch = (field: string, v: any) => set(put(entry, [field], v));
  const field = m.definition(entry.property);
  const properties = keys(m.entries).filter(k => m.entries[k].kind === 'property' && allowedAudience(owner, m.definition(k).audience));
  const spec = valueSpec(m, entry);
  const shape = m.definition(structs[owner.split(':')[0]]);
  const reserved = key === 'payments' || own(shape.fields, key) || own(shape.properties, key);
  const conflict = own(m.extensions(owner), key) || reserved;
  const constraints = entry.type === 'std.Resource' ? ['capacity'] : entry.type === 'std.Bounded' ? ['min', 'max'] : [];
  const choices = list(entry.values);
  const invalid = !/^[a-z][a-z0-9_]{0,47}$/.test(key) || conflict || (!entry.property && !entry.label?.trim()) ||
    !validValue(spec, entry.value) || constraints.some(k => !Number.isSafeInteger(entry[k])) ||
    (entry.type === 'std.Resource' && entry.capacity <= 0) || (entry.type === 'std.Bounded' && entry.min >= entry.max) ||
    (entry.remaining_minutes !== undefined && (!Number.isSafeInteger(entry.remaining_minutes) || entry.remaining_minutes < 1)) ||
    (entry.type === 'core.Enum' && (choices.length < 2 || choices.length > 24 || new Set(choices).size !== choices.length || choices.some(v => !v.trim())));
  return <div className="mi-stack">
    <Field label="扩展键"><input aria-label="扩展键" value={key} maxLength={48} onChange={e => setKey(e.target.value)} /></Field>
    {key && (conflict || !/^[a-z][a-z0-9_]{0,47}$/.test(key)) && <span className="mi-error">{conflict ? '扩展键已占用' : '小写字母开头，可含数字和下划线'}</span>}
    <Field label="类型或注册属性"><select aria-label="类型或注册属性" value={entry.type ?? entry.property} onChange={e => {
      const type = e.target.value;
      set(own(inline, type) ? { type, audience: 'hidden', label: entry.label ?? '' } : { property: type });
    }}>
      <optgroup label="临时类型">{keys(inline).map(k => <option key={k} value={k}>{inline[k]}</option>)}</optgroup>
      <optgroup label="注册属性">{properties.map(k => <option key={k} value={k}>{m.definition(k).label} · {k}</option>)}</optgroup>
    </select></Field>
    {!entry.property && <div className="mi-grid"><Field label="标签"><input aria-label="标签" maxLength={32} value={entry.label ?? ''} onChange={e => patch('label', e.target.value)} /></Field>
      <Field label="可见范围"><select aria-label="可见范围" value={entry.audience} onChange={e => patch('audience', e.target.value)}>
        {keys(audiences).filter(k => allowedAudience(owner, k)).map(k => <option key={k} value={k}>{audiences[k]}</option>)}</select></Field></div>}
    {!!constraints.length && <div className="mi-grid">{constraints.map(k => <Value key={k} label={({ capacity: '容量', min: '下限', max: '上限' } as Data)[k]}
      spec={{ type: 'Integer' }} value={entry[k]} change={v => patch(k, v)} />)}</div>}
    {entry.type === 'core.Enum' && <Field label="选项（逗号分隔）"><input aria-label="选项" value={choices.join(',')} onChange={e => patch('values', e.target.value.split(/[,，]/))} /></Field>}
    <Value label="初值" spec={{ ...spec, maxLength: entry.property ? 256 : 120 }} value={entry.value} change={v => patch('value', v)} />
    {!field.lifecycle && <Field label="有效分钟"><input aria-label="有效分钟" placeholder="不限" type="number" min={1} value={entry.remaining_minutes ?? ''}
      onChange={e => patch('remaining_minutes', e.target.value ? +e.target.value : undefined)} /></Field>}
    <div className="mi-row"><button className="btn btn-sm" type="button" onClick={close}>取消</button>
      <button className="btn btn-sm btn-primary" type="button" disabled={invalid} onClick={() => {
        onDraft(put(draft, ['changes', ...extensionPath(owner), key], entry)); close();
      }}><Plus size={14} />添加属性</button></div>
  </div>;
}

function Extensions({ owner }: { owner: string }) {
  const { draft, snapshot, m, onDraft } = useInspector();
  const [adding, setAdding] = useState(false);
  const path = extensionPath(owner);
  const all = m.extensions(owner);
  return <>
    {keys(all).map(key => {
      const base = at(snapshot, [...path, key]);
      const entry = base ?? all[key];
      const target = ['changes', ...path, key];
      const field = entry?.property ? m.definition(entry.property) : entry;
      const removed = all[key] === null;
      return <div className="mi-record mi-stack" key={key}>
        <div className="mi-row"><code className="mi-grow">{key}</code>
          <small>{removed ? '待移除' : audiences[field?.audience ?? 'hidden']}</small>
          {at(draft, target) !== undefined && <Tool title="撤回扩展变更" icon={RotateCcw} run={() => onDraft(put(draft, target, undefined))} />}
          {base && !removed && <Tool title="移除扩展" icon={Trash2} run={() => onDraft(put(draft, target, null))} />}</div>
        {!removed && <PropertyValue extension path={target} label={String(field?.label ?? key)} base={base?.value} spec={valueSpec(m, entry)} />}
      </div>;
    })}
    {adding ? <AddExtension owner={owner} close={() => setAdding(false)} /> :
      <button type="button" className="btn btn-sm" disabled={keys(all).filter(k => all[k] !== null).length >= 32} onClick={() => setAdding(true)}>
        <Plus size={14} />新增扩展</button>}
  </>;
}

function EventDetails({ event }: { event: Data }) {
  const { m } = useInspector();
  return <>
    <div>{String(event.summary ?? '')}</div>
    {['participants', 'witnesses'].map(key => {
      const people = list(event[key]).filter(who => typeof who === 'string');
      if (!people.length) return null;
      return <Section key={key} title={`${fieldLabel(key)} · ${people.length}`}>
        {people.map((who, i) => <div key={i} className="mi-stack">
          {m.people.includes(who) ? <Link to={['characters', who]} /> : who}
          {typeof event.perspectives?.[who] === 'string' && <div className="mi-record">
            <small>个人视角 · </small>{event.perspectives[who]}</div>}
        </div>)}
      </Section>;
    })}
  </>;
}

function Details() {
  const props = useInspector();
  const { draft, snapshot, schema, m, onDraft, selection, index, catalog, onSelect } = props;
  const views = studioViews(catalog);
  const [group, id] = selection;
  if (group === 'create') return <Create group={id} />;
  const entry = index.get(selection);
  if (entry && !m.outlineGroups.includes(group)) return <>
    <header className="mi-row mi-heading"><Database size={18} /><div className="mi-grow">
      <strong>{entry.label}</strong><code>{entry.ref || entry.path.join(' › ')}</code>
    </div></header>
    {entry.parent && <Link to={entry.parent}>所属场景 · {m.name(...entry.parent)}</Link>}
    <DeclarativeInspector views={views} selection={selection} entry={entry} snapshot={snapshot} draft={draft} index={index} onSelect={onSelect} />
    <small>节点快照 · 只读</small>
    <FieldTree value={entry.value} />
  </>;
  const native = group === 'world' || nativeGroups.includes(group);
  const graph = group.startsWith('graph.');
  const owner = native || graph ? ownerOf(selection) : id;
  const base = native || graph ? m.base(group, id) : undefined;
  const patch = native || graph ? m.edit(group, id) : undefined;
  const title = index.groupLabel(group) ?? groupTitle(group);
  const Icon = icons[group] ?? Network;
  if (!m.outlineGroups.includes(group) || ((native || graph) && !base && !patch) || (group === 'characters' && !base)) {
    return <div className="mi-note">未找到对象</div>;
  }
  const hasExtensions = group === 'extensions' || (native && group !== 'passages');
  const hasComponents = native || group === 'components' || group === 'graph.nodes' || group === 'graph.edges';
  const path = ['changes', ...objectPath(selection)];
  const target = owner.startsWith('intimacy:') ? ['characters', subject(owner)[1]] as Selection : subject(owner);
  return <>
    <header className="mi-row mi-heading"><Icon size={18} />
      <div className="mi-grow"><strong>{native ? m.name(group, id) : graph ? title : m.ownerName(owner)}</strong>
        <code>{graph ? id : id ? `${title} · ${id}` : title}</code></div>
      {patch !== undefined && <span className="badge badge-accent">{patch === null ? '待移除' : base ? '已改' : '新建'}</span>}
    </header>
    {!native && !graph && m.outlineGroups.includes(target[0]) && <Link to={target}>所属对象</Link>}
    <DeclarativeInspector views={views} selection={selection} entry={entry} base={patch ?? base} snapshot={snapshot} draft={draft} index={index} onSelect={onSelect} />
    {group === 'graph.events' && <EventDetails event={patch ?? base} />}
    {(group === 'graph.nodes' || group === 'graph.edges') && <GraphProperties {...props} />}
    {group === 'graph.edges' && ['source', 'target'].map(side => {
      const ref = (patch ?? base)[side];
      const target = index.references.get(ref);
      return target && <Link key={side} to={target}>{side === 'source' ? '起点' : '终点'} · {ref}</Link>;
    })}
    {graph && patch && <Section title="草稿属性" open={group !== 'graph.events'}><Original value={patch} /></Section>}
    {native && <Native group={group} id={id} />}
    {native && base && <RemainingFields {...props} />}
    {hasExtensions && <Section title={`扩展 · ${keys(m.extensions(owner)).length}`} open={group === 'extensions' || !!keys(m.extensions(owner)).length}>
      <Extensions owner={owner} />
    </Section>}
    {group === 'characters' && own(base, 'intimacy') && <Section title="私密扩展" open={false}><Extensions owner={`intimacy:${id}`} /></Section>}
    {hasComponents && <Section title={`组件 · ${keys(m.components(owner)).length}`} open={group === 'components' || !!keys(m.components(owner)).length}>
      <Components owner={owner} />
    </Section>}
    {native && <Section title="更多字段 · 本轮变更" open={false}>
      <SchemaForm schema={forObject(schema, group, base)} value={patch ?? {}} path={path} snapshot={snapshot}
        onChange={value => onDraft(put(draft, path, keys(value).length ? value : undefined))} />
    </Section>}
    {base && <Section title="原始属性" open={graph && group !== 'graph.events' && !patch}><Original value={base} /></Section>}
  </>;
}

function Original({ value }: { value: Data }) {
  return <pre>{JSON.stringify(value, null, 2)}</pre>;
}

export function Inspector(props: IndexedProps) {
  return <Context.Provider value={{ ...props, m: props.model }}>
    <div className="mi-inspector mi-stack"><Details key={JSON.stringify(props.selection)} /></div>
  </Context.Provider>;
}
