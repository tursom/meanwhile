"""Placement-safe residues and branch-local, consumable item summaries."""

from copy import deepcopy
import unittest

from domains import lifecycle
import scenes
from state import advance, initial, normalize
from test_lifecycle import turn
from test_spatial_actions import action, play
from worldgraph import WorldGraph


def policy(scene='street', key='mat', text='杯垫', action='demote', minutes=10):
    return {'policy': 'idle', 'minutes': minutes, 'action': action,
            'detail': {'scene': scene, 'key': key, 'text': text}}


def create(state, items, **changes):
    return advance(state, turn(changes={'items': items, **changes}))


def pickup(item):
    return action('inventory.PickUp', 'tursom', item)


def drop(item):
    return action('inventory.Drop', 'tursom', item)


class PlacementTest(unittest.TestCase):
    def setUp(self):
        self.start = create(initial(seed=1), {'mat': {'name': '杯垫', 'lifecycle': policy()}})

    def assert_permanent(self, state, room='street'):
        self.assertIsNone(state['items']['mat']['lifecycle'])
        self.assertNotIn('item:mat', state['tracking']['stamps'])
        later = advance(state, turn(10080))
        self.assertEqual(scenes.item_rooms(later)['mat'], room)
        self.assertNotIn('mat', later['scenes']['street']['details'])

    def test_pickup_move_drop_and_fresh_declaration(self):
        home = play(initial('春节'), action('spatial.Move', 'tursom', route=['living_room', 'kitchen']))
        mat = {'name': '杯垫', 'location': {'scene': 'kitchen', 'anchor': 'counter', 'relation': 'on'},
               'lifecycle': policy('kitchen')}
        start = create(home, {'mat': mat})
        moved = play(start, pickup('mat'), action('spatial.Move', 'tursom', route=['living_room']), drop('mat'))
        self.assertEqual(scenes.item_rooms(moved)['mat'], 'living_room')
        self.assertIsNone(moved['items']['mat']['lifecycle'])
        later = advance(moved, turn(10080))
        self.assertIn('mat', later['items'])
        self.assertNotIn('mat', later['scenes']['kitchen']['details'])
        with self.assertRaises(ValueError):
            create(moved, {'mat': {'lifecycle': policy('kitchen')}})
        fresh = create(moved, {'mat': {'lifecycle': policy('living_room')}})
        self.assertIn('mat', advance(fresh, turn(9))['items'])
        self.assertEqual(advance(fresh, turn(10))['scenes']['living_room']['details']['mat'], '杯垫')
        self.assertEqual(advance(start, turn(10))['scenes']['kitchen']['details']['mat'], '杯垫')

    def test_roundtrip_and_handoff_do_not_restore_residue(self):
        self.assert_permanent(play(self.start, pickup('mat'), drop('mat')))
        self.assert_permanent(play(self.start, pickup('mat'),
                                   action('inventory.Give', 'tursom', 'mat', 'anna'),
                                   action('inventory.Drop', 'anna', 'mat')))
        held = advance(self.start, turn(changes={'characters': {'tursom': {'inventory': ['suitcase', 'mat']}}}))
        self.assert_permanent(held)
        with self.assertRaises(ValueError):
            create(held, {'mat': {'lifecycle': policy()}})

    def test_placement_edits_and_legacy_nested_item(self):
        on = {'scene': 'street', 'anchor': 'doorstep', 'relation': 'on'}
        for kind in ('demote', 'summarize'):
            life = policy(action=kind)
            start = create(self.start, {'mat': {'lifecycle': life}, 'bag': {'name': '包'},
                                        'box': {'name': '盒', 'location': {'target': 'bag', 'relation': 'inside'}}})
            self.assert_permanent(create(start, {'mat': {'location': on}}))
            inside = {'target': 'box', 'relation': 'inside'}
            for loc in (inside, {**on, 'relation': 'under'}, {**on, 'relation': 'inside'}):
                with self.subTest(kind=kind, loc=loc), self.assertRaises(ValueError):
                    create(start, {'mat': {'location': loc, 'lifecycle': life}})
            packed = create(start, {'mat': {'location': inside}})
            self.assert_permanent(packed)
            # Simulate a pre-fix archive where a hidden child retained the declaration.
            packed['items']['mat']['lifecycle'] = deepcopy(start['items']['mat']['lifecycle'])
            packed['tracking']['stamps']['item:mat'] = deepcopy(start['tracking']['stamps']['item:mat'])
            self.assert_permanent(create(packed, {'bag': {'location': on}}))
            away = play(packed, pickup('bag'), action('spatial.Move', 'tursom', route=['cafe']), drop('bag'))
            self.assert_permanent(away, 'cafe')

    def test_gc_checks_legacy_placements_and_retains_dependencies(self):
        ref = {'type': 'core.ItemRef', 'label': '关联', 'value': 'other'}
        state = create(self.start, {'mat': {'extensions': {'link': ref}},
                                    'other': {'name': '茶杯', 'lifecycle': {'policy': 'temporary', 'minutes': 10}}})
        for loc in ({'scene': 'cafe', 'relation': 'at'},
                    {'scene': 'street', 'relation': 'under', 'anchor': 'doorstep'}, None):
            old = deepcopy(state)
            old['items']['mat']['location'] = loc
            if loc is None:
                old['characters']['anna']['inventory'].append('mat')
            result = WorldGraph(old).commit(turn(10))
            self.assertEqual(result.gc_report['protected']['item:mat'], 'detail_location')
            self.assertEqual(result.gc_report['protected']['item:other'], 'reference')
            self.assertNotIn('mat', result.snapshot['scenes']['street']['details'])
        state['items']['mat']['lifecycle']['detail']['scene'] = 'gone'
        self.assertIn('mat', WorldGraph(state).commit(turn(10)).snapshot['items'])


def spoons(count=3):
    return {f's{i}': {'name': '勺子', 'lifecycle': policy(key='spoons', text='木勺', action='summarize')}
            for i in range(count)}


def building(state):
    return state['resources']['building']


def group(state):
    return building(state)['groups']['street.spoons']


def materialize(item, revision):
    request = action('building.Materialize', 'tursom', detail='spoons', revision=revision)
    request['params']['item'] = item
    return request


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self.start = create(initial(seed=1), spoons())
        self.start['resources']['building'] = {'enabled': True, 'sources': {}, 'groups': {}, 'used': [],
                                               'templates': {}, 'policies': {}, 'recipes': {}, 'catalog': {}}

    def test_opt_in_only(self):
        for enabled in (False, 1, None):
            state = deepcopy(self.start)
            if enabled is None:
                del state['resources']['building']
            else:
                building(state)['enabled'] = enabled
            result = advance(state, turn(10))
            self.assertEqual(result['scenes']['street']['details']['spoons'], '木勺')
            self.assertEqual(result['resources'].get('building'), state['resources'].get('building'))
        self.start['evolution'] = {'active': 'a', 'facets': {'a': {'layer': 'x'}}, 'layers': {'x': {'space': 'graph'}}}
        self.start['world']['elapsed_minutes'] += 10
        lifecycle.collect(self.start)
        self.assertEqual(building(self.start)['groups'], {})

    def test_materialize_pickup_and_rollback(self):
        state = advance(self.start, turn(10))
        rev = group(state)['revision']
        take = materialize('one', rev)
        before = deepcopy(state)
        with self.assertRaises(ValueError):
            play(state, take, pickup('one'), action('spatial.Move', 'tursom', route=['missing']))
        with self.assertRaisesRegex(ValueError, '修订'):
            play(state, take, materialize('two', rev))
        self.assertEqual(state, before)
        result = play(state, take, pickup('one'))
        self.assertEqual(scenes.owners(result)['one'], 'tursom')
        self.assertEqual(result['items']['one']['name'], '勺子')
        self.assertEqual(group(result)['count'], 2)
        self.assertGreater(group(result)['revision'], rev)
        self.assertEqual(result['scenes']['street']['details']['spoons'], '木勺（剩余2件）')
        self.assertEqual(normalize(result), result)
        with self.assertRaisesRegex(ValueError, '修订'):
            play(result, materialize('two', rev))
        self.assertEqual(group(state)['count'], 3)
        self.assertEqual(group(result)['count'], 2)
        for text in (None, '新摘要'):
            with self.assertRaises(ValueError):
                advance(result, turn(changes={'scenes': {'street': {'details': {'spoons': text}}}}))

    def test_take_exactly_one(self):
        state = advance(self.start, turn(10))
        before = deepcopy(state)
        initial_rev = group(state)['revision']
        for bad in (None, True, 0, -1, float(initial_rev), str(initial_rev), initial_rev + 1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                lifecycle.take_detail(state, 'street', 'spoons', bad)
            self.assertEqual(state, before)
        for i in (3, 2, 1):
            self.assertEqual(group(state)['count'], i)
            self.assertEqual(lifecycle.take_detail(state, 'street', 'spoons', group(state)['revision']), '木勺')
        self.assertFalse(building(state)['groups'])
        self.assertNotIn('spoons', state['scenes']['street']['details'])
        with self.assertRaises(ValueError):
            lifecycle.take_detail(state, 'street', 'spoons')

    def test_last_member_then_recreate_same_key(self):
        state = advance(self.start, turn(10))
        for item in ('one', 'two'):
            state = play(state, materialize(item, group(state)['revision']))
        rev = group(state)['revision']
        del building(state)['group_revision']  # Imported manifest with no high-water mark.
        state = play(state, materialize('last', rev))
        self.assertNotIn('spoons', state['scenes']['street']['details'])
        self.assertFalse(building(state)['groups'])
        state = create(state, {'last': {'lifecycle': policy(key='spoons', text='木勺', action='summarize')}})
        state = advance(state, turn(10))
        self.assertEqual(group(state)['count'], 1)
        self.assertGreater(group(state)['revision'], rev)
        with self.assertRaisesRegex(ValueError, '修订'):
            play(state, materialize('again', rev))

    def test_oversized_summary_and_single_collision(self):
        for item in spoons():
            self.start['items'][item]['lifecycle']['detail']['text'] = '勺' * lifecycle.DETAIL_LENGTH
        result = WorldGraph(self.start).commit(turn(10))
        self.assertFalse(result.gc_report['removed'])
        self.assertEqual(result.gc_report['protected']['item:s0'], 'detail_conflict')
        self.assertFalse(building(result.snapshot)['groups'])
        items = spoons(1)
        items['z'] = {'name': '其他物品', 'lifecycle': policy(key='spoons', text='木勺（剩余1件）')}
        start = create(initial(seed=1), items)
        start['resources']['building'] = building(self.start)
        result = WorldGraph(start).commit(turn(10))
        self.assertEqual(result.gc_report['protected']['item:z'], 'detail_conflict')
        self.assertEqual(group(result.snapshot)['count'], 1)

    def test_only_count_final_removals_and_merge_later(self):
        items = spoons()
        items['s2']['lifecycle']['minutes'] = 20
        ref = {'type': 'core.ItemRef', 'label': '关联', 'value': 's1'}
        items['mat'] = {'name': '杯垫', 'lifecycle': policy(), 'extensions': {'link': ref}}
        state = create(initial(seed=1), items, scenes={'street': {'details': {'mat': '已有背景'}}})
        state['resources']['building'] = building(self.start)
        result = WorldGraph(state).commit(turn(10))
        self.assertEqual(result.gc_report['protected'], {'item:mat': 'detail_conflict', 'item:s1': 'reference'})
        self.assertEqual(group(result.snapshot)['count'], 1)
        more = result.commit(turn(10)).snapshot
        self.assertEqual(group(more)['count'], 2)
        self.assertGreater(group(more)['revision'], group(result.snapshot)['revision'])

    def test_conflicts_and_invalid_balances(self):
        self.start['scenes']['street']['details']['spoons'] = '木勺'
        result = WorldGraph(self.start).commit(turn(10))
        self.assertFalse(result.gc_report['removed'])
        self.assertFalse(building(result.snapshot)['groups'])
        del self.start['scenes']['street']['details']['spoons']
        self.start['items']['s2']['name'] = '叉子'
        state = advance(self.start, turn(10))
        self.assertEqual(group(state)['count'], 2)
        self.assertIn('s2', state['items'])
        for count in (0, -1, True):
            broken = deepcopy(state)
            group(broken)['count'] = count
            with self.assertRaises(ValueError):
                lifecycle.take_detail(broken, 'street', 'spoons', group(state)['revision'])
        state['scenes']['street']['details']['spoons'] = '几件餐具'
        with self.assertRaises(ValueError):
            lifecycle.take_detail(state, 'street', 'spoons', group(state)['revision'])

    def test_single_and_unaccounted_detail(self):
        room = self.start['scenes']['street']
        room['details'] = {'old': '几件餐具', 'mat': '杯垫'}
        with self.assertRaises(ValueError):
            lifecycle.take_detail(self.start, 'street', 'old', 1)
        self.assertEqual(lifecycle.take_detail(self.start, 'street', 'mat'), '杯垫')
        self.assertEqual(room['details'], {'old': '几件餐具'})
