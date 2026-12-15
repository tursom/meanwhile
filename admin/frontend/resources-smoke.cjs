// Run against a build directory with all management requests intercepted.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright-core');

async function run(options) {
  const dist = path.resolve(process.argv[2] || path.join(__dirname, '../dist'));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ ...options, serviceWorkers: 'block', reducedMotion: 'reduce' });
    page.setDefaultTimeout(5000);
    const button = (name) => page.getByRole('button', { name, exact: true });
    const dialog = page.getByRole('dialog');
    const main = page.getByRole('main');
    const pkg = page.getByLabel('全部包');
    const search = page.getByLabel('搜索资源');
    const editor = dialog.getByRole('textbox', { name: '源清单' });
    const errors = [], writes = [];
    const id = 'pinq4r4k35feztp2q47ud2ra4gm';
    const uuid = '4361c8f1-5be9-4999-bf50-e7e83d441c33';
    const baseId = '04d6b28f-fb32-4e41-96a6-7660688662cb';
    const resourceId = '327d4914-2fd2-47cc-8c37-72bb442f4af5';
    const name = '雾林手记 · Forest 01';
    const data = { format: 'meanwhile.package/2', id, package_id: uuid, name, version: '1.0.0',
      requires: {}, dependency_ids: {}, resources: [] };
    const raw = `# 本地清单\n${JSON.stringify(data, null, 2)}\n`;
    const library = { revision: '1', validation: { valid: true, errors: [] }, packages: {}, manifests: {},
      resources: {}, references: {}, referenced_by: {} };
    function add(manifest, source = JSON.stringify(manifest)) {
      const player = manifest.id === id;
      const { resources, ...info } = manifest;
      library.manifests[manifest.id] = { origin: player ? 'player' : 'builtin', namespace: player ? id : null,
        raw: source, data: manifest };
      library.packages[manifest.id] = { ...info, digest: 'a'.repeat(64) };
      for (const resource of resources) library.resources[resource.id] = resource;
    }
    const fits = async (locator) => assert.ok(await locator.evaluate((el) => el.scrollWidth <= el.clientWidth), String(locator));
    async function download(expected) {
      const pending = page.waitForEvent('download');
      await button('下载 package.yaml').click();
      const file = await pending;
      assert.equal(file.suggestedFilename(), 'package.yaml');
      assert.equal(await fs.readFile(await file.path(), 'utf8'), expected);
    }
    async function snapshot(label) {
      if (process.env.SMOKE_SCREENSHOTS) {
        await page.locator('.toast').waitFor({ state: 'hidden' });
        await page.screenshot({ animations: 'disabled',
          path: path.join(process.env.SMOKE_SCREENSHOTS, `${label}-${options.viewport.width}.png`) });
      }
    }
    page.on('pageerror', (error) => errors.push(error.message));
    await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', {
      configurable: true, value: { writeText: async (value) => { window.copied = value; } },
    }));
    await page.route('**/*', (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== 'https://admin.invalid') {
        errors.push(req.url());
        return route.abort();
      }
      if (!url.pathname.startsWith('/api/v1/')) {
        return route.fulfill({ path: path.join(dist, url.pathname === '/' ? 'index.html' : url.pathname) });
      }
      const endpoint = `${req.method()} ${url.pathname.slice('/api/v1'.length)}`;
      const body = req.postDataJSON();
      if (req.method() !== 'GET') writes.push({ endpoint, body });
      switch (endpoint) {
        case 'GET /saves': case 'GET /events': return route.fulfill({ json: {} });
        case 'GET /resources': return route.fulfill({ json: library });
        case 'POST /resources':
          if (library.revision === '1') {
            library.revision = '2';
            add({ ...data, id: 'shared', package_id: baseId, resources: [{ id: 'shared.Card', type: 'core.ResourceType',
              resource_id: '73eeaa97-45df-4c20-9115-aef7b35e13c2', resource_version: '1.1.0', data: { fields: {} } }] });
            return route.fulfill({ status: 409, json: { detail: '资源库已变化' } });
          }
          library.revision = '3';
          add(data, raw);
          return route.fulfill({ json: { ...library, created_package: id } });
        case `POST /resources/${id}/validate`: return route.fulfill({ json: library.validation });
        case `PUT /resources/${id}`:
          library.revision = String(Number(library.revision) + 1);
          if (body.raw) add(JSON.parse(body.raw.split('\n').slice(1).join('\n')), body.raw);
          else add({ ...library.manifests[id].data, resources: [{ ...body.resource, resource_id: resourceId }] });
          return route.fulfill({ json: library });
        default: errors.push(endpoint); return route.abort();
      }
    });

    await page.goto('https://admin.invalid');
    await page.getByText('资源库为空').waitFor();
    await search.fill('旧筛选');
    await button('新建玩家包').click();
    const input = dialog.getByLabel('包名');
    const create = button('创建并编辑清单');
    assert.equal(await dialog.locator('input,select,textarea').count(), 1);
    for (const bad of ['   ', '林'.repeat(65)]) {
      await input.fill(bad);
      assert.ok(await create.isDisabled());
    }
    await input.fill('林'.repeat(64));
    assert.ok(await create.isEnabled());
    await input.fill(name);
    await fits(dialog);
    await snapshot('create');
    assert.deepEqual(writes, []);
    await create.click();
    await dialog.getByText('资源库已变化').waitFor();
    assert.ok(await create.isDisabled());
    await button('保留输入并刷新').click();
    await button('保留输入并刷新').waitFor({ state: 'hidden' });
    assert.equal(await input.inputValue(), name);
    await create.click();
    assert.equal(await editor.inputValue(), raw);
    await dialog.getByText(/已创建玩家包/).waitFor();
    await dialog.getByText(uuid, { exact: true }).waitFor();
    assert.ok((await dialog.innerText()).includes(`player_content/${id}/package.yaml`));
    await dialog.getByText(/玩家包.*Git 默认忽略/).waitFor();
    await fits(dialog);
    await snapshot('source');
    assert.equal(await pkg.inputValue(), id);
    assert.equal(await search.inputValue(), '');
    await button('取消').click();
    await main.getByText('包内暂无资源').waitFor();
    assert.ok(await button('新建资源').isDisabled());
    await download(raw);
    await page.getByTitle('刷新资源库').click();
    await search.fill(uuid.toUpperCase());
    await main.getByText('包内暂无资源').waitFor();
    await main.getByText(name, { exact: true }).waitFor();
    await button('源清单').click();
    const edited = `# 修改\n${JSON.stringify({ ...data, requires: { shared: '1.0.0' }, dependency_ids: { shared: baseId } })}\n`;
    await editor.fill(edited);
    await button('保存').click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(await pkg.inputValue(), id);
    await main.getByText(baseId, { exact: true }).waitFor();
    await download(edited);
    await button('新建资源').click();
    await dialog.getByText(/资源 UUID 将在保存时自动分配/).waitFor();
    const resource = { id: `${id}.Guide`, type: 'shared.Card', resource_version: '2.3.4', coexistence: 'parallel', data: {} };
    await dialog.getByLabel('资源运行时 ID').fill(resource.id);
    await dialog.getByLabel('资源版本').fill(resource.resource_version);
    await dialog.getByLabel('共存策略').selectOption(resource.coexistence);
    await fits(dialog);
    await snapshot('resource');
    await button('校验').click();
    await dialog.getByText('资源目录和行为校验通过').waitFor();
    await button('保存').click();
    await dialog.waitFor({ state: 'hidden' });
    await search.fill(`${name} ${resourceId}`);
    await main.getByText(resourceId, { exact: true }).waitFor();
    await main.getByText('2.3.4', { exact: true }).waitFor();
    await main.getByText('并存', { exact: true }).waitFor();
    for (const [label, value] of [['包 UUID', uuid], ['包运行时 ID', id], ['资源 UUID', resourceId], ['资源运行时 ID', resource.id]]) {
      await button(`复制${label}`).click();
      assert.equal(await page.evaluate(() => window.copied), value);
    }
    await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', { value: undefined }));
    await button('复制包 UUID').click();
    await main.getByText('请手动复制').waitFor();
    assert.equal(await page.evaluate(() => window.getSelection().toString()), uuid);
    await button('编辑资源').click();
    await dialog.getByText(resourceId, { exact: true }).waitFor();
    assert.ok(await dialog.getByLabel('资源运行时 ID').isDisabled());
    await dialog.getByLabel('资源版本').fill('2.3.5');
    await button('保存').click();
    await dialog.waitFor({ state: 'hidden' });
    await main.getByText('2.3.5', { exact: true }).waitFor();
    assert.deepEqual(writes, [
      { endpoint: 'POST /resources', body: { revision: '1', name } },
      { endpoint: 'POST /resources', body: { revision: '2', name } },
      { endpoint: `PUT /resources/${id}`, body: { revision: '3', raw: edited } },
      { endpoint: `POST /resources/${id}/validate`, body: { revision: '4', resource, create: true } },
      { endpoint: `PUT /resources/${id}`, body: { revision: '4', resource, create: true } },
      { endpoint: `PUT /resources/${id}`, body: { revision: '5', create: false,
        resource: { ...resource, resource_id: resourceId, resource_version: '2.3.5' } } },
    ]);
    for (const selector of ['.resources-workspace', '.sidebar-header', '.sidebar-list', '.main-pane', '.package-identity', '.resource-summary']) {
      await fits(page.locator(selector));
    }
    await main.evaluate((el) => el.scrollIntoView());
    await snapshot('library');
    await button('shared 1.0.0').click();
    await main.getByText(/内置包.*Git 工作区/).waitFor();
    await button('源清单').click();
    await dialog.getByText(/内置包.*Git 工作区/).waitFor();
    await fits(dialog);
    await button('取消').click();
    library.validation = { valid: false, errors: ['清单无效'] };
    library.packages = library.resources = {};
    library.manifests.shared = { origin: 'builtin', namespace: null, raw: '# 损坏\r\n[', data: null };
    await page.getByTitle('刷新资源库').click();
    await main.getByText('清单无效').waitFor();
    await download(library.manifests.shared.raw);
    await search.fill(uuid);
    await main.getByText(uuid, { exact: true }).waitFor();
    library.manifests[id].data.name = 'W'.repeat(64);
    await page.getByTitle('刷新资源库').click();
    await pkg.selectOption(id);
    await main.getByText('W'.repeat(64), { exact: true }).waitFor();
    await fits(main);
    await fits(page.locator('.sidebar-list'));
    await button('源清单').click();
    await fits(dialog);
    assert.deepEqual(errors, []);
    console.log(`Resource library smoke passed (${options.viewport.width}px)`);
  } finally {
    await browser.close();
  }
}

run({ viewport: { width: 1366, height: 850 } })
  .then(() => run({ viewport: { width: 375, height: 720 }, isMobile: true, hasTouch: true }))
  .catch((error) => { console.error(error); process.exitCode = 1; });
