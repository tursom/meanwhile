import { useState } from 'react'
import { Database, KeyRound, Library } from 'lucide-react'
import { SessionGate } from './session'
import { SavesPage } from './components/SavesPage'
import { LocalWorkshop } from './components/LocalWorkshop'
import { Account } from './components/Account'

const tabs = [
  { title: '工作区', icon: Database, Page: SavesPage },
  { title: '资源库', icon: Library, Page: LocalWorkshop },
  { title: '个人令牌', icon: KeyRound, Page: Account },
]

function Workspace() {
  const [tab, setTab] = useState(0)
  const [visited, setVisited] = useState(new Set([0]))
  return <main className="shell">
    <nav aria-label="管理台">{tabs.map(({ title, icon: Icon }, i) =>
      <button key={title} aria-current={i === tab ? 'page' : undefined} onClick={() => {
        setTab(i); setVisited(prev => new Set(prev).add(i))
      }}><Icon size={17}/>{title}</button>)}</nav>
    {tabs.map(({ title, Page }, i) => visited.has(i) && (i !== 2 || tab === i) &&
      <div key={title} hidden={tab !== i}><Page/></div>)}
  </main>
}

export default function App() {
  return <SessionGate><Workspace/></SessionGate>
}
