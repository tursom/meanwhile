"""Level 0 windows: compare public results, never source handles."""

from copy import deepcopy
from itertools import permutations
import unittest

from compiler_v8 import canonical
from runtime_v8.projection import share, window
from . import reference
from .test_compilation import compile_fixture, fixture


def _route_plans(story):
    ir, _ = compile_fixture(*fixture(story))
    meta = ir['meta_topology']
    plans = {s['id']: ir['scope_blueprints'][s['blueprint']] for s in meta['scopes']}
    route = meta['routes'][0]
    bp = plans[route['target']]
    sources = [plans[r['source']]['projections'][0] for r in meta['routes'] if r['target'] == route['target']]
    return bp, bp['arbitrations'][0], sources


class CompiledWindowTest(unittest.TestCase):
    def test_focus_threshold_downgrade_and_rollback(self):
        bp, arb, (projection,) = _route_plans('redstone')
        visual = dict(f0=28, f1=15, f2=4, origin='unidentified')
        sound = dict(f0=88, f1=85, f2=1, origin='hidden')
        threshold = dict(visual, f0=50)
        for capacity, held, frames in [(100, 82, [visual]), (100, 89, [visual]), (100, 82, [sound]),
                                       (100, 82, [threshold]), (99, 82, [threshold]), (0, 0, []),
                                       (100, 10, [visual, threshold, sound])]:
            with self.subTest(capacity=capacity, held=held, frames=frames):
                expected = reference.single_focus(arb, projection, capacity, held, frames)
                args = (bp, arb['id'], {arb['capacity_metric']: capacity}, held,
                        [(projection, f, {}) for f in frames])
                before = deepcopy(args)
                result = window(*args)
                self.assertEqual(result, expected)
                self.assertEqual(window(*args), result)
                self.assertEqual(args, before)

    def test_two_departments_hide_rejections_and_identical_losers(self):
        bp, arb, (a, b) = _route_plans('reports')
        values = {arb['capacity_metric']: 1}
        public = dict(f0=2, f1=85, f2=999, origin='hidden')
        expected = reference.multi_slot(arb, 1, [], [(a, public, 'l0')])
        self.assertEqual(expected['accepted'][0]['fields'], {'f1': 85})
        candidates = [(a, public, {}), (dict(b, id='other'), dict(public, f2=1, origin='new'), {}),
                      (b, {'f0': 3}, {}), (a, dict(public, f1=84), {})]
        for batch in permutations(candidates):
            self.assertEqual(window(bp, arb['id'], values, [], list(batch)), expected)
        result = window(bp, arb['id'], {arb['capacity_metric']: 2}, [], candidates)
        self.assertEqual(result['accepted'], expected['accepted'] * 2)
        result['accepted'][0]['fields'].clear()
        self.assertEqual(result['accepted'][1]['fields'], {'f1': 85})
        self.assertEqual(public['f1'], 85)


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.multi = dict(id='a0', mode='multi_slot_preempt', capacity_metric='m1',
                          policy=dict(preempt_threshold=65), score_ast={'field': 'f1'},
                          tie_breaker='permitted_features')
        self.single = dict(self.multi, id='a1', mode='single_focus_preempt',
                           policy=dict(preempt_threshold=65, release_to=10, request=40))
        self.bp = dict(arbitrations=[self.multi, self.single],
                       slots=[dict(id='f1', kind='Integer', min=0, max=100), dict(id='f2', kind='Boolean')],
                       metrics=[dict(id='m0', kind='Counter', initial=0),
                                dict(id='m1', kind='Gauge', min=0, max=100, initial=100)])
        self.proj = dict(id='p0', input='frame', output='frame', eligibility_ast={'field': 'eligible'},
                         levels=[dict(id='l0', cost=40, fields=['f1', 'f2']),
                                 dict(id='l1', cost=12, fields=['f1'])],
                         limits=dict(max_hops=1, max_visited_nodes=10, max_bytes=64))
        self.frame = dict(eligible=True, f1=90, f2=False, secret=7)
        self.item = (self.proj, self.frame, {})

    def test_source_guard_and_receiver_score_use_separate_snapshots(self):
        elapsed = dict(op='delta_since', axis='m0', anchor='secret')
        self.proj['eligibility_ast'] = dict(op='gt', args=[elapsed, 1])
        self.multi['score_ast'] = dict(op='add', args=[{'field': 'f1'}, {'metric': 'm0'}])
        batch = [(self.proj, {'secret': 7}, {'m0': 8}), (self.proj, self.frame, {'m0': 10})]
        result = window(self.bp, 'a0', {'m0': 2, 'm1': 40}, [], batch)
        self.assertEqual(result, dict(held=[], free=0, accepted=[
            dict(score=92, level='l0', cost=40, fields=dict(f1=90, f2=False))]))
        with self.assertRaises(ValueError):
            window(self.bp, 'a0', {'m0': 10, 'm1': 40}, [], [self.item])
        with self.assertRaises(ValueError):
            window(self.bp, 'a0', {'m1': 40}, [], batch)
        for frame, metrics in [(dict(self.frame, m0=10), {'m0': 8}),
                               (dict(self.frame, m0=10), {}), ({}, {'secret': 7, 'm0': 10})]:
            with self.subTest(frame=frame, metrics=metrics), self.assertRaises(ValueError):
                window(self.bp, 'a0', {'m0': 10, 'm1': 40}, [], [(self.proj, frame, metrics)])
        for score in (elapsed, {'field': 'secret'}, {'field': 'm0'}, {'field': 'f2'}, {'metric': 'f1'}):
            self.multi['score_ast'] = score
            with self.subTest(score=score), self.assertRaises(ValueError):
                window(self.bp, 'a0', {'m0': 10, 'm1': 40}, [], batch)

    def test_ties_use_only_permitted_features(self):
        other = (dict(self.proj, id='a'), dict(self.frame, f2=True, secret=1), {})
        for batch in ([other, self.item], [self.item, other]):
            result = window(self.bp, 'a0', {'m1': 40}, [], batch)
            self.assertEqual(result['accepted'], [dict(score=90, level='l0', cost=40,
                                                      fields={'f1': 90, 'f2': False})])

    def test_equal_top_reports_keep_their_own_downgrades(self):
        second = deepcopy(self.proj)
        second['levels'][1] = dict(id='l1', cost=10, fields=['f1', 'f2'])
        batch = [self.item, (second, dict(self.frame, secret=8), {})]
        result = window(self.bp, 'a1', {'m1': 62}, 10, batch)
        self.assertEqual(len(result['samples']), 1)
        self.assertEqual(result['focus']['cost'], 40)
        second['id'] = 'renamed'
        self.assertEqual(window(self.bp, 'a1', {'m1': 62}, 10, batch[::-1]), result)
        sample = result['samples'][0]
        self.assertEqual(sample['fields'], {'f1': 90} if sample['cost'] == 12 else {'f1': 90, 'f2': False})

    def test_multi_slot_atomic_replacement_and_continue(self):
        small = dict(self.proj, levels=self.proj['levels'][1:])
        held = [dict(score=p, cost=10, preemptible=p != 1) for p in (1, 5, 15, 65)]
        reports = [(self.proj, self.frame, 'l0'), (small, dict(self.frame, f1=65), 'l1'),
                   (small, dict(self.frame, f1=64), 'l1')]
        for capacity in (40, 42, 60, 100):
            expected = reference.multi_slot(self.multi, capacity, held, reports)
            for order in permutations(reports):
                candidates = [(p, f, {}) for p, f, _ in order]
                args = (self.bp, 'a0', {'m1': capacity}, held[::-1], candidates)
                before = deepcopy(args)
                result = window(*args)
                self.assertEqual(result, expected)
                result['held'][0].clear()
                self.assertEqual(args, before)

    def test_budget_at_boundary_and_ineligible_frame(self):
        size = len(canonical.canonical_bytes({'f1': 90, 'f2': False}))
        self.proj['limits'].update(max_bytes=size, max_visited_nodes=2)
        rejected = (self.proj, {'eligible': False}, {})
        args = (self.bp, 'a0', {'m1': 40}, [])
        self.assertEqual(window(*args, [self.item, rejected]), window(*args, [self.item]))
        with self.assertRaises(ValueError):
            window(*args, [self.item, rejected, deepcopy(rejected)])
        self.proj['limits']['max_bytes'] -= 1
        self.assertEqual(window(*args, [rejected])['accepted'], [])
        before = deepcopy(self.item)
        with self.assertRaises(ValueError):
            window(*args, [self.item])
        self.assertEqual(self.item, before)

    def test_invalid_inputs_fail_closed(self):
        for held in (True, -1, 41, [], 0.5):
            with self.assertRaises(ValueError):
                window(self.bp, 'a1', {'m1': 40}, held, [])
        slot = dict(score=4, cost=10, preemptible=True)
        for held in (0, [dict(slot, cost=41)], [dict(slot, score=False)], [dict(slot, preemptible=1)],
                     [dict(slot, source='secret')], [dict(slot, cost=0)]):
            with self.assertRaises(ValueError):
                window(self.bp, 'a0', {'m1': 40}, held, [])
        for values in ({}, {'m1': True}, {'m1': 101}, {'m1': -1}, {'m1': 0.5}):
            with self.assertRaises(ValueError):
                window(self.bp, 'a0', values, [], [])
        bad = [None, (self.proj,), (self.proj, self.frame, None), (dict(self.proj, levels=[]), self.frame, {}),
               (dict(self.proj, eligibility_ast=1), self.frame, {}),
               (dict(self.proj, levels=self.proj['levels'][::-1]), self.frame, {})]
        bad.extend((self.proj, dict(self.frame, f1=v), {}) for v in (None, True, -1, 101, {}, 1.5))
        for item in bad:
            with self.assertRaises(ValueError):
                window(self.bp, 'a0', {'m1': 40}, [], [self.item, item])
        with self.assertRaises(ValueError):
            window(self.bp, 'missing', {'m1': 40}, [], [])
        self.multi['tie_breaker'] = 'source'
        with self.assertRaises(ValueError):
            window(self.bp, 'a0', {'m1': 40}, [], [self.item])


class ShareTest(unittest.TestCase):
    def test_exact_largest_remainders(self):
        for capacity, weights in [(10, [2, 1]), (0, [1]), (10, []), (10, [0, 0]), (5, [1, 1, 1]),
                                  (2, [3, 1, 0]), (1, [2**60, 2**60 + 1]),
                                  (canonical.MAX_INT, [canonical.MAX_INT, canonical.MAX_INT - 1])]:
            before = weights.copy()
            self.assertEqual(share(capacity, weights), reference.share(capacity, weights))
            self.assertEqual(weights, before)

    def test_reject_invalid_amounts(self):
        for value in (True, -1, 0.5, canonical.MAX_INT + 1, None):
            with self.assertRaises(ValueError):
                share(value, [1])
            with self.assertRaises(ValueError):
                share(0, [value])
        with self.assertRaises(ValueError):
            share(10, '12')
