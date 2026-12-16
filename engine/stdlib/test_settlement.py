"""Boundary cases for standard time handlers and component edit plans."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import stdlib
from stdlib import behavior
from stdlib.declarations import StandardModule


class StandardSettlementTest(unittest.TestCase):
    def test_large_cycles_and_disabled_fill(self):
        cycle = 2**80
        reservoir = {'volume': {'current': 1, 'capacity': cycle * 3}, 'fill_amount': cycle,
                     'fill_minutes': cycle, 'progress_minutes': 1, 'overflowing': False}
        bladder = {'volume': {'current': 5, 'capacity': 5}, 'urine_amount': 0, 'cycle_minutes': 2,
                   'progress_minutes': 1, 'overflowing': False, 'other_volume': 8}
        state = {'components': {'z': {'physiology.Bladder': bladder}, 'a': {'physiology.Reservoir': reservoir}}}
        original = deepcopy(state)
        edits = behavior.settle_physiology(state, cycle * 2 + 1)
        self.assertEqual(list(edits), ['a', 'z'])
        self.assertEqual(edits['a']['physiology.Reservoir'], {
            'progress_minutes': 2, 'volume': {'current': cycle * 2 + 1, 'capacity': cycle * 3}})
        self.assertEqual(edits['z']['physiology.Bladder'], {'other_volume': 5, 'overflowing': True})
        self.assertEqual(state, original)

    def test_time_conflicts_precede_application(self):
        first = {'z': {'x.C': {'b': 2, 'a': 1}}, 'a': {'x.C': {'c': 3}}}
        second = {'z': {'x.C': {'d': 4}}}
        modules = {'one': StandardModule(time=lambda *_: first), 'two': StandardModule(time=lambda *_: second)}
        state = {'definitions': {}}
        with (patch.object(stdlib, 'pinned', return_value=tuple(modules)),
              patch.object(stdlib, 'module', side_effect=modules.__getitem__),
              patch('type_modules.apply_components') as apply):
            effects = [{'actor': 'z', 'field': 'x.C.d'}, {'actor': 'a', 'field': 'x.C.c'}]
            with self.assertRaisesRegex(ValueError, '重复写入：a.x.C.c'):
                stdlib.settle_time(state, 1, iter(effects))
            second['z']['x.C'].update(b=5, a=6)
            with self.assertRaises(ValueError) as error:
                stdlib.settle_time(state, 1, effects)
            self.assertEqual(str(error.exception), "标准库时间结算字段重复：z x.C.['a', 'b']")
            apply.assert_not_called()
            second['z']['x.C'] = {'d': 4}
            self.assertEqual(stdlib.settle_time(state, 1), {
                ('z', 'x.C.a'), ('z', 'x.C.b'), ('z', 'x.C.d'), ('a', 'x.C.c')})
            apply.assert_called_once_with(state, {'z': {'x.C': {'b': 2, 'a': 1, 'd': 4}}, 'a': first['a']}, [])
            self.assertNotIn('d', first['z']['x.C'])

    def test_transfer_prefers_deposit_and_preserves_source_order(self):
        def rows(volume):
            return {name: {'substance': 'water', 'volume': volume}
                    for name in ('fluids.FluidBatch', 'fluids.FluidDeposit')}

        roles = {'source': 'z', 'target': 'a'}
        state = {'components': {'a': rows(behavior.LIMIT), 'z': rows(5)}}
        original = deepcopy(state)
        with self.assertRaisesRegex(ValueError, '转移后数量溢出'):
            behavior.transfer_deposit(state, roles, {'amount': 1})
        self.assertEqual(state, original)
        state['components']['a']['fluids.FluidDeposit']['volume'] = 0
        edits = behavior.transfer_deposit(state, roles, {'amount': 5})
        self.assertEqual(list(edits), ['z', 'a'])
        self.assertEqual(edits, {'z': {'fluids.FluidDeposit': {'volume': 0}},
                                 'a': {'fluids.FluidDeposit': {'volume': 5}}})
