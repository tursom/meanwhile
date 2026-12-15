import {accounts} from './accounts.js'
import {community} from './community.js'
import {policy} from './policy.js'
import {reviews} from './reviews.js'

const $ = id => document.getElementById(id)
const main = $('main'), modal = $('modal')
const ratings = {general: '全年龄', teen: '青少年', mature: '成人'}
const scopes = {admin: '站点管理员', owner: '所有者', publish: '发布', read: '只读'}
const statuses = {published: '已发布', blocked: '依赖异常', withdrawn: '已下架', pending: '待审核', rejected: '已驳回', invalid: '未通过校验'}
let secret = '', account, site, timer, page = 'browse'
const admin = () => account?.scope === 'admin'
const path = d => `/packages/${d.namespace}/${d.id}/versions/${d.version}`
const coord = d => `${d.namespace}/${d.id}@${d.version}`
const target = ({namespace, id, version}) => ({namespace, id, version})
const size = n => n < 1024 ? `${n} B` : `${(n/1024).toFixed(1)} KiB`
const date = s => new Date(s).toLocaleString('zh-CN', {hour12: false})

function el(tag, cls, ...children) {
  const node = document.createElement(tag)
  node.className = cls
  node.append(...children.flat().filter(child => child != null && child !== false))
  return node
}
const div = (cls, ...children) => el('div', cls, ...children)
const stack = (...children) => div('stack', ...children)
const row = (...children) => div('row', ...children)
const strip = (...children) => div('strip', ...children)
const muted = text => el('small', '', text)
const badge = (text, cls='') => el('span', 'badge ' + cls, text)
const status = d => badge(statuses[d.status], d.status === 'published' ? 'ok' : 'alert')
const icon = name => Object.assign(el('img', 'icon'), {src: `/icons/${name}.svg`, alt: ''})
const empty = text => div('empty', icon('package-open'), text)
const field = (title, control) => el('label', '', title, control)
const input = (placeholder, options={}) => Object.assign(el('input', ''), {placeholder, ariaLabel: placeholder, ...options})
const select = (title, choices) => Object.assign(el('select', '', Object.entries(choices).map(([v,t]) => new Option(t,v))), {ariaLabel:title})
const form = (cls, submit, ...content) => Object.assign(el('form', cls, content), {onsubmit: event => {
  event.preventDefault()
  run(event.submitter, submit)
}})

function button(label, glyph, action, cls='') {
  const btn = el('button', cls, glyph && icon(glyph), cls !== 'tool' && el('span','',label))
  btn.type = action ? 'button' : 'submit'
  btn.title = label
  if (action) btn.onclick = () => run(btn, action)
  return btn
}
const tool = (name, glyph, action) => button(name, glyph, action, 'tool')
const copy = text => tool('复制', 'copy', async () => {
  await navigator.clipboard.writeText(text)
  notify('已复制')
})
function notify(message) {
  const note = $('notice')
  ;(modal.open ? modal : document.body).append(note)
  note.textContent = message
  note.hidden = false
  clearTimeout(timer)
  timer = setTimeout(() => note.hidden = true, 4200)
}
async function run(btn, action) {
  if (btn) btn.disabled = true
  try { await action() } catch (error) { notify(error.message) }
  finally { if (btn) btn.disabled = false }
}
function dialog(title, content, wide=false) {
  document.body.append($('notice'))
  modal.className = wide ? 'wide' : ''
  modal.replaceChildren(stack(strip(el('h2','',title), tool('关闭','x', () => modal.close())), content))
  modal.showModal()
}

async function api(url, body, method=body ? 'POST' : 'GET', token=secret) {
  const headers = token ? {Authorization: `Bearer ${token}`} : {}
  if (body) headers['Content-Type'] = 'application/json'
  // Pre-encoded policy JSON must reach the server's duplicate-key validator intact.
  const response = await fetch('/v1' + url, {method, body: typeof body === 'string' ? body : JSON.stringify(body),
    headers, redirect:'error', credentials:'omit'})
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(data.detail || `HTTP ${response.status}`)
  }
  return url.endsWith('/manifest') ? response.blob() : response.json()
}

let identity, social
const selection = new Map()

async function signIn(token) {
  account = await api('/me', undefined, 'GET', token)
  secret = token
  modal.close()
  navigate('browse')
}

const ui = {api,el,div,stack,row,strip,muted,badge,field,input,select,button,tool,icon,form,dialog,modal,
  notify,run,main,empty,date,coord,path,admin,navigate,openRelease,signIn, get account(){return account},
  get site(){return site}}

function navigate(key) {
  $('notice').hidden = true
  page = key
  const views = {browse: ['资源目录','package',browse], community:['社区','blocks',() => social.home()]}
  if (account && account.scope !== 'read') {
    views.publish = ['发布','cloud-upload',publish]
    views.bundle = ['整合包','layers',bundle]
    views.mine = ['我的提交','history',mine]
  }
  if (admin() || account?.scope === 'owner') views.tokens = ['令牌','key-round',tokens]
  if (admin()) {
    views.review = ['审核','shield-check',moderate]
    views.policy = ['站点策略','file-text',() => policy(ui)]
  }
  $('nav').replaceChildren(...Object.entries(views).map(([id, [label,glyph]]) =>
    button(label, glyph, () => navigate(id), key === id ? 'current' : '')))
  $('account').replaceChildren(account ? button(account.namespace || scopes.admin, 'log-out', async () => {
    if (!confirm('退出当前账号？')) return
    try { await identity.logout() }
    finally {
      secret = ''; account = null; selection.clear()
      navigate('browse')
    }
  }) : button('登录','key-round',() => identity.login()))
  main.replaceChildren()
  if (site.private && !account) main.append(empty('私有工坊，请登录'))
  else run(null, views[key][2])
}

function metadata(d) {
  const pins = Object.entries(d.requires)
  return div('stack', el('code','',coord(d)), el('p','text',d.description),
    el('dl','',el('dt','','许可'), el('dd','',d.license), el('dt','','分级'),el('dd','',ratings[d.rating]),
      el('dt','','原文'),el('dd','',size(d.size)),el('dt','','发布时间'),el('dd','',d.published_at ? date(d.published_at) : '尚未发布')),
    d.tags.length > 0 && row(...d.tags.map(tag => badge(tag))),
    div('line stack compact', el('h3','',`直接依赖 · ${pins.length}`), pins.map(([id,pin]) =>
      el('details','', el('summary','mono', coord({...pin,id})), el('code','hash',pin.sha256)))),
    ...[['SHA-256',d.sha256], ['引擎摘要', d.digest], ['发行摘要',d.release_digest]].filter(([,v]) => v).map(([key, hash]) =>
      div('stack compact',strip(muted(key),copy(hash)),el('code','hash',hash))),reviews(ui,d,explain))
}

async function download(d) {
  const blob = await api(path(d) + '/manifest')
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = 'package.yaml'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 30000)
}
function explain(title, action) {
  const reason = Object.assign(el('textarea',''), {required:true, rows:4, maxLength:1000})
  dialog(title, form('stack', async () => {
    await action(reason.value)
    modal.close()
    notify('已提交')
  },field('原因',reason),button('确认','check',null,'primary')))
}
function withdraw(d, refresh) {
  return button('下架','trash-2', () => explain(`下架 ${coord(d)} 及阻止依赖下载`, async reason => {
    await api('/moderation/decisions', {action:'withdraw', ...target(d), reason})
    refresh()
  }), 'danger')
}
async function openRelease(d) {
  const section = stack(strip(button('资源目录','package',() => navigate('browse')),el('code','',coord(d))))
  main.replaceChildren(section)
  const release = await api(path(d))
  if (section.isConnected) section.append(detail(release,() => openRelease(release)))
}

function detail(d, refresh) {
  if (!d.id) return stack(status(d), muted(d.reason))
  const toggle = button(selection.get(d.id) === coord(d) ? '移出整合包' : '加入整合包', 'layers', () => {
    if (selection.get(d.id) === coord(d)) selection.delete(d.id)
    else selection.set(d.id, coord(d))
    toggle.querySelector('span').textContent = selection.has(d.id) ? '移出整合包' : '加入整合包'
    notify(`整合包已选 ${selection.size} 项`)
  })
  return stack(strip(el('h2','',d.title),status(d)), d.reason && el('p','danger',d.reason),
    strip(row(d.kind === 'bundle' && badge('整合包','ok'),muted('上传空间'),button('@' + d.namespace,null,() => social.author(d.namespace),'link')),
      row(tool('复制坐标','copy',async () => { await navigator.clipboard.writeText(coord(d)); notify('已复制坐标') }),
        tool('复制版本链接','arrow-right',async () => {
          await navigator.clipboard.writeText(location.origin + '/#' + coord(d)); notify('已复制版本链接')
        }))),
    row(d.installable && button('下载原文','download', () => download(d),'primary'),
      d.installable && button('查看原文','file-text',async () => {
        const raw = await (await api(path(d) + '/manifest')).text()
        dialog(coord(d),el('pre','',raw),true)
      }), account && tool('举报','flag', () => explain(`举报 ${coord(d)}`, reason => api('/reports',{...target(d),reason}))),
      d.installable && account && account.scope !== 'read' && toggle,
      admin() && d.status !== 'withdrawn' && withdraw(d,refresh)), metadata(d),social.detail(d))
}

function browse() {
  const q = input('搜索包名、简介、标签或上传空间', {type:'search', maxLength:160})
  const ns = input('上传空间',{maxLength:64}), tag = input('标签',{maxLength:48})
  const rating = select('分级',{'':'全部分级', ...ratings})
  const kind = select('类型',{'':'全部类型',package:'资源包',bundle:'整合包'})
  const list = div('list'), panel = el('aside','sheet'), count = muted(''), more = div('row')
  let seq = 0, selected, query, cursor
  async function search(append=false) {
    const ticket = ++seq
    if (!append) {
      query = new URLSearchParams()
      for (const [key, control] of Object.entries({q,namespace:ns,tag,rating,kind})) {
        if (control.value.trim()) query.set(key,control.value.trim())
      }
    }
    const data = await api(`/packages?${query}&cursor=${append ? cursor : ''}`)
    if (ticket !== seq) return
    if (!append) { list.replaceChildren(); panel.replaceChildren(); selected = null }
    for (const d of data.items) {
      const pick = (scroll=true) => {
        selected?.classList.remove('selected')
        selected = item
        item.classList.add('selected')
        panel.replaceChildren(detail(d, () => search()))
        if (scroll) panel.scrollIntoView({block:'nearest'})
      }
      const item = button(coord(d), null, pick, 'item')
      const shade = [...d.id].reduce((n,c) => n + c.charCodeAt(0),0) % 5
      item.replaceChildren(div('glyph t' + shade,icon(d.kind === 'bundle' ? 'layers' : d.title !== d.id ? 'book-open' : d.id.includes('human') ? 'blocks' : 'package')),
        div('grow stack compact', row(el('strong','',d.title),badge(d.version),d.kind === 'bundle' && badge('整合包','ok'),!d.installable && status(d)),
          el('code','muted',`${d.namespace}/${d.id}`), d.description && div('clip',d.description),
          row(muted(d.license),muted('·'),muted(ratings[d.rating]),...d.tags.slice(0,3).map(t => badge(t)))),
        el('small','size',size(d.size)))
      list.append(item)
      if (!selected) pick(false)
    }
    cursor = data.next_cursor
    count.textContent = `${list.children.length} 个版本${cursor ? ' · 还有更多' : ''}`
    if (!list.children.length) list.append(empty(query.size ? '没有匹配的资源包' : '还没有发布的资源包'))
    more.replaceChildren(...(cursor ? [button('加载更多','plus', () => search(true))] : []))
  }
  const filters = form('filters', () => search(),div('finder',icon('search'),q),ns,tag,kind,rating,button('搜索','search',null,'primary'))
  rating.onchange = kind.onchange = () => filters.requestSubmit()
  const clear = tool('重置筛选','refresh-cw', () => { filters.reset(); return search() })
  main.append(stack(strip(el('h1','','资源目录'),account && account.scope !== 'read' ?
    button('发布资源包','cloud-upload', () => navigate('publish')) : badge(site.private ? '私有站点' : '公开站点','ok')),
    filters, div('columns',stack(strip(el('h3','','最近发布'),row(count,clear)),list,more),panel)))
  return search()
}

async function binding(id, version) {
  const picker = select(id, {'':'选择来源'})
  picker.required = true
  const pins = new Map(), hash = el('code','hash'), more = div('row')
  let cursor = ''
  async function load() {
    const data = await api(`/packages?id=${id}&version=${version}&cursor=${cursor}`)
    for (const d of data.items.filter(item => item.installable)) {
      pins.set(d.namespace, {namespace:d.namespace, version, sha256:d.sha256})
      picker.add(new Option(`${d.namespace} · ${d.sha256.slice(0,12)}…`,d.namespace))
    }
    cursor = data.next_cursor
    more.replaceChildren(...(cursor ? [button('更多来源','plus',load)] : []))
    if (!pins.size && !cursor) hash.textContent = '没有可用版本，请先发布依赖'
  }
  picker.onchange = () => hash.textContent = pins.get(picker.value)?.sha256 || ''
  await load()
  return {id, element:stack(field(`${id}@${version}`,picker),hash,more), value:() => pins.get(picker.value)}
}

async function preview(meta, draft, fixedPins) {
  const bindings = []
  for (const [id, version] of Object.entries(meta.requires)) {
    const pin = fixedPins?.get(id)
    bindings.push(pin ? {id, value:() => pin, element:stack(el('strong','',coord({...pin,id})),el('code','hash',pin.sha256))}
      : await binding(id,version))
  }
  const bytes = new TextEncoder().encode(draft.raw)
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))
  const hash = Array.from(digest, b => b.toString(16).padStart(2,'0')).join('')
  const previous = (await api(`/packages?namespace=${draft.namespace}&id=${meta.id}&limit=1`)).items[0]
  const source = stack(el('h3','','本次原文'),el('pre','',draft.raw))
  if (previous?.installable) {
    const raw = await (await api(path(previous) + '/manifest')).text()
    source.className = 'columns equal'
    source.replaceChildren(stack(el('h3','',`上次发布 ${previous.version}`),el('pre','',raw)),
      stack(el('h3','',`本次原文 ${meta.version}`),el('pre','',draft.raw)))
  }
  const agree = input('确认公开', {type:'checkbox',required:true})
  const attestations = Object.assign(el('textarea','mono'),{rows:3,placeholder:'[]'})
  let submission
  const panel = form('stack', async () => {
    if (!submission) {
      const values = JSON.parse(attestations.value.trim() || '[]')
      if (!Array.isArray(values)) throw new Error('随稿声明应为 JSON 数组')
      submission = {...draft, requires:Object.fromEntries(bindings.map(b => [b.id,b.value()])),attestations:values}
      panel.querySelectorAll('select,input,textarea').forEach(control => control.disabled = true)
    }
    const result = await api('/submissions',submission)
    if (draft.kind === 'bundle') selection.clear()
    modal.close()
    navigate('mine')
    notify(statuses[result.status])
  }, el('code','',coord({...meta, namespace:draft.namespace})),
  row(badge(draft.license), badge(ratings[draft.rating]), muted(size(bytes.length))),
  el('p','text',draft.description),el('code','hash',`SHA-256 · ${hash}`),source,
  bindings.map(b => b.element),field('随稿签名声明 · 可选，公开 JSON 数组，不含私钥',attestations),
  field('我有权发布此包，并确认公开完整原文（包括注释、隐藏资料和剧情谜底）', agree),
  muted(`请求 ${draft.request_id}`),button(site.require_review ? '提交审核' : '确认发布','cloud-upload',null,'primary'))
  dialog('核对发布内容',panel,true)
}

function publish(isBundle=false) {
  const bundleIds = new Map()
  const namespace = input('作者命名空间',{required:true,pattern:'[a-z][a-z0-9_]{0,63}',value:account.namespace || '',readOnly:!admin()})
  const file = input('package.yaml',{type:'file',required:!isBundle,accept:'.yaml,.yml'})
  const license = input('例如 CC-BY-4.0',{required:true,maxLength:128})
  const rating = select('分级',ratings)
  const description = Object.assign(el('textarea',''),{rows:4,maxLength:4000})
  const id = input('整合包 ID',{required:true,pattern:'[a-z][a-z0-9_]{0,63}'})
  const version = input('整合包版本',{required:true,value:'1.0.0',maxLength:64})
  const roots = Object.assign(el('textarea','mono'),{rows:5,required:true,placeholder:'alice/magic@1.0.0',
    value:[...selection.values()].join('\n')})
  main.append(form('stack',async () => {
    const fields = {namespace:namespace.value, license:license.value, rating:rating.value,
      description:description.value, request_id:crypto.randomUUID()}
    if (isBundle) {
      const pins = new Map()
      const dependency_ids = {}
      const lines = roots.value.split('\n').map(s => s.trim()).filter(Boolean)
      if (!lines.length || lines.length > 63) throw new Error('请选择 1 到 63 个根包')
      for (const line of lines) {
        const key = parseCoordinate(line)
        if (!key || key.id === id.value || pins.has(key.id)) throw new Error(`坐标无效或包名冲突：${line}`)
        const d = await api(path(key))
        if (!d.installable) throw new Error(`${line} 不可用`)
        dependency_ids[key.id] = d.package_id
        pins.set(key.id,{namespace:d.namespace,version:d.version,sha256:d.sha256})
      }
      const name = id.value
      const slot = `${fields.namespace}/${name}`
      if (!bundleIds.has(slot)) {
        const previous = (await api(`/packages?namespace=${fields.namespace}&id=${name}&limit=1`)).items[0]
        if (previous && previous.kind !== 'bundle') throw new Error('该名称已用于普通资源包')
        bundleIds.set(slot, previous?.package_id || crypto.randomUUID())
      }
      const meta = {format:'meanwhile.package/2',package_id:bundleIds.get(slot),id:name,version:version.value,
        dependency_ids,requires:Object.fromEntries([...pins].map(([k,v]) => [k,v.version])),resources:[]}
      if (page === 'bundle') await preview(meta,{...fields,kind:'bundle',raw:JSON.stringify(meta,null,2)},pins)
      return
    }
    const source = file.files[0]
    if (source.size > 2*1024*1024) throw new Error('原文超过 2 MiB')
    const raw = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await source.arrayBuffer())
    const draft = {...fields,raw}
    const meta = await api('/submissions/inspect',{namespace:draft.namespace, raw})
    if (page === 'publish') await preview(meta,draft)
  },el('h1','',isBundle ? '发布整合包' : '发布资源包'),
  isBundle && div('columns equal',field('整合包 ID',id),field('版本',version)),
  div('columns equal',field('上传空间',namespace),isBundle ? field('根包坐标 · 每行一项',roots) : field('清单原文 · UTF-8',file),
    field('许可',license),field('分级',rating)),field('无剧透简介',description),
  strip(muted(`目标站点 ${site.site_id}`),button(isBundle ? '预览整合包' : '上传并预览','arrow-right',null,'primary'))))
}

function bundle() { publish(true) }

function parseCoordinate(value) {
  const m = /^([a-z][a-z0-9_]{0,63})\/([a-z][a-z0-9_]{0,63})@(\d+\.\d+\.\d+)$/.exec(value)
  return m && {namespace:m[1],id:m[2],version:m[3]}
}

function paged(title,url,render,limit=20) {
  const list = div(''), more = div('row')
  async function load(before='') {
    const {items} = await api(url + (before ? '?before=' + before : ''))
    if (!items.length && !before) list.append(empty('暂无记录'))
    list.append(...items.map(render))
    more.replaceChildren(...(items.length === limit ? [button('更早的记录','plus', () => load(items.at(-1).submission_id || items.at(-1).id))] : []))
  }
  run(null,load)
  return stack(strip(el('h2','',title),tool('刷新','refresh-cw', () => navigate(page))),list,more)
}
function mine() {
  main.append(paged('我的提交','/submissions',item => div('entry stack compact',
    strip(row(status(item),el('strong','',item.release ? coord(item.release) : '校验失败')), muted(date(item.created))),
    item.reason && el('p','danger',item.reason),row(el('code','',item.request_id),copy(item.request_id)),
    item.release && el('details','',el('summary','','发布信息'),metadata(item.release)))))
}

function tokens() {
  const ns = input('作者命名空间',{required:true,pattern:'[a-z][a-z0-9_]{0,63}',value:account.namespace || '',readOnly:!admin()})
  const scope = select('权限',{publish:'发布',read:'只读',...(admin()?{owner:'所有者'}:{})})
  const days = input('有效天数',{required:true,type:'number',min:1,max:365,value:30})
  const create = form('stack',async () => {
    const data = await api('/tokens',{namespace:ns.value, scope:scope.value, days:Number(days.value)})
    navigate('tokens')
    dialog('新令牌 · 仅显示一次',stack(el('code','',data.token),copy(data.token)))
  },el('h2','','签发令牌'),field('上传空间',ns),field('权限',scope),field('有效天数',days),button('签发','plus',null,'primary'))
  const list = paged('访问令牌','/tokens',t => div('entry stack compact',
    strip(row(el('strong','',t.namespace),badge(scopes[t.scope]),muted(`#${t.id}`)),
      t.revoked ? muted('已撤销') : tool('撤销','trash-2',async () => {
        if (!confirm(`撤销 ${t.namespace} 的令牌 #${t.id}？`)) return
        await api(`/tokens/${t.id}`,undefined,'DELETE')
        if (account.token_id === t.id) { account = null; secret = ''; navigate('browse') }
        else navigate('tokens')
      })),muted(`到期 ${date(t.expires*1000)}`)),50)
  main.append(div('columns',list,create))
}

async function reviewDraft(submission_id) {
  const item = await api(`/moderation/submissions/${submission_id}`)
  async function decide(action,reason) {
    await api('/moderation/decisions',{submission_id,action,reason})
    modal.close()
    navigate('review')
  }
  dialog(`审核 #${submission_id}`,stack(muted(`上传账号 #${item.user}`),metadata(item.release),el('pre','',item.raw),
    strip(button('驳回','x', () => explain('驳回原因',reason => decide('reject',reason)),'danger'),
      button('批准发布','check', () => decide('approve'),'primary'))),true)
}
async function rereview(id) {
  const item = await api(`/moderation/rereviews/${id}`)
  dialog('复审发行物',stack(metadata(item.release),el('pre','',item.raw),
    strip(withdraw(item.release,() => navigate('review')),button('复审通过并重新签署','check',() =>
      explain('复审依据',async reason => {
        await api('/moderation/decisions',{action:'rereview',...target(item.release),target:item.fingerprint,reason})
        navigate('review')
      }),'primary'))),true)
}
async function moderate() {
  const pending = div(''), reports = div('')
  main.append(stack(div('columns equal',stack(strip(el('h2','','待审核'),tool('刷新','refresh-cw', () => navigate('review'))),pending),
    stack(el('h2','','未处理举报'),reports)),paged('操作记录','/moderation/audit',log => div('entry stack compact',
    strip(row(badge(log.action),el('code','',log.target)),muted(`账号 #${log.user} · ${date(log.created)}`)),log.reason),50)))
  const queue = await api('/moderation/queue')
  for (const item of queue.rereviews) pending.append(div('entry stack compact',
    strip(el('strong','',coord(item.release)),button('复审','shield-check',() => rereview(item.release_id))),badge('审核已失效','alert')))
  if (!queue.submissions.length && !queue.rereviews.length) pending.append(empty('暂无待审稿件'))
  for (const item of queue.submissions) pending.append(div('entry stack compact',
    strip(el('strong','',coord(item.release)),button('审阅','file-text',() => reviewDraft(item.submission_id))),muted(date(item.created))))
  if (!queue.reports.length) reports.append(empty('暂无举报'))
  for (const {release:d,report_id,reason} of queue.reports) reports.append(div('entry stack compact',
    row(el('strong','',coord(d)),status(d)),el('p','',reason),row(d.status !== 'withdrawn' && withdraw(d,() => navigate('review')),
      button('结案','check', () => explain('处理结果',async reason => {
        await api('/moderation/decisions',{action:'resolve',report_id,reason})
        navigate('review')
      })))))
}

run(null, async () => {
  site = await api('/info')
  identity = accounts(ui)
  social = community(ui)
  $('site').append(muted('Meanwhile Workshop'), muted(site.require_review ? '审核后发布' : '直接发布'), el('code','',site.site_id))
  if (!await identity.resume()) navigate(page)
  const linked = parseCoordinate(location.hash.slice(1))
  if (linked && (!site.private || account)) await openRelease(linked)
})
