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
const tabKey = 'meanwhile.studio.session.v1'
const sessionId = /^[a-f0-9]{32}$/
const expired = '登录已过期，请重新登录。'
interface Tab { id: string; login: string; principal: string }

// The selector is not a credential. Only the server can read the matching
// HttpOnly cookie, and /me must confirm the same identity before mounting UI.
function remember(tab?: Tab) {
  try {
    if (tab) sessionStorage.setItem(tabKey, JSON.stringify(tab))
    else sessionStorage.removeItem(tabKey)
  } catch { /* Storage disabled: the current page can still run. */ }
}
function savedTab(): Tab | undefined {
  try {
    const tab = JSON.parse(sessionStorage.getItem(tabKey) ?? 'null')
    if (typeof tab?.id === 'string' && sessionId.test(tab.id) && typeof tab.login === 'string'
        && typeof tab.principal === 'string' && tab.principal) return tab
  } catch { /* Not a usable session selector. */ }
}
async function identify(id: string, login: string, signal?: AbortSignal): Promise<Session | undefined> {
  const sdk = createSDK({ headers: { 'X-Meanwhile-Studio': id }, credentials: 'same-origin', redirect: 'error', cache: 'no-store' })
  const reply = await sdk.GET(routes.Me, { signal })
  if (reply.response.status === 401) return undefined
  const me = await unwrap(Promise.resolve(reply))
  if (!me || typeof me !== 'object' || !('principal' in me) || typeof me.principal !== 'string' || !me.principal
      || !('scope' in me) || me.scope !== 'session') throw new Error('服务端没有返回当前会话身份')
  return { sdk, login, principal: me.principal, cache: new QueryCache() }
}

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
        if (reply.response.status === 401) return close(expired)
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
    remember()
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
  const [restore, setRestore] = useState(savedTab)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const close = useCallback((message = '') => {
    remember()
    setRestore(undefined)
    setSession(undefined)
    setError(message)
  }, [])
  useEffect(() => {
    if (!restore) return
    const controller = new AbortController()
    const { signal } = controller
    identify(restore.id, restore.login, signal).then(current => {
      if (signal.aborted) return
      if (!current || current.principal !== restore.principal) {
        clearStudioSession(restore.principal)
        return close(expired)
      }
      setSession(current)
      setRestore(undefined)
    }).catch(() => {
      if (!signal.aborted) setError('暂时无法核验登录状态，请检查网络后重试。')
    })
    return () => controller.abort()
  }, [restore, close])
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
  if (restore) return <main className="welcome"><section>
    <p role="status">{error || '正在恢复登录…'}</p>
    {error && <div className="row">
      <button onClick={() => { setError(''); setRestore({ ...restore }) }}>重试</button>
      <button onClick={() => { clearStudioSession(restore.principal); close() }}>重新登录</button>
    </div>}
  </section></main>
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
        const studio = location.protocol === 'https:' ? 'login-secure' : 'login'
        const result = await unwrap(createSDK({ redirect: 'error', cache: 'no-store' }).POST(routes.AuthLogin,
          { headers: { 'X-Meanwhile-Studio': studio }, body: { login, password } }))
        if (!result || typeof result !== 'object' || !('id' in result) || typeof result.id !== 'string'
            || !sessionId.test(result.id)) throw new Error('服务端没有返回会话标识')
        const current = await identify(result.id, login)
        if (!current) throw new Error('无法建立会话，请检查浏览器是否允许本站 Cookie。')
        remember({ id: result.id, login, principal: current.principal })
        setSession(current)
      } catch (e) { setError(String(e)) } finally { setBusy(false) }
    }}>
      <label>账号<input name="login" autoComplete="username" required autoFocus/></label>
      <label>密码<input name="password" type="password" autoComplete="current-password" required/></label>
      {error && <p role="alert" className="error">{error}</p>}
      <button className="primary" disabled={busy}>登录</button>
    </form>
  </section></main>
}
