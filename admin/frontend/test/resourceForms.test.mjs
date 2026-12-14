import test from 'node:test';
import assert from 'node:assert/strict';
import { customSchemas, fieldGroups, newResource, prepareResource, visibleResources } from '../src/resourceForms.ts';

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
    id: 'life.', type: 'base.Card', data: { active: false, cost: 0, tags: [] },
  });
});

test('preserve sparse overrides and reject incomplete or invalid field values', () => {
  const draft = { id: 'life.Child', type: 'base.Card', extends: 'base.Parent', data: { info: '{"x":false}' } };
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
