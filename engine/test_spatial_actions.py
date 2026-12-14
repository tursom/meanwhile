"""Native action settlement, including the boundary with legacy turn edits."""

from copy import deepcopy
import sqlite3
import unittest
from unittest.mock import patch

import scenes
import setting
import spatial_actions
from state import advance, initial, normalize
import timeline


def action(kind, who='anna', item=None, recipient=None, **params):
    roles = {'actor': 'character:' + who}
    if item:
        roles['item'] = 'item:' + item
    if recipient:
        roles['recipient'] = 'character:' + recipient
    return {'id': 'act', 'type': kind, 'roles': roles, 'params': params}


def play(state, *actions, **edits):
    return advance(state, {'input': '测试', 'narration': '测试', 'minutes': 1,
                           'actions': [dict(a, id=f'a{i}') for i, a in enumerate(actions)], **edits})


DOLL = 'polar_bear_doll'
GIVE = action('inventory.Give', item=DOLL, recipient='tursom')
MOVE = action('spatial.Move', 'tursom', route=['living_room', 'kitchen'])


class SpatialActionsTest(unittest.TestCase):
    def setUp(self):
        self.home = initial('春节')

    def rejected(self, state, *requests):
        before = deepcopy(state)
        for request in requests:
            with self.subTest(request=request), self.assertRaises(ValueError):
                spatial_actions.execute(state, request)
            self.assertEqual(state, before)

    def test_move_matches_routes_and_clears_gaze(self):
        start = play(self.home, changes={'characters': {'anna': {'gaze': 'tursom'}}})
        actual = play(start, MOVE)
        legacy = play(start, routes={'tursom': ['living_room', 'kitchen']})
        for key in ('characters', 'items', 'world', 'scenes', 'passages', 'graph'):
            self.assertEqual(actual[key], legacy[key])
        self.assertIsNone(actual['characters']['anna']['gaze'])
        self.assertEqual(actual['scenes']['living_room']['last_updated'], 2)
        self.assertEqual(actual['world']['location'], '厨房')
        self.assertEqual(normalize(actual), actual)
        self.rejected(start, *(action('spatial.Move', route=r) for r in
                               ([], 'living_room', ['living_room', 'missing'], ['kitchen'], [{}])))

    def test_door_and_movement_order(self):
        def door(value, key='bedroom_door'):
            return action('spatial.SetDoor', passage=key, door=value)

        locked = play(self.home, door('locked'))
        self.rejected(locked, MOVE, door('open'), door('broken'), door('closed', 'front'))
        with self.assertRaises(ValueError):
            play(locked, door('closed'), door('open'), MOVE)
        closed = play(locked, door('closed'))
        with self.assertRaises(ValueError):
            play(closed, MOVE, door('open'))
        opened = play(closed, door('open'), MOVE)
        self.assertEqual(scenes.where(opened, 'tursom'), 'kitchen')
        self.assertEqual(opened['turn']['outcomes'][0]['effects'], [
            {'owner': 'passage:bedroom_door', 'field': 'door', 'before': 'closed', 'after': 'open'}])

    def test_post_action_baseline_and_frozen_effects(self):
        held = action('inventory.Hold', item=DOLL, hand='left')
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                if mixed:
                    after = play(self.home, held, GIVE, routes={'tursom': ['living_room', 'kitchen']})
                else:
                    after = play(self.home, held, GIVE, MOVE)
                self.assertEqual(scenes.owners(after), {DOLL: 'tursom'})
                self.assertEqual(scenes.item_rooms(after)[DOLL], 'kitchen')
                self.assertIsNone(after['characters']['anna']['hands']['left'])
                hand = after['turn']['outcomes'][0]['effects'][0]
                self.assertEqual(hand['after']['left'], DOLL)
                self.assertIsNone(hand['before']['left'])
                self.assertEqual(after['items'], self.home['items'])
        away = play(self.home, MOVE)
        self.rejected(away, GIVE)
        before = deepcopy(away)
        with self.assertRaises(ValueError):
            play(away, held, GIVE)
        self.assertEqual(away, before)

    def test_timeline_preview_commit_and_rollback(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, self.home)
        draft = {'input': '测试', 'narration': '测试', 'minutes': 1,
                 'actions': [dict(GIVE, id='give'), dict(MOVE, id='walk')]}
        before = db.total_changes
        preview = timeline.reader(db, 0).preview(draft)
        self.assertEqual(db.total_changes, before)
        with self.assertRaises(ValueError):
            timeline.play(db, {**draft, 'actions': list(reversed(draft['actions']))})
        self.assertEqual(timeline.active(db)[1], 0)
        self.assertEqual(timeline.load(db, 0), self.home)
        result = timeline.load(db, timeline.play(db, draft))
        self.assertEqual(result['turn']['outcomes'], preview['turn']['outcomes'])
        self.assertEqual(scenes.item_rooms(result)[DOLL], 'kitchen')

    def test_nested_pickup_and_drop(self):
        start = play(self.home, changes={'items': {
            'bag': {'name': '包'}, 'note': {'name': '纸条', 'location': {'target': 'bag', 'relation': 'inside'}}}})
        pickup = action('inventory.PickUp', 'tursom', 'bag')
        packed = play(start, pickup)
        self.rejected(packed, pickup, action('inventory.PickUp', item='bag'),
                      action('inventory.PickUp', item='note'),
                      *(action('inventory.Drop', 'tursom', 'bag', location=loc) for loc in (
                          {'target': 'note', 'relation': 'inside'}, {'scene': 'kitchen', 'relation': 'at'},
                          {'scene': 'bedroom', 'relation': 'on', 'anchor': 'stove'},
                          {'scene': 'bedroom', 'relation': 'invalid'}, {'target': 'missing', 'relation': 'on'})))
        hold = action('inventory.Hold', 'tursom', 'bag', hand='right')
        loc = {'scene': 'kitchen', 'relation': 'on', 'anchor': 'counter'}
        dropped = play(packed, hold, MOVE, action('inventory.Drop', 'tursom', 'bag', location=loc))
        self.assertEqual(scenes.item_rooms(dropped)['note'], 'kitchen')
        self.assertEqual(dropped['items']['bag']['location'], {**loc, 'target': None})
        self.assertIsNone(dropped['characters']['tursom']['hands']['right'])
        self.rejected(dropped, action('inventory.PickUp', item='bag'))
        loose = play(dropped, pickup, action('inventory.Drop', 'tursom', 'bag'))
        self.assertEqual(loose['items']['bag']['location']['relation'], 'at')
        self.assertIsNone(loose['items']['bag']['location']['anchor'])

    def test_hands_and_outfit_are_not_ownership(self):
        state = self.home
        hold = action('inventory.Hold', item=DOLL, hand='left')
        effects = spatial_actions.execute(state, hold)
        self.rejected(state, hold, action('inventory.Hold', item=DOLL, hand='right'),
                      action('inventory.Release', item=DOLL, hand='right'),
                      action('equipment.Wear', 'tursom', DOLL, slot='coat'))
        spatial_actions.execute(state, action('inventory.Release', item=DOLL, hand='left'))
        self.assertEqual(effects[0]['after']['left'], DOLL)
        worn = play(state, action('equipment.Wear', item=DOLL, slot='accessory'),
                    action('equipment.Wear', slot='coat', text='大衣'))
        outfit = worn['characters']['anna']['outfit']
        self.assertEqual(outfit['accessory'], state['items'][DOLL]['name'])
        self.assertEqual(outfit['coat'], '大衣')
        stripped = play(worn, action('equipment.TakeOff', slot='coat'))
        self.assertNotIn('coat', stripped['characters']['anna']['outfit'])
        self.assertEqual(scenes.owners(stripped), {DOLL: 'anna'})
        self.assertEqual(stripped['items'], state['items'])

    def test_identity_input_and_legacy_guards(self):
        self.rejected(self.home, {**GIVE, 'type': 'inventory.Swap'},
                      {**GIVE, 'params': {'name': '替代品'}},
                      {**GIVE, 'roles': {**GIVE['roles'], 'actor': 'anna'}},
                      {**GIVE, 'roles': {**GIVE['roles'], 'item': 'character:anna'}},
                      action('inventory.Give', item=DOLL, recipient='anna'))
        for changes in ({'items': {DOLL: {'name': '替代品'}}},
                        {'characters': {'tursom': {'inventory': [DOLL]}}},
                        {'characters': {'anna': {'inventory': [DOLL, DOLL]}}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                play(self.home, changes=changes)
        with self.assertRaises(ValueError):
            play(self.home, GIVE, changes={'characters': {'anna': {'inventory': []}}})
        with self.assertRaises(ValueError):
            play(self.home, action('inventory.PickUp', item='new'), changes={'items': {'new': {'name': '书'}}})

    def test_legacy_edits_cannot_undo_action_preconditions(self):
        with self.assertRaises(ValueError):
            play(self.home, MOVE, changes={'passages': {'bedroom_door': {'door': 'closed'}}})
        with self.assertRaises(ValueError):
            play(self.home, action('inventory.Drop', item=DOLL),
                 changes={'characters': {'tursom': {'inventory': [DOLL]}}})
        result = play(self.home, MOVE, changes={'passages': {'front': {'door': 'open'}}})
        self.assertEqual(result['passages']['front']['door'], 'open')

    def test_unlocated_network_cannot_borrow_position(self):
        state = self.home
        person = state['characters']['tursom']
        del person['spatial']
        person['observation_sources'] = ['anna']
        scenes.sync_location(state)
        self.rejected(state, MOVE, GIVE, action('spatial.SetDoor', 'tursom', passage='bedroom_door', door='closed'))
        for field, request in [('outfit', action('equipment.Wear', slot='coat', text='大衣')),
                               ('hands', action('inventory.Hold', item=DOLL, hand='left'))]:
            del state['characters']['anna'][field]
            self.rejected(state, request)

    def test_no_spatial_module(self):
        config = setting.Story.model_validate({
            'name': '网络', 'world': 'empty', 'cast': {'hub': 'civic'}, 'initial_control': 'hub',
            'default_start': 'start', 'starts': {'start': {}}, 'stdlib': [],
        })
        with patch.object(setting, 'story', return_value=config), \
                patch.object(setting, 'world', return_value=setting.World(name='网络')):
            state = initial(story_id='mesh')
            result = advance(state, {'input': '观察', 'narration': '等待。', 'minutes': 1})
            self.assertIsNone(result['world']['location'])
            self.assertEqual(result['scenes'], {})
            self.rejected(result, action('spatial.Move', 'hub', route=['bedroom']),
                          action('equipment.Wear', 'hub', slot='coat', text='外套'))
