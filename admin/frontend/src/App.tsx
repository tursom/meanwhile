import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import { Compass, Database, LogOut, Library, PackageOpen, PanelsTopLeft, UserRound } from 'lucide-react';
import { api, signOut, subscribeEvents } from './api';
import { ResourceRevision, SessionGate, useSession } from './components/Session';
import { Account } from './components/Account';
import { ResourcesPage } from './components/ResourcesPage';
import { SavesPage } from './components/SavesPage';

const Studio = lazy(() => import('./studio/Studio'));
const WorkshopPage = lazy(() => import('./components/WorkshopPage'));
const tabs = [
  { id: 'resources', label: '资源库', icon: Library },
  { id: 'workshop', label: '创意工坊', icon: PackageOpen },
  { id: 'saves', label: '存档', icon: Database },
  { id: 'studio', label: '世界工作台', icon: PanelsTopLeft },
] as const;

export default function App() {
  return <SessionGate><Workspace /></SessionGate>;
}

function Workspace() {
  const { me, config } = useSession();
  const workshop = config.features.includes('workshop');
  const [nav, setNav] = useState<typeof tabs[number]['id']>('resources');
  const [guard, setGuard] = useState<'dirty' | 'busy' | null>(null);
  const [activeSlot, setActiveSlot] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [account, setAccount] = useState(false);
  const [resourceRevision, setResourceRevision] = useState<string>();
  const [toast, setToast] = useState<{ msg: string; type: 'ok' | 'error' } | null>(null);

  const notify = useCallback((msg: string, type: 'ok' | 'error' = 'ok') => {
    setToast({ msg, type });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 3600);
    return () => clearTimeout(t);
  }, [toast]);

  useEffect(() => {
    if (nav === 'saves') return;
    const controller = new AbortController();
    api.listSaves(controller.signal).then((list) => {
      if (!controller.signal.aborted) setActiveSlot(list.active_slot);
    }).catch((ex) => {
      if (controller.signal.aborted) return;
      setActiveSlot(null);
      notify(ex.message, 'error');
    });
    return () => controller.abort();
  }, [nav, revision, notify]);

  useEffect(() => {
    if (nav === 'resources') return;
    const controller = new AbortController();
    api.listResources(controller.signal).then(next => setResourceRevision(next.revision)).catch(ex => {
      if (!controller.signal.aborted) notify(ex.message, 'error');
    });
    return () => controller.abort();
  }, [revision, nav, notify]);
  useEffect(() => subscribeEvents(() => setRevision(n => n + 1)), []);

  return (
    <ResourceRevision.Provider value={resourceRevision}><div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-badge">
            <Compass size={16} />
          </span>
          <span>多世界故事档案管理台</span>
        </div>

        <nav className="nav-tabs" aria-label="管理台">
          {tabs.map((t) => {
            const Icon = t.icon;
            return (
              <button
                key={t.id}
                type="button"
                aria-current={nav === t.id ? 'page' : undefined}
                className={`nav-tab ${nav === t.id ? 'active' : ''}`}
                disabled={(guard === 'busy' && t.id !== nav) || (t.id === 'workshop' && !workshop)}
                title={t.id === 'workshop' && !workshop ? '创意工坊尚未开放' : undefined}
                onClick={() => {
                  if (nav === t.id || (guard === 'dirty' && !window.confirm('离开工作台将丢弃未提交的草稿，继续吗？'))) return;
                  setGuard(null);
                  setNav(t.id);
                }}
              >
                <Icon size={15} />
                {t.label}
              </button>
            );
          })}
        </nav>

        <div className="topbar-meta">
          {activeSlot && (
            <span className="badge badge-accent" title={activeSlot}>当前档：{activeSlot}</span>
          )}
          <button className="btn btn-sm" title="我的账号" onClick={() => setAccount(true)}>
            <UserRound size={14} /><span>{me.display_name || me.login}</span>{me.role === 'admin' && ' · 管理员'}
          </button>
          <button className="btn btn-sm" title="退出登录" onClick={() => {
            if (!guard || confirm('退出后会清除草稿，未完成的操作需重新登录核对。继续吗？'))
              signOut()?.catch(() => alert('本地会话已清除，服务端退出未获确认。'));
          }}><LogOut size={14} />退出</button>
        </div>
      </header>

      {nav === 'resources' && <ResourcesPage revision={revision} onNotify={notify} />}
      {workshop && nav === 'workshop' && <Suspense fallback={<p className="main-pane">载入创意工坊…</p>}>
        <WorkshopPage onNotify={notify} onGuard={setGuard} onCreated={(name) => {
          setActiveSlot(name);
          setNav('saves');
          notify(`已创建并切换到存档「${name}」`);
        }} />
      </Suspense>}
      {nav === 'studio' && <Suspense fallback={<p className="main-pane">载入工作台…</p>}>
        <Studio revision={revision} onGuard={setGuard} />
      </Suspense>}
      {nav === 'saves' && <SavesPage onNotify={notify} onActiveSlot={setActiveSlot} revision={revision} />}

      {account && <Account revision={revision} close={() => setAccount(false)} />}

      {toast && (
        <div role="status" className={`toast ${toast.type === 'error' ? 'alert-error' : 'alert-ok'}`}>
          {toast.msg}
        </div>
      )}
    </div></ResourceRevision.Provider>
  );
}
