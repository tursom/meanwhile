import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { Compass, LogIn, RefreshCw } from 'lucide-react';
import { ApiError, authConfig, restoreSession, signIn, type AuthConfig, type Me } from '../api';

type Identity = { config: AuthConfig; me: Me };
export const ResourceRevision = createContext<string | undefined>(undefined);
const IdentityContext = createContext<Identity | null>(null);
export function useSession() {
  const identity = useContext(IdentityContext);
  if (!identity) throw Error('需要登录');
  return identity;
}

export function LoginName() {
  return <label className="field">登录名<input className="input" name="login" autoComplete="username" required
    pattern="[A-Za-z][A-Za-z0-9_]{0,63}" title="以英文字母开头，限字母、数字和下划线，最多 64 位" /></label>;
}

export function Password({ fresh = false }: { fresh?: boolean }) {
  return <label className="field">{fresh ? '新密码' : '当前密码'}
    <input className="input" type="password" name={fresh ? 'new_password' : 'password'} required
      autoComplete={fresh ? 'new-password' : 'current-password'} />
    {fresh && <small className="muted">12 至 256 个字符，不可全为空白</small>}
  </label>;
}

export function newPassword(data: FormData) {
  const value = String(data.get('new_password') ?? '');
  const length = Array.from(value).length;
  if (length < 12 || length > 256 || !value.trim() || value.includes('\0')) throw Error('请检查新密码格式');
  return value;
}

const labels = { login: '登录', register: '注册', activate: '激活账号' };
export function SessionGate({ children }: { children: ReactNode }) {
  const [config, setConfig] = useState<AuthConfig>();
  const [me, setMe] = useState<Me>();
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);
  const [retry, setRetry] = useState(0);
  const [method, setMethod] = useState<keyof typeof labels>('login');

  function closed(message: string) {
    setMe(undefined);
    setMethod('login');
    setNotice(message);
  }
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setBusy(true);
    setError('');
    authConfig(signal).then(async next => {
      if (signal.aborted) return;
      if (next.mode === 'single' && next.local) {
        setConfig(next);
        setMe(await signIn('local', {}, signal, closed));
      } else {
        const restored = await restoreSession(signal, closed);
        if (signal.aborted) return;
        setConfig(next);
        setMe(restored);
      }
    }).catch(ex => { if (!signal.aborted) setError(ex.message); })
      .finally(() => { if (!signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [retry]);

  async function submit(form: HTMLFormElement) {
    if (busy) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const data = new FormData(form);
      const password = method === 'login' ? data.get('password') : newPassword(data);
      const body = method === 'activate' ? { code: data.get('code'), password } : { login: data.get('login'), password };
      setMe(await signIn(method, body, new AbortController().signal, closed));
    } catch (ex) {
      setError(ex instanceof ApiError && ex.status === 401 ? '登录名或密码不正确' : (ex as Error).message);
    } finally { setBusy(false); }
  }

  if (config && me) return <IdentityContext.Provider key={me.credential_id} value={{ config, me }}>{children}</IdentityContext.Provider>;
  return <main className="login-screen">
    <section className="card account-stack">
      <div className="brand"><span className="brand-badge"><Compass size={16} /></span>多世界故事档案管理台</div>
      {notice && <small role="status">{notice}</small>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {!config || (config.mode === 'single' && config.local) ?
        <button className="btn btn-primary" disabled={busy} onClick={() => setRetry(n => n + 1)}>
          <RefreshCw size={14} />{busy ? '正在连接…' : config ? '本机登录' : '重试'}</button> : <>
        <nav className="sub-tabs" aria-label="登录方式">
          {(Object.keys(labels) as (keyof typeof labels)[]).filter(k => k === 'login' ||
            (config.mode === 'multi' && (k !== 'register' || config.registration))).map(k =>
            <button key={k} className={`sub-tab ${method === k ? 'active' : ''}`} disabled={busy}
              onClick={() => { setMethod(k); setError(''); setNotice(''); }}>{labels[k]}</button>)}
        </nav>
        <form key={method} className="account-stack" onSubmit={e => { e.preventDefault(); submit(e.currentTarget); }}>
          {method === 'activate' ? <label className="field">激活码<input className="input" type="password" name="code" required autoComplete="off" /></label> : <LoginName />}
          <Password fresh={method !== 'login'} />
          <button className="btn btn-primary" disabled={busy}><LogIn size={15} />{busy ? '正在验证…' : `${labels[method]}并进入`}</button>
        </form>
      </>}
    </section>
  </main>;
}
