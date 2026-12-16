"""Building receipts and in-place writes before queue generation binding."""

from copy import deepcopy
import unittest

import building_actions as building
from test_building_actions import DRAIN, PROMOTE, action, fixture, process
from transform_units import MAX


class NativeBuilding(unittest.TestCase):
    def setUp(self):
        self.state = fixture()
        self.config = self.state['resources']['building']
        self.room = self.state['scenes']['bedroom']

    def test_exact_stock_and_blocked_reads(self):
        self.config['sources']['bedroom.machine'].update(water_ml=MAX, capacity_ml=MAX)
        self.config['recipes']['mix'].update(water_ml=MAX, portions=2)
        created = building.execute(self.state, PROMOTE)
        self.assertEqual(created['created'], ('item', 'item:maker'))
        self.assertIs(created['effects'][-1]['components'], self.state['components']['item:maker'])
        brewed = building.execute(self.state, process())
        self.assertEqual(brewed['created'], ('product', 'item:cup'))
        self.assertIs(brewed['effects'][-1]['after'], self.state['items']['cup'])
        self.assertEqual(brewed['effects'][:2], [
            dict(owner='item:maker', field='reality.Reservoir.water_ml', before=MAX, after=0),
            dict(owner='item:powder', field='reality.Material.portions', before=2, after=0)])
        before = deepcopy(self.state)
        retry = building.execute(self.state, process('again'))
        self.assertEqual(retry, {
            'effects': [],
            'reads': {('character:tursom', 'spatial'), ('item:maker', 'location'), ('item:powder', 'location'),
                      ('item:maker', building.DEVICE), ('item:maker', building.RESERVOIR),
                      ('item:powder', building.MATERIAL)},
            'captured': dict(status='blocked', scene='bedroom', reason='insufficient_water', water_ml=0, portions=0)})
        self.assertEqual(self.state, before)
        drained = building.execute(self.state, dict(DRAIN, params={}))
        self.assertEqual(drained['captured']['discarded_ml'], 0)
        self.assertEqual(drained['effects'], [dict(owner='item:maker', field='reality.Reservoir.water_ml',
                                                   before=0, after=0)])

    def test_group_high_water_and_effects(self):
        self.state['world']['elapsed_minutes'] = 91
        self.config['group_revision'] = 20
        self.config['groups']['bedroom.spoons'] = dict(name='勺', text='木勺', count=2, revision=4)
        self.room['details']['spoons'] = '木勺（剩余2件）'
        for item, revision, after in [('one', 4, '木勺（剩余1件）'), ('two', 21, None)]:
            before = self.room['details']['spoons']
            op = action(building.MATERIALIZE, item=item, detail='spoons', revision=revision)
            receipt = building.execute(self.state, op)
            self.assertEqual(receipt['effects'][0], dict(owner='scene:bedroom', field='details.spoons',
                                                          before=before, after=after))
            self.assertEqual(receipt['captured'], dict(status='success', scene='bedroom', decision='promote_detail',
                                                       source=dict(scene='bedroom', key='spoons'), ambiguous=True,
                                                       water_ml=0, template=None))
            self.assertEqual(self.room['last_updated'], 91)
        self.assertEqual(self.config['group_revision'], 22)
        self.assertNotIn('bedroom.spoons', self.config['groups'])
        self.assertNotIn('spoons', self.room['details'])

    def test_revision_checked_before_promoted_name(self):
        self.config['groups']['bedroom.spoons'] = dict(name=' ', text='木勺', count=2, revision=4)
        self.room['details']['spoons'] = '木勺（剩余2件）'
        op = action(building.MATERIALIZE, item='one', detail='spoons', revision=3)
        before = deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, '集合修订号缺失或过期'):
            building.execute(self.state, op)
        self.assertEqual(self.state, before)
        op['params']['revision'] = 4
        with self.assertRaisesRegex(ValueError, '构建名称或类别不能为空'):
            building.execute(self.state, op)

    def test_invalid_costs_are_not_shortages(self):
        building.execute(self.state, PROMOTE)
        for cost in (True, 1.0, 0, MAX + 1):
            self.config['recipes']['mix']['portions'] = cost
            before = deepcopy(self.state)
            with self.subTest(cost=cost), self.assertRaisesRegex(ValueError, '范围内的整数'):
                building.execute(self.state, process())
            self.assertEqual(self.state, before)
