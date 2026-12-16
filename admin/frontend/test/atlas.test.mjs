import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import test from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import {
  checkGraph, collectNeighborhood, computeFullLayout, computeGroupedLayout, displayLinks, graphFocus, graphFor,
  graphUrl, linkCategory, searchProjection, vertexCategory, vertexMatches,
} from '../src/studio/atlasGraph.ts';

// Load the TSX components in memory, without a Vite server or a browser.
const hook = registerHooks({
  resolve(specifier, context, next) {
    if (specifier === '../api' || specifier === './atlasGraph') specifier += '.ts';
    if (specifier === '../components/TimelinePager') specifier += '.tsx';
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url.endsWith('/atlas.css')) return { format: 'module', source: '', shortCircuit: true };
    if (!url.endsWith('.tsx')) return next(url, context);
    const compilerOptions = { jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext };
    const { outputText } = ts.transpileModule(readFileSync(new URL(url), 'utf8'), { compilerOptions, fileName: url });
    return { format: 'module', source: outputText, shortCircuit: true };
  },
});
const { Atlas } = await import('../src/studio/Atlas.tsx');
hook.deregister();

const snapshot = {
  controlled_id: 'a', characters: { a: { spatial: { scene: 's.1' } }, b: {} },
  scenes: { 's.1': { name: '甲', facilities: { 'f:1': '灯' } }, s2: { name: '乙', facilities: { 'f:1': '灯' } } },
  passages: { door: { a: 's.1', b: 's2', door: 'locked' } }, relationships: { 'a->b': { affection: 0 } },
  graph: { events: { glow: { summary: '亮了', witnesses: ['a'] } }, nodes: { 'a.b': { type: 'pilot.Gem' } } },
};
const base = { version: 'token+1', node: 9, base: '/saves/demo/branches/main', regenerate: true };
const point = (ref, type, ...path) => ({ ref, type, path });
const arc = (source, target, type, path, enabled = true) => ({ source, target, type, enabled, path });
const graph = {
  version: base.version, node: base.node,
  vertices: [point('A', 'core.Character', 'characters', 'a'), point('B', 'core.Character', 'characters', 'b'),
    point('X', 'core.Scene', 'scenes', 's.1'), point('Y', 'core.Scene', 'scenes', 's2'),
    point('fixture', 'core.Facility', 'scenes', 's.1', 'facilities', 'f:1'),
    point('gem', 'pilot.Gem', 'graph', 'nodes', 'a.b'), point('event', 'core.Event', 'graph', 'events', 'glow')],
  links: [arc('A', 'X', 'core.LocatedIn'), arc('X', 'Y', 'core.Passage', ['passages', 'door'], false),
    arc('Y', 'X', 'core.Passage', ['passages', 'door'], false), arc('A', 'B', 'core.Feelings', ['relationships', 'a->b']),
    arc('gem', 'gem', 'pilot.Shine', ['graph', 'edges', 'x.1']), arc('gem', 'gem', 'pilot.Shine', ['graph', 'edges', 'x.2'], false)],
};

test('only studio/1 uses the versioned graph endpoint and rejects mismatched baselines and broken topology', () => {
  assert.equal(graphUrl(base), undefined);
  assert.equal(graphUrl({ ...base, catalog: { format: 'studio/2' } }), undefined);
  assert.equal(graphUrl({ ...base, catalog: { format: 'studio/1' } }), `${base.base}/studio/graph?version=token%2B1&regenerate=true`);
  assert.throws(() => checkGraph(graph, 'other', 9), /基线/);
  assert.throws(() => checkGraph(graph, base.version, 10), /基线/);
  assert.throws(() => checkGraph({ ...graph, vertices: [] }, base.version, 9), /连接/);
  assert.equal(checkGraph(graph, base.version, 9), graph);
});

test('path selections, qualified types, parallel loops and direction survive export; no inferred edges or focus', () => {
  const world = graphFor(snapshot, '世界图', graph);
  assert.equal(world.vertices.size, graph.vertices.length);
  assert.deepEqual(world.links.map(({ type, source, target, enabled, path }) => ({ type, source, target, enabled, path })), graph.links);
  assert.deepEqual(world.vertices.get('fixture').selection, ['facilities', JSON.stringify(['s.1', 'f:1'])]);
  assert.equal(world.vertices.get('fixture').detail, '甲');
  assert.equal(world.vertices.get('gem').type, 'pilot.Gem');
  assert.equal(graphFocus(world, ['graph.events', 'glow'], '世界图').focus.label, '亮了');
  assert.equal(graphFocus(world, ['graph.edges', 'x.2'], '世界图').selectedLink.enabled, false);
  assert.equal(graphFocus(world, ['pending', '0'], '世界图').focus, undefined);
  assert.equal(graphFor(snapshot, '世界图', { vertices: [], links: [] }).vertices.size, 0);
  const map = graphFor(snapshot, '地图', graph);
  assert.deepEqual(map.links.map(l => [l.source, l.target, l.label]), [['X', 'Y', '上锁'], ['Y', 'X', '上锁']]);
  assert.equal(graphFocus(map, ['characters', 'a'], '地图').focus.ref, 'X');
  const rel = graphFor(snapshot, '关系', graph);
  assert.deepEqual(rel.links.map(l => l.selection), [['relationships', 'a->b']]);
});

test('only matching opposite passage arcs share a display link, without changing the topology', () => {
  const { links } = graphFor(snapshot, '世界图', graph);
  const shown = displayLinks(links);
  assert.equal(shown.length, links.length - 1);
  assert.deepEqual(shown[1], { ...links[1], bidirectional: true });
  assert.equal(links[1].bidirectional, undefined);
  assert.deepEqual(shown.slice(2), links.slice(3));
  const [, a, b] = links;
  for (const other of [a, { ...b, enabled: true }, { ...b, path: ['passages', 'other'] }]) {
    assert.deepEqual(displayLinks([a, other]), [a, other]);
  }
});

const renderGraph = (view, selection, data = snapshot) => renderToStaticMarkup(createElement(Atlas, {
  ...base, view, selection, snapshot: data, onSelect() {},
}));

test('map and world show one selectable dashed door with no marker and a single connection row', () => {
  for (const view of ['地图', '世界图']) {
    const html = renderGraph(view, ['passages', 'door']);
    const doors = html.match(/<g class="at-arc"[^>]+data-door="locked".*?<\/g>/g);
    assert.equal(doors.length, 1);
    assert.match(doors[0], /data-active="true" data-off="true"/);
    assert.match(doors[0], /class="at-hit"/);
    assert.doesNotMatch(doors[0], /marker-mid/);
    assert.equal(html.match(/停用 · 上锁/g)?.length, 1);
    if (view === '地图') assert.doesNotMatch(html, /有向连接/);
  }
});

test('reciprocal relationships keep opposite arrows on separate straight lines', () => {
  const html = renderGraph('关系', ['characters', 'a'], { ...snapshot, relationships: { 'a->b': {}, 'b->a': {} } });
  const paths = [...html.matchAll(/<path d="([^"]+)" marker-mid=/g)].map(m => m[1].slice(1).split(/[ L]/).map(Number));
  assert.equal(paths.length, 2);
  for (const [x, y, mx, my, endX, endY] of paths) {
    assert.equal(mx, (x + endX) / 2);
    assert.equal(my, (y + endY) / 2);
  }
  assert.notEqual(paths[0][1], paths[1][1]);
  assert.equal(paths[0][0], paths[1][4]);
});

test('legacy graph distinguishes same-name facilities and preserves event selection', () => {
  const world = graphFor(snapshot, '世界图');
  for (const scene of ['s.1', 's2']) {
    const selected = ['facilities', JSON.stringify([scene, 'f:1'])];
    assert.equal(graphFocus(world, selected, '世界图').focus.ref, `facility:${scene}:f:1`);
  }
  assert.deepEqual(world.vertices.get('event:glow').selection, ['graph.events', 'glow']);
  assert.ok(world.links.some(l => l.type === 'core.Witnessed'));
});

const blocked = new Proxy({}, { get() { assert.fail('perspective accessed director state'); } });
function perspective(local) {
  return renderToStaticMarkup(createElement(Atlas, { ...base, view: '视角', snapshot: blocked, selection: blocked,
    onSelect: () => assert.fail('director selection changed'), perceptions: { here: local, other: { name: '另一场景', cognition: { memories: [{ summary: '他人记忆' }] } } } }));
}

test('native perception keeps feeds, personal memories, actions and unknown field search within one projection', () => {
  const view = { scene: 'hall', name: '大厅', exits: { street: { passage: 'gate', door: 'closed' } },
    evolution: { space: 'native', actions: ['chime.Listen', 'chime.Sleep'], 'clock.x': { value: 0 } },
    sources: { bell: { heard: ['余音'] } }, cognition: { memories: [{ summary: '看见闪光', role: 'core.Witnessed' }] },
    future: { nested: false } };
  const html = perspective(view);
  for (const label of ['搜索当前视角', '关闭', 'gate', 'chime.Listen', 'chime.Sleep', '授权来源 · bell', '余音', '个人记忆', '其他感知字段']) assert.ok(html.includes(label));
  assert.equal(html.match(/看见闪光/g)?.length, 1);
  assert.doesNotMatch(html, /另一场景|他人记忆/);
  assert.deepEqual(searchProjection(view, 'CLOCK.X'), [{ path: ['evolution', 'clock.x', 'value'], value: 0 }]);
  assert.deepEqual(searchProjection(view, 'false'), [{ path: ['future', 'nested'], value: false }]);
  assert.deepEqual(searchProjection(view, '余音')[0].path, ['sources', 'bell', 'heard', '0']);
  assert.deepEqual(searchProjection(view, '他人记忆'), []);
});

test('chime graph space shows projected locations, messages and pending choices without native doors or extra actions', () => {
  const html = perspective({ evolution: { space: 'graph', facet: 'dream', layer: 'night', position: 'node:station',
    name: '车站', exits: { 'node:tower': '钟楼' }, clocks: { night: 12 }, inbox: [{ message: '响铃' }],
    pending: [{ reason: '醒来？', choices: ['chime.Wake'] }], actions: ['chime.Wake'] } });
  for (const label of ['node:station', '车站', 'node:tower', '钟楼', '时钟', '响铃', '待决选择', '醒来？', 'chime.Wake']) assert.ok(html.includes(label));
  assert.doesNotMatch(html, /上锁|开启|关闭|无本地场景|chime.Sleep|他人记忆/);
  assert.doesNotMatch(perspective({ evolution: { space: 'none', facet: 'void' } }), /无本地场景|出口/);
});

test('layout algorithms keep nodes non-overlapping, deterministic, and grouped by view semantics', () => {
  const world = graphFor(snapshot, '世界图', graph);
  const vertices = [...world.vertices.values()];
  const full = computeFullLayout(vertices, world.links, 'A', 640, 360);
  assert.equal(full.points.size, vertices.length);
  const coords = [...full.points.values()];
  for (const p of coords) assert.ok(p.y >= 80, 'top margin clears self-loop arcs');
  for (let i = 0; i < coords.length; i++) {
    for (let j = i + 1; j < coords.length; j++) {
      const overlapX = Math.abs(coords[i].x - coords[j].x) < full.cardWidth + 10;
      const overlapY = Math.abs(coords[i].y - coords[j].y) < 56;
      assert.equal(overlapX && overlapY, false, 'full layout cards do not overlap');
    }
  }
  const second = computeFullLayout(vertices, world.links, 'A', 640, 360);
  assert.deepEqual([...full.points.entries()], [...second.points.entries()]);

  const grouped = computeGroupedLayout(vertices, world.links, 640, 360, '世界图');
  assert.equal(grouped.points.size, vertices.length);
  assert.ok(grouped.groups.some(g => g.label.startsWith('场景')));
  assert.ok(grouped.groups.some(g => g.label.startsWith('人物')));
  assert.ok(grouped.groups.some(g => g.label.startsWith('事件')));

  const map = graphFor({
    ...snapshot,
    scenes: { root: { name: '城市' }, sub: { name: '小巷', parent: 'root' } },
  }, '地图');
  const mapGrouped = computeGroupedLayout([...map.vertices.values()], map.links, 640, 360, '地图');
  assert.deepEqual(mapGrouped.groups.map(g => g.label), ['顶层场景 (1)', '子级 1 (1)']);

  assert.equal(computeFullLayout([], [], '', 640, 360).points.size, 0);
  assert.equal(computeFullLayout([vertices[0]], [], vertices[0].ref, 640, 360).points.size, 1);
});

test('category helpers, neighborhood collection, and vertex filtering classify world graph entities accurately', () => {
  const world = graphFor(snapshot, '世界图', graph);
  assert.equal(vertexCategory(world.vertices.get('A')), 'character');
  assert.equal(vertexCategory(world.vertices.get('X')), 'scene');
  assert.equal(vertexCategory(world.vertices.get('fixture')), 'facility');
  assert.equal(vertexCategory(world.vertices.get('event')), 'event');
  assert.equal(vertexCategory(world.vertices.get('gem')), 'node');
  assert.equal(linkCategory(world.links[0]), 'location');
  assert.equal(linkCategory(world.links[1]), 'passage');
  assert.equal(linkCategory(world.links[3]), 'feeling');
  assert.equal(linkCategory(world.links[4]), 'custom');
  assert.equal(vertexMatches(world.vertices.get('gem'), 'pilot.Gem', 'a.b'), true);
  assert.equal(vertexMatches(world.vertices.get('gem'), 'core.Scene', ''), false);
  const twoHop = collectNeighborhood(world.links, 'A', 2);
  assert.ok(twoHop.has('A') && twoHop.has('X') && twoHop.has('Y'));
});

test('rendered graph shows layout controls, semantic kinds, edge labels, self-loop arcs, and structured focus details', () => {
  const richSnapshot = {
    ...snapshot,
    graph: {
      events: { glow: { summary: '亮了', participants: ['a'], witnesses: ['b'], perspectives: { b: '吓了一跳' } } },
      nodes: { 'a.b': { type: 'pilot.Gem', properties: { charge: 42 }, lifecycle: { kind: 'persistent' } } },
      edges: { self: { source: 'node:a.b', target: 'node:a.b', type: 'pilot.Shine' } },
    },
  };
  const nodeHtml = renderGraph('世界图', ['graph.nodes', 'a.b'], richSnapshot);
  for (const label of ['中心辐射', '全局拓扑', '分类分层', '边标签', 'data-kind="node"', 'charge: 42', '生命周期 · persistent']) {
    assert.ok(nodeHtml.includes(label), `expected ${label} in rendered HTML`);
  }
  assert.match(nodeHtml, /<path d="M[^"]+Q[^"]+Q[^"]+" marker-mid=/, 'self-loop renders upward quadratic loop');
  assert.match(nodeHtml, /<text class="at-arc-label"/, 'edge label renders inside SVG');

  const eventHtml = renderGraph('世界图', ['graph.events', 'glow'], richSnapshot);
  for (const label of ['参与 · a', '目击 · b', '吓了一跳']) {
    assert.ok(eventHtml.includes(label), `expected ${label} in event focus details`);
  }
});
