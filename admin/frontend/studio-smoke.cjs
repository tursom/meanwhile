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
    await page.getByLabel('工作台存档').selectOption('城市');
    await page.getByText(/第 0 步 · #/).waitFor();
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
