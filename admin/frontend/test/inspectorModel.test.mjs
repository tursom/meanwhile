import assert from 'node:assert/strict';
import test from 'node:test';
import { inspect, ownerOf, subject } from '../src/studio/inspectorModel.ts';

test('outline discovers graph collections, not turn commands, and preserves qualified IDs', () => {
  const graph = { events: {}, nodes: {}, edges: {}, node_types: { 'graph.Gem': {} }, extra: { example: {} }, version: 1 };
  const draft = { graph: { nodes: { gem: { type: 'graph.Gem' } }, recall: { a: 'glow' }, property_edits: {} } };
  const m = inspect({ snapshot: { graph }, draft, schema: {} });
  assert.deepEqual(m.outlineGroups.filter(g => g.startsWith('graph.')),
    ['graph.events', 'graph.nodes', 'graph.edges', 'graph.node_types', 'graph.extra']);
  assert.deepEqual(m.ids('graph.nodes'), ['gem']);
  assert.equal(m.graphRecord('graph.nodes', 'gem').hint, 'graph.Gem');
  assert.equal(m.base('graph.node_types', 'graph.Gem'), graph.node_types['graph.Gem']);
  assert.deepEqual(subject('node:gem'), ['graph.nodes', 'gem']);
  assert.equal(ownerOf(['graph.edges', 'link']), 'edge:link');
});

test('event declarations replace rather than merge; a removal keeps the original searchable', () => {
  const event = { summary: 'Light', witnesses: ['keeper'] };
  const snapshot = { graph: { events: { old: event, glow: event } }, characters: { keeper: { name: 'Anna' } } };
  const draft = { graph: { events: { old: null, glow: { summary: 'Rain' } } } };
  const m = inspect({ snapshot, draft, schema: {} });
  const old = m.graphRecord('graph.events', 'old');
  assert.equal(old.label, 'Light');
  assert.equal(old.hint, '待移除');
  assert.ok(old.changed && old.search.includes('Anna'));
  const glow = m.graphRecord('graph.events', 'glow');
  assert.equal(glow.label, 'Rain');
  assert.ok(!glow.search.includes('keeper'));
});
