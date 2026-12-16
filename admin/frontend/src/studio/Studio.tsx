import { useEffect, useState } from 'react';
import { GitBranch, RefreshCw, RotateCcw } from 'lucide-react';
import { api, request } from '../api';
import type { SaveSummary } from '../types';
import type { Context } from './Tools';
import { Workbench } from './Workbench';
import { requiresExecution } from './execution';
import { resolveModeMenu, studioViews, type ModeId } from './studioViews';
import './studio.css';

type Guard = null | 'dirty' | 'busy';
type Props = { revision: number; onGuard: (state: Guard) => void };
type Target = { save: string; branch: string; regenerate: boolean };

export default function Studio({ revision, onGuard }: Props) {
  const [saves, setSaves] = useState<SaveSummary[]>([]);
  const [branches, setBranches] = useState<string[]>([]);
  const [target, setTarget] = useState<Target>();
  const [guard, setGuard] = useState<Guard>(null);
  const [ctx, setCtx] = useState<Context>();
  const [stale, setStale] = useState(false);
  const [error, setError] = useState('');
  const [empty, setEmpty] = useState(false);
  const [receipt, setReceipt] = useState('');
  const [mode, setMode] = useState<ModeId>('导演');
  const views = studioViews(ctx?.catalog);
  const modeMenu = resolveModeMenu(views);
  const activeMode = modeMenu.items.some((item) => item.id === mode) ? mode : modeMenu.defaultMode;
  const base = target
    ? `/saves/${encodeURIComponent(target.save)}/branches/${encodeURIComponent(target.branch)}`
    : '';
  useEffect(() => {
    onGuard(guard);
    if (!guard) return;
    const prevent = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener('beforeunload', prevent);
    return () => window.removeEventListener('beforeunload', prevent);
  }, [guard, onGuard]);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    api
      .listSaves(signal)
      .then((list) => {
        if (signal.aborted) return;
        setSaves(list.saves);
        setEmpty(!list.saves.length);
        const save = list.saves.find((s) => s.name === list.active_slot && !s.error);
        if (!target && save)
          setTarget({ save: save.name, branch: save.active_branch || 'main', regenerate: false });
      })
      .catch((e) => {
        if (!signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [revision, target]);
  useEffect(() => {
    if (!target) return;
    const controller = new AbortController();
    const { signal } = controller;
    request<Context>(`${base}/studio?regenerate=${target.regenerate}`, { signal })
      .then((data) => {
        if (!signal.aborted) setCtx(data);
      })
      .catch((e) => {
        if (!signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [target, base]);
  useEffect(() => {
    if (!target) return;
    const controller = new AbortController();
    const { signal } = controller;
    api
      .getSave(target.save, signal)
      .then((detail) => {
        if (signal.aborted) return;
        setBranches(detail.branches.map((s) => s.name));
        if (ctx && !target.regenerate && detail.branches.find((s) => s.name === ctx.branch)?.head !== ctx.node)
          setStale(true);
      })
      .catch((e) => {
        if (!signal.aborted) setError(e.message);
      });
    if (ctx && target.regenerate)
      request<Context>(base + '/context?regenerate=true', { signal })
        .then((data) => {
          if (!signal.aborted && ctx.version !== data.version) setStale(true);
        })
        .catch(() => {
          if (!signal.aborted) setStale(true);
        });
    return () => controller.abort();
  }, [revision, target, ctx, base]);

  function load(next?: Target, completed = false, result = '') {
    if (!completed && (guard === 'busy' || (guard && !confirm('放弃当前未提交的草稿？')))) return;
    setCtx(undefined);
    setGuard(null);
    setStale(false);
    setError('');
    setReceipt(result);
    setBranches([]);
    setTarget(next && { ...next });
  }
  return (
    <section className="studio">
      <div className="st-bar">
        <select
          aria-label="工作台存档"
          className="select"
          value={target?.save || ''}
          disabled={guard === 'busy'}
          onChange={(e) => {
            const s = saves.find((s) => s.name === e.target.value);
            if (s) load({ save: s.name, branch: s.active_branch || 'main', regenerate: false });
          }}
        >
          <option value="" disabled>
            选择存档
          </option>
          {saves.map((s) => (
            <option key={s.name} disabled={!!s.error} value={s.name}>
              {s.name}
            </option>
          ))}
        </select>
        {target && (
          <>
            <GitBranch size={15} />
            <select
              className="select"
              aria-label="工作台分支"
              value={target.branch}
              disabled={guard === 'busy'}
              onChange={(e) => load({ ...target, branch: e.target.value, regenerate: false })}
            >
              {[...new Set([target.branch, ...branches])].map((b) => (
                <option key={b}>{b}</option>
              ))}
            </select>
          </>
        )}
        <button
          className="btn btn-sm"
          title="重新读取工作台"
          disabled={guard === 'busy'}
          onClick={() => load(target)}
        >
          <RefreshCw size={14} />
        </button>
        {ctx && target && (
          <>
            {views?.workspace?.title && <span className="badge">{views.workspace.title}</span>}
            <small title={ctx.version}>
              第 {ctx.step} 步 · #{ctx.node}
            </small>
            {activeMode !== '创世' && (target.regenerate || !requiresExecution(ctx.catalog?.operations)) && (
              <button
                className="btn btn-sm"
                disabled={guard === 'busy' || (!ctx.step && !target.regenerate)}
                onClick={() => load({ ...target, regenerate: !target.regenerate })}
              >
                <RotateCcw size={14} />
                {target.regenerate ? '退出重新生成' : '重新生成'}
              </button>
            )}
            <div className="st-modes">
              {modeMenu.items.map((m) => (
                <button
                  key={m.id}
                  disabled={guard === 'busy' || (m.id === '创世' && target.regenerate)}
                  className={`sub-tab ${activeMode === m.id ? 'active' : ''}`}
                  aria-pressed={activeMode === m.id}
                  onClick={() => {
                    if (m.id === activeMode) return;
                    if (guard && !confirm('切换模式将丢弃当前草稿，继续吗？')) return;
                    setMode(m.id);
                    setReceipt('');
                    setGuard(null);
                  }}
                >
                  {m.label}
                </button>
              ))}
            </div>
          </>
        )}
      </div>
      {target?.regenerate && !ctx && error && (
        <button className="btn" onClick={() => load({ ...target, regenerate: false })}>
          返回分支头
        </button>
      )}
      {error && <div className="alert alert-error">{error}</div>}
      {stale && <div className="alert alert-error">分支已有变化。草稿已保留，请核对后重新读取。</div>}
      {!ctx && !error && (
        <p className="main-pane">
          {!target && saves.length
            ? '请选择工作台存档'
            : empty
              ? '暂无存档，请先在「存档」中新建。'
              : '正在读取世界…'}
        </p>
      )}
      {receipt && (
        <details className="st-receipt" open={!ctx}>
          <summary>提交成功 · 回执</summary>
          <pre>{receipt}</pre>
        </details>
      )}
      {ctx && target && (
        <Workbench
          key={activeMode}
          ctx={ctx}
          mode={activeMode}
          regenerate={target.regenerate}
          base={base}
          stale={stale}
          onGuard={setGuard}
          onDone={(branch = target.branch, rendered = '') =>
            load({ ...target, branch, regenerate: false }, true, rendered)
          }
        />
      )}
    </section>
  );
}
