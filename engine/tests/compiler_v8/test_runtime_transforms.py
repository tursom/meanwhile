"""Level 0 transform vectors at the runtime's JSON selection boundary."""

from base64 import b64decode
from copy import deepcopy
import unittest

from compiler_v8 import canonical
from runtime_v8 import transforms
from . import reference
from .test_reference import sample_subgraph


class TransformTest(unittest.TestCase):
    def setUp(self):
        self.scope = dict(id='s1', gen=2)
        self.graph = dict(sample_subgraph(), scope=self.scope.copy())
        self.graph['nodes'][0]['attrs']['payload'] = 'sample' * 500
        self.pack = dict(id='x0', op='Collapse', mode='lossless_pack', selector='q0',
                         conservation=[], limits=dict(max_nodes=2, max_bytes=1024, max_unpacked_bytes=4096),
                         policy=dict(codec='zstd', digest='sha256', digest_field='unpacked_cid'))
        self.unpack = dict(self.pack, id='x1', op='Expand', mode='verified_decompress')
        self.gist = dict(id='x2', op='Collapse', mode='lossy_summary', selector='q1',
                         conservation=[], limits=dict(max_nodes=1, max_bytes=1024), policy=dict(target_type='t1'))
        self.reduce = dict(self.gist, id='x3', mode='edge_reduction', policy=dict(target_type='t2'))
        self.merge = dict(id='x4', op='Merge', selector='q2', conservation=[],
                          limits=dict(max_nodes=3, max_bytes=2048),
                          policy=dict(mode='coexist_conflict', edge_type='t3'))

    def apply(self, transform, selection):
        before = deepcopy((transform, selection, self.scope))
        try:
            result = transforms.apply(transform, selection, scope=self.scope)
        finally:
            self.assertEqual((transform, selection, self.scope), before)
        self.assertIsNot(result, selection)
        self.assertEqual(canonical.loads(canonical.canonical_bytes(result)), result)
        return result

    def test_reference_reexports(self):
        for key in ('pack', 'unpack', 'coexist_conflict'):
            self.assertIs(getattr(reference, key), getattr(transforms, key))

    def test_persist_and_expand(self):
        source = {'graph': self.graph}
        packed = self.apply(self.pack, source)
        self.assertLess(len(canonical.canonical_bytes(packed)), len(canonical.canonical_bytes(source)))
        blob = packed['blob']
        frame = b64decode(blob['data'], validate=True)
        self.assertEqual(dict(blob, data=frame), transforms.pack(self.pack, self.graph))
        persisted = canonical.loads(canonical.canonical_bytes(packed))
        restored = self.apply(self.unpack, persisted)
        self.assertEqual(restored, source)
        restored['graph']['edges'].clear()
        self.assertEqual(self.apply(self.unpack, persisted), source)
        blob['scope'].clear()
        self.assertEqual(self.graph['scope'], self.scope)

    def test_no_gain_returns_independent_graph_after_validation(self):
        graph = dict(sample_subgraph(), scope=self.scope)
        result = self.apply(self.pack, {'graph': graph})
        self.assertEqual(result, {'graph': graph})
        result['graph']['nodes'].clear()
        self.assertEqual(len(graph['nodes']), 2)
        with self.assertRaises(ValueError):
            self.apply(self.pack, {'graph': dict(graph, boundary=['pending_rule'])})

    def test_scope_and_generation_on_both_sides(self):
        source = {'graph': self.graph}
        packed = self.apply(self.pack, source)
        for scope in (dict(id='s2', gen=2), dict(id='s1', gen=1), dict(id='s1', gen=True), None):
            for transform, selection in ((self.pack, source), (self.unpack, packed)):
                with self.subTest(scope=scope, op=transform['op']), self.assertRaises(ValueError):
                    transforms.apply(transform, selection, scope=scope)
        forged = dict(packed['blob'], scope=dict(id='s1', gen=3))
        with self.assertRaises(ValueError):
            transforms.apply(self.unpack, {'blob': forged}, scope=forged['scope'])

    def test_frame_limits_and_corruption(self):
        source = {'graph': self.graph}
        packed = self.apply(self.pack, source)
        blob = packed['blob']
        exact = dict(max_nodes=2, max_bytes=blob['packed_bytes'], max_unpacked_bytes=blob['unpacked_bytes'])
        for transform, selection, expected in ((self.pack, source, packed), (self.unpack, packed, source)):
            self.assertEqual(self.apply(dict(transform, limits=exact), selection), expected)
            for key, n in exact.items():
                with self.subTest(op=transform['op'], limit=key), self.assertRaises(ValueError):
                    self.apply(dict(transform, limits=exact | {key: n - 1}), selection)
        for data in ('?' + blob['data'][1:], blob['data'][:-1], 'AAAA' + blob['data'][4:],
                     b64decode(blob['data']), None):
            with self.assertRaises(ValueError):
                self.apply(self.unpack, {'blob': dict(blob, data=data)})
        self.assertEqual(self.apply(self.unpack, packed), source)

    def test_reductions_only_forget_and_are_idempotent(self):
        for edge in ('brief', {'labels': ['one', 'two'], 'score': 4}):
            source = dict(details=[{'raw': [True, None, 3]}], summary='gist', edge=edge)
            gist = self.apply(self.gist, source)
            self.assertEqual(gist, dict(summary='gist', edge=edge))
            self.assertEqual(self.apply(self.gist, gist), gist)
            reduced = self.apply(self.reduce, gist)
            self.assertEqual(reduced, dict(edge=edge))
            for transform in (self.gist, self.reduce):
                self.assertEqual(self.apply(transform, reduced), reduced)
            if type(edge) is dict:
                reduced['edge']['labels'].clear()
                self.assertEqual(gist['edge']['labels'], ['one', 'two'])
                self.assertEqual(edge['labels'], ['one', 'two'])

    def test_bad_reductions(self):
        source = dict(details=None, summary='text', edge='hint')
        for bad in (dict(summary='text'), dict(details=[], edge='x'), dict(source, summary=1),
                    dict(source, extra=True), dict(source, details=1.2), dict(edge=None),
                    dict(edge={'items': [self.scope]}), dict(edge={'ref': 'n1'}),
                    dict(edge={'hidden': {'scope_id': 's2'}}), dict(edge='\u91c7' * 400)):
            for transform in (self.gist, self.reduce):
                with self.subTest(op=transform['mode'], bad=bad), self.assertRaises(ValueError):
                    self.apply(transform, bad)

    def test_sorted_conflicts_with_exact_output_budget(self):
        claims = [dict(id=k, source='p', target=k, evidence={'text': k},
                       valid_span=dict(metric='m0', start=i, end=None)) for i, k in enumerate('abc')]
        selection = {'assertions': [claims[2], claims[0], claims[1], claims[0]]}
        result = self.apply(self.merge, selection)
        self.assertEqual(result['assertions'], claims)
        self.assertEqual([c['pair'] for c in result['conflicts']], [['a', 'b'], ['a', 'c'], ['b', 'c']])
        size = len(canonical.canonical_bytes(result))
        exact = dict(max_nodes=3, max_bytes=size)
        self.assertEqual(self.apply(dict(self.merge, limits=exact), selection), result)
        for limits in (dict(exact, max_nodes=2), dict(exact, max_bytes=size - 1)):
            with self.assertRaises(ValueError):
                self.apply(dict(self.merge, limits=limits), selection)
        result['assertions'][0]['evidence'].clear()
        self.assertEqual(claims[0]['evidence'], {'text': 'a'})

    def test_merge_rejects_explicit_foreign_bindings(self):
        claim = dict(id='a', source='p', target='t', evidence={}, valid_span=dict(metric='m0', start=1, end=3))
        foreign = dict(scope=dict(id='s2', gen=1), id='p', gen=1)
        for bad in (dict(claim, source=foreign), dict(claim, evidence={'nested': [foreign]})):
            with self.assertRaises(ValueError):
                self.apply(self.merge, {'assertions': [bad]})

    def test_reject_unsupported_modes_and_mixed_selections(self):
        for transform, selection in (
                (dict(self.gist, op='Expand', mode='semantic_reconstruct'), {'edge': 'x'}),
                (dict(self.merge, policy=dict(mode='history_preserving_supersede', edge_type='t3')),
                 {'assertions': []}),
                (dict(self.gist, conservation=['managed']), {'edge': 'x'}),
                (self.merge, {'assertions': [], 'extra': 1}),
                (self.pack, {'graph': self.graph, 'edge': 'x'}),
                (self.unpack, {'edge': 'x'})):
            with self.subTest(op=transform['op']), self.assertRaises(ValueError):
                self.apply(transform, selection)
