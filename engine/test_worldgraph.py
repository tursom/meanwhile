import unittest
from copy import deepcopy

from jsonschema import Draft202012Validator

from contracts import RULES
from scenes import view
from state import advance, initial, normalize
from worldgraph import WorldGraph


def magic():
    return {
        'node_types': {'Crystal': {'fields': {'energy': 'Percentage'}}},
        'nodes': {'gem': {'type': 'Crystal', 'properties': {'energy': 15}}},
        'edge_types': {
            'Charge': {'source': 'Character', 'target': 'Crystal', 'unique': False},
            'Resonance': {'source': 'Crystal', 'target': 'Character', 'fields': {'name': 'Text'}}},
        'edges': {
            'slow': {'type': 'Charge', 'source': 'character:traveler', 'target': 'node:gem', 'cost': 4},
            'fast': {'type': 'Charge', 'source': 'character:traveler', 'target': 'node:gem', 'cost': 1},
            'sense': {'type': 'Resonance', 'source': 'node:gem', 'target': 'character:keeper',
                      'cost': 2, 'properties': {'name': '共鸣'}}},
        'projections': {'mana': {'edges': ['Charge', 'Resonance']}},
        'rules': {
            'glow': {'kind': 'signal', 'message': '感到共鸣', 'projection': 'mana',
                     'source': 'character:traveler', 'target': 'Character', 'reach': 4},
            'fill': {'kind': 'adjust', 'field': 'energy', 'per_minute': 2, 'projection': 'mana',
                     'source': 'character:traveler', 'target': 'Crystal', 'reach': 5}}}


def turn(graph=None, minutes=0):
    return {'input': '试验', 'narration': '观察', 'minutes': minutes, 'graph': graph or {}}


class WorldGraphTest(unittest.TestCase):
    def setUp(self):
        self.start = initial(story_id='herbalist')

    def test_native_graph_and_door_projections(self):
        start = initial()
        world = WorldGraph(start)
        a, b = 'scene:street', 'scene:entrance'
        self.assertEqual(world.path('movement', a, b)['path'], [])
        self.assertEqual(world.path('sound', a, b)['cost'], 2)
        self.assertIsNone(world.path('smell', a, b)['cost'])
        self.assertEqual(world.neighbors('all', 'item:suitcase')['incoming'][0]['source'], 'character:tursom')
        changed = advance(start, {**turn(), 'changes': {'passages': {'front': {'door': 'open'}}}})
        self.assertEqual(WorldGraph(changed).path('movement', a, b)['cost'], 1)
        self.assertIsNone(world.path('movement', a, b)['cost'])

    def test_commit_isolation_and_dirty(self):
        world = WorldGraph(self.start)
        new = world.commit(turn(magic()))
        self.assertIn(('graph', 'nodes', 'gem'), new.dirty)
        self.assertEqual(world.dirty, frozenset())
        self.assertNotIn('gem', world.snapshot['graph']['nodes'])
        new.neighbors('all', 'node:gem')['properties']['energy'] = 99
        new.neighbors('all', 'character:keeper')['outgoing'][-1]['properties']['affection'] = 98
        new.snapshot['graph']['nodes'].clear()
        self.assertEqual(new.snapshot['relationships']['keeper->traveler']['affection'], 0)
        self.assertEqual(new.snapshot['graph']['nodes']['gem']['properties']['energy'], 15)
        for _, _, edge in new._index.edges(data=True):
            self.assertFalse({'properties', 'door', 'profile'} & edge.keys())
        with self.assertRaises(ValueError):
            new.commit(turn({'nodes': {'gem': None}}, 5))
        after = new.commit(turn(minutes=5))
        self.assertIn(('graph', 'nodes', 'gem'), after.dirty)
        self.assertEqual(after.snapshot['graph']['nodes']['gem']['properties']['energy'], 25)

    def test_sparse_perspectives(self):
        one = {'summary': '一封信落在门口', 'participants': ['traveler'], 'witnesses': ['keeper'],
               'perspectives': {'keeper': '以为是药方'}}
        two = {'summary': '收起信', 'participants': ['traveler']}
        world = WorldGraph(self.start).commit(turn({'events': {'letter': one, 'hide': two}}))
        self.assertEqual(world.memories('keeper'), [{'event': 'letter', 'role': 'Witnessed', 'summary': '以为是药方'}])
        self.assertEqual([m['summary'] for m in world.memories('traveler')], ['一封信落在门口', '收起信'])
        self.assertEqual(len(world.memories('traveler', limit=1)), 1)
        self.assertEqual(world.snapshot['graph']['events']['hide']['perspectives'], {})
        for invalid in ({'witnesses': ['ghost']}, {'witnesses': ['traveler']},
                        {'perspectives': {'keeper': '猜测'}}, {'perspectives': {'traveler': '收起信'}}):
            with self.assertRaises(ValueError):
                world.commit(turn({'events': {'hide': {**two, **invalid}}}))

    def test_loss_cutoff_and_stronger_detour(self):
        data = magic()
        data['edges']['fast']['transmittance'] = 0.06
        data['edges']['slow']['transmittance'] = 0.5
        data['edges']['sense']['transmittance'] = 0.1
        data['rules']['glow']['reach'] = 6
        world = WorldGraph(self.start).commit(turn(data))
        path = world.path('mana', 'character:traveler', 'character:keeper')
        self.assertEqual((path['cost'], path['intensity']), (6, 0.05))
        self.assertEqual(world.perceive('keeper', 'porch')[0]['cost'], 6)
        spec = {**data['projections']['mana'], 'min_intensity': 0.051}
        weaker = world.commit(turn({'projections': {'mana': spec}}))
        self.assertEqual(weaker.perceive('keeper', 'porch'), [])
        for value in (-0.1, 2, True, float('nan')):
            with self.assertRaises(ValueError):
                world.commit(turn({'edges': {'slow': {**data['edges']['slow'], 'transmittance': value}}}))

    def test_spatial_loss(self):
        state = initial('春节')
        state = advance(state, {**turn(), 'changes': {
            'scenes': {'kitchen': {'environment': {'smell': '茶香', 'smell_range': 8}}},
            'passages': {'bedroom_door': {'smell_transmission': 0.2}, 'kitchen_door': {'smell_transmission': 0.2}}}})
        self.assertEqual(view(state, 'anna')['smelled'], [])
        state = advance(state, {**turn(), 'changes': {'passages': {'bedroom_door': {'smell_transmission': 0.4}}}})
        self.assertEqual(view(state, 'anna')['smelled'], ['茶香'])

    def test_custom_graph(self):
        draft = turn(magic(), 90)
        Draft202012Validator(RULES.schema('turn')).validate(draft)
        state = advance(self.start, draft)
        Draft202012Validator(RULES.schema('snapshot')).validate(state)
        self.assertEqual(normalize(state), state)
        self.assertEqual(view(state, 'traveler')['signals'], [])
        signals = view(state, 'keeper')['signals']
        self.assertEqual([(e['message'], e['cost'], e['strength']) for e in signals], [('感到共鸣', 3, 2)])
        self.assertEqual(state['graph']['nodes']['gem']['properties']['energy'], 15)
        world = WorldGraph(state)
        self.assertEqual(world.path('mana', 'character:traveler', 'character:keeper')['cost'], 3)
        self.assertIsNone(world.path('mana', 'character:keeper', 'character:traveler')['cost'])
        after = advance(state, turn({'edges': {'fast': None}}, 5))
        self.assertEqual(after['graph']['nodes']['gem']['properties']['energy'], 25)
        self.assertEqual(view(after, 'keeper')['signals'], [])
        self.assertEqual(view(state, 'keeper')['signals'], signals)
        self.assertEqual(advance(after, turn(minutes=100))['graph']['nodes']['gem']['properties']['energy'], 100)

    def test_parallel_rules_and_cycles(self):
        data = magic()
        data['rules']['drain'] = {**data['rules']['fill'], 'per_minute': -3}
        data['projections']['mana']['direction'] = 'both'
        state = advance(self.start, turn(data))
        self.assertEqual(WorldGraph(state).path('mana', 'character:keeper', 'character:traveler')['cost'], 3)
        after = advance(state, turn(minutes=10))
        self.assertEqual(after['graph']['nodes']['gem']['properties']['energy'], 5)
        after = advance(after, turn(minutes=10))
        self.assertEqual(after['graph']['nodes']['gem']['properties']['energy'], 0)
        self.assertEqual(view(after, 'traveler')['signals'], [])

    def test_unsafe_or_inconsistent_declarations(self):
        before = advance(self.start, turn(magic()))
        copy = deepcopy(before)
        data = magic()
        for edits in [
            {'nodes': {'gem': None}},
            {'nodes': {'gem': {'type': 'Crystal', 'properties': {'energy': True}}}},
            {'nodes': {'gem': {'type': 'Crystal', 'properties': {'energy': 101}}}},
            {'edge_types': {'LocatedIn': data['edge_types']['Charge']}},
            {'edge_types': {'Charge': {**data['edge_types']['Charge'], 'unique': True}}},
            {'edges': {'dup': data['edges']['sense']}},
            {'edges': {'sense': {**data['edges']['sense'], 'target': 'scene:porch'}}},
            {'edges': {'sense': {**data['edges']['sense'], 'cost': -1}}},
            {'projections': {'sound': {'edges': ['Charge']}}},
            {'projections': {'mana': {'edges': ['Unknown']}}},
            {'rules': {'fill': {**data['rules']['fill'], 'target': 'Character', 'field': 'cash'}}},
            {'rules': {'fill': {**data['rules']['fill'], 'code': 'unsupported'}}},
            {'rules': {'fill': {**data['rules']['fill'], 'kind': 'exec'}}},
        ]:
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                advance(before, turn(edits, 10))
        self.assertEqual(before, copy)
        with self.assertRaises(ValueError):
            advance(before, {**turn(), 'changes': {'graph': {}}})
        clear = {group: dict.fromkeys(values) for group, values in data.items()}
        self.assertEqual(advance(before, turn(clear))['graph'], self.start['graph'])


if __name__ == '__main__':
    unittest.main()
