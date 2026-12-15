// Run through MixedImports.test_browser with WORKSHOP_IMPORT_DIST pointing at a Vite build.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright-core');
const fixture = require('./workshop-smoke.cjs');

async function run() {
  const [, , server, document, manifest] = process.argv;
  const dist = path.resolve(process.env.WORKSHOP_IMPORT_DIST);
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const { mock, errors } = fixture();
  const previews = [];
  const click = (name) => page.getByRole('button', { name, exact: true }).click();
  const text = (value) => page.getByText(value, { exact: true }).waitFor();
  try {
    page.on('pageerror', (error) => errors.push(error.message));
    await page.route('**/*', async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== server) return route.abort();
      if (!url.pathname.startsWith('/api/v1/')) {
        return route.fulfill({ path: path.join(dist, url.pathname === '/' ? 'index.html' : url.pathname) });
      }
      const endpoint = url.pathname.slice('/api/v1'.length);
      if (endpoint.startsWith('/workshop/')) {
        if (endpoint === '/workshop/local/preview') previews.push(req.postDataJSON());
        return route.continue({ headers: { ...req.headers(), authorization: 'Bearer admin' } });
      }
      return route.fulfill({ json: mock(endpoint, Object.fromEntries(url.searchParams), req.postDataJSON()) });
    });
    await page.goto(server);
    await click('创意工坊');
    await click('上游管理');
    await text('已配置令牌');
    assert.equal(await page.getByRole('button', { name: '编辑地址' }).count(), 0);
    await click('添加上游');
    await page.getByLabel('上游别名').fill('east');
    await text('这个别名已存在');
    await page.getByLabel('上游别名').fill('public');
    await page.getByLabel('站点基址').fill('https://east.invalid/');
    await click('保存上游');
    const source = page.getByRole('region', { name: 'public' });
    await source.getByRole('button', { name: '测试连接' }).click();
    await text('站点 ID · east');
    await click('编辑地址');
    await page.getByLabel('站点基址').fill('https://west.invalid');
    await click('保存上游');
    await source.getByText('https://west.invalid').waitFor();
    assert.equal(await source.getByText('连接成功').count(), 0);
    await click('刷新');
    await source.getByText('https://west.invalid').waitFor();
    await source.getByRole('button', { name: '用此源新建' }).click();
    assert.equal(await page.getByLabel('工坊源').inputValue(), 'public');
    await click('上游管理');
    await click('移除上游');
    await click('确认移除');
    await source.waitFor({ state: 'detached' });
    await click('离线组合');
    await page.getByLabel('离线组合 ID').fill('mixed');
    await page.getByLabel('默认工坊源').selectOption('east');
    await page.getByLabel(/远程根包/).fill('team/anna@1.0.0\nwest:team/magic@2.0.0');
    await page.getByLabel('分享锁 JSON（可多选）').setInputFiles({
      name: 'extra.json', mimeType: 'application/json', buffer: Buffer.from(document),
    });
    await page.getByLabel('粘贴整包 YAML 1').fill(manifest);
    await click('预取并预览');
    await text('包版本或运行名冲突');
    assert.deepEqual(previews[0].remote_roots, ['east:team/anna@1.0.0', 'west:team/magic@2.0.0']);
    assert.deepEqual(previews[0].shared_locks, [JSON.parse(document)]);
    const keep = page.getByRole('radio', { name: /^保留 magic 1/ });
    await keep.check();
    const rebind = page.getByRole('radio', { name: /统一使用 bob/ });
    await rebind.check();
    await text('已就绪');
    await click('撤销试选');
    await text('待处理');
    assert.equal(await rebind.isChecked(), false);
    await rebind.check();
    await text('已就绪');
    assert.ok(previews[1].prefetch_id);
    assert.ok(previews.slice(1).every((body) => body.prefetch_id === previews[1].prefetch_id));
    for (const width of [1280, 320]) {
      await page.setViewportSize({ width, height: 844 });
      const overflow = await page.locator('html, .workshop, .local-workshop, .local-remote, .local-conflict').evaluateAll(
        (els) => els.filter((el) => el.scrollWidth > el.clientWidth + 1).map((el) => el.className || el.tagName));
      assert.deepEqual(overflow, []);
      if (process.env.WORKSHOP_SHOTS) {
        await page.locator('.local-remote').scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(process.env.WORKSHOP_SHOTS, `imports-${width}.png`) });
      }
    }
    const downloading = page.waitForEvent('download');
    await click('保存方案到本地');
    const file = await downloading;
    const saved = JSON.parse(await fs.readFile(await file.path()));
    assert.equal(saved.prefetch_id, undefined);
    assert.deepEqual(saved.shared_locks, previews[0].shared_locks);
    await click('重新预取');
    await text('已就绪');
    assert.equal(previews.at(-1).prefetch_id, undefined);
    await click('确认安装');
    await text('组合 · mixed');
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, await page.locator('body').innerText());
    throw error;
  } finally {
    await browser.close();
  }
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
