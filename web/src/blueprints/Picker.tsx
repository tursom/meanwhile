import { useState } from 'react'
import { Plus, X } from 'lucide-react'
import { choose, sameCandidate, type Choice, type Lock, type Updates } from './model'

export const labels = new Map(Object.entries({ add: '添加', upgrade: '升级', replace_same_version: '同版本替换',
  undo_blueprint: '撤销蓝图变更', undo: '撤销', remove: '移除', restore: '恢复旧版', blueprint: '蓝图变更',
  retain_root: '保留为根包', restore_dependency: '恢复依赖身份', batch: '批量变更' }))

export function Digest({ value }: { value: string }) {
  return <code title={value}>{value.replace(/^sha256:/, '').slice(0, 12)}…</code>
}

export function Picker({ lock, updates, additions, choices, edit }: {
  lock: Lock; updates: Updates; additions: boolean; choices: Choice[]; edit: (next: Choice[]) => void
}) {
  const [query, setQuery] = useState('')
  const packs = updates.candidates.filter(p => (p.op === 'add') === additions && p.id.includes(query.trim()))
  return <div className="stack">
    <label>搜索本地资源库<input type="search" placeholder="输入包名筛选" value={query} onChange={e => setQuery(e.target.value)}/></label>
    <div className="bp-list stack">
      {!packs.length && <p className="muted">{query.trim() ? '没有匹配的包。' : additions ? '没有可添加的蓝图。' : '没有可升级或替换的蓝图。'}</p>}
      {packs.map(p => {
        const installed = lock.packages.find(pkg => pkg.id === p.id)
        const checked = choices.some(c => sameCandidate(c.candidate, p))
        const action = installed && p.op === 'add' ? '保留为根包' : labels.get(p.op)
        return <label className="choice" key={`${p.id}-${p.digest}`}>
          <input type="checkbox" aria-label={`${action} ${p.id} v${p.version}`} checked={checked} onChange={() => {
            const others = choices.filter(c => c.candidate.id !== p.id)
            edit(checked ? others : [...others, choose(p)])
          }}/>
          <span className="bp-lines"><strong>{p.id}　{installed && `v${installed.version} → `}v{p.version}</strong>
            <small>{action} · {installed && <><Digest value={installed.digest}/> → </>}<Digest value={p.digest}/></small>
            {p.requires.map(r => <small key={r.id}>依赖 {r.id} v{r.version}
              {lock.packages.some(l => l.id === r.id && l.version === r.version) && ' · 存档已锁定此版本'}</small>)}
            {p.blockers?.map((b, i) => <small className="bp-warning" key={i}>{b}</small>)}
          </span>
        </label>
      })}
    </div>
    <small>资源库修订 <Digest value={updates.library_revision}/> · 只检查本地文档，依赖以预演为准。</small>
  </div>
}

export function Configure({ choice, scopes, promote, update, remove }: {
  choice: Choice; scopes: string[]; promote: boolean; update: (patch: Partial<Choice>) => void; remove: () => void
}) {
  const { candidate: { id, version, op }, entities, mode } = choice
  return <div className="stack bp-choice">
    <div className="between"><strong>{promote ? '保留为根包' : labels.get(op)} {id} v{version}</strong>
      <button aria-label={`取消选择 ${id}`} onClick={remove}><X size={15}/></button></div>
    {promote ? <small>沿用已锁定的文档，仅将依赖包改为根包。</small> : <>
    {op === 'replace_same_version' && <p className="bp-warning">同一版本的内容不同。提交后将采用资源库文档。</p>}
    <label>初始化方式<select value={mode} onChange={e => update({ mode: e.target.value as Choice['mode'] })}>
      <option value="rules_only">只安装规则</option><option value="matching">初始化符合条件的对象</option>
      <option value="selected">手动选择对象</option>
    </select></label>
    {mode === 'rules_only' ? <small>保留必要的数据迁移。已有角色不会自动获得新组件。</small> : <>
      <label>初始化参数（JSON）<textarea rows={2} spellCheck={false} value={choice.params}
        placeholder={'{"temperature_c": 5}'} onChange={e => update({ params: e.target.value })}/></label>
      {mode === 'selected' && <>
        {entities.map((entity, i) => {
          const patch = (key: string, value: string) => update({ entities: entities.map((v, j) => i === j ? { ...v, [key]: value } : v) })
          return <div className="bp-entity" key={i}>
            <label>作用域<select value={entity.scope} onChange={e => patch('scope', e.target.value)}>
              {scopes.map(scope => <option key={scope}>{scope}</option>)}
            </select></label>
            <label>对象类型<select value={entity.kind} onChange={e => patch('kind', e.target.value)}>
              <option value="node">节点</option><option value="edge">边</option>
            </select></label>
            <label>对象 ID<input value={entity.id} onChange={e => patch('id', e.target.value)}/></label>
            <label>代次<input inputMode="numeric" value={entity.generation} onChange={e => patch('generation', e.target.value)}/></label>
            <button onClick={() => update({ entities: entities.filter((_, j) => j !== i) })}>移除对象</button>
          </div>
        })}
        <button onClick={() => update({ entities: [...entities, { scope: scopes[0] ?? '', kind: 'node', id: '', generation: '' }] })}>
          <Plus size={15}/>添加对象</button>
      </>}
    </>}
    <details><summary>高级参数</summary><div className="stack">
      <label>迁移参数（按迁移 ID 分组）<textarea rows={3} spellCheck={false} value={choice.migrations}
        placeholder={'{"food_v1_to_v2": {"legacy_made_at": 720}}'} onChange={e => update({ migrations: e.target.value })}/></label>
      <label>迁移路径（JSON 数组）<textarea rows={2} spellCheck={false} value={choice.path}
        placeholder={'["food_v1_to_v2"]'} onChange={e => update({ path: e.target.value })}/></label>
      <small>按蓝图声明填写本包的参数和路径。留空时由服务端解析，存在歧义会停止预演。</small>
    </div></details></>}
  </div>
}
