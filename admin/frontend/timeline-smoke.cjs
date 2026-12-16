// Run against Vite with playwright-core on NODE_PATH and CHROMIUM_PATH set. All API calls are mocked.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

const summary = id => ({ id, parent_id: id ? id - 1 : null, step: id, input: `输入 ${id}`, location: '河边',
  time_label: `时间 ${id}`, narration_preview: `摘要 ${id}`, tags: [], branches: [], is_head: id === 7 });
const node = id => ({ node: id, panel: [], snapshot: { step: id }, time_label: `时间 ${id}`, narration_plain: `正文 ${id}` });
const batch = (ids, next_cursor = null) => ({ nodes: ids.map(summary), node_count: 260, next_cursor });
const large = { name: 'large', active: true, active_branch: 'main', head_node: 7, head_detail: node(7),
  branches: [{ name: 'main', head: 7, active: true, step: 7 }], tags: [{ name: '旧', node: 2, step: 2 }],
  ...batch(Array.from({ length: 128 }, (_, i) => 132 + i), 'older+/=') };
const small = { ...large, name: 'small', active: false, ...batch([0, 1]), node_count: 2,
  head_node: 1, head_detail: node(1), branches: [{ name: 'main', head: 1, active: true, step: 1 }], tags: [] };

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [], calls = [];
  const expires_at = Math.floor(Date.now() / 1000) + 300;
  const button = name => page.getByRole('button', { name, exact: true });
  const click = name => button(name).click();
  const text = value => page.getByText(value, { exact: true }).first().waitFor();
  const search = page.getByLabel('搜索时间线');
  let stale = false, transient = false, fork;
  const delayed = Promise.withResolvers();
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/v1/**', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.slice(7);
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (path === '/auth/config') return reply({ mode: 'single', local: true, features: [] });
    if (path === '/auth/local') return reply({ token: 'test', expires_at });
    if (path === '/me') return reply({ credential_kind: 'session', login_method: 'local', expires_at });
    if (path === '/events') return reply({});
    if (path === '/resources') return reply({ manifests: {}, packages: {}, resources: {}, validation: { valid: true } });
    if (path === '/saves') return reply({ active_slot: 'large', saves: [large, small].map(({ name, active, active_branch }) =>
      ({ name, active, active_branch })) });
    if (path === '/saves/large') return reply(large);
    if (path === '/saves/small') return reply(small);
    if (path.endsWith('/studio')) return reply({ save: 'large', branch: 'main', version: 'v', node: 7, step: 7, panel: [],
      snapshot: { world: { day: 1 }, controlled_id: 'me', characters: {}, definitions: {} }, types: {}, turn_schema: {} });
    if (path.startsWith('/saves/large/nodes/')) return reply(node(Number(path.split('/').at(-1))));
    if (path === '/saves/large/diff') return reply({ diffs: [url.search] });
    if (path === '/saves/large/fork') { fork = req.postDataJSON(); return reply(large); }
    if (path === '/saves/large/timeline') {
      const params = Object.fromEntries(url.searchParams);
      calls.push(params);
      if (params.q === '慢') await delayed.promise;
      if (params.cursor && stale) return reply({ detail: '时间线游标已过期' }, 400);
      if (transient) { transient = false; return reply({ detail: '暂不可用' }, 503); }
      if (params.q) return reply(params.cursor ? batch([2]) : batch([], 'search'));
      if (params.ancestor === '0') return reply(batch([0]));
      if (params.ancestor === '2') return reply(batch([2, 1, 0]));
      if (params.limit === '1') return reply(batch([7], 'chain'));
      if (params.ancestor) return reply(params.cursor ? batch([1, 0]) : batch([7, 6], 'chain'));
      return reply(params.cursor ? batch([131, 130]) : batch([259, 258], 'older+/='));
    }
    errors.push(path);
    return reply({}, 404);
  });
  try {
    await page.goto(process.argv[2] || 'http://127.0.0.1:5173/');
    await click('存档');
    await text('正文 7');
    await text('故事线分支树 (260 节点)');
    const tree = page.locator('.dag-wrap');
    assert.equal(await tree.getByRole('button').count(), 128);
    assert.equal(await tree.locator('path').count(), 127);
    assert.deepEqual(calls, []);
    await click('下一页');
    await button('节点 #131').waitFor();
    assert.deepEqual(calls, [{ cursor: 'older+/=' }]);
    assert.equal(await tree.getByRole('button').count(), 2);
    await click('节点 #131');
    await text('正文 131');
    await click('节点对比');
    await page.waitForFunction(() => document.querySelector('[aria-label="左节点"]').value === '6');
    assert.deepEqual(calls.at(-1), { ancestor: '7', limit: '1' });
    await page.getByLabel('左节点').fill('131');
    await click('上一页');
    await page.getByLabel('右节点').fill('259');
    await click('对比状态差异');
    await text('?left=131&right=259');
    await click('类型浏览');
    assert.equal(await page.getByLabel('节点历史').inputValue(), '131');
    await click('剧情与数值面板');
    await page.getByLabel('节点 ID').fill('0');
    await click('查看节点');
    await text('正文 0');
    await click('展开 #0 的祖先');
    await button('节点 #0').waitFor();
    assert.deepEqual(calls.at(-1), { ancestor: '0' });
    await click('@旧 → #2');
    await text('正文 2');
    await click('从 #2 开分支');
    await page.getByPlaceholder('如 留在家').fill('支线');
    await click('创建分支');
    await text('正文 7');
    assert.deepEqual(fork, { branch: '支线', node_id: 2 });
    await click('展开 #7 的祖先');
    await button('节点 #7').waitFor();
    assert.deepEqual(calls.at(-1), { ancestor: '7' });
    await search.fill('雨 & 风');
    await text('本页无匹配，可继续下一页');
    await click('下一页');
    await button('节点 #2').waitFor();
    assert.deepEqual(calls.at(-1), { ancestor: '7', q: '雨 & 风', cursor: 'search' });
    await click('节点 #2');
    await click('展开 #2 的祖先');
    await button('节点 #1').waitFor();
    assert.deepEqual(calls.at(-1), { ancestor: '2' });
    assert.equal(await search.inputValue(), '');
    await click('全部分支');
    stale = true;
    await click('下一页');
    await click('重新加载首页');
    await button('节点 #259').waitFor();
    stale = false;
    const slow = page.waitForRequest(req => new URL(req.url()).searchParams.get('q') === '慢');
    await search.fill('慢');
    await slow;
    await page.locator('.sidebar-list button').filter({ hasText: 'small' }).click();
    await text('正文 1');
    delayed.resolve();
    await click('节点对比');
    assert.equal(await page.getByLabel('左节点').inputValue(), '0');
    assert.equal(await page.getByLabel('右节点').inputValue(), '1');
    assert.equal(await search.inputValue(), '');
    assert.equal(await button('下一页').count(), 0);
    assert.equal(await tree.getByRole('button').count(), 2);

    await click('世界工作台');
    transient = true;
    await page.locator('.st-tabs').getByText('时间线', { exact: true }).click();
    await click('重试');
    await text('摘要 7');
    assert.deepEqual(calls.at(-1), { ancestor: '7', limit: '15' });
    await click('下一页');
    await text('摘要 0');
    assert.deepEqual(calls.at(-1), { ancestor: '7', limit: '15', cursor: 'chain' });
    await page.locator('.at-history').last().getByText('查看正文').click();
    await text('正文 0');
    await click('上一页');
    await text('摘要 7');
    assert.deepEqual(calls.at(-1), { ancestor: '7', limit: '15' });
    await search.fill('雨');
    await text('本页无匹配，可继续下一页');
    await page.getByLabel('时间线范围').selectOption('all');
    await text('本页无匹配，可继续下一页');
    assert.deepEqual(calls.at(-1), { limit: '15', q: '雨' });
    await click('下一页');
    await text('摘要 2');
    assert.deepEqual(calls.at(-1), { limit: '15', q: '雨', cursor: 'search' });
    assert.deepEqual(errors, []);
    console.log('Timeline smoke passed');
  } catch (error) {
    console.error(errors, calls, (await page.locator('body').innerText()).slice(-600));
    throw error;
  } finally { await browser.close(); }
})();
