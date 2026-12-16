"""Footwear settlement through the native dispatcher and its turn boundary."""

from copy import deepcopy
import unittest

import clothing
import rewriting
import scenes
import spatial_actions
from state import initial, normalize
from test_spatial_actions import action, play


def change(left=None, right=None, **params):
    request = action('clothing.ChangeFootwear', **params)
    for side, key in [('left', left), ('right', right)]:
        if key is not None:
            request['roles'][side] = 'item:' + key
    return request


def shoe(side, fastening='none', **spec):
    return clothing.Garment(label='鞋', slot='shoes', side=side, fastening=fastening,
                            **spec).model_dump(exclude_none=True)


class ChangeFootwearTest(unittest.TestCase):
    def setUp(self):
        self.state = initial('春节')
        self.actor = self.state['characters']['anna']
        self.actor['outfit'] = {}
        self.actor['attire'] = {'description': '', 'worn': {}}
        self.items = self.state['items']
        for side in ('left', 'right'):
            self.add(side, shoe(side))

    def add(self, key, garment, holder=None):
        loc = dict(scene='bedroom', relation='at', anchor=None, target=None)
        if holder:
            self.state['characters'][holder]['inventory'].append(key)
            loc = None
        self.items[key] = dict(name=garment['label'], garment=garment, location=loc,
                               temperature=None, lifecycle=None, extensions={})
        self.state['generations']['item:' + key] = 1

    def wear(self, side, fastening='closed', *, inline=False):
        piece = shoe(side, fastening, material='皮革')
        key = 'old_' + side
        if not inline:
            self.add(key, piece, 'anna')
        row = {'garment': piece} if inline else {'item': key}
        self.actor['attire']['worn'][side + '_shoe'] = dict(row, rolled=[])

    def reject(self, request):
        before = deepcopy(self.state)
        trace = rewriting._ActionTrace()
        with self.assertRaises(ValueError):
            spatial_actions.execute(self.state, request, trace=trace)
        self.assertEqual(self.state, before)
        self.assertEqual(trace.claims, set())
        self.assertEqual(trace.result, {})

    def test_pair_at_feet_frozen_effects_and_trace(self):
        for side in ('left', 'right'):
            self.wear(side)
        self.actor['attire']['description'] = '白衬衫'
        self.state['resources']['modeling'] = dict(preset='daily', domains={}, overrides={
            'character:anna': {'footwear': 'minimal'}, 'item:right': {'footwear': 'detailed'}})
        self.items['left']['garment']['fastening'] = 'closed'
        self.items['right']['garment']['min_mm'] = 250
        trace = rewriting._ActionTrace()
        request = change('left', 'right', previous='at_feet')
        effects = spatial_actions.execute(self.state, request, trace=trace)
        sides = trace.result['footwear']['sides']
        self.assertEqual(sides['left'], dict(level='minimal', steps=[
            'open_previous', 'take_off', 'drop', 'pick_up', 'open_target', 'wear']))
        self.assertEqual(sides['right']['length'], 'unknown')
        self.assertEqual(self.actor['attire']['description'], '白衬衫')
        self.assertEqual(self.actor['outfit'], {})
        for side in ('left', 'right'):
            self.assertEqual(self.actor['attire']['worn'][side + '_shoe']['item'], side)
            self.assertEqual(scenes.owners(self.state)[side], 'anna')
            self.assertIsNone(self.items[side]['location'])
            old = self.items['old_' + side]
            self.assertEqual(old['garment']['fastening'], 'open')
            self.assertEqual(old['location'], dict(scene='bedroom', relation='at', anchor=None, target=None))
        rows = {(e['owner'], e['field']): e for e in effects}
        self.assertEqual(len(rows), len(effects))
        self.assertEqual(rows.keys(), trace.claims)
        self.assertIn(('character:anna', 'inventory'), rows)
        self.assertIn(('item:left', 'garment'), rows)
        self.assertIn(('item:old_right', 'location'), rows)
        self.assertEqual(spatial_actions.execute(self.state, request), [])
        self.actor['attire']['worn'].clear()
        self.assertEqual(rows['character:anna', 'attire']['after']['worn']['left_shoe']['item'], 'left')

    def test_one_side_keeps_old_and_releases_target_without_touching_other_side(self):
        self.wear('left')
        self.wear('right', 'locked')
        self.add('held', shoe('either'), 'anna')
        self.actor['hands']['right'] = 'held'
        before = deepcopy(self.items['old_right'])
        spatial_actions.execute(self.state, change('held', 'old_right'))
        self.assertIsNone(self.actor['hands']['right'])
        self.assertIn('old_left', self.actor['inventory'])
        self.assertEqual(self.items['old_left']['garment']['fastening'], 'open')
        self.assertEqual(self.items['old_right'], before)
        self.assertEqual(self.actor['attire']['worn']['left_shoe']['item'], 'held')
        self.reject(change(right='held'))

    def test_hard_limits_at_every_level_and_inclusive_boundary(self):
        self.actor['attire']['foot_mm'] = {'left': 240, 'right': 250}
        self.items['right']['garment'].update(min_mm=245, max_mm=255)
        for grade in ('minimal', 'standard', 'detailed'):
            self.state['resources']['modeling'] = dict(preset='daily', domains={'footwear': grade}, overrides={})
            for length in (244, 256):
                self.actor['attire']['foot_mm']['right'] = length
                self.reject(change('left', 'right'))
        self.actor['attire']['foot_mm']['right'] = 245
        spatial_actions.execute(self.state, change(right='right'))
        self.assertNotIn('left_shoe', self.actor['attire']['worn'])

    def test_right_failure_rolls_back_promotion_drop_lifecycle_and_fastening(self):
        self.wear('left', inline=True)
        self.wear('right', 'locked')
        self.items['left']['garment']['fastening'] = 'closed'
        self.items['left']['lifecycle'] = {'detail': {'scene': 'bedroom', 'key': 'slipper', 'text': '鞋'}}
        self.state['tracking']['stamps']['item:left'] = {'turn': 1}
        request = change('left', 'right', previous='at_feet', previous_ids={'left': 'boot'})
        self.reject(request)
        self.items['old_right']['garment']['fastening'] = 'open'
        self.items['right']['garment']['fastening'] = 'locked'
        self.reject(request)
        self.items['right']['garment']['fastening'] = 'none'
        spatial_actions.execute(self.state, request)
        self.assertIsNone(self.items['left']['lifecycle'])
        self.assertNotIn('item:left', self.state['tracking']['stamps'])
        self.assertEqual(scenes.item_rooms(self.state)['boot'], 'bedroom')
        self.assertNotIn('boot', self.actor['inventory'])

    def test_promoted_item_generation_and_follow_up_action_in_same_queue(self):
        self.wear('left', inline=True)
        self.state['generations']['item:boot'] = 2
        request = change('left', previous_ids={'left': 'boot'})
        drop = dict(action('inventory.Drop', item='boot'), expected_generations={'item': 3})
        result = play(self.state, request, drop)
        first, second = result['turn']['outcomes']
        self.assertEqual(second['generations']['item'], 3)
        self.assertEqual(result['generations']['item:boot'], 3)
        creation = next(e for e in first['effects'] if e['owner'] == 'item:boot')
        self.assertEqual(creation['field'], '*')
        self.assertIsNone(creation['after']['location'])
        self.assertEqual(creation['after']['name'], '鞋')
        self.assertEqual(creation['after']['garment'], shoe('left', 'open', material='皮革'))
        self.assertEqual(result['items']['boot']['location']['scene'], 'bedroom')
        self.assertEqual(normalize(result), result)

    def test_refine_then_promote_both_and_drop_in_one_turn(self):
        self.actor['attire']['description'] = '白衬衫、短靴'
        refine = action('clothing.Refine', key='shoes', slot='shoes', source='短靴')
        request = change('left', 'right', previous='at_feet', previous_ids={'left': 'a', 'right': 'b'})
        result = play(self.state, refine, request)
        self.assertEqual(result['characters']['anna']['attire']['description'], '白衬衫')
        self.assertEqual(len(result['turn']['outcomes']), 2)
        for key, side in [('a', 'left'), ('b', 'right')]:
            self.assertEqual(result['items'][key]['name'], '短靴')
            self.assertEqual(result['items'][key]['garment']['side'], side)
            self.assertEqual(result['items'][key]['location']['scene'], 'bedroom')
            self.assertEqual(result['generations']['item:' + key], 1)

    def test_ambiguous_missing_and_duplicate_bindings(self):
        self.items['left']['garment']['side'] = 'either'
        for request in (change(), change('left', 'left'), change('right'), change('absent'),
                        change('left', previous='shelf'), change('left', previous_ids={'left': 'boot'}),
                        change('left', extra=True), change('polar_bear_doll')):
            self.reject(request)
        self.actor['attire']['description'] = '靴子'
        self.reject(change('left'))
        self.actor['attire']['description'] = ''
        self.wear('left', inline=True)
        self.wear('right', inline=True)
        for ids in ({}, {'left': 'left'}, {'left': 'item:boot'}, {'right': 'boot'}, None):
            self.reject(change('left', previous_ids=ids))
        self.reject(change('left', 'right', previous_ids={'left': 'boot', 'right': 'boot'}))
        del self.actor['attire']
        self.actor['outfit']['shoes'] = '靴子'
        self.reject(change('left'))
        self.actor['outfit'].clear()
        spatial_actions.execute(self.state, change('left'))
        self.assertEqual(self.actor['attire']['worn']['left_shoe']['item'], 'left')

    def test_real_position_ownership_and_container_access(self):
        self.wear('left')
        self.add('other', shoe('left'), 'tursom')
        self.reject(change('other'))
        self.items['left']['location']['scene'] = 'kitchen'
        self.reject(change('left'))
        self.items['left']['location'] = dict(target='other', relation='inside', anchor=None, scene=None)
        self.reject(change('left'))
        self.items['left']['location']['target'] = 'polar_bear_doll'
        self.actor['inventory'].remove('old_left')
        self.state['characters']['tursom']['inventory'].append('old_left')
        self.reject(change('left'))
        self.state['characters']['tursom']['inventory'].remove('old_left')
        self.actor['inventory'].append('old_left')
        spatial_actions.execute(self.state, change('left'))
        self.assertIsNone(self.items['left']['location'])
        del self.actor['spatial']
        self.actor['observation_sources'] = ['tursom']
        self.reject(change(right='right'))

    def test_manual_edits_cannot_recapture_dropped_shoes_or_relocate_kept_shoes(self):
        self.wear('left', 'none')
        with self.assertRaises(ValueError):
            play(self.state, change('left', previous='at_feet'),
                 changes={'characters': {'tursom': {'inventory': ['old_left']}}})
        with self.assertRaises(ValueError):
            play(self.state, change('left'), changes={'items': {'old_left': {'location': None}}})
