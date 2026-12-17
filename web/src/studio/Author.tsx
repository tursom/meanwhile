import { useState } from 'react'
import type { components } from '../gen/api'
import type { Review } from './workbenchValues'

export function Author({ id, review, onConfirm }: {
  id: string; review: Review; onConfirm: (request: components['schemas']['AuthorApply']) => void
}) {
  const [checked, setChecked] = useState(false)
  const { request, preview, approval } = review
  return <section className="wb-review stack" aria-label="创世预演结果">
    <div>
      <strong>创世预演 · 尚未写入</strong>
      <p className="muted">{id} / {request.branch} · 版本 {request.expected_rev}</p>
    </div>
    <div className="wb-grid">
      <div><strong>拟提交的行动</strong><pre>{JSON.stringify(request.batch.commands, null, 2)}</pre></div>
      <div><strong>服务端预演结果</strong><pre>{JSON.stringify(preview, null, 2)}</pre></div>
    </div>
    {approval ? <div className="row">
      <label className="wb-check"><input type="checkbox" checked={checked}
        onChange={e => setChecked(e.target.checked)}/>我已核对预演结果</label>
      <button type="button" className="primary" disabled={!checked} onClick={() => {
        if (checked) onConfirm({ ...request, approval, confirm: true })
      }}>确认应用</button>
    </div> : <p role="alert" className="error">{preview.status === 'suspended'
      ? '创世预演遇到屏障，已终止且未写入。无法续算或审批，请调整草稿后重新预演。'
      : '服务端未签发审批凭据，无法应用本次预演。'}</p>}
  </section>
}
