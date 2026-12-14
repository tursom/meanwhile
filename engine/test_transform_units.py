"""Pinned unit conversion and its use by immediate and scheduled transfers."""

from copy import deepcopy
from types import SimpleNamespace
import unittest

import generations
import rewriting
import timers
import transforms
from test_transforms import APPLY, DRAIN, example, stock
from transform_units import MAX


Q = 'care.DropEquivalent'


def measured_example():
    state = example()
    library = state['rewrites']
    library['quantities'][Q] = {
        'dimension': 'care.drop_equivalent', 'base_unit': 'milli_drop',
        'units': {'滴当量': 1000, 'third': {'numerator': 1000, 'denominator': 3}, 'pair': '3/2'},
    }
    plan = library['transforms']['care.ApplyDrops']
    plan['params'] = {'drops': 'core.Decimal', 'measure': 'core.Text'}
    move = plan['effects'][0]['transfer']
    del move['ticks']
    move.update(amount={'param': 'drops'}, unit={'param': 'measure'}, policy='up_to')
    state['graph']['edges']['other'] = stock('EyeStock', 'node:eye_a', 750, 'node:lot_b')
    return state


MEASURED = {**APPLY, 'params': {'drops': '2.25', 'measure': '滴当量'}}


class UnitTest(unittest.TestCase):
    def setUp(self):
        self.state = measured_example()
        self.library = self.state['rewrites']
        self.table = self.library['quantities'][Q]
        self.plan = self.library['transforms']['care.ApplyDrops']
        self.move = self.plan['effects'][0]['transfer']

    def reject(self, action=MEASURED):
        before = deepcopy(self.state)
        with self.assertRaises(ValueError):
            transforms.execute(self.state, action)
        self.assertEqual(self.state, before)

    def test_exact_conversions_and_limits(self):
        self.table['units'].update(quarter='0.25', triple=3, large=MAX, milli_drop=1)
        for value, unit, ticks, display in [('1.500', '滴当量', 1500, '1.5'), (3, 'third', 1000, '3'),
                                            (4, 'pair', 6, '4'), (8, 'quarter', 2, '8'), (1, 'large', MAX, '1'),
                                            (0, 'milli_drop', 0, '0'), (str(MAX), 'milli_drop', MAX, str(MAX))]:
            self.assertEqual(transforms.to_ticks(self.state, Q, value, unit), ticks)
            self.assertEqual(transforms.from_ticks(self.state, Q, ticks, unit), display)
        self.assertEqual(transforms.from_ticks(self.state, Q, 1, 'triple'), '1/3')
        self.assertEqual(transforms.from_ticks(self.state, Q, MAX, '滴当量'), '9223372036854775.807')
        for value, unit in [(1, 'unknown'), (1, 'third'), (1, 'quarter'), (2, 'large'), ('0.0001', '滴当量'),
                            *[(v, 'milli_drop') for v in (False, 1.0, -1, '1e2', '+1', '01', '1/2', '9' * 100, MAX + 1)]]:
            with self.subTest(value=value, unit=unit), self.assertRaises(ValueError):
                transforms.to_ticks(self.state, Q, value, unit)
        for ticks in [True, -1, MAX + 1, 1.0]:
            with self.assertRaises(ValueError):
                transforms.from_ticks(self.state, Q, ticks, '滴当量')

    def test_unit_table_is_pinned_and_strict(self):
        baseline = transforms.protected(self.state)
        self.table['units']['滴当量'] = 999
        self.assertNotEqual(baseline, transforms.protected(self.state))
        for patch in [{'dimension': 'unqualified'}, {'base_unit': ' '}, {'units': {'': 1}}, {'extra': 1},
                      {'units': {'milli_drop': 2}}, {'units': {'x': {'numerator': True, 'denominator': 2}}},
                      *[{'units': {'x': value}} for value in [0, -1, True, 1.5, MAX + 1, '1/0', '0/1', '1e2', '0.0']]]:
            self.library['quantities'][Q] = {**self.table, **patch}
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                transforms.validate(self.state)
        self.library['quantities'][Q] = self.table
        for name in ['core.Text', 'care.Missing']:
            self.library['quantities'][name] = self.table
            with self.assertRaises(ValueError):
                transforms.validate(self.state)
            del self.library['quantities'][name]

    def test_two_dimensions_and_no_implicit_casts(self):
        self.state['definitions']['types']['power.Charge'] = {'type': 'Integer', 'min': 1}
        self.library['quantities']['power.Charge'] = {
            'dimension': 'power.charge', 'base_unit': 'mC', 'units': {'C': 1000, 'pair': 2}}
        self.assertEqual(transforms.to_ticks(self.state, 'power.Charge', '0.02', 'C'), 20)
        self.assertEqual(transforms.to_ticks(self.state, 'power.Charge', 2, 'pair'), 4)
        self.assertEqual(transforms.to_ticks(self.state, Q, 2, 'pair'), 3)
        with self.assertRaises(ValueError):
            transforms.from_ticks(self.state, Q, 1, 'C')
        self.plan['params']['drops'] = 'power.Charge'
        with self.assertRaises(ValueError):
            transforms.validate(self.state)
        del self.move['amount'], self.move['unit']
        self.move['ticks'] = {'mul': [{'param': 'drops'}, 2]}
        with self.assertRaises(ValueError):
            transforms.validate(self.state)

    def test_explicit_partial_and_output_units(self):
        transforms.validate(self.state)
        result = transforms.execute(self.state, MEASURED)['effects'][0]
        self.assertEqual((result['requested_ticks'], result['ticks'], result['partial']), (2250, 1750, True))
        self.assertEqual((result['amount'], result['unit']), ('1.75', '滴当量'))
        self.assertEqual(result['after'], {'from': 98250, 'to': 1750})
        self.move.update(on_zero='record', output_unit='third')
        before = deepcopy(self.state)
        result = transforms.execute(self.state, MEASURED)['effects'][0]
        self.assertEqual((result['amount'], result['unit']), ('0', 'third'))
        self.assertEqual(before, self.state)

    def test_no_duplicate_account_for_same_dimension(self):
        self.state['definitions']['types']['care.Other'] = {'type': 'Integer'}
        self.library['quantities']['care.Other'] = {**self.table, 'base_unit': 'small'}
        edges = self.state['graph']['edge_types']
        edges['care.OtherStock'] = edge = deepcopy(edges['care.BottleStock'])
        edge['fields']['amount']['type'] = 'care.Other'
        self.library['ledgers']['care.OtherBook'] = {
            'quantity': 'care.Other', 'relations': ['care.OtherStock'], 'accounts': {'item:bottle': {}}}
        with self.assertRaisesRegex(ValueError, '同量纲'):
            transforms.validate(self.state)
        self.library['quantities']['care.Other']['dimension'] = 'care.other'
        transforms.validate(self.state)

    def test_typed_parameters_cannot_be_rescaled_or_squared(self):
        self.plan['params'] = {'drops': Q}
        self.move.update(unit='滴当量')
        with self.assertRaises(ValueError):
            transforms.validate(self.state)
        self.move.update(unit='milli_drop')
        self.assertEqual(transforms.execute(self.state, APPLY)['effects'][0]['ticks'], 2)
        del self.move['amount'], self.move['unit']
        self.move.update(ticks={'mul': [{'param': 'drops'}, {'param': 'drops'}]})
        with self.assertRaises(ValueError):
            transforms.validate(self.state)

    def test_literal_and_integer_parameter(self):
        self.move.update(policy='exact', amount='0.5', unit='滴当量', output_unit='third')
        effect, = transforms.execute(self.state, MEASURED)['effects']
        self.assertEqual((effect['ticks'], effect['amount'], effect['unit']), (500, '1.5', 'third'))
        self.plan['params'] = {'drops': 'std.Positive'}
        self.move.update(amount={'param': 'drops'}, unit='pair', output_unit='milli_drop')
        effect, = transforms.execute(self.state, APPLY)['effects']
        self.assertEqual((effect['ticks'], effect['amount']), (3, '3'))

    def test_invalid_units_never_become_zero_or_partial(self):
        self.move.update(on_zero='record')
        for drops, measure in [('0', '滴当量'), ('-1', '滴当量'), ('1', 'mL'), (1.5, '滴当量'), ('1', 'third'),
                               ('0.001', '滴当量'), (True, '滴当量'), ('1', 1), ('0.01', 'milli_drop')]:
            with self.subTest(drops=drops, measure=measure):
                self.reject({**APPLY, 'params': {'drops': drops, 'measure': measure}})
        original = self.move.copy()
        for patch in [{'ticks': 1}, {'amount': None}, {'amount': 1.0}, {'amount': True}, {'unit': 'unknown'},
                      {'unit': {'param': 'drops'}}, {'amount': {'param': 'measure'}}, {'output_unit': 'unknown'},
                      {'amount': '1.0001', 'unit': '滴当量'}, {'amount': 0}, {'amount': MAX, 'unit': '滴当量'}]:
            self.plan['effects'][0]['transfer'] = {**original, **patch}
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                transforms.validate(self.state)
        self.plan['effects'][0]['transfer'] = original
        self.library['quantities'].clear()
        self.reject()

    def test_scheduled_transfer_uses_firing_balance_and_existing_permissions(self):
        self.state.update(world={'elapsed_minutes': 0}, pending=[], turn={}, generations={})
        generations.advance(self.state, {})
        drain = self.library['transforms']['care.Drain']
        move = drain['effects'][0]['transfer']
        del move['ticks']
        move.update(amount={'param': 'amount'}, unit='滴当量', policy='up_to')
        drain['params'] = {'amount': 'core.Decimal'}
        task = timers.ActionTimer(after=3, action={**DRAIN, 'params': {'amount': '2'}})
        self.library['scheduled'].clear()
        with self.assertRaises(ValueError):
            timers.finish(None, self.state, {'loss': task})
        self.library['scheduled'] = ['care.Drain', 'care.ApplyDrops']
        with self.assertRaises(ValueError):
            timers.finish(None, self.state, {'forbidden': timers.ActionTimer(after=1, action=MEASURED)})
        timers.finish(None, self.state, {'loss': task})
        timers.validate(self.state)
        request = SimpleNamespace(timers={})
        rewriting.Plan(self.state, request, set(), []).record(MEASURED, at=0)
        self.state['world']['elapsed_minutes'] = 4
        plan = rewriting.Plan(self.state, request, set(), [])
        timers.settle(self.state, request, set(), [], run_action=plan.run_action)
        plan.guard()
        receipt, = plan.outcomes
        self.assertEqual((receipt['id'], receipt['at']), ('@timer/loss', 3))
        effect, = receipt['effects']
        self.assertEqual((effect['requested_ticks'], effect['ticks'], effect['amount']), (2000, 1750, '1.75'))
        self.assertEqual(self.state['timers'], {})
