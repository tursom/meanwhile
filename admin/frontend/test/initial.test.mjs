import test from 'node:test';
import assert from 'node:assert/strict';
import { api } from '../src/api.ts';
import { login } from './session.mjs';
import { castingDraft, prepareCasting } from '../src/casting.ts';
import { editInitial, inspectInitial, parsePatch } from '../src/initial.ts';

const hero = { name: '甲', stats: { hp: 8, rank: 0 }, tags: ['A', 'B'], private: 'secret' };
const data = { characters: { hero, guest: { name: '乙' } }, memory: [{ a: 1, b: 2 }], world: {} };
const view = { data, base: data, seed: 0 };
const catalog = { slots: { hero: {} } };

test('entity edits are sparse, reversible and do not capture unrelated private fields', () => {
  const updated = { ...hero, stats: { hp: null }, tags: ['C'], note: {}, active: false };
  const first = editInitial(view, '', 'characters', 'hero', JSON.stringify(updated));
  assert.deepEqual(parsePatch(first.text), { characters: { hero: {
    stats: { hp: null, rank: { $delete: true } }, tags: ['C'], note: {}, active: false,
  } } });
  assert.deepEqual(view.data.characters.hero, hero);
  const next = editInitial(first.view, first.text, 'world', undefined, '{"day":1}');
  assert.deepEqual(next.view.data.characters.hero, updated);
  const undo = editInitial(next.view, next.text, 'characters', 'hero', JSON.stringify(hero));
  assert.deepEqual(parsePatch(undo.text), { world: { day: 1 } });
  assert.equal(editInitial(undo.view, undo.text, 'world', undefined, '{}').text, '');
});

test('reverting one override does not remove other explicit preset defaults', () => {
  const current = { ...data, characters: { ...data.characters, hero: { ...hero, name: '丙' } } };
  const patch = { characters: { hero: { name: '丙', stats: { rank: 0 } }, guest: { name: '乙' } } };
  const next = editInitial({ ...view, data: current }, JSON.stringify(patch), 'characters', 'hero', JSON.stringify(hero));
  assert.deepEqual(parsePatch(next.text), { characters: { hero: { stats: { rank: 0 } }, guest: { name: '乙' } } });
});

test('whole sections replace arrays atomically, ignore object order and support deleting entities', () => {
  const edit = (section, value) => editInitial(view, '', section, undefined, JSON.stringify(value));
  assert.equal(edit('memory', [{ b: 2, a: 1 }]).text, '');
  assert.deepEqual(parsePatch(edit('memory', []).text), { memory: [] });
  assert.deepEqual(parsePatch(edit('memory', null).text), { memory: null });
  const removed = edit('characters', { guest: data.characters.guest });
  assert.deepEqual(parsePatch(removed.text), { characters: { hero: { $delete: true } } });
  const restored = editInitial(removed.view, removed.text, 'characters', undefined,
    JSON.stringify({ ...data.characters, hero: { ...hero, name: '丙' } }));
  assert.deepEqual(parsePatch(restored.text), { characters: { hero: { name: '丙' } } });
  assert.throws(() => edit('world', { clock: { $delete: true } }), /保留值/);
  assert.throws(() => editInitial(view, '', 'world', undefined, '{'));
});

test('JSON keys are literal, not property paths or inherited fields', () => {
  const json = '{"__proto__":{"a":true},"constructor":null,"a.b/c":{}}';
  const next = editInitial(view, '', 'world', undefined, json);
  assert.deepEqual(parsePatch(next.text), { world: JSON.parse(json) });
  assert.equal({}.a, undefined);
});

test('presets preserve raw overrides, including invalid drafts until explicitly fixed or cleared', () => {
  const casting = { add: { guest: { pool: ['a', 'b'] } }, initial: {
    items: { key: { owner: null } }, scenes: { room: { details: [] } }, passages: { exit: { $delete: true } },
    relationships: { 'hero->guest': '朋友' }, components: {}, graph: {}, other_section: 0,
  } };
  const draft = castingDraft(casting);
  assert.deepEqual(prepareCasting(draft, catalog), casting);
  for (const invalid of [null, [], 1, 'oops', { $delete: true }]) {
    const broken = castingDraft({ initial: invalid });
    assert.deepEqual(JSON.parse(broken.initial), invalid);
    assert.throws(() => prepareCasting(broken, catalog), /开局补丁/);
  }
  for (const invalid of ['{', '{"world":1e999}']) {
    draft.initial = invalid;
    assert.throws(() => prepareCasting(draft, catalog), /开局补丁/);
  }
  draft.initial = '{"world":{"day":2}}';
  assert.deepEqual(prepareCasting(draft, catalog).initial, { world: { day: 2 } });
  for (const empty of ['', '  ', '{}']) {
    draft.initial = empty;
    assert.deepEqual(prepareCasting(draft, catalog), { add: casting.add });
  }
});

test('explicit inspection reuses seed zero for baseline; preview and presets send only overrides', async (t) => {
  await login(t);
  const calls = [];
  const initial = { characters: { hero: { name: '丙' }, guest: { $delete: true } }, world: { day: 1 } };
  const effective = { ...data, characters: { hero: { ...hero, name: '丙', derived: 'secret' } }, world: { day: 1 } };
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    const body = JSON.parse(init.body);
    calls.push(body);
    return Response.json({ seed: 0, initial: body.inspect ? (body.casting.initial ? effective : data) : undefined });
  });
  const input = { start: 'a', player: 'p', answers: { q: false }, casting: { remove: ['x'] } };
  const plain = await inspectInitial('s', input);
  assert.equal(plain.base, plain.data);
  const withPatch = { ...input, casting: { ...input.casting, initial } };
  const loaded = await inspectInitial('s', withPatch);
  assert.deepEqual(loaded.data, effective);
  const edit = editInitial(loaded, JSON.stringify(initial), 'characters', 'hero',
    JSON.stringify({ ...effective.characters.hero, name: hero.name, tags: [] }));
  const casting = { ...input.casting, initial: parsePatch(edit.text) };
  assert.deepEqual(casting.initial, { ...initial, characters: { ...initial.characters, hero: { tags: [] } } });
  await api.previewCasting('s', { ...input, casting, seed: loaded.seed });
  await api.saveCastingPreset('preset', casting);
  assert.deepEqual(calls, [
    { ...input, inspect: true }, { ...withPatch, inspect: true }, { ...input, inspect: true, seed: 0 },
    { ...input, casting, seed: 0 }, { name: 'preset', casting },
  ]);
});

test('inspection failures do not discard or silently bypass incompatible patches', async (t) => {
  const input = { casting: { initial: { world: 'bad' } } };
  const request = t.mock.method(api, 'previewCasting', async () => { throw new Error('invalid world'); });
  await assert.rejects(inspectInitial('s', input), /invalid world/);
  assert.equal(request.mock.callCount(), 1);
  assert.equal(input.casting.initial.world, 'bad');
  request.mock.mockImplementation(async () => ({ seed: 1 }));
  await assert.rejects(inspectInitial('s', input), /未返回/);
  request.mock.mockImplementation(async (_, body) => ({ seed: body.casting.initial ? 1 : 2, initial: data }));
  await assert.rejects(inspectInitial('s', input), /种子/);
});
