import { useState } from 'react'
import { commits, count, list, record, text } from '../resources'
import { routes } from '../gen/client'
import { unwrap, useResource, useSession } from '../session'

export function Timeline({ id, branch, head, inspect }: {
  id: string; branch: string; head: number; inspect: (revision: number) => void
}) {
  const [cursors, setCursors] = useState<string[]>([])
  const cursor = cursors.at(-1)
  const { sdk } = useSession()
  const { data, error, loading } = useResource({ resource: `timeline-${head}`, workspace: id, branch, cursor,
    topics: [...commits, 'workspace.deleted'] }, async signal => {
    const result = record(await unwrap(sdk.GET(routes.WorkspacesIdTimeline, {
      signal, params: { path: { id }, query: { branch, cursor, limit: 12 } },
    })))
    const next = result.next_cursor == null ? null : text(result.next_cursor)
    const rows = list(result.entries).map(item => {
      const row = record(item)
      return { revision: count(row.revision), parent: row.parent_rev == null ? null : count(row.parent_rev) }
    })
    return { rows, next }
  })
  return <section className="panel stack">
    <h2>提交历史</h2>
    {error && <p role="alert" className="error">{error}</p>}
    <ol className="history">{data?.rows.map(r => <li key={r.revision}>
      <button aria-label={`查看修订 ${r.revision} 的蓝图`} onClick={() => inspect(r.revision)}>修订 {r.revision}</button>
      <small>{r.parent === null ? '起点' : `基于 #${r.parent}`}</small>
    </li>)}</ol>
    <div className="row"><button disabled={loading || !cursor} onClick={() => setCursors(cursors.slice(0, -1))}>上一页</button>
      <button disabled={loading || !data?.next} onClick={() => data?.next && setCursors([...cursors, data.next])}>下一页</button></div>
  </section>
}
