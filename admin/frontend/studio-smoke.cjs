const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('response', (r) => {
    if (r.status() >= 400) errors.push(`${r.status()} ${r.url()}`);
  });
  const button = (name) => page.getByRole('button', { name, exact: true });
  const click = (name) => button(name).click();
  const capture = async (name) => {
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}.png` });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  };
  try {
    await page.addInitScript(() => Object.defineProperty(crypto, 'randomUUID', { value: undefined }));
    await page.goto(process.argv[2]);
    await click('校验与导出');
    await click('读取并校验');
    await button('下载 JSON').waitFor();
    await page.getByRole('dialog').getByLabel('关闭').click();
    await click('世界工作台');
    await page.getByLabel('玩家输入').waitFor();
    await capture('desktop');
    for (const title of [
      '地图',
      '关系',
      '世界图',
      '视角',
      '时间线',
      '操作',
      '模拟',
      'AI 助手',
      '查询',
      'JSON',
      '维护',
    ]) {
      await page.locator('.st-tabs').getByText(title, { exact: true }).click();
      if (title === '地图') await capture('atlas');
    }
    await click('剧情');
    await page.getByLabel('玩家输入').fill('等一下');
    await page.getByLabel('回合正文').fill('雨声渐歇。');
    await page.getByTitle('撤销草稿修改').click();
    assert.equal(await page.getByLabel('回合正文').inputValue(), '');
    await page.getByTitle('重做').click();
    await click('JSON');
    const raw = page.getByLabel('原始草稿');
    const summary = '水晶在雨中亮起。';
    const event = { summary, participants: ['traveler'], witnesses: ['keeper'], perspectives: { keeper: '以为是灯光的反射。' } };
    await raw.fill(JSON.stringify({ ...JSON.parse(await raw.inputValue()), graph: { events: { glow: event } } }));
    await click('应用到草稿');
    const leaf = page.locator('.mi-leaf').filter({ hasText: summary });
    await leaf.getByTitle('草稿已更改').waitFor();
    await click('剧情');
    await click('预演');
    await click('继续编辑');
    await click('预演');
    await page.route(
      '**/branches/main/turns',
      async (route) => {
        assert.equal((await route.fetch()).status(), 200);
        await route.abort();
      },
      { times: 1 },
    );
    await click('提交回合');
    await click('核对回执');
    await page.getByText(/第 1 步 · #/).waitFor();
    await click('世界图');
    const search = page.getByLabel('搜索世界大纲');
    for (const query of ['事件', '水晶', 'keeper', 'event:glow']) {
      await search.fill(query);
      assert.equal(await leaf.count(), 1);
    }
    await search.clear();
    await leaf.click();
    assert.equal(await page.getByLabel('图中心').inputValue(), 'event:glow');
    await page.locator('.mi-record').getByText(/以为是灯光的反射/).waitFor();
    await capture('event');
    await page.locator('.mi-link[title="keeper"]').click();
    assert.equal(await page.getByLabel('图中心').inputValue(), 'character:keeper');
    await page.getByLabel('图中心').selectOption('event:glow');
    assert.equal(await leaf.getAttribute('aria-pressed'), 'true');
    await click('重新生成');
    await page.getByLabel('重新生成到新分支').fill('重写');
    assert.equal(await page.getByLabel('玩家输入').inputValue(), '等一下');
    await page.getByLabel('回合正文').fill('风也停了。');
    await click('预演');
    await click('提交回合');
    await page.getByText(/第 1 步 · #/).waitFor();
    assert.equal(await page.getByLabel('工作台分支').inputValue(), '重写');
    await click('创世');
    await click('JSON');
    await page
      .getByLabel('原始草稿')
      .fill(
        JSON.stringify({
          intent: '试验',
          operations: [{ op: 'status', target: 'world', id: 'sun', label: '放晴' }],
        }),
      );
    await click('应用到草稿');
    await click('预演');
    assert.equal(await button('应用设定').isDisabled(), true);
    await page.getByRole('dialog').getByRole('checkbox').check();
    await click('应用设定');
    await page.getByText(/第 2 步 · #/).waitFor();
    await page.getByLabel('工作台分支').selectOption('main');
    await page.getByText(/第 1 步 · #/).waitFor();
    await click('导演');
    await page.getByLabel('工作台存档').selectOption('矿区');
    await page.getByText(/第 0 步 · #/).waitFor();
    const graphResult = page.waitForResponse(r => r.url().includes('/studio/graph?') && r.ok());
    await click('世界图');
    const topology = await (await graphResult).json();
    const center = page.getByLabel('图中心');
    const fixtures = topology.vertices.filter(v => v.type === 'core.Facility');
    assert.ok(fixtures.length > 0);
    await center.selectOption(fixtures[0].ref);
    await page.locator('.mi-leaf[aria-pressed=true]').waitFor();
    await page.locator('.mi-link').filter({ hasText: '所属场景' }).click();
    assert.equal(await center.inputValue(), `scene:${fixtures[0].path[1]}`);
    await search.fill('pilbara.BasaltSeal');
    await page.locator('.mi-leaf').filter({ hasText: 'basalt_seal' }).click();
    assert.equal(await center.inputValue(), 'node:basalt_seal');
    await page.getByLabel('玄武岩封印完整度 · 赋值').fill('65');
    await click('写入草稿 · 玄武岩封印完整度');
    await capture('properties');
    await click('JSON');
    assert.deepEqual(JSON.parse(await raw.inputValue()).graph, { property_edits: { 'node:basalt_seal': { integrity: 65 } } });
    await click('撤回 · 玄武岩封印完整度');
    assert.equal(JSON.parse(await raw.inputValue()).graph, undefined);
    await page.getByTitle('撤销草稿修改').click();
    await page.getByTitle('撤销草稿修改').click();
    await page.locator('.st-footer').getByText('未修改').waitFor();
    await page.getByLabel('工作台存档').selectOption('钟声');
    await page.locator('.mi-leaf').getByText('chime', { exact: true }).waitFor();
    await click('视角');
    await page.getByText('chime.Listen', { exact: false }).first().waitFor();
    assert.equal(await page.locator('.st-outline, .st-inspector').count(), 0);
    await capture('projection');
    await click('剧情');
    await page.getByLabel('工作台存档').selectOption('城市');
    await page.locator('.mi-heading').getByText('潮汐', { exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await capture('mobile');
    await page.getByTitle('世界大纲').click();
    await page.locator('.st-outline').waitFor();
    await page.getByTitle('属性检查器').click();
    await page.locator('.st-inspector').waitFor();
    await capture('mobile-inspector');
    assert.deepEqual(errors, []);
    console.log('Studio browser workflow passed');
  } catch (e) {
    console.error(errors, (await page.locator('body').innerText()).slice(-600));
    throw e;
  } finally {
    await browser.close();
  }
}
run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
