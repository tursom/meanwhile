"""GC-01/02/06/08 and independent bounded walk/replay checks."""

from copy import deepcopy
from random import Random
import unittest

from compiler_v8 import canonical
from runtime_v8.propagation import propagate
from runtime_v8.reducers import contribution_key, record_contributions, reduce_values
from .test_reference import sample_subgraph


def reload_json(value):
    return canonical.loads(canonical.canonical_bytes(value))


def graph(names, arcs):
    refs = {k: dict(id=k, gen=1) for k in names}
    nodes = [dict(ref, type='n', attrs=dict(conductivity=100)) for ref in refs.values()]
    edges = [dict(id=f'e{i}', gen=1, type='link', source=refs[a], target=refs[b],
                  attrs=dict(weight=w, propagation_enabled=True)) for i, (a, b, w) in enumerate(arcs)]
    return dict(scope=dict(id='local', gen=2), nodes=nodes, edges=edges)


def plan(hops=3, **limits):
    return dict(seed_mode='weighted_sources',
                edge_filter=dict(allowed_types=['link'], require_propagation_enabled=True),
                transfer=dict(scale=100, factors=['edge.weight', 'node.conductivity'],
                              rounding='floor', noise_floor=5, cycle_policy='simple_path'),
                frontier=dict(max_hops=hops, max_visited_nodes=20,
                              dominance_rule='pareto_signal_over_hops') | limits,
                output=dict(aggregation='max_branch'))


def exhaustive(g, seeds, spec):
    """Enumerate every walk up to the radius. No label merging or dominance."""
    cond = {n['id']: n['attrs']['conductivity'] for n in g['nodes']}
    transfer = spec['transfer']
    best = {}

    def walk(path, signal):
        if signal < transfer['noise_floor']:
            return
        best[path[-1]] = max(signal, best.get(path[-1], 0))
        if len(path) > spec['frontier']['max_hops']:
            return
        for e in g['edges']:
            if e['source']['id'] != path[-1]:
                continue
            dest = e['target']['id']
            if dest in path and transfer['cycle_policy'] == 'simple_path':
                continue
            decay = transfer['revisit_decay'] if dest in path else 100
            walk(path + [dest], signal * e['attrs']['weight'] * cond[dest] * decay // 100**3)

    for seed, value in seeds.items():
        walk([seed], value)
    return best


class PropagationTest(unittest.TestCase):
    def setUp(self):
        self.g = graph('ABCDE', [('A', 'D', 10), ('A', 'B', 100), ('B', 'C', 70),
                                 ('C', 'D', 50), ('D', 'E', 100)])
        self.seeds = {'A': 100}

    def test_gc_01_stronger_late_branch_does_not_erase_short_suffix(self):
        result = propagate(self.g, self.seeds, plan())
        self.assertEqual(result, dict(complete=True, truncated=False,
                                      values=dict(A=100, B=100, C=70, D=35, E=10)))
        self.g['edges'].reverse()
        self.assertEqual(propagate(self.g, self.seeds, plan()), result)
        self.assertEqual(propagate(self.g, self.seeds, plan(2))['values']['D'], 10)
        self.assertEqual(propagate(self.g, self.seeds, plan(4))['values']['E'], 35)

    def test_gc_02_bidirectional_triangle_and_subset_dominance(self):
        g = graph('ABC', [('A', 'B', 100), ('B', 'C', 100), ('C', 'A', 100)])
        for edge in g['edges']:
            edge['attrs']['bidirectional'] = True
        for radius in (2, 20):
            result = propagate(g, self.seeds, plan(radius, max_labels=3, max_visited_nodes=3))
            self.assertEqual(result['values'], dict(A=100, B=100, C=100))

    def test_incomparable_visited_sets_and_source_groups(self):
        g = graph('ABCDE', [('A', 'B', 100), ('A', 'C', 100), ('B', 'D', 100),
                            ('C', 'D', 75), ('D', 'E', 100)])
        # The two paths to D and the independent B seed must stay distinct.
        r = propagate(g, dict(A=100, B=90), plan(), batch_hops=2)
        labels = r['state']['layers'][2]
        self.assertCountEqual(labels.values(), [100, 75, 90])
        self.assertEqual(propagate(g, dict(A=100, B=90), plan(), state=r['state'])['values']['E'], 100)

    def test_exhaustive_bounded_walks(self):
        rng = Random(137)
        for i in range(60):
            names = 'ABCDE'
            g = graph(names, [(rng.choice(names), rng.choice(names), rng.randrange(101))
                              for _ in range(13)])
            for node in g['nodes']:
                node['attrs']['conductivity'] = rng.randrange(50, 101)
            seeds = dict(A=100, C=rng.randrange(101))
            spec = plan(5)
            spec['transfer']['noise_floor'] = rng.randrange(6)
            if i % 2:
                spec['transfer'].update(cycle_policy='damped_visit', revisit_decay=rng.randrange(100))
            with self.subTest(case=i):
                expected = exhaustive(g, seeds, spec)
                result = propagate(g, seeds, spec)
                self.assertEqual(result['values'], expected)
                rng.shuffle(g['nodes'])
                rng.shuffle(g['edges'])
                part = propagate(g, seeds, spec, batch_hops=1)
                for _ in range(4):
                    if part['complete']:
                        break
                    part = propagate(g, seeds, spec, state=reload_json(part['state']), batch_hops=1)
                self.assertEqual(part, result)

    def test_gc_08_checkpoint_never_publishes_short_path(self):
        before = deepcopy(self.g)
        revision = dict(tick=15, deps=4, grants=3)
        args = dict(batch_hops=1, revision=revision)
        first = propagate(self.g, self.seeds, plan(), **args)
        self.assertEqual(first.keys(), {'complete', 'truncated', 'state'})
        self.assertFalse(first['complete'] or first['truncated'])
        self.assertIn(10, first['state']['layers'][1].values())
        shuffled = dict(self.g, edges=self.g['edges'][::-1], nodes=self.g['nodes'][::-1])
        self.assertEqual(propagate(shuffled, self.seeds, plan(), **args), first)
        state = reload_json(first['state'])
        second = propagate(shuffled, self.seeds, plan(), state=state, **args)
        self.assertNotIn('values', second)
        self.assertEqual(state, first['state'])
        final = propagate(self.g, self.seeds, plan(), state=reload_json(second['state']), **args)
        self.assertEqual(final['values']['D'], 35)
        self.assertEqual(final, propagate(self.g, self.seeds, plan(), state=state, revision=revision))
        self.assertEqual(self.g, before)

    def test_gc_08_truncation_is_not_a_result_or_a_resume_token(self):
        for limit in ('max_visited_nodes', 'max_frontier_size', 'max_edge_scans', 'max_labels'):
            spec = plan(**{limit: 1})
            spec['output']['top_k'] = 1
            with self.subTest(limit=limit):
                self.assertEqual(propagate(self.g, self.seeds, spec, diagnostic=True),
                                 dict(complete=False, truncated=True))
                with self.assertRaises(ValueError):
                    propagate(self.g, self.seeds, spec)

    def test_gc_08_cumulative_limits_and_replay_drift(self):
        for spec in (plan(max_steps=8), plan(max_edge_scans=3), plan(max_labels=4)):
            state = propagate(self.g, self.seeds, spec, batch_hops=1)['state']
            with self.assertRaises(ValueError):
                propagate(self.g, self.seeds, spec, state=state, batch_hops=1)
        with self.assertRaises(ValueError):
            propagate(self.g, self.seeds, plan(max_steps=1), diagnostic=True)
        state = propagate(self.g, self.seeds, plan(), batch_hops=1)['state']
        request = dict(graph=self.g, seeds=self.seeds, spec=plan(), state=state)
        changed = deepcopy(self.g)
        changed['edges'][0]['gen'] += 1
        for change in (dict(spec=plan(4)), dict(seeds={'A': 99}), dict(revision=1), dict(graph=changed),
                       dict(state=dict(state, counters=dict(edge_scans=0, steps=0)))):
            with self.assertRaises(ValueError):
                propagate(**(request | change))

    def test_budget_priority_is_independent_of_edge_order(self):
        g = graph('ABC', [('A', 'B', 10), ('A', 'C', 40), ('A', 'B', 90)])
        spec = plan(max_steps=8, max_frontier_size=1)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'max_steps'):
                propagate(g, self.seeds, spec, diagnostic=True)
            g['edges'].reverse()
        g['edges'][1]['attrs']['propagation_enabled'] = False
        self.assertEqual(propagate(g, self.seeds, spec)['values'], dict(A=100, B=90))

    def test_sample_local_only_and_invalid_data(self):
        g = sample_subgraph()
        spec = dict(transfer=dict(scale=10), frontier=dict(max_hops=1, max_visited_nodes=2))
        self.assertEqual(propagate(g, {'n0': 10}, spec)['values'], dict(n0=10, n1=7))
        disabled = dict(g['edges'][0], attrs=dict(enabled=False, weight=7))
        self.assertEqual(propagate(dict(g, edges=[disabled]), {'n0': 10}, spec)['values'], dict(n0=10))
        for change in (dict(target=dict(id='n1', gen=1)), dict(source=dict(id='n0', gen=3, scope='x')),
                       dict(attrs=dict(weight=True)), dict(attrs=dict(weight=11)),
                       dict(attrs=dict(weight=7, precision=100))):
            with self.assertRaises(ValueError):
                propagate(dict(g, edges=[g['edges'][0] | change]), {'n0': 10}, spec)
        for bad in (plan(0), plan(max_steps=True), plan(max_visited_nodes=0),
                    dict(plan(), transfer=dict(scale=100, cycle_policy='damped_visit')),
                    dict(plan(), output=dict(aggregation='sum')), dict(plan(), frontier={})):
            with self.assertRaises(ValueError):
                propagate(self.g, self.seeds, bad)
        with self.assertRaises(ValueError):
            propagate(dict(g, complete=False), {}, spec)

    def test_single_rounding_noise_and_filters(self):
        g = graph('ABCDE', [('A', 'B', 99), ('A', 'C', 80), ('A', 'D', 100), ('B', 'E', 100)])
        g['nodes'][1]['attrs'].update(conductivity=90, port=True)
        g['edges'][2]['attrs'].pop('propagation_enabled')
        # 6 * .99 * .9 -> 5 (not 4); exactly at the inclusive threshold.
        self.assertEqual(propagate(g, {'A': 6}, plan())['values'], dict(A=6, B=5))
        g['edges'][0]['type'] = 'other'
        self.assertEqual(propagate(g, {'A': 6}, plan())['values'], dict(A=6))

    def test_only_rank_permitted_features_after_reduction(self):
        spec = plan()
        spec['output'].update(top_k=4, features=['color'], tie_breaker='canonical_local_order')
        for node in self.g['nodes']:
            node['attrs'].update(color='red', hidden=node['id'])
        ranked = propagate(self.g, self.seeds, spec)
        self.assertNotIn('values', ranked)
        selected = ranked['top_k']['selected']
        self.assertEqual([(r['score'], r['count']) for r in selected], [(100, 2), (70, 1), (35, 1)])
        self.assertEqual(selected[0]['features'], ['red'])
        spec['output']['top_k'] = 1
        one = propagate(self.g, self.seeds, spec)
        self.assertEqual(one['top_k'], dict(selected=[dict(selected[0], count=1)]))
        self.g['nodes'].reverse()
        self.g['nodes'][-1]['id'] = 'Z'
        for edge in self.g['edges']:
            if edge['source']['id'] == 'A':
                edge['source']['id'] = 'Z'
        self.assertEqual(propagate(self.g, {'Z': 100}, spec), one)


class ReducerTest(unittest.TestCase):
    def test_complete_integer_collections(self):
        self.assertEqual(reduce_values('sum', []), 0)
        self.assertEqual(reduce_values('clamped_sum', [120, -30], min=0, max=100), 90)
        self.assertEqual(reduce_values('min', [], fallback=9), 9)
        self.assertEqual(reduce_values('max', [1, 5], fallback=9), 5)
        self.assertEqual(reduce_values('sum', [canonical.MAX_INT, 1, -1]), canonical.MAX_INT)
        for op, rows, opts in [('sum', [], dict(complete=False)), ('sum', [True], {}),
                               ('sum', [canonical.MAX_INT, 1], {}), ('min', [], {}),
                               ('clamped_sum', [], dict(min=1, max=0)), ('sum', [0.5], {})]:
            with self.assertRaises(ValueError):
                reduce_values(op, rows, **opts)

    def test_exact_average_and_rounding(self):
        rows = [dict(value=-2, weight=3), dict(value=-3, weight=3)]
        for mode, expected in [('floor', -3), ('ceil', -2), ('half_even', -2)]:
            self.assertEqual(reduce_values('weighted_avg', rows, fallback=1, rounding=mode), expected)
        args = dict(fallback=7, rounding='half_even')
        self.assertEqual(reduce_values('weighted_avg', [dict(value=1, weight=0)], **args), 7)
        with self.assertRaises(ValueError):
            reduce_values('weighted_avg', [dict(value=1, weight=-1)], **args)

    def test_grouped_noisy_or(self):
        a, b = dict(group='one', value=60), dict(group='two', value=50)
        self.assertEqual(reduce_values('noisy_or', [a, b, a], scale=100), 80)
        self.assertEqual(reduce_values('noisy_or', [dict(b, group='one'), a], scale=100), 60)
        self.assertEqual(reduce_values('noisy_or', [], scale=100), 0)
        for row in (dict(value=10), dict(group='one', value=101)):
            with self.assertRaises(ValueError):
                reduce_values('noisy_or', [row], scale=100)

    def test_anonymous_top_k(self):
        a = dict(score=8, features=['A'])
        b = dict(score=8, features=['B'], priority=1)
        rows = [dict(a, features=['C']), a, a, b]
        expected = dict(selected=[dict(b, count=1), dict(a, priority=0, count=1)], remaining=2)
        for batch in (rows, rows[::-1]):
            self.assertEqual(reduce_values('top_k', batch, k=2, include_remaining=True), expected)
        with self.assertRaises(ValueError):
            reduce_values('top_k', [dict(a, id='hidden')], k=1)


class ContributionTest(unittest.TestCase):
    def setUp(self):
        self.identity = dict(scope=dict(id='s', gen=1), target=dict(id='t', gen=1), slot='belief',
                             source=dict(id='origin', gen=1), event='report1',
                             rule=dict(id='r', version=3), site='emit')
        self.report = dict(identity=self.identity, payload={'delta': 6})

    def test_gc_06_forwarded_reports_replay_and_conflict(self):
        first = record_contributions({}, [self.report, reload_json(self.report)])
        self.assertEqual(len(first['accepted']), 1)
        state = reload_json(first['state'])
        first['accepted'][contribution_key(self.identity)]['delta'] = 0
        self.assertEqual(first['state'], state)
        self.assertEqual(record_contributions(state, [self.report])['accepted'], {})
        later = dict(self.report, identity=dict(self.identity, event='report2'))
        result = record_contributions(state, [later, self.report])
        self.assertEqual(len(result['accepted']), 1)
        self.assertEqual(reduce_values('sum', [p['delta'] for p in result['state'].values()]), 12)
        self.assertEqual(result['state'], record_contributions({}, [self.report, later])['state'])
        with self.assertRaises(ValueError):
            record_contributions(state, [later, dict(self.report, payload={'delta': 7})])
        with self.assertRaises(ValueError):
            record_contributions({}, [dict(later, payload=1), dict(later, payload=True)])
        self.assertEqual(state, first['state'])

    def test_identity_dimensions_and_retention(self):
        variants = [self.identity, dict(self.identity, site='other'), dict(self.identity, slot='other'),
                    dict(self.identity, source=dict(receipt='local-token')),
                    dict(self.identity, rule=dict(id='r', version=4))]
        for name in ('source', 'target', 'scope'):
            variants.append(self.identity | {name: dict(self.identity[name], gen=2)})
        rows = [dict(self.report, identity=v) for v in variants]
        state = record_contributions({}, rows)['state']
        self.assertEqual(len(state), len(rows))
        self.assertEqual(record_contributions(state, rows, max_records=len(rows))['accepted'], {})
        for opts in (dict(max_records=len(rows) - 1), dict(max_bytes=10)):
            with self.assertRaises(ValueError):
                record_contributions({}, rows, **opts)
        with self.assertRaises(ValueError):
            contribution_key(dict(self.identity, path=['via']))
