"""Regression boundaries shared by storage, type reflection and graph execution."""

import sqlite3
import unittest
from unittest.mock import patch

from pydantic import TypeAdapter

from contracts import Contracts, default_rules, for_registry
from properties import properties
import setting
import state
import timeline
from type_modules import reflect
from type_system.graph import EDGES, NODES
from type_system.registry import Package, TypeRegistry, digest
from type_system.sdk import Module


def turn(**operations):
    return {'input': '观察', 'narration': '信号稳定。', 'minutes': 1, **operations}


class EngineBoundaries(unittest.TestCase):
    def test_resource_updates_respect_declared_operations(self):
        raw = default_rules().catalogue.model_dump(mode='json')
        raw['types']['test.Charge'] = {'type': 'Resource', 'capacity': 10, 'operations': ['decrease']}
        update = TypeAdapter(Contracts(raw).resolve('test.Charge', True))
        update.validate_python({'current': {'decrease': 1}})
        for payload in ({'current': {'increase': 1}}, {'current': 3}, {'capacity': 20}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                update.validate_python(payload)

    def test_extension_namespace_is_local_to_its_struct(self):
        data = state.initial()
        extension = {'type': 'core.Text', 'label': '观测值', 'value': '晴'}
        changed = state.advance(data, turn(changes={
            'items': {'suitcase': {'extensions': {'weather': extension}}},
            'characters': {'anna': {'extensions': {'weather': extension}}},
            'world': {'extensions': {'temperature': extension}},
        }))
        for owner, key in [('item:suitcase', 'weather'), ('character:anna', 'weather'), ('world', 'temperature')]:
            self.assertEqual([p.value for p in properties(changed, owner) if p.key == key], ['晴'])
        for alias in ('cash', 'outerwear', 'profile', 'payments'):
            with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, 'character:anna'):
                state.advance(data, turn(changes={'characters': {'anna': {'extensions': {alias: extension}}}}))
        with self.assertRaisesRegex(ValueError, 'world'):
            state.advance(data, turn(changes={'world': {'extensions': {'weather': extension}}}))
        self.assertIn('willingness', for_registry(data['definitions']).reserved_for('intimacy:anna'))

    def test_reflection_tracks_exact_graph_catalogue(self):
        data = state.initial()
        previous = reflect(data)
        self.assertTrue((NODES | EDGES) <= previous['entries'].keys())
        self.assertIn('core.Feelings', previous['entries']['core.Character']['usages'])
        changed = state.advance(data, turn(graph={'node_types': {'graph.Sensor': {'fields': {}}}}))
        current = reflect(changed)
        self.assertNotEqual(previous['digest'], current['digest'])
        self.assertEqual(current['digest'], digest(current['entries']))
        self.assertEqual(current, reflect(state.advance(changed, turn())))
        limited = reflect(state.initial(story_id='tide'))['entries']
        self.assertIn('core.Passage', limited)
        self.assertNotIn('core.Feelings', limited)
        self.assertNotIn('core.Carries', limited)

    def test_graph_without_actor_domains(self):
        config = setting.Story.model_validate({
            'name': '网络', 'world': 'empty', 'cast': {'hub': 'civic'}, 'initial_control': 'hub',
            'default_start': 'start', 'starts': {'start': {}}, 'stdlib': [],
        })
        self.enterContext(patch.object(setting, 'story', return_value=config))
        self.enterContext(patch.object(setting, 'world', return_value=setting.World(name='网络')))
        root = state.initial(story_id='mesh')
        field = {'type': 'core.Integer', 'label': '流量', 'audience': 'public', 'importance': 'normal'}
        declaration = turn(graph={
            'node_types': {'graph.Hub': {'fields': {'flow': field}}},
            'edge_types': {'graph.Line': {'source': 'graph.Hub', 'target': 'graph.Hub', 'fields': {'flow': field}}},
            'nodes': {k: {'type': 'graph.Hub', 'properties': {'flow': 1}} for k in ('a', 'b')},
            'edges': {'ab': {'type': 'graph.Line', 'source': 'node:a', 'target': 'node:b', 'properties': {'flow': 1}}},
        })
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, root)
        first = timeline.play(db, declaration)
        edit = turn(graph={'property_edits': {'node:a': {'flow': {'increase': 2}}, 'edge:ab': {'flow': 7}}})
        before = timeline.load(db, first)
        updated = timeline.load(db, timeline.play(db, edit))
        self.assertEqual(updated, state.advance(before, edit))
        self.assertEqual([next(properties(updated, k)).value for k in ('node:a', 'edge:ab')], [3, 7])
        self.assertEqual(timeline.load(db, first), before)
        self.assertNotIn('core.Scene', reflect(updated)['entries'])
        module = Module('example', '1.0.0')
        module.edge('PointsTo', 'core.Character', 'core.Scene')
        with self.assertRaises(ValueError):
            TypeRegistry(root['definitions']).install([Package.model_validate(module.compile())])
        with self.assertRaises(ValueError):
            state.advance(before, turn(graph={'edge_types': {'graph.PointsTo': {
                'source': 'core.Character', 'target': 'core.Scene'}}}))
        with self.assertRaises(ValueError):
            state.advance(before, turn(graph={'projections': {'ghost': {'edges': ['core.Feelings']}}}))
