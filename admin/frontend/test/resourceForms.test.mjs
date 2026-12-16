import test from 'node:test';
import assert from 'node:assert/strict';
import { api } from '../src/api.ts';
import { login } from './session.mjs';
import {
  customSchemas, fieldGroups, newResource, packageName, playerPackageDraft, prepareResource, visibleResources,
} from '../src/resourceForms.ts';

test('local creation sends just revision and name and returns the server runtime id', async (t) => {
  await login(t);
  const calls = [];
  const created = { revision: 'v2', created_package: 'pabc', manifests: { pabc: { data: { resources: [] } } } };
  t.mock.method(globalThis, 'fetch', async (url, { method = 'GET', body }) => {
    calls.push([method, url, body && JSON.parse(body)]);
    return Response.json(created);
  });
  const input = { revision: 'v1', name: '雾林 01' };
  assert.deepEqual(await api.createPackage({ ...input, id: 'ignored', package_id: 'ignored' }), created);
  assert.deepEqual(calls, [['POST', '/api/v1/resources', input]]);
});

test('manifest display names are independent of identity; invalid and unnamed manifests retain runtime ids', () => {
  for (const id of ['shared', 'pabc']) {
    assert.equal(packageName(id, { data: null }), id);
    assert.equal(packageName(id, { data: { id } }), id);
    assert.equal(packageName(id, { data: { name: '雾林' } }), '雾林');
  }
});

test('package names allow 1 to 64 printable Unicode code points and internal spaces', () => {
  for (const name of ['中', '1a', 'A / 雾林 · 01', '𠀀'.repeat(64)]) {
    assert.deepEqual(playerPackageDraft(` ${name} `), { name, valid: true, error: '' });
  }
  for (const bad of ['', '  ', 'a\nb', 'a\u200bb', '𠀀'.repeat(65)]) assert.equal(playerPackageDraft(bad).valid, false);
});

const schema = {
  fields: {
    cost: { type: 'integer', default: 0 }, active: { type: 'boolean', default: false },
    note: { type: 'text' }, info: { type: 'object' }, tags: { type: 'texts', default: [] },
  },
  editor: [{ title: '内容', fields: ['note', 'info'] }, { title: '状态', fields: ['active'] }],
};

test('custom types drive editor ordering, ungrouped fields and defaults', () => {
  const resources = visibleResources({ packages: { life: { requires: { base: '1.0.0' } } }, resources: {
    'base.Card': { id: 'base.Card', type: 'core.ResourceType', data: schema },
    'life.System': { id: 'life.System', type: 'core.System', data: {} },
    'other.Hidden': { id: 'other.Hidden', type: 'core.ResourceType', data: schema },
  } }, 'life');
  assert.deepEqual(resources.map((item) => item.id), ['base.Card', 'life.System']);
  const types = customSchemas(resources);
  assert.deepEqual(types, { 'base.Card': schema });
  assert.deepEqual(fieldGroups(schema), [...schema.editor, { title: '其他字段', fields: ['cost', 'tags'] }]);
  assert.deepEqual(newResource('life', 'base.Card', schema), {
    id: 'life.', resource_version: '1.0.0', type: 'base.Card', data: { active: false, cost: 0, tags: [] },
  });
});

test('preserve sparse overrides and reject incomplete or invalid field values', () => {
  const draft = { id: 'life.Child', type: 'base.Card', extends: 'base.Parent', data: { info: '{"x":false}' },
    resource_id: '04d6b28f-fb32-4e41-96a6-7660688662cb', resource_version: '2.3.4', coexistence: 'parallel' };
  assert.deepEqual(prepareResource(draft, schema), { ...draft, data: { info: { x: false } } });
  assert.equal(draft.data.info, '{"x":false}');
  for (const data of [{ info: '[' }, { info: '[]' }, { info: 'null' }, { cost: 0.5 }]) {
    assert.throws(() => prepareResource({ ...draft, data }, schema));
  }
});

test('objects and refs preserve structured values and parse only complete JSON drafts', () => {
  const schema = { fields: { entries: { type: 'objects', label: '条目' }, cast: { type: 'refs' } } };
  const prepare = (data) => prepareResource({ id: 'demo.story', type: 'demo.Story', data }, schema).data;
  const data = { entries: [{ active: false, costs: [0, 2] }], cast: { guest: 'demo.Guest' } };
  assert.deepEqual(prepare(data), data);
  assert.deepEqual(prepare({ entries: JSON.stringify(data.entries), cast: JSON.stringify(data.cast) }), data);
  assert.deepEqual(prepare({ entries: '[]' }), { entries: [] });
  for (const entries of ['[', '{}', '[null]', '[[]]', '[1]', 'true', '[{},"x"]', [false]]) {
    assert.throws(() => prepare({ entries }), /条目/);
  }
  for (const cast of ['[]', '{"guest":1}', '{"guest":null}', 'null']) {
    assert.throws(() => prepare({ cast }), /cast/);
  }
});
