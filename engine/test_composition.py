"""Structural edges, ownership paths and identity across atomic rewrites."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import composition
from native_db import temporary
from observation import ObserverContext
from projection import panel, turn_projection
from properties import properties
import setting
from state import advance, initial, normalize
from test_type_modules import turn
from test_visits import invite
import timeline
from type_modules import builtin_definitions, reflect
from type_system.registry import Package, TypeRegistry
from type_system.sdk import Module
from visits import depart
from worldgraph import WorldGraph


def slot(label, *types, exposure='observable'):
    return {'label': label, 'accepts': list(types) or ['story.Eye'], 'exposure': exposure}


def mount(source, key, location='left'):
    return {'source': source, 'target': 'node:' + key, 'type': composition.HAS_PART, 'properties': {'slot': location}}


def eye(value=10):
    return {'type': 'story.Eye', 'properties': {'strain': value, 'red': 2}}


def command(name, roles, key='edit', **params):
    return {'id': key, 'type': 'composition.' + name, 'roles': roles, 'params': params}


def timer(owner='node:a'):
    return {'tick': {'owner': owner, 'field': 'strain', 'op': 'increase', 'value': 5, 'after': 3}}


class CompositionTest(unittest.TestCase):
    def setUp(self):
        config = setting.story('old-town').model_copy(deep=True)
        self.enterContext(patch.object(setting, 'story', return_value=config))
        slots = {'left': slot('左眼'), 'right': slot('右眼'),
                 'hidden': {'label': '内层', 'accepts': ['story.Case']}}
        config.definitions = {
            'properties': {
                'story.strain': {'type': 'core.Integer', 'label': '酸涩', 'audience': 'self'},
                'story.red': {'type': 'core.Integer', 'label': '发红', 'audience': 'public'},
                'story.tint': {'type': 'core.Integer', 'label': '颜色', 'audience': 'observable'}},
            'nodes': {
                'story.Case': {'role': 'part', 'slots': slots},
                'story.Stand': {'slots': slots},
                'story.Eye': {'role': 'part', 'properties': {'strain': 'story.strain', 'red': 'story.red'}}},
            'components': {'story.Extra': {'properties': {'feel': 'story.strain', 'tint': 'story.tint'}}},
            'edges': {'story.Link': {'source': 'core.Character', 'target': 'story.Eye',
                                     'properties': {'red': 'story.red'}},
                      'story.Inner': {'source': 'story.Eye', 'target': 'story.Eye'}},
            'archetypes': {'story.Observer': {'capabilities': ['spatial.Located', 'perception.Local'],
                                             'slots': slots}},
        }
        config.cast_archetypes = dict.fromkeys(config.cast, 'story.Observer')
        config.creation = {}
        config.starts[config.default_start] = setting.Start(scene='street')
        self.start = initial(seed=1)

    def pair(self, **options):
        return advance(self.start, turn(graph={'nodes': {'a': eye(), 'b': eye(20)}, 'edges': {
            'ma': mount('character:anna', 'a'), 'mb': mount('character:anna', 'b', 'right')}}, **options))

    def stand(self, **options):
        graph = {'nodes': {'stand': {'type': 'story.Stand', 'lifecycle': {'policy': 'temporary', 'turns': 1}},
                           'case': {'type': 'story.Case'}, 'a': eye(), 'b': eye()},
                 'edges': {'mc': mount('node:stand', 'case', 'hidden'), 'ma': mount('node:case', 'a'),
                           'mb': mount('node:case', 'b', 'right'),
                           'inner': {'type': 'story.Inner', 'source': 'node:a', 'target': 'node:b', 'strength': 'strong'},
                           'link': {'type': 'story.Link', 'source': 'character:tursom', 'target': 'node:a',
                                    'properties': {'red': 6}, **options}}}
        return advance(self.start, turn(graph=graph, timers=timer(),
                                        components={'node:a': {'story.Extra': {'feel': 12, 'tint': 7}}}))

    def test_four_eyes_permissions_and_reflection(self):
        first = self.pair(components={'node:a': {'story.Extra': {'feel': 12, 'tint': 7}}})
        state = advance(first, turn(graph={
            'nodes': {'c': eye(), 'd': eye()}, 'property_edits': {'node:a': {'strain': {'increase': 4}}},
            'edges': {'mc': mount('character:tursom', 'c'), 'md': mount('character:tursom', 'd', 'right')}}))
        def values(who):
            return {(r['owner'], r['key']): r['value'] for r in panel(state, observer=who) if r['owner'].startswith('node:')}
        anna, other = values('anna'), values('tursom')
        self.assertEqual(anna['node:a', 'strain'], '14')
        self.assertEqual(anna['node:b', 'strain'], '20')
        self.assertEqual(anna['node:a', 'story.Extra.feel'], '12')
        self.assertNotIn(('node:a', 'story.Extra.feel'), other)
        self.assertNotIn(('node:a', 'strain'), other)
        self.assertNotIn(('node:c', 'strain'), anna)
        self.assertEqual(other['node:a', 'story.Extra.tint'], '7')
        self.assertEqual(other['node:a', 'red'], '2')
        self.assertIn('左眼', ObserverContext(state, 'anna').names['node:a'])
        records = reflect(state)['entries']
        self.assertIn('story.Observer', records['story.Eye']['usages'])
        self.assertIn('story.Eye', records['story.Stand']['dependencies'])
        self.assertTrue(records[composition.HAS_PART]['definition']['intrinsic'])
        self.assertNotIn(composition.HAS_PART, state['graph']['edge_types'])
        self.assertEqual(next(properties(state, 'edge:ma')).value, 'left')
        self.assertEqual(normalize(state), state)

    def test_hidden_ancestor_cuts_off_edges_signals_and_public_values(self):
        graph = {'nodes': {'case': {'type': 'story.Case'}, 'a': eye()}, 'edges': {
            'mc': mount('character:anna', 'case', 'hidden'), 'ma': mount('node:case', 'a'),
            'leak': {'type': 'story.Link', 'source': 'character:tursom', 'target': 'node:a', 'properties': {'red': 8}}},
            'projections': {'back': {'edges': ['story.Link'], 'direction': 'reverse'},
                            'tree': {'edges': [composition.HAS_PART]}},
            'rules': {'leak': {'kind': 'signal', 'message': '秘密', 'projection': 'back', 'reach': 2,
                               'source': 'node:a', 'target': 'core.Character'}}}
        state = advance(self.start, turn(graph=graph))
        world = WorldGraph(state)
        self.assertEqual(world.path('tree', 'character:anna', 'node:a')['cost'], 2)
        self.assertFalse(world.path('sound', 'character:anna', 'node:a')['path'])
        self.assertEqual(world.neighbors('all', 'node:case')['incoming'][0]['properties'], {'slot': 'hidden'})
        self.assertTrue(list(world.effects('signal')))
        self.assertFalse(world.perceive('tursom', 'street'))
        scope = ObserverContext(state, 'tursom')
        for ref in ('node:case', 'node:a', 'edge:ma', 'edge:mc', 'edge:leak'):
            self.assertNotIn(ref, scope.names)
            self.assertNotIn(ref, scope.local)
            self.assertNotIn(ref, scope.endpoints)
            self.assertFalse(list(scope.visible(ref)))
            self.assertNotIn(ref, turn_projection(state)[1])
        self.assertIn('node:a', ObserverContext(state, 'anna').owned_parts)
        rows = composition.parts(state, 'character:anna')
        self.assertEqual(json.loads(json.dumps(rows))[1]['path'], ['hidden', 'left'])
        self.assertEqual(composition.parts(state, 'node:case')[0]['ref'], 'node:a')

    def test_offstage_and_sensor_do_not_grant_self(self):
        state = self.pair()
        state['characters']['tursom']['spatial']['scene'] = 'cafe'
        self.assertNotIn('node:a', ObserverContext(state, 'tursom').names)
        state['characters']['tursom']['observation_sources'] = ['anna']
        self.assertEqual([p.key for p, _ in ObserverContext(state, 'tursom').visible('node:a')], ['red'])

    def test_swap_move_delete_and_task_identity(self):
        state = self.pair(timers=timer())
        swap = command('Swap', {'a': 'node:a', 'b': 'node:b'})
        swapped = advance(state, turn(actions=[swap], minutes=1))
        effects = swapped['turn']['outcomes'][0]['effects']
        self.assertEqual([e['after']['slot'] for e in effects], ['right', 'left'])
        self.assertEqual(composition.parts(swapped, 'character:anna')[0]['ref'], 'node:b')
        move = command('Move', {'part': 'node:a', 'parent': 'character:tursom'}, slot='left')
        moved = advance(swapped, turn(actions=[move], minutes=2))
        self.assertEqual(moved['graph']['nodes']['a']['properties']['strain'], 15)
        self.assertEqual(moved['graph']['nodes']['b']['properties']['strain'], 20)
        self.assertNotIn('node:a', ObserverContext(moved, 'anna').owned_parts)
        self.assertIn('node:a', ObserverContext(moved, 'tursom').owned_parts)
        delete = command('Delete', {'part': 'node:a'}, 'drop')
        attach = command('Attach', {'part': 'node:c', 'parent': 'character:anna'}, slot='left', **eye(7))
        replaced = advance(state, turn(actions=[delete, attach]))
        self.assertNotIn('node:a', ObserverContext(replaced, 'anna').names)
        self.assertFalse(replaced['timers'])
        self.assertEqual(composition.parts(replaced, 'character:anna')[0]['ref'], 'node:c')
        with self.assertRaises(ValueError):
            advance(state, turn(actions=[delete], minutes=3))
        with self.assertRaises(ValueError):
            advance(state, turn(actions=[delete, {**attach, 'roles': {**attach['roles'], 'part': 'node:a'}}]))

    def test_atomic_rejections_and_raw_bypasses(self):
        state = self.pair()
        saved = deepcopy(state)
        for graph in ({'nodes': {'orphan': eye()}}, {'nodes': {'a': {'type': 'story.Case'}}},
                      {'edges': {'ma': None}}, {'edges': {'ma': mount('character:tursom', 'a')}},
                      {'property_edits': {'edge:ma': {'slot': 'right'}}},
                      {'edges': {'other': mount('character:tursom', 'a')}},
                      {'nodes': {'c': eye()}, 'edges': {'mc': mount('character:anna', 'c')}},
                      {'nodes': {'c': eye()}, 'edges': {'mc': mount('character:tursom', 'c', 'hidden')}},
                      {'nodes': {'c': eye()}, 'edges': {'mc': mount('item:suitcase', 'c')}},
                      {'nodes': {'c': {'type': 'story.Case'}, 'd': {'type': 'story.Case'}},
                       'edges': {'mc': mount('node:d', 'c', 'hidden'), 'md': mount('node:c', 'd', 'hidden')}}):
            with self.subTest(graph=graph), self.assertRaises(ValueError):
                advance(state, turn(graph=graph))
        for change in ({'enabled': False}, {'strength': 'strong'}, {'cost': 2}, {'transmittance': 0.5},
                       {'properties': {'slot': 'left', 'other': 2}}, {'lifecycle': {'policy': 'temporary', 'turns': 1}}):
            bad = deepcopy(state)
            bad['graph']['edges']['ma'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                normalize(bad)
        with self.assertRaises(ValueError):
            advance(state, turn(timers={'tick': {'owner': 'edge:ma', 'field': 'slot',
                                'op': 'set', 'value': 'right', 'after': 1}}))
        with self.assertRaises(ValueError):
            composition.action(state, command('Move', {'part': 'node:a', 'parent': 'character:anna'}, slot='right'))
        self.assertEqual(state, saved)

    def test_cascade_gc_and_strong_references(self):
        first = self.stand()
        result = WorldGraph(first).commit(turn())
        self.assertEqual(result.gc_report['removed']['node:a'], 'cascade')
        deleted = advance(first, turn(graph={'nodes': {'stand': None}}))
        for state in (result.snapshot, deleted):
            self.assertFalse(state['graph']['nodes'])
            self.assertFalse(state['graph']['edges'])
            self.assertFalse(state['timers'])
            self.assertFalse(state['components'])
        with self.assertRaisesRegex(ValueError, '到期'):
            advance(first, turn(minutes=3, graph={'nodes': {'stand': None}}))
        held = advance(self.stand(strength='strong'), turn())
        self.assertEqual(len(held['graph']['nodes']), 4)
        with self.assertRaisesRegex(ValueError, '强引用'):
            advance(held, turn(graph={'nodes': {'stand': None}}))
        released = advance(held, turn(graph={'nodes': {'stand': None}, 'edges': {'link': None}}))
        self.assertFalse(released['graph']['nodes'])
        move = command('Move', {'part': 'node:a', 'parent': 'character:anna'}, slot='left')
        with self.assertRaisesRegex(ValueError, '强引用'):
            advance(first, turn(actions=[move], graph={'nodes': {'stand': None}}))
        moved = advance(first, turn(actions=[move], graph={'nodes': {'stand': None}, 'edges': {'inner': None}}))
        self.assertEqual(set(moved['graph']['nodes']), {'a'})
        self.assertTrue(moved['timers'])

    def test_depth_parent_count_and_noncharacter_ownership(self):
        graph = {'nodes': {'root': {'type': 'story.Stand'}}, 'edges': {}}
        parent = 'node:root'
        for i in range(16):
            key = f'case_{i}'
            graph['nodes'][key] = {'type': 'story.Case'}
            graph['edges'][key] = mount(parent, key, 'hidden')
            parent = 'node:' + key
        state = advance(self.start, turn(graph=graph))
        self.assertEqual(len(composition.parts(state, 'node:root')[-1]['path']), 16)
        with self.assertRaisesRegex(ValueError, '深度'):
            advance(state, turn(graph={'nodes': {'a': eye()}, 'edges': {'ma': mount(parent, 'a')}}))
        bad = self.pair()
        bad['graph']['edges']['extra'] = {**bad['graph']['edges']['ma'], 'source': 'character:tursom'}
        with self.assertRaisesRegex(ValueError, '重复父级'):
            normalize(bad)
        with self.assertRaisesRegex(ValueError, '独立过期'):
            advance(state, turn(graph={'nodes': {'case_0': {
                'type': 'story.Case', 'lifecycle': {'policy': 'temporary', 'minutes': 1}}}}))
        state = advance(state, turn(
            definitions={'edges': {'local.See': {'source': 'core.Character', 'target': 'story.Stand'}}},
            graph={'nodes': {'a': eye()}, 'edges': {'ma': mount('node:root', 'a'),
                   'see': {'type': 'local.See', 'source': 'character:tursom', 'target': 'node:root'}}}))
        scope = ObserverContext(state, 'tursom')
        self.assertEqual([p.key for p, _ in scope.visible('node:a')], ['red'])
        self.assertFalse(scope.owned_parts)
        self.assertNotIn('node:case_0', scope.names)
        self.assertNotIn('node:a', ObserverContext(state, 'anna').names)

    def test_package_dependency_legacy_aliases_and_nonpart_self(self):
        parts = Module('sensors', '1.0.0')
        prop = parts.property('power', 'core.Integer', '电量')
        eye_type = parts.node('Sensor', role='part', power=prop)
        parts.node('Legacy', role=prop, slots=prop)
        base = Package.model_validate(parts.compile())
        addon = Module('devices_addon', '1.0.0')
        slots = {'port': slot('接口', eye_type)}
        addon.archetype('Host', slots=slots)
        addon.node('Stand', slots=slots)
        registry = TypeRegistry(builtin_definitions())
        with self.assertRaisesRegex(ValueError, '依赖'):
            registry.install([base, Package.model_validate(addon.compile())])
        addon.requires = {'sensors': '1.0.0'}
        data = registry.install([base, Package.model_validate(addon.compile())])
        self.assertEqual(data['nodes']['sensors.Legacy']['properties'], {'role': prop, 'slots': prop})
        self.assertEqual(data['archetypes']['devices_addon.Host']['slots'], slots)
        for spec in ({'properties': {'x': 'story.strain'}}, {'slots': {'port': slot('接口', 'story.Stand')}},
                     {'slots': {'port': slot('接口', 'story.Eye', 'story.Eye')}},
                     {'slots': {'port': slot('接口', exposure='public')}}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                advance(self.start, turn(definitions={'nodes': {'local.X': spec}}))
        with self.assertRaises(ValueError):
            advance(self.start, turn(graph={'nodes': {'root': {'type': 'story.Stand'}}},
                                     components={'node:root': {'story.Extra': {'feel': 12, 'tint': 7}}}))

    def test_history_preview_and_visits(self):
        first = self.pair()
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, self.start)
        original = timeline.play(db, turn(graph=first['turn']['graph']))
        request = turn(actions=[command('Swap', {'a': 'node:a', 'b': 'node:b'})])
        preview = timeline.reader(db, original).preview(request)
        node = timeline.play(db, request)
        self.assertEqual(preview['graph'], timeline.load(db, node)['graph'])
        self.assertEqual(composition.parts(timeline.window(db, node), 'character:anna')[0]['ref'], 'node:b')
        self.assertEqual(composition.parts(timeline.load(db, original), 'character:anna')[0]['ref'], 'node:a')
        timeline.mark(db, 'other', original, branch=True)
        fork = timeline.play(db, turn())
        self.assertEqual(composition.parts(timeline.load(db, fork), 'character:anna')[0]['ref'], 'node:a')
        with self.assertRaisesRegex(ValueError, '组合部件'):
            invite(self.start, first, 'anna')
        visiting = invite(self.start, self.start, 'anna')
        visiting = advance(visiting, turn(graph={'nodes': {'a': eye()}, 'edges': {'ma': mount('character:guest', 'a')}}))
        with self.assertRaisesRegex(ValueError, '组合部件'):
            depart(visiting, 'guest')
