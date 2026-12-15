export function community(ui) {
  const {api, el, div, stack, row, strip, muted, badge, field, input, button, tool, icon, form,
    dialog, modal, notify, run, main, empty, date, coord, admin, navigate, openRelease} = ui
  const request = (url, body) => api('/community' + url, body)
  const member = () => admin() || ui.account?.scope === 'owner'
  const handle = ns => ns ? '@' + ns : '站点管理员'
  const authorLink = ns => ns ? button(handle(ns), null, () => author(ns), 'link') : badge(handle(ns))
  const releaseLink = d => button(coord(d), null, () => openRelease(d), 'link mono')
  const area = (maxLength, value='', required=true) => Object.assign(el('textarea', ''),
    {maxLength, value, required, rows: 4})
  const states = {pending:'待审核', visible:'已发布', hidden:'已隐藏'}
  let nextAuthor

  function author(namespace) {
    nextAuthor = namespace
    navigate('community')
  }

  function tabs(choices, current, choose) {
    return div('row community-tabs', Object.entries(choices).map(([key, [name, glyph]]) => {
      const tab = button(name, glyph, () => choose(key))
      tab.setAttribute('aria-pressed', key === current)
      return tab
    }))
  }

  // Keep each async result inside the section that requested it, even after navigation.
  async function pages(container, url, render, message, first) {
    const list = div('community-list'), more = row()
    container.replaceChildren(list, more)
    let index = 0
    async function load(cursor = '') {
      const data = await request(url + cursor)
      if (!cursor) {
        if (!data.items.length) list.append(empty(message))
        first?.(data.items[0])
      }
      for (const item of data.items) list.append(render(item, ++index))
      const separator = url.includes('?') ? '&' : '?'
      const next = data.next_before ? 'before=' + data.next_before : data.next_offset && 'offset=' + data.next_offset
      more.replaceChildren(...(next ? [button('加载更多', 'plus', () => load(separator + next))] : []))
    }
    await load()
  }

  function metrics(data) {
    return div('row community-metrics',
      row(icon('download'), `${data.downloads} 下载`), row(icon('bookmark'), `${data.favorites} 收藏`),
      row(icon('star'), data.score == null ? '暂无评分' : `${data.score} 分 · ${data.reviews} 人`))
  }

  function releaseEntry(item, rank) {
    const d = item.release
    return div('community-resource entry', rank ? div('community-rank', String(rank).padStart(2, '0')) :
      div('glyph ' + (d.kind === 'bundle' ? 't2' : 't3'), icon(d.kind === 'bundle' ? 'layers' : 'package')),
    div('grow stack compact',
      row(button(d.title || d.id, null, () => openRelease(d), 'link community-title'), badge(d.version),
        d.kind === 'bundle' && badge('整合包'), item.unread && badge('新动态', 'ok')),
      row(authorLink(d.namespace), el('code', 'muted', d.id), muted(date(d.published_at))),
      d.description && div('clip muted', d.description),
      item.downloads != null && metrics(item)),
    tool('查看 ' + coord(d), 'arrow-right', () => openRelease(d)))
  }

  function packages(panel, view, namespace) {
    const url = `/packages?view=${view}` + (namespace ? '&namespace=' + namespace : '')
    const ranked = view === 'popular' || view === 'top'
    const labels = {favorites:'还没有收藏的资源包', subscriptions:'还没有订阅的资源包', top:'还没有评分'}
    return pages(panel, url, (item, index) => releaseEntry(item, ranked && index), labels[view] || '暂无可用资源包')
  }

  function identity(person) {
    return div('stack compact', row(person.display_name && el('strong', '', person.display_name),
      authorLink(person.namespace)), person.bio && el('p', 'text muted', person.bio))
  }

  function editProfile(me, refresh) {
    const name = input('显示名称', {maxLength:40, value:me.display_name})
    const bio = area(600, me.bio, false)
    dialog('编辑个人资料', form('stack', async () => {
      await request('/me', {display_name:name.value, bio:bio.value})
      modal.close()
      await refresh()
      notify('个人资料已保存')
    }, field('公开名称', name), field('公开简介', bio), button('保存', 'check', null, 'primary')))
  }

  function followButton(ns, following, refresh) {
    return button(following ? '取消关注' : '关注作者', following ? 'check' : 'user-plus', async () => {
      await request(`/authors/${ns}/follow`, {enabled:!following})
      await refresh()
    }, following ? '' : 'primary')
  }

  async function authorPage(panel, ns, refresh) {
    const person = await request('/authors/' + ns)
    const list = stack()
    panel.append(strip(row(el('h2', '', person.display_name || handle(ns)),
      person.display_name && muted(handle(ns)), badge(`${person.followers} 人关注`)),
    member() && (person.mine ? button('编辑个人资料', 'pencil', () => editProfile(person, refresh)) :
      followButton(ns, person.following, refresh))))
    if (person.bio) panel.append(el('p', 'text', person.bio))
    panel.append(el('h3', 'line', '作者作品'), list)
    await packages(list, 'latest', ns)
  }

  async function home() {
    const namespace = nextAuthor
    nextAuthor = null
    const root = div('community stack')
    main.replaceChildren(root)
    const me = member() ? await request('/me') : null
    if (!root.isConnected) return
    const views = {recommended:['推荐', 'sparkles'], popular:['下载榜', 'trophy'], top:['评分榜', 'star'],
      latest:['最近发布', 'history']}
    const feedTitle = unread => unread ? `动态 · ${unread}` : '动态'
    if (me) Object.assign(views, {feed:[feedTitle(me.unread), 'bell'],
      favorites:['收藏', 'bookmark'], subscriptions:['订阅', 'package'], following:['关注', 'users'],
      profile:['个人资料', 'user-round']})
    if (admin()) views.moderation = ['社区审核', 'shield-check']

    async function show(view, status='pending') {
      const panel = stack()
      const refresh = async () => {
        if (view === 'feed' || view === 'following') {
          views.feed[0] = feedTitle((await request('/me')).unread)
          if (!panel.isConnected) return
        }
        await show(view, status)
      }
      const search = input('作者命名空间', {required:true, maxLength:64, pattern:'[a-z][a-z0-9_]{0,63}'})
      root.replaceChildren(strip(el('h1', '', view === 'author' ? '作者主页' : '社区'),
        form('row community-search', () => author(search.value), search, button('查找作者', 'search'))),
      div('community-body', tabs(views, view, show), panel))
      if (view === 'author') return authorPage(panel, namespace, refresh)
      const tools = row(tool('刷新', 'refresh-cw', refresh)), content = stack()
      panel.append(strip(el('h2', '', views[view][0]), tools), content)
      if (view === 'profile') {
        const profile = await request('/me')
        tools.prepend(button('编辑个人资料', 'pencil', () => editProfile(profile, refresh)))
        content.append(identity(profile))
        if (profile.namespace) {
          const list = stack()
          content.append(el('h3', 'line', '我的作品'), list)
          await packages(list, 'latest', profile.namespace)
        }
      } else if (view === 'following') {
        await pages(content, '/following', person => div('entry', strip(identity(person),
          followButton(person.namespace, true, refresh))), '还没有关注的作者')
      } else if (view === 'feed') {
        await pages(content, '/feed', item => releaseEntry(item), '暂无订阅或关注更新', latest => {
          if (latest?.unread) tools.prepend(button('全部标为已读', 'check', async () => {
            await request('/feed/seen', {through:latest.id})
            await refresh()
          }))
        })
      } else if (view === 'moderation') {
        const list = stack()
        content.append(tabs({pending:['待审核', 'history'], visible:['已发布', 'check'], hidden:['已隐藏', 'x']},
          status, key => show(view, key)), list)
        await pages(list, '/moderation?status=' + status, item => postEntry(item, refresh), '暂无记录')
      } else await packages(content, view)
    }
    await show(namespace ? 'author' : 'recommended')
  }

  function moderate(item, refresh) {
    async function decide(status, reason='') {
      await request('/moderation/' + item.id, {updated:item.updated, status, reason})
      if (modal.open) modal.close()
      await refresh()
    }
    return row(item.status !== 'visible' && button(item.status === 'pending' ? '通过' : '恢复', 'check',
      () => decide('visible')), item.status !== 'hidden' && button('隐藏', 'x', () => {
      const reason = area(1000)
      dialog('隐藏内容', form('stack', () => decide('hidden', reason.value), field('原因', reason),
        button('确认隐藏', 'check', null, 'danger')))
    }, 'danger'))
  }

  function postEntry(item, refresh, reply) {
    const parent = item.parent
    return div('entry stack compact', item.release && releaseLink(item.release),
      strip(row(item.display_name && el('strong', '', item.display_name), authorLink(item.namespace),
        item.mine && badge('我'), item.status !== 'visible' && badge(states[item.status], 'alert'),
        item.stars && badge(`${item.stars} 分 · ${item.version}`, 'ok')), muted(date(item.updated))),
      parent && div('community-quote', row(badge('回复'), authorLink(parent.namespace),
        parent.status !== 'visible' && badge(states[parent.status], 'alert')), el('p', '', parent.text)),
      item.text && el('p', '', item.text),
      reply && !item.stars && !parent && item.status === 'visible' && row(button('回复', 'reply', () => reply(item), 'link')),
      admin() && moderate(item, refresh))
  }

  function compose(url, kind, refresh, review, parent) {
    const rating = kind === 'reviews'
    const stars = el('select', '', [5,4,3,2,1].map(n => new Option(`${n} 分`, n)))
    stars.value = String(review?.stars || 5)
    const text = area(2000, review?.text, !rating)
    const title = rating ? '评分与评价' : parent ? '回复 ' + handle(parent.namespace) : '发表评论'
    dialog(title, form('stack', async () => {
      const body = rating ? {stars:Number(stars.value)} : {parent:parent?.id}
      const result = await request(url + '/posts', {...body, text:text.value})
      modal.close()
      await refresh()
      notify(states[result.status])
    }, rating && field('评分', stars), parent && div('community-quote clip', parent.text),
    field(rating ? '评价（可选）' : '内容', text), button('提交', 'check', null, 'primary')))
  }

  function detail(d) {
    const section = div('community line stack')
    if (!d.installable) {
      section.append(muted('该版本已不可用，社区互动已关闭'))
      return section
    }
    const url = `/releases/${d.namespace}/${d.id}/${d.version}`
    const kinds = {comments:['版本评论', 'message-circle'], reviews:['包评价', 'star']}
    let kind = 'comments', generation = 0
    async function refresh() {
      const ticket = ++generation
      const data = await request(url)
      if (ticket !== generation) return
      const review = data.review
      const actions = row(), list = stack()
      function toggle(name, glyph, key, enabled) {
        const btn = button((enabled ? '取消' : '') + name, glyph, async () => {
          await request(url + '/mark', {kind:key, enabled:!enabled})
          await refresh()
        })
        btn.setAttribute('aria-pressed', enabled)
        return btn
      }
      if (member()) {
        actions.append(toggle('收藏', 'bookmark', 'favorite', data.favorite),
          toggle('订阅', 'bell', 'subscription', data.subscribed))
        if (review?.status === 'hidden') actions.append(badge('评价已隐藏', 'alert'))
        else actions.append(button(review ? '修改评价' : '写评价', 'star', () => {
          compose(url, 'reviews', () => { kind = 'reviews'; return refresh() }, review)
        }))
      }
      function show(key) {
        kind = key
        const posts = stack()
        const reply = parent => compose(url, key, refresh, null, parent)
        list.replaceChildren(strip(tabs(kinds, key, show), member() && key === 'comments' ?
          button('发表评论', 'pencil', () => reply()) : null), posts)
        return pages(posts, url + '/posts?kind=' + key, item => postEntry(item, refresh, member() && reply),
          key === 'reviews' ? '暂无评价' : '暂无评论')
      }
      section.replaceChildren(strip(el('h3', '', '社区'), row(muted(`本版本 ${data.version_downloads} 次下载`),
        tool('刷新', 'refresh-cw', refresh))), metrics(data), member() ? actions : muted('登录所有者账号后可参与互动'), list)
      await show(kind)
    }
    run(null, refresh)
    return section
  }

  return {home, detail, author}
}
