import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

// Load the actual TSX modules without starting a listener or writing a production bundle.
const vite = await createServer({ root: fileURLToPath(new URL('..', import.meta.url)), configFile: false,
  server: { middlewareMode: true, hmr: false, watch: null }, optimizeDeps: { noDiscovery: true }, esbuild: { jsx: 'automatic' } });
after(() => vite.close());
const { authorOptions } = await vite.ssrLoadModule('/src/studio/Author.tsx');
const { assistantOptions } = await vite.ssrLoadModule('/src/studio/Assistant.tsx');
const { executionDraft, checkedIntent } = await vite.ssrLoadModule('/src/studio/execution.ts');
const { queryOptions } = await vite.ssrLoadModule('/src/studio/Tools.tsx');
const { exportOptions } = await vite.ssrLoadModule('/src/components/CharacterExport.tsx');

test('author allows known adapters only; nested rule choices and limits come from schema', () => {
  assert.ok(authorOptions().kinds.status);
  assert.equal(authorOptions().kinds.install_types, undefined);
  const rule = { properties: { op: { const: 'rule' }, conditions: { maxItems: 2,
    items: { discriminator: { mapping: { eq: 'a', unknown: 'b' } } } },
    effect: { anyOf: [{ discriminator: { mapping: { add: 'a', unknown: 'b' } } }] } } };
  const menu = authorOptions({ author: { operations: { rule, patch: { properties: { op: { const: 'patch' } } } }, maxOperations: 3 } });
  assert.deepEqual(Object.keys(menu.kinds), ['rule']);
  assert.deepEqual(Object.keys(menu.conditions), ['eq']);
  assert.deepEqual(Object.keys(menu.effects), ['add']);
  assert.equal(menu.maxConditions, 2);
  assert.equal(menu.maxOperations, 3);
  assert.deepEqual(authorOptions({}).kinds, {});
  assert.deepEqual(authorOptions({ author: { operations: {
    install_types: { properties: { op: { const: 'install_types' } } },
    define: { properties: { op: { const: 'define' } } },
  } } }).kinds, {});
});

test('assistant intersects modes with player restrictions and fields with scoped drafts', () => {
  const operations = { assistant: { enabled: true, modes: ['partial', 'check', 'unknown'],
    fields: ['routes', 'unknown'], maxInstruction: 123 } };
  const options = assistantOptions({ operations, draft: {} });
  assert.deepEqual(options.fields, ['routes']);
  assert.deepEqual(options.modes, ['partial', 'check']);
  assert.equal(options.max, 123);
  assert.equal(assistantOptions({ operations, draft: {}, player: true }).enabled, false);
  assert.deepEqual(assistantOptions({ operations, draft: { advance: {} } }).modes, ['check']);
  assert.deepEqual(assistantOptions({ draft: {}, player: true }).modes, ['full']);
});

test('only explicit execution selects the full-only action check without a model', () => {
  const options = (execution, player = false) => assistantOptions({ draft: {}, player,
    operations: { assistant: { enabled: true, modes: ['check', 'full'], execution } } });
  assert.equal(options('true').execution, false);
  assert.equal(assistantOptions({ draft: {} }).execution, false);
  assert.equal(options(true).enabled, true);
  assert.deepEqual(options(true).modes, ['full']);
  assert.equal(options(true, true).enabled, true);
});

test('action checks preserve original input and plan, never silently discard edits', () => {
  const input = '  等一下\n';
  const actions = [{ id: 'first', type: 'example.Wait' }];
  const draft = { input, actions, narration: '', changes: {}, routes: [], graph: null };
  assert.deepEqual(executionDraft(draft), { input, actions, minutes: 0 });
  assert.equal(draft.narration, '');
  assert.deepEqual(executionDraft({ input, narration: [], minutes: 3 }), { input, minutes: 3 });
  for (const edit of [{ narration: '手写' }, { narration: [{ text: '手写' }] }, { changes: { world: {} } },
                      { simulation: { director_replies: { a: null } } }, { other: false }, { other: 0 }]) {
    assert.throws(() => executionDraft({ ...draft, ...edit }), /草稿已保留/);
  }
  for (const bad of [{ input: ' ' }, { minutes: -1 }, { minutes: null }, { actions: {} }, { actions: [null] }]) {
    assert.throws(() => executionDraft({ ...draft, ...bad }));
  }
});

test('only a version-matched, well-formed ordinary intent reaches confirmation', () => {
  const intent = { input: '等一下\n', minutes: 2 };
  const answer = { version: 'v1', status: 'requires_execution', intent };
  const check = patch => checkedIntent({ ...answer, ...patch }, 'v1', intent.input);
  assert.deepEqual(check({}), intent);
  assert.equal(check({ status: 'blocked' }), null);
  for (const patch of [{ version: 'v2' }, { status: 'ready' }, { intent: undefined },
                       { intent: { ...intent, input: intent.input.trim() } }, { intent: { ...intent, commands: [] } },
                       { intent: { ...intent, minutes: 0.5 } }]) assert.throws(() => check(patch));
});

test('query suggestions follow the HTTP allowlist and advertised parameters', () => {
  const params = (...names) => ({ parameters: names.map(name => ({ name })) });
  const queries = ['graph', 'scene'];
  const graph = { ...params('--node'), subcommands: { simulation: params('--subject'), preview: params('--brief'), extra: params() } };
  const catalog = { format: 'studio/1', operations: { queries: { graph, commit: params() } } };
  const options = queryOptions({ queries, catalog });
  assert.deepEqual(options.commands, ['graph']);
  assert.deepEqual(options.filters, ['--subject']);
  assert.ok(options.shortcuts('graph').includes('extra'));
  assert.ok(!options.shortcuts('graph').includes('preview --director'));
  assert.equal(options.director, false);
  assert.deepEqual(queryOptions({ queries, catalog: { format: 'other' } }).commands, queries);
});

test('export only emits supported groups and flags, splitting body keys using server metadata', () => {
  const legacy = exportOptions();
  assert.deepEqual(legacy.split(['weight', 'health']), { snapshot: ['weight'], body: ['health'] });
  const spec = exportOptions({ ...legacy, groups: ['body', 'private'], flags: ['opening', 'unknown'], snapshot: ['weight'] });
  assert.deepEqual(spec.groups, ['body']);
  assert.deepEqual(spec.flags, ['opening']);
  assert.deepEqual(spec.split(['height', 'weight']), { snapshot: ['weight'], body: ['height'] });
  assert.equal(exportOptions({ format: 'other' }), undefined);
});
