import sqlite3
import unittest
from copy import deepcopy

from jsonschema import Draft202012Validator

import timeline
from contracts import default_rules
from scenes import view
from state import advance, initial, normalize
from type_system.values import PRIMITIVES, resolve_value
from worldgraph import WorldGraph


RULES = default_rules()


def hidden(kind):
    return {'type': kind, 'label': '属性', 'audience': 'hidden', 'importance': 'normal', 'unit': None}


def magic():
    return {
        'node_types': {'graph.Crystal': {'fields': {'energy': hidden('std.Percentage')}}},
        'nodes': {'gem': {'type': 'graph.Crystal', 'properties': {'energy': 15}}},
        'edge_types': {
            'graph.Charge': {'source': 'core.Character', 'target': 'graph.Crystal', 'unique': False},
            'graph.Resonance': {'source': 'graph.Crystal', 'target': 'core.Character', 'fields': {'name': hidden('core.Text')}}},
        'edges': {
            'slow': {'type': 'graph.Charge', 'source': 'character:traveler', 'target': 'node:gem', 'cost': 4},
            'fast': {'type': 'graph.Charge', 'source': 'character:traveler', 'target': 'node:gem', 'cost': 1},
            'sense': {'type': 'graph.Resonance', 'source': 'node:gem', 'target': 'character:keeper',
                      'cost': 2, 'properties': {'name': '共鸣'}}},
        'projections': {'mana': {'edges': ['graph.Charge', 'graph.Resonance']}},
        'rules': {
            'glow': {'kind': 'signal', 'message': '感到共鸣', 'projection': 'mana',
                     'source': 'character:traveler', 'target': 'core.Character', 'reach': 4},
            'fill': {'kind': 'adjust', 'field': 'energy', 'per_minute': 2, 'projection': 'mana',
                     'source': 'character:traveler', 'target': 'graph.Crystal', 'reach': 5}}}


def charged():
    data = magic()
    data['node_types']['graph.Crystal']['fields'] = {
        'energy': {'type': 'std.Percentage', 'label': '能量', 'audience': 'observable', 'importance': 'high'},
        'balance': hidden('core.Integer'), 'active': hidden('core.Boolean')}
    data['nodes']['gem']['properties'].update(balance=-5, active=True)
    data['edge_types']['graph.Charge']['fields'] = {
        'rate': {'type': 'core.Integer', 'label': '速率', 'audience': 'endpoints', 'importance': 'normal', 'unit': '点/分'},
        'load': hidden('std.Percentage')}
    for key in ('slow', 'fast'):
        data['edges'][key]['properties'] = {'rate': 100, 'load': 98}
    data['rules']['boost'] = {**data['rules']['fill'], 'target': 'graph.Charge', 'field': 'rate'}
    return data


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
        suitcase = world.neighbors('all', 'item:suitcase')
        self.assertEqual(suitcase['type'], 'core.Item')
        self.assertEqual(suitcase['incoming'][0], {'source': 'character:tursom', 'type': 'core.Carries'})
        street = world.neighbors('sound', a)
        self.assertEqual(street['type'], 'core.Scene')
        self.assertEqual({edge['type'] for edge in street['outgoing']}, {'core.Passage'})
        changed = advance(start, {**turn(), 'changes': {'passages': {'front': {'door': 'open'}}}})
        self.assertEqual(WorldGraph(changed).path('movement', a, b)['cost'], 1)
        self.assertIsNone(world.path('movement', a, b)['cost'])

    def test_qualified_native_projection(self):
        world = WorldGraph(self.start).commit(turn({'projections': {'bonds': {'edges': ['core.Feelings']}}}))
        keeper = world.neighbors('bonds', 'character:keeper')
        self.assertEqual(keeper['type'], 'core.Character')
        edge, = keeper['outgoing']
        self.assertEqual(edge['type'], 'core.Feelings')
        self.assertEqual(edge['properties'], self.start['relationships']['keeper->traveler'])

    def test_no_short_type_references(self):
        schema = Draft202012Validator(RULES.schema('turn'))
        graph = magic()
        for edits in [
            {'node_types': {'Crystal': {}}}, {'edge_types': {'Charge': None}},
            {'node_types': {'magic.Crystal': None}}, {'edge_types': {'core.Passage': None}},
            {'nodes': {'gem': {'type': 'Crystal'}}},
            {'edges': {'fast': {**graph['edges']['fast'], 'type': 'Charge'}}},
            {'edge_types': {'graph.Link': {'source': 'Character', 'target': 'graph.Crystal'}}},
            {'edge_types': {'graph.Link': {'source': 'core.Character', 'target': 'Crystal'}}},
            {'projections': {'doors': {'edges': ['Passage']}}},
            {'rules': {'glow': {**graph['rules']['glow'], 'target': 'Character'}}},
            {'rules': {'fill': {**graph['rules']['fill'], 'target': 'Crystal'}}},
            *({'node_types': {'graph.Test': {'fields': {'x': hidden(name)}}}}
              for name in ('Text', 'Integer', 'Boolean', 'Percentage')),
        ]:
            with self.subTest(edits=edits):
                self.assertFalse(schema.is_valid(turn(edits)))
                with self.assertRaises(ValueError):
                    RULES.turn.model_validate(turn(edits))
        for name, spec in PRIMITIVES.items():
            short = name.split('.')[1]
            definitions = {'types': {short: spec}}
            with self.subTest(name=name):
                self.assertEqual(resolve_value(definitions, name), spec)
                with self.assertRaises(ValueError):
                    resolve_value(definitions, short)

    def test_no_short_snapshot_declarations(self):
        schema = Draft202012Validator(RULES.schema('snapshot'))
        data = advance(self.start, turn(magic()))
        for group, name in [('node_types', 'Crystal'), ('edge_types', 'Charge')]:
            snapshot = deepcopy(data)
            table = snapshot['graph'][group]
            table[name] = table.pop('graph.' + name)
            with self.subTest(group=group):
                self.assertFalse(schema.is_valid(snapshot))
                with self.assertRaises(ValueError):
                    normalize(snapshot)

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
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, self.start)
        reader = timeline.reader(db, timeline.play(db, turn({'events': {'letter': one, 'hide': two}})))
        self.assertEqual(reader.memories('keeper'), [{'event': 'letter', 'role': 'core.Witnessed', 'summary': '以为是药方'}])
        self.assertEqual([m['summary'] for m in reader.memories('traveler')], ['一封信落在门口', '收起信'])
        self.assertEqual(len(reader.memories('traveler', limit=1)), 1)
        self.assertEqual(world.snapshot['graph']['events']['hide']['perspectives'], {})
        for invalid in ({'witnesses': ['ghost']}, {'witnesses': ['traveler']},
                        {'perspectives': {'keeper': '猜测'}}, {'perspectives': {'traveler': '收起信'}}):
            with self.assertRaises(ValueError):
                world.commit(turn({'events': {'hide': {**two, **invalid}}}))

    def test_field_metadata(self):
        data = charged()
        draft = turn(data)
        Draft202012Validator(RULES.schema('turn')).validate(draft)
        state = advance(self.start, draft)
        Draft202012Validator(RULES.schema('snapshot')).validate(state)
        self.assertEqual(normalize(state), state)
        self.assertEqual(state['graph']['edge_types']['graph.Charge']['fields'], data['edge_types']['graph.Charge']['fields'])
        self.assertEqual(state['graph']['node_types']['graph.Crystal']['fields']['balance']['type'], 'core.Integer')
        for group, kind, invalid in [('node_types', 'graph.Crystal', ['self', 'source', 'target', 'endpoints']),
                                     ('edge_types', 'graph.Charge', ['self'])]:
            spec = data[group][kind]
            field = next(iter(spec['fields'].values()))
            bad = [{**field, 'audience': value} for value in invalid + ['unknown']]
            bad.extend({k: v for k, v in field.items() if k != missing}
                       for missing in ('type', 'label', 'audience', 'importance'))
            bad.extend({**field, **patch} for patch in [
                {'label': ' '}, {'label': '字' * 33}, {'unit': '\t'}, {'unit': '字' * 13},
                {'type': 'Number'}, {'importance': 'urgent'}, {'extra': 1}])
            for value in [*bad, 'core.Integer']:
                with self.subTest(group=group, value=value), self.assertRaises(ValueError):
                    RULES.turn.model_validate(turn({group: {kind: {**spec, 'fields': {'x': value}}}}))

    def test_property_edits_after_settlement(self):
        world = WorldGraph(self.start).commit(turn(charged()))
        edits = {'edge:fast': {'rate': {'increase': 1}, 'load': {'decrease': 3}},
                 'node:gem': {'energy': 42, 'active': False}, 'edge:sense': {'name': '回声'}}
        draft = turn({'property_edits': edits}, 5)
        schema = Draft202012Validator(RULES.schema('turn'))
        schema.validate(draft)
        for invalid in ({'character:keeper': {'cash': 5}}, {'node:gem': {'bad.key': 1}}):
            self.assertFalse(schema.is_valid(turn({'property_edits': invalid})))
        after = world.commit(draft)
        state = after.snapshot
        self.assertEqual(state['graph']['edges']['fast']['properties'], {'rate': 111, 'load': 95})
        self.assertEqual(state['graph']['edges']['sense']['properties'], {'name': '回声'})
        self.assertEqual(state['graph']['nodes']['gem']['properties'], {'energy': 42, 'balance': -5, 'active': False})
        self.assertEqual(state['turn']['graph']['property_edits'], edits)
        self.assertNotIn('property_edits', state['graph'])
        self.assertTrue({('graph', 'edges', 'fast'), ('graph', 'nodes', 'gem')} <= after.dirty)
        self.assertEqual(world.snapshot['graph']['edges']['fast']['properties']['rate'], 100)
        self.assertEqual(normalize(state), state)

    def test_qualified_fields_and_permissions(self):
        data = charged()
        data['node_types']['graph.Crystal']['fields']['energy']['type'] = 'local.Charge'
        data['edge_types']['graph.Charge']['fields']['load']['type'] = 'local.Locked'
        definitions = {'types': {
            'local.Charge': {'base': 'core.Integer', 'min': 5, 'max': 18, 'operations': ['increase', 'decrease']},
            'local.Locked': {'base': 'core.Integer', 'operations': []}}}
        world = WorldGraph(self.start).commit({**turn(data), 'definitions': definitions})
        after = world.commit(turn(minutes=5))
        self.assertEqual(after.snapshot['graph']['nodes']['gem']['properties']['energy'], 18)
        edited = after.commit(turn({'property_edits': {'node:gem': {'energy': {'decrease': 13}}}}))
        self.assertEqual(edited.snapshot['graph']['nodes']['gem']['properties']['energy'], 5)
        for ref, patch in [('node:gem', {'energy': 6}), ('node:gem', {'energy': {'increase': 4}}),
                           ('edge:fast', {'load': {'decrease': 1}}), ('edge:fast', {'load': 20})]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                world.commit(turn({'property_edits': {ref: patch}}))
        data['edges']['fast']['properties']['load'] = 20
        with self.assertRaises(ValueError):
            world.commit(turn({'edges': {'fast': data['edges']['fast']}}))
        with self.assertRaises(ValueError):
            world.commit(turn({'rules': {'bad': {**data['rules']['boost'], 'field': 'load'}}}))
        for kind in ('local.Missing', 'std.Resource', 'core.Enum'):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                world.commit(turn({'node_types': {'graph.Unused': {'fields': {'x': hidden(kind)}}}}))

    def test_invalid_property_edits_are_atomic(self):
        data = charged()
        world = WorldGraph(self.start).commit(turn(data))
        before = world.snapshot
        bad = [{'node:gem': {'energy': v}} for v in [
            None, True, '2', 2.0, -1, 101, {}, {'increase': 0}, {'decrease': -1}, {'increase': True},
            {'increase': 1.0}, {'increase': '1'}, {'increase': 1, 'decrease': 1}, {'set': 10},
            {'increase': 86}, {'decrease': 20}]]
        bad.extend([{'node:gem': {}}, {'node:gem': {'active': 1}}, {'node:gem': {'active': {'increase': 1}}},
                    {'edge:sense': {'name': {'decrease': 1}}}, {'edge:sense': {'name': '  '}},
                    {'edge:fast': {'enabled': False}}, {'edge:fast': {'rate': False}},
                    {'node:gem': {'energy': 50}, 'edge:fast': {'load': 101}}])
        bad.extend({ref: {'energy': 20}} for ref in ['gem', 'node:gem:x', 'character:keeper', 'node:x', 'edge:x'])
        drafts = [{'property_edits': edits} for edits in bad]
        for group, key in [('nodes', 'gem'), ('edges', 'fast')]:
            for declaration in (None, data[group][key]):
                drafts.append({group: {key: declaration}, 'property_edits': {
                    f'{group[:-1]}:{key}': data[group][key]['properties']}})
        for edits in drafts:
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                world.commit(turn(edits, 1))
        self.assertEqual(world.snapshot, before)

    def test_property_idle_and_expiry_validation(self):
        data = charged()
        data['rules'] = {}
        for obj in (data['edges']['fast'], data['nodes']['gem']):
            obj['lifecycle'] = {'policy': 'idle', 'turns': 1}
        world = WorldGraph(self.start).commit(turn(data))
        with self.assertRaises(ValueError):
            world.commit(turn({'property_edits': {'edge:fast': {'load': 101}}}))
        renewed = world.commit(turn({'property_edits': {'edge:fast': {'rate': 101}}}))
        self.assertIn(('tracking',), renewed.dirty)
        for ref in ('edge:fast', 'node:gem'):
            stamp = renewed.snapshot['tracking']['stamps'][ref]
            self.assertEqual((stamp['created_turn'], stamp['active_turn']), (1, 2))
        expired = renewed.commit(turn({'property_edits': {'edge:fast': {'rate': 101}}}))
        self.assertEqual(expired.gc_report['removed']['edge:fast'], 'turns')
        self.assertNotIn('gem', expired.snapshot['graph']['nodes'])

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

    def test_edge_adjust_parallel_and_bidirectional(self):
        data = charged()
        data['projections']['mana']['direction'] = 'both'
        rules = data['rules']
        rules['debit'] = {**rules['fill'], 'field': 'balance', 'per_minute': -3}
        rules['heat'] = {**rules['boost'], 'field': 'load', 'per_minute': 5}
        rules['cool'] = {**rules['heat'], 'per_minute': -4}
        world = WorldGraph(self.start).commit(turn(data, 10))
        hits = [(e['target'], e['cost']) for e in world.effects() if e['rule'] == 'boost']
        self.assertEqual(hits, [('edge:fast', 1), ('edge:slow', 4)])
        after = world.commit(turn(minutes=3))
        graph = after.snapshot['graph']
        self.assertEqual(graph['nodes']['gem']['properties']['balance'], -14)
        for key in ('fast', 'slow'):
            self.assertIn(('graph', 'edges', key), after.dirty)
            self.assertEqual(graph['edges'][key]['properties'], {'rate': 106, 'load': 100})

    def test_edge_adjust_reverse_reach_loss_and_deadlines(self):
        data = charged()
        boost = {**data['rules']['boost'], 'source': 'character:keeper', 'reach': 3}
        data['rules'] = {'boost': boost}
        edges = data['edges']
        edges['sense'].update(transmittance=0.5, lifecycle={'policy': 'temporary', 'minutes': 3})
        edges['fast']['transmittance'] = 0.1
        edges['off'] = {**edges['fast'], 'enabled': False}
        edges['dim'] = {**edges['fast'], 'transmittance': 0.09}
        edges['brief'] = {**edges['fast'], 'lifecycle': {'policy': 'temporary', 'minutes': 1}}
        forward = WorldGraph(self.start).commit(turn(data))
        self.assertEqual(list(forward.effects()), [])
        reverse = {**data['projections']['mana'], 'direction': 'reverse'}
        world = forward.commit(turn({'projections': {'mana': reverse}}))
        hits = {(e['target'], e['cost'], e['intensity'], e['strength']) for e in world.effects()}
        self.assertEqual(hits, {('edge:fast', 3, 0.05, 1), ('edge:brief', 3, 0.05, 1)})
        after = world.commit(turn(minutes=10))
        rates = {k: e['properties']['rate'] for k, e in after.snapshot['graph']['edges'].items()}
        self.assertEqual(rates, {'fast': 106, 'off': 100, 'dim': 100, 'slow': 100})
        self.assertEqual(list(after.effects()), [])

    def test_edge_adjust_stronger_detour_and_rule_validation(self):
        data = charged()
        data['edge_types']['graph.Resonance']['fields']['power'] = hidden('core.Integer')
        data['edges']['sense'].update(properties={'name': '共鸣', 'power': 1}, transmittance=0.1)
        data['edges']['fast']['transmittance'] = 0.06
        data['edges']['slow']['transmittance'] = 0.5
        rule = {**data['rules']['boost'], 'target': 'graph.Resonance', 'field': 'power', 'reach': 6}
        data['rules']['boost'] = rule
        world = WorldGraph(self.start).commit(turn(data))
        hits = [(e['target'], e['cost'], e['intensity']) for e in world.effects() if e['rule'] == 'boost']
        self.assertEqual(hits, [('edge:sense', 6, 0.05)])
        for invalid in [{'field': 'name'}, {'field': 'missing'}, {'target': 'graph.Crystal', 'field': 'active'},
                        {'target': 'core.Feelings', 'field': 'affection'}, {'per_minute': 0},
                        {**data['rules']['glow'], 'target': 'graph.Charge'}]:
            bad = invalid if 'kind' in invalid else {**rule, **invalid}
            with self.subTest(rule=bad), self.assertRaises(ValueError):
                world.commit(turn({'rules': {'bad': bad}}))

    def test_property_edits_and_adjust_in_blocks(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        base = normalize({**self.start, 'graph': charged()})
        timeline.start(db, base)
        draft = turn({'property_edits': {'edge:fast': {'rate': {'decrease': 7}}, 'node:gem': {'energy': 42}}}, 1)
        expected = advance(base, draft)
        self.assertEqual(timeline.reader(db, 0).preview(draft)['graph'], expected['graph'])
        first = timeline.play(db, draft)
        self.assertEqual(timeline.load(db, first), expected)
        self.assertEqual(timeline.load(db, 0), base)
        second = timeline.play(db, turn(minutes=5))
        self.assertEqual(timeline.load(db, second), advance(expected, turn(minutes=5)))
        with self.assertRaises(ValueError):
            timeline.play(db, turn({'property_edits': {'edge:fast': {'load': 101}}}, 1))
        self.assertEqual(timeline.active(db)[1], second)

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
            {'nodes': {'gem': {'type': 'graph.Crystal', 'properties': {'energy': True}}}},
            {'nodes': {'gem': {'type': 'graph.Crystal', 'properties': {'energy': 101}}}},
            {'edge_types': {'core.LocatedIn': data['edge_types']['graph.Charge']}},
            {'edge_types': {'graph.Charge': {**data['edge_types']['graph.Charge'], 'unique': True}}},
            {'edges': {'dup': data['edges']['sense']}},
            {'edges': {'sense': {**data['edges']['sense'], 'target': 'scene:porch'}}},
            {'edges': {'sense': {**data['edges']['sense'], 'cost': -1}}},
            {'projections': {'sound': {'edges': ['graph.Charge']}}},
            {'projections': {'mana': {'edges': ['graph.Unknown']}}},
            {'rules': {'fill': {**data['rules']['fill'], 'target': 'core.Character', 'field': 'cash'}}},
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
