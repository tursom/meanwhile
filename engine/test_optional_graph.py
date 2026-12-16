"""Sparse native fields across graph projections, rules and slot-local windows."""

import unittest
from unittest.mock import patch

import blocks
from observation import ObserverContext
from properties import properties
import scenes
import setting
import state
from test_blocks import turn
from native_db import temporary
import timeline as tree
from worldgraph import WorldGraph


class OptionalGraphTest(unittest.TestCase):
    def setUp(self):
        data = state.initial(seed=1)
        profiles = {who: person['profile'] for who, person in data['characters'].items()}
        catalog = data['resources']['catalog']
        cast = catalog['resources']['saint_petersburg.Story']['data']['cast']
        cast.update(dict.fromkeys(('east', 'west', 'other'), 'shared.anna'))
        data['components'] = {}
        data['resources']['bindings'] = {who: [] for who in cast}
        people = {'tursom': state.character(profiles['tursom'], capabilities=['perception.Network']),
                  'anna': state.character(profiles['anna'])}
        people['tursom']['observation_sources'] = ['east', 'west']
        for key in ('east', 'west', 'other'):
            caps = ['spatial.Located', 'perception.Local', 'economy.Wallet']
            people[key] = state.character(profiles['anna'], capabilities=caps)
            people[key]['spatial']['scene'] = key
        data.update(characters=people, relationships={}, passages={},
                    scenes={k: {'name': k, 'last_updated': 0} for k in ('east', 'west', 'other')},
                    items={k: {'name': k, 'location': {'scene': k, 'relation': 'at'}}
                           for k in ('east', 'west', 'other')})
        data['world']['location'] = None
        self.data = state.normalize(data)

    def test_local_sources_and_clock(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, self.data)
        reader = tree.reader(db, 0)
        self.assertEqual({v for _, v in reader.items('@who/')}, {'east', 'west', 'other'})
        ext = {'type': 'core.Boolean', 'label': 'online', 'value': True, 'remaining_minutes': 2}
        draft = turn(3, changes={'characters': {'tursom': {'extensions': {'online': ext}}}})
        after = reader.preview(draft)
        preview = blocks.View(after, db._call('read', node=0, section='private'))
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            local = reader.window(context=True)
            self.assertEqual(set(local['characters']), {'tursom', 'east', 'west'})
            self.assertEqual(set(local['items']), {'east', 'west'})
            self.assertEqual(set(local['scenes']), {'east', 'west'})
            self.assertFalse(reader.window('anna')['characters']['anna']['capabilities'])
            self.assertIsNone(local['world']['location'])
            observer = ObserverContext(local, 'tursom')
            self.assertEqual(set(observer.items), {'east', 'west'})
            self.assertFalse(list(observer.visible('character:east')))
            self.assertEqual(set(ObserverContext(local, 'east').items), {'east'})
            self.assertEqual(scenes.view(local, 'tursom'), scenes.view(self.data, 'tursom'))
            first = tree.play(db, draft)
            current = tree.window(db, first)
            self.assertEqual(current['characters'], preview.window()['characters'])
            self.assertEqual(tree.load(db, first)['characters'], after['characters'])
            self.assertEqual(current['scenes']['west']['last_updated'], 3)
            self.assertEqual([p.key for p in properties(current, 'character:tursom')], ['online'])
            second = tree.play(db, turn(2))
        expected = state.advance(state.advance(self.data, draft), turn(2))
        self.assertEqual(tree.load(db, second), expected)
        self.assertEqual(expected['characters']['tursom'], self.data['characters']['tursom'])

    def test_direct_room_signals_only(self):
        self.data['characters']['east'].update(observation_sources=['other'])
        self.data['characters']['east']['capabilities'].append('perception.Network')
        self.data['passages'] = {key: {'a': 'west', 'b': key, 'door': 'open'} for key in ('east', 'other')}
        self.data['graph']['rules']['echo'] = {'kind': 'signal', 'message': 'echo', 'projection': 'sound',
                                              'source': 'scene:west', 'target': 'core.Scene', 'reach': 1}
        world = WorldGraph(self.data)
        self.assertFalse(world.neighbors('all', 'character:tursom')['outgoing'])
        self.assertEqual(world.perceive('tursom', None), [])
        self.assertEqual(world.perceive('tursom', 'east')[0]['target'], 'scene:east')
        self.assertEqual(world.perceive('east', 'other')[0]['target'], 'scene:other')
        self.assertEqual(world.perceive('tursom', 'other'), [])
        self.assertEqual(world.perceive('anna', 'east'), [])

    def test_body_rules_do_not_borrow_sensor_environment_or_pose(self):
        data = self.data
        person = data['characters']['tursom']
        person['capabilities'].append('biology.Body')
        person['body'] = {'conditions': [], 'stamina': {'current': 50}, 'satiety': 50}
        data['scenes']['east']['environment'] = {'temperature': -1}
        data['rulesets'] = setting.load_rulesets(['demo.rest'])
        effects = data['rulesets'][0]['rules'][0]['effects']
        effects.extend([{'op': 'adjust', 'field': 'body.satiety', 'when': True, 'value': -1},
                        {'op': 'adjust', 'field': 'body.satiety', 'value': -5,
                         'when': {'op': 'lt', 'args': [{'get': 'room.temperature'}, 0]}}])
        result = WorldGraph(data).commit(turn())
        self.assertEqual(result.rule_effects, [{'actor': 'tursom', 'field': 'body.satiety', 'before': 50, 'after': 49}])
        self.assertNotIn('body', result.snapshot['characters']['east'])

    def test_collection_without_hands_or_inventory(self):
        data = self.data
        east = data['characters']['east']
        east['capabilities'].append('inventory.Carrier')
        east['inventory'] = ['east']
        data['items']['east']['location'] = None
        for key in ('east', 'west'):
            data['items'][key]['lifecycle'] = {'policy': 'temporary', 'turns': 1}
        result = WorldGraph(data).commit(turn())
        self.assertEqual(result.gc_report['protected'], {'item:east': 'reference'})
        self.assertNotIn('west', result.snapshot['items'])
        self.assertNotIn('hands', result.snapshot['characters']['east'])

    def test_no_room_inventory_and_landmarks(self):
        data = self.data
        data['characters']['tursom'] = state.character(data['characters']['tursom']['profile'],
                                                       capabilities=['inventory.Carrier'])
        data['characters']['tursom']['inventory'] = ['bag']
        data['items'].update(bag={'name': 'bag'}, mark={'name': 'mark', 'location': {'target': 'bag', 'relation': 'on'}},
                             note={'name': 'note', 'location': {'target': 'mark', 'relation': 'near'}})
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, state.normalize(data))
        reader = tree.reader(db, 0)
        self.assertFalse(list(reader.items('@item/None/')))
        preview = blocks.View(reader.preview(turn()), db._call('read', node=0, section='private'))
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            local = reader.window(context=True)
            self.assertFalse(local['scenes'])
            self.assertEqual(set(local['items']), {'bag', 'mark', 'note'})
            self.assertEqual(set(preview.window()['items']), set(local['items']))
        data['items']['mark']['lifecycle'] = {'policy': 'temporary', 'turns': 1}
        result = WorldGraph(data).commit(turn())
        self.assertEqual(result.gc_report['protected'], {'item:mark': 'reference'})
        self.assertIsNone(scenes.item_rooms(result.snapshot)['note'])
