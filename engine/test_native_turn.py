"""Private, in-memory worlds only. No timeline or service is required."""

from copy import deepcopy
import unittest
from unittest.mock import patch

from domains import lifecycle
import meanwhile_native
import rewriting
from simulation import InterruptedDraft
import state
from trial_receipts import Recorder
from worldgraph import WorldGraph


def draft(minutes=0, **edits):
    return dict(input='等待', narration='结束。', minutes=minutes, **edits)


class Trace(Recorder):
    def __init__(self):
        super().__init__('test')
        self.phases = []

    def settled(self, phase, turn):
        super().settled(phase, turn)
        self.phases.append((phase, turn.request.minutes))


class NativeTurnTest(unittest.TestCase):
    def test_interruption_replaces_all_endpoint_inputs_before_dispatch(self):
        root = state.initial(story_id='chime', seed=1)
        for kind, actor, ticks, params in [('Sleep', 'body', 0, {}), ('Walk', 'sleeper', 5, {'to': 'node:tower'}),
                                           ('Ring', 'sleeper', 1, {}), ('Wake', 'sleeper', 0, {})]:
            advance = {'clock': 'chime.Dream', 'ticks': ticks} if ticks else {'event_only': True}
            action = dict(id='a', type='chime.' + kind, roles={'actor': 'node:' + actor}, params=params)
            trace = Trace()
            root = state.advance(root, dict(input='试', narration='试', actions=[action], advance=advance), recorder=trace)
            self.assertEqual(trace.phases, [('pulse', 0), ('render', 0)])
        original = deepcopy(root)
        trace = Trace()
        request = draft(10, changes={'characters': {'unknown': {}}, 'memory': {'next': '未来'}}, touch=['item:unknown'])
        with patch.object(meanwhile_native, 'execute_turn', wraps=meanwhile_native.execute_turn) as execute:
            result = state.advance(root, request, recorder=trace)
            execute.assert_called_once()
        self.assertEqual(trace.phases, [(name, 2) for name in (
            'endpoint', 'elapsed', 'dispatch', 'apply_edits', 'resources', 'bind', 'project',
            'statuses', 'render', 'arrivals')])
        self.assertEqual(result['world']['elapsed_minutes'], 2)
        self.assertEqual(result['turn']['changes'], {})
        self.assertEqual(result['turn']['narration'], result['turn']['evolution_report']['reason'])
        effective = InterruptedDraft(draft(2, changes={'scenes': {'room': {'menu': {'茶': 5}}}}))
        planned = state.advance(root, effective)
        self.assertEqual(planned['scenes']['room']['menu'], {'茶': 5})
        self.assertTrue(planned['turn']['evolution_report']['interrupted'])
        self.assertEqual(root, original)

    def test_native_patch_keeps_typed_operations_and_clock_initialization(self):
        root = state.initial('春节', seed=1)
        root['world'].update(clock=None, weekday=None)
        root['characters']['anna']['pose_brief'] = '旧姿势'
        edits = dict(world={'weekday': '日', 'extensions': {
            'count': {'type': 'core.Integer', 'label': '计数', 'value': 2**80}}},
            scenes={'bedroom': {'details': {'lamp': '灯亮'}}},
            characters={'anna': {'pose': '坐着'}})
        with (patch.object(state, 'patch', create=True, side_effect=AssertionError('host patch')),
              patch.object(state, 'tick', create=True, side_effect=AssertionError('host clock')),
              patch.object(state, 'edit_extensions', create=True, side_effect=AssertionError('host extensions'))):
            first = state.advance(root, draft(start_clock='23:59', changes=edits))
            second = state.advance(first, draft(2, changes={
                'scenes': {'bedroom': {'details': {'lamp': None}}},
                'world': {'extensions': {'count': {'decrease': 3}}}}), count_turn=False)
        self.assertIsNone(first['characters']['anna']['pose_brief'])
        self.assertEqual(first['world']['extensions']['count']['value'], 2**80)
        self.assertEqual(second['world']['extensions']['count']['value'], 2**80 - 3)
        self.assertEqual(second['world']['clock'], '00:01')
        self.assertEqual(second['world']['weekday'], '一')
        self.assertEqual(second['tracking']['turn'], first['tracking']['turn'])
        self.assertNotIn('lamp', second['scenes']['bedroom']['details'])
        with self.assertRaisesRegex(ValueError, '星期仅可初始化一次'):
            state.advance(first, draft(changes={'world': {'weekday': None}}))
        with self.assertRaisesRegex(ValueError, 'start_clock'):
            state.advance(first, draft(start_clock='01:00'))

    def test_sweep_validates_before_and_after_removal_without_replaying(self):
        root = state.initial(story_id='harbor', seed=1)
        item = {'name': '纸片', 'lifecycle': {'policy': 'temporary', 'turns': 1}}
        before = state.advance(root, draft(changes={'items': {'paper': item}}))
        trace = Trace()
        graph = WorldGraph._from_validated(before)
        with (patch.object(state, '_validated', wraps=state._validated) as validate,
              patch.object(lifecycle, 'collect', wraps=lifecycle.collect) as collect):
            result = graph.commit(draft(), recorder=trace)
        self.assertEqual(len(trace.phases), 10)
        self.assertIn('item:paper', result.gc_report['removed'])
        self.assertEqual(validate.call_count, 2)
        self.assertIn('writes', validate.call_args_list[0].kwargs)
        self.assertNotIn('writes', validate.call_args_list[1].kwargs)
        collect.assert_called_once()
        self.assertIn('paper', before['items'])
        self.assertNotIn('paper', result._facts['items'])
        with patch.object(lifecycle, 'collect', side_effect=AssertionError('invalid input swept')):
            with self.assertRaises(ValueError):
                graph.commit(draft(changes={'characters': {'reporter': {'inventory': ['unknown']}}}))

    def test_collected_stock_is_checked_before_returning_a_candidate(self):
        root = state.initial(story_id='harbor', seed=1)
        item = {'name': '库存', 'lifecycle': {'policy': 'temporary', 'turns': 1}}
        before = state.advance(root, draft(changes={'items': {'stock': item}}))
        original = deepcopy(before)
        graph = WorldGraph._from_validated(before)
        with (patch.object(rewriting, 'protected', side_effect=lambda s: 'stock' in s['items']),
              self.assertRaisesRegex(ValueError, '回收不能丢失受管存量')):
            graph.commit(draft())
        self.assertEqual(before, original)
        self.assertFalse(graph.dirty)
