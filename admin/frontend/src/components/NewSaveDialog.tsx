import { useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Eye, Plus, RefreshCw, RotateCcw } from 'lucide-react';
import { api, ApiError } from '../api';
import { ResourceRevision } from './Session';
import { castIds, castingDraft, prepareCasting, type CastingDraft } from '../casting';
import { inspectInitial, parsePatch, type Inspection } from '../initial';
import type { Casting, CastingCatalog, CastingPreview, CreationForm, ProfileLock, StoryItem } from '../types';
import { CastingEditor } from './CastingEditor';
import { CreationInput, type Answer } from './CreationInput';
import { InitialEditor } from './InitialEditor';
import { Modal, ValidationBanner } from './FormPrimitives';

export function NewSaveDialog({ lock, onClose, onCreated }: {
  lock?: ProfileLock;
  onClose: () => void;
  onCreated: (name: string) => void;
}) {
  const [stories, setStories] = useState<StoryItem[]>([]);
  const currentRevision = useContext(ResourceRevision);
  const [revision, setRevision] = useState<string>();
  const [observed, setObserved] = useState(currentRevision);
  const [preset, setPreset] = useState<string>();
  const [conflict, setConflict] = useState(false);
  const [story, setStory] = useState<StoryItem>();
  const [name, setName] = useState('');
  const [start, setStart] = useState('');
  const [player, setPlayer] = useState('');
  const [templates, setTemplates] = useState<string[]>([]);
  const [form, setForm] = useState<CreationForm>();
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState('');
  const castingPanel = useRef<HTMLDetailsElement>(null);
  const [catalog, setCatalog] = useState<CastingCatalog>();
  const [catalogError, setCatalogError] = useState('');
  const [catalogRetry, setCatalogRetry] = useState(0);
  const [draft, setDraft] = useState<CastingDraft>(() => castingDraft());
  const [preview, setPreview] = useState<{ casting?: Casting; result: CastingPreview }>();
  const [previewing, setPreviewing] = useState<'preview' | 'inspect'>();
  const [seed, setSeed] = useState<number>();
  const [view, setView] = useState<Inspection>();
  const [pending, setPending] = useState<string>();
  const inspection = useRef<AbortController>();
  useEffect(() => () => inspection.current?.abort(), []);
  const editing = pending !== undefined;
  const patch = useMemo(() => {
    try {
      return { active: !!parsePatch(draft.initial), error: '' };
    } catch (ex) {
      return { active: true, error: (ex as Error).message };
    }
  }, [draft.initial]);
  const count = draft.rows.length + draft.links.length + Number(patch.active) + draft.packages.length;
  const slots = Object.keys(catalog?.slots ?? story?.data?.cast ?? {});
  const controls = castIds(slots, draft);
  const control = draft.control ?? '';
  const replaced = draft.rows.find((r) => r.kind === 'replace' && r.id === catalog?.initial_control);
  // A preview can be newer than the most recent background library read.
  const stale = conflict || (!lock && !!currentRevision && currentRevision !== observed && currentRevision !== revision);
  const needsPreview = stale || editing || !!(control && !controls.includes(control)) || ((count > 0 || !!preset) && !preview);
  useEffect(() => {
    if (!stale) return;
    setPreview(undefined);
    if (castingPanel.current) castingPanel.current.open = true;
  }, [stale]);

  function playAs(value: string) {
    if (!catalog || !value.startsWith('card:')) return changeDraft({ ...draft, control: value || undefined });
    const id = catalog.initial_control;
    const rows = draft.rows.filter((r) => r !== replaced);
    changeDraft({ ...draft, control: id, rows: [...rows, { kind: 'replace', id, entry: { card: value.slice(5) } }] });
    if (castingPanel.current) castingPanel.current.open = true;
  }

  function displayName(id: string) {
    const row = draft.rows.find((r) => r.id.trim() === id);
    return preview?.result.cast[id]?.name ?? row?.entry.name ?? (row?.entry.pool ? '随机角色' :
      catalog?.cards[row?.entry.card ?? '']?.name ?? catalog?.slots[id]?.name);
  }

  function invalidate() {
    setPreview(undefined);
    setSubmitError('');
    setView(undefined);
    setSeed(undefined);
  }

  function changeInitial(initial: string, next?: Inspection) {
    setPreset(undefined);
    setDraft({ ...draft, initial });
    setPending(undefined);
    setPreview(undefined);
    setSubmitError('');
    setView(next);
    setSeed(seed ?? preview?.result.seed);
  }

  function changeDraft(next: CastingDraft, source?: string) {
    setPreset(source);
    setDraft(next);
    invalidate();
    if (next.rows.some((r) => r.kind === 'replace' && r.id === catalog?.initial_control)) setPlayer('');
  }

  function chooseStart(next: string) {
    setStart(next);
    setCatalog(undefined);
    changeDraft(castingDraft());
  }

  function chooseStory(next: StoryItem) {
    if (story === next) return;
    setStory(next);
    chooseStart(next.default_start);
    setPlayer('');
    setTemplates([]);
  }

  useEffect(() => {
    if (!story?.validation.valid) return;
    const controller = new AbortController();
    const { signal } = controller;
    setCatalogError('');
    api.castingCatalog(story.id, start, signal, lock).then((next) => {
      if (!signal.aborted) setCatalog(next);
    }).catch((ex) => { if (!signal.aborted) setCatalogError(ex.message); });
    return () => controller.abort();
  }, [story, start, catalogRetry, lock]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError('');
    invalidate();
    setForm(undefined);
    setAnswers({});
    async function load() {
      if (!story) {
        const { items, revision } = await api.listStories(signal, lock);
        if (signal.aborted) return;
        if (!items.length) throw new Error(lock ? '此组合中暂无故事' : '资源库中暂无故事');
        setStories(items);
        setRevision(revision ?? currentRevision);
        setObserved(currentRevision);
        chooseStory(items.find((item) => item.validation.valid) ?? items[0]);
      } else if (story.validation.valid) {
        const spec = await api.storyForm(story.id, start, player, signal, lock);
        if (signal.aborted) return;
        setTemplates(spec.templates);
        setForm(spec);
      }
    }
    load().catch((ex) => { if (!signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [story, start, player, retry, lock]);

  async function submit(action: 'preview' | 'inspect' | 'create') {
    if (busy || previewing || editing || !story || !form) return;
    if (action === 'create' && (!name.trim() || needsPreview)) return;
    const cleaned = Object.fromEntries(Object.entries(answers).filter(([, v]) =>
      v !== null && (!Array.isArray(v) || v.length > 0)));
    const missing = form.questions.find((q) => form.controls[q.id].required && !Object.hasOwn(cleaned, q.id));
    if (missing) return setSubmitError(`请填写：${missing.question}`);
    const input = { ...lock, start: start || undefined, player: player || undefined, answers: cleaned };
    setSubmitError('');
    try {
      if (action !== 'create') {
        if (!catalog) return;
        const casting = prepareCasting(draft, catalog);
        setPreviewing(action);
        if (action === 'inspect') {
          setView(undefined);
          inspection.current = new AbortController();
          const next = await inspectInitial(story.id, { ...input, casting, seed: seed ?? preview?.result.seed }, inspection.current.signal);
          setView(next);
          setSeed(next.seed);
          return;
        }
        setPreview(undefined);
        const result = await api.previewCasting(story.id, { ...input, ...(preset ? { preset } : { casting }), seed });
        if (preset && !result.preset_digest) throw Error('预览缺少预设摘要，请重新加载预设。');
        if (!lock) {
          setRevision(result.revision ?? currentRevision ?? revision);
          setObserved(currentRevision);
        }
        setConflict(false);
        if (casting.initial) setSeed(result.seed);
        setPreview({ casting: preset ? undefined : casting, result });
        return;
      }
      setBusy(true);
      const localRevision = preview?.result.revision ?? revision ?? currentRevision;
      if (!lock && !localRevision) throw Error('缺少资源版本，请重新预览。');
      await api.createSave({
        name: name.trim(), story_id: story.id, ...input, switch_to: true,
        revision: lock ? undefined : localRevision,
        preset, preset_digest: preset ? preview?.result.preset_digest : undefined,
        control: controls.includes(control) ? control : undefined,
        casting: preview?.casting, seed: preview?.result.seed ?? seed,
      });
      onCreated(name.trim());
    } catch (ex) {
      if (ex instanceof ApiError && ex.status === 409) setConflict(true);
      setSubmitError((ex as Error).message);
      setBusy(false);
    } finally {
      setPreviewing(undefined);
    }
  }

  return <Modal title="新建存档与创角" onClose={() => { if (!busy) onClose(); }} large>
    {lock && <div className="field">
      <strong>工坊组合 · {lock.profile_id}</strong>
      <small className="mono muted">锁定版本 {lock.lock_id}</small>
    </div>}
    <form onSubmit={(e) => { e.preventDefault(); submit('create'); }}>
      <fieldset className="new-save" disabled={busy || !!previewing}>
        <fieldset className="new-save" disabled={editing}>
        <div className="grid-2">
          <div className="field">
            <label htmlFor="save-name">新存档名称</label>
            <input className="input" id="save-name" required autoFocus value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="save-story">选择故事</label>
            <select className="select" id="save-story" disabled={!story} value={story?.id ?? ''}
              onChange={(e) => chooseStory(stories[e.target.selectedIndex])}>
              {stories.map((s) => <option key={s.id} value={s.id}>
                {s.name} ({s.id}){s.validation.valid ? '' : ' [配置有误]'}
              </option>)}
            </select>
          </div>
          {story?.validation.valid && <>
            <div className="field">
              <label htmlFor="save-start">开局起点</label>
              <select className="select" id="save-start" value={start} onChange={(e) => { if (start !== e.target.value) chooseStart(e.target.value); }}>
                {Object.keys(story.data?.starts ?? {}).map((id) => <option key={id}>{id}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="save-player">创角模板</label>
              <select className="select" id="save-player" disabled={!!replaced} value={player} onChange={(e) => setPlayer(e.target.value)}>
                <option value="">{replaced ? `已选角 · ${displayName(replaced.id) ?? replaced.id}` : '默认模板'}</option>
                {templates.map((id) => <option key={id}>{id}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="save-control">玩家角色</label>
              <select className="select" id="save-control" value={control} onChange={(e) => playAs(e.target.value)}>
                <option value="">故事默认{catalog && ` · ${displayName(catalog.initial_control) ?? catalog.initial_control}`}</option>
                {control && !controls.includes(control) && <option value={control}>{control}（缺席，请重选）</option>}
                <optgroup label="扮演现有人物">
                  {controls.map((id) => <option key={id} value={id}>{[displayName(id), id].filter(Boolean).join(' · ')}</option>)}
                </optgroup>
                {catalog && <optgroup label="全库选卡 · 替换创角位">
                  {Object.entries(catalog.cards).map(([id, card]) => <option key={id} value={`card:${id}`}>{card.name} · {id}</option>)}
                </optgroup>}
              </select>
            </div>
          </>}
        </div>
        {error ? <div className="toolbar-left" role="alert">
          <span>{error}</span>
          <button type="button" className="btn btn-sm" onClick={() => setRetry((n) => n + 1)}><RefreshCw size={13} /> 重试</button>
        </div> : story && !story.validation.valid ? <ValidationBanner status={story.validation} />
          : !form ? <span className="muted">{story ? '正在加载问卷…' : '正在加载故事…'}</span>
          : form.questions.length > 0 && <>
            <strong>创角问答{catalog && ` · ${displayName(catalog.initial_control) ?? catalog.initial_control}`}</strong>
            {form.questions.map((q) => <div key={q.id} className="field">
              <label htmlFor={`question-${q.id}`}>{q.question}</label>
              {q.detail && <small className="muted">{q.detail}</small>}
              <CreationInput id={`question-${q.id}`} control={form.controls[q.id]} choices={q.options} value={answers[q.id]}
                onChange={(value) => {
                  invalidate();
                  setAnswers((prev) => ({ ...prev, [q.id]: value }));
                }} />
            </div>)}
          </>}
        </fieldset>
        {story?.validation.valid && <details className="casting" ref={castingPanel}
          onKeyDown={(e) => { if (e.key === 'Enter' && e.target instanceof HTMLInputElement) e.preventDefault(); }}>
          <summary>选角、资源包、开局数据与预设 <span className={`badge ${preview && !editing ? 'badge-ok' : 'badge-muted'}`}>
            {editing ? '开局数据编辑中' : preview ? `已预览 · ${Object.keys(preview.result.cast).length} 人` : count ? `${count} 项待预览` : '故事默认'}
          </span></summary>
          <div className="casting-body">
            {catalogError ? <div role="alert" className="toolbar-left">{catalogError}
              <button type="button" className="btn btn-sm" onClick={() => setCatalogRetry(catalogRetry + 1)}>
                <RefreshCw size={14} /> 重试
              </button></div> : !catalog ? <span className="muted">正在加载选角…</span> : <>
              <fieldset className="casting-body" disabled={editing}>
                <CastingEditor draft={draft} catalog={catalog} onChange={changeDraft} />
              </fieldset>
              <InitialEditor text={draft.initial} active={patch.active} error={patch.error} view={view} ready={!!form}
                pending={pending} onEdit={setPending} onChange={changeInitial} loading={previewing === 'inspect'}
                onLoad={() => submit('inspect')} onHide={() => setView(undefined)} />
              <div className="toolbar-right">
                {(count > 0 || preview || seed !== undefined) && <button type="button" className="btn btn-sm" disabled={editing} onClick={() => changeDraft(castingDraft())}>
                  <RotateCcw size={14} /> 恢复默认
                </button>}
                <button type="button" className="btn" disabled={!form || editing || !!patch.error} onClick={() => submit('preview')}>
                  <Eye size={14} /> {previewing === 'preview' ? '正在预览…' : preview ? '重新预览' : patch.active ? '预览开局' : '预览阵容'}
                </button>
              </div>
              {preview && !editing && <div className="field" role="status">
                <small className="muted">种子 {preview.result.seed}</small>
                <small className="muted">已加载：{Object.entries(preview.result.packages ?? {}).map(([id, version]) => `${id} ${version}`).join('、')}</small>
                {preview.result.warnings.map((warning, i) => <div key={i} className="casting-warning">{warning}</div>)}
                {Object.entries(preview.result.cast).map(([id, person]) => <div key={id} className="list-item-sub">
                  <strong>{preview.result.controlled_id === id && '玩家 · '}{person.name}</strong> {id} · {person.card}
                  {person.age_years != null && ` · ${person.age_years}岁`}
                  {person.occupation && ` · ${person.occupation}`}
                  {person.scene && ` · ${catalog.scenes[person.scene] ?? person.scene}`}
                  {person.arrival?.arrival === 'delayed' && ` · ${person.arrival.after} 分钟后登场`}
                  {person.arrival?.arrival === 'trigger' && ` · 登场条件：${person.arrival.trigger}`}
                  {person.arrival?.arrival === 'natural' && ' · 自然登场'}
                </div>)}
              </div>}
            </>}
          </div>
        </details>}
        {stale && <div role="alert" className="alert alert-error">资源或预设版本已变化。输入已保留，请重新预览。</div>}
        {submitError && <div role="alert" className="alert alert-error">{submitError}</div>}
        <div className="toolbar-right">
          <button type="button" className="btn" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" disabled={!form || !name.trim() || needsPreview}>
            <Plus size={14} /> {busy ? '正在创建…' : '创建并切换存档'}
          </button>
        </div>
      </fieldset>
    </form>
  </Modal>;
}
