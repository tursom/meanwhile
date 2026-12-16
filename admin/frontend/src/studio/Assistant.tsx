import { useLayoutEffect, useRef, useState } from 'react';
import { Check, ClipboardCheck, Send, Sparkles, X } from 'lucide-react';
import { request } from '../api';
import { checkedIntent, executionDraft, requiresExecution, type TurnIntent } from './execution';
import './assistant.css';

type Draft = Record<string, any>;
type Props = {
  base: string;
  version: string;
  regenerate: boolean;
  draft: Draft;
  onDraft: (draft: Draft) => void;
  onExecution?: (intent: TurnIntent, quote: Draft) => void;
  stale?: boolean;
  player?: boolean;
  operations?: Draft;
};
type Answer = { version: string; status?: string; intent?: TurnIntent; draft?: Draft; report?: string; quote?: Draft };

const modes = { partial: '局部补全', full: '完整主持', check: '一致性检查' };
const fields = {
  narration: '正文', changes: '状态变化', payments: '交易', routes: '移动路线',
  schedule: '场景安排', graph: '世界图',
};

function choices<T extends string>(labels: Record<T, string>, options: unknown): T[] {
  return (Object.keys(labels) as T[]).filter(k => Array.isArray(options) && options.includes(k));
}

export function assistantOptions({ operations, player, draft }: Pick<Props, 'operations' | 'player' | 'draft'>) {
  const spec = operations === undefined ? { enabled: true, modes: Object.keys(modes), fields: Object.keys(fields), maxInstruction: 4096 }
    : operations?.assistant;
  if (requiresExecution(operations)) {
    const allowed = choices(modes, spec.modes).filter(key => key === 'full');
    return { execution: true, enabled: spec.enabled === true && allowed.length > 0, modes: allowed, fields: [], max: 0 };
  }
  const available = choices(fields, spec?.fields).filter(key => !Object.hasOwn(draft, 'advance') || key === 'narration');
  const allowed = choices(modes, spec?.modes).filter(key => (!player || key === 'full') && (key !== 'partial' || available.length));
  return { execution: false, modes: allowed, fields: available, max: spec?.maxInstruction,
    enabled: spec?.enabled === true && Number.isSafeInteger(spec.maxInstruction) && spec.maxInstruction >= 0 && allowed.length > 0 };
}

export function Assistant(props: Props) {
  const options = assistantOptions(props);
  if (options.execution && (props.regenerate || props.stale))
    return <small>请返回最新分支头检查行动。</small>;
  if (options.execution && (!options.enabled || !props.onExecution))
    return <small>此档仅支持正式执行，当前不可用。</small>;
  if (!options.enabled) return <small>AI 助手当前不可用，请手工录入草稿。</small>;
  // A change of branch, perspective or turn base also clears private instructions and results.
  const scope = JSON.stringify([props.base, props.version, props.regenerate, !!props.player, options]);
  return <AssistantPanel key={scope} {...props} options={options} />;
}

function AssistantPanel({ base, version, regenerate, draft, onDraft, onExecution, player, options }: Props & { options: ReturnType<typeof assistantOptions> }) {
  const { execution } = options;
  const [mode, setMode] = useState(options.modes[0]);
  const [field, setField] = useState(options.fields[0]);
  const [instruction, setInstruction] = useState('');
  const [answer, setAnswer] = useState<Answer>();
  const [delivered, setDelivered] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const active = useRef<AbortController | null>(null);
  const deliver = useRef(onDraft);
  const source = JSON.stringify(draft);
  const ready = !!version && typeof draft.input === 'string' && !!draft.input.trim();

  useLayoutEffect(() => { deliver.current = onDraft; }, [onDraft]);

  useLayoutEffect(() => {
    setAnswer(undefined);
    setError('');
    setBusy(false);
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [source, mode, field, instruction]);

  async function send() {
    if (!ready || active.current || !options.modes.includes(mode) || (mode === 'partial' && !options.fields.includes(field))) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError('');
    setDelivered('');
    setAnswer(undefined);
    try {
      const body = execution ? { version, mode: 'full', execution: true, draft: executionDraft(draft) }
        : { version, regenerate, draft, instruction, mode, field: mode === 'partial' ? field : undefined };
      const result = await request<Answer>(`${base}/assist`, {
        method: 'POST', signal: controller.signal,
        body: JSON.stringify(body),
      });
      if (controller.signal.aborted) return;
      if (execution) {
        const intent = checkedIntent(result, version, draft.input);
        if (intent && !result.quote) throw Error('缺少执行预算，请重新检查。');
        if (intent && result.quote) onExecution?.(intent, result.quote);
        else setError('当前行动受阻，无法执行。');
        return;
      }
      if (result.version !== version) throw new Error('分支版本已变化，请刷新后再生成。');
      if (result.status !== undefined && result.status !== 'ready') throw Error('当前无法生成草稿。');
      if (mode === 'check' ? !result.report : !result.draft) throw new Error('没有收到有效的候选结果。');
      if (player && result.draft) {
        deliver.current(result.draft);
        setDelivered(JSON.stringify(result.draft));
      } else setAnswer(result);
    } catch (cause) {
      if (controller.signal.aborted) return;
      const message = cause instanceof Error ? cause.message : '';
      const fallback = execution ? '行动检查未完成，请稍后重新检查。' : '本次未能生成，请重试或手工录入。';
      setError(player && (execution || message !== 'AI 助手未配置，请手工录入草稿。') ? fallback : message || fallback);
    } finally {
      if (active.current === controller) {
        active.current = null;
        setBusy(false);
      }
    }
  }

  const sendLabel = execution ? '检查行动' : mode === 'check' ? '发送并检查' : '发送并生成草稿';
  return <section className="mw-assistant" aria-label="AI 助手">
    {execution ? <small>检查行动不会写档。确认后将正式执行，生成正文并发布本回合。</small> : <>
      <div className="mw-assistant-row">
        <strong><Sparkles size={15} aria-hidden /> AI 助手</strong>
        {!player && <div className="mw-assistant-modes" role="group" aria-label="助手模式">
          {options.modes.map(key =>
            <button key={key} type="button" disabled={busy} aria-pressed={mode === key}
              onClick={() => setMode(key)}>{modes[key]}</button>)}
        </div>}
        {!player && mode === 'partial' && <select className="select" aria-label="补全字段" value={field}
          disabled={busy} onChange={e => setField(e.target.value as keyof typeof fields)}>
          {options.fields.map(key => <option key={key} value={key}>{fields[key]}</option>)}
        </select>}
      </div>
      <textarea className="textarea" aria-label="本次要求" rows={2} maxLength={options.max} value={instruction}
        placeholder={mode === 'check' ? '检查重点（可选）' : '本次要求（可选），如：放慢节奏，保留对话余地'}
        disabled={busy} onChange={e => setInstruction(e.target.value)} />
      <small>发送至服务器配置的模型：本次要求、整份草稿（含玩家原文）、本分支上下文（含人物私密档案、世界书、近期剧情与感知）及适用的导演任务。可能多次请求。不会自动写档。</small>
    </>}
    <div className="mw-assistant-row">
      <button className="btn btn-primary" type="button" disabled={!ready || busy} onClick={send}>
        {execution || mode === 'check' ? <ClipboardCheck size={15} /> : <Send size={14} />}
        {busy ? (execution ? '检查中…' : '等待模型…') : sendLabel}
      </button>
      {!ready && <small>{version ? '请先填写玩家输入' : '等待载入分支'}</small>}
      {busy && <button className="btn btn-sm" type="button" onClick={() => {
        active.current?.abort();
        active.current = null;
        setBusy(false);
      }}><X size={14} />停止等待</button>}
    </div>
    {error && <span role="alert">{error}</span>}
    {player && delivered === source && <small role="status">草稿已生成，待预演。</small>}
    {!player && answer && <div className="mw-assistant-result" aria-live="polite">
      <strong>{answer.report ? '检查意见' : '候选草稿'}</strong>
      <pre>{answer.report ?? JSON.stringify(answer.draft, null, 2)}</pre>
      <div className="mw-assistant-row">
        {answer.draft && <button className="btn btn-primary btn-sm" type="button" onClick={() => {
          onDraft(answer.draft!);
          setAnswer(undefined);
        }}><Check size={14} />采用草稿</button>}
        <button className="btn btn-sm" type="button" onClick={() => setAnswer(undefined)}>
          <X size={14} />关闭
        </button>
      </div>
    </div>}
  </section>;
}
