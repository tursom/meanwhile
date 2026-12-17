import assert from 'node:assert/strict';
import test from 'node:test';
import { buildAtlas, focusDefinition, groupDefinitions, searchDefinitions } from '../src/studio/atlasModel.ts';

function summary() {
  return {
    pack_digest: Array(32).fill(1),
    schemas: {
      'km.api.Clause': { id: 9, schema: { target: 'node', requires: [0, 15], fields: {
        days: { type: 'int', min: 0, max: 100, default: 0 },
        source: { type: 'str', min: null, max: null, default: '' },
      } } },
      'std.time_wall.ObservedAt': { id: 0, schema: { target: 'node', fields: {} } },
      'std.time_wall.EffectiveInterval': { id: 15, schema: { target: 'node' } },
      'std.spatial.Passage': { id: 3, schema: { target: 'edge', edge_index: true, ephemeral: false,
        role: 'primary', fields: { open: { type: 'bool', default: false } } } },
      'std.spatial.Lock': { id: 2, schema: { target: 'edge', requires: [3], fields: { key: { type: 'ref(node)' } } } },
    },
    ops: {
      actions: { 'std.spatial.Move': { params: { actor: 'ref(node)', via: 'ref(edge)' }, required_perm: 'write' } },
      queries: { 'km.api.Clause': { created: 'int' } },
    },
    views: { 'km.api.Clause': {} },
  };
}

test('join component IDs in both directions across namespaces, independent of order', () => {
  const input = summary();
  const original = structuredClone(input);
  const model = buildAtlas(input);
  assert.deepEqual(model.links.map(({ source, target }) => [source.name, target.name]), [
    ['km.api.Clause', 'std.time_wall.ObservedAt'], ['km.api.Clause', 'std.time_wall.EffectiveInterval'],
    ['std.spatial.Lock', 'std.spatial.Passage'],
  ]);
  const focus = focusDefinition(model, model.items, '');
  assert.equal(focus.name, 'km.api.Clause');
  const { dependencies } = model.adjacent.get(focus.key);
  assert.deepEqual(dependencies.map(node => node.component.id), [0, 15]);
  assert.deepEqual(model.adjacent.get(dependencies[0].key).dependents, [focus]);
  assert.deepEqual(input, original);
});

test('inspect compiled ranges, defaults, edge index, target and lifecycle without losing falsy values', () => {
  const { items } = buildAtlas(summary());
  const { fields } = items.find(item => item.name === 'km.api.Clause');
  assert.deepEqual(fields, [
    { name: 'days', type: 'int', min: 0, max: 100, defaultValue: '0' },
    { name: 'source', type: 'str', defaultValue: '""' },
  ]);
  const passage = items.find(item => item.label === 'Passage');
  assert.equal(passage.kind, 'relation');
  assert.equal(passage.component.edgeIndex, true);
  assert.equal(passage.component.ephemeral, false);
  assert.equal(passage.fields[0].defaultValue, 'false');
});

test('same name in different catalogs remains distinct and parameter references never produce component links', () => {
  const model = buildAtlas(summary());
  assert.deepEqual(model.counts, { component: 3, relation: 2, action: 1, query: 1, view: 1 });
  const matches = searchDefinitions(model.items, 'clause', '');
  assert.equal(new Set(matches.map(i => i.key)).size, 3);
  const selected = focusDefinition(model, matches, 'query:km.api.Clause');
  assert.deepEqual(selected.fields, [{ name: 'created', type: 'int' }]);
  const [move] = searchDefinitions(model.items, ' 写入   VIA  ref(edge) ', 'action');
  assert.equal(move.permission, 'write');
  assert.deepEqual(model.adjacent.get(move.key).dependencies, []);
  assert.deepEqual(model.adjacent.get(move.key).dependents, []);
});

test('search before grouping; fall back to a visible definition after filtering', () => {
  const model = buildAtlas(summary());
  const matched = searchDefinitions(model.items, 'STD.spatial', '');
  assert.deepEqual([...groupDefinitions(matched, 'kind').keys()], ['关系', '动作']);
  assert.deepEqual([...groupDefinitions(matched, 'namespace').keys()], ['std.spatial']);
  const filtered = searchDefinitions(model.items, 'key', 'relation');
  assert.equal(focusDefinition(model, filtered, 'query:km.api.Clause').name, 'std.spatial.Lock');
  assert.equal(searchDefinitions(model.items, 'key', 'component').length, 0);
  assert.equal(focusDefinition(model, [], 'query:km.api.Clause'), undefined);
});

test('empty summary, unknown fields and unresolved dependency IDs do not fabricate definitions', () => {
  const input = { pack_digest: [], schemas: {}, ops: { actions: {}, queries: {} }, views: {} };
  assert.equal(buildAtlas(input).items.length, 0);
  input.schemas.Unit = { id: 5, schema: { target: 'any', role: 'auxiliary', requires: [66, 66], fields: null } };
  const { items, adjacent, links } = buildAtlas(input);
  assert.equal(items.length, 1);
  assert.equal(items[0].component.target, '节点或关系');
  assert.equal(items[0].component.role, '辅助组件');
  assert.deepEqual(items[0].fields, []);
  assert.deepEqual(adjacent.get(items[0].key).missing, [66]);
  assert.deepEqual(links, []);
});
