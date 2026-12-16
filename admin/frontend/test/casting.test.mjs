import test from 'node:test';
import assert from 'node:assert/strict';
import { castIds, castingDraft, prepareCasting } from '../src/casting.ts';
import { api } from '../src/api.ts';
import { login } from './session.mjs';

const catalog = { slots: { hero: { required: true }, guest: { required: false } } };
const preset = {
  packages: ['magic_ui', 'demo'],
  replace: { hero: { card: 'book.hero', adaptation: 'role' } },
  add: {
    stranger: { pool: ['book.a', 'book.b'], arrival: 'delayed', after: 5, relation: '朋友' },
    friend: { card: 'book.friend', scene: 'home', supplement: '爱读书' },
  },
  remove: ['guest'], relationships: { 'hero->stranger': '同事', 'stranger->hero': '前辈' },
};

test('presets round-trip without baking in story defaults or resolving pools', () => {
  const draft = castingDraft(preset);
  assert.deepEqual(prepareCasting(draft, catalog), preset);
  assert.deepEqual(castIds(Object.keys(catalog.slots), draft), ['hero', 'stranger', 'friend']);
  assert.deepEqual(castIds(Object.keys(catalog.slots), draft, true), ['hero', 'friend']);
  assert.deepEqual(prepareCasting(castingDraft(), catalog), {});
});

test('reject incomplete, conflicting and incompatible edits without losing foreign IDs', () => {
  const main = { ...preset, control: 'stranger' };
  assert.deepEqual(prepareCasting(castingDraft(main), { ...catalog, initial_control: 'hero' }), main);
  assert.throws(() => prepareCasting(castingDraft({ ...main, control: 'guest' }), catalog), /玩家角色/);
  const prepare = (value) => prepareCasting(castingDraft(value), catalog);
  for (const entry of [{}, { pool: [] }, { card: 'a', pool: ['b'] }, { card: 'a', arrival: 'trigger' },
    { card: 'a', arrival: 'delayed', after: 0.5 }, { card: 'a', arrival: 'delayed' }]) {
    assert.throws(() => prepare({ add: { x: entry } }));
  }
  assert.throws(() => prepare({ remove: ['hero'] }), /必需/);
  assert.throws(() => prepare({ add: { guest: { card: 'a' } } }), /已存在/);
  assert.throws(() => prepare({ replace: { guest: { card: 'a' } }, remove: ['guest'] }), /重复/);
  assert.throws(() => prepare({ replace: { guest: { card: 'a', arrival: 'natural' } } }), /新增/);
  assert.throws(() => prepare({ remove: ['guest'], relationships: { 'hero->guest': '邻居' } }), /关系/);
  const draft = castingDraft({ remove: ['foreign'] });
  assert.throws(() => prepareCasting(draft, catalog), /foreign/);
  draft.rows[0].id = 'guest';
  assert.deepEqual(prepareCasting(draft, catalog), { remove: ['guest'] });
});

test('omit blank optional fields and stale timing fields', () => {
  const entry = { name: '', card: 'a', pool: undefined, arrival: 'trigger', trigger: '开门', after: 10 };
  assert.deepEqual(prepareCasting(castingDraft({ add: { x: entry } }), catalog), {
    add: { x: { card: 'a', arrival: 'trigger', trigger: '开门' } },
  });
});

test('casting requests use the admin API, encoded names and the preview seed', async (t) => {
  await login(t);
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push([url, init.method ?? 'GET', init.body && JSON.parse(init.body)]);
    return Response.json({ seed: 0 });
  });
  const input = { start: 'a+b', player: 'demo.a', answers: { x: false }, casting: preset };
  await api.castingCatalog('a/b', input.start);
  const { seed } = await api.previewCasting('a/b', input);
  const save = { ...input, name: 'test', story_id: 'a/b', seed, revision: 'abc' };
  await api.createSave(save);
  await api.castingPresets();
  await api.saveCastingPreset('a+b', preset, true);
  await api.deleteCastingPreset('a+b');
  assert.deepEqual(calls, [
    ['/api/v1/stories/a%2Fb/casting?start=a%2Bb', 'GET', undefined],
    ['/api/v1/stories/a%2Fb/casting/preview', 'POST', input],
    ['/api/v1/saves/new', 'POST', save],
    ['/api/v1/casting-presets', 'GET', undefined],
    ['/api/v1/casting-presets', 'POST', { name: 'a+b', casting: preset, overwrite: true }],
    ['/api/v1/casting-presets/a%2Bb', 'DELETE', undefined],
  ]);
});
