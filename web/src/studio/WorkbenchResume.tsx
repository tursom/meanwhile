import { useState } from 'react'
import type { components } from '../gen/api'
import { isObject, isValue, parseJSON } from './workbenchValues'

type S = components['schemas']
export type Pending = S['Suspended'] | S['NeedsOverlay'] | S['NeedsSearch']
type Payload = S['Resume']['payload']

function requests(result: Pending) {
  if (result.status === 'suspended') return {
    barriers: result.barriers, overlays: result.overlay_requests, searches: result.search_requests,
  }
  return {
    barriers: [], overlays: result.status === 'needs_overlay' ? result.requests : [],
    searches: result.status === 'needs_search' ? result.requests : [],
  }
}

type Tasks = ReturnType<typeof requests>

function template({ barriers, overlays, searches }: Tasks): Payload {
  if (barriers.length) return {
    kind: 'barrier_replies', replies: Object.fromEntries(barriers.map(b => [b.task_id, { t: 'bool', v: true }])),
  }
  if (overlays.length) return {
    kind: 'overlays', chunks: overlays.map(({ evidence_ref }) => ({ kind: 'unavailable', evidence_ref, reason: '' })),
  }
  return {
    kind: 'search', chunks: searches.map(({ search_index }) => ({ kind: 'unavailable', search_index, reason: '' })),
  }
}

function unavailable(chunk: Record<string, unknown>) {
  return chunk.kind === 'unavailable' && typeof chunk.reason === 'string' && !!chunk.reason.trim()
}

function validReply(input: unknown, tasks: Tasks): input is Payload {
  if (!isObject(input)) return false
  const { barriers, overlays, searches } = tasks
  const { kind, replies, chunks } = input
  if ([barriers, overlays, searches].filter(group => group.length).length !== 1 || Object.keys(input).length !== 2) return false
  if (barriers.length) {
    return kind === 'barrier_replies' && isObject(replies) && Object.keys(replies).length === barriers.length &&
      barriers.every(({ task_id }) => {
        const reply = replies[task_id]
        return isValue(reply) && reply.t !== 'null'
      })
  }
  if (!Array.isArray(chunks)) return false
  if (overlays.length) {
    return kind === 'overlays' && chunks.length === overlays.length && overlays.every((request, i) => {
      const chunk: unknown = chunks[i]
      if (!isObject(chunk) || chunk.evidence_ref !== request.evidence_ref) return false
      return unavailable(chunk) || (chunk.kind === 'loaded' && isObject(chunk.batch) &&
        chunk.batch.authority_scope === request.authority_scope && typeof chunk.batch.overlay_id === 'number' &&
        Number.isInteger(chunk.batch.overlay_id) && chunk.batch.overlay_id >= 0 && chunk.batch.overlay_id <= 0xffffffff)
    })
  }
  return kind === 'search' && searches.length > 0 && chunks.length === searches.length && searches.every((request, i) => {
    const chunk: unknown = chunks[i]
    if (!isObject(chunk) || chunk.search_index !== request.search_index) return false
    return unavailable(chunk) || (chunk.kind === 'loaded' && typeof chunk.indexed_rev === 'number' &&
      Number.isSafeInteger(chunk.indexed_rev) && chunk.indexed_rev >= 0 && chunk.indexed_rev <= request.snapshot_rev &&
      Array.isArray(chunk.hits) && chunk.hits.every(hit => isObject(hit) && Number.isSafeInteger(hit.score_micros) &&
        isValue({ t: 'ref', v: hit.entity }) && isObject(hit.entity) && typeof hit.entity.scope === 'string' &&
        request.authorized_scopes.includes(hit.entity.scope)))
  })
}

export interface ReplyDraft {
  json: string
  advanced: boolean
  checked: string[]
  authorized: boolean
  error: string
}

export function newReply(pending: Pending): ReplyDraft {
  const tasks = requests(pending)
  return { json: JSON.stringify(template(tasks), null, 2), advanced: !tasks.barriers.length,
    checked: [], authorized: false, error: '' }
}

export interface WorkbenchResumeProps {
  pending: Pending
  onResume: (body: S['Resume']) => void
  onDiscard: () => void
  draft?: ReplyDraft
  onEdit?: (next: ReplyDraft) => void
}

export function WorkbenchResume(props: WorkbenchResumeProps) {
  return <ReplyForm key={props.pending.continuation} {...props}/>
}

function ReplyForm({ pending, onResume, onDiscard, draft, onEdit }: WorkbenchResumeProps) {
  const tasks = requests(pending)
  const { barriers, overlays, searches } = tasks
  const [local, setLocal] = useState(() => draft ?? newReply(pending))
  const current = draft ?? local
  const { json, advanced, error, checked, authorized } = current
  function change(patch: Partial<ReplyDraft>) {
    const update = onEdit ?? setLocal
    update({ ...current, error: '', ...patch })
  }
  const ready = barriers.length ? barriers.every(b => checked.includes(b.task_id)) : authorized
  return <form className="workbench stack wb-review" onSubmit={e => {
    e.preventDefault()
    if (!ready) return
    try {
      const payload = advanced ? parseJSON(json) : template(tasks)
      if (!validReply(payload, tasks)) throw new Error('请逐项核对回复类型与请求标识。标记为不可用时须填写原因。')
      onResume({ continuation: pending.continuation, payload })
    } catch (err) { change({ error: String(err) }) }
  }}>
    <strong role="status">已挂起 · 等待{barriers.length ? '屏障回复' : overlays.length ? '覆盖层数据' : '检索结果'}</strong>
    {barriers.map(b => <div key={b.task_id}>
      <strong>{b.reason}</strong> · {b.target_scope} <small className="muted">{b.task_id}</small>
      <pre>{JSON.stringify(b.input_slice, null, 2)}</pre>
      <label className="wb-check"><input type="checkbox" checked={checked.includes(b.task_id)}
        onChange={e => change({ checked: e.target.checked ? [...checked, b.task_id] : checked.filter(id => id !== b.task_id) })}/>
        确认完成屏障任务</label>
    </div>)}
    {barriers.length > 0 && <div className="row">
      <small className="muted">默认回复布尔值 true</small>
      <button type="button" onClick={() => change({ advanced: !advanced, checked: [] })}>
        {advanced ? '使用默认回复' : '自定义回复'}</button>
    </div>}
    {(overlays.length > 0 || searches.length > 0) && <div>
      <pre>{JSON.stringify([...overlays, ...searches], null, 2)}</pre>
      <small className="muted">按请求顺序填写 chunks。可用时设为 loaded 并提供{overlays.length ? ' batch' : ' hits 和 indexed_rev'}，
        不可用时在 reason 中说明原因，结果可能不完整。</small>
    </div>}
    {advanced && <label>续算回复 JSON<textarea value={json} rows={10} spellCheck={false}
      onChange={e => change({ json: e.target.value, checked: [], authorized: false })}/></label>}
    {!barriers.length && <label className="wb-check"><input type="checkbox" checked={authorized}
      onChange={e => change({ authorized: e.target.checked })}/>我已核对请求、授权范围与回复内容</label>}
    {error && <div role="alert" className="error">{error}</div>}
    <div className="row">
      <button className="primary" disabled={!ready}>提交回复并续算</button>
      <button type="button" onClick={() => {
        if (window.confirm('放弃后将丢失当前续算入口，确定继续吗？')) onDiscard()
      }}>放弃续算</button>
    </div>
  </form>
}
