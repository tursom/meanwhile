"""Business-level checks for the offline conversion, using only synthetic data."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from tools.convert_v7 import convert_frame, convert_record, record_path
from state import initial, normalize
from type_modules import reflect
from worldgraph import WorldGraph


class ConvertTest(unittest.TestCase):
    def test_frozen_origin_and_raw_history(self):
        state = initial('春节')
        state['schema_version'] = 6
        for person in state['characters'].values():
            person['profile']['by_origin'] = {'春节': ['测试记忆']}
        state['world']['extensions']['fog'] = {'type': 'Boolean', 'label': '雾', 'value': True}
        history = {'world': deepcopy(state['world'])}
        state['turn']['changes'] = deepcopy(history)
        convert_frame(state)
        converted = normalize(state)
        self.assertEqual(converted['turn']['changes'], history)
        self.assertEqual(converted['characters']['anna']['profile']['by_origin'], {'old-town:春节': ['测试记忆']})
        self.assertEqual(converted['world']['extensions']['fog']['type'], 'core.Boolean')
        foreign = {'by_origin': {'forest:春节': ['测试记忆']}}
        self.assertEqual(convert_record('profile/a', foreign, 'forest'), foreign)

    def test_graph_cas_paths_match_snapshot_and_pinned_rules(self):
        state = initial('初遇')
        state['schema_version'] = 6
        graph = {'node_types': {'Gem': {'fields': {'power': {'type': 'Percentage', 'label': '能量',
                      'audience': 'hidden', 'importance': 'high'}}}},
                 'edge_types': {'Feeds': {'source': 'Character', 'target': 'Gem'}},
                 'nodes': {'gem': {'type': 'Gem', 'properties': {'power': 20}}},
                 'edges': {'link': {'type': 'Feeds', 'source': 'character:anna', 'target': 'node:gem'}},
                 'projections': {'supply': {'edges': ['Feeds', 'Passage']}},
                 'rules': {'restore': {'kind': 'adjust', 'source': 'character:anna', 'target': 'Gem',
                                      'projection': 'supply', 'field': 'power', 'per_minute': 1, 'reach': 1}}}
        state['graph'] = deepcopy(graph)
        state['turn']['graph'] = deepcopy(graph)
        state['rulesets'] = [{'ir': 'story.rules/1', 'id': 'energy', 'version': '1.0.0', 'requires': {},
            'rules': [{'id': 'charge', 'on': 'time_elapsed', 'select': {'kind': 'node', 'type': 'Gem'},
                       'effects': [{'op': 'adjust', 'field': 'power', 'when': True, 'value': 1}]}]}]
        convert_frame(state)
        for group, records in graph.items():
            for key, value in records.items():
                path = f'graph/{group}/{key}'
                target = record_path(path).split('/')[-1]
                self.assertEqual(convert_record(path, value, 'old-town'), state['graph'][group][target])
        state = normalize(state)
        self.assertEqual(state['rulesets'][0]['ir'], 'story.rules/2')
        self.assertEqual(state['rulesets'][0]['rules'][0]['select']['type'], 'graph.Gem')
        self.assertIn('graph.Gem', reflect(state)['entries']['std.Percentage']['usages'])
        self.assertEqual(list(WorldGraph(state).effects())[0]['target'], 'node:gem')
