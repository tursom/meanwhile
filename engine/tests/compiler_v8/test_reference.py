"""Behavioral vectors for V8_DRAFT section 5, using local IR records only."""

from compression import zstd
from copy import deepcopy
from hashlib import sha256
import unittest

from compiler_v8 import canonical
from .reference import coexist_conflict, latch, multi_slot, pack, project, share, single_focus, unpack


def sample_subgraph():
    a, b = dict(id='n0', gen=3), dict(id='n1', gen=2)
    return dict(scope=dict(id='s0', gen=4), type_version=1,
                nodes=[dict(a, type='t0', attrs={'label': '\u91c7\u6837', 'value': 42}),
                       dict(b, type='t0', attrs={'ready': False})],
                edges=[dict(id='e0', gen=5, type='t1', source=a, target=b, attrs={'weight': 7})],
                anchors={'m0': 360}, dedup={'event1': 'seen'}, boundary=[])


class MachineTest(unittest.TestCase):
    def test_latch(self):
        trigger = dict(kind='hysteresis', metric='m1', start_above=90, stop_below=75)
        active, states = False, []
        for usage in (90, 91, 75, 74):
            active = latch(trigger, active, usage)
            states.append(active)
        self.assertEqual(states, [False, True, True, False])
        for state in (False, True):
            for value in (75, 80, 90):
                self.assertIs(latch(trigger, state, value), state)
        self.assertTrue(latch(dict(trigger, start_above=88), False, 89))

    def test_share(self):
        self.assertEqual(share(10, [2, 1]), [7, 3])
        self.assertEqual(share(10, [1, 2]), [3, 7])
        self.assertEqual(share(1, [2**60, 2**60 + 1]), [0, 1])
        self.assertEqual(share(10, [0, 0], minimums=[1, 2]), [1, 2])
        self.assertEqual(share(10, [0, 2, 1], minimums=[1, 0, 0]), [1, 6, 3])
        self.assertEqual(share(10, [8, 2, 1], demands=[2, 10, 10]), [2, 5, 3])
        self.assertEqual(share(10, [2, 1], demands=[1, 3]), [1, 3])
        self.assertEqual(sorted(share(5, [1, 1, 1])), [1, 2, 2])
        self.assertEqual(share(10, []), [])
        for weights in ([-1], [True], [0.5]):
            with self.assertRaises(ValueError):
                share(1, weights)
        with self.assertRaises(ValueError):
            share(1, [1, 2], minimums=[1, 1])


class PackTest(unittest.TestCase):
    def setUp(self):
        self.graph = sample_subgraph()
        self.collapse = dict(id='x0', op='Collapse', selector='q0', mode='lossless_pack',
                             policy=dict(codec='zstd', digest='sha256', digest_field='unpacked_cid'),
                             conservation=[], limits=dict(max_nodes=4, max_bytes=1024, max_unpacked_bytes=4096))
        self.expand = dict(self.collapse, id='x1', op='Expand', mode='verified_decompress')

    def test_zstd_roundtrip(self):
        original = deepcopy(self.graph)
        blob = pack(self.collapse, self.graph)
        raw = canonical.canonical_bytes(original)
        self.assertEqual(zstd.decompress(blob['data']), raw)
        self.assertEqual(blob['unpacked_cid'], canonical.digest(original))
        self.assertEqual((blob['packed_bytes'], blob['unpacked_bytes']), (len(blob['data']), len(raw)))
        self.assertEqual(pack(self.collapse, dict(reversed(list(self.graph.items())))), blob)
        self.assertEqual(self.graph, original)
        self.graph['scope']['gen'] += 1
        restored = unpack(self.expand, blob, scope=original['scope'], type_version=1)
        self.assertEqual(restored, original)
        restored['edges'].clear()
        self.assertEqual(unpack(self.expand, blob), original)

    def test_reject_boundary_and_bad_generations(self):
        for dependency in ('external', 'pending_rule', 'managed', 'protected'):
            with self.subTest(dependency=dependency), self.assertRaises(ValueError):
                pack(self.collapse, dict(self.graph, boundary=[dependency]))
        for endpoint in (dict(id='n9', gen=2), dict(id='n1', gen=1),
                         dict(id='n1', gen=2, scope='s1')):
            self.graph['edges'][0]['target'] = endpoint
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                pack(self.collapse, self.graph)
        graph = sample_subgraph()
        graph['nodes'].append(dict(graph['nodes'][0], gen=7))
        with self.assertRaises(ValueError):
            pack(self.collapse, graph)

    def test_corruption_is_atomic(self):
        blob = pack(self.collapse, self.graph)
        data = blob['data']
        frames = [data[:-1], data + data, data + b'!', data[:-1] + bytes([data[-1] ^ 1])]
        changes = [dict(data=f, packed_bytes=len(f)) for f in frames]
        changes += [dict(unpacked_cid=canonical.digest(None)), dict(packed_bytes=len(data) + 1),
                    dict(unpacked_bytes=blob['unpacked_bytes'] + 1), dict(level=1), dict(type_version=2),
                    dict(scope=dict(id='s0', gen=5)), dict(selector='q1')]
        for i, change in enumerate(changes):
            damaged = blob | change
            before = deepcopy(damaged)
            with self.subTest(case=i), self.assertRaises(ValueError):
                unpack(self.expand, damaged)
            self.assertEqual(damaged, before)
        for expected in (dict(scope=dict(id='s1', gen=4)), dict(type_version=2)):
            with self.assertRaises(ValueError):
                unpack(self.expand, blob, **expected)
        self.assertEqual(unpack(self.expand, blob), self.graph)

    def test_digest_is_not_proof_of_canonical_encoding_or_closure(self):
        blob = pack(self.collapse, self.graph)
        invalid = deepcopy(self.graph)
        invalid['edges'][0]['source']['gen'] += 1
        for raw in (canonical.canonical_bytes(invalid), b' ' + canonical.canonical_bytes(self.graph)):
            data = zstd.compress(raw, options={zstd.CompressionParameter.compression_level: 3,
                                               zstd.CompressionParameter.checksum_flag: 1})
            forged = dict(blob, data=data, packed_bytes=len(data), unpacked_bytes=len(raw),
                          unpacked_cid='sha256:' + sha256(raw).hexdigest())
            with self.assertRaises(ValueError):
                unpack(self.expand, forged)

    def test_limits_at_both_ends(self):
        blob = pack(self.collapse, self.graph)
        exact = dict(max_nodes=2, max_bytes=blob['packed_bytes'], max_unpacked_bytes=blob['unpacked_bytes'])
        self.assertEqual(pack(dict(self.collapse, limits=exact), self.graph), blob)
        self.assertEqual(unpack(dict(self.expand, limits=exact), blob), self.graph)
        for name, size in exact.items():
            limits = exact | {name: size - 1}
            with self.subTest(pack=name), self.assertRaises(ValueError):
                pack(dict(self.collapse, limits=limits), self.graph)
            with self.subTest(unpack=name), self.assertRaises(ValueError):
                unpack(dict(self.expand, limits=limits), blob)
        # Both the header and the declared expansion budget can understate real output.
        data = zstd.compress(b'x' * 200_000)
        with self.assertRaises(ValueError):
            unpack(self.expand, dict(blob, data=data, packed_bytes=len(data)))


class CompetitionTest(unittest.TestCase):
    def setUp(self):
        self.proj = dict(id='p0', input='frame', output='frame', eligibility_ast={'field': 'f0'},
                         levels=[dict(id='l0', cost=40, fields=['f1', 'f2', 'f3']),
                                 dict(id='l1', cost=12, fields=['f1', 'f2'])],
                         limits=dict(max_hops=2, max_visited_nodes=20, max_bytes=256))
        score = dict(op='clamp', args=[dict(op='add', args=[{'field': 'f1'}, {'field': 'f2'}]), 0, 100])
        self.single = dict(id='a0', mode='single_focus_preempt', capacity_metric='m1', score_ast=score,
                           policy=dict(preempt_threshold=65, release_to=25, request=75),
                           tie_breaker='permitted_features')
        self.multi = dict(self.single, mode='multi_slot_preempt', policy=dict(preempt_threshold=65))
        self.visual = dict(f0=True, f1=28, f2=15, f3=4, origin='unidentified')
        self.sound = dict(f0=True, f1=88, f2=85, f3=1, origin='hidden')

    def test_peripheral_and_focus(self):
        result = single_focus(self.single, self.proj, 100, 82, [self.visual])
        sample = dict(score=43, cost=12, level='l1', fields=dict(f1=28, f2=15))
        self.assertEqual(result, dict(held=82, free=6, samples=[sample], focus=None))
        self.assertEqual(single_focus(self.single, self.proj, 100, 89, [self.visual])['samples'], [])
        result = single_focus(self.single, self.proj, 100, 82, [self.sound])
        focus = dict(score=100, cost=75, level='l0', fields=dict(f1=88, f2=85, f3=1))
        self.assertEqual(result, dict(held=25, focus=focus, free=0, samples=[]))

    def test_single_threshold_rollback_and_no_second_claim(self):
        frame = dict(self.visual, f1=50)
        self.assertEqual(single_focus(self.single, self.proj, 100, 82, [frame])['focus']['score'], 65)
        failed = single_focus(self.single, self.proj, 99, 82, [frame])
        self.assertEqual((failed['held'], failed['focus'], failed['free']), (82, None, 5))
        arb = dict(self.single, policy=dict(preempt_threshold=65, release_to=10, request=40))
        result = single_focus(arb, self.proj, 100, 82, [frame, self.sound])
        self.assertEqual(result['focus']['score'], 100)
        self.assertEqual([s['score'] for s in result['samples']], [65])
        self.assertEqual(result['free'], 10)
        other = dict(self.sound, f1=89)
        self.assertEqual(single_focus(arb, self.proj, 100, 82, [other, self.sound]),
                         single_focus(arb, self.proj, 100, 82, [self.sound, other]))

    def test_authorized_level_before_scoring(self):
        self.assertIsNone(project(self.proj, {'f0': False}, 'l0'))
        self.assertEqual(project(self.proj, self.visual, 'l1'), {'f1': 28, 'f2': 15})
        self.assertEqual(project(self.proj, self.visual, 'l0'), {'f1': 28, 'f2': 15, 'f3': 4})
        rejected = (self.proj, dict(self.sound, f0=False), 'l0')
        public = (self.proj, self.visual, 'l1')
        changed = (self.proj, dict(self.visual, origin='new', f3=999), 'l1')
        result = multi_slot(self.multi, 12, [], [public])
        self.assertEqual(result, multi_slot(self.multi, 12, [], [rejected, changed, public]))
        self.assertEqual(result['accepted'], [dict(score=43, level='l1', cost=12, fields={'f1': 28, 'f2': 15})])
        for metrics in (None, {'f3': 999}):
            with self.assertRaises(ValueError):
                multi_slot(dict(self.multi, score_ast={'field': 'f3'}), 12, [], [public], metrics=metrics)

    def test_two_departments_with_different_clearance(self):
        authorized = (self.proj, self.sound, 'l0')
        public = (self.proj, self.visual, 'l1')
        score = dict(op='add', args=[{'metric': 'm0'}, {'field': 'f1'}])
        arb = dict(self.multi, score_ast=score)
        result = multi_slot(arb, 52, [], [public, authorized], metrics={'m0': 2})
        self.assertEqual(result['free'], 0)
        self.assertEqual(result['accepted'], [
            dict(score=90, cost=40, level='l0', fields=dict(f1=88, f2=85, f3=1)),
            dict(score=30, cost=12, level='l1', fields=dict(f1=28, f2=15)),
        ])
        limited = multi_slot(arb, 40, [], [public, authorized], metrics={'m0': 2})
        self.assertEqual(limited['accepted'], result['accepted'][:1])

    def test_multi_releases_weakest_first_and_uses_priority_not_arrival(self):
        held = [dict(score=p, cost=12, preemptible=True) for p in (60, 10, 20)]
        weak = (self.proj, self.visual, 'l1')
        mid = (self.proj, dict(self.visual, f1=50), 'l1')
        strong = (self.proj, self.sound, 'l1')
        result = multi_slot(self.multi, 36, held, [weak, mid, strong])
        self.assertEqual(result, multi_slot(self.multi, 36, held[::-1], [strong, weak, mid]))
        self.assertEqual(result['held'], [held[0]])
        self.assertEqual([r['score'] for r in result['accepted']], [100, 65])
        self.assertEqual(result['free'], 0)
        self.assertEqual(len(held), 3)

    def test_multi_all_or_nothing_then_continue(self):
        held = [dict(score=1, cost=10, preemptible=False), dict(score=5, cost=10, preemptible=True),
                dict(score=15, cost=10, preemptible=True), dict(score=99, cost=10, preemptible=True)]
        big = (self.proj, self.sound, 'l0')
        small = (self.proj, dict(self.visual, f1=55), 'l1')
        self.assertEqual(multi_slot(self.multi, 40, held, [big]), dict(held=held, accepted=[], free=0))
        result = multi_slot(self.multi, 40, held, [small, big])
        self.assertEqual(result['held'], [held[0], held[3]])
        self.assertEqual([r['score'] for r in result['accepted']], [70])
        self.assertEqual(result['free'], 8)
        self.assertEqual(sum(s['cost'] for s in result['held'] + result['accepted']), 32)


class ConflictTest(unittest.TestCase):
    def setUp(self):
        self.merge = dict(id='x0', op='Merge', selector='q0', conservation=[],
                          policy=dict(mode='coexist_conflict', edge_type='t2'),
                          limits=dict(max_nodes=4, max_bytes=1024))
        self.a = dict(id='a', source='person', target='north', evidence={'department': 'one'},
                      valid_span=dict(metric='m0', start=1, end=5))
        self.b = dict(id='b', source='person', target='south', evidence={'department': 'two'},
                      valid_span=dict(metric='m0', start=5, end=None))

    def test_closed_intersection_preserves_both_sources(self):
        result = coexist_conflict(self.merge, [self.b, self.a, self.b])
        self.assertEqual(result, coexist_conflict(self.merge, [self.a, self.b]))
        self.assertEqual(result['assertions'], [self.a, self.b])
        self.assertEqual(result['conflicts'], [dict(type='t2', pair=['a', 'b'],
                                                   valid_span=dict(metric='m0', start=5, end=5))])
        result['assertions'][0]['evidence'].clear()
        self.assertEqual(self.a['evidence'], {'department': 'one'})
        self.a['valid_span']['end'] = None
        overlap = coexist_conflict(self.merge, [self.a, self.b])['conflicts'][0]
        self.assertEqual(overlap['valid_span'], self.b['valid_span'])

    def test_nonconflicts_and_invalid_replays(self):
        for claim in (dict(self.b, source='other'), dict(self.b, target='north'),
                      dict(self.b, valid_span=dict(metric='m0', start=6, end=None))):
            self.assertEqual(coexist_conflict(self.merge, [self.a, claim])['conflicts'], [])
        for claim in (dict(self.b, id='a'), dict(self.b, valid_span=dict(metric='m1', start=1, end=2)),
                      dict(self.b, valid_span=dict(metric='m0', start=2, end=1))):
            with self.assertRaises(ValueError):
                coexist_conflict(self.merge, [self.a, claim])
