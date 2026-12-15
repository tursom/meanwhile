import assert from 'node:assert/strict';
import test from 'node:test';
import { graphProperties } from '../src/studio/graphPropertiesModel.ts';

const ops = ['set', 'increase', 'decrease'];
const binding = collection => ({ collection, fieldPath: ['properties'], mode: 'turn', adapter: 'graph.property_edits' });
const catalog = { format: 'studio/1', bindings: [binding('nodes'), binding('edges')] };
const row = (ctx, name = 'integrity') => graphProperties(ctx).rows.find(r => r.name === name);
const seal = 'node:basalt_seal';

function pilbara() {
  const fields = {
    integrity: { type: 'pilbara.Integrity', label: '玄武岩封印完整度' },
    pressure: { type: 'pilbara.Pressure', label: '井下异常压差', unit: 'hPa' },
  };
  const entries = {
    'pilbara.BasaltSeal': { kind: 'node', definition: { properties: {
      integrity: 'pilbara.seal_integrity', pressure: 'pilbara.pressure_anomaly',
    } } },
    'pilbara.seal_integrity': { kind: 'property', definition: fields.integrity },
    'pilbara.pressure_anomaly': { kind: 'property', definition: fields.pressure },
    'pilbara.Integrity': { kind: 'type', definition: { type: 'Bounded', min: 0, max: 100, operations: ops }, capabilities: [...ops, 'numeric'] },
    'pilbara.Pressure': { kind: 'type', definition: { type: 'Integer', min: -50, max: 50, operations: ops }, capabilities: [...ops, 'numeric'] },
  };
  const graph = { node_types: { 'pilbara.BasaltSeal': { fields } }, nodes: {
    basalt_seal: { type: 'pilbara.BasaltSeal', properties: { integrity: 68, pressure: -8 }, lifecycle: null },
  } };
  return { snapshot: { graph }, types: { entries }, catalog, draft: { minutes: 0 }, selection: ['graph.nodes', 'basalt_seal'] };
}

function edge(definition, value) {
  const fields = { 'field-x': { type: 'local.Value' } };
  const entries = {
    'graph.Link': { kind: 'edge', definition: { fields } },
    'local.Value': { kind: 'type', definition, capabilities: definition.operations ?? ['set'] },
  };
  const graph = { edge_types: { 'graph.Link': { fields } }, edges: {
    'a-b': { type: 'graph.Link', properties: { 'field-x': value }, enabled: true },
  } };
  return { snapshot: { graph }, types: { entries }, catalog, draft: {}, selection: ['graph.edges', 'a-b'] };
}

test('pilbara: minimal edits, exact aliases and units, immutable per-key undo', () => {
  const ctx = pilbara();
  const original = structuredClone(ctx);
  assert.equal(row(ctx).label, '玄武岩封印完整度');
  assert.equal(row(ctx, 'pressure').unit, 'hPa');
  const first = row(ctx).write(65);
  assert.deepEqual(first, { minutes: 0, graph: { property_edits: { [seal]: { integrity: 65 } } } });
  assert.deepEqual(ctx, original);
  const second = row({ ...ctx, draft: first }, 'pressure').write({ decrease: 2 });
  assert.deepEqual(second.graph.property_edits[seal], { integrity: 65, pressure: { decrease: 2 } });
  assert.deepEqual(row({ ...ctx, draft: second }, 'pressure').retract(), first);
  assert.deepEqual(row({ ...ctx, draft: first }).retract(), ctx.draft);
  assert.equal(row(ctx).write(0).graph.property_edits[seal].integrity, 0);
});

test('binding is explicit, versioned, unambiguous and collection-specific', () => {
  const ctx = pilbara();
  const b = binding('nodes');
  for (const update of [undefined, { ...catalog, format: 'studio/2' }, ...[
    [], [binding('edges')], [b, b], [{ ...b, adapter: 'other' }], [{ ...b, mode: 'author' }],
    [{ ...b, fieldPath: ['properties', 'integrity'] }], [b, { ...b, mode: 'author' }],
  ].map(bindings => ({ format: 'studio/1', bindings }))]) {
    const field = row({ ...ctx, catalog: update });
    assert.equal(field.base, 68);
    assert.ok(field.blocked);
    assert.equal(field.write(65), ctx.draft);
  }
  assert.equal(graphProperties({ ...ctx, selection: ['graph.events', 'basalt_seal'] }), null);
});

test('operations intersect reflection and definition; invalid direct values and deltas never write', () => {
  const ctx = pilbara();
  for (const v of [null, undefined, false, '65', -1, 101, 1.5, [], {}, { set: 65 }, { increase: 0 },
    { increase: 33 }, { decrease: 69 }, { increase: '2' }, { increase: 1, decrease: 1 }, { decrease: -1 }])
    assert.equal(row(ctx).write(v), ctx.draft);
  const entry = ctx.types.entries['pilbara.Integrity'];
  entry.definition.operations = ['increase', 'decrease'];
  entry.capabilities = ['numeric', 'set', 'increase'];
  assert.deepEqual(row(ctx).operations, ['increase']);
  assert.equal(row(ctx).write(50), ctx.draft);
  assert.equal(row(ctx).write({ decrease: 1 }), ctx.draft);
  assert.deepEqual(row(ctx).write({ increase: 1 }).graph.property_edits[seal], { integrity: { increase: 1 } });
  entry.definition.operations = [];
  assert.equal(row(ctx).write({ increase: 1 }), ctx.draft);
});

test('locks, unknown or contradictory metadata and protected relations fail closed', () => {
  for (const policy of ['rule_only', 'author_only', 'immutable']) {
    const ctx = pilbara();
    ctx.snapshot.author = { mode: true, locks: { l: { target: seal, field: 'integrity', policy } } };
    assert.equal(row(ctx).write(65), ctx.draft);
    assert.equal(row(ctx).write({ decrease: 1 }), ctx.draft);
    assert.equal(row(ctx, 'pressure').write(-45).graph.property_edits[seal].pressure, -45);
  }
  for (const change of [c => delete c.types.entries['pilbara.Integrity'],
    c => delete c.types.entries['pilbara.seal_integrity'], c => delete c.types.entries['pilbara.Integrity'].capabilities,
    c => { c.types.entries['pilbara.Integrity'].definition.type = 'Resource'; },
    c => { c.snapshot.definitions = { types: { 'pilbara.Integrity': { type: 'Bounded', operations: [] } } }; },
    c => delete c.snapshot.graph.node_types['pilbara.BasaltSeal']]) {
    const ctx = pilbara();
    change(ctx);
    assert.equal(row(ctx).write(65), ctx.draft);
  }
  const ctx = edge({ type: 'Text' }, 'slot');
  ctx.snapshot.rewrites = { ledgers: { stock: { relations: ['graph.Link'] } } };
  assert.equal(row(ctx, 'field-x').write('other'), ctx.draft);
  ctx.snapshot.graph.edges['a-b'].type = 'composition.HasPart';
  assert.match(graphProperties(ctx).reason, /专用动作/);
});

test('declarations including removal conflict; retraction preserves unrelated edits and invalid entries', () => {
  const ctx = pilbara();
  for (const declaration of [null, { type: 'pilbara.BasaltSeal' }]) {
    const graph = { nodes: { basalt_seal: declaration }, property_edits: { [seal]: { removed: null }, 'edge:e': { ok: false } } };
    ctx.draft = { graph: { ...graph, property_edits: { ...graph.property_edits, [seal]: { integrity: 0, removed: null } } } };
    assert.equal(row(ctx).write(10), ctx.draft);
    assert.deepEqual(row(ctx).retract(), { graph });
    assert.equal(row(ctx, 'removed').write(1), ctx.draft);
  }
  for (const graph of [null, { property_edits: [] }, { property_edits: { [seal]: null } }, { node_types: { 'pilbara.BasaltSeal': null } }]) {
    ctx.draft = { graph };
    assert.equal(row(ctx).write(65), ctx.draft);
  }
});

test('pilbara time rules and due timers are distinct from pre-turn graph adjustments', () => {
  const ctx = pilbara();
  ctx.snapshot.rulesets = [{ rules: [{ on: 'time_elapsed', id: 'seal_suction',
    select: { kind: 'node', type: 'pilbara.BasaltSeal' }, effects: [{ field: 'pressure' }] }] }];
  assert.ok(!row(ctx, 'pressure').blocked);
  ctx.draft.minutes = 1;
  assert.match(row(ctx, 'pressure').blocked, /seal_suction/);
  ctx.snapshot.world = { elapsed_minutes: 5 };
  ctx.snapshot.timers = { due: { owner: seal, field: 'integrity', due: 6 } };
  assert.equal(row(ctx).write(65), ctx.draft);
  ctx.draft.timers = { due: null };
  ctx.snapshot.graph.rules = { flow: { kind: 'adjust', target: 'pilbara.BasaltSeal', field: 'integrity' } };
  assert.deepEqual(row(ctx).write({ decrease: 69 }).graph.property_edits[seal], { integrity: { decrease: 69 } });
});

test('local edge scalars keep false, exact decimal strings, enum choices and valid reference IDs', () => {
  for (const [spec, base, good, bad] of [
    [{ type: 'Boolean' }, true, false, 0], [{ type: 'Text' }, 'x', '字'.repeat(256), '  '],
    [{ type: 'Enum', values: ['one', 'two'] }, 'one', 'two', 'three'],
    [{ type: 'Decimal', places: 12, min: -1, max: 100000 }, '1', '-0.10', '100000.000000000001'],
    [{ type: 'Reference', target: 'items' }, 'a', 'b', 'c'],
  ]) {
    const ctx = edge(spec, base);
    ctx.snapshot.items = { a: {}, b: {} };
    ctx.snapshot.characters = { c: {} };
    const field = row(ctx, 'field-x');
    assert.equal(field.write(bad), ctx.draft);
    assert.equal(field.write({ increase: 1 }), ctx.draft);
    ctx.draft = field.write(good);
    assert.deepEqual(ctx.draft, { graph: { property_edits: { 'edge:a-b': { 'field-x': good } } } });
    assert.deepEqual(row(ctx, 'field-x').retract(), {});
  }
});
