import { useCallback, useEffect, useRef, useState } from 'react';
import { BookOpen, Compass, Database, Globe, KeyRound, LayoutDashboard, UserCheck, Users } from 'lucide-react';
import { api, onTokenRequired, subscribeEvents } from './api';
import { CharactersPage } from './components/CharactersPage';
import { Modal } from './components/FormPrimitives';
import { OverviewPage, type NavSection } from './components/OverviewPage';
import { SavesPage } from './components/SavesPage';
import { StoriesPage } from './components/StoriesPage';
import { WorldsPage } from './components/WorldsPage';
import type { OverviewData } from './types';

export default function App() {
  const [nav, setNav] = useState<NavSection>('overview');
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const overviewRequest = useRef(0);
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

  const refreshOverview = useCallback(async () => {
    const id = ++overviewRequest.current;
    try {
      const data = await api.overview();
      if (id === overviewRequest.current) setOverview(data);
    } catch (ex: any) {
      if (id === overviewRequest.current) notify(ex.message, 'error');
    }
  }, [notify]);

  useEffect(() => {
    refreshOverview();
  }, [refreshOverview]);

  useEffect(() => {
    if (paused) return;
    return subscribeEvents(() => {
      refreshOverview();
      setRevision((n) => n + 1);
    });
  }, [paused, refreshOverview]);

  const tabs: { id: NavSection; label: string; icon: typeof LayoutDashboard }[] = [
    { id: 'overview', label: '总览', icon: LayoutDashboard },
    { id: 'characters', label: '人物卡', icon: Users },
    { id: 'presets', label: '创角预设', icon: UserCheck },
    { id: 'worlds', label: '世界与世界书', icon: Globe },
    { id: 'stories', label: '故事与开局', icon: BookOpen },
    { id: 'saves', label: '存档与故事线', icon: Database },
  ];

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-badge">
            <Compass size={16} />
          </span>
          <span>多世界故事档案管理台</span>
        </div>

        <nav className="nav-tabs">
          {tabs.map((t) => {
            const Icon = t.icon;
            return (
              <button
                key={t.id}
                type="button"
                className={`nav-tab ${nav === t.id ? 'active' : ''}`}
                onClick={() => setNav(t.id)}
              >
                <Icon size={15} />
                {t.label}
              </button>
            );
          })}
        </nav>

        <div className="topbar-meta">
          {paused && (
            <button type="button" className="btn btn-sm" onClick={refreshOverview}>
              <KeyRound size={13} /> 重新验证
            </button>
          )}
          {overview?.active_slot && (
            <span className="badge badge-accent">当前档：{overview.active_slot}</span>
          )}
        </div>
      </header>

      {nav === 'overview' && (
        <OverviewPage data={overview} onNavigate={setNav} onRefresh={refreshOverview} />
      )}
      {nav === 'characters' && overview && (
        <CharactersPage kind="character" forms={overview.schemas.forms} onNotify={notify} onChanged={refreshOverview} />
      )}
      {nav === 'presets' && overview && (
        <CharactersPage kind="preset" forms={overview.schemas.forms} onNotify={notify} onChanged={refreshOverview} />
      )}
      {nav === 'worlds' && overview && <WorldsPage forms={overview.schemas.forms} onNotify={notify} onChanged={refreshOverview} />}
      {nav === 'stories' && overview && <StoriesPage forms={overview.schemas.forms} onNotify={notify} onChanged={refreshOverview} />}
      {nav === 'saves' && <SavesPage onNotify={notify} onChanged={refreshOverview} revision={revision} />}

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
        <div className={`toast ${toast.type === 'error' ? 'alert-error' : 'alert-ok'}`}>
          {toast.msg}
        </div>
      )}
    </div>
  );
}
