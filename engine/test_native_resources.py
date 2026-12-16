"""Resource settlement through the native bridge, without a story or storage."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from domains import rulebook
from resource_runtime import settle


PATH = 'components.demo.Meter.amount'
ADDRESS = ('character:a', 'demo.Meter.amount')
CALL = dict(actor='a', action='demo.Use')


def fixture(effects, **rules):
    entries = {
        'demo.System': dict(type='core.System', data=dict(fields={'x': PATH, 'alias': PATH})),
        'demo.Use': dict(type='core.Action', data=dict(system='demo.System', effects=effects)),
    }
    for key, rule in rules.items():
        entries['demo.' + key] = dict(type='core.Rule', data=dict(system='demo.System', **rule))
    catalog = dict(packages={'demo': dict(requires=[])}, resources=entries)
    return dict(resources=dict(bindings={'a': ['demo.System']}, seed=0, serial=7,
                               events=[dict(actor='a', event='demo.Previous', minute=0)], catalog=catalog),
                definitions=dict(components={'demo.Meter': dict(properties={'amount': 'demo.Amount'})},
                                 properties={'demo.Amount': dict(type='std.Resource')}),
                world=dict(elapsed_minutes=0), turn=dict(minutes=0), characters={'a': {}},
                components={'character:a': {'demo.Meter': {'amount': dict(current=5, capacity=9)}}})


class NativeResources(unittest.TestCase):
    def test_aliases_use_live_values_but_crossings_use_queued_transition(self):
        state = fixture([dict(field='x', op='add', value='alias'), dict(field='alias', op='set', value=2)],
                        Up=dict(event='core.Changed', when=[dict(field='alias', op='crosses_above', value=5)],
                                effects=[dict(emit='demo.Up')]),
                        Down=dict(event='core.Changed', when=[dict(field='x', op='crosses_below', value=5)],
                                  effects=[dict(emit='demo.Down')]),
                        Cascade=dict(event='demo.Up', effects=[dict(emit='demo.Later')]))
        effects = []
        settle(state, [CALL], effects)
        self.assertEqual([(e['before'], e['after']) for e in effects], [(5, 9), (9, 2)])
        self.assertEqual(state['components']['character:a']['demo.Meter']['amount'], dict(current=2, capacity=9))
        self.assertEqual([e['event'] for e in state['resources']['events']], ['demo.Up', 'demo.Down', 'demo.Later'])

    def test_late_failure_does_not_publish_writes_rolls_or_events(self):
        state = fixture([dict(field='x', op='add', value=1),
                         dict(sides=6, target='x', success='demo.Yes', failure='demo.No')])
        original = deepcopy(state)
        effects = [dict(actor='b', field='other', before=3, after=4)]
        with self.assertRaisesRegex(ValueError, '未装配动作'):
            settle(state, [CALL, dict(actor='a', action='demo.Missing')], effects)
        self.assertEqual(state, original)
        self.assertEqual(len(effects), 1)

    def test_idle_clock_skips_timed_slot_but_not_action(self):
        write = dict(field='x', op='add', value=1)
        state = fixture([write], Clock=dict(every=1, effects=[write]))
        state['turn']['minutes'] = state['world']['elapsed_minutes'] = 10_000_000
        effects = []
        settle(state, [CALL], effects, timed={ADDRESS})
        self.assertEqual(effects, [dict(actor=ADDRESS[0], field=ADDRESS[1], before=5, after=6)])

    def test_effect_limit_counts_prior_writes_and_rolls_back(self):
        state = fixture([dict(field='x', op='add', value=1)] * 2)
        effects = [dict(actor='b', field='other')] * (rulebook.MAX_GRAPH_CHANGES - 1)
        original = deepcopy(state)
        with self.assertRaisesRegex(ValueError, '资源变更数量超限'):
            settle(state, [CALL], effects)
        self.assertEqual(state, original)
        self.assertEqual(len(effects), rulebook.MAX_GRAPH_CHANGES - 1)

    def test_set_does_not_clamp_and_bool_is_not_an_integer(self):
        state = fixture([dict(field='x', op='set', value=10)])
        with self.assertRaisesRegex(ValueError, 'Resource 超出范围'):
            settle(state, [CALL], [])
        state['components']['character:a']['demo.Meter']['amount']['current'] = True
        with self.assertRaisesRegex(ValueError, 'Resource 要求整数'):
            settle(state, [], [])

    def test_null_resource_is_not_a_scalar(self):
        for op in ('add', 'set'):
            state = fixture([dict(field='x', op=op, value=1)])
            state['components']['character:a']['demo.Meter']['amount'] = None
            with self.subTest(op=op), self.assertRaisesRegex(ValueError, '资源须有 current、capacity'):
                settle(state, [CALL], [])

    def test_scheduler_and_rule_charge_separate_work(self):
        emit = dict(emit='demo.Tick')
        state = fixture([emit], Clock=dict(every=1, effects=[emit]))
        state['turn']['minutes'] = state['world']['elapsed_minutes'] = 1
        for work, message in [(1, '资源调度超限'), (3, '资源规则计算量超限')]:
            with patch.object(rulebook, 'MAX_GRAPH_WORK', work), self.assertRaisesRegex(ValueError, message):
                settle(state, [], [])
        with patch.object(rulebook, 'MAX_GRAPH_WORK', 4):
            settle(state, [], [])
        self.assertEqual(state['resources']['events'], [dict(event='demo.Tick', actor='a', minute=1)])
