import assert from 'node:assert/strict';
import test from 'node:test';
import { buildIndex } from '../src/studio/objectIndex.ts';
import {
  collectionEntries,
  matchInspectors,
  resolveComposer,
  resolveModeMenu,
  resolveTabs,
  studioViews,
} from '../src/studio/studioViews.ts';

test('legacy saves without studio.views/1 preserve default RP modes, tabs and composer', () => {
  const views = studioViews({ format: 'studio/1' });
  assert.equal(views, undefined);
  const modes = resolveModeMenu(views);
  assert.equal(modes.defaultMode, '导演');
  assert.deepEqual(modes.items.map((m) => m.label), ['游戏', '导演', '创世']);
  const { tabs, defaultTab } = resolveTabs(views, { author: false, player: false });
  assert.equal(defaultTab, '剧情');
  assert.ok(tabs.some((t) => t.id === '地图'));
  assert.ok(tabs.some((t) => t.id === '关系'));
  assert.equal(resolveComposer(views).kind, 'narrative');
});

test('knowledge studio.views/1 reconfigures modes, tabs, composer, outline and inspectors', () => {
  const catalog = {
    format: 'studio/1',
    views: {
      format: 'studio.views/1',
      workspace: {
        title: '团队知识库工作台',
        modes: [
          { id: 'director', label: '知识编辑' },
          { id: 'play', label: '成员视角' },
        ],
        default_mode: 'director',
        composer: {
          kind: 'proposal',
          tab_label: '变更与记录',
          input_label: '变更说明',
          body_label: '修订正文',
          show_header: false,
          show_panel: false,
          show_minutes: false,
        },
        tabs: ['composer', 'graph', 'perspective', 'timeline', 'operations'],
        tab_labels: { graph: '全量图谱' },
      },
      labels: { 'graph.nodes': '知识条目与决策' },
      outline: [
        { group: 'graph.nodes', label: '知识条目与决策', order: 1, title_field: 'properties.title', subtitle_field: 'properties.status' },
        { group: 'scenes', hidden: true },
      ],
      panels: [
        { kind: 'markdown_viewer', id: 'knowledge.Docs', label: '文档库', order: -1, collection: 'graph.nodes', types: ['knowledge.Document'], title_field: 'properties.title', body_field: 'properties.body' },
        { kind: 'matrix', id: 'knowledge.AckMatrix', label: '确认矩阵', order: 2, row_collection: 'graph.nodes', row_types: ['knowledge.Decision'], row_label_field: 'properties.title', column_collection: 'characters', edge_type: 'knowledge.AcknowledgedBy' },
      ],
      inspectors: [
        { id: 'knowledge.DocCard', title: '文档详情', match: { type: 'knowledge.Document' }, widgets: [{ kind: 'markdown_preview', field: 'properties.body' }] },
      ],
    },
  };

  const views = studioViews(catalog);
  assert.ok(views);
  const modes = resolveModeMenu(views);
  assert.deepEqual(modes.items.map((m) => m.label), ['知识编辑', '成员视角']);
  assert.equal(modes.defaultMode, '导演');

  const { tabs } = resolveTabs(views, { author: false, player: false });
  assert.deepEqual(tabs.map((t) => t.label), ['变更与记录', '文档库', '全量图谱', '视角', '时间线', '确认矩阵', '操作', 'JSON']);
  assert.ok(!tabs.some((t) => t.id === '地图'));

  const composer = resolveComposer(views);
  assert.equal(composer.kind, 'proposal');
  assert.equal(composer.showMinutes, false);
  assert.equal(composer.inputLabel, '变更说明');

  const snapshot = {
    characters: { lead: { profile: { identity: { name: '发布负责人' } }, capabilities: ['cognition.Memory'] } },
    scenes: { workspace: { name: '工作区' } },
    graph: {
      nodes: {
        doc_a: { type: 'knowledge.Document', properties: { title: '工作台原则', status: 'published', body: '正文内容' } },
        adr_1: { type: 'knowledge.Decision', properties: { title: 'ADR-001', status: 'draft' } },
      },
      edges: {},
      events: {},
    },
  };
  const index = buildIndex(snapshot, catalog);
  const docEntry = index.get(['graph.nodes', 'doc_a']);
  assert.equal(docEntry.label, '工作台原则');
  assert.equal(docEntry.hint, 'published');
  assert.equal(index.groupLabel('graph.nodes'), '知识条目与决策');
  assert.equal(collectionEntries(index, 'graph.nodes', ['knowledge.Document']).length, 1);
  assert.equal(matchInspectors(views, { group: 'graph.nodes', type: 'knowledge.Document' }).length, 1);
  assert.equal(matchInspectors(views, { group: 'graph.nodes', type: 'knowledge.Decision' }).length, 0);
});

test('errored studio.views/1 degrades cleanly to default workbench', () => {
  const views = studioViews({ format: 'studio/1', views: { format: 'studio.views/1', error: 'broken' } });
  assert.equal(views, undefined);
  assert.equal(resolveModeMenu(views).items.length, 3);
});
