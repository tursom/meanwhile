"""Tests for declarative core.StudioViews (studio.views/1) package validation and pinning."""

import unittest
from unittest.mock import patch
from uuid import uuid5, NAMESPACE_URL

import resource_catalog
import resource_runtime
import setting
import state
import studio_views


def _uid(name):
    return str(uuid5(NAMESPACE_URL, 'test://' + name))


def _manifest(name, resources, *, requires=None):
    requires = requires or {}
    return {
        'format': 'meanwhile.package/2',
        'package_id': _uid('pkg:' + name),
        'id': name,
        'version': '1.0.0',
        'requires': requires,
        'dependency_ids': {dep: _uid('pkg:' + dep) for dep in requires},
        'resources': resources,
    }


def _res(rid, kind, data):
    return {
        'id': rid,
        'resource_id': _uid('res:' + rid),
        'resource_version': '1.0.0',
        'type': kind,
        'data': data,
    }


class StudioViewsTests(unittest.TestCase):
    def test_validates_namespace_dependencies_and_workspace_conflicts(self):
        base = _manifest('base', [
            _res('base.Types', 'core.TypePackage', {
                'ir': 'story.types/1', 'id': 'base', 'version': '1.0.0',
                'definitions': {
                    'properties': {'base.title': {'type': 'core.Text', 'label': '标题', 'audience': 'public', 'importance': 'normal'}},
                    'nodes': {'base.Doc': {'properties': {'title': 'base.title'}}},
                },
            }),
            _res('base.Views', 'core.StudioViews', {
                'ir': 'studio.views/1', 'id': 'base', 'version': '1.0.0',
                'requires_types': {'base': '1.0.0'},
                'workspace': {'title': '基础工作台', 'tabs': ['composer', 'graph', 'json']},
                'panels': [{
                    'kind': 'collection_table', 'id': 'base.Docs', 'label': '文档',
                    'collection': 'graph.nodes', 'types': ['base.Doc'],
                    'columns': [{'field': 'properties.title', 'label': '标题'}],
                }],
            }),
        ])
        addon = _manifest('addon', [
            _res('addon.Views', 'core.StudioViews', {
                'ir': 'studio.views/1', 'id': 'addon', 'version': '1.0.0',
                'requires': {'base': '1.0.0'}, 'requires_types': {'base': '1.0.0'},
                'labels': {'graph.nodes': '条目'},
                'inspectors': [{
                    'id': 'addon.DocCard', 'title': '文档预览',
                    'match': {'type': 'base.Doc'},
                    'widgets': [{'kind': 'markdown_preview', 'field': 'properties.title'}],
                }],
            }),
        ], requires={'base': '1.0.0'})
        catalog = resource_catalog.load_closed({'base': base, 'addon': addon})
        ordered = studio_views.validate_catalog(catalog, type_versions={'base': '1.0.0'})
        self.assertEqual([pkg.id for pkg in ordered], ['base', 'addon'])

        # Cross-namespace panel id is rejected.
        bad_panel = _manifest('base', [
            _res('base.Views', 'core.StudioViews', {
                'ir': 'studio.views/1', 'id': 'base', 'version': '1.0.0',
                'panels': [{
                    'kind': 'graph_preset', 'id': 'other.Graph', 'label': '越权',
                }],
            }),
        ])
        with self.assertRaises(ValueError):
            resource_runtime.validate(resource_catalog.load_closed({'base': bad_panel}))

        # Undeclared type reference is rejected.
        bad_type = _manifest('base', [
            _res('base.Views', 'core.StudioViews', {
                'ir': 'studio.views/1', 'id': 'base', 'version': '1.0.0',
                'panels': [{
                    'kind': 'graph_preset', 'id': 'base.Graph', 'label': '图',
                    'node_types': ['secret.Node'],
                }],
            }),
        ])
        with self.assertRaises(ValueError):
            resource_runtime.validate(resource_catalog.load_closed({'base': bad_type}))

        # Two independent workspace owners without dependency edge are rejected.
        other = _manifest('other', [
            _res('other.Views', 'core.StudioViews', {
                'ir': 'studio.views/1', 'id': 'other', 'version': '1.0.0',
                'workspace': {'title': '冲突工作台'},
            }),
        ])
        with self.assertRaisesRegex(ValueError, 'workspace'):
            resource_runtime.validate(resource_catalog.load_closed({'base': base, 'other': other}))

        # Dependent package overriding workspace succeeds cleanly.
        override = _manifest('override', [
            _res('override.Views', 'core.StudioViews', {
                'ir': 'studio.views/1', 'id': 'override', 'version': '1.0.0',
                'requires': {'base': '1.0.0'},
                'workspace': {'title': '覆盖工作台'},
            }),
        ], requires={'base': '1.0.0'})
        ordered = studio_views.validate_catalog(resource_catalog.load_closed({'base': base, 'override': override}))
        self.assertEqual([pkg.id for pkg in ordered], ['base', 'override'])

    def test_knowledge_package_pins_studio_views_and_advances(self):
        s = state.initial(story_id='knowledge', seed=0)
        self.assertIn('knowledge.StudioViews', s['resources']['catalog']['resources'])
        self.assertEqual(s['controlled_id'], 'lead')
        self.assertIn('adr_refund_v2', s['graph']['nodes'])
        with patch.object(setting, 'library', side_effect=AssertionError('live lookup')):
            advanced = state.advance(s, {
                'input': '后端已完成适配',
                'narration': '记录后端确认回执。',
                'minutes': 0,
                'graph': {'property_edits': {'edge:ack_frontend': {'confirmed': True}}},
            })
        self.assertTrue(advanced['graph']['edges']['ack_frontend']['properties']['confirmed'])
