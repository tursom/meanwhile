import { useEffect, useRef, useState } from 'react'
import { routes } from '../gen/client'
import { ApiError, unwrap, useSession } from '../session'
import { matchesReceipt, type Approved, type Receipt } from './model'

export function failure(error: unknown) {
  if (!(error instanceof ApiError)) return String(error)
  const { code, context } = error.detail
  const hint = code === 'VERSION_CONFLICT' ? '分支或候选已变更，请核对最新内容并重新预演。' :
    code === 'IDEMPOTENCY_CONFLICT' ? '请求编号冲突，请先核对原操作与回执。' :
    code === 'AUTH_EPOCH_EXPIRED' || code === 'UNAUTHORIZED' ? '请检查登录状态、管理权限与创世权限。' : ''
  const reason = context && ['reason', 'path', 'stage', 'used', 'limit'].flatMap(k =>
    typeof context[k] === 'string' || typeof context[k] === 'number' ? [`${k}=${context[k]}`] : [])
  return [hint, error.message, ...(reason ?? [])].filter(Boolean).join(' · ')
}

// Lives above the workspace switcher. A commit event can arrive before the HTTP receipt.
export function useBlueprintCommit() {
  const { sdk, cache } = useSession()
  const [pending, setPending] = useState<{ id: string; approved: Approved }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState<{ id: string; receipt: Receipt }>()
  const bannerRef = useRef<HTMLDivElement>(null)
  useEffect(() => { bannerRef.current?.scrollIntoView({ block: 'nearest' }) }, [pending, done, error])
  async function submit(id: string, approved: Approved) {
    if (busy || (pending && pending.approved !== approved)) return
    const { body } = approved
    const { branch } = body.draft
    setBusy(true); setError(''); setDone(undefined); setPending({ id, approved })
    try {
      const receipt = await unwrap(sdk.POST(routes.WorkspacesIdBlueprintsApply, { params: { path: { id } }, body }))
      if (!receipt || !matchesReceipt(approved, receipt)) throw new Error('回执与原稿或预演摘要不匹配')
      setDone({ id, receipt }); setPending(undefined)
    } catch (e) {
      setError(failure(e))
      if (e instanceof ApiError && e.detail.written === false) setPending(undefined)
    } finally {
      setBusy(false)
      cache.invalidate({ topic: 'workspace.commit', workspace_id: id, branch })
    }
  }
  const banner = pending ? <div ref={bannerRef} className="panel stack bp-banner" role="status">
    <strong>{pending.id} / {pending.approved.body.draft.branch} · {busy ? '正在提交蓝图变更…' : '等待核对提交结果'}</strong>
    <small>请求编号　{pending.approved.body.draft.request_id}</small>
    {!busy && <><p className="error">{error}</p>
      <p>请保留本页面。重试会使用已确认的原稿和请求编号，已提交时只取回原回执。</p>
      <button onClick={() => submit(pending.id, pending.approved)}>用原稿重试并核对回执</button></>}
  </div> : done || error ? <div ref={bannerRef} className="panel between bp-banner">
    {done ? <div role="status"><strong>蓝图变更已提交 · 修订 {done.receipt.revision}</strong>
      <p>{done.id} / {done.receipt.branch}{done.receipt.replayed && ' · 已取回原回执'}</p>
      <details><summary>提交回执</summary><pre>{JSON.stringify(done.receipt, null, 2)}</pre></details></div> :
      <p role="alert" className="error">{error}</p>}
    <button onClick={() => { setDone(undefined); setError('') }}>关闭提示</button>
  </div> : null
  return { submit, banner, pending: !!pending }
}
