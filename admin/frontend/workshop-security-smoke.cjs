// Offline Playwright test against a Vite build. All API responses are fixtures.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright-core');
const fixture = require('./workshop-smoke.cjs');

async function run() {
  const dist = path.resolve(process.argv[2] || path.join(__dirname, '../dist'));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const { mock, errors, calls, lock } = fixture();
  const issuer = `ed25519:${'A'.repeat(43)}`;
  const key_id = `ed25519:${'B'.repeat(42)}A`;
  const subject = { package_id: 'df8ccbaa-4f84-438f-aeef-09f4fd46aac2', version: '1.0.0', release_digest: 'c'.repeat(64) };
  const raw = '\uFEFF# 故事  \r\nid: magic\r\n';
  const release = { ...subject, format: 'meanwhile.release/2', sha256: 'a'.repeat(64), size: Buffer.byteLength(raw),
    provides: [], license: 'MIT', requires: { core: 'd'.repeat(64) } };
  const envelope = { statement: { format: 'meanwhile.attestation/1', issuer, key_id, type: 'release', subject,
    issued_at: 100, expires_at: null }, signature: 'S'.repeat(86) };
  const signers = [{ issuer, key_id, authorized: true }, { issuer: key_id, key_id, authorized: false },
    { issuer: 'ed25519:short', key_id, authorized: true }];
  const reviews = [{ issuer: key_id, active: false, result: 'approved', policy: { id: 'policy', jurisdiction: 'CN', version: '2026' } }];
  const untrusted = { status: 'untrusted', pinned: null, signers, reviews };
  const trusted = { ...untrusted, status: 'trusted', pinned: issuer };
  const blocked = { ...trusted, status: 'blocked', reason: '签名已撤销' };
  const pkg = { ...subject, namespace: 'alice', id: 'magic', size: 300, rating: 'general', sha256: release.sha256, cached: true };
  const repair = `/workshop/profiles/${encodeURIComponent(lock.profile_id)}/repair`;
  const requests = (endpoint) => calls.filter((c) => c.endpoint === endpoint);
  const button = (name) => page.getByRole('button', { name, exact: true });
  const click = (name) => button(name).click();
  const dialog = page.getByRole('dialog');
  const upload = (data) => dialog.getByLabel(/上传公开声明/).setInputFiles({ name: 'public.json', mimeType: 'application/json',
    buffer: Buffer.from(typeof data === 'string' ? data : JSON.stringify(data)) });
  async function download(button, name) {
    const wait = page.waitForEvent('download');
    await click(button);
    const file = await wait;
    assert.equal(file.suggestedFilename(), name);
    return fs.readFile(await file.path(), 'utf8');
  }
  async function checkWidth() {
    const overflow = await page.locator('html, .workshop, .main-pane, .modal, .workshop-security').evaluateAll((nodes) =>
      nodes.filter((el) => el.scrollWidth > el.clientWidth + 1).map((el) => el.className));
    assert.deepEqual(overflow, []);
  }
  let security = untrusted;
  let deny = true;
  let installed = false;
  const profile = { ...lock, source: 'demo', roots: ['alice/magic@1.0.0'], previous_lock_id: null };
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
      const respond = (json) => {
        calls.push({ endpoint, query, body });
        return route.fulfill({ json });
      };
      switch (endpoint) {
        case '/workshop/profiles': return respond({ sources: [{ name: 'demo', url: 'https://demo.invalid' }], items: [
          { ...profile, profile_id: '本地', source: '@local', peer_enabled: true },
          { ...profile, profile_id: '禁用', peer_enabled: false },
          ...installed ? [{ ...profile, peer_enabled: true, packages: [{ ...pkg, security }] }] : [],
        ] });
        case '/workshop/plans': return respond({ ...body, plan_id: security.status, packages: [{ ...pkg, security },
          ...deny ? [{ ...pkg, id: 'core', package_id: 'dependency', security: blocked }] : [],
        ] });
        case '/workshop/trust': security = trusted; return respond({});
        case '/workshop/plans/trusted/apply': installed = true; return respond({});
        case repair: return respond({ restored: 1 });
        case '/workshop/publish/preview': case '/workshop/bundles/preview':
          return respond({ release, raw, plan_id: body.lock_id ? 'bundle' : 'local', version: subject.version, requires: {} });
        case '/workshop/publish/bundle/attest': case '/workshop/publish/local/attest':
          return respond({ plan_id: 'signed', security: untrusted });
        case '/workshop/publish/signed/confirm': case '/workshop/publish/local/confirm': return respond({ status: 'pending' });
        default: return route.fulfill({ json: mock(endpoint, query, body) });
      }
    });
    await page.goto('https://admin.invalid');
    await click('创意工坊');
    for (const id of ['本地', '禁用']) {
      await page.getByText(id, { exact: true }).click();
      await page.getByText(`组合 · ${id}`).waitFor();
      assert.equal(await button('联网恢复缺失缓存').count(), 0);
    }
    await click('新建组合');
    await page.getByLabel('组合 ID').fill(lock.profile_id);
    await page.getByLabel(/全部目标根包/).fill(profile.roots[0]);
    await click('预览安装');
    await dialog.getByText('签名已撤销').waitFor();
    assert.equal(await button('确认安装').isDisabled(), true);
    assert.equal(await dialog.getByText('首次信任此签发者').count(), 1);
    await click('取消');
    deny = false;
    await click('预览安装');
    await dialog.getByText(/未生效.*policy.*CN.*2026/).waitFor();
    await dialog.getByText(issuer, { exact: true }).waitFor();
    await dialog.getByText('首次信任此签发者').click();
    const basis = dialog.getByLabel('信任依据');
    assert.equal(await basis.inputValue(), '');
    await basis.fill('   ');
    assert.equal(await button('确认首次信任').isDisabled(), true);
    await basis.fill(' TOFU ');
    assert.equal(requests('/workshop/trust').length, 0);
    await checkWidth();
    await click('确认首次信任');
    await dialog.getByText(`已绑定 ${issuer}`).waitFor();
    assert.equal(await dialog.getByText('首次信任此签发者').count(), 0);
    assert.deepEqual(requests('/workshop/trust').map((r) => r.body), [{ package_id: subject.package_id, issuer, basis: 'TOFU', confirm: true }]);
    const plans = requests('/workshop/plans');
    assert.equal(plans.length, 3);
    assert.deepEqual(plans.at(-1).body, plans.at(-2).body);
    assert.ok(!calls.some((c) => c.endpoint.endsWith('/apply')));
    await click('确认安装');
    await page.getByText('已信任', { exact: true }).waitFor();
    assert.equal(requests('/workshop/plans/trusted/apply').length, 1);
    await page.locator('.workshop-installed summary').click();
    await page.getByText(`已绑定 ${issuer}`).waitFor();
    assert.equal(await page.getByText('首次信任此签发者').count(), 0);
    await checkWidth();
    page.once('dialog', (d) => d.dismiss());
    await click('联网恢复缺失缓存');
    assert.equal(requests(repair).length, 0);
    let warning;
    page.once('dialog', (d) => { warning = d.message(); return d.accept(); });
    await click('联网恢复缺失缓存');
    await page.getByText(/缓存恢复完成/).waitFor();
    assert.match(warning, /网络请求.*不会做种/);
    assert.deepEqual(requests(repair), [{ endpoint: repair, query: { lock_id: lock.lock_id }, body: { confirm: true } }]);

    await click('发布整合包');
    await page.getByLabel('整合包 ID').fill('world');
    await page.getByLabel('整合包版本').fill('1.0.0');
    await page.getByLabel('作者命名空间').fill('alice');
    await page.getByLabel('许可证').fill('MIT');
    await click('发布预览');
    assert.deepEqual(JSON.parse(await download('下载 release.json', 'release.json')), release);
    assert.equal(await download('下载原文', 'package.yaml'), raw);
    await checkWidth();
    for (const bad of ['-----BEGIN PRIVATE KEY-----', { private_key: 'secret' }, [envelope, { ...envelope, seed: 'secret' }],
      { ...envelope, statement: { ...envelope.statement, policy: { id: { d: 'secret' } } } }, []]) {
      await upload(bad);
      await dialog.getByRole('alert').waitFor();
      assert.equal(await button('确认发布').isDisabled(), true);
    }
    assert.equal(requests('/workshop/publish/bundle/attest').length, 0);
    await upload(envelope);
    await dialog.getByText('尚未信任').waitFor();
    assert.equal(await dialog.getByText('首次信任此签发者').count(), 0);
    assert.deepEqual(requests('/workshop/publish/bundle/attest')[0].body, { attestations: [envelope] });
    await click('确认发布');
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(requests('/workshop/publish/signed/confirm').length, 1);
    await page.setViewportSize({ width: 1280, height: 800 });
    await click('发布本地包');
    await page.getByLabel('本地资源包').selectOption('magic');
    await page.getByLabel('作者命名空间').fill('alice');
    await page.getByLabel('许可证').fill('MIT');
    await click('发布预览');
    await upload([envelope]);
    await dialog.getByText('尚未信任').waitFor();
    assert.deepEqual(requests('/workshop/publish/local/attest')[0].body, { attestations: [envelope] });
    await click('取消');
    await page.route('**/workshop/publish/local/attest', (route) => route.fulfill({
      status: 409, json: { detail: '声明目标与发行物不符' },
    }), { times: 1 });
    await click('发布预览');
    await upload(envelope);
    await dialog.getByText(/声明目标与发行物不符/).waitFor();
    assert.equal(await button('确认发布').isDisabled(), true);
    assert.equal(requests('/workshop/publish/local/confirm').length, 0);
    await click('返回');
    await click('发布预览');
    await click('确认发布');
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(requests('/workshop/publish/local/confirm').length, 1);
    assert.equal(requests('/workshop/trust').length, 1);
    assert.deepEqual(errors, []);
    console.log('Workshop signing, trust and repair workflow passed');
  } catch (ex) {
    console.error(errors, await page.locator('body').innerText());
    throw ex;
  } finally {
    await browser.close();
  }
}
run().catch((ex) => { console.error(ex); process.exitCode = 1; });
