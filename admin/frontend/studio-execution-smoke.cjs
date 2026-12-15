// Run against the frontend dev server. All API traffic is intercepted, including writes.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(6000);
  const button = name => page.getByRole('button', { name, exact: true });
  const click = name => button(name).click();
  const input = page.getByLabel('玩家输入');
  const dialog = page.getByRole('dialog');
  const errors = [], checks = [], posts = [], receipts = [], turns = [];
  let node = 1, execution = true, blocked = false, failure = 0, found = false;
  const version = () => String(node).padStart(16, '0');
  const branch = 'main';
  const base = '/saves/demo/branches/main';
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/v1/**', async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice('/api/v1'.length);
    const ok = json => route.fulfill({ json });
    if (path === '/events') return route.fulfill({ status: 204 });
    if (path === '/resources') return ok(null);
    if (path === '/saves') return ok({ active_slot: 'demo', saves: [{ name: 'demo', active_branch: branch }] });
    if (path === '/saves/demo') return ok({ branches: [{ name: branch, head: node }] });
    if (path === base + '/studio') return ok({ save: 'demo', branch, node, step: node, version: version(),
      snapshot: { controlled_id: 'me', characters: { me: {} }, world: { day: 1 } },
      catalog: { format: 'studio/1', operations: { assistant: { enabled: true, modes: ['full'],
        ...(execution ? { execution: true } : { maxInstruction: 4096 }) } } },
      rendered: `公开正文 ${node}`, panel: [], turn_schema: { properties: {} }, types: {}, queries: [] });
    if (path === base + '/assist') {
      const body = req.postDataJSON();
      checks.push(body);
      if (!execution) return ok({ version: version(), draft: { ...body.draft, narration: '普通候选' } });
      if (blocked) return ok({ version: version(), status: 'blocked', detail: '私有原因' });
      return ok({ version: version(), status: 'requires_execution', intent: body.draft });
    }
    if (!execution && path === base + '/studio/preview') {
      return ok({ version: version(), player_rendered: '普通预演', rendered: '导演预演', diff: [], report: {} });
    }
    if (!execution && path === base + '/turns') {
      turns.push(req.postDataJSON());
      return ok({ branch, node: ++node, rendered: '导演回执' });
    }
    if (path === base + '/turn-executions') {
      posts.push(req.postData());
      if (failure === -1) return route.abort();
      if (failure) return route.fulfill({ status: failure, json: { detail: '内部错误' } });
      node++;
      return ok({ branch, node, rendered: `导演回执 ${node}`, version: version() });
    }
    if (path.startsWith(base + '/studio/receipts/')) {
      receipts.push(path.split('/').at(-1));
      return ok(found ? { found, branch, node: ++node } : { found });
    }
    errors.push(`${req.method} ${path}`);
    return route.abort();
  });
  try {
    await page.goto(process.argv[2]);
    await click('世界工作台');
    await input.waitFor();
    for (const name of ['预演', '重新生成', '发送并生成草稿']) assert.equal(await button(name).count(), 0);
    assert.equal(await page.getByLabel('回合正文').count(), 0);
    const plan = { input: '  推门\n看看', actions: [{ id: 'a', type: 'demo.Open' }] };
    const edit = async draft => {
      await click('JSON');
      await page.getByLabel('原始草稿').fill(JSON.stringify(draft));
      await click('应用到草稿');
      await click('AI 助手');
      await click('检查行动');
    };
    await edit({ ...plan, narration: '保留正文', graph: { events: { hello: {} } } });
    await page.getByText(/草稿已保留/).waitFor();
    assert.equal(checks.length, 0);
    await click('JSON');
    assert.match(await page.getByLabel('原始草稿').inputValue(), /保留正文/);
    await edit({ ...plan, narration: '' });
    await dialog.getByText(/费用/).waitFor();
    assert.match(await dialog.innerText(), /demo.Open/);
    const intent = { ...plan, minutes: 0 };
    assert.deepEqual(checks[0], { version: version(), mode: 'full', execution: true, draft: intent });
    await click('继续编辑');
    assert.equal(posts.length, 0);
    blocked = true;
    await click('检查行动');
    await page.getByText(/行动受阻/).waitFor();
    assert.equal(await dialog.count(), 0);
    assert.doesNotMatch(await page.locator('body').textContent(), /私有原因/);
    blocked = false;
    // A late check cannot approve a draft that changed while it was in flight.
    await click('剧情');
    const pending = Promise.withResolvers();
    await page.route('**/branches/main/assist', route => pending.resolve(route), { times: 1 });
    await click('检查行动');
    const late = await pending.promise;
    await input.fill('修改后的输入');
    await late.fulfill({ json: { version: version(), status: 'requires_execution', intent } });
    await page.getByTitle('撤销草稿修改').click();
    assert.equal(await input.inputValue(), plan.input);
    assert.equal(await dialog.count(), 0);
    await click('检查行动');
    const original = version();
    failure = -1;
    await button('确认执行并发布').evaluate(b => { b.click(); b.click(); });
    await button('核对回执').waitFor();
    assert.equal(posts.length, 1);
    assert.equal(await button('恢复原请求').count(), 0);
    const { request_id } = JSON.parse(posts[0]);
    assert.ok(request_id);
    assert.deepEqual(JSON.parse(posts[0]), { request_id, version: original, intent });
    await click('核对回执');
    await button('恢复原请求').waitFor();
    assert.deepEqual(receipts, [request_id]);
    failure = 0;
    await click('恢复原请求');
    await page.getByText('第 2 步 · #2').waitFor();
    assert.deepEqual(posts, [posts[0], posts[0]]);
    assert.match(await page.locator('.st-receipt').textContent(), /导演回执 2/);
    assert.equal(await input.inputValue(), '');

    await click('游戏');
    await page.setViewportSize({ width: 390, height: 844 });
    await input.fill('继续');
    failure = 409;
    await click('检查行动');
    await click('确认执行并发布');
    await page.getByText(/未能发布/).waitFor();
    assert.equal(await input.inputValue(), '继续');
    assert.doesNotMatch(await page.locator('body').textContent(), /内部错误|导演回执/);
    failure = 503;
    found = true;
    await click('检查行动');
    await click('确认执行并发布');
    await click('核对回执');
    await page.getByText('公开正文 3').waitFor();
    assert.equal(receipts[1], JSON.parse(posts[3]).request_id);
    assert.equal(posts.length, 4);
    failure = 0;
    await input.fill('停下来');
    await click('检查行动');
    await dialog.getByText('停下来').waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await click('确认执行并发布');
    await page.getByText('公开正文 4').waitFor();
    assert.doesNotMatch(await page.locator('body').textContent(), /导演回执|内部错误/);
    assert.equal(posts.length, 5);

    execution = false;
    await page.getByTitle('重新读取工作台').click();
    await input.fill('普通回合');
    await click('发送并生成草稿');
    await page.getByText('草稿已生成，待预演。').waitFor();
    assert.equal(Object.hasOwn(checks.at(-1), 'execution'), false);
    assert.equal(await button('预演').isEnabled(), true);
    await click('预演');
    await dialog.getByText('普通预演').waitFor();
    await click('提交回合');
    await page.getByText('公开正文 5').waitFor();
    assert.deepEqual(turns.map(body => body.turn), [{ input: '普通回合', narration: '普通候选', minutes: 0 }]);
    assert.equal(posts.length, 5);
    assert.deepEqual(errors, []);
    console.log('Studio execution and legacy assistant workflows passed');
  } catch (error) {
    console.error(errors, (await page.locator('body').innerText()).slice(-650));
    throw error;
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
