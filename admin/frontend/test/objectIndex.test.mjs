import assert from 'node:assert/strict';
import test from 'node:test';
import { buildIndex, matchesEntry, selectionFor } from '../src/studio/objectIndex.ts';

test('facilities are distinct and retain their owner, path and engine reference', () => {
  const scenes = { a: { name: '甲', facilities: { desk: '桌' } }, b: { name: '乙', facilities: { desk: '桌' } } };
  const path = ['scenes', 'a', 'facilities', 'desk'];
  const index = buildIndex({ scenes }, { format: 'studio/1', objects: [{ path, ref: 'facility:a:desk' }] });
  assert.equal(index.groups.get('facilities').entries.length, 2);
  const row = index.get(index.references.get('facility:a:desk'));
  assert.deepEqual(row.parent, ['scenes', 'a']);
  assert.deepEqual(row.path, path);
  assert.ok(matchesEntry(row, '甲'));
  assert.notDeepEqual(selectionFor(path), selectionFor(['scenes', 'b', 'facilities', 'desk']));
});

test('unknown keys, arrays and metadata fall back to searchable snapshot records without guessing write paths', () => {
  const snapshot = JSON.parse('{"foo.bar":{"x.y":{"text":"Needle","nested":{"other":"Water"}},"__proto__":false},"pending":[{"due":0}],"extra":null}');
  const meta = { format: 'studio/1', collections: [{ path: ['foo.bar'], titleField: 'text', label: '新增数据' }] };
  const index = buildIndex(snapshot, meta);
  const key = selectionFor(['foo.bar', 'x.y']);
  assert.equal(index.get(key).label, 'Needle');
  assert.ok(matchesEntry(index.get(key), 'water'));
  assert.equal(index.get(selectionFor(['foo.bar', '__proto__'])).value, false);
  assert.equal(index.get(selectionFor(['pending', '0'])).hint, '第 0 分钟');
  assert.equal(index.get(selectionFor(['extra'])).value, null);
  assert.equal(buildIndex(snapshot, { ...meta, format: 'studio/2' }).get(key).label, 'x.y');
  assert.notDeepEqual(key, selectionFor(['foo', 'bar.x.y']));
});

test('runtime domains do not share identities or search inside the locked catalog', () => {
  const index = buildIndex({ graph: { nodes: { gate: {} } }, evolution: { graph: { nodes: { gate: {} } } },
    resources: { waiting: { guest: { name: 'Visitor' } }, catalog: { text: 'secret-text' } } });
  assert.equal(index.get(['graph.nodes', 'gate']).label, 'gate');
  assert.ok(index.get(selectionFor(['evolution', 'graph'])));
  assert.equal(index.get(selectionFor(['resources', 'waiting', 'guest'])).label, 'Visitor');
  assert.ok(!matchesEntry(index.get(selectionFor(['resources', 'catalog'])), 'secret-text'));
});
