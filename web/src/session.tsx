import { createContext, useCallback, useContext, useEffect, useState, useSyncExternalStore, type ReactNode } from 'react'
import { Compass, LogOut, RefreshCw } from 'lucide-react'
import { createSDK, routes } from './gen/client'
import type { components } from './gen/api'
import { consumeEvents, QueryCache, type Key } from './cache'
import { StudioError as ApiError } from './studio/client'
import { clearStudioSession } from './studio/storage'
export { ApiError }

type SDK = ReturnType<typeof createSDK>
type Failure = components['schemas']['ErrorEnvelope']
type Result<T> = { response: Response } & ({ data: T; error?: never } | { data?: never; error: Failure })
export async function unwrap<T>(response: Promise<Result<T>>): Promise<T> {
  const result = await response
  if ('data' in result && result.response.ok) return result.data as T
  const error = result.error?.error
  if (!error) throw new Error(`HTTP ${result.response.status}`)
  throw new ApiError(error)
}

interface Session { sdk: SDK; cache: QueryCache; login: string; principal: string }
const Context = createContext<Session | null>(null)
export function useSession() {
  const value = useContext(Context)
  if (!value) throw new Error('未登录')
  return value
}
export function useResource<T>(key: Key, load: (signal: AbortSignal) => Promise<T>) {
  const entry = useSession().cache.entry(key, load)
  return { ...useSyncExternalStore(entry.subscribe, entry.snapshot), refresh: entry.refresh }
}

function Connection({ session, close }: { session: Session; close: (message?: string) => void }) {
  const [connected, setConnected] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let timer = 0
    let wait = 750
    async function subscribe() {
      try {
        const reply = await session.sdk.GET(routes.Events, { signal, parseAs: 'stream' })
        if (signal.aborted) return
        if (reply.response.status === 401) return close('登录已过期，请重新登录。')
        if (!reply.response.ok || !reply.response.body) throw new Error('事件流不可用')
        setConnected(true)
        session.cache.reconnect()
        wait = 750
        await consumeEvents(reply.response.body, event => session.cache.invalidate(event))
      } catch { /* Reconnect on transport failure or a broken event frame. */ }
      if (signal.aborted) return
      setConnected(false)
      timer = window.setTimeout(subscribe, wait)
      wait = Math.min(wait * 2, 15000)
    }
    void subscribe()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [session, close])
  async function logout() {
    if (!window.confirm('退出会清除本地工作台中的草稿。继续退出？')) return
    try { await unwrap(session.sdk.POST(routes.AuthLogout)); close() }
    catch { close('本地会话已清除。服务端退出未获确认。') }
  }
  return <div className="row session">
    <span className={connected ? 'live' : 'muted'}>{connected ? '已连接' : '连接中'}</span>
    <button aria-label="刷新数据" onClick={() => session.cache.reconnect()}><RefreshCw size={15}/></button>
    <button onClick={logout}><LogOut size={15}/>退出</button>
  </div>
}

export function SessionGate({ children }: { children: (connection: ReactNode) => ReactNode }) {
  const [session, setSession] = useState<Session>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const close = useCallback((message = '') => {
    setSession(undefined)
    setError(message)
  }, [])
  useEffect(() => {
    if (!session) return
    const unsubscribe = session.cache.observe(event => {
      if (event?.topic === 'workspace.deleted') clearStudioSession(session.principal, event.workspace_id)
    })
    return () => {
      unsubscribe()
      session.cache.clear()
      clearStudioSession(session.principal)
    }
  }, [session])
  if (session) return <Context.Provider value={session}>
    {children(<Connection session={session} close={close}/>)}
  </Context.Provider>
  return <main className="welcome"><section>
    <div className="brand"><span className="brand-badge"><Compass size={16}/></span>多世界故事档案管理台</div>
    <h1>世界工作台</h1><p>管理蓝图与分支，预演行动，查看每一次提交。</p>
    <form className="panel stack" onSubmit={async e => {
      e.preventDefault()
      if (busy) return
      const input = new FormData(e.currentTarget)
      const login = String(input.get('login')).trim()
      const password = String(input.get('password'))
      setError(''); setBusy(true)
      try {
        const result = await unwrap(createSDK().POST(routes.AuthLogin, { body: { login, password } }))
        if (!result || typeof result !== 'object' || !('token' in result) || typeof result.token !== 'string' || !result.token) {
          throw new Error('服务端没有返回会话令牌')
        }
        const sdk = createSDK({ headers: { Authorization: `Bearer ${result.token}` }, redirect: 'error', cache: 'no-store' })
        const me = await unwrap(sdk.GET(routes.Me))
        if (!me || typeof me !== 'object' || !('principal' in me) || typeof me.principal !== 'string' || !me.principal) {
          throw new Error('服务端没有返回当前账号标识')
        }
        setSession({ sdk, login, principal: me.principal, cache: new QueryCache() })
      } catch (e) { setError(String(e)) } finally { setBusy(false) }
    }}>
      <label>账号<input name="login" autoComplete="username" required autoFocus/></label>
      <label>密码<input name="password" type="password" autoComplete="current-password" required/></label>
      {error && <p role="alert" className="error">{error}</p>}
      <button className="primary" disabled={busy}>登录</button>
    </form>
  </section></main>
}
