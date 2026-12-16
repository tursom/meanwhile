import assert from 'node:assert/strict';
import test from 'node:test';
import { api } from '../src/api.ts';
import { login } from './session.mjs';
import { bundleTarget, parseOverrides, parseRoot } from '../src/workshop.ts';

const sources = [
  { name: 'demo', url: 'https://demo.invalid' },
  { name: 'mirror', url: 'https://demo.invalid' },
  { name: 'other', url: 'https://other.invalid' },
];

test('root coordinates resolve explicit and implicit sources without accepting URLs', () => {
  const root = { name: 'alice/pkg', version: '1.0.0', source: 'demo' };
  assert.deepEqual(parseRoot('alice/pkg@1.0.0', 'demo'), root);
  assert.deepEqual(parseRoot('demo:alice/pkg@1.0.0', 'other'), root);
  for (const bad of [':alice/pkg@1', 'demo::alice/pkg@1', 'https://a/b@1', 'a/b', 'a/b@', 'a/b@1 x']) {
    assert.equal(parseRoot(bad, 'demo'), undefined);
  }
});

test('dependency overrides trim whitespace and reject ambiguous or unknown bindings', () => {
  const parse = (text) => parseOverrides(text, sources.map((s) => s.name));
  assert.equal(parse('  \n').overrides, undefined);
  assert.deepEqual(parse('core = demo\r\n\n ui=other ').overrides, { core: 'demo', ui: 'other' });
  for (const bad of ['core=demo\ncore=other', 'core=missing', 'alice/core=demo', 'core=', 'core=demo=other']) {
    assert.ok(parse(bad).error);
  }
});

test('bundle publication uses the locked site, including indirect dependencies and legacy profiles', () => {
  const profile = { source: 'demo', roots: ['alice/pkg@1.0.0'] };
  const target = (fields = {}) => bundleTarget({ ...profile, ...fields }, sources);
  assert.equal(target().source, 'demo');
  assert.equal(target({ roots: ['other:alice/pkg@1.0.0'] }).source, 'other');
  assert.equal(target({ packages: [{ source: 'mirror' }] }).source, 'demo');
  assert.ok(target({ packages: [{ source: 'other' }] }).error);
  assert.ok(target({ overrides: { core: 'other' } }).error);
  assert.ok(target({ roots: ['missing:a/b@1.0.0'] }).error);
});

test('workshop lock reads encode the profile path and bind to the exact lock', async (t) => {
  await login(t);
  const paths = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    paths.push([init.method ?? 'GET', url]);
    return Response.json({});
  });
  const lock = { profile_id: '组合 A', lock_id: 'x+y&z', source: 'demo' };
  await api.workshopExport(lock);
  await api.workshopUpdates(lock);
  assert.deepEqual(paths, ['export', 'updates'].map((action) => [
    'GET', `/api/v1/workshop/profiles/${encodeURIComponent(lock.profile_id)}/${action}?lock_id=x%2By%26z`,
  ]));
});

test('attestation replaces the publish plan; trust and repair send only explicit confirmations', async (t) => {
  await login(t);
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push([init.method, url, JSON.parse(init.body)]);
    return Response.json({ plan_id: 'signed & new' });
  });
  const statements = [{ statement: { type: 'release' }, signature: 'sig' }];
  const { plan_id } = await api.attestPublish('old/plan', statements);
  await api.confirmPublish(plan_id);
  const issuer = `ed25519:${'A'.repeat(43)}`;
  await api.trustWorkshop('pkg', issuer, 'TOFU');
  await api.repairWorkshop({ profile_id: '组合 A', lock_id: 'x+y&z', packages: [] });
  assert.deepEqual(calls, [
    ['POST', '/api/v1/workshop/publish/old%2Fplan/attest', { attestations: statements }],
    ['POST', '/api/v1/workshop/publish/signed%20%26%20new/confirm', {}],
    ['POST', '/api/v1/workshop/trust', { package_id: 'pkg', issuer, confirm: true, basis: 'TOFU' }],
    ['POST', `/api/v1/workshop/profiles/${encodeURIComponent('组合 A')}/repair?lock_id=x%2By%26z`, { confirm: true }],
  ]);
});
