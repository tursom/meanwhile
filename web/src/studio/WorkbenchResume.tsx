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
        chunk.batch.authority_scope === request.authority_scope && Number.isSafeInteger(chunk.batch.overlay_id))
    })
  }
  return kind === 'search' && searches.length > 0 && chunks.length === searches.length && searches.every((request, i) => {
    const chunk: unknown = chunks[i]
    if (!isObject(chunk) || chunk.search_index !== request.search_index) return false
    return unavailable(chunk) || (chunk.kind === 'loaded' && Array.isArray(chunk.hits) && Number.isSafeInteger(chunk.indexed_rev))
  })
}

export function WorkbenchResume({ pending, onResume, onDiscard }: {
  pending: Pending; onResume: (body: S['Resume']) => void; onDiscard: () => void
}) {
  const tasks = requests(pending)
  const { barriers, overlays, searches } = tasks
  const [json, setJSON] = useState(() => JSON.stringify(template(tasks), null, 2))
  const [advanced, setAdvanced] = useState(!barriers.length)
  const [error, setError] = useState('')
  const [checked, setChecked] = useState<string[]>([])
  const ready = barriers.every(b => checked.includes(b.task_id))
  return <form className="stack wb-review" onSubmit={e => {
    e.preventDefault()
    if (!ready) return
    try {
      const payload = advanced ? parseJSON(json) : template(tasks)
      if (!validReply(payload, tasks)) throw new Error('请逐项核对回复类型与请求标识。标记为不可用时须填写原因。')
      setError('')
      onResume({ continuation: pending.continuation, payload })
    } catch (err) { setError(String(err)) }
  }}>
    <strong role="status">已挂起 · 等待{barriers.length ? '屏障回复' : overlays.length ? '覆盖层数据' : '检索结果'}</strong>
    {barriers.map(b => <div key={b.task_id}>
      <strong>{b.reason}</strong> · {b.target_scope} <small className="muted">{b.task_id}</small>
      <pre>{JSON.stringify(b.input_slice, null, 2)}</pre>
      <label className="wb-check"><input type="checkbox" checked={checked.includes(b.task_id)}
        onChange={e => setChecked(e.target.checked ? [...checked, b.task_id] : checked.filter(id => id !== b.task_id))}/>
        确认完成屏障任务</label>
    </div>)}
    {barriers.length > 0 && <div className="row">
      <small className="muted">默认回复布尔值 true</small>
      <button type="button" onClick={() => { setAdvanced(!advanced); setError(''); setChecked([]) }}>
        {advanced ? '使用默认回复' : '自定义回复'}</button>
    </div>}
    {(overlays.length > 0 || searches.length > 0) && <div>
      <pre>{JSON.stringify([...overlays, ...searches], null, 2)}</pre>
      <small className="muted">按请求顺序填写 chunks。可用时设为 loaded 并提供{overlays.length ? ' batch' : ' hits 和 indexed_rev'}，
        不可用时在 reason 中说明原因，结果可能不完整。</small>
    </div>}
    {advanced && <label>续算回复 JSON<textarea value={json} rows={10} spellCheck={false}
      onChange={e => { setJSON(e.target.value); setChecked([]); setError('') }}/></label>}
    {error && <div role="alert" className="error">{error}</div>}
    <div className="row">
      <button className="primary" disabled={!ready}>提交回复并续算</button>
      <button type="button" onClick={() => {
        if (window.confirm('放弃后将丢失当前续算入口，确定继续吗？')) onDiscard()
      }}>放弃续算</button>
    </div>
  </form>
}
