// Start Vite, then run with playwright-core on NODE_PATH and CHROMIUM_PATH set.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const failures = [], calls = [];
  const button = name => page.getByRole('button', { name, exact: true });
  const click = name => button(name).click();
  const fill = (name, value) => page.locator(`input[name="${name}"]`).fill(value);
  const savedTokens = () => page.evaluate(() => Object.values(sessionStorage));
  const screenshot = name => process.env.SMOKE_SCREENSHOTS && page.screenshot({ path: `${process.env.SMOKE_SCREENSHOTS}/${name}.png` });
  const password = ' a mock password ';
  const valid = { valid: true, errors: [] };
  const pkg = origin => ({ origin, raw: 'source', data: { resources: [], version: '1' } });
  const manifests = { base: pkg('builtin'), mine: pkg('player') };
  const users = [{ id: 'admin', role: 'admin', login: 'Admin', status: 'active' }];
  const tokens = [];
  let single = false, login = '', revision = 'v1', expired = false, author, studio = false;
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  page.on('pageerror', e => failures.push(e.message));
  page.on('dialog', d => d.accept());
  await page.addInitScript(() => {
    const original = window.fetch;
    window.events = [];
    window.fetch = (url, options) => {
      if (url !== '/api/v1/events') return original(url, options);
      const stream = new ReadableStream({ start(controller) {
        const event = { auth: options.headers.get('Authorization'), signal: options.signal,
          send: type => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ type })}\n\n`)) };
        window.events.push(event);
        options.signal.addEventListener('abort', () => controller.close());
        event.send('ready');
      } });
      return Promise.resolve(new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } }));
    };
  });
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), method = req.method(), path = new URL(req.url()).pathname.slice(7);
    const body = req.postDataJSON(), headers = req.headers();
    const reply = (json, status = 200) => route.fulfill({ json, status });
    calls.push([method, path, body]);
    try {
      if (path.startsWith('/auth/') && path !== '/auth/logout') {
        assert.equal(headers.authorization, undefined);
        if (path === '/auth/config') return reply({ mode: single ? 'single' : 'multi', local: single,
          registration: !single, features: single ? ['public_edit', 'workshop'] : [] });
        if (path === '/auth/local') { assert.ok(single); assert.deepEqual(body, {}); login = 'Admin'; }
        else if (path === '/auth/activate') { assert.deepEqual(body, { code: 'invite', password }); login = 'Bob'; }
        else { login = body.login; assert.deepEqual(body, { login, password }); }
        return reply({ token: `test-${login}`, expires_at });
      }
      assert.equal(headers.authorization, `Bearer test-${login}`);
      if (expired) return reply({}, 401);
      if (path === '/me') return reply({ login, display_name: login, user_id: login, deployment_id: 'server',
        role: login === 'Admin' ? 'admin' : 'user', credential_kind: 'session', credential_id: login,
        login_method: single ? 'local' : 'password', expires_at });
      if (path === '/auth/logout') { assert.deepEqual(body, {}); return reply({}); }
      if (path === '/me/password') { assert.deepEqual(body, { old_password: password, new_password: password }); return reply({}); }
      if (path === '/resources') return reply({ revision, manifests, validation: valid, packages: {}, resources: {}, references: {}, referenced_by: {} });
      if (path === '/resources/mine') {
        assert.equal(method, 'DELETE'); assert.equal(headers['if-match'], `"${revision}"`);
        delete manifests.mine; return reply({});
      }
      if (path === '/saves') return reply(studio ? { active_slot: 'demo', saves: [{ name: 'demo', active_branch: 'main' }] }
        : { active_slot: null, saves: [] });
      if (path === '/me/tokens' && method === 'GET') return reply({ items: tokens });
      if (path === '/me/tokens') {
        assert.deepEqual(body, { kind: 'manage', label: 'demo', confirm: true, ...(single ? {} : { password }), expires_at: body.expires_at });
        assert.ok(Number.isInteger(body.expires_at));
        tokens.push({ kind: body.kind, id: 'token', expires_at: body.expires_at, label: body.label });
        return reply({ id: 'token', token: 'once-only', expires_at: body.expires_at });
      }
      if (path === '/me/tokens/token' && method === 'DELETE') { tokens.pop(); return reply({}); }
      if (path === '/admin/users' && method === 'GET') return reply({ items: users });
      if (path === '/admin/users') {
        assert.deepEqual(body, { login: 'Bob' });
        users.push({ id: 'user', login: 'Bob', role: 'user', status: 'pending' });
        return reply({ id: 'user', code: 'invite' });
      }
      if (path === '/admin/users/user/activation') {
        if (method === 'DELETE') return reply({});
        assert.equal(method, 'POST'); return reply({ code: 'reissued' });
      }
      if (path === '/admin/users/user') {
        assert.equal(method, 'PATCH');
        assert.deepEqual(body, { status: users[1].status === 'active' ? 'disabled' : 'active' });
        users[1].status = body.status; return reply({});
      }
      if (path === '/stories') return reply({ revision, items: [{ id: 'story', name: '故事', validation: valid, data: { starts: { a: {} } }, default_start: 'a' }] });
      if (path.endsWith('/form')) return reply({ questions: [], templates: [], controls: {} });
      if (path.endsWith('/casting')) return reply({ slots: {}, cards: {}, packages: {}, scenes: {} });
      if (path === '/casting-presets') return reply({ presets: { saved: {} } });
      if (path.endsWith('/casting/preview')) {
        assert.equal(body.preset, 'saved'); assert.ok(!('casting' in body));
        return reply({ revision: 'preview-v3', preset_digest: 'sha', cast: {}, warnings: [], seed: 0 });
      }
      if (path === '/saves/new') {
        assert.equal(body.revision, 'preview-v3'); assert.equal(body.preset_digest, 'sha'); assert.equal(body.preset, 'saved');
        assert.equal(body.seed, 0); assert.ok(!('casting' in body)); return reply({});
      }
      if (path === '/saves/demo') return reply({ branches: [{ name: 'main', head: 1 }] });
      if (path.endsWith('/studio')) return reply({ save: 'demo', branch: 'main', version: 'v', node: 1, step: 1, panel: [],
        snapshot: { world: { day: 1 }, controlled_id: 'me', characters: {}, definitions: {} }, types: {}, turn_schema: {} });
      if (path.endsWith('/author/preview')) return reply({ version: 'v', approval: 'digest', text: '{"changes":[]}' });
      if (path.endsWith('/author/confirm')) {
        assert.equal(body.password, password); assert.equal(body.confirm, true); assert.ok(body.request_id);
        const { password: pass, confirm, ...original } = body;
        author = original; return reply({ confirmation: 'one' });
      }
      if (path.endsWith('/author/apply')) {
        const first = calls.filter(c => c[1] === path).length === 1;
        assert.deepEqual(body, first ? { ...author, confirmation: 'one' } : author);
        return first ? route.abort() : reply({ branch: 'main', node: 2 });
      }
      if (path.includes('/studio/receipts/')) return reply({ found: false });
      throw Error(`unexpected request ${method} ${path}`);
    } catch (e) { failures.push(e.message); return reply({}, 500); }
  });
  try {
    await page.goto(process.env.ADMIN_URL || 'http://127.0.0.1:5173/');
    await fill('login', 'Admin'); await fill('password', password); await click('登录并进入');
    await button('源清单').waitFor();
    assert.deepEqual(await savedTokens(), ['test-Admin']);
    assert.equal(await page.evaluate(() => localStorage.length), 0);
    const beforeReload = calls.length;
    await page.reload(); await button('源清单').waitFor();
    assert.equal(calls.filter(c => c[1] === '/auth/login').length, 1);
    assert.equal(calls.slice(beforeReload).find(c => c[1] !== '/auth/config')[1], '/me');
    assert.ok(await button('创意工坊').isDisabled());
    assert.equal(await page.evaluate(() => events.at(-1).auth), 'Bearer test-Admin');
    await click('源清单'); assert.ok(!await page.getByLabel('源清单', { exact: true }).isEditable()); await click('取消');
    await page.getByLabel('全部包').selectOption('mine'); await click('源清单');
    await page.getByLabel('源清单', { exact: true }).fill('draft');
    revision = 'v2'; await page.evaluate(() => events.at(-1).send('public_resources_changed'));
    await page.getByText('资源库已变化。', { exact: false }).waitFor();
    assert.equal(await page.getByLabel('源清单', { exact: true }).inputValue(), 'draft');
    assert.ok(await button('保存').isDisabled()); await click('取消'); await click('删除玩家包');
    await page.getByText('玩家包已删除').waitFor();
    await page.getByTitle('我的账号').click();
    await screenshot('account');
    await page.getByLabel('用途').selectOption('manage'); await fill('label', 'demo'); await fill('password', password);
    await fill('expires', '2035-01-01T00:00'); await page.getByRole('checkbox').check(); await click('签发令牌');
    await button('已保存').waitFor(); assert.equal(await page.getByLabel('一次性凭据').inputValue(), 'once-only');
    await click('已保存'); await click('撤销'); await button('撤销').waitFor({ state: 'hidden' });
    await click('账号管理'); await fill('login', 'Bob'); await click('邀请用户'); await click('已保存');
    await button('重发').waitFor(); assert.equal(await button('启用').count(), 0);
    await click('撤销邀请'); await click('重发'); await button('已保存').waitFor();
    assert.equal(await page.getByLabel('一次性凭据').inputValue(), 'reissued'); await click('已保存');
    users[1].status = 'active'; await page.evaluate(() => events.at(-1).send('changed'));
    await click('禁用'); await click('启用'); await button('禁用').waitFor(); await click('关闭');
    await click('存档'); await click('开新档'); await fillSave();
    async function fillSave() {
      await page.locator('#save-name').fill('test'); await page.locator('.casting > summary').click();
      await page.getByLabel('选角预设').selectOption('saved'); await click('加载'); await click('预览阵容'); await click('创建并切换存档');
      await page.getByRole('dialog').waitFor({ state: 'hidden' });
    }
    studio = true; await click('世界工作台'); await button('创世').waitFor();
    assert.ok(await button('AI 助手').isDisabled()); assert.ok(await button('维护').isDisabled());
    await click('创世'); await click('JSON');
    await page.getByLabel('原始草稿').fill('{"intent":"change","operations":[]}'); await click('应用到草稿'); await click('预演');
    await page.getByRole('checkbox').check(); await page.getByLabel('当前密码').fill(password); await click('应用设定');
    await click('核对回执'); await click('恢复原请求'); await page.getByText('提交成功 · 回执').waitFor();
    assert.equal(calls.filter(c => c[1].endsWith('/author/confirm')).length, 1);
    studio = false; await click('退出'); await button('登录并进入').waitFor();
    assert.ok(await page.evaluate(() => events.every(e => e.signal.aborted)));
    assert.deepEqual(await savedTokens(), []);
    await page.reload(); await click('激活账号');
    await fill('code', 'invite'); await fill('new_password', password); await click('激活账号并进入');
    await page.getByTitle('我的账号').click(); assert.equal(await button('账号管理').count(), 0);
    assert.deepEqual(await savedTokens(), ['test-Bob']);
    await click('修改密码'); await fill('password', password); await fill('new_password', password); await click('修改并退出');
    await button('登录并进入').waitFor();
    assert.deepEqual(await savedTokens(), []);
    await page.setViewportSize({ width: 375, height: 780 });
    await screenshot('mobile-login');
    await click('注册'); await fill('login', 'Jane'); await fill('new_password', password);
    assert.ok(await page.evaluate(() => document.body.scrollWidth <= innerWidth));
    await click('注册并进入');
    await button('源清单').waitFor();
    assert.deepEqual(await savedTokens(), ['test-Jane']);
    expired = true; await page.getByTitle('刷新资源库').click();
    await page.getByText('会话已失效', { exact: false }).waitFor();
    assert.ok(await page.evaluate(() => events.every(e => e.signal.aborted)));
    assert.deepEqual(await savedTokens(), []);
    expired = false;
    await fill('login', 'Admin'); await fill('password', password); await click('登录并进入');
    await button('源清单').waitFor();
    expired = true; await page.reload(); await button('登录并进入').waitFor();
    await page.getByText('会话已失效', { exact: false }).waitFor();
    assert.deepEqual(await savedTokens(), []);
    assert.equal(await page.evaluate(() => events.length), 0);
    single = true; expired = false; await page.reload(); await click('源清单');
    assert.deepEqual(await savedTokens(), []);
    assert.ok(await page.getByLabel('源清单', { exact: true }).isEditable()); await click('取消');
    assert.ok(await button('创意工坊').isEnabled());
    await page.getByTitle('我的账号').click();
    await page.getByLabel('用途').selectOption('manage'); await fill('label', 'demo');
    await fill('expires', '2035-01-01T00:00'); await page.getByRole('checkbox').check();
    assert.equal(await page.locator('input[type=password]').count(), 0);
    await screenshot('mobile-account');
    await click('签发令牌'); await click('已保存'); await click('关闭');
    await click('退出'); await button('本机登录').waitFor();
    assert.equal(calls.filter(c => c[1] === '/auth/local').length, 1);
    assert.deepEqual(failures, []);
    console.log('Multi-user browser smoke passed');
  } catch (e) {
    console.error(failures, calls.map(c => c[1]).slice(-8)); throw e;
  } finally { await browser.close(); }
})();
