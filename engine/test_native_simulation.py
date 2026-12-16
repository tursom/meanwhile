"""Native offstage planner contract: no timeline or story files."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import meanwhile_native
from causality import ImmutableFactConflict
from director import AgentExchange, GhostDirector, WindowCandidate, refresh_watched, register_candidate
from overlay import Overlay
from simulation import SimulationEdits, SimulationPipeline


def plan(store, minutes=0, **edits):
    turn = dict(input='wait', narration='later', minutes=minutes, simulation=edits)
    request = SimpleNamespace(input='wait', minutes=minutes, simulation=SimulationEdits(**edits))
    return SimulationPipeline.plan_overlay(store, {'controlled_id': 'me'}, 0, request, turn, 17)


def candidate(key, **fields):
    return dict(candidate_id=key, subgraph_root_id='scene:cafe', next_eval_minute=1) | fields


def assertion(value):
    return dict(type='constraint', kind='HARD', target_id='scene:cafe', granularity='point',
                predicate='open', op='eq', value=value)


class NativeSimulationTest(unittest.TestCase):
    def test_watch_batch_is_atomic_and_preserves_peak(self):
        store = Overlay()
        for key in ('a', 'b'):
            register_candidate(store, candidate(key, subgraph_root_id='node:' + key, watch_field='risk'), 0)
        before = store.edits()
        nodes = {'graph/nodes/a': {'properties': {'risk': 75}}, 'graph/nodes/b': {'properties': {'risk': 110}}}
        with self.assertRaisesRegex(ValueError, '导演观察值'):
            refresh_watched(store, nodes, 4)
        self.assertEqual(store.edits(), before)
        nodes['graph/nodes/b'] = None
        refresh_watched(store, nodes, 4)
        self.assertTrue(store.get('director/b')['resolved'])
        peak = WindowCandidate.observe(None, store.get('director/a'), 4)
        nodes['graph/nodes/a']['properties']['risk'] = 50
        refresh_watched(store, nodes, 7)
        latest = WindowCandidate.observe(peak, store.get('director/a'), 7)
        self.assertEqual((latest.peak_at, latest.peak_score, latest.final_score), (4, 0.75, 0.5))

    def test_failed_endpoint_never_mutates_supplied_overlay(self):
        store = Overlay()
        sale = dict(event_id='add', event_type='menu_update', location_id='scene:cafe', facts={'menu': {'tea': 3}})
        plan(store, schedule=[dict(task_id='sale', due_time=3, event=sale)])
        before = store.edits()
        with self.assertRaises(ImmutableFactConflict):
            plan(store, 4, events=[dict(sale, valid_time=3, facts={'menu': {'tea': 4}})])
        self.assertEqual(store.edits(), before)
        with self.assertRaisesRegex(ValueError, 'Missing parent'):
            plan(store, 4, schedule=[dict(task_id='bad', due_time=5,
                event=dict(event_id='future', event_type='note', causal_parents=['missing']))])
        self.assertEqual(store.edits(), before)

    def test_domain_rejection_rolls_back_only_one_candidate(self):
        store = Overlay()
        bad = [{'event_id': 'partial', 'projections_spec': [assertion(True)]},
               {'event_id': 'conflict', 'projections_spec': [assertion(False)]}]
        good = [{'event_id': 'good', 'projections_spec': [assertion(False)]}]
        for key, events in [('a', bad), ('b', good)]:
            register_candidate(store, candidate(key, beat={'events': events}), 0)
        with patch.object(meanwhile_native, 'simulation_plan', wraps=meanwhile_native.simulation_plan) as operator:
            _, _, report = plan(store, 1)
        operator.assert_called_once()
        self.assertEqual(report['director'], {'beats_attempted': 2, 'discarded': ['a'], 'accepted': ['b']})
        self.assertEqual(store.get('director_budget/0'), 2)
        self.assertIsNone(store.get('causal/events/partial'))
        self.assertIsNone(store.get('constraints/partial:c:0'))
        self.assertFalse(store.get('constraints/good:c:0')['value'])

    def test_single_step_reserves_then_consumes_only_matching_answer(self):
        store = Overlay()
        register_candidate(store, candidate('a'), 0)
        exchange = AgentExchange('v', 'wait', 1, {})
        director = GhostDirector(7, 'me', exchange=exchange)
        budget = {}
        self.assertFalse(director.run_step(store, 'a', 1, budget, None, True))
        self.assertEqual(exchange.reserved, {0: 1})
        self.assertFalse(store.get('director_budget/0'))
        job, = exchange.pending
        answer = {job['task_id']: {'events': [{'event_id': 'news'}]}}
        director.exchange = AgentExchange('v', 'wait', 1, answer)
        self.assertTrue(director.run_step(store, 'a', 1, budget, None))
        self.assertEqual(store.get('causal/events/news')['recorded_at'], 7)
        self.assertEqual(director.exchange.replies, {})

    def test_unexpected_projection_error_is_not_a_discard(self):
        store = Overlay()
        register_candidate(store, candidate('a', beat={'events': [
            dict(event_id='one', projections_spec=[assertion(True)])]}), 0)
        before = store.edits()
        with patch('causality._project_specs', side_effect=RuntimeError('host unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'host unavailable'):
                plan(store, 2)
        self.assertEqual(store.edits(), before)
