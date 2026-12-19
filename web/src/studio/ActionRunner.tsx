import { useEffect, useLayoutEffect, useMemo, useReducer, type ReactNode } from 'react'
import { QueryCache } from '../cache'
import type { components } from '../gen/api'
import { StudioError, type StudioClient } from './client'
import type { StudioConfig } from './schema'
import { ReadQueries, type ReadResource, type ReadTask } from './studioData'
import { Workbench, Receipts, ResumePanel } from './Workbench'
import { newForm, readForm, type FormValues } from './WorkbenchFields'
import { newReply, type ReplyDraft } from './WorkbenchResume'
import { readPreview, type Args, type Params, type Review } from './workbenchValues'

type S = components['schemas']
export interface RunnerOptions {
  client: StudioClient
  schema: S['CompiledSummary']
  revision: number
  branch: string
  scope: string
  lock: string
  config: StudioConfig
  reveal: (id: string) => void
  committed: () => void
}

interface Operation {
  name: string
  params: Params
  group: '行动' | '创世' | '查询' | '视图'
  permission?: S['ActionInfo']['required_perm']
  disabled?: string
}

function operations({ schema, scope, client }: RunnerOptions) {
  const result: Operation[] = []
  for (const [name, { params, required_perm: permission }] of Object.entries(schema.ops.actions)) {
    let disabled: string | undefined
    switch (permission) {
      case 'read': case 'write': break
      case 'author': if (!client.capabilities.author) disabled = '当前宿主不支持创世预演与确认'; break
      case 'approve': disabled = '工作台尚未开放协作审批'; break
      case 'system_sync': disabled = '仅限受信适配器执行'; break
      default: disabled = '工作台不支持此权限的执行入口'
    }
    if (!scope) disabled ??= '请先选择作用域'
    result.push({ name, params, permission, group: permission === 'author' ? '创世' : '行动', disabled })
  }
  for (const [name, params] of Object.entries(schema.ops.queries)) result.push({ name, params, group: '查询' })
  for (const [name, params] of Object.entries(schema.views)) result.push({ name, params, group: '视图' })
  return result
}

interface Draft {
  name: string
  form: FormValues
  source?: string
  // Pristine raw forms follow the head. As soon as there is user input the
  // revision is pinned, even before the first preview or attempted submit.
  revision?: number
  request?: S['Apply']
  previewing?: boolean
  review?: Review
  checked?: boolean
  error?: string
}

interface Transaction {
  request: S['Apply']
  author?: S['AuthorApply']
  source?: string
  phase: 'sending' | 'suspended' | 'unknown' | 'stopped'
  task?: S['Suspended']
  error?: string
}

export interface Receipt {
  name: string
  request: S['Apply'] | S['Query']
  result: S['Committed'] | S['Done']
}

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error)
}

function requestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
}

/** One controller per bound client and target. Synchronous transitions also
 * guard against two invocations before React has repainted a disabled button. */
export class ActionSession {
  opts: RunnerOptions
  draft?: Draft
  write?: Transaction
  receipts: Receipt[] = []
  error = ''
  private cache = new QueryCache()
  reads: ReadQueries
  private watching = new Map<ReadResource, () => void>()
  replies = new WeakMap<object, ReplyDraft>()
  private committedRevision = 0
  private expired = false
  private changed?: () => void

  constructor(opts: RunnerOptions) {
    this.opts = opts
    this.reads = new ReadQueries(opts.client, this.cache)
    const first = operations(opts)[0]
    if (first) this.draft = { name: first.name, form: newForm(first.params) }
  }

  attach(changed: () => void) {
    this.changed = changed
    const unsubscribe = this.reads.subscribe(changed)
    return () => {
      this.changed = undefined
      unsubscribe()
      this.reads.dispose()
      this.cache.clear()
      this.watching.clear()
    }
  }

  update(opts: RunnerOptions) {
    const previous = this.opts
    this.opts = opts
    if (previous.revision === opts.revision && previous.config === opts.config) return
    const draft = this.draft
    if (draft && (draft.review || draft.previewing)) {
      this.draft = { ...draft, review: undefined, checked: false, previewing: false }
    }
    if (previous.revision !== opts.revision && this.write?.phase === 'suspended') this.stop('分支版本已变更，挂起写入已失效。')
    this.changed?.()
  }

  get options() {
    const options = operations(this.opts)
    if (this.expired) for (const option of options) option.disabled = '凭据已失效，请重新登录。'
    return options
  }
  get operation() { return this.options.find(item => item.name === this.draft?.name) }
  get loading() { return [...this.watching.keys()].some(read => read.entry.snapshot().loading) }
  get refreshing() { return this.committedRevision > this.opts.revision }
  get canRetry() {
    const txn = this.write
    return (txn?.phase === 'unknown' || txn?.phase === 'stopped') && !this.expired && txn.request.expected_rev === this.opts.revision &&
      (!txn.author || this.opts.client.capabilities.author)
  }

  openAction = (op: string, defaults: Record<string, unknown>, source?: string) => {
    const operation = this.options.find(item => item.name === op && (item.group === '行动' || item.group === '创世'))
    if (!this.changed) return
    if (!operation) {
      this.error = `配置与当前蓝图不兼容：${op} 不是可用动作。`
      this.changed()
    } else if (!this.select(op, defaults, source)) return
    this.opts.reveal('builtin.action_runner')
  }

  select(name: string, defaults?: Record<string, unknown>, source?: string) {
    const operation = this.options.find(item => item.name === name)
    if (!operation || !this.changed) return false
    if (this.draft?.revision !== undefined && !window.confirm('覆盖当前未提交的草稿及预演结果？')) return false
    this.draft = { name, source, form: newForm(operation.params, defaults), revision: defaults ? this.opts.revision : undefined }
    this.error = ''
    this.changed()
    return true
  }

  edit(form: FormValues, rebase = false) {
    const draft = this.draft
    if (!draft) return
    this.draft = { name: draft.name, source: draft.source, form,
      revision: rebase ? this.opts.revision : draft.revision ?? this.opts.revision }
    this.error = ''
    this.changed?.()
  }

  check(checked: boolean) {
    if (this.draft?.review?.approval) this.draft.checked = checked
    this.changed?.()
  }

  async execute(confirm = false) {
    const draft = this.draft, op = this.operation
    const { branch, lock, revision, scope, client, schema } = this.opts
    if (!this.changed || !draft || !op || op.disabled || draft.previewing || this.refreshing) return
    this.error = ''
    let args: Args
    try { args = readForm(op.params, draft.form, scope, schema.enums ?? {}) }
    catch (error) { draft.error = message(error); this.changed(); return }
    if (op.group === '查询' || op.group === '视图') {
      if (confirm) return
      draft.revision = undefined
      this.query(op.name, op.group === '查询' ? 'query' : 'view', args)
      return
    }
    if (this.write || (draft.revision !== undefined && draft.revision !== revision)) return
    draft.revision = revision
    draft.error = undefined
    const request = draft.request ??= {
      branch, expected_lock_id: lock, expected_rev: revision,
      batch: { request_id: requestId(), commands: [{ action: op.name, scope, args }] },
    }
    if (confirm) {
      const review = draft.review
      if (op.permission !== 'author' || !draft.checked || !review?.approval || review.request !== request) return
      return this.send({ request, source: draft.source, phase: 'sending', author: { ...request, approval: review.approval, confirm: true } })
    }
    if (op.permission !== 'author') return this.send({ request, source: draft.source, phase: 'sending' })
    draft.previewing = true
    draft.review = undefined
    draft.checked = false
    this.changed()
    try {
      const result = await client.authorPreview(request)
      if (this.draft === draft) draft.review = readPreview(request, result)
    } catch (error) {
      if (error instanceof StudioError && error.detail.code === 'AUTH_EPOCH_EXPIRED') this.expired = true
      if (this.draft === draft) draft.error = message(error)
    } finally {
      draft.previewing = false
      if (this.draft === draft) this.changed?.()
    }
  }

  private record(receipt: Receipt) {
    this.receipts = [receipt, ...this.receipts]
    this.changed?.()
    if (receipt.result.status === 'committed' || receipt.result.revision === this.opts.revision) {
      this.opts.reveal('builtin.receipts')
    }
  }

  // Keep an observer until completion, not just until the editor unmounts.
  private query(query: string, mode: 'query' | 'view', params: Args) {
    const { branch, revision: at, scope, lock } = this.opts
    const body = { branch, at, query, params, expected_lock_id: lock }
    const read = this.reads.resource({ body, mode, scope, lock })
    if (this.watching.has(read)) {
      if (this.reads.snapshot().some(t => t.read === read)) this.opts.reveal('builtin.resume')
      return
    }
    const receive = () => {
      const { loading, data, error } = read.entry.snapshot()
      if (!this.changed || loading) return
      if (data && data.status !== 'done') {
        this.opts.reveal('builtin.resume')
        return
      }
      this.watching.get(read)?.()
      this.watching.delete(read)
      if (data) this.record({ name: query, request: body, result: data })
      else {
        this.error = `${query} · 版本 ${at}：${error ?? '无查询回执'}`
        this.changed()
      }
    }
    this.watching.set(read, read.entry.subscribe(receive))
    if (read.entry.snapshot().error) read.retry()
    receive()
    this.changed?.()
  }

  async resumeRead(task: ReadTask, body: S['Resume']) {
    const watched = this.watching.has(task.read)
    const result = await this.reads.resume(task, body)
    // A raw query already has a receipt observer. A dashboard query may no
    // longer have a mounted consumer when its continuation completes.
    if (!watched && result && this.changed) {
      const request = task.read.request.body
      this.record({ name: request.query, request, result })
    }
  }

  editReply(task: object, reply: ReplyDraft) {
    this.replies.set(task, reply)
    this.changed?.()
  }

  private stop(error: string, phase: 'stopped' | 'unknown' = 'stopped') {
    if (!this.write) return
    this.write = { ...this.write, phase, task: undefined, error }
    this.changed?.()
    this.opts.reveal('builtin.resume')
  }

  discard() {
    if (!this.write || this.write.phase === 'sending') return
    this.write = undefined
    this.changed?.()
  }

  clearReceipts() {
    if (!this.receipts.length) return
    this.receipts = []
    this.changed?.()
  }

  resume(body: S['Resume']) {
    const txn = this.write
    if (txn?.phase !== 'suspended' || txn.task?.continuation !== body.continuation) return
    return this.send(txn, body)
  }

  retry() {
    if (this.write && this.canRetry) return this.send(this.write)
  }

  private async send(txn: Transaction, resume?: S['Resume']) {
    const { client, revision } = this.opts
    const { request, author } = txn
    if (!this.changed || this.expired || request.expected_rev !== revision) return
    this.write = { ...txn, phase: 'sending', error: undefined }
    const draft = this.draft
    if (draft?.request === request) {
      // The transaction now owns the exact request. Browsing queries or
      // replacing the form cannot mutate it, even after a network failure.
      this.draft = { name: draft.name, form: newForm(this.operation!.params) }
    }
    const submitted = this.draft
    const rejected = (reason: string) => {
      this.write = undefined
      if (this.draft === submitted && draft?.request === request) {
        this.draft = { ...draft, checked: false, review: undefined, error: reason }
      } else this.error = `${request.batch.commands[0].action}：${reason}`
      this.changed?.()
      this.opts.reveal('builtin.action_runner')
    }
    this.changed()
    let result: Awaited<ReturnType<StudioClient['resume']>>
    try {
      result = await (resume ? client.resume(resume) : author ? client.authorApply(author) : client.apply(request))
    } catch (error) {
      if (!this.changed) return
      const detail = error instanceof StudioError ? error.detail : undefined
      const reason = message(error)
      if (detail?.code === 'AUTH_EPOCH_EXPIRED') this.expired = true
      if (resume && !this.expired && detail?.written === false && detail.context?.retryable === true && request.expected_rev === this.opts.revision) {
        this.write = { ...txn, error: `${reason} · 可更正原回复后续算。` }
        this.changed()
        this.opts.reveal('builtin.resume')
      } else if (resume && detail?.context?.retryable === false) {
        this.stop(`${reason} · 原句柄已停用，请核对结果。`)
      } else if (detail?.written !== false || txn.phase !== 'sending' && !resume) {
        this.stop(reason, 'unknown')
      } else if (resume) {
        this.stop(`${reason} · 未确认可重用此句柄。`)
      } else rejected(reason)
      return
    }
    if (!this.changed) return
    if (result?.status === 'committed' && Number.isSafeInteger(result.revision) &&
        result.revision >= request.expected_rev && Array.isArray(result.deliveries)) {
      this.write = undefined
      this.committedRevision = result.revision
      this.record({ name: request.batch.commands[0].action, request, result })
      this.opts.committed()
    } else if (result?.status === 'suspended' && author) {
      rejected('创世应用遇到屏障，不可续算，请核对分支后重新预演。')
    } else if (result?.status !== 'suspended' || !result.continuation) {
      this.stop('没有收到有效写入回执。', 'unknown')
    } else if (request.expected_rev !== this.opts.revision) {
      this.stop('分支版本已变更，挂起写入已失效。')
    } else {
      this.write = { ...txn, phase: 'suspended', task: result, error: undefined }
      this.editReply(result, newReply(result))
      this.opts.reveal('builtin.resume')
    }
  }
}

export function useActionRunner(opts: RunnerOptions): {
  editor: ReactNode; receipts: ReactNode; resume: ReactNode; pending: boolean; blocked: boolean; warn: boolean; reads: ReadQueries
  receiptCount: number; taskCount: number; hasDraft: boolean
  openAction: (op: string, defaults: Record<string, unknown>, source?: string) => void
} {
  const [, redraw] = useReducer(n => n + 1, 0)
  const session = useMemo(() => new ActionSession(opts), [opts.client, opts.branch, opts.scope, opts.lock])
  useLayoutEffect(() => session.attach(redraw), [session])
  useLayoutEffect(() => session.update(opts))
  const blocked = !!session.write
  const readTasks = session.reads.snapshot().length
  const writeTask = !!session.write && (session.write.phase !== 'sending' || !!session.write.task)
  const pending = !!readTasks || writeTask
  const taskCount = readTasks + (writeTask ? 1 : 0)
  const hasDraft = session.draft?.revision !== undefined || !!session.draft?.review
  const warn = pending || blocked || session.draft?.revision !== undefined
  useEffect(() => {
    if (!warn) return
    function leave(e: BeforeUnloadEvent) { e.preventDefault(); e.returnValue = true }
    window.addEventListener('beforeunload', leave)
    return () => window.removeEventListener('beforeunload', leave)
  }, [warn])
  return {
    editor: <Workbench session={session} config={opts.config}/>,
    receipts: <Receipts items={session.receipts} revision={opts.revision} onClear={() => session.clearReceipts()}/>,
    resume: <ResumePanel session={session}/>,
    pending, blocked, warn, reads: session.reads, receiptCount: session.receipts.length, taskCount, hasDraft,
    openAction: session.openAction,
  }
}
