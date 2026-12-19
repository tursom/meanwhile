import { ShieldCheck, Sparkles } from 'lucide-react'
import type { Review } from './workbenchValues'

export function Author({ review, checked, onCheck, onConfirm }: {
  review: Review; checked: boolean; onCheck: (checked: boolean) => void; onConfirm: () => void
}) {
  const { request, preview, approval } = review
  return <section className="wb-review stack" aria-label="创世预演结果">
    <div className="between wb-review-head">
      <div className="row"><Sparkles size={14}/><strong>创世预演 · 尚未写入</strong></div>
      <span className="wb-tag wb-tag-accent">{request.branch} · 版本 {request.expected_rev}</span>
    </div>
    <div className="wb-review-panes">
      <div className="wb-review-block"><strong>服务端预演结果</strong><pre>{JSON.stringify(preview, null, 2)}</pre></div>
      <details className="wb-review-block"><summary>拟提交的行动</summary><pre>{JSON.stringify(request, null, 2)}</pre></details>
    </div>
    {approval ? <div className="wb-confirm-bar">
      <label className="wb-check"><input type="checkbox" checked={checked}
        onChange={e => onCheck(e.target.checked)}/>我已核对预演结果</label>
      <button type="button" className="primary" disabled={!checked} onClick={onConfirm}><ShieldCheck size={14}/>确认应用</button>
    </div> : <p role="alert" className="error">{preview.status === 'suspended'
      ? '创世预演遇到屏障，已终止且未写入。无法续算或审批，请调整草稿后重新预演。'
      : '服务端未签发审批凭据，无法应用本次预演。'}</p>}
  </section>
}
