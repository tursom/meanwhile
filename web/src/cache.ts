export interface Change {
  topic: string
  workspace_id: string
  branch: string
  revision: number
  view_version: string
}
export type Scope = Pick<Change, 'topic' | 'workspace_id' | 'branch'>
export interface Key {
  resource: string
  topics: readonly string[]
  workspace?: string
  branch?: string
  revision?: number
  lock?: string
  cursor?: string
}
export interface Snapshot<T> { data?: T; error?: string; loading: boolean }

export function matches(key: Key, change: Scope) {
  // A name can be reused for a new workspace with unrelated branch histories.
  if (change.topic === 'workspace.deleted' && key.workspace === change.workspace_id) return true
  // A library edit can change update candidates for every branch in this session.
  if (change.topic === 'library.packs') return key.topics.includes(change.topic)
  return key.topics.includes(change.topic)
    && (key.workspace === undefined || key.workspace === change.workspace_id)
    && (key.branch === undefined || key.branch === change.branch)
}

export class Entry<T> {
  key: Key
  private current: Snapshot<T> = { loading: true }
  private listeners = new Set<() => void>()
  private pending?: AbortController
  private load: (signal: AbortSignal) => Promise<T>
  private stale = true

  constructor(key: Key, load: (signal: AbortSignal) => Promise<T>) {
    this.key = key
    this.load = load
  }
  snapshot = () => this.current
  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    if (this.stale) this.refresh()
    return () => { this.listeners.delete(listener) }
  }
  private publish(next: Snapshot<T>) {
    this.current = next
    this.listeners.forEach(fn => fn())
  }
  refresh = () => {
    this.pending?.abort()
    if (!this.listeners.size) {
      this.stale = true
      this.current = { loading: true }
      return
    }
    this.stale = false
    const request = this.pending = new AbortController()
    this.publish({ data: this.current.data, loading: true })
    void this.load(request.signal).then(data => {
      if (!request.signal.aborted) this.publish({ data, loading: false })
    }, error => {
      if (!request.signal.aborted) this.publish({ error: String(error), loading: false })
    })
  }
  dispose() { this.pending?.abort(); this.listeners.clear() }
  get idle() { return !this.listeners.size }
}

// Construct once per authenticated session. Keep inactive pages for back navigation.
export class QueryCache {
  private entries = new Map<string, Entry<unknown>>()
  private observers = new Set<(change: Scope | null) => void>()
  observe(listener: (change: Scope | null) => void) {
    this.observers.add(listener)
    return () => { this.observers.delete(listener) }
  }
  entry<T>(key: Key, load: (signal: AbortSignal) => Promise<T>): Entry<T> {
    const id = JSON.stringify(key)
    const cached = this.entries.get(id)
    if (cached) return cached as Entry<T>
    if (this.entries.size >= 128) {
      for (const [name, entry] of this.entries) {
        if (entry.idle) { entry.dispose(); this.entries.delete(name); break }
      }
    }
    const entry = new Entry(key, load)
    this.entries.set(id, entry)
    return entry
  }
  invalidate(change: Scope) {
    for (const entry of this.entries.values()) if (matches(entry.key, change)) entry.refresh()
    this.observers.forEach(fn => fn(change))
  }
  // The server has no replay log. Events may have been missed while disconnected.
  reconnect() {
    this.entries.forEach(entry => entry.refresh())
    this.observers.forEach(fn => fn(null))
  }
  clear() { this.entries.forEach(entry => entry.dispose()); this.entries.clear(); this.observers.clear() }
}

export async function consumeEvents(body: ReadableStream<Uint8Array>, receive: (event: Change) => void) {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let pending = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) return
      pending += decoder.decode(value, { stream: true })
      const frames = pending.split(/\r?\n\r?\n/)
      pending = frames.pop()!
      if (pending.length > 65536) throw new Error('事件过长')
      for (const frame of frames) {
        const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trimStart()).join('\n')
        if (!data) continue
        const e: Change = JSON.parse(data)
        if (!e || typeof e.topic !== 'string' || typeof e.workspace_id !== 'string'
          || typeof e.branch !== 'string' || typeof e.view_version !== 'string'
          || !Number.isSafeInteger(e.revision)) throw new Error('变更事件格式错误')
        receive(e)
      }
    }
  } finally { await reader.cancel().catch(() => undefined) }
}
