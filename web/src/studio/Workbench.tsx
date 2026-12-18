import { useEffect, useState } from 'react'
import type { components } from '../gen/api'
import { routes } from '../gen/client'
import { unwrap, useSession } from '../session'
import { Author } from './Author'
import { useWorkbenchFields } from './WorkbenchFields'
import { WorkbenchResume, type Pending } from './WorkbenchResume'
import { isObject, isValue, readPreview, type Params, type Review, type Value } from './workbenchValues'
import './workbench.css'

type S = components['schemas']
type Props = {
  id: string
  branch: string
  revision: number
  scopes: string[]
  schema: S['CompiledSummary']
  onCommit: () => void
}
type Operation = {
  name: string
  group: '行动' | '创世' | '查询' | '视图'
  params: Params
  permission?: S['ActionInfo']['required_perm']
}
type Outcome = S['Committed'] | S['Done'] | Pending

const captions = new Map(Object.entries({
  'std.time_stepped.Initialize': '初始化时钟', 'std.time_stepped.Schedule': '安排定时事项',
  'std.time_stepped.Advance': '推进时钟', 'std.time_stepped.Cancel': '取消定时事项',
  'std.time_stepped.Clock': '查看时钟', 'std.time_stepped.NextDue': '查看下一项',
}))

function operations(schema: Props['schema']) {
  const options: Operation[] = []
  for (const [name, { params, required_perm }] of Object.entries(schema.ops.actions)) {
    options.push({ name, params, permission: required_perm, group: required_perm === 'author' ? '创世' : '行动' })
  }
  for (const [name, params] of Object.entries(schema.ops.queries)) options.push({ name, params, group: '查询' })
  for (const [name, params] of Object.entries(schema.views)) options.push({ name, params, group: '视图' })
  return options
}

function clockTime(data: Value) {
  if (data.t !== 'list' || !Array.isArray(data.v)) return
  const row: unknown = data.v[0]
  if (!isValue(row) || row.t !== 'map' || !isObject(row.v)) return
  const now = row.v.now
  if (isValue(now) && now.t === 'int' && typeof now.v === 'number') return now.v
}

function Receipt({ name, result }: { name: string; result: S['Committed'] | S['Done'] }) {
  const now = name === 'std.time_stepped.Clock' && result.status === 'done' ? clockTime(result.data) : undefined
  return <section className="wb-result stack" role="status">
    <div className="row">
      <strong>{result.status === 'done' ? '查询完成' : '已提交'} · 版本 {result.revision}</strong>
      <small className="muted">{name}</small>
    </div>
    {result.status === 'committed' ? <>
      {result.replayed && <span>服务端返回了此前的提交回执。</span>}
      {result.deliveries.length > 0 && <pre>{JSON.stringify(result.deliveries, null, 2)}</pre>}
    </> : <>
      {(!result.complete || result.degraded) && <span className="error">结果不完整 · {result.degraded}</span>}
      {now !== undefined ? <strong className="wb-clock">当前时间 {now}</strong> :
        <pre>{JSON.stringify(result.data, null, 2)}</pre>}
    </>}
    <details><summary>完整回执</summary><pre>{JSON.stringify(result, null, 2)}</pre></details>
  </section>
}

function requestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
}

function Editor({ operation, enums, scope, id, branch, revision, run, clear }: {
  enums: S['CompiledSummary']['enums']
  operation: Operation; scope: string; id: string; branch: string; revision: number
  run: (work: () => Promise<Outcome | void>) => void; clear: () => void
}) {
  const { sdk } = useSession()
  const [review, setReview] = useState<Review | 'expired'>()
  const fields = useWorkbenchFields(operation.params, scope, enums ?? {}, () => { setReview(undefined); clear() })
  const { permission, name } = operation
  const params = { path: { id } }
  const allowed = !permission || permission === 'write' || permission === 'read' || permission === 'author'
  const stale = review === 'expired' || (review && review.request.expected_rev !== revision)
  useEffect(() => {
    if (stale) setReview('expired')
  }, [stale])

  async function execute() {
    setReview(undefined)
    const args = fields.read()
    if (!permission) {
      return await unwrap(sdk.POST(routes.WorkspacesIdQuery, {
        params, body: { branch, at: revision, query: name, params: args },
      }))
    }
    if (!allowed || !scope) throw new Error('当前权限或作用域不支持此行动。')
    const body: S['Apply'] = {
      branch, expected_rev: revision,
      batch: { request_id: requestId(), commands: [{ action: name, scope, args }] },
    }
    if (permission === 'author') {
      const result = await unwrap(sdk.POST(routes.WorkspacesIdStoryAuthorPreview, { params, body }))
      setReview(readPreview(body, result))
      return
    }
    return await unwrap(sdk.POST(routes.WorkspacesIdApply, { params, body }))
  }

  return <>
    <form className="stack" onSubmit={e => { e.preventDefault(); run(execute) }}>
      {fields.editor}
      <div className="row">
        <button className="primary" disabled={!allowed || (!!permission && !scope)}>
          {permission === 'author' ? '创世预演' : permission ? '执行行动' : '执行查询'}
        </button>
        <small className="muted">{!allowed ? `需要 ${permission} 权限，工作台不支持此操作` :
          permission === 'author' ? '仅完整预演后可确认写入，遇到屏障将终止预演' : permission ? `将写入 ${branch} · 基于版本 ${revision}` :
            `只读 · 版本 ${revision}`}</small>
      </div>
    </form>
    {stale ? <p role="alert" className="error">分支版本已变更，请重新预演。</p> :
      review && <Author key={review.request.batch.request_id} id={id} review={review}
      onConfirm={body => run(async () => {
        setReview(undefined)
        const receipt = await unwrap(sdk.POST(routes.WorkspacesIdStoryAuthorApply, { params, body }))
        if (receipt?.status !== 'committed') throw new Error('创世操作无法续算，请核对分支版本后重新预演。')
        return receipt
      })}/>}
  </>
}

function WorkspacePanel({ id, branch, revision, schema, scopes, onCommit }: Props) {
  const { sdk } = useSession()
  const options = operations(schema)
  const [selected, select] = useState('')
  const [target, setTarget] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<Outcome>()
  const scope = scopes.includes(target) ? target : scopes[0] ?? ''
  const operation = options.find(o => o.name === selected) ??
    options.find(o => o.name === 'std.time_stepped.Initialize') ?? options[0]

  function clear() { setError(''); setResult(undefined) }
  async function resume(body: S['Resume']) {
    const response = sdk.POST(routes.WorkspacesIdResume, { params: { path: { id } }, body })
    const { error } = await response
    if (error?.error.context?.retryable === false) setResult(undefined)
    return unwrap(response)
  }
  async function run(work: () => Promise<Outcome | void>) {
    if (busy) return
    setBusy(true)
    setError('')
    if (result?.status === 'committed' || result?.status === 'done') setResult(undefined)
    try {
      const receipt = await work()
      if (!receipt) return
      setResult(receipt)
      if (receipt.status === 'committed') onCommit()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally { setBusy(false) }
  }

  return <section className="panel stack workbench" aria-label="工作台" aria-busy={busy}>
    <div className="row"><strong>操作工作台</strong><small className="muted">{branch} · 版本 {revision}</small></div>
    <fieldset disabled={busy} className="stack">
      {result && result.status !== 'committed' && result.status !== 'done' ?
        <WorkbenchResume key={result.continuation} pending={result} onDiscard={clear}
          onResume={body => run(() => resume(body))}/> : operation ? <>
          <div className="wb-selectors">
            <label>操作<select aria-label="操作" value={operation.name} onChange={e => { clear(); select(e.target.value) }}>
              {['行动', '创世', '查询', '视图'].map(group => {
                const items = options.filter(o => o.group === group)
                return items.length > 0 && <optgroup key={group} label={group}>
                  {items.map(({ name }) => <option key={name} value={name}>
                    {captions.has(name) ? `${captions.get(name)} · ` : ''}{name}
                  </option>)}
                </optgroup>
              })}
            </select></label>
            <label>作用域<select aria-label="作用域" value={scope} onChange={e => { clear(); setTarget(e.target.value) }}>
              {scopes.map(s => <option key={s} value={s}>{s}</option>)}
            </select></label>
          </div>
          <Editor key={JSON.stringify([operation.name, scope])} operation={operation} scope={scope} enums={schema.enums}
            id={id} branch={branch} revision={revision} run={run} clear={clear}/>
          {result && (result.status === 'done' && result.revision !== revision ?
            <p className="muted">分支已更新，请重新执行查询。</p> : <Receipt name={operation.name} result={result}/>)}
        </> : <p className="muted">当前蓝图没有可用的行动、查询或视图。</p>}
    </fieldset>
    {busy && <span role="status">正在等待服务端回执…</span>}
    {error && <div role="alert" className="error">{error}</div>}
  </section>
}

export function Workbench(props: Props) {
  return <WorkspacePanel key={JSON.stringify([props.id, props.branch, props.schema.pack_digest])} {...props}/>
}
