"""Standard physiology reservoirs: elapsed-time cycles, overflow and bladder contents."""

import unittest

import state
import stdlib


def turn(minutes=0, **extra):
    return {'input': '观察', 'narration': '时间流逝。', 'minutes': minutes, **extra}


class PhysiologyTest(unittest.TestCase):
    def setUp(self):
        self.data = state.initial()
        self.owner = 'character:tursom'
        self.data = state.advance(self.data, turn(0, components={self.owner: {
            'physiology.Reservoir': {
                'content': 'semen', 'volume': {'current': 0, 'capacity': 30},
                'fill_amount': 1, 'fill_minutes': 180, 'progress_minutes': 0, 'overflowing': False,
            },
            'physiology.Bladder': {
                'volume': {'current': 0, 'capacity': 300}, 'urine_amount': 1, 'cycle_minutes': 2,
                'progress_minutes': 0, 'other_volume': 0, 'other_content': '无', 'overflowing': False,
            },
        }}))

    def components(self, data):
        return data['components'][self.owner]

    def test_includes_time_behavior_and_actions(self):
        self.assertIn('physiology', stdlib.DEFAULT)
        self.assertIn('physiology', stdlib.MODULES)
        self.assertIn('physiology.Reservoir', self.data['definitions']['components'])
        library = stdlib.actions(stdlib.pinned(self.data['definitions']))
        for name in ('physiology.FillReservoir', 'physiology.DrainReservoir',
                     'physiology.FillBladder', 'physiology.DrainBladder'):
            self.assertIn(name, library)

    def test_remainder_carries_and_capacity_clamps_with_overflow(self):
        data = state.advance(self.data, turn(179))
        self.assertEqual(self.components(data)['physiology.Reservoir']['volume']['current'], 0)
        self.assertEqual(self.components(data)['physiology.Reservoir']['progress_minutes'], 179)
        self.assertEqual(self.components(data)['physiology.Bladder']['volume']['current'], 89)
        self.assertEqual(self.components(data)['physiology.Bladder']['progress_minutes'], 1)
        data = state.advance(data, turn(1))
        self.assertEqual(self.components(data)['physiology.Reservoir']['volume']['current'], 1)
        self.assertEqual(self.components(data)['physiology.Reservoir']['progress_minutes'], 0)
        self.assertEqual(self.components(data)['physiology.Bladder']['volume']['current'], 90)
        self.assertEqual(self.components(data)['physiology.Bladder']['progress_minutes'], 0)
        self.assertFalse(self.components(data)['physiology.Reservoir']['overflowing'])
        filled = state.advance(data, turn(10000))
        self.assertEqual(self.components(filled)['physiology.Reservoir']['volume']['current'], 30)
        self.assertTrue(self.components(filled)['physiology.Reservoir']['overflowing'])
        self.assertEqual(self.components(filled)['physiology.Bladder']['volume']['current'], 300)
        self.assertTrue(self.components(filled)['physiology.Bladder']['overflowing'])
        drained = state.advance(filled, turn(0, components={self.owner: {
            'physiology.Reservoir': {'volume': {'current': 0, 'capacity': 30}},
            'physiology.Bladder': {'volume': {'current': 200, 'capacity': 300}},
        }}))
        self.assertFalse(self.components(drained)['physiology.Reservoir']['overflowing'])
        self.assertFalse(self.components(drained)['physiology.Bladder']['overflowing'])

    def test_fill_and_drain_bladder_track_other_contents(self):
        data = state.advance(self.data, turn(60))
        action = {'id': 'tea', 'type': 'physiology.FillBladder', 'roles': {'owner': self.owner},
                  'params': {'amount': 200, 'content': '奶茶'}}
        data = state.advance(data, turn(0, actions=[action]))
        bladder = self.components(data)['physiology.Bladder']
        self.assertEqual(bladder['volume']['current'], 230)
        self.assertEqual(bladder['other_volume'], 200)
        self.assertEqual(bladder['other_content'], '奶茶')
        self.assertFalse(bladder['overflowing'])
        data = state.advance(data, turn(10))
        self.assertEqual(self.components(data)['physiology.Bladder']['volume']['current'], 235)
        self.assertEqual(self.components(data)['physiology.Bladder']['other_volume'], 200)
        action = {'id': 'drain', 'type': 'physiology.DrainBladder', 'roles': {'owner': self.owner},
                  'params': {'amount': 100}}
        data = state.advance(data, turn(0, actions=[action]))
        bladder = self.components(data)['physiology.Bladder']
        self.assertEqual(bladder['volume']['current'], 135)
        self.assertEqual(bladder['other_volume'], 135)
        self.assertEqual(bladder['other_content'], '奶茶')
        action = {'id': 'empty', 'type': 'physiology.DrainBladder', 'roles': {'owner': self.owner},
                  'params': {'amount': 200}}
        data = state.advance(data, turn(0, actions=[action]))
        bladder = self.components(data)['physiology.Bladder']
        self.assertEqual(bladder['volume']['current'], 0)
        self.assertEqual(bladder['other_volume'], 0)
        self.assertEqual(bladder['other_content'], '无')

    def test_actions_report_bad_bounds_without_partial_changes(self):
        for action in (
            {'id': 'bad', 'type': 'physiology.FillBladder', 'roles': {'owner': self.owner},
             'params': {'amount': 0, 'content': '奶茶'}},
            {'id': 'bad', 'type': 'physiology.FillBladder', 'roles': {'owner': self.owner},
             'params': {'amount': 10, 'content': '   '}},
            {'id': 'bad', 'type': 'physiology.DrainBladder', 'roles': {'owner': self.owner},
             'params': {'amount': 1}},
            {'id': 'bad', 'type': 'physiology.DrainReservoir', 'roles': {'owner': self.owner},
             'params': {'amount': 1}},
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                state.advance(self.data, turn(0, actions=[action]))
        self.assertEqual(self.components(state.advance(self.data, turn(0)))['physiology.Bladder'],
                         self.components(self.data)['physiology.Bladder'])
