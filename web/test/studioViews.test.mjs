import assert from 'node:assert/strict'
import test, { after } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const vite = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)), configFile: false, envFile: false,
  esbuild: { jsx: 'automatic' }, optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, watch: null, hmr: false, ws: false },
})
after(() => vite.close())

const { buildEntityGraph } = await vite.ssrLoadModule('/src/studio/GraphViz.tsx')
const { layoutDagLanes } = await vite.ssrLoadModule('/src/studio/DagViz.tsx')
const { buildSandboxedHtml } = await vite.ssrLoadModule('/src/studio/CustomViewHost.tsx')
const { composeStudio, exportStudioConfig, parseStudioConfig } = await vite.ssrLoadModule('/src/studio/schema.ts')
const { toRows } = await vite.ssrLoadModule('/src/studio/studioData.ts')

const summary = {
  pack_digest: [1], schemas: {}, enums: {},
  ops: {
    actions: { 'demo.Confirm': { required_perm: 'write', params: { item: 'ref(node)' } } },
    queries: { 'demo.Links': { root: 'ref(node)' }, 'demo.History': {} },
  },
  views: { 'demo.Readers': { target: 'ref(node)' } },
}

test('schema accepts graph, dag, and custom modules with rewrite and validation roundtrip', () => {
  const raw = {
    format: 'meanwhile.studio/1',
    id: 'demo',
    variables: { root: { label: '根节点', type: 'ref(node)', default: 'a' } },
    actions: { confirm: { op: 'demo.Confirm', defaults: { item: '$root' } } },
    modules: {
      rel_graph: {
        kind: 'query',
        title: '实体关系图',
        source: { op: 'demo.Links', params: { root: '$root' } },
        viz: {
          type: 'graph',
          source_field: 'src',
          target_field: 'dst',
          label_field: 'rel',
          group_field: 'kind',
          click_open_page: { page: 'detail', bind: { target: '$row.dst' } },
        },
      },
      commit_dag: {
        kind: 'query',
        title: '提交轨道',
        source: { op: 'demo.History' },
        viz: {
          type: 'dag',
          id_field: 'sha',
          parent_field: 'parents',
          label_field: 'msg',
          branch_field: 'branches',
          chips_field: 'apis',
          meta_fields: ['author'],
          click_set_var: 'root',
        },
      },
      bridge: {
        kind: 'custom',
        title: '双栏桥接',
        view: 'api-commit-bridge',
        sources: {
          links: { op: 'demo.Links', params: { root: '$root' } },
          readers: { op: 'demo.Readers', params: { target: '$root' } },
        },
        params: { root: '$root' },
        actions: { confirm: 'confirm' },
      },
    },
    workspace: {
      default_tabs: [{ page: 'home', pinned: true }],
      pages: {
        home: {
          title: '总览',
          layout: { type: 'stack', children: [{ module: 'rel_graph' }, { module: 'commit_dag' }, { module: 'bridge' }] },
        },
        detail: {
          title: '详情',
          title_template: '详情 · $target',
          params: { target: { label: '目标', type: 'ref(node)' } },
          layout: { type: 'stack', children: [{ module: 'bridge' }] },
        },
      },
    },
  }
  const parsed = parseStudioConfig(raw)
  const { config, warnings } = composeStudio([parsed], summary)
  assert.deepEqual(warnings, [])
  const exported = parseStudioConfig(exportStudioConfig(config))
  assert.deepEqual(composeStudio([exported], summary).warnings, [])

  assert.throws(() => parseStudioConfig({
    ...raw,
    modules: {
      bad: {
        kind: 'query', title: 'Bad', source: { op: 'demo.History' },
        viz: { type: 'graph', source_field: 'a', target_field: 'b', click_set_var: 'root', click_open_page: { page: 'home' } },
      },
    },
  }), /不能同时设置变量和打开页面/)
  assert.throws(() => parseStudioConfig({
    ...raw,
    modules: { bad: { kind: 'custom', title: 'Bad', view: '../escape' } },
  }), /视图 ID 无效/)
})

test('buildEntityGraph deduplicates nodes, handles cycles and parallel edges', () => {
  const rows = toRows({
    t: 'list',
    v: [
      { t: 'map', v: { src: { t: 'str', v: 'alice' }, dst: { t: 'str', v: 'sword' }, rel: { t: 'str', v: 'holds' }, grp: { t: 'str', v: 'actor' } } },
      { t: 'map', v: { src: { t: 'str', v: 'alice' }, dst: { t: 'str', v: 'sword' }, rel: { t: 'str', v: 'owns' }, grp: { t: 'str', v: 'actor' } } },
      { t: 'map', v: { src: { t: 'str', v: 'sword' }, dst: { t: 'str', v: 'box' }, rel: { t: 'str', v: 'in' }, grp: { t: 'str', v: 'item' } } },
      { t: 'map', v: { src: { t: 'str', v: 'box' }, dst: { t: 'str', v: 'box' }, rel: { t: 'str', v: 'self' }, grp: { t: 'str', v: 'container' } } },
    ],
  })
  const graph = buildEntityGraph(rows, { source_field: 'src', target_field: 'dst', label_field: 'rel', group_field: 'grp' })
  assert.equal(graph.nodes.length, 3)
  assert.equal(graph.edges.length, 4)
  assert.notEqual(graph.edges[0].curve, graph.edges[1].curve)
  const alice = graph.nodes.find(n => n.label === 'alice')
  const sword = graph.nodes.find(n => n.label === 'sword')
  const box = graph.nodes.find(n => n.label === 'box')
  assert.ok(alice.x < sword.x && sword.x < box.x)
})

test('layoutDagLanes tracks forks, merges, and reclaims closed lanes', () => {
  const result = layoutDagLanes([
    { id: 'c5', parents: ['c4', 'c3'] },
    { id: 'c4', parents: ['c2'] },
    { id: 'c3', parents: ['c2'] },
    { id: 'c2', parents: ['c1'] },
    { id: 'c1', parents: [] },
  ])
  assert.equal(result.rows.length, 5)
  assert.equal(result.maxCols, 2)
  assert.equal(result.rows[0].isMerge, true)
  assert.equal(result.rows[0].col, 0)
  assert.equal(result.rows[1].col, 0)
  assert.equal(result.rows[2].col, 1)
  assert.ok(result.rows[2].curves.some(c => c.half === 'bottom' && c.fromCol === 1 && c.toCol === 0))
  assert.equal(result.rows[3].col, 0)
  assert.equal(result.rows[4].isRoot, true)
})

test('buildSandboxedHtml injects strict no-network CSP and channel bootstrap', () => {
  const html = buildSandboxedHtml('<html><head><title>X</title></head><body>hi</body></html>', 'chan-123')
  assert.match(html, /Content-Security-Policy/)
  assert.match(html, /connect-src 'none'/)
  assert.match(html, /default-src 'none'/)
  assert.match(html, /"chan-123"/)
  assert.match(html, /window\.meanwhileView/)
  const fragment = buildSandboxedHtml('<title>First</title><!-- <head> -->', 'chan-123')
  assert.ok(fragment.indexOf('Content-Security-Policy') < fragment.indexOf('<title>'))
})
