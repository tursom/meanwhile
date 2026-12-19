import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { parse } from 'yaml'
import {
  composeStudio, exportStudioConfig, parseStudioConfig,
  type LayoutNode, type ModuleSpec, type StudioConfig,
} from '../src/studio/schema.ts'

type Summary = Parameters<typeof composeStudio>[1]
const node = 'ref(node)'
const summary: Summary = {
  pack_digest: [], schemas: {}, views: { Position: { actor: node } },
  ops: {
    queries: { All: {}, Find: { n: 'int' } },
    actions: {
      Edit: { params: { id: node }, required_perm: 'write' },
      Other: { params: { id: node }, required_perm: 'read' },
    },
  },
}
function source(id: string, patch: Partial<StudioConfig> = {}): StudioConfig {
  return { format: 'meanwhile.studio/1', id, workspace: { pages: {}, default_tabs: [] }, ...patch }
}
function page(layout: LayoutNode) {
  return { pages: { p: { title: 'Page', layout } }, default_tabs: [{ page: 'p' }] }
}
function raw(op = 'All', params = {}): ModuleSpec {
  return { kind: 'query', title: 'Data', source: { op, params }, viz: { type: 'raw' } }
}
function sidecar(path: string) {
  const url = new URL(`../../packs/${path}/studio.yaml`, import.meta.url)
  return parseStudioConfig(parse(readFileSync(url, 'utf8')))
}

test('源校验拒绝未知字段、越界、非法联合分支、重绑内置项及危险引用', () => {
  const input = source('example')
  const bad = [
    null, [], {}, { ...input, id: 'a:b' }, { ...input, format: 'meanwhile.studio/2' },
    { ...input, order: Infinity }, { ...input, scripts: [] }, { ...input, match_packs: [false] },
    { ...input, variables: { row: { label: 'a', type: 'str' } } },
    { ...input, variables: { x: { label: 'a', type: 'bool', default: 'true' } } },
    { ...input, actions: { 'other:act': { op: 'Edit' } } },
    { ...input, actions: { a: { op: 'Edit', auto_run: true } } },
    { ...input, modules: { m: { ...raw(), action: 'edit' } } },
    { ...input, modules: { m: { ...raw(), viz: { type: 'kv', fields: [
      { field: 'item', click_set_var: 'x', click_open_page: { page: 'other' } },
    ] } } } },
    { ...input, tool_windows: [{ id: 'builtin.resume', default_dock: 'hidden', module: 'data' }] },
    { ...input, tool_windows: [{ id: 'builtin.resume', default_dock: 'left', builtin: 'builtin.timeline' }] },
    { ...input, tool_windows: [{ id: 'builtin.resume', default_dock: 'left', builtin: 'builtin.resume', title: 'fake' }] },
    { ...input, tool_windows: Array(2).fill({ id: 'win', default_dock: 'left', module: 'data' }) },
    { ...input, workspace: { ...input.workspace, pages: { 'builtin.atlas': { title: 'fake', builtin: 'builtin.atlas' } } } },
    { ...input, workspace: { ...input.workspace, default_tabs: [{ page: 'p', params: { n: '$revision' } }] } },
    ...['$row.id', 'prefix $x', '$x + 1', '$var.x', '$row', '$fn()'].map(n => ({ ...input, modules: { m: raw('Find', { n }) } })),
  ]
  for (const value of bad) assert.throws(() => parseStudioConfig(value), Error, JSON.stringify(value))
  const cycle: Record<string, unknown> = {}
  cycle.self = cycle
  assert.throws(() => parseStudioConfig({ ...input, modules: { m: raw('Find', cycle) } }))
})

test('float 变量、带标签的字面量和表单文本可绑定到 float，不放宽整数校验', () => {
  const variables = { x: { label: '系数', type: 'float' as const, default: 1e100 } }
  const pack = source('ui', { variables, modules: { m: raw('Scale', {
    factor: '$x', samples: [1.25, '-2e-3', { t: 'float', v: 1e100 }],
  }) } })
  const ops = { ...summary.ops, queries: { Scale: { factor: 'float', samples: 'list(float)' } } }
  assert.deepEqual(composeStudio([parseStudioConfig(pack)], { ...summary, ops }).warnings, [])
  for (const value of [true, '1.25', NaN, Infinity]) {
    assert.throws(() => parseStudioConfig({ ...pack, variables: { x: { ...variables.x, default: value } } }))
  }
  assert.throws(() => parseStudioConfig({ ...pack, order: 2 ** 53 }))
})

test('容器深度按容器而非叶子计数；装饰只属于对应父容器', () => {
  const stack: LayoutNode = { type: 'stack', children: [{ module: 'data' }] }
  const grid: LayoutNode = { type: 'grid', columns: 2, children: [{ ...stack, span: 2 }] }
  const tabs: LayoutNode = { type: 'tabs', children: [{ ...grid, title: 'ok' }] }
  const validate = (layout: unknown) => parseStudioConfig(source('ui', { workspace: page(layout as LayoutNode) }))
  assert.doesNotThrow(() => validate(tabs))
  for (const layout of [
    { type: 'stack', children: [tabs] }, { type: 'stack', children: [] },
    { ...grid, children: [{ module: 'data', span: 3 }] }, { ...stack, children: [{ module: 'a', span: 1 }] },
    { type: 'tabs', children: [grid] }, { type: 'split', direction: 'vertical', children: [grid], ratios: [1, 1] },
    { type: 'split', direction: 'vertical', children: [grid], ratios: [0] },
  ]) assert.throws(() => validate(layout))
})

test('仅 fallback 自动打开原始台和图谱；所有内置工具窗补齐，调整位置可往返', () => {
  const { config, warnings } = composeStudio([], summary)
  assert.deepEqual(warnings, [])
  assert.deepEqual(config.workspace.default_tabs.map(t => t.page), ['builtin.raw_workbench', 'builtin.atlas'])
  assert.deepEqual(Object.fromEntries(config.tool_windows!.map(t => [t.id, t.default_dock])), {
    'builtin.variables': 'left', 'builtin.atlas_dir': 'left', 'builtin.inspector': 'right',
    'builtin.action_runner': 'right', 'builtin.timeline': 'bottom', 'builtin.resume': 'bottom',
    'builtin.receipts': 'bottom', 'builtin.raw_workbench': 'hidden',
  })
  const override = source('custom', { tool_windows: [
    { id: 'builtin.timeline', builtin: 'builtin.timeline', default_dock: 'right' },
  ] })
  const composed = composeStudio([override], summary).config
  assert.deepEqual(composed.workspace.default_tabs, [])
  assert.equal(composed.tool_windows?.length, 8)
  const saved = parseStudioConfig(exportStudioConfig(composed))
  assert.deepEqual(saved.workspace.pages, {})
  assert.deepEqual(saved.tool_windows, override.tool_windows)
  assert.deepEqual(composeStudio([saved], summary).config, composed)
})

test('按 order、ID 拼接；重名局部项不串用，跨包、嵌套和内联引用可导出再装配', () => {
  const a = source('a', {
    order: 2, actions: { edit: { op: 'Edit' } }, modules: { data: raw() },
    workspace: page({ type: 'stack', children: [{ module: 'data' }] }),
  })
  const b = source('b', {
    order: 1, actions: { edit: { op: 'Other' } },
    modules: { data: { kind: 'form', action: 'a:edit', title: 'Edit' } },
    tool_windows: [{ id: 'win', default_dock: 'left', module: { kind: 'form', title: 'Other', action: 'edit' } }],
    workspace: {
      pages: { p: { title: 'Another', toolbar: ['edit', 'a:edit'], layout: { type: 'stack', children: [
        { module: 'a:data' }, { module: 'data' },
        { module: { title: 'Links', kind: 'query', source: { op: 'All' }, viz: {
          type: 'table', columns: [{ field: 'x', click_open_page: { page: 'a:p' } }],
          row_actions: [{ label: 'Edit', action: 'edit', bind: { id: '$row.x' } }],
        } } },
      ] } } },
      default_tabs: [{ page: 'p' }, { page: 'a:p', pinned: true }],
    },
  })
  const original = structuredClone([a, b])
  const { config, warnings } = composeStudio([a, b], summary)
  assert.deepEqual(warnings, [])
  assert.deepEqual([a, b], original)
  assert.deepEqual(config.workspace.default_tabs, [{ page: 'b:p' }, { page: 'a:p', pinned: true }])
  assert.equal(config.actions!['a:edit'].op, 'Edit')
  assert.equal(config.actions!['b:edit'].op, 'Other')
  assert.equal(config.modules!['b:data'].action, 'a:edit')
  assert.equal(config.tool_windows![0].id, 'b:win')
  const saved = parseStudioConfig(exportStudioConfig(config))
  assert.equal(Object.keys(saved.workspace.pages).length, 2)
  assert.equal(Object.keys(saved.actions!).length, 2)
  assert.deepEqual(composeStudio([saved], summary).warnings, [])
  const p = saved.workspace.pages[saved.workspace.default_tabs[0].page]
  assert.ok(!p.builtin && p.toolbar)
  assert.deepEqual(p.toolbar.map(k => saved.actions![k].op), ['Other', 'Edit'])
  const leaf = p.layout.children[2]
  assert.ok('module' in leaf && typeof leaf.module !== 'string' && leaf.module.viz?.type === 'table')
  assert.equal(leaf.module.viz.columns[0].click_open_page?.page, saved.workspace.default_tabs[1].page)
  assert.equal(leaf.module.viz.row_actions?.[0].action, p.toolbar[0])
  assert.deepEqual(composeStudio([{ ...a, order: 1 }, b], summary).config.workspace.default_tabs[0], { page: 'a:p' })
})

test('默认标签不借用全局变量，不提前合并不同作用域的引用，首个有效声明决定固定状态', () => {
  const ref = { t: 'ref', v: { origin: 'persistent', scope: 'studio', id: { kind: 'node', id: 'A' } } }
  const item = source('rpg', {
    variables: { actor: { type: node, label: '角色', default: 'A' } },
    workspace: {
      pages: { detail: { title: '角色', title_template: '角色 · $actor', params: { actor: { type: node, label: '角色' } },
        layout: { type: 'stack', children: [{ module: raw('Position', { actor: '$actor' }) }] } } },
      default_tabs: [
        { page: 'detail' }, { page: 'detail', params: { actor: 'A' }, pinned: false },
        { page: 'detail', params: { actor: 'A' }, pinned: true }, { page: 'detail', params: { actor: ref } },
      ],
    },
  })
  const { config, warnings } = composeStudio([item], summary)
  assert.equal(warnings.length, 1)
  assert.match(warnings[0], /缺少参数 actor/)
  assert.deepEqual(config.workspace.default_tabs, [
    { page: 'rpg:detail', params: { actor: 'A' }, pinned: false }, { page: 'rpg:detail', params: { actor: ref } },
  ])
})

test('同 ID 全部隔离；共享键按完整定义合并，冲突不允许后来者替换', () => {
  const a = source('a', { actions: { edit: { op: 'Edit' } } })
  const duplicate = composeStudio([a, { ...a, actions: { edit: { op: 'Other' } } }], summary)
  assert.deepEqual(duplicate.config.actions, {})
  assert.match(duplicate.warnings.join(), /重复/)
  const b = source('b', {
    variables: { n: { type: 'int', label: 'N' }, x: { type: 'str', label: 'X' } },
    labels: { ops: { Edit: 'one' }, params: { id: 'ID' } },
    modules: { data: raw('Find', { n: '$n' }) },
  })
  const c = source('c', {
    variables: { n: { type: 'int', label: 'N', default: 0 }, x: { label: 'X', type: 'str' } },
    labels: { ops: { Edit: 'two' }, params: { id: 'ID' } },
  })
  const { config, warnings } = composeStudio([c, b], summary)
  assert.deepEqual(config.variables, { x: b.variables!.x })
  assert.deepEqual(config.labels, { ops: {}, params: { id: 'ID' } })
  assert.match(warnings.join(), /variables.n.*b、c/)
  assert.match(warnings.join(), /labels.ops.Edit.*b、c/)
  assert.match(warnings.join(), /b:data.*\$n/)
})

test('逐挂载点检查签名、候选循环和只读类别；行覆盖先于默认值校验', () => {
  const input = source('test', {
    variables: {
      n: { type: 'str', label: 'N' },
      cycle: { type: 'int', label: 'cycle', options_from: { op: 'Find', value_field: 'n', params: { n: '$cycle' } } },
      bad: { type: 'int', label: 'bad', options_from: { op: 'Edit', value_field: 'n' } },
    },
    actions: { edit: { op: 'Edit', defaults: { id: '$unknown' } }, bad: { op: 'All' } },
    modules: {
      data: raw('Find', { n: '$n' }), wrong: raw('Other'), missing: raw('Unknown'),
      partial: raw('Find'), extra: raw('All', { n: 1 }), literal: raw('Find', { n: 'foo' }),
      rows: { kind: 'query', title: 'Rows', source: { op: 'All' }, viz: {
        type: 'table', columns: [{ field: 'a', click_set_var: 'none' }, { field: 'b', click_open_page: { page: 'gone' } }],
        row_actions: [{ label: 'Edit', action: 'edit', bind: { id: '$row.id' } }],
      } },
    },
    workspace: {
      pages: { p: { title: 'P', params: { n: { type: 'int', label: 'N' } },
        layout: { type: 'stack', children: [{ module: 'data' }, { module: 'other:absent' }] } } },
      default_tabs: [{ page: 'p' }, { page: 'p', params: { n: 1 } }],
    },
    tool_windows: [{ id: 'side', module: 'data', default_dock: 'left' }],
  })
  const { config, warnings } = composeStudio([input], summary)
  const messages = warnings.join('\n')
  for (const key of ['循环', 'Edit', 'Other', 'Unknown', 'none', 'test:gone', 'other:absent', 'test:partial',
    'test:extra', 'test:literal', 'test:bad', 'default_tabs', 'test:side']) assert.ok(messages.includes(key), messages)
  assert.doesNotMatch(messages, /test:p → test:data|\$unknown/)
  assert.deepEqual(config.workspace.default_tabs, [{ page: 'test:p', params: { n: 1 } }])
})

test('时钟 sidecar 保留旧字段文案与执行预填；Clock 是视图，取消只取当前行事项', () => {
  const clock = sidecar('std/time_stepped')
  const prefix = 'std.time_stepped.'
  const schema: Summary = { ...summary, views: { [prefix + 'Clock']: { clock: node } }, ops: {
    queries: { [prefix + 'NextDue']: { clock: node, through: 'int' } }, actions: {
      [prefix + 'Initialize']: { params: { clock: node, now: 'int', unit: 'str' }, required_perm: 'author' },
      [prefix + 'Schedule']: { params: { item: node, clock: node, at: 'int' }, required_perm: 'write' },
      [prefix + 'Advance']: { params: { clock: node, delta: 'int' }, required_perm: 'write' },
      [prefix + 'Cancel']: { params: { item: node }, required_perm: 'write' },
    },
  } }
  const { config, warnings } = composeStudio([clock], schema)
  assert.deepEqual(warnings, [])
  const [tab] = config.workspace.default_tabs, overview = config.workspace.pages[tab.page]
  assert.equal(tab.pinned, true)
  assert.equal(overview.title, '时钟总览')
  assert.ok(!overview.builtin && overview.toolbar)
  const actions = overview.toolbar.map(k => config.actions![k])
  assert.deepEqual(actions.map(a => a.label), ['初始化时钟', '安排定时事项', '推进时钟'])
  assert.deepEqual(actions[0].defaults, { clock: '$clock', now: 0, unit: 'minute' })
  assert.equal(config.variables!.clock.default, 'clock')
  assert.equal(config.variables!.through.default, 100)
  assert.equal(config.labels!.params!.at, '触发时间')
  assert.equal(config.labels!.params!.delta, '推进量')
  assert.equal(config.labels!.ops![prefix + 'Clock'], '查看时钟')
  const modules = Object.values(config.modules!)
  assert.ok(modules.some(m => m.title === '当前时间' && m.viz?.type === 'stat' && m.viz.field === 'now'))
  const viz = modules.find(m => m.source?.op === prefix + 'NextDue')?.viz
  assert.ok(viz?.type === 'table')
  assert.equal(viz.row_actions?.[0].label, '取消')
  assert.deepEqual(viz.row_actions?.[0].bind, { item: '$row.item' })
})

test('独立背包和复合 RPG 共用一个角色模板；KM 下钻只取实际绑定行，组合可保存', () => {
  const inventory = sidecar('rpg/inventory'), narrative = sidecar('rpg/narrative'), km = sidecar('km/api')
  const schema: Summary = { ...summary, ops: {
    queries: { 'std.inventory.Inventory': { actor: node }, 'std.inventory.Grip': { actor: node } },
    actions: {
      'std.spatial.Move': { required_perm: 'write', params: { actor: node, via: 'ref(edge)', destination: node } },
      'km.api.Confirm': { required_perm: 'approve', params: { mapping: node, at: 'int', decision: 'str' } },
    },
  }, views: {
    'std.spatial.Position': { actor: node }, 'std.narrative.TurnView': { reader: node, turn: node },
    'km.api.Terms': { scope: 'str', created: 'int', observed: 'int' }, 'km.api.Readers': { definition: node },
    'km.api.Lessons': { text: 'str', current: node }, 'km.api.BindingCheck': { link: 'ref(edge)', target: node },
  } }
  for (const configs of [[inventory], [inventory, narrative, km]]) {
    const { config, warnings } = composeStudio(configs, schema)
    assert.deepEqual(warnings, [])
    const detail = Object.values(config.workspace.pages).filter(p => p.title === '角色详情')
    assert.equal(detail.length, 1)
    assert.ok(!detail[0].builtin && detail[0].title_template === '角色 · $actor')
    assert.equal(detail[0].params!.actor.type, node)
    const saved = parseStudioConfig(exportStudioConfig(config))
    assert.deepEqual(composeStudio([saved], schema).warnings, [])
  }
  const bindings = km.modules!.bindings.viz
  assert.ok(bindings?.type === 'table')
  assert.deepEqual(bindings.columns[0].click_open_page?.bind, { definition: '$row.definition' })
  assert.equal(km.modules!.terms.source?.params?.scope, '$termScope')
})
