import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Eye, Redo2, Undo2, Trash2, Check, PanelLeft, PanelRight } from 'lucide-react';
import { ApiError, confirmSubmission, request, submissionPayload } from '../api';
import { ResourceRevision, useSession } from '../components/Session';
import { Modal } from '../components/FormPrimitives';
import { Atlas } from './Atlas';
import { Inspector, Outline } from './Inspector';
import { inspect } from './inspectorModel';
import { buildIndex } from './objectIndex';
import { Author } from './Author';
import { Assistant } from './Assistant';
import { requiresExecution, type TurnIntent } from './execution';
import { Maintenance } from './Maintenance';
import { Console, Json, Operations, Simulation, type Context } from './Tools';
import { fieldLabel } from './SchemaForm';
import { reviewTurn, verificationDraft, type PendingSources } from './building';
import { DeclarativePanel } from './DeclarativeViews';
import { resolveComposer, resolveTabs, studioViews } from './studioViews';

type Data = Record<string, any>;
type Props = {
  ctx: Context;
  base: string;
  mode: '游戏' | '导演' | '创世';
  regenerate: boolean;
  stale: boolean;
  onGuard: (v: null | 'busy' | 'dirty') => void;
  onDone: (branch?: string, rendered?: string) => void;
};
const atlas = ['地图', '关系', '世界图', '视角', '时间线'] as const;
type Review = { result: Data; draft: Data; revision?: string } & (
  | { pending: PendingSources; payload?: never; unknown?: false; intent?: never }
  | { pending?: never; payload: string; unknown?: boolean; intent?: TurnIntent }
);

// Render the engine's common text styles without interpreting story content as HTML.
function Reading({ text }: { text: string }) {
  return (
    <article>
      {text.split('\n').map((line, i) => {
        if (line === '---') return <hr key={i} />;
        if (!line.trim()) return null;
        const quote = line.startsWith('> ');
        const body = quote ? line.slice(2) : line;
        return (
          <div key={i} className={quote ? 'st-quote' : ''}>
            {body
              .split('**')
              .map((part, j, all) =>
                j % 2 === 1 && j < all.length - 1 ? (
                  <strong key={j}>{part}</strong>
                ) : j % 2 === 1 ? (
                  '**' + part
                ) : (
                  part
                ),
              )}
          </div>
        );
      })}
    </article>
  );
}

export function Workbench({ ctx, base, mode, regenerate, stale, onGuard, onDone }: Props) {
  const author = mode === '创世',
    player = mode === '游戏';
  const { save, branch, version, snapshot } = ctx;
  const execution = !author && requiresExecution(ctx.catalog?.operations);
  const { config, me } = useSession();
  const assist = config.features.includes(execution ? 'execution' : 'assistant');
  const resourceRevision = useContext(ResourceRevision);
  const [password, setPassword] = useState('');
  const [view, setView] = useState<string>(author ? '创世' : '剧情');
  const [side, setSide] = useState<'left' | 'right' | null>(null);
  const [selection, setSelection] = useState<[string, string]>(['characters', snapshot.controlled_id]);
  const [initial] = useState<Data>(() => {
    if (author) return { intent: '', operations: [] };
    const turn = { input: ctx.original_input || '', minutes: 0 };
    return execution ? turn : { ...turn, narration: '' };
  });
  const [history, setHistory] = useState([initial]);
  const [cursor, setCursor] = useState(0);
  const [raw, setRaw] = useState<string>();
  const [busy, setBusy] = useState(false);
  // A second click can arrive before React renders the disabled button.
  const inFlight = useRef(false);
  const [error, setError] = useState('');
  const [review, setReview] = useState<Review>();
  const needsPassword = author && !review?.unknown && me.login_method === 'password';
  const [newBranch, setNewBranch] = useState('');
  const [approved, setApproved] = useState(false);
  const [checked, setChecked] = useState(false);
  const frozen = busy || review ? { inert: '' } : {};
  const draft = history[cursor];
  const pending = review?.pending;
  const verification = pending && verificationDraft(draft, pending);
  const dirty = draft !== initial || raw !== undefined || !!newBranch;
  const disabled = busy || stale || raw !== undefined || execution || (player && !draft.narration);
  useLayoutEffect(() => onGuard(busy || review ? 'busy' : dirty ? 'dirty' : null), [busy, dirty, review, onGuard]);
  useEffect(() => {
    if (!review) setPassword('');
    if (author && review && !review.unknown && !busy && resourceRevision && review.revision !== resourceRevision) {
      setReview(undefined);
      setError('资源库已变化，草稿已保留，请重新预演。');
    }
    if (review && !review.unknown && !busy && (stale || review.result.version !== version || review.draft !== draft))
      setReview(undefined);
  }, [review, busy, stale, version, draft, author, resourceRevision]);
  function change(d: Data) {
    if (review || busy) return;
    if (regenerate) d = { ...d, input: ctx.original_input };
    const next = [...history.slice(Math.max(0, cursor - 79), cursor + 1), d];
    setHistory(next);
    setCursor(next.length - 1);
    setError('');
    setRaw(undefined);
  }
  function applyJson() {
    if (raw === undefined) return;
    try {
      const d = JSON.parse(raw);
      if (!d || typeof d !== 'object' || Array.isArray(d)) throw Error('草稿必须为对象');
      if (
        author
          ? typeof d.intent !== 'string' ||
            !Array.isArray(d.operations) ||
            d.operations.some((op: any) => !op || typeof op !== 'object')
          : typeof d.input !== 'string' ||
            (!execution && !(typeof d.narration === 'string' || Array.isArray(d.narration))) ||
            ((!execution || d.minutes !== undefined) && !Number.isInteger(d.minutes))
      )
        throw Error('请检查草稿必填字段');
      if (regenerate && d.input !== ctx.original_input) throw Error('须沿用原输入');
      change(d);
    } catch (e: any) {
      setError(e.message);
    }
  }
  function reviewExecution(intent: TurnIntent, quote: Data) {
    if (!execution || !assist || regenerate || stale || busy || review || raw !== undefined) return;
    setError('');
    setChecked(false);
    setReview({ result: { version, quote }, draft, intent, payload: JSON.stringify({ intent }) });
  }
  async function preview() {
    if (disabled || (review && !verification)) return;
    setBusy(true);
    setError('');
    setApproved(false);
    setChecked(false);
    try {
      const result = await request<Data>(base + (author ? '/author/preview' : '/studio/preview'), {
        method: 'POST',
        body: JSON.stringify(author ? { draft } : { draft: verification ?? draft, version, regenerate }),
      });
      if (version !== result.version) {
        setReview(undefined);
        throw Error('版本已更改，请重新读取工作台');
      }
      const next = reviewTurn(draft, author ? undefined : result.report?.building, pending);
      if (next.pending) {
        setReview({ result, draft, pending: next.pending });
        return;
      }
      const submission = author
        ? { draft, approval: result.approval }
        : { turn: next.turn, regenerate: regenerate ? newBranch.trim() : undefined };
      if (author && !result.approval) throw Error('预演缺少确认摘要');
      const payload = author ? JSON.stringify(submission) : submissionPayload(version, submission);
      setReview({ result, draft, payload, revision: resourceRevision });
    } catch (e: any) {
      if (e instanceof ApiError && e.status === 409) setReview(undefined);
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function recover() {
    if (!review?.unknown || busy || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    try {
      const { request_id } = JSON.parse(review.payload);
      const receipt = await request<Data>(`${base}/studio/receipts/${request_id}`);
      if (receipt.found === true && typeof receipt.branch === 'string' && Number.isInteger(receipt.node)) {
        onDone(receipt.branch, `已核对回执 · 节点 #${receipt.node}`);
      } else if (receipt.found === false) {
        setChecked(true);
        setError('尚无已提交回执，可使用原请求 ID 恢复。' + (review.intent ? '恢复可能再次产生模型费用。' : ''));
      } else throw Error('回执无效，请重新核对。');
    } catch (e: any) {
      setError(player ? '暂时无法核对回执，请稍后再查。' : e.message);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  async function commit() {
    if (!review?.payload || inFlight.current || busy || (stale && !review.unknown) || (author && !approved) || (review.unknown && !checked) ||
        (needsPassword && !password) || (execution && !assist) ||
        !!review.intent !== execution || review.result.version !== version || review.draft !== draft) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    let payload = review.payload;
    let submitted = false;
    try {
      const endpoint = review.intent ? '/turn-executions' : author ? '/author/apply' : '/turns';
      let body = payload;
      if (!review.unknown && (author || review.intent)) {
        payload = submissionPayload(version, JSON.parse(payload));
        setPassword('');
        if (author) body = await confirmSubmission(base + '/author/confirm', payload, needsPassword ? password : undefined);
        else {
          const original = JSON.parse(payload);
          const { confirmation } = await request<{ confirmation: string }>(base + '/turn-executions/confirm', {
            method: 'POST', body: JSON.stringify({ ...original, status: 'requires_execution', quote: review.result.quote }),
          });
          if (!confirmation) throw Error('未获得执行确认，请重新检查。');
          body = JSON.stringify({ ...original, confirmation });
        }
      }
      submitted = true;
      const result = await request<Data>(base + endpoint, {
        method: 'POST',
        body,
      });
      if (review.intent && (result?.branch !== branch || !Number.isInteger(result.node))) throw Error('回执不完整');
      const receipt = player ? '' : result.rendered;
      onDone(result.branch, author ? draft.intent : receipt || (review.intent ? `已发布 · 节点 #${result.node}` : ''));
    } catch (e: any) {
      if (!submitted || (e instanceof ApiError && e.status < 500)) {
        setError(review.unknown && e.status === 403 ? '未命中回执，请先核对原分支和在途请求。' :
          player && review.intent ? '本次行动未能发布，请核对分支后重新检查。' : e.message);
        setReview(undefined);
      } else {
        setChecked(false);
        setReview({ ...review, payload, unknown: true });
        setError('结果未明，请先核对记录。恢复请求将使用原请求 ID 与原参数。');
      }
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  const ctxProps = { ctx, draft, onDraft: change, base, regenerate };
  const catalog = ctx.catalog?.format === 'studio/1' ? ctx.catalog : undefined;
  const views = studioViews(catalog);
  const viewError = ctx.catalog?.views?.error;
  const composer = useMemo(() => resolveComposer(views), [views]);
  const { tabs: resolvedTabs, defaultTab } = useMemo(() => resolveTabs(views, { author, player }), [views, author, player]);
  const activeTab = resolvedTabs.find((t) => t.id === view) ?? resolvedTabs.find((t) => t.id === defaultTab) ?? resolvedTabs[0];
  const currentView = activeTab?.id ?? defaultTab;
  const index = useMemo(() => buildIndex(snapshot, catalog), [snapshot, catalog]);
  const model = useMemo(() => inspect({ snapshot, schema: ctx.turn_schema, types: ctx.types, draft }),
    [snapshot, ctx.turn_schema, ctx.types, draft]);
  const inspector = {
    snapshot,
    index,
    model,
    catalog,
    types: ctx.types,
    schema: ctx.turn_schema,
    draft,
    onDraft: change,
    selection,
    onSelect: (s: [string, string]) => {
      setSelection(s);
      setSide('right');
    },
  };
  const tools = !author && !player && currentView !== '视角';
  const items = Object.keys(draft).filter((k) => !['input', 'minutes', 'narration'].includes(k));
  const interrupted = review?.result.report?.simulation?.status === 'interrupted';
  const prev = ctx.rendered;
  return (
    <>
      {viewError && <div className="alert alert-error">管理视图声明未生效（已回退通用工作台）：{viewError}</div>}
      {regenerate && (
        <div className="st-bar">
          <label htmlFor="st-fork">重新生成到新分支</label>
          <input
            className="input"
            disabled={busy || !!review}
            id="st-fork"
            value={newBranch}
            onChange={(e) => setNewBranch(e.target.value)}
            placeholder="新分支名"
          />
        </div>
      )}
      <div {...frozen} className={`st-body ${tools ? 'st-grid' : ''} st-${side || 'center'}`}>
        {tools && (
          <aside className="st-outline">
            <Outline {...inspector} />
          </aside>
        )}
        <main className="st-main">
          {!player && (
            <nav className="st-tabs">
              {resolvedTabs.map((tab) => (
                <button
                  className={`sub-tab ${currentView === tab.id ? 'active' : ''}`}
                  key={tab.id}
                  disabled={(raw !== undefined && tab.id !== 'JSON') || (tab.id === 'AI 助手' && !assist) ||
                    (tab.id === '维护' && !config.features.includes('maintenance'))}
                  onClick={() => setView(tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </nav>
          )}
          <div className="st-content" key={currentView}>
            {currentView === '剧情' && (
              <div className="st-stack st-story">
                {composer.showHeader && (
                  <div className="st-inline">
                    <strong>
                      {snapshot.characters?.[snapshot.controlled_id]?.profile?.identity?.name ||
                        snapshot.controlled_id}
                    </strong>
                    <small>
                      {snapshot.world?.location} · 第 {snapshot.world.day} 天
                    </small>
                  </div>
                )}
                {prev && (
                  <details className="st-detail" open={player || composer.kind === 'readonly'}>
                    <summary>{composer.kind === 'proposal' ? '最近记录' : '当前回合'}</summary>
                    <Reading text={prev} />
                  </details>
                )}
                {composer.showPanel && (
                  <details className="st-detail">
                    <summary>角色面板 · {ctx.panel.length}</summary>
                    {ctx.panel.map((p, i) => (
                      <div key={i} className="st-inline">
                        <small>{p.label}</small>
                        {p.value}
                      </div>
                    ))}
                  </details>
                )}
                {composer.kind === 'readonly' ? (
                  <small className="muted">当前工作区已设为只读主视图，请从左侧大纲、领域面板或「操作」发起结构化变更。</small>
                ) : (
                  <>
                    <label className="st-stack">
                      {composer.inputLabel}
                      <textarea
                        className="textarea"
                        readOnly={regenerate}
                        value={draft.input}
                        onChange={(e) => change({ ...(player ? initial : draft), input: e.target.value })}
                      />
                    </label>
                    {!player && !execution &&
                      (typeof draft.narration === 'string' ? (
                        <label className="st-stack">
                          {composer.bodyLabel}
                          <textarea
                            className="textarea st-narration"
                            value={draft.narration}
                            onChange={(e) => change({ ...draft, narration: e.target.value })}
                          />
                        </label>
                      ) : (
                        <button className="btn" onClick={() => setView('操作')}>
                          编辑结构化正文
                        </button>
                      ))}
                    {!player && composer.showMinutes && (
                      <label className="st-inline">
                        经过分钟
                        <input
                          className="input"
                          type="number"
                          min="0"
                          value={draft.minutes ?? 0}
                          onChange={(e) => change({ ...draft, minutes: +e.target.value })}
                        />
                      </label>
                    )}
                  </>
                )}
              </div>
            )}
            {activeTab?.panel && (
              <DeclarativePanel
                panel={activeTab.panel}
                index={index}
                snapshot={snapshot}
                draft={draft}
                selection={selection}
                onSelect={inspector.onSelect}
                base={base}
                save={save}
                branch={branch}
                node={ctx.node}
                version={version}
                regenerate={regenerate}
                perceptions={ctx.perceptions}
                catalog={catalog}
              />
            )}
            {!assist && (player || (execution && currentView === '剧情')) && <small className="muted">
              {execution ? '此存档需要正式执行，当前未开放。' : 'AI 助手未开放，请切换到导演模式手工录入。'}
            </small>}
            {assist && (player || currentView === 'AI 助手' || (execution && currentView === '剧情')) && (
              <Assistant {...ctxProps} version={version} player={player} stale={stale} onExecution={reviewExecution}
                operations={execution ? ctx.catalog?.operations : catalog?.operations} />
            )}
            {currentView === '创世' && <Author base={base} snapshot={snapshot} draft={draft} onDraft={change} operations={catalog?.operations} />}
            {currentView === '查询' && <Console {...ctxProps} />}
            {currentView === '操作' && <Operations {...ctxProps} />}
            {currentView === '模拟' && <Simulation {...ctxProps} />}
            {atlas.map(
              (v) =>
                v === currentView && (
                  <Atlas
                    key={v}
                    view={v}
                    base={base}
                    snapshot={snapshot}
                    perceptions={ctx.perceptions}
                    selection={selection}
                    onSelect={inspector.onSelect}
                    save={save}
                    branch={branch}
                    node={ctx.node}
                    version={version}
                    regenerate={regenerate}
                    catalog={catalog}
                  />
                ),
            )}
            {currentView === 'JSON' && (
              <div className="st-stack">
                <div className="st-inline">
                  <button className="btn" disabled={raw === undefined} onClick={applyJson}>
                    应用到草稿
                  </button>
                  <button
                    className="btn"
                    disabled={raw === undefined}
                    onClick={() => {
                      setRaw(undefined);
                      setError('');
                    }}
                  >
                    放弃文本修改
                  </button>
                </div>
                <textarea
                  spellCheck={false}
                  aria-label="原始草稿"
                  className="code-editor"
                  value={raw ?? JSON.stringify(draft, null, 2)}
                  onChange={(e) => setRaw(e.target.value)}
                />
              </div>
            )}
            {currentView === '维护' && config.features.includes('maintenance') &&
              (dirty || regenerate || stale ? (
                <p>维护需要当前分支头且没有未提交的草稿。</p>
              ) : (
                <Maintenance
                  save={save}
                  branch={branch}
                  version={version}
                  snapshot={snapshot}
                  onDone={() => onDone()}
                />
              ))}
          </div>
        </main>
        {tools && (
          <aside className="st-inspector">
            <fieldset disabled={raw !== undefined || execution}>
              <Inspector {...inspector} />
            </fieldset>
          </aside>
        )}
      </div>
      {error && !review && (
        <div role="alert" className="alert alert-error st-error">
          {error}
        </div>
      )}
      <footer {...frozen} className="st-bar st-footer">
        {tools && (
          <div className="st-sides">
            <button className="btn" title="世界大纲" onClick={() => setSide(side === 'left' ? null : 'left')}>
              <PanelLeft size={16} />
            </button>
            <button className="btn" title="属性检查器" onClick={() => setSide(side === 'right' ? null : 'right')}>
              <PanelRight size={16} />
            </button>
          </div>
        )}
        <button
          className="btn"
          title="撤销草稿修改"
          disabled={!cursor || busy || raw !== undefined}
          onClick={() => {
            setCursor(cursor - 1);
            setError('');
          }}
        >
          <Undo2 size={16} />
        </button>
        <button
          className="btn"
          title="重做"
          disabled={cursor + 1 === history.length || busy || raw !== undefined}
          onClick={() => {
            setCursor(cursor + 1);
            setError('');
          }}
        >
          <Redo2 size={16} />
        </button>
        <button
          className="btn"
          title="清空草稿"
          disabled={!dirty || busy}
          onClick={() => {
            if (confirm('清空本次草稿？')) {
              setRaw(undefined);
              change(initial);
              setNewBranch('');
            }
          }}
        >
          <Trash2 size={16} />
        </button>
        <small>
          {raw !== undefined
            ? '文本未应用'
            : !dirty
              ? '未修改'
              : author
                ? `${draft.operations.length} 项设定`
                : player
                  ? '未提交'
                  : `草稿 · ${items.map(fieldLabel).join(' · ') || composer.tabLabel}`}
        </small>
        {!execution && (
          <button
            className="btn btn-primary"
            disabled={disabled || (regenerate && !newBranch.trim())}
            onClick={preview}
          >
            <Eye size={16} />
            {busy ? '处理中…' : '预演'}
          </button>
        )}
      </footer>
      {review && (
        <Modal
          large
          title={`${review.intent ? '确认行动' : author ? '创世确认' : '回合预演'} · ${save} / ${branch}${regenerate ? ' → ' + newBranch : ''}`}
          onClose={() => {
            if (!busy && !review.unknown) setReview(undefined);
          }}
        >
          <div className="st-stack st-review">
            {review.intent ? (
              <>
                <strong>玩家原文</strong>
                <article>{review.intent.input}</article>
                <strong>目标时间：{review.intent.minutes} 分钟</strong>
                <strong>行动计划：{review.intent.actions?.length || 0} 项</strong>
                <strong>模型、推理范围与费用上限</strong>
                <Json value={review.result.quote} />
                {!player && !!review.intent.actions?.length && <Json value={review.intent.actions} />}
                <p>仅授权本回合所需的判断和正文生成，可能调用模型并产生费用。执行成功后将直接发布到当前分支，不能先审阅正文。</p>
              </>
            ) : author ? (
              <>
                <strong>{draft.intent} · 不推进时间</strong>
                <Json value={JSON.parse(review.result.text).changes} />
                <Json value={draft.operations} />
                <label>
                  <input type="checkbox" disabled={busy || review.unknown} checked={approved} onChange={(e) => setApproved(e.target.checked)} />{' '}
                  我已核对目标、期限、可见性、修改权与自动效果，确认应用本批设定
                </label>
              </>
            ) : (
              <>
                {interrupted && (
                  <div className="alert alert-error">
                    时间推进在第 {review.result.report.simulation.actual_end_time} 分钟中断，原终点操作不会执行。
                  </div>
                )}
                {pending?.requests.map(({ task_id, question, projection, reply }) => (
                  <div className="st-detail st-stack" key={task_id}>
                    <strong>{question}</strong>
                    <small>动作：{projection.action_id} · 执行者：{projection.actor} · 物品：{projection.item}</small>
                    <div>来源：{projection.scene} / {projection.key}</div>
                    <Json value={projection.text} />
                    <label>
                      <input
                        type="checkbox"
                        disabled={busy}
                        checked={Object.hasOwn(pending.replies, task_id)}
                        onChange={(e) => {
                          const replies = { ...pending.replies, [task_id]: reply };
                          if (!e.target.checked) delete replies[task_id];
                          setReview({ result: review.result, draft, pending: { ...pending, replies } });
                        }}
                      />{' '}
                      确认来源与 {projection.item} 相符
                    </label>
                  </div>
                ))}
                <Reading text={player ? review.result.player_rendered : review.result.rendered} />
                {!player && (
                  <>
                    <strong>实际变化 · {review.result.diff.length}</strong>
                    {review.result.diff.map((row: Data, i: number) => (
                      <div className="st-diff" key={i}>
                        <code>{row.path.join(' › ')}</code>
                        {'before' in row && <del>{JSON.stringify(row.before)}</del>}
                        {'after' in row && <ins>{JSON.stringify(row.after)}</ins>}
                      </div>
                    ))}
                    <details>
                      <summary>规则、导演与完整报告</summary>
                      <Json value={review.result.report} />
                    </details>
                  </>
                )}
              </>
            )}
            {needsPassword && <label className="field">当前密码<input className="input" type="password" disabled={busy}
              autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} /></label>}
            {error && <div className="alert alert-error">{error}</div>}
            {review.unknown && <small>请求 ID：{JSON.parse(review.payload).request_id}</small>}
            <div className="st-inline st-actions">
              <button
                className="btn"
                disabled={busy}
                onClick={() => (review.unknown ? onDone() : setReview(undefined))}
              >
                {review.unknown ? '返回核对分支' : '继续编辑'}
              </button>
              {pending ? (
                <button className="btn btn-primary" disabled={disabled || !verification} onClick={preview}>
                  <Eye size={15} />
                  {busy ? '复验中…' : '复验来源'}
                </button>
              ) : review.unknown && (!checked || (stale && !author)) ? (
                <button className="btn btn-primary" disabled={busy} onClick={recover}>
                  核对回执
                </button>
              ) : (
                <button
                  className="btn btn-primary"
                  disabled={busy || (stale && !review.unknown) || (author && !approved) || (needsPassword && !password)}
                  onClick={commit}
                >
                  <Check size={15} />
                  {review.unknown ? '恢复原请求' : review.intent ? (busy ? '执行中…' : '确认执行并发布') : author ? '应用设定' : '提交回合'}
                </button>
              )}
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
