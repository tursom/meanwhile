"""Host diagnostics, without a runtime or worker pool."""

import unittest
from unittest.mock import Mock, patch

from compiler_v8 import canonical
from runtime.explain import explain_subject, explain_turn, summarize
from runtime.shadow import ShadowPlanner, ShadowResult
from runtime.telemetry import BarrierTimingSample, RuntimeTelemetryStore
from runtime.trace import CausalStep, CausalTracer


class ObservabilityTest(unittest.TestCase):
    def setUp(self):
        self.store = RuntimeTelemetryStore()

    def test_finished_turn_is_detached_and_bounded(self):
        store = RuntimeTelemetryStore(max_turns=1)
        turn = store.start_turn(1)
        turn.total_turn_ms, turn.total_commit_count = 10, 1
        turn.sync_blocked_ms += 3
        turn.isolated_calls += 2
        for i in range(130):
            turn.barrier_samples.append(BarrierTimingSample(str(i), 's', None, None, True))
        self.assertTrue(store.finish_turn(turn))
        self.assertFalse(store.finish_turn(turn))
        turn.barrier_samples.clear()
        store.snapshot()[0].barrier_samples.clear()
        report = summarize(store)
        self.assertEqual(report['blocking_count'], 128)
        self.assertEqual(report['sync_blocked_ratio'], .3)
        self.assertEqual(report['isolated_calls_per_commit'], 2)
        self.assertIsNone(report['queue_p95_ms'])
        self.assertIsNone(report['worker_exec_p95_ms'])
        store.finish_turn(store.start_turn(2))
        self.assertIsNone(explain_turn(store, 1))

    def test_missing_denominators_and_nearest_rank(self):
        for i in range(1, 22):
            t = self.store.start_turn(i)
            t.barrier_samples.append(BarrierTimingSample('a', 's', i if i < 21 else None, i, False))
            self.store.finish_turn(t)
        report = summarize(self.store)
        self.assertEqual(report['queue_p95_ms'], 19)
        self.assertEqual(report['worker_exec_p95_ms'], 20)
        for key in ('isolated_calls_per_commit', 'full_commit_ratio', 'sync_blocked_ratio',
                    'estimated_savings_ratio', 'estimated_savings_ms'):
            self.assertIsNone(report[key])

    def test_weighted_totals_and_actual_paths_only(self):
        for mode, n, full, failed in [('read', 8, 8, False), ('preview', 3, 3, False),
                                     ('commit', 2, 2, True), ('commit', 1, 1, False),
                                     ('commit', 9, 0, False)]:
            t = self.store.start_turn(n)
            t.mode, t.failed = mode, failed
            t.total_commit_count, t.full_commit_count = n, full
            t.total_turn_ms, t.sync_blocked_ms = 10 * n, 1
            t.recommended_path, t.actual_path = 'full', 'full' if full else 'local'
            self.assertTrue(self.store.finish_turn(t))
        report = summarize(self.store)
        self.assertEqual(report['full_commit_ratio'], .1)
        self.assertEqual(report['sync_blocked_ratio'], 5 / 230)
        self.assertEqual(report['by_mode']['commit']['failed'], 1)
        self.assertIsNone(report['by_mode']['read']['full_commit_ratio'])
        self.assertEqual(explain_turn(self.store, 9)['actual_path'], 'local')
        self.assertEqual(explain_turn(self.store, 9)['fallback_reason'], 'unknown')

    def test_bad_diagnostics_drop_safely(self):
        for value in (float('nan'), -1, True, object()):
            turn = self.store.start_turn(1)
            turn.total_turn_ms = value
            self.assertFalse(self.store.finish_turn(turn))
        self.assertEqual(summarize(self.store)['dropped'], 4)
        self.assertTrue(self.store.finish_turn(self.store.start_turn(2)))

    def test_scope_and_subject_isolation_and_eviction(self):
        tracer = self.store.tracer = CausalTracer(max_subjects=2, max_steps=2)
        for scope, i in [('a', 0), ('b', 1), ('a', 2), ('a', 3)]:
            step = CausalStep(i, None, scope, 'reduce', 'x' * 1000, 'inferred')
            self.assertTrue(tracer.record(scope, 'k', step))
        self.assertFalse(tracer.record('b', 'k', step))
        chain = explain_subject(self.store, 'a', 'k')
        self.assertEqual([r['turn_id'] for r in chain], [2, 3])
        self.assertEqual(len(chain[0]['summary']), 512)
        self.assertIsNone(chain[0]['logic_timestamp'])
        tracer.record('a', 'other', step)
        self.assertFalse(tracer.get_chain('b', 'k'))

    def test_frozen_inputs_only(self):
        callback = Mock()
        compare = self.store.shadow.compare
        for ref in (callback, bytearray(b'1'), b' 1', b'{"x":0,"x":1}', b'not json'):
            self.assertEqual(compare(b'1', ref).status, 'invalid')
        callback.assert_not_called()
        self.assertEqual(compare(b'1', b'0' * (canonical.MAX_BYTES + 1)).status, 'over_budget')
        self.assertEqual(ShadowPlanner(sample_every=0).compare(b'1', b'1').status, 'disabled')
        with patch('time.thread_time_ns', side_effect=RuntimeError('private')):
            self.assertEqual(compare(b'1', b'1'), ShadowResult('error', None, None))

    def test_cpu_not_latency_and_sampling_recovers(self):
        store = RuntimeTelemetryStore(shadow=ShadowPlanner(max_cpu_ratio=.1, window_size=2))
        with patch('time.thread_time_ns', side_effect=[0, 1_000_000, 3_000_000, 10_000_000]), \
                patch('time.perf_counter_ns', side_effect=[0, 90_000_000]):
            t = store.start_turn(1)
            t.total_turn_ms = 1000
            t.shadow = store.shadow.compare(b'1', b'1')
            self.assertTrue(store.finish_turn(t))
        report = summarize(store)
        self.assertEqual(report['shadow_cpu_ratio'], .2)
        self.assertEqual(report['shadow_latency_p95_ms'], 90)
        for i in (2, 3):
            t = store.start_turn(i)
            t.total_cpu_ms = 1
            t.shadow = store.shadow.compare(b'1', b'1')
            self.assertEqual(t.shadow.status, 'over_budget')
            store.finish_turn(t)
        self.assertEqual(store.shadow.compare(b'1', b'1').status, 'match')
        self.assertEqual(summarize(store)['shadow_cpu_ratio'], 2 / 12)

    def test_savings_only_for_matched_pairs(self):
        for i, (ref, cost, baseline) in enumerate([(b'0', 1, 999), (b'1', 1, 5), (b'1', 11, 10)]):
            t = self.store.start_turn(i)
            t.total_cpu_ms = 1000
            t.shadow = self.store.shadow.compare(b'1', ref, actual_ms=cost, reference_ms=baseline)
            self.store.finish_turn(t)
        self.assertIsNone(explain_turn(self.store, 0)['estimated_savings_ms'])
        report = summarize(self.store)
        self.assertEqual(report['shadow_statuses'], {'match': 2, 'mismatch': 1})
        self.assertEqual(report['estimated_savings_ms'], 3)
        self.assertEqual(report['estimated_savings_ratio'], 3 / 15)

    def test_advisory_cost_and_observed_denominators(self):
        est = self.store.cost_estimator
        costs = dict(full_recompute_cost=100, maintenance_cost=30)
        self.assertEqual(est.choose_strategy('q', **costs), ('FULL_RECOMPUTE', None))
        for i in range(10):
            est.record_outcome('q', i != 0)
        self.assertEqual(est.choose_strategy('q', **costs), ('FULL_RECOMPUTE', 1.2))
        for _ in range(64):
            est.record_outcome('q', False)
        self.assertEqual(est.choose_strategy('q', **costs), ('INCREMENTAL', .3))
        for i in (1, 9):
            t = self.store.start_turn(i)
            t.scope_conservative_hits, t.total_witness_lookups = 1, i
            t.active_graph_nodes, t.historical_graph_nodes = 10, 30
            t.total_turn_ms, t.baseline_ms = 45, 39
            self.assertTrue(self.store.finish_turn(t))
        report = self.store.summary()
        self.assertEqual(report['scope_conservative_ratio'], .2)
        self.assertEqual(report['latest_history_active_ratio'], 3)
        self.assertEqual(report['user_perceived_extra_p95_ms'], 6)
