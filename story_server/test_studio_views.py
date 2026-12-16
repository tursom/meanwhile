"""Integration tests for studio_views aggregation and knowledge workbench saves."""

from unittest.mock import patch

from . import studio_catalog, studio_views
from .service import bridge
from .test_http import IsolatedHTTP, MAIN


class StudioViewsHTTPTests(IsolatedHTTP):
    def test_knowledge_save_exposes_declarative_views_and_commits(self):
        bridge.create_new_save('测试档', 'knowledge', switch_to=False)
        res = self.call(MAIN + '/studio', token='admin')
        catalog = res['catalog']
        self.assertEqual(catalog['format'], 'studio/1')
        views = catalog.get('views')
        self.assertIsNotNone(views)
        self.assertEqual(views['format'], 'studio.views/1')
        self.assertEqual(views['workspace']['title'], '团队知识库工作台')
        self.assertEqual(views['workspace']['composer']['kind'], 'proposal')
        self.assertEqual([p['id'] for p in views['panels']], [
            'knowledge.Docs', 'knowledge.Decisions', 'knowledge.AckMatrix', 'knowledge.Graph',
        ])
        nodes_col = next(c for c in catalog['collections'] if c['id'] == 'nodes')
        self.assertEqual(nodes_col['label'], '知识条目与决策')

        # Preview & commit a property edit via the knowledge workbench baseline.
        draft = {
            'input': '前端代表确认 V2 退款规则',
            'narration': '已登记前端代表确认回执。',
            'minutes': 0,
            'graph': {'property_edits': {'edge:ack_frontend': {'confirmed': True}}},
        }
        preview = self.call(MAIN + '/studio/preview', {'version': res['version'], 'draft': draft, 'regenerate': False}, 'admin')
        self.assertTrue(any(d['path'] == ['graph', 'edges', 'ack_frontend', 'properties', 'confirmed'] for d in preview['diff']))
        receipt = self.call(MAIN + '/turns', {'version': res['version'], 'turn': draft, 'request_id': 'kb-ack'}, 'admin')
        self.assertEqual(receipt['node'], 1)
        updated = self.call(MAIN + '/studio', token='admin')
        self.assertTrue(updated['snapshot']['graph']['edges']['ack_frontend']['properties']['confirmed'])

    def test_when_filtering_and_graceful_fallback(self):
        bridge.create_new_save('测试档', 'knowledge', switch_to=False)
        res = self.call(MAIN + '/studio', token='admin')
        snapshot = res['snapshot']

        # Inject a panel gated by a missing type; it must not be activated.
        views_res = snapshot['resources']['catalog']['resources']['knowledge.StudioViews']['data']
        views_res['panels'].append({
            'kind': 'graph_preset',
            'id': 'knowledge.MissingPanel',
            'label': '未安装类型面板',
            'when': {'has_type': 'knowledge.NonExistent'},
        })
        # Temporarily bypass strict validate_catalog for synthetic missing type check:
        with patch.object(studio_views.engine_studio_views, 'validate_catalog',
                          return_value=[studio_views.engine_studio_views.Package.model_validate(views_res)]):
            resolved = studio_views.resolve(snapshot, res['catalog']['collections'])
        self.assertNotIn('knowledge.MissingPanel', [p['id'] for p in resolved['panels']])

        # Damaged studio views fall back cleanly instead of crashing GET /studio.
        views_res['workspace'] = {'title': ''}  # invalid non-blank label
        fallback = studio_catalog.catalog(snapshot)['views']
        self.assertEqual(fallback['format'], 'studio.views/1')
        self.assertIn('error', fallback)
