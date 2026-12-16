"""Native settlement against synthetic, private dictionaries only."""

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from action_contract import Action
from domains import rulebook, rules
import rewriting
from runtime import adjustments


class Trace:
    def __init__(self):
        self.rows = {}

    def record(self, phase, key, result, *, dependencies=()):
        self.rows[phase, key] = result, dependencies


def payment(key, amount, payer='a', recipient='b'):
    return Action(id=key, type='economy.Pay', roles={'actor': 'character:' + payer,
                                                   'recipient': 'character:' + recipient},
                  params={'amount': amount, 'reason': 'test'})


def queue(*actions):
    request = SimpleNamespace(actions=actions, changes={}, components={}, routes={},
                              graph=SimpleNamespace(nodes={}, edges={}, property_edits={}))
    state = {'turn': {'payments': [{'from': 'a', 'to': 'external', 'amount': 2, 'reason': 'fee'}]},
             'graph': {}, 'world': {'elapsed_minutes': 9}, 'characters': {'a': {'cash': 10}, 'b': {'cash': 0}},
             'generations': {'character:a': 1, 'character:b': 2},
             'rewrites': {'transforms': {}, 'scheduled': [], 'ledgers': {}}}
    return rewriting.Plan(state, request, set(), [], recorder=Trace())


class QueueTest(unittest.TestCase):
    def test_order_and_detached_witnesses(self):
        plan = queue(payment('one', 10), payment('two', 3, 'b', 'a'))
        with patch.object(plan, 'record', side_effect=AssertionError('host loop')):
            writes = plan.finish(set())
        self.assertEqual(writes, {('character:a', 'cash'), ('character:b', 'cash')})
        self.assertEqual(plan.state['characters'], {'a': {'cash': 1}, 'b': {'cash': 7}})
        self.assertEqual(plan.recorder.rows['dispatch', 'order'][0], [('one', 9), ('two', 9), ('@payment/0', 9)])
        receipt, deps = plan.recorder.rows['dispatch', ('action', 'two')]
        plan.outcomes[1]['effects'].clear()
        self.assertEqual(receipt['outcome']['effects'][0]['before'], 10)
        self.assertEqual(receipt['outcome']['generations'], {'actor': 2, 'recipient': 1})
        self.assertEqual(deps, {'reads': [], 'writes': sorted(writes)})

    def test_conflict_and_duplicate_stop_before_suffix(self):
        for plan, timed, error in [(queue(payment('pay', 1)), {('character:a', '*')}, '本轮写入冲突'),
                                   (queue(payment('pay', 1), payment('pay', 2)), set(), 'ID 重复')]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                plan.finish(timed)
            self.assertEqual([o['id'] for o in plan.outcomes], ['pay'])
            self.assertEqual(plan.state['characters']['a']['cash'], 9)

    def test_timer_identity_and_read_claims(self):
        plan = queue()
        spec = {'roles': {'one': 'core.Character', 'two': 'core.Character'}, 'effects': [],
                'require': [{'edge': {'type': 'core.Gaze', 'source': 'one', 'target': 'two'}}]}
        plan.state['rewrites'].update(transforms={'test.Look': spec}, scheduled=['test.Look'])
        look = dict(id='look', type='test.Look', roles={'one': 'character:a', 'two': 'character:b'})
        with patch('transforms.execute', return_value={'effects': [{'owner': 'character:a', 'field': 'pose'}]}):
            plan.run_action(look, 4, 'wake')
        self.assertEqual(plan.scheduled, {('character:a', 'pose')})
        self.assertEqual(plan.reads, {('character:a', 'spatial'), ('character:b', 'spatial'), ('character:a', 'gaze')})
        plan.finish(set())
        self.assertEqual(plan.recorder.rows['dispatch', 'order'][0], [('@timer/wake', 4), ('@payment/0', 9)])
        self.assertEqual(plan.recorder.rows['dispatch', ('action', '@timer/wake')][0]['action']['id'], 'look')


def world(*values):
    effects = [dict(op='adjust', field='x', when=True, value=value) for value in values]
    rule = dict(id='tick', on='time_elapsed', select={'kind': 'node', 'type': 'local.Counter'}, effects=effects)
    pack = dict(ir=rulebook.IR, id='local', version='1.0.0', requires={}, rules=[rule])
    nodes = {k: {'type': 'local.Counter', 'properties': {'x': n}} for k, n in [('z', 5), ('a', 1)]}
    return {'rulesets': [pack], 'definitions': {}, 'graph': {'nodes': nodes, 'node_types': {
        'local.Counter': {'fields': {'x': {'type': 'core.Integer'}}}}}}


class RuleTest(unittest.TestCase):
    def test_sum_after_cancellation_on_frozen_frame(self):
        data = world(rulebook.LIMIT, 7, -rulebook.LIMIT, {'get': 'properties.x'})
        trace = Trace()
        with patch.object(adjustments, 'contributions', side_effect=AssertionError('host reducer')):
            effects = rules.settle(data, 1, {}, recorder=trace)
        self.assertEqual(effects, [{'actor': 'node:a', 'field': 'x', 'before': 1, 'after': 9},
                                   {'actor': 'node:z', 'field': 'x', 'before': 5, 'after': 17}])
        self.assertEqual(trace.rows['rules', ('node', 'node:z', '')],
                         ([('p0', 12)], {'properties': [('x', 5)], 'inputs': [], 'writes': ['x']}))

    def test_late_overflow_discards_entire_batch(self):
        data = world({'op': 'mul', 'args': [{'get': 'properties.x'}, rulebook.LIMIT // 2]})
        before = deepcopy(data)
        with self.assertRaisesRegex(ValueError, '规则整数溢出'):
            rules.settle(data, 1, {})
        self.assertEqual(data, before)

    def test_unused_huge_input_is_gated(self):
        data = world({'get': 'event.minutes'})
        effect = data['rulesets'][0]['rules'][0]['effects'][0]
        effect['when'] = False
        self.assertEqual(rules.settle(data, 1 << 150, {}), [])
        effect['when'] = True
        with self.assertRaisesRegex(ValueError, '规则整数溢出'):
            rules.settle(data, 1 << 150, {})
