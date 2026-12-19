import { memo, useContext, useId } from 'react'
import { createPortal } from 'react-dom'
import { AlertTriangle, CheckCircle2, Eye, Play, Search, ShieldAlert, Trash2 } from 'lucide-react'
import { FooterAction } from './IdeShell'
import type { ActionSession, Receipt } from './ActionRunner'
import { Author } from './Author'
import type { StudioConfig } from './schema'
import { display, own, warning } from './studioData'
import { readForm, WorkbenchFields } from './WorkbenchFields'
import { WorkbenchResume } from './WorkbenchResume'
import { isObject, type Value } from './workbenchValues'
import './workbench.css'

function parameter(value: Value) {
  const ref = value.v
  if (value.t === 'ref' && isObject(ref) && isObject(ref.id)) {
    const origin = ref.origin === 'persistent' ? ref.scope : `临时层 ${ref.overlay}`
    return `${origin} / ${ref.id.kind === 'edge' ? '边' : '节点'} / ${ref.id.id}`
  }
  return value.t === 'list' || value.t === 'map' ? JSON.stringify(value.v) : display(value)
}

export function Workbench({ session, config }: { session: ActionSession; config: StudioConfig }) {
  const footer = useContext(FooterAction)
  const formId = useId()
  const { draft, operation: op, options, write, opts } = session
  const { client, schema, branch, scope, revision } = opts
  const read = op?.group === '查询' || op?.group === '视图'
  const target = read ? revision : draft?.revision ?? revision
  const stale = target !== revision
  const author = op?.permission === 'author'
  let actual, invalid
  if (op && draft) {
    try { actual = readForm(op.params, draft.form, scope, schema.enums ?? {}) }
    catch (error) { invalid = error instanceof Error ? error.message : String(error) }
  }
  const Icon = author ? Eye : read ? Search : Play
  const submit = op && draft && <button className="primary"
    disabled={!!op.disabled || !actual || stale || draft.previewing || (!read && !!write) || session.refreshing}
    form={formId} type="submit" title={op.name}>
    <Icon size={14}/>{author ? '创世预演' : read ? '执行查询' : '执行行动'}
  </button>
  const permTone = read ? 'info' : author ? 'accent' : 'ok'
  return <section className="stack workbench" aria-label="工作台">
    {session.error && <div role="alert" className="error wb-banner">{session.error}</div>}
    {write && <div className="wb-banner wb-banner-warn">
      <AlertTriangle size={14}/>
      <strong role="status">{write.phase === 'sending' ? '正在等待写入回执…' : write.phase === 'suspended'
        ? '写入挂起，仍可执行只读查询。' : '写入结果待核对，已暂停新写入。'}</strong>
      <button type="button" onClick={() => session.opts.reveal('builtin.resume')}>查看写入状态</button>
    </div>}
    {!!session.reads.snapshot().length && <div className="wb-banner wb-banner-info">
      <button type="button" onClick={() => session.opts.reveal('builtin.resume')}>
        待补资料的查询 · {session.reads.snapshot().length}</button>
    </div>}
    {session.loading && <small className="wb-status" role="status">正在查询…</small>}
    {session.refreshing && <small className="wb-status" role="status">已提交，等待同步分支版本…</small>}
    {op && draft ? <fieldset className="stack" disabled={session.refreshing}>
      <label className="wb-op-select"><span>操作</span>
        <select aria-label="操作" value={op.name} onChange={e => session.select(e.target.value)}>
          {['行动', '创世', '查询', '视图'].map(group => {
            const items = options.filter(o => o.group === group)
            return items.length > 0 && <optgroup key={group} label={group}>
              {items.map(({ name, disabled }) => {
                const label = own(config.labels?.ops, name)
                return <option key={name} value={name}>{label && `${label} · `}{name}{disabled && '（不可执行）'}</option>
              })}
            </optgroup>
          })}
        </select>
      </label>
      <form id={formId} className="stack" onSubmit={e => { e.preventDefault(); void session.execute() }}>
        <WorkbenchFields params={op.params} scope={scope} enums={schema.enums ?? {}} labels={config.labels?.params}
          form={draft.form} onChange={form => session.edit(form)}/>
        <div className="wb-target stack" aria-label="实际执行参数">
          <div className="wb-target-head">
            <strong title={op.name}>{op.name}</strong>
            <span className={`wb-tag wb-tag-${permTone}`}>{read ? '只读' : `需要 ${op.permission} 权限`}</span>
          </div>
          <div className="wb-target-meta">
            <span>{client.id} / {branch} · 作用域 {scope || '未选择'} · 修订 {target}</span>
            <span>来源：{draft.source ?? '手动选择'}</span>
          </div>
          {invalid ? <span className="wb-invalid">{invalid}</span> : actual && <>
            {Object.keys(actual).length > 0 && <dl>{Object.entries(actual).map(([key, value]) => <div key={key}><dt>{key}</dt>
              <dd>{parameter(value)}</dd></div>)}</dl>}
            <details><summary>完整参数 JSON</summary><pre>{JSON.stringify(actual, null, 2)}</pre></details>
          </>}
        </div>
        {op.disabled && <span className="error wb-banner">{op.disabled}</span>}
        {draft.error && <div role="alert" className="error wb-banner">{draft.error}</div>}
        {stale && <div className="wb-stale stack">
          <p role="alert" className="error"><ShieldAlert size={14}/>分支版本已变更，原稿不可提交。请核对参数{author && '并重新预演'}。</p>
          <button type="button" disabled={!!write} onClick={() => session.edit(draft.form, true)}>以版本 {revision} 重新起草</button>
        </div>}
        <div className="row wb-submit-row">
          {footer && !draft.review ? createPortal(submit, footer) : submit}
          {draft.previewing && <span className="wb-status" role="status">正在预演…</span>}
        </div>
      </form>
      {author && draft.review && !op.disabled && !stale && !write && <Author review={draft.review}
        checked={!!draft.checked} onCheck={checked => session.check(checked)} onConfirm={() => void session.execute(true)}/>}
    </fieldset> : <p className="muted">当前蓝图没有可用的行动、查询或视图。</p>}
  </section>
}

export const Receipts = memo(function Receipts({ items, revision, onClear }: {
  items: Receipt[]; revision: number; onClear?: () => void
}) {
  return <div className="workbench stack wb-receipts">
    {!items.length ? <p className="muted wb-empty">本次会话暂无回执。</p> : <>
      <div className="between wb-receipts-bar">
        <small>共 {items.length} 条回执</small>
        {onClear && <button type="button" className="wb-mini-btn" onClick={onClear}><Trash2 size={12}/>清空</button>}
      </div>
      {items.map(({ name, request, result }, index) => {
        const alert = result.status === 'done' && warning(result)
        const committed = result.status === 'committed'
        const historical = !committed && result.revision !== revision
        return <section key={items.length - index} className="wb-result stack" data-status={result.status} role="status">
          <div className="row wb-result-head">
            <CheckCircle2 size={14} className={committed ? 'wb-icon-ok' : 'wb-icon-info'}/>
            <strong>{committed ? '已提交' : '查询完成'} · 版本 {result.revision}</strong>
            <small className="muted wb-mono">{request.branch} · {name}</small>
            {historical && <span className="wb-tag wb-tag-accent">历史查询结果</span>}
            {committed && result.replayed && <span className="wb-tag wb-tag-info">重放回执</span>}
          </div>
          {alert && <strong className="error" role="alert">{alert}</strong>}
          {committed ? <>
            {result.replayed && <small className="muted">服务端返回了此前的提交回执。</small>}
            {result.deliveries.length > 0 && <pre>{JSON.stringify(result.deliveries, null, 2)}</pre>}
          </> : <pre>{JSON.stringify(result.data, null, 2)}</pre>}
          <div className="wb-details-row">
            <details><summary>完整回执</summary><pre>{JSON.stringify(result, null, 2)}</pre></details>
            <details><summary>原始请求</summary><pre>{JSON.stringify(request, null, 2)}</pre></details>
          </div>
        </section>
      })}
    </>}
  </div>
})

export function ResumePanel({ session }: { session: ActionSession }) {
  const { write, reads, opts: { client, revision } } = session
  const tasks = reads.snapshot()
  return <div className="workbench stack">
    {!write && !tasks.length && <p className="muted wb-empty">没有待处理的任务。</p>}
    {write && <section className="stack wb-task-card">
      <div className="wb-task-head">
        <strong>{client.id} / {write.request.branch} · 版本 {write.request.expected_rev} · {write.request.batch.commands[0].action}</strong>
        {write.source && <small>来源：{write.source}</small>}
      </div>
      {write.phase === 'sending' && <span className="wb-status" role="status">正在等待写入回执…</span>}
      {write.error && <p role="alert" className="error">{write.error}</p>}
      {write.task ? <>
        <details><summary>挂起写入原稿</summary><pre>{JSON.stringify(write.request, null, 2)}</pre></details>
        <fieldset disabled={write.phase !== 'suspended' || write.request.expected_rev !== revision}>
          <WorkbenchResume pending={write.task} draft={session.replies.get(write.task)}
            onEdit={reply => session.editReply(write.task!, reply)} onResume={body => void session.resume(body)}
            onDiscard={() => session.discard()}/>
        </fieldset>
      </> : (write.phase === 'unknown' || write.phase === 'stopped') && <>
        <strong>{write.phase === 'unknown' ? '写入结果未知' : '写入已停止'} · 请先核对原分支修订和回执</strong>
        <pre>{JSON.stringify(write.request, null, 2)}</pre>
        <div className="row">
          {session.canRetry &&
            <button type="button" onClick={() => {
              if (window.confirm('已核对原分支修订和回执，确定使用原稿与原请求 ID 重试？')) void session.retry()
            }}>{write.phase === 'stopped' ? '从原批次重新发起' : '以原请求 ID 重试'}</button>}
          <button type="button" onClick={() => {
            if (window.confirm('已核对写入结果，确定清除本次待处理状态？这不会撤销服务端写入。')) session.discard()
          }}>已核对，结束处理</button>
        </div>
      </>}
    </section>}
    {tasks.map(task => {
      const { read, pending, busy, stopped, error } = task
      const { body, scope } = read.request
      return <section key={read.id} className="stack wb-task-card">
        <strong>只读 · {body.query} · {body.branch} / {scope} · 版本 {body.at}{body.at !== revision && '（历史查询）'}</strong>
        <details><summary>查询参数</summary><pre>{JSON.stringify(body.params, null, 2)}</pre></details>
        {error && <p className="error" role="alert">{error} · {stopped ? '句柄已停用，请放弃并重新查询。' : '请更正回复后续算。'}</p>}
        {busy && <span className="wb-status" role="status">正在续算查询…</span>}
        <fieldset disabled={busy || stopped}>
          <WorkbenchResume pending={pending} draft={session.replies.get(pending)} onEdit={reply => session.editReply(pending, reply)}
            onResume={body => void session.resumeRead(task, body)} onDiscard={() => reads.discard(task)}/>
        </fieldset>
        {stopped && <button type="button" onClick={() => reads.discard(task)}>移除失效查询</button>}
      </section>
    })}
  </div>
}
