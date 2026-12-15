// Run against a build directory, without connecting to a management server.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright-core');

function fixture() {
  const errors = [];
  const calls = [];
  const sources = ['demo', 'community'].map((name) => ({ name, url: `https://${name}.invalid` }));
  const pkg = { namespace: 'alice', id: 'magic', version: '1.0.0', license: 'MIT', rating: 'teen', size: 300 };
  const lock = { profile_id: '组合 A', lock_id: 'a'.repeat(64) };
  const roots = ['alice/magic@1.0.0', 'alice/story@1.0.0'];
  const bundle = { ...pkg, kind: 'bundle', id: 'world' };
  const path = `/workshop/profiles/${encodeURIComponent(lock.profile_id)}`;
  const story = { id: 's', name: '故事', validation: { valid: true }, default_start: 'intro', data: { starts: { intro: {} } } };
  let items = [];
  let plan;
  function mock(endpoint, query, body) {
    calls.push({ endpoint, query, body });
    switch (endpoint) {
      case '/events': return {};
      case '/saves': return { saves: [], active_slot: null };
      case '/resources': return { validation: { valid: true }, resources: {}, manifests: {},
        packages: { magic: { version: '1.0.0', requires: { core: '1.0.0' } } } };
      case '/workshop/profiles': return { items, sources };
      case '/workshop/search': return query.source === 'demo' ? { items: [bundle], next_cursor: null }
        : query.cursor ? { items: [{ ...pkg, id: 'story' }], next_cursor: null }
        : { items: [{ ...pkg, description: '<em>纯文本</em>' }], next_cursor: 'a+b=' };
      case `${path}/updates`: {
        const [current, ...rest] = items[0].roots;
        const latest = current.replace('1.0.0', '2.0.0');
        return { items: current === latest ? [] : [{ current, latest }], roots: [latest, ...rest] };
      }
      case `${path}/export`: {
        const { source, roots, overrides, packages } = items[0];
        return { format: 'workshop.lock/1', source, roots, overrides, packages, registries: { demo: 'e'.repeat(64) } };
      }
      case '/workshop/import/preview':
        plan = { ...body.document, action: 'install', profile_id: body.profile_id, plan_id: `import-${items.some((p) => p.profile_id === body.profile_id) ? 'update' : 'new'}` };
        return plan;
      case '/workshop/plans':
        plan = { plan_id: `plan-${calls.length}`, source: 'community', roots, ...body,
          packages: [{ ...pkg, source: 'community', sha256: 'b'.repeat(64), cached: false }] };
        if (plan.roots.some((root) => root.startsWith('demo:'))) {
          plan.packages.push({ ...bundle, source: 'demo', sha256: 'd'.repeat(64), cached: true });
        }
        return plan;
      case `/workshop/plans/${plan?.plan_id}/apply`:
        items = plan.action === 'remove' ? [] : [{ profile_id: plan.profile_id, previous_lock_id: items[0]?.lock_id || null,
          overrides: plan.overrides, packages: plan.packages,
          source: plan.source, roots: plan.roots, lock_id: plan.roots[0] === roots[0] ? lock.lock_id : 'c'.repeat(64) }];
        return {};
      case '/workshop/bundles/preview': return { plan_id: 'bundle', version: body.version, raw: 'resources: []',
        requires: { magic: { namespace: 'alice', version: '1.0.0', sha256: 'b'.repeat(64) } } };
      case '/workshop/publish/bundle/confirm': return { status: 'pending' };
      case '/workshop/publish/preview': return { plan_id: 'publish', raw: '# 公开原文\nsecret: text', version: '1.0.0',
        requires: { core: { namespace: body.bindings?.core || body.namespace, version: '1.0.0', sha256: 'd'.repeat(64) } } };
      case '/workshop/publish/publish/confirm': return { status: 'pending' };
      case '/stories': return { items: [story] };
      case '/stories/s/form': return { templates: ['my.card'], controls: {}, questions: [] };
      case '/stories/s/casting': return { cards: {}, packages: {}, slots: {}, scenes: {} };
      case '/casting-presets': return { presets: {} };
      case '/stories/s/casting/preview': return { cast: {}, warnings: [], seed: 0, initial: body.inspect ? { world: {} } : undefined };
      case '/saves/new': return {};
      default: errors.push(`Unexpected endpoint: ${endpoint}`); return {};
    }
  }
  return { mock, errors, calls, lock, roots };
}
module.exports = fixture;

async function run() {
  const dist = path.resolve(process.argv[2] || path.join(__dirname, '../dist'));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(4000);
  const { mock, errors, calls, lock, roots } = fixture();
  const button = (name) => page.getByRole('button', { name, exact: true });
  const click = (name) => button(name).click();
  const dialog = page.getByRole('dialog');
  const last = (endpoint) => calls.findLast((call) => call.endpoint === endpoint);
  async function create(scope) {
    await page.getByLabel('新存档名称').fill('测试');
    await page.getByLabel('创角模板').selectOption('my.card');
    await page.locator('.casting > summary').click();
    if (scope.profile_id) {
      await page.locator('.initial-editor > summary').click();
      await page.getByLabel('全部补丁 JSON').fill('{"world":{"day":2}}');
      await click('加载开局数据');
      await button('关闭数据').waitFor();
      const inspections = calls.filter((call) => call.body?.inspect);
      assert.equal(inspections.length, 2);
      for (const { body } of inspections) {
        assert.equal(body.profile_id, scope.profile_id);
        assert.equal(body.lock_id, scope.lock_id);
      }
      await click('清空补丁');
      await click('恢复默认');
    }
    await click('预览阵容');
    await button('重新预览').waitFor();
    await click('创建并切换存档');
    await dialog.waitFor({ state: 'hidden' });
    assert.deepEqual(last('/stories').query, scope);
    assert.deepEqual(last('/stories/s/form').query, { ...scope, start: 'intro', player: 'my.card' });
    assert.deepEqual(last('/stories/s/casting').query, { ...scope, start: 'intro' });
    const input = { ...scope, start: 'intro', player: 'my.card', answers: {}, casting: {} };
    assert.deepEqual(last('/stories/s/casting/preview').body, input);
    assert.deepEqual(last('/saves/new').body, { ...input, name: '测试', story_id: 's', switch_to: true, seed: 0 });
  }
  try {
    page.on('pageerror', (ex) => errors.push(ex.message));
    await page.route('**/*', (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== 'https://admin.invalid') return route.abort();
      if (!url.pathname.startsWith('/api/v1/')) {
        return route.fulfill({ path: path.join(dist, url.pathname === '/' ? 'index.html' : url.pathname) });
      }
      const endpoint = url.pathname.slice('/api/v1'.length);
      const query = Object.fromEntries(url.searchParams);
      const body = req.postDataJSON();
      return route.fulfill({ json: mock(endpoint, query, body) });
    });
    await page.goto('https://admin.invalid');
    await click('创意工坊');
    await page.getByLabel('工坊源').selectOption('community');
    await page.getByLabel('组合 ID').fill(lock.profile_id);
    await page.getByLabel('搜索资源包').fill('故事 & 魔法');
    await click('搜索');
    await page.getByText('<em>纯文本</em>').waitFor();
    await click('加入根包');
    await click('加载更多');
    await click('加入根包');
    assert.deepEqual(last('/workshop/search').query, { source: 'community', q: '故事 & 魔法', cursor: 'a+b=' });
    await click('预览安装');
    await click('取消');
    assert.equal(calls.some((c) => c.endpoint.endsWith('/apply')), false);
    await page.route('**/workshop/plans/*/apply', (route) => route.fulfill({ status: 409, json: { detail: '计划已过期' } }), { times: 1 });
    await click('预览安装');
    await click('确认安装');
    await dialog.getByText(/计划已过期/).waitFor();
    assert.equal(await button('确认安装').isDisabled(), true);
    await click('返回');
    await click('预览安装');
    await click('确认安装');
    await button('组合开局').waitFor();
    assert.deepEqual(last('/workshop/plans').body, { action: 'install', profile_id: lock.profile_id, source: 'community', roots });
    assert.deepEqual(calls.find((c) => c.endpoint.endsWith('/apply')).body, {});
    assert.equal(await button('回滚').isDisabled(), true);
    const next = ['alice/magic@2.0.0', roots[1]];
    const editor = page.getByLabel(/全部目标根包/);
    assert.equal(await editor.inputValue(), roots.join('\n'));
    await editor.fill(next.join('\n'));
    await click('预览更新');
    await click('确认更新');
    await click('回滚');
    await button('确认回滚').waitFor();
    assert.deepEqual(calls.filter((c) => c.endpoint === '/workshop/plans').at(-2).body.roots, next);
    assert.deepEqual(last('/workshop/plans').body, { action: 'rollback', profile_id: lock.profile_id });
    await click('确认回滚');
    await click('组合开局');
    await create(lock);
    await click('开新档');
    await create({});
    await click('创意工坊');
    await page.getByText(lock.profile_id, { exact: true }).click();
    await click('发布整合包');
    await page.getByLabel('整合包 ID').fill('world');
    await page.getByLabel('整合包版本').fill('1.0.0');
    await page.getByLabel('作者命名空间').fill('alice');
    await page.getByLabel('许可证').fill('MIT');
    await page.getByLabel('公开简介').fill('合集');
    await click('发布预览');
    await dialog.getByText('整合包清单', { exact: true }).waitFor();
    await dialog.getByText('resources: []').waitFor();
    assert.deepEqual(last('/workshop/bundles/preview').body, { ...lock, source: 'community', namespace: 'alice',
      id: 'world', version: '1.0.0', license: 'MIT', rating: 'general', description: '合集' });
    assert.equal(last('/workshop/publish/bundle/confirm'), undefined);
    await click('确认发布');
    await dialog.waitFor({ state: 'hidden' });
    assert.deepEqual(last('/workshop/publish/bundle/confirm').body, {});
    await click('收起发布');
    await page.getByLabel('搜索源').selectOption('demo');
    await click('搜索');
    await page.getByText('整合包', { exact: true }).waitFor();
    await click('加入根包');
    const mixed = [...roots, 'demo:alice/world@1.0.0'];
    assert.equal(await editor.inputValue(), mixed.join('\n'));
    const overrides = page.getByLabel(/依赖源 ·/);
    await overrides.fill('core=demo\ncore=community');
    assert.equal(await button('预览更新').isDisabled(), true);
    await overrides.fill('core=demo');
    await click('预览更新');
    await dialog.getByText('来源 · demo').waitFor();
    await dialog.getByText('整合包', { exact: true }).waitFor();
    const install = { action: 'install', profile_id: lock.profile_id, source: 'community', roots: mixed, overrides: { core: 'demo' } };
    assert.deepEqual(last('/workshop/plans').body, install);
    await click('确认更新');
    await page.getByText(/跨源组合不能发布/).waitFor();
    assert.equal(await button('发布整合包').isDisabled(), true);
    assert.equal(await overrides.inputValue(), 'core=demo');
    await page.setViewportSize({ width: 390, height: 844 });
    const profilePath = `/workshop/profiles/${encodeURIComponent(lock.profile_id)}`;
    const before = last('/workshop/plans');
    await editor.fill('alice/draft@1.0.0');
    await overrides.fill('');
    await click('检查更新');
    await page.getByText(`${roots[0]} → ${next[0]}`).waitFor();
    assert.deepEqual(last(`${profilePath}/updates`).query, { lock_id: lock.lock_id });
    assert.equal(last('/workshop/plans'), before);
    await click('预览建议更新');
    await button('确认更新').waitFor();
    assert.deepEqual(last('/workshop/plans').body, { ...install, roots: [...next, mixed[2]] });
    await click('取消');
    assert.equal(await editor.inputValue(), 'alice/draft@1.0.0');
    await click('预览建议更新');
    await click('确认更新');
    await click('检查更新');
    await page.getByText('当前组合已是最新版本').waitFor();
    const downloaded = page.waitForEvent('download');
    await click('导出锁文件');
    const file = await downloaded;
    const buffer = await require('node:fs/promises').readFile(await file.path());
    assert.deepEqual(last(`${profilePath}/export`).query, { lock_id: 'c'.repeat(64) });
    const document = JSON.parse(buffer);
    assert.equal(document.format, 'workshop.lock/1');
    assert.deepEqual(document.roots, [...next, mixed[2]]);
    await click('导入组合');
    await page.getByLabel('目标组合 ID').fill(lock.profile_id);
    await page.getByLabel('锁文件 JSON').fill('{');
    await click('预览导入');
    await page.getByText(/不是有效的 JSON/).waitFor();
    assert.equal(last('/workshop/import/preview'), undefined);
    await page.getByLabel('锁文件', { exact: true }).setInputFiles({ name: file.suggestedFilename(), mimeType: 'application/json', buffer });
    await click('预览导入');
    await dialog.getByText('当前根包').waitFor();
    await click('取消');
    assert.equal(last('/workshop/plans/import-update/apply'), undefined);
    await page.getByLabel('目标组合 ID').fill('新组合');
    await click('预览导入');
    await button('确认安装').waitFor();
    assert.deepEqual(last('/workshop/import/preview').body, { profile_id: '新组合', document });
    await click('确认安装');
    await page.getByText('组合 · 新组合').waitFor();
    assert.deepEqual(last('/workshop/plans/import-new/apply').body, {});
    assert.equal(await page.locator('.workshop').evaluate((el) => el.scrollWidth <= el.clientWidth), true);
    await click('卸载');
    await button('确认卸载').waitFor();
    assert.equal(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth), true);
    assert.deepEqual(last('/workshop/plans').body, { action: 'remove', profile_id: '新组合' });
    await click('确认卸载');
    await click('发布本地包');
    await page.getByLabel('本地资源包').selectOption('magic');
    await page.getByLabel('作者命名空间').fill('alice');
    await page.getByLabel('许可证').fill('MIT');
    await page.getByLabel('公开简介').fill('简介');
    await page.getByLabel('内容分级').selectOption('teen');
    await click('发布预览');
    await dialog.getByText('alice/core@1.0.0').waitFor();
    await click('取消');
    assert.equal(last('/workshop/publish/publish/confirm'), undefined);
    assert.equal(last('/workshop/publish/preview').body.bindings, undefined);
    await page.getByLabel('core@1.0.0').fill('bob');
    await click('发布预览');
    await dialog.getByText('bob/core@1.0.0').waitFor();
    await dialog.getByText(/secret: text/).waitFor();
    assert.deepEqual(last('/workshop/publish/preview').body, { source: 'demo', namespace: 'alice', id: 'magic',
      license: 'MIT', rating: 'teen', description: '简介', bindings: { core: 'bob' } });
    await click('确认发布');
    await page.getByText(/发布状态：pending/).waitFor();
    assert.deepEqual(last('/workshop/publish/publish/confirm').body, {});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
    console.log('Workshop browser workflow passed');
  } catch (ex) {
    console.error(errors, await page.locator('body').innerText());
    throw ex;
  } finally {
    await browser.close();
  }
}
if (require.main === module) run().catch((ex) => { console.error(ex); process.exitCode = 1; });
