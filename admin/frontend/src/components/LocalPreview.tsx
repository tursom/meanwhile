import { MinusCircle, RotateCcw } from 'lucide-react';
import type { WorkshopSecurity } from '../types';
import { SecurityDetails } from './WorkshopSecurity';

export type Choices = { decisions: Record<string, string>; exclude: string[] };
export type LocalPlan = {
  profile_id: string;
  plan_id: string | null;
  prefetch_id?: string | null;
  ready: boolean;
  roots: { key: string; label: string; origin: string; active?: boolean; sha256?: string }[];
  packages: { id: string; package_id: string; version: string; sha256: string; origin?: string;
    security?: WorkshopSecurity; release_digest?: string }[];
  conflicts: {
    id: string; kind: string; title: string; detail: string; paths: string[];
    options: { id: string; label: string; disabled?: string }[];
    selected?: string | null;
  }[];
  errors: string[];
  bindings: {
    resource_id: string; resource_version: string; definition_digest: string; provider: string; targets: string[];
  }[];
};

export function LocalPreview({ plan, choices, pending, onChoose }: {
  plan: LocalPlan;
  choices: Choices;
  pending: boolean;
  onChoose: (choices: Choices) => void;
}) {
  const { decisions, exclude } = choices;
  // Some previews omit excluded roots. Keep them individually reversible by key.
  const roots = new Map(plan.roots.map((root) => [root.key, root]));
  const keys = new Set([...roots.keys(), ...exclude]);
  const inactive = Object.keys(decisions).filter((id) => !plan.conflicts.some((c) => c.id === id));

  function clear(id: string) {
    const next = { ...decisions };
    delete next[id];
    onChoose({ decisions: next, exclude });
  }

  return <section className="workshop-stack" aria-label="离线预览">
    <div className="toolbar-left" role="status">
      <strong>预览 · {plan.profile_id}</strong>
      <span className={`badge ${!pending && plan.ready ? 'badge-ok' : 'badge-accent'}`}>{pending ? '计算中' : plan.ready ? '已就绪' : '待处理'}</span>
      <span className="muted">{plan.packages.length} 个包 · {plan.bindings.length} 项绑定</span>
    </div>
    {!!plan.errors.length && <div role="alert" className="alert alert-error">
      {plan.errors.map((error, i) => <span key={i}>{error}</span>)}
    </div>}
    {!!keys.size && <div className="field">
      <strong>根包</strong>
      {[...keys].map((key) => {
        const root = roots.get(key);
        const skipped = exclude.includes(key);
        return <div className="workshop-row" key={key}>
          <div className="field">
            <span className={skipped || root?.active === false ? 'muted' : ''}>
              {skipped ? '已排除 · ' : root?.active === false ? '已随选择停用 · ' : ''}{root?.label ?? key}
            </span>
            {root && <small className="mono muted">SHA-256 {root.sha256 ?? key}</small>}
          </div>
          <button type="button" className="btn btn-sm" onClick={() => onChoose({ decisions,
            exclude: skipped ? exclude.filter((k) => k !== key) : [...exclude, key],
          })}>{skipped ? <><RotateCcw size={13} />恢复根包</> : <><MinusCircle size={13} />排除根包</>}</button>
        </div>;
      })}
    </div>}
    {plan.conflicts.map((conflict) => {
      const { id, options, selected } = conflict;
      const tried = Object.hasOwn(decisions, id) ? decisions[id] : undefined;
      const choice = pending || selected === undefined ? tried : selected;
      const invalid = !pending && tried != null && (choice !== tried || !options.some((o) => o.id === tried && !o.disabled));
      return <section className="local-conflict" key={id} aria-label={conflict.title}>
        <div className="toolbar-left">
          <span className="badge badge-accent">{conflict.kind}</span>
          <strong>{conflict.title}</strong>
          {tried != null && <button type="button" className="btn btn-sm" onClick={() => clear(id)}>
            <RotateCcw size={13} />清除选择
          </button>}
        </div>
        <span>{conflict.detail}</span>
        {conflict.paths.map((path, i) => <small className="mono muted" key={i}>{path}</small>)}
        {invalid && <small className="casting-warning">原选择「{tried}」已失效，请重新选择。</small>}
        {options.map((option) => <label key={option.id} className="local-option">
          <input type="radio" name={`conflict-${id}`} checked={choice === option.id && !option.disabled}
            disabled={!!option.disabled} onChange={() => onChoose({ decisions: { ...decisions, [id]: option.id }, exclude })} />
          <span>{option.label}{option.disabled && <small className="casting-warning">不可选：{option.disabled}</small>}</span>
        </label>)}
      </section>;
    })}
    {inactive.map((id) => <div className="toolbar-left" key={id}>
      <small className="muted">本次未列出的冲突 · {id} → {decisions[id]}</small>
      <button type="button" className="btn btn-sm" onClick={() => clear(id)}><RotateCcw size={13} />清除选择</button>
    </div>)}
    <details>
      <summary>整包清单 · {plan.packages.length}</summary>
      {plan.packages.map((pkg, i) => <div className="field mono" key={i}>
        <strong>{pkg.id}@{pkg.version}</strong>
        {pkg.origin && <small>来源 · {pkg.origin}</small>}
        {pkg.security ? <SecurityDetails pkg={pkg} /> : <small>包 ID · {pkg.package_id}</small>}
        <small className="muted">SHA-256 {pkg.sha256}</small>
      </div>)}
    </details>
    <details>
      <summary>资源绑定 · {plan.bindings.length}</summary>
      {plan.bindings.map((binding, i) => <div className="field mono" key={i}>
        <strong>{binding.resource_id}@{binding.resource_version}</strong>
        <small>提供包 · {binding.provider}</small>
        <small className="muted">定义摘要 · {binding.definition_digest}</small>
        {binding.targets.map((target, j) => <small key={j}>引用 · {target}</small>)}
      </div>)}
    </details>
  </section>;
}
