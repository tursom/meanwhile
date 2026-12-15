export function accounts(ui) {
  const {api, el, stack, row, muted, field, input, button, form, dialog, modal, notify, signIn} = ui
  let session = false

  // The shared API intentionally omits cookies. Only the OIDC handshake needs one.
  async function oidc(action, body) {
    const response = await fetch(`/v1/accounts/oidc/${action}`, {
      method: 'POST', credentials: 'same-origin', redirect: 'error', cache: 'no-store',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    })
    const data = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`)
    return data
  }

  async function accept({token}) {
    try {
      await signIn(token)
      session = true
    } catch (error) {
      await api('/accounts/logout', {}, 'POST', token).catch(() => {})
      throw error
    }
  }

  async function login() {
    const options = await api('/accounts/options', undefined, 'GET', '').catch(() => null)
    const site = typeof ui.site === 'function' ? ui.site() : ui.site
    const modes = row(), panel = stack()
    let busy = false

    function show(mode) {
      if (busy) return
      const signup = mode === 'register', paste = mode === 'token'
      const title = signup ? '注册并登录' : '登录'
      const name = input('作者命名空间', {required: true, autocomplete: 'username', maxLength: 64,
        pattern: '[a-z][a-z0-9_]{0,63}', title: '小写字母开头，只含小写字母、数字和下划线'})
      const password = input(paste ? '访问令牌' : '密码', {type: 'password', required: true,
        autocomplete: paste ? 'off' : signup ? 'new-password' : 'current-password'})
      const repeat = input('确认密码', {type: 'password', required: true, autocomplete: 'new-password'})
      const clear = () => { password.value = repeat.value = '' }
      async function submit() {
        if (busy) return
        if (signup && password.value !== repeat.value) return notify('两次输入的密码不一致')
        busy = true
        try {
          const value = password.value
          clear()
          if (paste) {
            await signIn(value.trim())
            session = false
          } else {
            await accept(await api(`/accounts/${mode}`, {namespace: name.value, password: value}, 'POST', ''))
          }
        } finally { busy = false }
      }
      async function start() {
        if (busy || (signup && !name.reportValidity())) return
        busy = true
        clear()
        try {
          const {url} = await oidc('start', signup ? {namespace: name.value} : {})
          if (new URL(url).protocol !== 'https:') throw new Error('第三方登录地址无效')
          location.assign(url)
        } finally { busy = false }
      }
      const tab = (key, label, icon) => {
        const control = button(label, icon, () => show(key), mode === key ? 'primary' : '')
        control.setAttribute('aria-pressed', String(mode === key))
        return control
      }
      modes.replaceChildren(tab('token', '访问令牌', 'key-round'), tab('login', '密码登录', 'shield-check'))
      if (options?.open_signup) modes.append(tab('register', '注册', 'plus'))
      const content = form('stack', submit,
        !paste && field('作者命名空间', name),
        signup && muted('小写字母开头，可含数字和下划线，最多 64 个字符。'),
        field(paste ? '站点令牌' : '密码', password),
        signup && muted('12 至 256 个字符'), signup && field('确认密码', repeat),
        button(title, 'arrow-right', null, 'primary'))
      panel.replaceChildren(content)
      if (options?.oidc) panel.append(button(signup ? '仅用命名空间和第三方账号注册' : '第三方登录', 'shield-check', start))
      if (!options) panel.append(muted('暂时无法获取本站注册和第三方登录配置。'))
      ;(paste ? password : name).focus()
    }

    dialog('登录工坊', stack(modes, panel, muted(`站点 ${site.site_id}`)))
    modal.addEventListener('close', () => panel.replaceChildren(), {once: true})
    show('token')
  }

  async function resume() {
    const params = new URLSearchParams(location.hash.slice(1))
    if (!params.has('code') && !params.has('error')) return false
    history.replaceState(history.state, '', location.pathname + location.search)
    try {
      if (params.has('error')) throw new Error('第三方登录已取消或未获授权。')
      if (params.getAll('code').length !== 1 || params.getAll('state').length !== 1 || params.getAll('iss').length > 1)
        throw new Error('第三方登录回调无效。')
      await accept(await oidc('callback', {code: params.get('code'), state: params.get('state'), iss: params.get('iss')}))
      return true
    } catch (error) {
      dialog('第三方登录未完成', stack(el('p', 'danger', error.message), button('返回登录', 'key-round', login)))
      return false
    }
  }

  async function logout() {
    if (!session) return
    session = false
    try { await api('/accounts/logout', {}) }
    catch {
      // The caller clears page credentials and hides any existing notice on navigation.
      setTimeout(() => notify('已退出本页，未能确认服务器撤销会话。'), 0)
    }
  }

  return {login, resume, logout}
}
