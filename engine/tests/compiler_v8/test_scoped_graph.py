"""SCOPED_GRAPH sections 4-5, at the authorized content-root boundary."""

from copy import deepcopy
import unittest

from compiler_v8 import canonical
from runtime_v8.graph import propagation_view, rewrite
from .test_reference import sample_subgraph


def ref(key, gen=1):
    return dict(id=key, gen=gen)


def node(key, kind='item', gen=1, **attrs):
    return dict(ref(key, gen), type=kind, attrs=attrs)


def span(start, end=None, metric='time'):
    return dict(metric=metric, start=start, end=end)


def edge(key, a, b, kind='link', **extra):
    return dict(node(key, kind), source=ref(a), target=ref(b), **extra)


def graph(nodes, *edges):
    return dict(sample_subgraph(), nodes=nodes, edges=list(edges))


SUM = dict(op='sum', unit='tick', rounding='exact', zero_weight='reject')


class ScopedGraphTest(unittest.TestCase):
    def setUp(self):
        self.limits = dict(max_nodes=16, max_edges=32, max_bytes=8192, counters={'time': 40})
        self.scope = sample_subgraph()['scope']

    def apply(self, g, *ops, **bindings):
        batch = list(ops)
        limits = self.limits | bindings
        args = [g, batch, self.scope, limits]
        before = canonical.canonical_bytes(args)
        try:
            result = rewrite(g, batch, scope=self.scope, limits=limits)
        finally:
            self.assertEqual(canonical.canonical_bytes(args), before)
        self.assertEqual(canonical.loads(canonical.canonical_bytes(result)), result)
        return result

    def test_seed_and_closed_access(self):
        g = sample_subgraph()
        checked = self.apply(g)
        self.assertEqual(checked, g)
        checked['edges'][0]['target'].clear()
        self.assertEqual(g, sample_subgraph())
        for bad in [dict(g, scope=ref('s0', 3)), dict(g, scope=ref('s1', 4)), dict(g, boundary=['task']),
                    dict(g, nodes=g['nodes'] * 2), dict(g, generations=dict(nodes={'n0': 3}, edges={})),
                    dict(g, type_version=True), dict(g, origin_cid='secret')]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.apply(bad)
        for change in [dict(target=ref('n0')), dict(source=dict(ref('n0', 3), scope=self.scope)),
                       dict(target='n1'), dict(gen=True), dict(attrs=dict(secret=ref('n1', 2))),
                       dict(attrs=dict(origin_cid='audit')), dict(attrs=dict(ref='n1'))]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.apply(dict(g, edges=[g['edges'][0] | change]))
        destroy = dict(op='Destroy', nodes=[ref('n0', 3)])
        for limits in [dict(allowed_ops=['GC']), dict(type_version=2), dict(max_nodes=1),
                       dict(max_steps=2), dict(max_bytes=100), dict(max_edges=True), dict(edge_types={})]:
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                self.apply(g, destroy, **limits)
        for op in [dict(destroy, scope=self.scope), dict(destroy, nodes=[ref('n0')]),
                   dict(destroy, nodes=[ref('n0', 3)] * 2), dict(destroy, limits={}), {'op': 'Create'}]:
            with self.subTest(op=op), self.assertRaises(ValueError):
                self.apply(g, op)

    def test_sg03_dormancy_is_local_and_directional(self):
        g = graph([node('proxy'), node('event', 'episode', cue=4, detail='forgotten')],
                  edge('e', 'proxy', 'event'))
        reality = dict(graph([node('boots')]), scope=ref('world'))
        original = deepcopy(g)
        cleared = rewrite(reality, [dict(op='Destroy', nodes=[ref('boots')])],
                          scope=reality['scope'], limits=self.limits)
        self.assertEqual(cleared['nodes'], [])
        self.assertEqual(g, original)
        rule = dict(target='episode', referential_integrity='detach', lifecycle_protection='keep_dormant',
                    propagation=dict(enabled=True, bidirectional=True, weight=7, precision=10))
        self.limits.update(node_types=dict(item={}, episode=dict(minimum=['cue'])), edge_types=dict(link=rule))
        gc = dict(op='GC', nodes=[ref('event')])
        dormant = self.apply(g, gc)
        self.assertEqual(dormant['nodes'][1], dict(node('event', 'episode', cue=4), dormant=True))
        self.assertEqual(dormant['edges'], g['edges'])
        reverse = self.apply(g, dict(gc, nodes=[ref('proxy')]))
        self.assertEqual(reverse['nodes'], g['nodes'][1:])
        self.assertFalse(reverse['edges'])
        self.assertEqual(self.apply(g, dict(gc, op='Destroy'))['nodes'], g['nodes'][:1])
        with self.assertRaises(ValueError):
            self.apply(g, node_types=dict(item={}, episode={}))
        with self.assertRaises(ValueError):
            self.apply(g, edge_types=dict(link=dict(rule, propagation=dict(rule['propagation'], weight=11))))

    def test_rootless_cycle_and_expired_protection(self):
        g = graph([node(k) for k in 'abc'], edge('root', 'a', 'b', valid_span=span(1, 40)),
                  edge('e', 'b', 'c'), edge('f', 'c', 'b'))
        self.limits['edge_types'] = dict(link=dict(lifecycle_protection='keep_alive'))
        gc = dict(op='GC', nodes=[ref('c'), ref('b')])
        self.assertEqual(self.apply(g, gc), g)
        after = self.apply(g, gc, counters={'time': 41})
        self.assertEqual(after['nodes'], [node('a')])
        self.assertEqual(after['edges'], [])

    def test_propagation_is_bound_and_skips_expired_and_dead_targets(self):
        g = graph([node(k) for k in 'abc'], edge('e', 'a', 'b', valid_span=span(1, 40)),
                  edge('f', 'a', 'c', valid_span=span(1, 39)),
                  edge('g', 'b', 'c', 'other', attrs={'propagation_enabled': True}))
        rule = dict(referential_integrity='tombstone', propagation=dict(
            enabled=True, weight=2, precision=3, bidirectional=True))
        self.limits['edge_types'] = dict(link=rule, other={})
        view = propagation_view(g, scope=self.scope, limits=self.limits, scale=100)
        self.assertEqual(view['edges'], [edge('e', 'a', 'b', attrs=dict(
            propagation_enabled=True, weight=66, bidirectional=True))])
        dead = self.apply(g, dict(op='GC', nodes=[ref('b')]))
        self.assertTrue(dead['edges'][0]['tombstone'])
        self.assertFalse(propagation_view(dead, scope=self.scope, limits=self.limits, scale=100)['edges'])

    def test_gc_and_explicit_balance_destruction(self):
        g = graph([node('a'), node('b')], edge('e', 'a', 'b', attrs={'qty': 9}))
        self.limits['conservation'] = ['qty']
        self.assertEqual(self.apply(g, dict(op='GC', nodes=[ref('a'), ref('b')])), g)
        with self.assertRaisesRegex(ValueError, 'conservation'):
            self.apply(g, dict(op='Destroy', nodes=[ref('b')]))

    def test_tombstone_cannot_rebind_and_strict_minimum(self):
        g = graph([node('a', 'root'), node('b')], edge('e', 'a', 'b'))
        destroy = dict(op='Destroy', nodes=[ref('b')])
        rule = dict(source='root', referential_integrity='strict', min_out=1)
        with self.assertRaisesRegex(ValueError, 'cardinality'):
            self.apply(g, destroy, edge_types={'link': rule})
        self.assertEqual(self.apply(g, dict(destroy, op='GC'), edge_types={'link': rule}), g)
        self.limits['edge_types'] = dict(link=dict(referential_integrity='tombstone'))
        dead = self.apply(g, destroy)
        self.assertTrue(dead['edges'][0]['tombstone'])
        split = dict(op='Split', node=ref('a'), history_mode='retain', multiple='reject', unmatched='retain',
                     parts=[dict(r, fields=[], edges=[]) for r in (ref('b', 2) | {'type': 'item'},
                                                                  ref('c') | {'type': 'item'})])
        revived = self.apply(dead, split)
        self.assertEqual(revived['edges'][0]['target'], ref('b'))
        with self.assertRaises(ValueError):
            self.apply(revived, destroy)
        with self.assertRaises(ValueError):
            self.apply(revived, dict(op='Redirect', edges=[ref('e')], endpoint='target',
                                     old_endpoint=ref('b', 2), new_endpoint=ref('c'), copy_meta=[]))

    def test_sg04_supersession_does_not_rewrite_observation(self):
        g = graph([node('event'), node('shadow'), node('vance')], edge('saw', 'event', 'shadow', 'observed'))
        self.limits['edge_types'] = dict(observed=dict(history=True), identifies={})
        link = edge('now', 'shadow', 'vance', 'identifies', valid_span=span(40))
        op = dict(op='Merge', nodes=[ref('shadow'), ref('vance')], target=ref('vance'), links=[link],
                  policy=dict(mode='history_preserving_supersede', edge_type='identifies'))
        result = self.apply(g, op)
        self.assertEqual(result['edges'], g['edges'] + [link])
        self.assertEqual(result['nodes'][1]['superseded_at'], span(40))
        self.assertEqual(self.apply(g, dict(op, nodes=[ref('shadow')], target=node('new'),
                                           links=[dict(link, target=ref('new'))]))['nodes'][-1], node('new'))
        with self.assertRaises(ValueError):
            self.apply(g, dict(op, links=[dict(link, valid_span=span(39))]))
        with self.assertRaises(ValueError):
            self.apply(g, dict(op='Redirect', edges=[ref('saw')], endpoint='target',
                               old_endpoint=ref('shadow'), new_endpoint=ref('vance'), copy_meta=[]))

    def test_alias_and_conflict_preserve_candidates(self):
        g = graph([node('a', evidence='x'), node('b', evidence='y')])
        for mode in ('alias_equivalence', 'coexist_conflict'):
            op = dict(op='Merge', nodes=[ref('a'), ref('b')], policy=dict(mode=mode, edge_type='rel'),
                      links=[edge('e', 'a', 'b', 'rel')])
            if mode == 'alias_equivalence':
                op['target'] = ref('b')
            after = self.apply(g, op)
            self.assertEqual(after['nodes'], g['nodes'])
            self.assertEqual(after['edges'], op['links'])
            with self.assertRaises(ValueError):
                self.apply(after, dict(op, links=[edge('other', 'a', 'b', 'rel')]))

    def test_sg05_closed_intersections_and_replay(self):
        g = graph([node(k) for k in 'pabc'])
        self.limits['edge_types'] = dict(link=dict(on_overlap='emit_conflict'))
        ops = [dict(op='assert', edge=edge(k, 'p', k, valid_span=s))
               for k, s in zip('abc', (span(10, 20), span(21, 30), span(15, 25)))]
        first = self.apply(g, *ops[:2])
        self.assertFalse(first.get('conflicts'))
        result = self.apply(first, ops[-1])
        self.assertEqual(result['conflicts'], [dict(pair=[ref('a'), ref('c')], valid_span=span(15, 20)),
                                               dict(pair=[ref('b'), ref('c')], valid_span=span(21, 25))])
        self.assertEqual(self.apply(result, *ops), result)
        with self.assertRaises(ValueError):
            self.apply(first, ops[-1], edge_types=dict(link=dict(on_overlap='reject')))
        for s in (span(2, 1), span(True), span(1, metric='gauge'), span(2, metric='other')):
            with self.subTest(span=s), self.assertRaises(ValueError):
                self.apply(first, dict(op='assert', edge=edge('c', 'p', 'c', valid_span=s)),
                           counters=dict(time=40, other=1))

    def test_transition_requires_known_open_predecessor(self):
        g = graph([node(k) for k in 'abc'], edge('e', 'a', 'b', valid_span=span(10)))
        change = dict(op='transition', previous=ref('e'), edge=edge('f', 'a', 'c', valid_span=span(11)))
        out = self.apply(g, change)
        self.assertEqual(out['edges'][0]['valid_span'], span(10, 10))
        with self.assertRaises(ValueError):
            self.apply(out, change)
        with self.assertRaises(ValueError):
            self.apply(g, dict(change, edge=dict(change['edge'], valid_span=span(10))))
        with self.assertRaises(ValueError):
            self.apply(g, dict(op='assert', edge=edge('x', 'a', 'b', valid_span=span(30))), change)

    def test_sg09_compound_failure_allocates_nothing(self):
        g = graph([node('stock', qty=8), node('store'), node('other'), node('b', qty=2)],
                  edge('e', 'stock', 'store', attrs=dict(note='ok', private=7)),
                  edge('f', 'b', 'other'))
        parts = [dict(ref('a'), type='item', fields=[], amounts={'qty': 5}, edges=[ref('e')]),
                 dict(ref('c'), type='item', fields=[], amounts={'qty': 3}, edges=[])]
        split = dict(op='Split', node=ref('stock'), history_mode='replace', unmatched='reject',
                     multiple='reject', parts=parts)
        move = dict(op='Redirect', edges=[ref('e', 2)], endpoint='target', old_endpoint=ref('store'),
                    new_endpoint=ref('other'), copy_meta=['note'])
        merge = dict(op='Merge', nodes=[ref('a'), ref('b')], target=ref('a'),
                     policy=dict(mode='destructive_coalesce', fields=dict(qty=SUM), collision='parallel'))
        self.limits.update(conservation=['qty'], edge_types=dict(link=dict(copy_meta=['note'], max_out=1)))
        prefix = self.apply(g, split, move)
        self.assertEqual(prefix['edges'][0], dict(edge('e', 'a', 'other', attrs={'note': 'ok'}), gen=3))
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'cardinality'):
                self.apply(g, split, move, merge)
        merged = self.apply(g, split, move, merge, edge_types=dict(link=dict(copy_meta=['note'], max_out=2)))
        self.assertEqual(merged['nodes'][-2:], [node('a', qty=7), node('c', qty=3)])
        self.assertEqual([e['gen'] for e in merged['edges']], [3, 2])
        self.assertEqual(merged['generations']['nodes'], {'stock': 1, 'b': 1})
        for change in [dict(edges=[ref('e')]), dict(copy_meta=['private']), dict(old_endpoint=ref('a'))]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.apply(g, split, move | change)
        for change in [dict(amounts={}), dict(amounts=dict(qty=6)), dict(amounts=dict(qty=True)),
                       dict(edges=[]), dict(edges=[ref('f')])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.apply(g, dict(split, parts=[parts[0] | change, parts[1]]))

    def test_merge_reducers_are_order_independent(self):
        g = graph([node('a', age=2, weight=1), node('b', age=9, weight=3)])
        avg = dict(op='weighted_avg', weight='weight', rounding='half_even', zero_weight='reject', unit='day')
        fields = dict(age=avg, weight=SUM)
        policy = dict(mode='destructive_coalesce', fields=fields, collision='reject')
        merge = dict(op='Merge', nodes=[ref('a'), ref('b')], target=node('c'), policy=policy)
        out = self.apply(g, merge)
        self.assertEqual(out['nodes'], [node('c', age=7, weight=4)])
        self.assertEqual(out, self.apply(g, dict(merge, nodes=merge['nodes'][::-1])))
        for bad in ['equal', 'sum', dict(avg, zero_weight='guess'), dict(avg, unit=None)]:
            with self.assertRaises(ValueError):
                self.apply(g, dict(merge, policy=dict(policy, fields=dict(fields, age=bad))))

    def test_collapse_keeps_boundaries_and_balances(self):
        g = graph([node('a', qty=2), node('b', qty=3), node('outside')],
                  edge('inside', 'a', 'b'), edge('external', 'outside', 'a'))
        self.limits.update(conservation=['qty'])
        collapse = dict(op='Collapse', mode='lossy_summary', key='batch', nodes=[ref('a'), ref('b')],
                        gc_policy='redirect', summary=node('gist', qty=5))
        out = self.apply(g, collapse)
        self.assertEqual(out['nodes'], [node('outside'), node('gist', qty=5)])
        self.assertEqual(out['edges'], [dict(edge('external', 'outside', 'gist'), gen=2)])
        self.assertTrue(out['dedup']['batch'])
        with self.assertRaisesRegex(ValueError, 'duplicate contribution'):
            self.apply(out, dict(collapse, nodes=[ref('gist')], summary=node('more', qty=5)))
        with self.assertRaisesRegex(ValueError, 'conservation'):
            self.apply(g, dict(collapse, summary=node('gist', qty=4)))
        with self.assertRaises(ValueError):
            self.apply(g, dict(collapse, gc_policy='reject'))
        with self.assertRaises(ValueError):
            self.apply(g, collapse, edge_types=dict(link=dict(lifecycle_protection='keep_alive')))
        reduced = self.apply(graph([node(k) for k in 'abc']), dict(collapse, mode='edge_reduction',
                             gc_policy='reject', nodes=[ref('c')], summary=edge('hint', 'a', 'b')))
        self.assertEqual(reduced['edges'], [edge('hint', 'a', 'b')])

    def test_verified_pack_reserves_generations(self):
        self.limits.update(max_unpacked_bytes=8192)
        g = sample_subgraph()
        g['nodes'][1]['attrs']['data'] = 'z' * 3000
        pack = dict(op='Collapse', mode='lossless_pack', nodes=[ref('n0', 3), ref('n1', 2)], stub=ref('n0', 3))
        unpack = dict(op='Expand', mode='verified_decompress', stub=ref('n0', 3))
        packed = self.apply(g, pack)
        self.assertEqual(len(packed['nodes']), 1)
        self.assertEqual(self.apply(packed, unpack), g)
        self.assertEqual(self.apply(g, pack, unpack), g)
        with self.assertRaises(ValueError):
            self.apply(g, dict(pack, nodes=[ref('n0', 3)]))
        with self.assertRaises(ValueError):
            self.apply(packed, dict(op='Destroy', nodes=[ref('n0', 3)]))
        with self.assertRaises(ValueError):
            self.apply(packed, unpack, max_unpacked_bytes=500)
        packed['nodes'][0]['packed']['unpacked_cid'] = canonical.digest(None)
        with self.assertRaises(ValueError):
            self.apply(packed, unpack)

    def test_reconstruction_is_accepted_local_and_marked(self):
        g = graph([node('stub'), node('near'), node('far')], edge('e', 'stub', 'near'))
        op = dict(op='Expand', mode='semantic_reconstruct', stub=ref('stub'), result='r')
        accepted = dict(scope=self.scope, type_version=1, stub=ref('stub'), context=[ref('stub'), ref('near')],
                        nodes=[node('hint', text='guess')], edges=[edge('new', 'near', 'hint')])
        out = self.apply(g, op, results={'r': accepted})
        self.assertTrue(out['nodes'][-1]['reconstructed'])
        self.assertTrue(out['edges'][-1]['reconstructed'])
        with self.assertRaises(ValueError):
            self.apply(g, op)
        with self.assertRaises(ValueError):
            self.apply(g, dict(op, result=accepted))
        for change in [dict(scope=ref('elsewhere')), dict(stub=ref('stub', 2)), dict(type_version=2),
                       dict(context=[ref('stub'), ref('far')]), dict(nodes=[node('hint', audit='forged')]),
                       dict(edges=[edge('new', 'far', 'hint')]), dict(nodes=[node('hint', reconstructed=False)])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.apply(g, op, results={'r': accepted | change})

    def test_noncontiguous_pack_preserves_array_order_and_shares_budget(self):
        g = graph([node('a', data='a' * 1500), node('b', data='b' * 1500), node('c'), node('d')],
                  edge('ac', 'a', 'c'), edge('bd', 'b', 'd'))
        pack = dict(op='Collapse', mode='lossless_pack', nodes=[ref('a'), ref('c')], stub=ref('c'))
        other = dict(pack, nodes=[ref('b'), ref('d')], stub=ref('d'))
        self.limits.update(max_unpacked_bytes=8192)
        packed = self.apply(g, pack)
        result = self.apply(packed, dict(op='Expand', mode='verified_decompress', stub=ref('c')))
        self.assertEqual(canonical.digest(result), canonical.digest(g))
        self.assertEqual(len(self.apply(g, pack, other)['nodes']), 2)
        with self.assertRaises(ValueError):
            self.apply(g, pack, other, max_unpacked_bytes=2500)
