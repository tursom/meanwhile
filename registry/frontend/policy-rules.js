export const actions = {upload:'人工投稿', sync_in:'同步入站', sync_out:'同步出站', publish:'公开发行'}
export const decisions = {deny:'拒绝', review:'待审', allow:'允许'}
const sync = ['sync_in','sync_out']
const fields = {
  'actor.authenticated':['已登录','bool',['upload']], 'peer.trusted':['可信伙伴','bool',sync],
  'peer.id':['对端 ID','text',sync], 'signature.trusted':['可信发行签名','bool'],
  'review.accepted':['本包审核获认可','bool'], 'dependencies.approved':['依赖全部通过','bool'],
  'site.listed':['已上架','bool'], 'package.id':['包 UUID','text'], 'package.version':['包版本','text'],
  'release.digest':['发行摘要','text'], 'release.bytes':['载荷大小','bytes']
}
export const available = action => Object.entries(fields).filter(([, [, , scope]]) => !scope || scope.includes(action))
const comparisons = {eq:'等于',ne:'不等于',gt:'大于',ge:'至少',lt:'小于',le:'至多'}
const groups = {and:'全部满足', or:'任一满足', not:'排除（均不满足）', always:'始终'}
const op = (op, ...args) => ({op,args})
const not = expr => op('not',expr)
const get = key => ({get:key})
const join = (operator, parts) => parts.reduceRight((right,left) => op(operator,left,right))

// Only decompile the exact shapes emitted by the form. In particular, don't
// flatten a mixed tree, split a multi-action rule, or normalize text in inputs.
function simple(rule) {
  if (rule.actions.length !== 1) return null
  let node = rule.when
  if (node === true) return {mode:'always', terms:[]}
  const mode = ['and','or','not'].includes(node.op) ? node.op : 'and'
  if (mode === 'not') node = node.args[0]
  const parts = []
  while (node.op === (mode === 'not' ? 'or' : mode)) {
    parts.push(node.args[0])
    node = node.args[1]
  }
  parts.push(node)
  const terms = []
  for (const part of parts) {
    if (part.get) terms.push({key:part.get})
    else if (Object.hasOwn(comparisons,part.op) && part.args[0].get) {
      const [{get:key},value] = part.args
      if (!(Number.isSafeInteger(value) || (typeof value === 'string' && value && !/[\r\n]/.test(value)))) return null
      terms.push({key,operator:part.op,value})
    } else return null
  }
  return {mode,terms}
}

export function bytes(ui, title, value) {
  const units = {B:1,KiB:1024,MiB:1048576}
  const unit = ui.select('单位',{B:'B',KiB:'KiB',MiB:'MiB'})
  unit.value = value && value % units.MiB === 0 ? 'MiB' : value && value % units.KiB === 0 ? 'KiB' : 'B'
  const amount = ui.input(title,{value:value / units[unit.value],inputMode:'numeric',pattern:'[0-9]+',required:true})
  return {node:ui.div('policy-bytes',amount,unit), read() {
    const n = Number(amount.value) * units[unit.value]
    if (!/^[0-9]+$/.test(amount.value) || !Number.isSafeInteger(n)) throw new Error('大小须为非负整数，且换算后不超过 2⁵³−1 字节')
    return n
  }}
}

export function catalog(ui, choose) {
  const {el,div,row,button,input,api,coord} = ui
  const q = input('搜索目录',{type:'search',maxLength:160}), list = div('stack compact'), more = row()
  let ticket = 0
  async function load(query, cursor='') {
    const seq = ++ticket
    const data = await api('/packages?' + new URLSearchParams({q:query,cursor,limit:8}))
    if (seq !== ticket) return
    if (!cursor) list.replaceChildren()
    for (const d of data.items) {
      list.append(div('stack compact',button(`${d.title} · ${coord(d)}`, 'package', () => {
        choose(d)
        panel.open = false
      },'link'),el('code','hash',`${d.package_id} · ${d.release_digest}`)))
    }
    if (!list.children.length) list.append(ui.muted('没有匹配的公开发行物'))
    more.replaceChildren()
    if (data.next_cursor) more.append(button('更多版本','plus',() => load(query,data.next_cursor)))
  }
  const search = () => load(q.value)
  q.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); ui.run(null,search) } }
  const panel = el('details','',el('summary','','从目录选择'),div('stack compact',
    row(div('grow',q),button('搜索','search',search)),list,more))
  panel.ontoggle = () => { if (panel.open && !list.children.length) ui.run(null,search) }
  return panel
}

export function ruleList(ui, rules, update) {
  const {el,div,row,strip,muted,badge,field,input,select,button,tool,form,dialog,modal} = ui
  function edit(index, parsed) {
    if (index >= 64) throw new Error('最多 64 条规则')
    const rule = rules[index]
    const code = (name,value) => input(name,{required:true,maxLength:96,value:value || '',pattern:'[A-Za-z0-9_][A-Za-z0-9_.\\-]{0,95}'})
    const id = code('规则 ID',rule?.id), reason = code('原因码',rule?.reason)
    const action = select('动作',actions), decision = select('结果',decisions), mode = select('条件组合',groups)
    action.value = rule?.actions[0] || 'upload'
    decision.value = rule?.decision || 'deny'
    mode.value = parsed?.mode || 'and'
    const list = div('stack compact'), readers = new Map()
    function add(term={}) {
      const key = select('条件字段',Object.fromEntries(available(action.value).map(([k,[label]]) => [k,label])))
      if (term.key) key.value = term.key
      const line = div('policy-term'), controls = div('policy-values'), picker = div('')
      function render({operator, value}={}) {
        const kind = fields[key.value][1]
        picker.replaceChildren()
        if (kind === 'bool') {
          controls.replaceChildren(muted('为真'))
          readers.set(line,() => get(key.value))
          return
        }
        const cmp = select('比较方式',kind === 'bytes' ? comparisons : {eq:'等于',ne:'不等于'})
        cmp.value = operator || 'eq'
        const text = input('比较值',{value:value ?? '',required:true})
        const size = kind === 'bytes' && bytes(ui,'比较值',value ?? 0)
        controls.replaceChildren(cmp,size ? size.node : text)
        const prop = {'package.id':'package_id','package.version':'version','release.digest':'release_digest'}[key.value]
        if (prop) picker.append(catalog(ui,d => { text.value = d[prop] }))
        readers.set(line,() => op(cmp.value,get(key.value),size ? size.read() : text.value))
      }
      key.onchange = () => render()
      line.append(key,controls,tool('移除条件','x',() => { readers.delete(line); line.remove() }),picker)
      list.append(line)
      render(term)
    }
    const conditions = div('stack compact',list,row(button('添加条件','plus',() => add())))
    mode.onchange = () => {
      conditions.hidden = mode.value === 'always'
      if (conditions.hidden) list.replaceChildren()
      else if (!readers.size) add()
      else list.replaceChildren(...readers.keys())
    }
    function restrict() {
      const review = decision.querySelector('[value=review]')
      review.disabled = !['upload','sync_in'].includes(action.value)
      if (review.disabled && decision.value === 'review') decision.value = 'deny'
    }
    action.onchange = () => {
      restrict()
      readers.clear()
      list.replaceChildren()
      mode.value = 'and'
      mode.onchange()
    }
    restrict()
    parsed?.terms.forEach(add)
    mode.onchange()
    dialog(rule ? '编辑规则' : '添加规则',form('stack',() => {
      if (rules.some((r,i) => i !== index && r.id === id.value)) throw new Error('规则 ID 重复')
      let when = true
      if (mode.value === 'always') {
        if (!confirm(`确认对${actions[action.value]}始终${decisions[decision.value]}？`)) return
      } else {
        if (!readers.size) throw new Error('条件组不能为空')
        if (readers.size > 16) throw new Error('条件过多，表达式深度上限为 16')
        const parts = [...readers.values()].map(read => read())
        when = mode.value === 'not' ? not(join('or',parts)) : join(mode.value,parts)
      }
      const next = rules.slice()
      next[index] = {id:id.value,actions:[action.value],when,decision:decision.value,reason:reason.value}
      modal.close()
      update(next)
    },div('columns equal',field('规则 ID',id),field('原因码',reason),field('动作',action),field('结果',decision)),
    field('条件组合',mode),conditions,button('写入草稿','check',null,'primary')),true)
  }
  const list = div('list')
  rules.forEach((rule,index) => {
    const parsed = simple(rule)
    const label = rule.actions.map(a => actions[a]).join('、')
    const summary = parsed && parsed.terms.map(({key,operator,value}) => fields[key][0] +
      (operator ? ` ${comparisons[operator]} ${JSON.stringify(value)}${key === 'release.bytes' ? ' B' : ''}` : '')).join(' · ')
    list.append(div('entry stack compact',strip(row(el('strong','',label),badge(decisions[rule.decision],rule.decision === 'allow' ? 'ok' : 'alert'),
      el('code','',rule.id)),parsed ? row(tool('编辑 ' + rule.id,'pencil',() => edit(index,parsed)),
        tool('移除 ' + rule.id,'trash-2',() => {
          if (confirm(`从草稿移除规则 ${rule.id}？`)) update(rules.filter(r => r !== rule))
        })) : badge('高级规则 · 只读','alert')),
    parsed && el('p','',groups[parsed.mode],summary && '：' + summary),
    el('details','',el('summary','mono','原因：' + rule.reason + ' · IR'),el('pre','',JSON.stringify(rule,null,2)))))
  })
  return div('stack compact',strip(el('h2','',`规则 · ${rules.length}`),button('添加规则','plus',() => edit(rules.length))),
    muted('拒绝优先于待审，待审优先于允许。未命中时拒绝。'),list)
}

const templates = {submit:'投稿待审', signed:'仅收可信发行', publish:'审核后公开',
  partner:'可信站互同步', packages:'只收指定包', pause:'暂停同步'}

export function presets(ui, rules, update) {
  const {el,div,stack,row,field,select,button,muted,dialog,modal,form} = ui
  const choice = select('常用预设',templates)
  function configure() {
    const name = choice.value, options = stack(), diff = stack()
    const limit = bytes(ui,'单包上限',8 << 20)
    const direction = select('同步方向',{both:'入站与出站',sync_in:'仅入站',sync_out:'仅出站'})
    const scope = select('锁定范围',{'package.id':'整个包 · UUID','release.digest':'单次发行 · 摘要'})
    const ids = Object.assign(el('textarea','mono'),{rows:3})
    if (name === 'submit' || name === 'signed') {
      options.append(muted(name === 'submit' ? '已登录用户投稿进入待审区，超限拒绝。' :
        '投稿须有可信发行签名。未配置可信发行者的包将被拒绝。'),field('单包上限',limit.node))
    } else if (name === 'publish') options.append(muted('公开须已上架、本包审核获认可且依赖全部通过。'))
    else if (name === 'packages') {
      options.append(muted('仅收紧同步入站，不单独放行。空列表拒绝全部入站。'),field('锁定范围',scope),
        field('允许列表 · 每行一项',ids),catalog(ui,d => {
          ids.value = [ids.value.trim(),scope.value === 'package.id' ? d.package_id : d.release_digest].filter(Boolean).join('\n')
          diff.replaceChildren()
        }))
      scope.onchange = () => { ids.value = '' }
    } else {
      options.append(field('同步方向',direction))
      if (name === 'partner') options.append(muted('仅可信伙伴，入站须审核获认可，出站须已上架。'),
        field('进一步限定对端 ID · 每行一项，留空为全部可信伙伴',ids))
    }
    options.oninput = () => diff.replaceChildren()
    function plan() {
      const additions = []
      function add(action, id, when, decision='deny') {
        const base = id + '_' + action
        let key = base
        for (let n=2; rules.some(r => r.id === key); n++) key = base + '_' + n
        additions.push({id:key,actions:[action],when,decision,reason:id})
      }
      const values = [...new Set(ids.value.split('\n').map(v => v.trim()).filter(Boolean))]
      if (values.length > 64) throw new Error('列表最多 64 项')
      // Guard existing allows as well. A scope restriction never grants access.
      function restrict(action,key) {
        let parts = values.map(value => op('eq',get(key),value))
        while (parts.length > 1) {
          const pairs = []
          for (let i=0;i<parts.length;i+=2) pairs.push(parts[i+1] ? op('or',parts[i],parts[i+1]) : parts[i])
          parts = pairs
        }
        add(action,'outside_list',parts.length ? not(parts[0]) : true)
      }
      if (name === 'submit' || name === 'signed') {
        add('upload','over_site_limit',op('gt',get('release.bytes'),limit.read()))
        const auth = get('actor.authenticated')
        add('upload','login_required',not(auth))
        if (name === 'signed') {
          const signed = get('signature.trusted')
          add('upload','signature_required',not(signed))
          add('upload','trusted_release',op('and',auth,signed),'allow')
        } else add('upload','manual_review',auth,'review')
      } else if (name === 'publish') {
        const requirements = ['site.listed','review.accepted','dependencies.approved'].map(get)
        for (const expr of requirements) add('publish',expr.get + '_required',not(expr))
        add('publish','approved_closure',join('and',requirements),'allow')
      } else if (name === 'packages') restrict('sync_in',scope.value)
      else for (const action of direction.value === 'both' ? sync : [direction.value]) {
        if (name === 'pause') add(action,'paused',true)
        else {
          const trusted = get('peer.trusted'), checked = get(action === 'sync_in' ? 'review.accepted' : 'site.listed')
          add(action,'untrusted_peer',not(trusted))
          add(action,checked.get + '_required',not(checked))
          if (values.length) restrict(action,'peer.id')
          add(action,'trusted_peer',op('and',trusted,checked),'allow')
        }
      }
      const next = rules.concat(additions)
      if (next.length > 64) throw new Error('叠加后超过 64 条规则')
      diff.replaceChildren(el('h3','',`新增 ${additions.length} 条 · 原有 ${rules.length} 条全部保留`),
        ...additions.map(r => row(ui.badge(actions[r.actions[0]]),decisions[r.decision],el('code','',r.id))),
        el('details','',el('summary','','叠加后的完整规则'),el('pre','',JSON.stringify(next,null,2))),
        button('追加到草稿','plus',() => {
          if (additions.some(r => r.when === true) && !confirm('确定始终拒绝所选方向的同步？')) return
          modal.close()
          update(next)
        },'primary'))
    }
    dialog(templates[name],stack(form('stack',plan,options,button('查看变更','arrow-right')),diff))
  }
  return row(div('grow',choice),button('配置预设','blocks',configure))
}
