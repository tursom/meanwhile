"""Synthetic snapshots only. Exercise the graph binding independently of turn dispatch."""

from copy import deepcopy
import unittest

from domains import lifecycle
from state import initial
from test_worldgraph import charged
from worldgraph import GraphData, GraphEdits, WorldGraph, intervals, settle


class NativeWorldGraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = initial(story_id='herbalist', seed=1)

    def graph(self, data):
        state = deepcopy(self.base)
        state['graph'] = GraphData.model_validate(data).model_dump()
        lifecycle.sync(state)
        return WorldGraph._from_validated(state)

    def test_labels_paths_filtered_shortcuts_and_stable_edge_ties(self):
        data = charged()
        edges = data['edges']
        edges['fast']['transmittance'] = 0.06
        edges['slow']['transmittance'] = 0.5
        edges['sense']['transmittance'] = 0.1
        edges['aaa'] = deepcopy(edges['fast'])
        edges['disabled'] = dict(edges['fast'], enabled=False, transmittance=1.0)
        data['rules']['glow']['reach'] = 6
        g = self.graph(data)
        a, b, c = 'character:traveler', 'node:gem', 'character:keeper'
        self.assertEqual(g.path('mana', a, c), dict(path=[a, b, c], cost=6, intensity=0.05))
        self.assertEqual(g.distances('mana', a, 5), {a: 0, b: 1})
        self.assertEqual(list(g._search('mana', a, 6, paths=True)),
                         [(a, 0, 1.0, None), (b, 1, 0.06, (a, None)), (c, 6, 0.05, (b, (a, None)))])
        self.assertEqual([e['target'] for e in g.effects() if e['rule'] == 'boost'],
                         ['edge:fast', 'edge:aaa', 'edge:slow'])
        for excluded in ({a}, {b}):
            self.assertEqual(list(g.effects(excluded=excluded)), [])
        self.assertEqual(list(g.effects('signal', excluded={c})), [])
        self.assertEqual(len(list(g.effects('signal'))), 1)
        self.assertIn('disabled', [e['id'] for e in g.neighbors('all', a)['outgoing'] if 'id' in e])
        self.assertNotIn('disabled', [e['id'] for e in g.neighbors('mana', a)['outgoing']])

    def test_reverse_order_does_not_follow_node_or_json_key_order(self):
        data = charged()
        data['rules'] = {}
        data['nodes'] = dict.fromkeys(('a', 'z', 'end', 'start'), data['nodes']['gem'])
        data['edge_types']['graph.Link'] = dict(source='graph.Crystal', target='graph.Crystal')
        data['edges'] = {left + right: dict(type='graph.Link', source='node:' + left, target='node:' + right)
                         for left, right in [('z', 'start'), ('a', 'start'), ('end', 'z'), ('end', 'a')]}
        data['projections']['r'] = dict(edges=['graph.Link'], direction='reverse')
        g = self.graph(data)
        self.assertEqual(g.path('r', 'node:start', 'node:end')['path'], ['node:start', 'node:z', 'node:end'])
        self.assertEqual([e['target'] for e in g.neighbors('r', 'node:start')['outgoing']], ['node:z', 'node:a'])
        self.assertEqual(g.path('r', 'node:end', 'node:start'), dict(path=[], cost=None, intensity=0.0))
        with self.assertRaisesRegex(ValueError, '未知实体：node:missing'):
            g.path('bad', 'node:unknown', 'node:missing')
        with self.assertRaisesRegex(ValueError, '未知投影：bad'):
            g.distances('bad', 'node:unknown', 1)

    def test_passage_both_and_explicit_zero(self):
        state = initial(seed=1)
        state['graph']['projections']['echo'] = dict(edges=['core.Passage'], direction='both',
                                                      passage='sound', min_intensity=0.05)
        a, b = 'scene:street', 'scene:entrance'
        state['passages']['front']['sound_transmission'] = 0.0
        g = WorldGraph._from_validated(state)
        self.assertEqual(g.path('sound', a, b)['path'], [])
        for side in ('incoming', 'outgoing'):
            links = [e for e in g.neighbors('echo', a)[side] if e['id'] == 'front']
            self.assertEqual([(e['cost'], e['transmittance']) for e in links], [(2, 0.0)])
        self.assertFalse(any(e['id'] == 'front' for e in g.neighbors('movement', a)['outgoing']))

    def test_edit_permissions_big_integers_and_atomic_rejection(self):
        state = self.graph(charged()).snapshot
        graph, defs = state['graph'], state['definitions']
        field = graph['node_types']['graph.Crystal']['fields']['balance']
        field['type'] = 'local.Counter'
        defs['types']['local.Counter'] = dict(type='Integer', operations=['increase', 'decrease'])
        props = graph['nodes']['gem']['properties']
        def apply(**edits):
            GraphEdits.model_validate(edits)._apply(graph, defs)
        big = 10 ** 80
        apply(property_edits={'node:gem': {'balance': {'increase': big}, 'active': False}})
        self.assertEqual(props['balance'], big - 5)
        apply(property_edits={'node:gem': {'balance': {'decrease': big + 2}}})
        self.assertEqual(props['balance'], -7)
        before = deepcopy(graph)
        for edits in [dict(property_edits={'node:gem': {'balance': 3}}),
                      dict(nodes={'gem': dict(graph['nodes']['gem'], properties=dict(props, balance=3))}),
                      dict(property_edits={'node:gem': {'active': True, 'energy': {'increase': 86}}}),
                      dict(property_edits={'node:gem': {'active': True}}, edges={'fast': None, 'absent': None})]:
            with self.assertRaises(ValueError):
                apply(**edits)
            self.assertEqual(graph, before)
        apply(edges={'zzz': graph['edges']['fast'], 'slow': None, 'fast': graph['edges']['slow'],
                     'aaa': graph['edges']['fast']})
        self.assertEqual(list(graph['edges']), ['fast', 'sense', 'zzz', 'aaa'])
        self.assertEqual(graph['edges']['fast']['cost'], 4)

    def test_deadlines_and_simultaneous_clamp_after_all_slices(self):
        data = charged()
        data['nodes']['gem']['properties']['energy'] = 99
        data['edges']['fast']['lifecycle'] = dict(policy='idle', minutes=2)
        data['edges']['sense']['lifecycle'] = dict(policy='temporary', minutes=2)
        data['edges']['slow']['lifecycle'] = dict(policy='temporary', minutes=5)
        fill = data['rules']['fill']
        data['rules'] = {'burst': dict(fill, reach=1, per_minute=5), 'drain': dict(fill, per_minute=-2)}
        g = self.graph(data)
        self.assertEqual([(set(w._data['edges']), d) for w, d in intervals(g, 5)],
                         [({'fast', 'slow', 'sense'}, 2), ({'slow'}, 3)])
        self.assertEqual(list(intervals(g, 0)), [(g, 0)])
        state = g.snapshot
        self.assertEqual(settle(g, state, 5), {('node:gem', 'energy')})
        self.assertEqual(state['graph']['nodes']['gem']['properties']['energy'], 99)
        self.assertEqual(state, g.snapshot)
        settle(g, state, 2)
        self.assertEqual(state['graph']['nodes']['gem']['properties']['energy'], 100)
        GraphEdits.model_validate({'property_edits': {'node:gem': {'energy': {'decrease': 4}}}})._apply(
            state['graph'], state['definitions'])
        self.assertEqual(state['graph']['nodes']['gem']['properties']['energy'], 96)
        self.assertEqual(g.snapshot['graph']['nodes']['gem']['properties']['energy'], 99)
