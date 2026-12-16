import { useContext, useEffect, useState } from 'react';
import { ResourceRevision } from './Session';
import { ArrowLeft, Eye, PackageOpen, PackagePlus, Save } from 'lucide-react';
import { api, request } from '../api';
import type { CastingCatalog, CastingPreview, CreationForm, StoryItem } from '../types';
import { CreationInput, type Answer } from './CreationInput';
import { Modal } from './FormPrimitives';
import './character-export.css';

type Values = Record<string, unknown>;
type Names = Record<string, string>;
type Props = { save: string; node: number; who: string };
type Person = {
  name: string; generation: number; position?: string; memories: Names;
  fields: Values; skills: Values; components: Values; body: Values; outfit: Values; extensions: Values;
};
type Options = {
  catalog?: ExportCatalog;
  source_token: string; characters: Names; actors: Record<string, Person>; relationships: Names;
  items: Record<string, { name: string; owner?: string; location?: Values; components: Values }>;
  scenes: Record<string, { name: string; parent?: string; fields: string[] }>;
  passages: Record<string, { a: string; b: string; door: string }>;
};
type Plan = {
  revision?: string;
  package: string; card: string; preview_id: string; manifest_sha256: string; manifest: string;
  kind: string; excluded: string[]; expires_in: number; binding_hints?: Names; opening?: string; story_id?: string;
  conversions?: { character: string; before: string; after: string }[];
  assembly?: Opening; local_ids?: { characters: Names };
};
const titles: Names = {
  template: '角色模板', snapshot: '角色快照', ensemble: '群像', scene: '场景包', story: '独立故事',
  fields: '档案', body: '身体', skills: '技能', outfit: '穿着', components: '成长与熟练度', extensions: '状态',
  age_years: '年龄', pronoun: '代词', occupation: '职业', hair: '头发', eyes: '眼睛', traits: '性格', languages: '语言',
  height: '身高', weight: '体重', stamina: '体力', health: '健康', satiety: '饱食度', sleepiness: '困意',
  thermal_comfort: '冷热舒适度', hydration: '水分', hygiene: '卫生', facilities: '设施', environment: '环境',
  menu: '菜单', details: '细节', open: '开', closed: '关', locked: '锁定',
};
const knownGroups = ['fields', 'body', 'skills', 'outfit', 'components', 'extensions'] as const;
type ExportCatalog = {
  format: string; groups: string[]; flags: string[]; snapshot: string[]; fields: string[]; sceneFields: string[];
  nameLength: number; eventLength: number; knowledgeLength: number; maxCharacters: number;
};

export function exportOptions(catalog?: ExportCatalog) {
  const spec = catalog === undefined ? {
    format: 'character-export/1', groups: [...knownGroups], flags: ['opening', 'standalone'], snapshot: ['height', 'weight'],
    fields: ['pronoun', 'occupation', 'age_years', 'hair', 'eyes', 'languages', 'traits'],
    sceneFields: ['facilities', 'environment', 'details', 'menu'], nameLength: 64, eventLength: 256, knowledgeLength: 2000, maxCharacters: 15,
  } : catalog;
  if (spec?.format !== 'character-export/1' || ![spec.groups, spec.flags, spec.snapshot, spec.fields, spec.sceneFields].every(Array.isArray)
    || ![spec.nameLength, spec.eventLength, spec.knowledgeLength, spec.maxCharacters].every(n => Number.isSafeInteger(n) && n >= 0)) return;
  const groups = knownGroups.filter(key => spec.groups.includes(key));
  const flags = ['opening', 'standalone'].filter(key => spec.flags.includes(key));
  const split = (keys: string[]) => ({ snapshot: keys.filter(k => spec.snapshot.includes(k)), body: keys.filter(k => !spec.snapshot.includes(k)) });
  return { ...spec, groups, flags, split };
}
const valueText = (value: unknown) => typeof value === 'string' ? value : JSON.stringify(value);
const post = <T,>(path: string, body: unknown, signal?: AbortSignal) =>
  request<T>(path, { method: 'POST', body: JSON.stringify(body), signal });

export function CharacterExport(props: Props) {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="btn btn-sm character-export-trigger" onClick={() => setOpen(true)}>
      <PackagePlus size={13} /> 导出角色
    </button>
    {open && <ExportDialog key={JSON.stringify(props)} {...props} close={() => setOpen(false)} />}
  </>;
}

interface Opening {
  cards: Names; slots: Names; revision: string; definitions: string[]; scenes: number; items: number;
  packages: string[]; uses: Names;
}
type Catalog = CastingCatalog & { openings: Record<string, Opening> };
type Result = CastingPreview & { openings: Record<string, unknown> };

export function OpeningLauncher({ onCreated }: { onCreated: (name: string) => void }) {
  const [open, setOpen] = useState(false);
  return <>
    <button className="btn btn-sm" type="button" onClick={() => setOpen(true)}><PackageOpen size={14} /> 装配开局</button>
    {open && <OpeningDialog close={() => setOpen(false)} created={name => { setOpen(false); onCreated(name); }} />}
  </>;
}

function OpeningDialog({ close, created, trial }: {
  close: () => void; created?: (name: string) => void; trial?: { path: string; plan: Plan };
}) {
  const [stories, setStories] = useState<StoryItem[]>([]);
  const [story, setStory] = useState<StoryItem>();
  const [start, setStart] = useState('');
  const [catalog, setCatalog] = useState<Catalog>();
  const [form, setForm] = useState<CreationForm>();
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [resource, setResource] = useState('');
  const [name, setName] = useState('');
  const [bindings, setBindings] = useState<Names>({});
  const [replace, setReplace] = useState<Names>({});
  const [packages, setPackages] = useState<string[]>([]);
  const [result, setResult] = useState<Result>();
  const revision = useContext(ResourceRevision);
  useEffect(() => { setResult(undefined); }, [revision]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const opening = trial?.plan.assembly ?? catalog?.openings[resource];
  function reset(next = '') {
    setBindings({}); setReplace({}); setPackages([]); setResource(next); setError(''); setResult(undefined);
  }
  useEffect(() => {
    const ctrl = new AbortController();
    api.listStories(ctrl.signal).then(({ items }) => setStories(items)).catch(ex => {
      if (!ctrl.signal.aborted) setError(ex.message);
    });
    return () => ctrl.abort();
  }, []);
  useEffect(() => {
    if (!story) return;
    const ctrl = new AbortController();
    setCatalog(undefined); setForm(undefined); setAnswers({}); reset();
    Promise.all([api.castingCatalog(story.id, start, ctrl.signal), api.storyForm(story.id, start, undefined, ctrl.signal)])
      .then(([options, creation]) => {
        if (!ctrl.signal.aborted) { setCatalog(options as Catalog); setForm(creation); }
      }).catch(ex => { if (!ctrl.signal.aborted) setError(ex.message); });
    return () => ctrl.abort();
  }, [story, start]);

  async function submit() {
    if (!story || !opening || !form || busy) return;
    const cleaned = Object.fromEntries(Object.entries(answers).filter(([, v]) => v != null && (!Array.isArray(v) || v.length)));
    const missing = form.questions.find(q => form.controls[q.id].required && !Object.hasOwn(cleaned, q.id));
    if (missing) return setError(`请填写：${missing.question}`);
    const casting = { packages, openings: { guest: { resource, bindings, revision: opening.revision,
      replace: Object.fromEntries(Object.entries(replace).filter(([, v]) => v)) } } };
    const payload = { casting, start, answers: cleaned };
    setBusy(true); setError('');
    try {
      if (trial) {
        const { preview_id, manifest_sha256 } = trial.plan;
        setResult(await post<Result>(`${trial.path}/target`, { preview_id, manifest_sha256, story_id: story.id,
          start, packages, answers: cleaned, bindings, replace: casting.openings.guest.replace }));
      } else if (!result) setResult(await api.previewCasting(story.id, payload) as Result);
      else if (created) {
        const source = result.revision ?? revision;
        if (!source) throw Error('缺少资源版本，请重新预览。');
        await api.createSave({ ...payload, revision: source, name: name.trim(), story_id: story.id, seed: result.seed, switch_to: true });
        created(name.trim());
      }
    } catch (ex) { setError((ex as Error).message); } finally { setBusy(false); }
  }
  return <Modal large title={trial ? '试装目标故事' : '装配开局'} onClose={() => { if (!busy) close(); }}>
    <div className="character-export">
      <fieldset className="export-form" disabled={busy || !!result}>
        <div className="character-export-options">
          <label className="field">目标故事<select className="select" value={story?.id ?? ''} onChange={e => {
            const next = stories.find(s => s.id === e.target.value);
            setStory(next); setStart(next?.default_start ?? '');
          }}><option value="" disabled>请选择</option>{stories.map(s =>
            <option key={s.id} disabled={!s.validation.valid} value={s.id}>{s.name} · {s.id}</option>)}</select></label>
          {story && <label className="field">起点<select className="select" value={start} onChange={e => setStart(e.target.value)}>
            {Object.keys(story.data?.starts ?? {}).map(k => <option key={k}>{k}</option>)}
          </select></label>}
        </div>
        {story && !catalog && !error && <span role="status">正在加载…</span>}
        {!trial && catalog && (Object.keys(catalog.openings).length ? <label className="field">延续所选经历<select className="select"
          value={resource} onChange={e => reset(e.target.value)}><option value="" disabled>请选择开局资源</option>
          {Object.entries(catalog.openings).map(([id, o]) => <option key={id} value={id}>
            {Object.values(o.cards).map(c => catalog.cards[c]?.name).join('、')} · {id}</option>)}
        </select></label> : <span className="muted">暂无可用开局资源</span>)}
        {catalog && opening && <>
          <div className="muted">{opening.scenes} 个场景 · {opening.items} 件物品 · {opening.definitions.join('、')}</div>
          {Object.entries(opening.cards).map(([key, card]) => <label className="field" key={key}>{catalog.cards[card]?.name ??
            Object.entries(trial?.plan.local_ids?.characters ?? {}).find(([, local]) => local === key)?.[0]} · {key}
            <select className="select" value={replace[key] ?? ''} onChange={e => setReplace({ ...replace, [key]: e.target.value })}>
              <option value="">追加 guest_{key}</option>{Object.entries(catalog.slots).map(([k, p]) =>
                <option key={k} value={k}>替换 {p.name} · {k}</option>)}
            </select></label>)}
          {Object.entries(opening.slots).map(([key, kind]) => <label className="field" key={key}>
            必填 · {key} · {kind === 'scene' ? '场景' : '人物'} · {opening.uses[key]}
            <select required className="select" value={bindings[key] ?? ''} onChange={e => setBindings({ ...bindings, [key]: e.target.value })}>
              <option value="" disabled>请选择绑定</option>
              {kind === 'scene' ? Object.entries(catalog.scenes).map(([k, v]) => <option key={k} value={k}>{v} · {k}</option>)
                : Object.entries(catalog.slots).map(([k, v]) => <option key={k} value={k}>{v.name} · {k}</option>)}
            </select></label>)}
          {opening.packages.filter(p => !catalog.packages[p]?.included).map(p => <label key={p}>
            <input type="checkbox" checked={packages.includes(p)} onChange={e => setPackages(e.target.checked ? [...packages, p] : packages.filter(k => k !== p))} />
            加载完整依赖包及其规则 · {p}</label>)}
          {form?.questions.map(q => <div key={q.id} className="field"><label htmlFor={`mount-${q.id}`}>{q.question}</label>
            <CreationInput id={`mount-${q.id}`} control={form.controls[q.id]} choices={q.options} value={answers[q.id]}
              onChange={v => setAnswers({ ...answers, [q.id]: v })} /></div>)}
        </>}
      </fieldset>
      {result && <>
        <strong>控制对象 {result.controlled_id} · 种子 {result.seed}</strong>
        {result.warnings.map((w, i) => <div className="alert" key={i}>{w}</div>)}
        <pre className="json-pre" tabIndex={0}>{JSON.stringify(result.openings, null, 2)}</pre>
        {!trial && <label className="field">新档名<input className="input" disabled={busy} value={name} onChange={e => setName(e.target.value)} /></label>}
      </>}
      {error && <div role="alert" className="alert alert-error">{error}</div>}
      <footer>
        {result && <button className="btn" type="button" disabled={busy} onClick={() => { setResult(undefined); setError(''); }}>
          <ArrowLeft size={14} /> 修改绑定</button>}
        {trial && result ? <button className="btn btn-primary" type="button" onClick={close}>返回清单</button> :
        <button className="btn btn-primary" type="button" onClick={submit}
          disabled={busy || !catalog || !opening || Object.keys(opening.slots).some(k => !bindings[k]) || (!!result && !name.trim())}>
          {result ? <><Save size={14} /> 新建并切换</> : <><Eye size={14} /> 预览装配</>}
        </button>}
      </footer>
    </div>
  </Modal>;
}

function ExportDialog({ save, node, who, close }: Props & { close: () => void }) {
  const path = `/saves/${encodeURIComponent(save)}/nodes/${node}/characters/${encodeURIComponent(who)}/export`;
  const [info, setInfo] = useState<Options>();
  const spec = exportOptions(info?.catalog);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [texts, setTexts] = useState<Names>({});
  const [plan, setPlan] = useState<Plan>();
  const [trial, setTrial] = useState(false);
  const [done, setDone] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const revision = useContext(ResourceRevision);
  useEffect(() => {
    if (!done && !busy && plan && revision && plan.revision !== revision) {
      setPlan(undefined); setReviewed(false); setTrial(false); setError('资源库已变化，请重新预览。');
    }
  }, [revision, plan, busy, done]);
  useEffect(() => {
    const ctl = new AbortController();
    post<Options>(`${path}/options`, {}, ctl.signal).then(setInfo).catch(ex => {
      if (!ctl.signal.aborted) setError(ex.message);
    });
    return () => ctl.abort();
  }, [path]);

  async function changeCast(key: string, add: boolean) {
    if (!info || !spec) return;
    setBusy(true); setError('');
    const characters = Object.keys(info.actors).filter(k => k !== who && k !== key);
    if (add) characters.push(key);
    try {
      const next = await post<Options>(`${path}/options`, { characters });
      if (next.source_token !== info.source_token) throw Error('来源已变化，请关闭后重新选择。');
      setInfo(next);
      if (!add) {
        const keep = (k: string) => !k.startsWith(`${key}:`) && !k.startsWith(`rel:${key}->`) && !k.endsWith(`->${key}`);
        setTexts(Object.fromEntries(Object.entries(texts).filter(([k]) => keep(k))));
        setSelected(Object.fromEntries(Object.entries(selected).filter(([k]) => keep(k))));
      }
    } catch (ex) { setError((ex as Error).message); } finally { setBusy(false); }
  }

  const check = (key: string, label: string, detail?: string) => <label key={key}>
    <input type="checkbox" checked={!!selected[key]} onChange={e => setSelected({ ...selected, [key]: e.target.checked })} />
    <span>{label} <span className="muted">{detail}</span></span>
  </label>;
  const input = (key: string, value: string, label: string, maxLength: number) => <input className="input"
    aria-label={label} maxLength={maxLength} value={texts[key] ?? value} onChange={e => setTexts({ ...texts, [key]: e.target.value })} />;
  const keys = (group: string, values: Values) => Object.keys(values).filter(k => selected[`${group}:${k}`]);
  const edges = info ? keys('passage', info.passages) : [];
  const links = info ? keys('rel', info.relationships) : [];
  const external = new Set<string>();
  if (info) {
    for (const pair of links) {
      const target = pair.split('->')[1];
      if (!info.actors[target]) external.add(`character:${target}`);
    }
    for (const key of edges) {
      const { a, b } = info.passages[key];
      for (const room of [a, b]) if (!selected[`scene:${room}`]) external.add(`scene:${room}`);
    }
  }
  function person(id: string, p: Person, options: NonNullable<typeof spec>) {
    const groups = Object.fromEntries(options.groups.map(group => [group, keys(`${id}:${group}`, p[group])
      .filter(k => group !== 'fields' || options.fields.includes(k))]));
    return {
      display_name: (texts[`${id}:name`] ?? p.name).trim(),
      ...groups, ...(groups.body ? options.split(groups.body) : {}), position: !!selected[`${id}:position`],
      memories: Object.fromEntries(keys(`${id}:memory`, p.memories).map(k => [k, texts[`${id}:memory:${k}`] ?? null])),
    };
  }
  async function submit() {
    if (!info || !spec || busy) return;
    setBusy(true); setError('');
    try {
      if (plan) {
        if (!plan.revision) throw Error('缺少资源版本，请重新预览。');
        await post(`${path}/apply`, { preview_id: plan.preview_id, manifest_sha256: plan.manifest_sha256, confirm: reviewed });
        setDone(true);
      } else {
        const next = await post<Plan>(`${path}/preview`, {
          source_token: info.source_token, ...person(who, info.actors[who], spec),
          characters: Object.fromEntries(Object.entries(info.actors).filter(([id]) => id !== who).map(([id, p]) => [id, person(id, p, spec)])),
          items: Object.fromEntries(keys('item', info.items).map(k => [k, keys(`gear:${k}`, info.items[k].components)])),
          scenes: Object.fromEntries(keys('scene', info.scenes).map(k => [k, info.scenes[k].fields.filter(f => spec.sceneFields.includes(f) && selected[`room:${k}:${f}`])])),
          passages: edges, relationships: links, external: [...external].filter(ref => selected[`slot:${ref}`]),
          ...Object.fromEntries(spec.flags.map(key => [key, !!selected[key]])),
        });
        setPlan({ ...next, revision: next.revision ?? revision });
      }
    } catch (ex) { setError((ex as Error).message); } finally { setBusy(false); }
  }

  if (plan && trial) return <OpeningDialog trial={{ path, plan }} close={() => setTrial(false)} />;
  return <Modal large title="导出角色与场景" onClose={() => { if (!busy) close(); }}>
    <div className="character-export">
      <div className="muted">{save} · 节点 #{node} · {who}</div>
      {done && plan ? <>
        <div className="alert alert-ok" role="status">已创建本机私人草稿</div>
        <div>模板 <code>{plan.card}</code></div>
        {plan.opening && <div>装配开局 <code>{plan.opening}</code></div>}
        {plan.story_id && <div>独立故事 <code>{plan.story_id}</code></div>}
        <footer><button type="button" className="btn" onClick={close}>完成</button></footer>
      </> : plan ? <>
        <strong>{titles[plan.kind]} · player_content/{plan.package}/package.yaml</strong>
        {plan.conversions?.map((c, i) => <div key={i}>{c.character}：<del>{c.before}</del> → <ins>{c.after}</ins></div>)}
        {Object.entries(plan.binding_hints ?? {}).map(([slot, ref]) => <div key={slot}>{ref} → 必填槽 {slot}</div>)}
        <pre className="json-pre" tabIndex={0}>{plan.manifest}</pre>
        <div className="muted">SHA-256: <code>{plan.manifest_sha256}</code> · 有效期 {plan.expires_in / 60} 分钟</div>
        <div>已排除：{plan.excluded.join('；')}。自由文本未自动脱敏，来源许可未核验。</div>
        <label><input type="checkbox" disabled={busy} checked={reviewed} onChange={e => setReviewed(e.target.checked)} />
          我已逐条核对文本、引用和清单，确认仅在本机新建私人包。</label>
      </> : !spec ? <span role="alert">不支持当前导出选项版本。</span> : info ? <fieldset className="export-form" disabled={busy}>
        <div className="character-export-options">
          {Object.entries(info.characters).filter(([id]) => id !== who).map(([id, name]) => <label key={id}>
            <input type="checkbox" checked={!!info.actors[id]} disabled={!info.actors[id] && Object.keys(info.actors).length - 1 >= spec.maxCharacters}
              onChange={e => changeCast(id, e.target.checked)} />
            加入 {name} · {id}
          </label>)}
        </div>
        {Object.entries(info.actors).map(([id, actor]) => <fieldset key={id}>
          <legend>{id} · 第 {actor.generation} 代</legend>
          <label className="field">{id === who ? '显示名与包名' : '显示名'}{input(`${id}:name`, actor.name, `${id} 显示名`, spec.nameLength)}</label>
          {spec.groups.map(g => {
            const values = Object.entries(actor[g]).filter(([key, v]) => v != null && (g !== 'fields' || spec.fields.includes(key)));
            return values.length > 0 && <div className="export-line" key={g}><strong>{titles[g]}</strong>
              <div className="character-export-options">{values.map(([k, v]) => check(`${id}:${g}:${k}`, titles[k] ?? k, valueText(v)))}</div>
            </div>;
          })}
          {actor.position && check(`${id}:position`, '保留位置', actor.position)}
          {!!Object.keys(actor.memories).length && <details><summary>本人记忆 · {Object.keys(actor.memories).length}</summary>
            {Object.entries(actor.memories).map(([k, text]) => <div className="export-line" key={k}>
              {check(`${id}:memory:${k}`, k.startsWith('e') ? '事件视角' : '本人知识', text)}
              {selected[`${id}:memory:${k}`] && input(`${id}:memory:${k}`, text, `${id} 回忆 ${k}`, k.startsWith('e') ? spec.eventLength : spec.knowledgeLength)}
            </div>)}
          </details>}
        </fieldset>)}
        <details><summary>单向关系 · {links.length}</summary>
          {Object.entries(info.relationships).map(([k, v]) => check(`rel:${k}`, k, v))}
        </details>
        <details><summary>物品与装备 · {keys('item', info.items).length}</summary>
          {Object.entries(info.items).map(([k, item]) => <div key={k} className="export-line">
            {check(`item:${k}`, `${item.name} · ${k}`, item.owner ?? valueText(item.location))}
            {selected[`item:${k}`] && Object.entries(item.components).map(([c, v]) => check(`gear:${k}:${c}`, c, valueText(v)))}
          </div>)}
        </details>
        <details><summary>场景与通道 · {keys('scene', info.scenes).length} / {edges.length}</summary>
          {Object.entries(info.scenes).map(([k, room]) => <div key={k} className="export-line">
            {check(`scene:${k}`, `${room.name} · ${k}`, room.parent && `上级 ${room.parent}`)}
            {selected[`scene:${k}`] && <div className="character-export-options">
              {room.fields.filter(f => spec.sceneFields.includes(f)).map(f => check(`room:${k}:${f}`, titles[f] ?? f))}
            </div>}
          </div>)}
          {Object.entries(info.passages).map(([k, edge]) => check(`passage:${k}`, `${edge.a} ↔ ${edge.b}`, `${k} · ${titles[edge.door]}`))}
        </details>
        {[...external].map(ref => check(`slot:${ref}`, `外部绑定 ${ref}`, '目标开局必填'))}
        {!!spec.flags.length && <fieldset><legend>开局资源</legend>
          {spec.flags.includes('opening') && check('opening', '同时生成可装配开局', '选择群像、经历或场景时自动生成')}
          {spec.flags.includes('standalone') && check('standalone', '另建独立故事起点', '无外部槽，初始控制首位角色')}
        </fieldset>}
      </fieldset> : !error && <span role="status">正在读取节点…</span>}
      {error && <div role="alert" className="alert alert-error">{error}</div>}
      {!done && info && spec && <footer>
        {plan && <button type="button" className="btn" disabled={busy} onClick={() => {
          setPlan(undefined); setReviewed(false); setError('');
        }}><ArrowLeft size={14} /> 修改选择</button>}
        {plan?.opening && <button className="btn" type="button" disabled={busy} onClick={() => setTrial(true)}>
          <PackageOpen size={14} /> 试装目标故事</button>}
        <button type="button" className="btn btn-primary" onClick={submit} disabled={busy || (!!plan && !reviewed)}>
          {plan ? <><Save size={14} /> 确认新建私人包</> : <><Eye size={14} /> 预览清单</>}
        </button>
      </footer>}
    </div>
  </Modal>;
}
