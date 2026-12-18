import { useEffect, useState } from 'react'
import { ShieldCheck } from 'lucide-react'
import { confirmation, type Approved, type Draft, type Resolution, type Preview } from './model'
import { Digest, labels } from './Picker'
import { useSession } from '../session'

const groups = new Map(Object.entries({ changes: '包变更', roots: '根包', dependencies: '依赖与来源', behavior: '查询与行为',
  data: '数据与迁移', permissions: '权限与可见性', indexes: '索引', estimates: '耗时与空间估计', paths: '迁移路径',
  dependency_paths: '依赖路径', migrations: '迁移步骤', stages: '中间版本', installation: '初始化选择',
  migration_params: '迁移参数', undo_target: '撤销目标修订' }))
const actions = new Map([...labels, ...Object.entries({ change: '修改', reuse: '复用', validate: '校验', backfill: '补值',
  migrate: '迁移', rebuild: '重建', blocked: '阻断', added: '新增', reused: '沿用', changed: '变更', removed: '移除' })])
const notices = new Map(Object.entries({ existing_characters_not_initialized: '已有角色尚未初始化，新规则可能需要另行设置。',
  review_existing_actions_and_views: '请核对行动、查询和视图的变化，旧草稿可能不再适用。',
  reaction_subscription: '新增或变更事件订阅', migration_required: '需要显式迁移', component_removal: '不支持删除组件',
  trusted_change_required: '需要受信管理流程', unsupported_component_change: '不支持此组件变更',
  dependency_conflict: '依赖版本冲突，请一并选择兼容版本', missing_dependency: '缺少依赖', dependency_cycle: '依赖循环',
  retained_root: '保留为根包', unknown_migration_path: '找不到迁移路径', ambiguous_migration_path: '请指定迁移路径',
  unknown_migration_parameters: '未知的迁移参数', unused_path: '未使用的迁移路径', invalid_installation: '请检查初始化声明及参数',
  destructive_change: '暂不支持有损变更', offline_conversion_required: '请先离线转换副本' }))
function notice(value: string) {
  const [key, ...rest] = value.split(': ')
  return [notices.get(key) ?? key, ...rest].join(' · ')
}
function Difference({ value }: { value: unknown }) {
  if (!value || typeof value !== 'object' || !('path' in value || 'id' in value)) return <pre>{JSON.stringify(value, null, 2)}</pre>
  const item = value as Record<string, unknown>
  const op = String(item.op ?? '')
  const handling = String(item.handling ?? '')
  const title = <>{String(item.path ?? item.id)} {item.version != null && `v${item.version}`} {actions.get(op) ?? op} {actions.get(handling) ?? handling}</>
  if (!('before' in item || 'after' in item)) return 'op' in item ? <p>{title}</p> : <pre>{JSON.stringify(item, null, 2)}</pre>
  return <details><summary>{title}</summary>
    <div className="fields">{(['before', 'after'] as const).map(k => <div key={k}>
      <small>{k === 'before' ? '变更前' : '变更后'}</small><pre>{JSON.stringify(item[k] ?? '无', null, 2)}</pre>
    </div>)}</div>
  </details>
}

function InstallationCounts({ steps }: { steps: unknown }) {
  if (!steps || typeof steps !== 'object') return null
  return <>{Object.entries(steps).map(([name, counts]) => <div key={name}>
    <strong>{name}</strong>
    <p>匹配 {String(counts?.matched ?? '—')} · 新增 {String(counts?.attached ?? '—')} · 已具备 {String(counts?.already_present ?? '—')} · 未匹配 {String(counts?.not_matched ?? '—')}</p>
  </div>)}</>
}

export interface Review { draft: Draft; resolution: Resolution; preview?: Preview }
export function Report({ review, id, submit }: { review: Review; id: string; submit: (approved: Approved) => void }) {
  const { login } = useSession()
  const { draft, resolution, preview } = review
  const report = preview ?? resolution
  const [checked, setChecked] = useState(false)
  const [expired, setExpired] = useState(false)
  useEffect(() => {
    if (!report.expires_at) return
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, report.expires_at * 1000 - Date.now()))
    return () => clearTimeout(timer)
  }, [report.expires_at])
  const body = preview && confirmation(draft, resolution, preview)
  const effects = preview?.effects
  const blockers = [...new Set([...resolution.blockers, ...report.blockers])]
  const warnings = [...new Set([...resolution.warnings, ...report.warnings])]
  const subscriptions = warnings.filter(w => w.startsWith('reaction_subscription: '))
  const differences = Object.entries(report.diff).filter(([key, value]) =>
    ['behavior', 'permissions', 'indexes', 'data'].includes(key) || !value || typeof value !== 'object' || Object.keys(value).length)
  const status = report.status === 'no_change' ? '没有变化，无需提交' : body ? '预演完成 · 尚未写入' : '未通过预演，无法提交'
  return <section className="panel stack bp-report" aria-label="蓝图预演结果">
    <h2 className="row" role="status"><ShieldCheck size={20}/>{status}</h2>
    {blockers.length > 0 && <div role="alert" className="error"><strong>阻断原因</strong>{blockers.map(b => <p key={b}>{notice(b)}</p>)}</div>}
    {warnings.length > 0 && <div className="bp-warning">
      {warnings.filter(w => !subscriptions.includes(w)).map(w => <p key={w}>{notice(w)}</p>)}
      {subscriptions.length > 0 && <details><summary>新增或变更事件订阅 · {subscriptions.length}</summary>
        {subscriptions.map(w => <p key={w}>{w.slice('reaction_subscription: '.length)}</p>)}
      </details>}
    </div>}
    <div className="row">蓝图锁 <Digest value={draft.source_lock_id}/>{report.target_lock_id && <>→ <Digest value={report.target_lock_id}/></>}</div>
    <div>{Object.entries(report.packages ?? {}).map(([kind, ids]) => ids.length > 0 &&
      <p key={kind}><strong>{actions.get(kind) ?? kind}　</strong>{ids.join('、')}</p>)}</div>
    {effects && <div className="stack">
      <h3>世界数据与初始化</h3>
      <div className="bp-stats">
        <span>扫描节点<strong>{effects.scan_required ? effects.nodes_scanned : '无需扫描'}</strong></span>
        <span>扫描边<strong>{effects.scan_required ? effects.edges_scanned : '无需扫描'}</strong></span>
        <span>修改实例<strong>{effects.instances_changed}</strong></span>
        <span>移除实例<strong>{effects.instances_removed}</strong></span>
      </div>
      <InstallationCounts steps={effects.installation_steps}/>
      <p>重建索引　{effects.indexes_rebuilt.join('、') || '无'}</p>
      {!report.diff.estimates && <small>服务端未提供耗时与空间估计，提交时将重新检查配额。</small>}
      <details><summary>完整执行统计</summary><pre>{JSON.stringify(effects, null, 2)}</pre></details>
    </div>}
    <div>{differences.map(([key, value]) => <details key={key} className="bp-diff">
      <summary>{groups.get(key) ?? key} {Array.isArray(value) && `· ${value.length}`}</summary>
      {Array.isArray(value) ? value.length ? value.map((v, i) => <Difference key={i} value={v}/>) : <small>无变化</small> :
        <Difference value={value}/>}
    </details>)}</div>
    <details><summary>原稿与核验摘要</summary><pre>{JSON.stringify(draft, null, 2)}</pre>
      {preview && <><p>计划　{preview.plan_digest}</p><p>结果　{preview.result_digest}</p><p>报告　{preview.report_digest}</p></>}
    </details>
    {body && <div className="bp-confirm stack">
      <strong>{login} / {id} / {draft.branch} · 基于修订 {draft.expected_rev}</strong>
      <div className="row">{draft.changes.map(c => c.op === 'undo_blueprint' ?
        <span className="chip" key={c.op}>撤销蓝图变更 · 恢复到修订 {String(report.diff.undo_target ?? '由服务端确定')}</span> :
        <span className="chip" key={c.id}>{labels.get(c.op)} {c.id} v{c.version} · <Digest value={c.candidate_digest}/></span>)}</div>
      <p>确认后，蓝图和世界数据将在本分支一起提交。可按提交顺序撤销，已经投递到外部的消息无法撤回。</p>
      {expired ? <p className="error" role="alert">本次预演已过期，请重新预演。</p> : <div className="between">
        <label className="row"><input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)}/>我已核对变更和影响</label>
        <button className="primary" disabled={!checked} onClick={() => checked && preview &&
          submit({ body, target: preview.target_lock_id, digest: preview.report_digest })}>
          {draft.changes[0].op === 'undo_blueprint' ? '确认撤销蓝图变更' : '确认应用蓝图变更'}</button>
      </div>}
    </div>}
  </section>
}
