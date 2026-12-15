import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { Compass, Database, KeyRound, Library, PackageOpen, PanelsTopLeft } from 'lucide-react';
import { api, onTokenRequired, subscribeEvents } from './api';
import { Modal } from './components/FormPrimitives';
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
  const [nav, setNav] = useState<typeof tabs[number]['id']>('resources');
  const [guard, setGuard] = useState<'dirty' | 'busy' | null>(null);
  const [activeSlot, setActiveSlot] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [auth, setAuth] = useState<{ invalid: boolean; resolve: (value: string | null) => void } | null>(null);
  const [paused, setPaused] = useState(false);
  const tokenInput = useRef<HTMLInputElement>(null);
  const [toast, setToast] = useState<{ msg: string; type: 'ok' | 'error' } | null>(null);

  useEffect(() => onTokenRequired((invalid) => new Promise((resolve) => {
    setAuth({ invalid, resolve });
  })), []);

  const finishAuth = (value: string | null) => {
    auth?.resolve(value);
    setAuth(null);
    setPaused(value === null);
  };

  const notify = useCallback((msg: string, type: 'ok' | 'error' = 'ok') => {
    setToast({ msg, type });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 3600);
    return () => clearTimeout(t);
  }, [toast]);

  useEffect(() => {
    if (nav === 'saves' || paused) return;
    const controller = new AbortController();
    api.listSaves(controller.signal).then((list) => {
      if (!controller.signal.aborted) setActiveSlot(list.active_slot);
    }).catch((ex) => {
      if (controller.signal.aborted) return;
      setActiveSlot(null);
      notify(ex.message, 'error');
    });
    return () => controller.abort();
  }, [nav, revision, paused, notify]);

  useEffect(() => {
    if (paused) return;
    return subscribeEvents(() => setRevision((n) => n + 1));
  }, [paused]);

  return (
    <div className="app-shell">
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
                disabled={guard === 'busy' && t.id !== nav}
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
          {paused && (
            <button type="button" className="btn btn-sm" onClick={() => setPaused(false)}>
              <KeyRound size={13} /> 重新验证
            </button>
          )}
          {activeSlot && (
            <span className="badge badge-accent" title={activeSlot}>当前档：{activeSlot}</span>
          )}
        </div>
      </header>

      {nav === 'resources' && <ResourcesPage onNotify={notify} />}
      {nav === 'workshop' && <Suspense fallback={<p className="main-pane">载入创意工坊…</p>}>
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

      {auth && (
        <Modal title="需要访问令牌" onClose={() => finishAuth(null)}>
          <form autoComplete="off" className="field" onSubmit={(e) => {
            e.preventDefault();
            const value = tokenInput.current?.value.trim();
            if (value) finishAuth(value);
          }}>
            <label htmlFor="access-token">{auth.invalid ? '令牌无效，请重新输入' : 'Bearer 令牌'}</label>
            <input
              id="access-token" ref={tokenInput} type="password" className="input" autoComplete="off"
              pattern="[!-~]+" title="请输入不含空格的访问令牌" autoFocus required
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn" onClick={() => finishAuth(null)}>取消</button>
              <button type="submit" className="btn btn-primary">验证</button>
            </div>
          </form>
        </Modal>
      )}

      {toast && (
        <div role="status" className={`toast ${toast.type === 'error' ? 'alert-error' : 'alert-ok'}`}>
          {toast.msg}
        </div>
      )}
    </div>
  );
}
