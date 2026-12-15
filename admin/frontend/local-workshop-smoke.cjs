// Run against a Vite build directory. Every request is intercepted, including the initial resource page.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright-core');
const fixture = require('./workshop-smoke.cjs');

const preview = '/workshop/local/preview';
const first = '1'.repeat(64);
const second = '2'.repeat(64);
const root = 'a'.repeat(64);
const profile = { profile_id: '港口', source: '@local', lock_id: first, previous_lock_id: null, roots: ['harbor'] };
const pkg = { id: 'magic', package_id: 'forest.magic', version: '2.0.0', sha256: 'c'.repeat(64) };
const binding = { resource_id: 'fireball', resource_version: '1.0.0', definition_digest: 'd'.repeat(64),
  provider: 'forest.magic', targets: ['Anna.skills[0]', 'Bob.skills[0]'] };

function localPlan(body, planId) {
  const selected = body.decisions.spell ?? null;
  const excluded = body.exclude.includes(root);
  const ready = excluded || selected === 'both' || body.manifests.length === 0;
  return {
    profile_id: body.profile_id, ready, plan_id: ready ? planId : null,
    roots: excluded ? [] : [{ key: root, label: '魔法包', origin: 'manifest' }],
    errors: ready ? [] : ['必需引用尚未绑定'], packages: [pkg], bindings: [binding],
    conflicts: excluded || !body.manifests.length ? [] : [{
      id: 'spell', kind: 'resource', title: '火球术版本冲突', detail: '伤害 50 → 80', selected,
      paths: ['Anna.skills[0] → fireball@1', `Bob.skills[0] → fireball@2 #${binding.definition_digest}`],
      options: [{ id: 'both', label: '分别绑定' }, { id: 'old', label: '保留旧版' },
        { id: 'all', label: '全部升级', disabled: '安娜精确要求 v1' }],
    }, ...(selected === 'old' ? [{ id: 'provider', kind: 'package', title: '提供包冲突', detail: '需补全依赖',
      paths: ['magic → core'], options: [], selected: null }] : [])],
  };
}

async function run() {
  const dist = path.resolve(process.argv[2] || path.join(__dirname, '../dist'));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const { mock, errors, calls } = fixture();
  const button = (name) => page.getByRole('button', { name, exact: true });
  const click = (name) => button(name).click();
  const label = (name) => page.getByLabel(name, { exact: true });
  const text = (value) => page.getByText(value, { exact: true }).waitFor();
  const last = (endpoint) => calls.findLast((c) => c.endpoint === endpoint);
  const applied = () => calls.filter((c) => c.endpoint.endsWith('/apply'));
  const name = label('离线组合 ID');
  const target = label('目标组合');
  const radio = page.getByRole('radio', { name: '分别绑定' });
  const sources = [];
  let items = [profile];
  let plan;
  let expire = false;
  let fail = false;
  let hold;
  async function checkWidth(width) {
    await page.setViewportSize({ width, height: 844 });
    const overflow = await page.locator('html, .workshop, .workshop .main-pane, .local-workshop, .local-conflict').evaluateAll(
      (els) => els.filter((el) => el.scrollWidth > el.clientWidth + 1).map((el) => el.className || el.tagName));
    assert.deepEqual(overflow, [], `overflow at ${width}px: ${overflow.join(', ')}`);
    if (process.env.WORKSHOP_SHOTS) {
      await page.locator('.local-conflict').scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(process.env.WORKSHOP_SHOTS, `local-${width}.png`) });
    }
  }
  try {
    page.on('pageerror', (ex) => errors.push(ex.message));
    await page.route('**/*', async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== 'https://admin.invalid') return route.abort();
      if (!url.pathname.startsWith('/api/v1/')) {
        return route.fulfill({ path: path.join(dist, url.pathname === '/' ? 'index.html' : url.pathname) });
      }
      const endpoint = url.pathname.slice('/api/v1'.length);
      const query = Object.fromEntries(url.searchParams);
      const body = req.postDataJSON();
      if (endpoint === '/resources') return route.fulfill({ json: { validation: { valid: true }, manifests: {}, resources: {},
        packages: { harbor: { version: '1.0.0', requires: { core: '1.0.0' } }, core: { version: '1.0.0', requires: {} } } } });
      if (endpoint === '/workshop/profiles') return route.fulfill({ json: { sources, items } });
      if (!endpoint.startsWith('/workshop/')) return route.fulfill({ json: mock(endpoint, query, body) });
      calls.push({ endpoint, body });
      if (req.method() !== 'POST') errors.push(`Unexpected ${req.method()}: ${endpoint}`);
      if (endpoint === preview) {
        if (fail) {
          fail = false;
          return route.fulfill({ status: 400, json: { detail: '预览失败' } });
        }
        const response = localPlan(body, `plan-${calls.length}`);
        plan = response;
        if (hold) await hold;
        return route.fulfill({ json: response });
      }
      if (endpoint === '/workshop/plans') {
        plan = { ...body, plan_id: body.action, source: '@local', roots: profile.roots, packages: [] };
        return route.fulfill({ json: plan });
      }
      if (plan?.plan_id && endpoint === `/workshop/plans/${plan.plan_id}/apply`) {
        if (expire) {
          expire = false;
          return route.fulfill({ status: 409, json: { detail: '锁已过期' } });
        }
        items = items.filter((p) => p.profile_id !== plan.profile_id);
        if (!plan.action) items.push({ ...profile, profile_id: plan.profile_id, lock_id: second, previous_lock_id: first });
        if (plan.action === 'rollback') items.push(profile);
        return route.fulfill({ json: {} });
      }
      errors.push(`Unexpected workshop request: ${endpoint}`);
      return route.fulfill({ status: 400, json: { detail: endpoint } });
    });
    await page.goto('https://admin.invalid');
    await click('创意工坊');
    await name.fill('港口');
    await text('组合 ID 已存在，请更换或选择合并更新。');
    assert.equal(await button('预览离线组合').isDisabled(), true);
    await name.fill('新组合');
    const manifests = ['\uFEFFid: magic\r\n# 私人\r\n', 'id: bob\n', 'id: anna\n# 保留空白  \n'];
    await label('整包 YAML 文件（可多选）').setInputFiles(manifests.slice(0, 2).map((raw, i) => ({
      name: `${'manifest'.repeat(9)}-${i}.yaml`, mimeType: 'text/yaml', buffer: Buffer.from(raw),
    })));
    await click('添加粘贴框');
    await label('粘贴整包 YAML 3').fill(manifests[2]);
    await page.getByRole('checkbox', { name: /harbor/ }).check();
    await click('预览离线组合');
    await text('火球术版本冲突');
    const draft = { profile_id: '新组合', workspace: ['harbor'], manifests, decisions: {}, exclude: [] };
    assert.deepEqual(last(preview).body, draft);
    await text('必需引用尚未绑定');
    await text('不可选：安娜精确要求 v1');
    assert.equal(await page.getByRole('radio', { name: /全部升级/ }).isDisabled(), true);
    assert.equal(await button('确认安装').isDisabled(), true);
    await page.getByText('整包清单 · 1').click();
    await text(`SHA-256 ${pkg.sha256}`);
    await page.getByText('资源绑定 · 1').click();
    await text(`定义摘要 · ${binding.definition_digest}`);
    await text('引用 · Bob.skills[0]');
    await checkWidth(1280);
    await checkWidth(320);
    await checkWidth(390);
    await radio.check();
    await text('已就绪');
    assert.deepEqual(last(preview).body.decisions, { spell: 'both' });
    await click('排除根包');
    await button('恢复根包').waitFor();
    assert.deepEqual(last(preview).body, { ...draft, decisions: { spell: 'both' }, exclude: [root] });
    await click('撤销试选');
    await radio.waitFor();
    assert.equal(await radio.isChecked(), true);
    await click('撤销试选');
    await text('待处理');
    assert.deepEqual(last(preview).body, draft);
    await page.getByRole('radio', { name: '保留旧版' }).check();
    await text('提供包冲突');
    const core = page.getByRole('checkbox', { name: /core/ });
    await core.check();
    assert.equal(await button('确认安装').count(), 0);
    await click('重新预览');
    await text('提供包冲突');
    const partial = { ...draft, decisions: { spell: 'old' }, workspace: ['harbor', 'core'] };
    assert.deepEqual(last(preview).body, partial);
    await page.getByText(/隐私提示：方案文件含明文/).waitFor();
    const downloading = page.waitForEvent('download');
    await click('保存方案到本地');
    const file = await downloading;
    const buffer = await fs.readFile(await file.path());
    assert.deepEqual(JSON.parse(buffer), partial);
    assert.equal(await page.evaluate(() => localStorage.length), 0);
    await click('取消');
    assert.equal(await name.inputValue(), '');
    assert.equal(applied().length, 0);
    const before = last(preview);
    await label('载入方案').setInputFiles({ name: file.suggestedFilename(), mimeType: 'application/json', buffer });
    await label('粘贴整包 YAML 3').waitFor();
    assert.equal(last(preview), before);
    await click('预览离线组合');
    await text('提供包冲突');
    assert.deepEqual(last(preview).body, partial);
    await core.uncheck();
    await click('预览离线组合');
    await click('清除选择');
    await text('待处理');
    assert.deepEqual(last(preview).body, draft);
    await radio.click();
    await text('已就绪');
    fail = true;
    await click('重新预览');
    await text('预览失败');
    assert.equal(await button('确认安装').count(), 0);
    await click('重新预览');
    await text('已就绪');
    await name.fill('改名');
    assert.equal(await button('确认安装').count(), 0);
    await target.selectOption('港口');
    await click('预览离线组合');
    await text('待处理');
    assert.deepEqual(last(preview).body, { ...draft, profile_id: '港口', base_lock: first });
    await click('另存为新组合');
    await name.fill('副本');
    await click('预览离线组合');
    await text('待处理');
    assert.deepEqual(last(preview).body, { ...draft, profile_id: '副本' });
    await radio.click();
    await text('已就绪');
    await click('确认安装');
    await text('组合 · 副本');
    assert.deepEqual(applied().map((c) => c.body), [{}]);
    await target.selectOption('港口');
    await page.getByRole('checkbox', { name: /harbor/ }).check();
    await click('预览离线组合');
    await text('已就绪');
    assert.deepEqual(last(preview).body, { ...draft, profile_id: '港口', manifests: [], base_lock: first });
    expire = true;
    await click('确认合并更新');
    await page.getByText(/锁已过期/).waitFor();
    assert.equal(await button('确认合并更新').count(), 0);
    await click('重新预览');
    await click('确认合并更新');
    await text(`当前锁 ${second}`);
    await click('回滚');
    await click('确认回滚');
    await text(`当前锁 ${first}`);
    assert.deepEqual(last('/workshop/plans').body, { profile_id: '港口', action: 'rollback' });
    await click('组合开局');
    await label('新存档名称').fill('测试');
    await label('创角模板').selectOption('my.card');
    await click('创建并切换存档');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.deepEqual(last('/stories').query, { profile_id: '港口', lock_id: first });
    assert.equal(last('/saves/new').body.lock_id, first);
    assert.equal(last('/saves/new').body.profile_id, '港口');
    sources.push({ name: 'demo', url: 'https://registry.invalid' });
    await click('创意工坊');
    await click('离线组合');
    await target.selectOption('港口');
    for (const action of ['检查更新', '导出锁文件', '发布整合包', '预览更新']) assert.equal(await button(action).count(), 0);
    let release;
    hold = new Promise((resolve) => { release = resolve; });
    await click('预览离线组合');
    await text('正在重新计算…');
    await click('取消');
    release();
    await click('卸载');
    await click('确认卸载');
    await label('工坊源').waitFor();
    assert.deepEqual(last('/workshop/plans').body, { profile_id: '港口', action: 'remove' });
    assert.equal(applied().length, 5);
    assert.deepEqual(errors, []);
    console.log('Local workshop browser workflow passed');
  } catch (ex) {
    console.error(errors, await page.locator('body').innerText());
    throw ex;
  } finally {
    await browser.close();
  }
}
run().catch((ex) => { console.error(ex); process.exitCode = 1; });
