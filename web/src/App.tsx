import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Compass, Database, Library, PanelsTopLeft, UserRound } from 'lucide-react'
import { SessionGate, useSession } from './session'
import { SavesPage } from './components/SavesPage'
import { LocalWorkshop } from './components/LocalWorkshop'
import { Account } from './components/Account'
import { useWorkspaces } from './resources'

const tabs = [
  { id: 'library', title: '资源库', icon: Library },
  { id: 'saves', title: '存档', icon: Database },
  { id: 'studio', title: '世界工作台', icon: PanelsTopLeft },
] as const

type Section = typeof tabs[number]['id'] | 'account'

function Workspace({ connection }: { connection: ReactNode }) {
  const { login } = useSession()
  const [tab, setTab] = useState<Section>('saves')
  const [libraryVisited, visitLibrary] = useState(false)
  const [selected, select] = useState('')
  const { data: saves, loading, error } = useWorkspaces()
  const leave = useRef<() => boolean>()
  useEffect(() => {
    if (saves && !loading && selected && !saves.includes(selected)) select('')
  }, [selected, saves, loading])
  function navigate(next: Section) {
    if (tab === next) return true
    if (tab === 'studio' && leave.current?.() === false) return false
    if (next === 'library') visitLibrary(true)
    setTab(next)
    return true
  }
  const studio = tab === 'studio'
  return <div className="app-shell">
    <header className="mast">
      <div className="brand"><span className="brand-badge"><Compass size={16}/></span>多世界故事档案管理台</div>
      <nav className="nav-tabs" aria-label="管理台">{tabs.map(({ id, title, icon: Icon }) =>
        <button key={id} aria-current={tab === id ? 'page' : undefined} onClick={() => navigate(id)}>
          <Icon size={15}/>{title}
        </button>)}</nav>
      <div className="topbar-meta">
        {selected && <span className="active-save" title={selected}>当前档：{selected}</span>}
        <button className="account-button" title="个人令牌" aria-label="个人令牌" aria-pressed={tab === 'account'}
          onClick={() => navigate('account')}><UserRound size={14}/><span>{login}</span></button>
        {connection}
      </div>
    </header>
    <main className={studio ? 'studio-pane' : 'main-pane'}>
      <div hidden={tab !== 'saves' && !studio} className={studio ? 'studio-slot' : undefined}>
        <SavesPage studio={studio} selected={selected} choose={select} list={{ data: saves, loading, error }}
          leave={leave} navigate={navigate}/>
      </div>
      {libraryVisited && <div hidden={tab !== 'library'}><LocalWorkshop onOpenWorkspace={id => {
        select(id)
        navigate('studio')
      }}/></div>}
      {tab === 'account' && <Account/>}
    </main>
  </div>
}

export default function App() {
  return <SessionGate>{connection => <Workspace connection={connection}/>}</SessionGate>
}
