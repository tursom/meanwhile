import { useEffect, useState } from 'react';
import { Plus, RefreshCw } from 'lucide-react';
import { api } from '../api';
import type { CreationForm, StoryItem } from '../types';
import { CreationInput, type Answer } from './CreationInput';
import { Modal, ValidationBanner } from './FormPrimitives';

export function NewSaveDialog({ onClose, onCreated }: {
  onClose: () => void;
  onCreated: (name: string) => void;
}) {
  const [stories, setStories] = useState<StoryItem[]>([]);
  const [story, setStory] = useState<StoryItem>();
  const [name, setName] = useState('');
  const [start, setStart] = useState('');
  const [player, setPlayer] = useState('');
  const [control, setControl] = useState('');
  const [templates, setTemplates] = useState<string[]>([]);
  const [form, setForm] = useState<CreationForm>();
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState('');

  function chooseStory(next: StoryItem) {
    setStory(next);
    setStart(next.default_start);
    setPlayer('');
    setTemplates([]);
    setControl('');
  }

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError('');
    setSubmitError('');
    setForm(undefined);
    setAnswers({});
    async function load() {
      if (!story) {
        const { items } = await api.listStories(signal);
        if (signal.aborted) return;
        if (!items.length) throw new Error('资源库中暂无故事');
        setStories(items);
        chooseStory(items.find((item) => item.validation.valid) ?? items[0]);
      } else if (story.validation.valid) {
        const spec = await api.storyForm(story.id, start, player, signal);
        if (signal.aborted) return;
        setTemplates(spec.templates);
        setForm(spec);
      }
    }
    load().catch((ex) => { if (!signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [story, start, player, retry]);

  async function create() {
    if (busy || !name.trim() || !story || !form) return;
    const cleaned = Object.fromEntries(Object.entries(answers).filter(([, v]) =>
      v !== null && (!Array.isArray(v) || v.length > 0)));
    const missing = form.questions.find((q) => form.controls[q.id].required && !Object.hasOwn(cleaned, q.id));
    if (missing) return setSubmitError(`请填写：${missing.question}`);
    setBusy(true);
    setSubmitError('');
    try {
      await api.createSave({
        name: name.trim(), story_id: story.id, start: start || undefined,
        player: player || undefined, control: control || undefined, answers: cleaned, switch_to: true,
      });
      onCreated(name.trim());
    } catch (ex) {
      setSubmitError((ex as Error).message);
      setBusy(false);
    }
  }

  return <Modal title="新建存档与创角" onClose={() => { if (!busy) onClose(); }} large>
    <form onSubmit={(e) => { e.preventDefault(); create(); }}>
      <fieldset className="new-save" disabled={busy}>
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
              <select className="select" id="save-start" value={start} onChange={(e) => setStart(e.target.value)}>
                {Object.keys(story.data?.starts ?? {}).map((id) => <option key={id}>{id}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="save-player">创角模板</label>
              <select className="select" id="save-player" value={player} onChange={(e) => setPlayer(e.target.value)}>
                <option value="">默认模板</option>
                {templates.map((id) => <option key={id}>{id}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="save-control">初始控制对象</label>
              <select className="select" id="save-control" value={control} onChange={(e) => setControl(e.target.value)}>
                <option value="">故事默认</option>
                {Object.keys(story.data?.cast ?? {}).map((id) => <option key={id}>{id}</option>)}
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
            <strong>创角问答</strong>
            {form.questions.map((q) => <div key={q.id} className="field">
              <label htmlFor={`question-${q.id}`}>{q.question}</label>
              {q.detail && <small className="muted">{q.detail}</small>}
              <CreationInput id={`question-${q.id}`} control={form.controls[q.id]} choices={q.options} value={answers[q.id]}
                onChange={(value) => setAnswers((prev) => ({ ...prev, [q.id]: value }))} />
            </div>)}
          </>}
        {submitError && <div role="alert" className="alert alert-error">{submitError}</div>}
        <div className="toolbar-right">
          <button type="button" className="btn" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" disabled={!form || !name.trim()}>
            <Plus size={14} /> {busy ? '正在创建…' : '创建并切换存档'}
          </button>
        </div>
      </fieldset>
    </form>
  </Modal>;
}
