import { useEffect, useState } from 'react';
import { Ban, Check, KeyRound, RefreshCw, UserPlus } from 'lucide-react';
import { request, signOut } from '../api';
import { Modal } from './FormPrimitives';
import { LoginName, newPassword, Password, useSession } from './Session';

const scopes = {
  game: '主持游戏，可读取本人所有存档的叙述者资料、提交普通回合和预演创世，不能写入创世设定。',
  manage: '管理本人资源库和存档，可查看完整节点快照、导出和删除存档，不能提交回合。',
  author: '可预演、查看历史并凭确认摘要写入创世设定。仅交给可信确认端。',
};
type Token = { id: string; label: string; kind: keyof typeof scopes; expires_at: number; revoked_at?: number };
const states = { active: '已启用', disabled: '已禁用', pending: '待激活' };
type User = { id: string; login: string; display_name: string; role: 'admin' | 'user'; status: keyof typeof states };
const date = (seconds: number) => new Date(seconds * 1000).toLocaleString();
const usersPath = '/admin/users';
const tokensPath = '/me/tokens';

export function Account({ close, revision }: { close: () => void; revision: number }) {
  const { me, config } = useSession();
  const password = me.login_method === 'password';
  const admin = me.role === 'admin' && config.mode === 'multi';
  const [tab, setTab] = useState('个人令牌');
  const [kind, setKind] = useState<keyof typeof scopes>('game');
  const [tokens, setTokens] = useState<Token[]>();
  const [users, setUsers] = useState<User[]>();
  const [secret, setSecret] = useState<{ label: string; value: string }>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const managing = admin && tab === '账号管理';
  useEffect(() => {
    if (tab === '修改密码') return;
    const controller = new AbortController();
    const { signal } = controller;
    const task = managing ? request<{ items: User[] }>(usersPath, { signal }).then(r => setUsers(r.items))
      : request<{ items: Token[] }>(tokensPath, { signal }).then(r => setTokens(r.items));
    task.catch(ex => { if (!signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [managing, tab, revision, refresh]);

  async function perform(task: () => Promise<unknown>) {
    if (busy) return;
    setError(''); setBusy(true);
    try {
      await task();
      setRefresh(n => n + 1);
    } catch (ex) { setError((ex as Error).message); }
    finally { setBusy(false); }
  }
  async function submit(form: HTMLFormElement) {
    const data = new FormData(form);
    const post = { method: 'POST' };
    if (managing) {
      const login = data.get('login');
      const { code } = await request<{ code: string }>(usersPath, { ...post, body: JSON.stringify({ login }) });
      setSecret({ label: `${login} 的激活码 · 24 小时内有效`, value: code });
    } else if (tab === '修改密码') {
      const body = { old_password: data.get('password'), new_password: newPassword(data) };
      await request('/me/password', { ...post, body: JSON.stringify(body) });
      signOut(true);
    } else {
      const expires_at = Math.floor(Date.parse(String(data.get('expires'))) / 1000);
      if (!(expires_at * 1000 > Date.now())) throw Error('请选择未来的到期时间');
      const label = String(data.get('label')).trim();
      if (!label) throw Error('请输入令牌名称');
      const body = { kind, label, expires_at, confirm: true, password: password ? data.get('password') : undefined };
      const result = await request<{ token: string; expires_at: number }>(tokensPath, { ...post, body: JSON.stringify(body) });
      setSecret({ label: `${label} · ${kind} · ${date(result.expires_at)} 到期`, value: result.token });
    }
    form.reset();
  }
  function userRow(user: User) {
    const path = `${usersPath}/${encodeURIComponent(user.id)}`;
    const status = user.status === 'active' ? 'disabled' : 'active';
    const action = status === 'disabled' ? '禁用' : '启用';
    return <div className="account-row" key={user.id}>
      <span>{user.login} · {user.role === 'admin' ? '管理员' : '普通用户'} · {states[user.status]}</span>
      {user.role === 'user' && (user.status === 'pending' ? <>
        <button className="btn btn-sm" onClick={() => {
          if (confirm(`重发 ${user.login} 的激活码？旧码将失效。`)) perform(async () => {
            const { code } = await request<{ code: string }>(`${path}/activation`, { method: 'POST', body: '{}' });
            setSecret({ label: `${user.login} 的激活码 · 24 小时内有效`, value: code });
          });
        }}><RefreshCw size={13} />重发</button>
        <button className="btn btn-sm btn-danger" onClick={() => {
          if (confirm(`撤销 ${user.login} 的邀请？`)) perform(() => request(`${path}/activation`, { method: 'DELETE' }));
        }}><Ban size={13} />撤销邀请</button>
      </> : <button className="btn btn-sm" onClick={() => {
        if (confirm(`${action} ${user.login}？${status === 'disabled' ? '该账号的所有凭据将立即失效。' : ''}`))
          perform(() => request(path, { method: 'PATCH', body: JSON.stringify({ status }) }));
      }}>{status === 'disabled' ? <Ban size={13} /> : <Check size={13} />}{action}</button>)}
    </div>;
  }
  return <Modal title="我的账号" onClose={() => { if (!busy) close(); }}>
    <div className="account-stack">
      <strong>{me.display_name && me.display_name !== me.login ? `${me.display_name} · ` : ''}{me.login} · {me.role === 'admin' ? '管理员' : '普通用户'}</strong>
      <small className="muted">{password ? '密码' : '本机'}登录 · 会话至 {date(me.expires_at)}</small>
      {error && <div role="alert" className="alert alert-error">{error}</div>}
      {secret ? <div className="account-stack" role="status">
        <strong>{secret.label}</strong>
        <small>仅显示一次，请妥善保管。</small>
        <textarea className="textarea mono" aria-label="一次性凭据" readOnly value={secret.value} onFocus={e => e.target.select()} />
        <button className="btn" onClick={() => setSecret(undefined)}><Check size={14} />已保存</button>
      </div> : <fieldset disabled={busy} className="account-stack">
        <nav className="sub-tabs">{['个人令牌', password && '修改密码', admin && '账号管理'].map(t => t &&
          <button className={`sub-tab ${t === tab ? 'active' : ''}`} key={t} onClick={() => { setTab(t); setError(''); }}>{t}</button>)}</nav>
        <form key={tab} className="account-stack" onSubmit={e => {
          e.preventDefault(); const form = e.currentTarget; perform(() => submit(form));
        }}>
          {managing ? <><LoginName /><button className="btn btn-primary"><UserPlus size={15} />邀请用户</button></>
            : tab === '修改密码' ? <><Password /><Password fresh />
              <small>修改后所有会话及个人令牌将失效。</small><button className="btn btn-primary"><KeyRound size={14} />修改并退出</button></>
            : <>
              <label className="field">用途<select className="select" value={kind} onChange={e => setKind(e.target.value as Token['kind'])}>
                <option value="game">game · 游戏</option><option value="manage">manage · 管理</option><option value="author">author · 创世</option>
              </select></label>
              <small>{scopes[kind]} 不继承管理员权限。</small>
              <label className="field">令牌名称<input className="input" name="label" required /></label>
              <label className="field">到期时间（本地）<input className="input" type="datetime-local" name="expires" required /></label>
              {password && <Password />}
              <label><input type="checkbox" key={kind} required /> 确认授权上述范围</label>
              <button className="btn btn-primary"><KeyRound size={15} />签发令牌</button>
            </>}
        </form>
        {managing ? users?.map(userRow) : tab === '个人令牌' && tokens?.map(token => {
          const state = token.revoked_at ? '已撤销' : token.expires_at * 1000 <= Date.now() ? '已过期' : '';
          return <div className="account-row" key={token.id}><span>{token.label} · {token.kind}<br />
            <small className="muted">{state || `${date(token.expires_at)} 到期`}</small></span>
            {!state && <button className="btn btn-sm btn-danger" onClick={() => {
              if (confirm(`撤销令牌「${token.label}」？`)) perform(() => request(`${tokensPath}/${encodeURIComponent(token.id)}`, { method: 'DELETE' }));
            }}><Ban size={13} />撤销</button>}
          </div>;
        })}
      </fieldset>}
    </div>
  </Modal>;
}
