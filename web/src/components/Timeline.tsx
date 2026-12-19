import { useState, useSyncExternalStore } from 'react'
import type { QueryCache } from '../cache'
import { useSession } from '../session'
import { commits } from '../resources'
import { readTimeline } from '../studio/httpClient'
import type { StudioClient } from '../studio/client'

interface TimelineProps {
  id: string; branch: string; head: number; inspect: (revision: number) => void
}
export function Timeline(props: TimelineProps) {
  const { sdk, cache } = useSession()
  return <HistoryView {...props} cache={cache} load={(...args) => readTimeline(sdk, props.id, ...args)}/>
}

export function HistoryView({ id, branch, head, inspect, cache, load }: TimelineProps & {
  cache: QueryCache; load: StudioClient['timeline']
}) {
  const [cursors, setCursors] = useState<string[]>([])
  const cursor = cursors.at(-1)
  const entry = cache.entry({ resource: `timeline-${head}`, workspace: id, branch, cursor,
    topics: [...commits, 'workspace.deleted'] }, signal => load(branch, cursor, signal))
  const { data, error, loading } = useSyncExternalStore(entry.subscribe, entry.snapshot)
  const next = data?.next
  return <section className="panel stack">
    <h2>提交历史</h2>
    {error && <p role="alert" className="error">{error}</p>}
    <ol className="history">{data?.rows.map(r => <li key={r.revision}>
      <button aria-label={`查看修订 ${r.revision} 的蓝图`} onClick={() => inspect(r.revision)}>修订 {r.revision}</button>
      <small>{r.parent === null ? '起点' : `基于 #${r.parent}`}</small>
    </li>)}</ol>
    <div className="row"><button disabled={loading || !cursor} onClick={() => setCursors(cursors.slice(0, -1))}>上一页</button>
      <button disabled={loading || !next} onClick={() => next && setCursors([...cursors, next])}>下一页</button></div>
  </section>
}
