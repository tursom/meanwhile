import {actions, available, bytes, catalog, decisions, presets, ruleList} from './policy-rules.js'

const path = '/admin/policy'

function scenario(ui, invalidate) {
  const {div,stack,field,input,select,muted} = ui
  const mode = select('试算方式',{impact:'仅看公开影响',release:'已上架发行物',sample:'模拟样例'})
  const action = select('试算动作',actions), panel = stack(), facts = div('policy-facts')
  const controls = new Map()
  const namespace = input('作者命名空间'), id = input('包名'), version = input('发行版本')
  const release = stack(catalog(ui,d => {
    namespace.value = d.namespace
    id.value = d.id
    version.value = d.version
    invalidate()
  }),field('作者',namespace),field('包名',id),field('版本',version),muted('公开判定 · 使用本站记录的事实'))
  function sample() {
    facts.replaceChildren()
    for (const [key,[name,type]] of available(action.value)) {
      if (!controls.has(key)) {
        const bool = type === 'bool'
        const control = input(name,bool ? {type:'checkbox',checked:key === 'actor.authenticated'} : {})
        controls.set(key,type === 'bytes' ? bytes(ui,name,8 << 20) : {
          node:control, read:() => bool ? control.checked : control.value
        })
      }
      facts.append(field(name,controls.get(key).node))
    }
  }
  action.onchange = sample
  mode.onchange = () => {
    panel.replaceChildren()
    if (mode.value === 'release') panel.append(release)
    if (mode.value === 'sample') {
      sample()
      panel.append(field('试算动作',action),muted('模拟事实仅计算 IR，不含宿主权限与审核检查。'),facts)
    }
  }
  const node = div('stack compact',mode,panel)
  node.oninput = invalidate
  return {node, read() {
    if (mode.value === 'release') {
      if (!namespace.value || !id.value || !version.value) throw new Error('请指定已上架发行物')
      return {release:{namespace:namespace.value,id:id.value,version:version.value}}
    }
    if (mode.value === 'impact') return {}
    return {action:action.value,facts:Object.fromEntries(available(action.value).map(([k]) => [k,controls.get(k).read()]))}
  }}
}

function results(ui, data) {
  const {el,div,stack,row,badge} = ui
  const {gained,lost,examples} = data.impact
  const visibility = value => value ? '公开' : '不可见'
  const change = r => `${visibility(r.before)} → ${visibility(r.after)}`
  const facts = r => el('details','',el('summary','','事实值'),el('pre','',JSON.stringify(r.facts,null,2)))
  function verdict(title,r) {
    return div('stack compact',row(title,badge(decisions[r.decision],r.decision === 'allow' ? 'ok' : 'alert'),
      el('code','',r.reason)),r.matches.map(m => el('code','',`${m.id} · ${decisions[m.decision]} · ${m.reason}`)))
  }
  const panel = stack(row(badge(`新增公开 ${gained}`,'ok'),badge(`失去公开资格 ${lost}`,lost ? 'alert' : '')))
  if (data.action) panel.append(div('stack compact',el('h3','',actions[data.action]),
    data.previous ? verdict('当前',data.previous) : change(data),verdict('草稿',data),facts(data)))
  if (examples.length) panel.append(el('details','',el('summary','',`受影响发行物 · 示例 ${examples.length}`),
    examples.map(r => div('entry stack compact',change(r),el('code','',`${r.facts['package.id']} @ ${r.facts['package.version']}`),
      verdict(data.policy ? '已生效' : '草稿',r),facts(r)))))
  panel.append(el('code','hash',`策略摘要 · ${data.digest}`))
  return panel
}

export async function policy(ui) {
  if (!ui.admin()) return
  const {api,main,el,div,stack,row,strip,muted,badge,button,field,notify} = ui
  const root = stack(muted('正在读取站点策略…'))
  main.append(root)
  let current
  try { current = await api(path) }
  catch (error) {
    root.replaceChildren(el('p','danger',error.message),button('重新载入','refresh-cw',() => ui.navigate('policy')))
    return
  }
  if (!root.isConnected) return
  let draft, advanced, generation = 0
  const editor = stack(), output = stack(), title = row()
  const raw = Object.assign(el('textarea','mono'),{rows:24,spellcheck:false})
  const test = scenario(ui,invalidate)
  function invalidate() {
    generation++
    output.replaceChildren()
  }
  raw.oninput = invalidate
  function render() {
    invalidate()
    title.replaceChildren(el('h1','','站点策略'),badge(`当前修订 #${current.revision}`,'ok'))
    if (advanced) {
      const pretty = JSON.stringify(draft,null,2)
      raw.value = new TextEncoder().encode(pretty).length > 60000 ? JSON.stringify(draft) : pretty
      editor.replaceChildren(strip(el('h2','','高级 IR'),button('校验并返回表单','check',() => preview(true))),
        field('策略 JSON',raw))
    } else {
      const update = rules => { draft = {...draft,rules}; render() }
      editor.replaceChildren(strip(el('code','',`${draft.id} · ${draft.version}`),
        button('高级 IR','file-text',() => { advanced = true; render() })),presets(ui,draft.rules,update),
      ruleList(ui,draft.rules,update))
    }
  }
  function reset(data) {
    current = data
    draft = data.policy
    advanced = false
    render()
  }
  async function preview(back=false) {
    invalidate()
    const seq = generation
    const source = advanced ? raw.value : JSON.stringify(draft)
    try {
      // Parse one complete document, but preserve duplicate keys and numeric
      // literals until the backend has checked the original JSON.
      const candidate = JSON.parse(source)
      const extra = back ? {} : test.read()
      const attributes = JSON.stringify(extra).slice(1,-1)
      const body = advanced ? `{"policy":${source}${attributes && ',' + attributes}}` : {...extra,policy:candidate}
      output.append(muted('正在预演…'))
      const data = await api(path + '/preview',body)
      if (seq !== generation || !root.isConnected) return
      if (data.revision !== current.revision) throw new Error(`线上已更新到修订 #${data.revision}，请保留草稿并重新载入`)
      if (back) {
        draft = candidate
        advanced = false
        render()
        notify('校验通过，已返回表单')
        return
      }
      async function activate() {
        if (seq !== generation || !root.isConnected || !ui.admin()) return
        const always = candidate.rules.filter(r => r.when === true).map(r => r.id)
        const warning = always.length ? `\n无条件规则：${always.join('、')}` : ''
        const {gained,lost} = data.impact
        if (!confirm(`确认替换修订 #${data.revision}？新增公开 ${gained}，失去公开资格 ${lost}。${warning}`)) return
        root.inert = true
        try {
          const saved = await api(path,{expected_revision:data.revision,policy:candidate},'PUT')
          if (!root.isConnected) return
          reset(saved)
          output.append(el('h3','',`已激活修订 #${saved.revision}`),results(ui,saved))
        } catch (error) {
          invalidate()
          output.append(el('p','danger',error.message + '。请重新核对线上修订。'))
        } finally { root.inert = false }
      }
      output.replaceChildren(results(ui,data))
      if (data.digest !== current.digest) output.append(button('激活策略','shield-check',activate,'primary'))
      else output.append(muted('与当前策略相同'))
    } catch (error) {
      if (seq === generation) {
        output.replaceChildren(el('p','danger',error.message))
        output.scrollIntoView({block:'nearest'})
      }
    }
  }
  const panel = el('aside','sheet stack',el('h2','','影响预演'),
    muted('本页草稿 · 预演不改变线上状态。同步仅供试算。'),test.node,button('预演影响','search',() => preview(),'primary'),output)
  const jump = button('前往预演','arrow-right',() => panel.scrollIntoView(),'policy-jump')
  root.replaceChildren(strip(title,row(jump,button('重新载入','refresh-cw',() => {
    if (confirm('放弃本页草稿并读取当前策略？')) ui.navigate('policy')
  }))),div('columns',editor,panel))
  reset(current)
}
