"""Compare physical rank slices with one logical window. Test profile only."""

from collections import Counter
from dataclasses import replace
from heapq import merge
from itertools import batched, islice
from operator import itemgetter
from unittest.mock import patch
import unittest

from compiler import canonical, schema
from runtime import Access, Runtime, projection

from .test_compilation import DATA, approve, compile_fixture


def sliced_rank(width, keep=2, *, reuse_plan=False):
    reference = projection._rank

    def rank(candidates, slots, score_ast, values):
        # Speech costs 2/1 with focus cost 2. Keep ceil(max capacity / 2) reports.
        # Losing text ties still invalidate the window.
        count = 0
        previous = None
        visits, seen, best = Counter(), set(), []
        for part in batched(candidates, width):
            count += len(part)
            if count > canonical.MAX_NODES:
                raise ValueError('candidate budget')
            for spec, _, _ in part:
                # Only verified, immutable specs; compare the effective route limits too.
                if not reuse_plan or previous != spec:
                    plan = canonical.canonical_bytes(spec)
                    previous = spec
                visits[plan] += 1
                if visits[plan] > spec['limits']['max_visited_nodes']:
                    raise ValueError('projection visit limit')
            ranked = reference(list(part), slots, score_ast, values)
            for key, _, _ in ranked:
                if key in seen:
                    raise ValueError('ambiguous frame text order')
                seen.add(key)
            best = list(islice(merge(best, ranked, key=itemgetter(0)), keep))
        return best

    return rank


class WindowFixture:
    powers = (20, 90, 50, 30, 80, 10, 40, 95)

    def assemble(self, visit_limit=8, maximum=4, route_limits=None):
        package = schema.load_package((DATA / 'speech.yaml').read_bytes())
        package['metrics'][0].update(initial=maximum, max=maximum)
        if visit_limit > 20:
            package['projections'][0]['limits'] = dict(max_hops=2, max_visited_nodes=visit_limit, max_bytes=8192)
        requests = package['presets']['listener']['capability_requests']
        assembly = dict(api_version='story.assembly/1', story=dict(id='crowd', version='1.0.0'),
                        imports=[dict(package='speech', version='1.0.0')], world_scopes=[],
                        entities=[dict(id='ear', preset='speech.listener')], wiring=[])
        for i in range(len(self.powers)):
            name = f'voice{i}'
            if i:
                requests.append(dict(requests[0], slot=f'ear{i}'))
            assembly['world_scopes'].append(dict(id=name, kind='speech.Source'))
            assembly['wiring'].append(dict(channel='speech.sound', from_scope=name,
                to_entity_slots=['ear.' + requests[i]['slot']], out_policy='speech.hearing',
                valid_while_edge='speech.Nearby', constraints=dict(max_depth=1,
                                                                   max_nodes=route_limits[i] if route_limits else visit_limit,
                                                                   max_bytes=512, allow_cycle=False)))
        self.ir, report = compile_fixture(assembly, [package], levels=frozenset())
        meta, ear = self.ir['meta_topology'], report['instances']['ear']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.access = Access(approve(self.ir), refs, refs, pairs)
        self.ear, self.fields = ear['scope'], ear['slots']
        self.capacity = ear['metrics']['bandwidth']
        self.sources = [r['source'] for r in meta['routes']]

    def assign(self, i, power):
        return dict(op='assign', scope=self.sources[i], fields={self.fields['loudness']: power,
                                                               self.fields['words']: f'voice {i}'})

    def window(self, routes):
        return dict(op='window', scope=self.ear, arbitration='a0', routes=list(routes))

    def commands(self, powers=None, capacity=4):
        return [dict(op='gauge', scope=self.ear, metric=self.capacity, value=capacity),
                *(self.assign(i, p) for i, p in enumerate(self.powers if powers is None else powers)),
                self.window(range(len(self.sources)))]

    def execute(self, commands):
        rt = Runtime(self.ir, lambda: self.access)
        result = rt.commit(commands, expected_revision=0)
        return result, rt.view(self.ear), [rt.view(s) for s in self.sources]

    def heard(self, view):
        return [row['result'][self.fields['loudness']]
                for row in view.get('journals', {}).get(self.fields['quotes'], [])]


class WindowSlicingTest(WindowFixture, unittest.TestCase):
    def test_reopening_competition_resets_capacity_even_within_one_commit(self):
        self.assemble()
        commands = self.commands()
        _, whole, _ = self.execute(commands)
        _, split, _ = self.execute(commands[:-1] + [self.window(part) for part in batched(range(8), 2)])
        self.assertEqual(self.heard(whole), [95, 90])
        self.assertEqual(self.heard(split), [90, 20, 50, 30, 80, 10, 95, 40])
        self.assertNotEqual(whole['fields'], split['fields'])

    def test_delayed_settlement_matches_full_receipt_and_states(self):
        self.assemble()
        for capacity in range(5):
            for powers in (self.powers, tuple(reversed(self.powers)), tuple(range(8)), (0,) * 8):
                commands = self.commands(powers, capacity)
                baseline = self.execute(commands)
                for width in (1, 2, 3, 5):
                    with self.subTest(capacity=capacity, powers=powers, width=width):
                        with patch.object(projection, '_rank', sliced_rank(width)):
                            self.assertEqual(self.execute(commands), baseline)

    def test_fixed_shortlist_can_lose_a_downgraded_report_without_changing_quotes(self):
        self.assemble(maximum=5)
        commands = self.commands(capacity=5)
        _, whole, _ = self.execute(commands)
        # Deliberately reuse the four-unit profile outside its valid range.
        with patch.object(projection, '_rank', sliced_rank(2)):
            _, short, _ = self.execute(commands)
        self.assertEqual(self.heard(whole), self.heard(short))
        self.assertEqual(whole['windows']['a0']['samples'][-1]['fields'], {self.fields['loudness']: 80})
        self.assertEqual(whole['windows']['a0']['free'], 0)
        self.assertEqual(short['windows']['a0']['free'], 1)

    def test_revoking_a_losing_route_before_publication_aborts_the_whole_batch(self):
        self.assemble()
        rt = Runtime(self.ir, lambda: self.access)
        rank = sliced_rank(2)
        losing = self.ir['meta_topology']['routes'][0]
        pair = losing['out_grant'], losing['in_grant']

        def revoked(*args):
            winners = rank(*args)
            self.access = replace(self.access, routes=self.access.routes - {pair})
            return winners

        with patch.object(projection, '_rank', revoked), self.assertRaises(PermissionError):
            rt.commit(self.commands(), expected_revision=0)
        self.assertEqual(rt.revision, 0)
        self.assertEqual(self.heard(rt.view(self.ear)), [])

    def check_rejected(self, powers):
        for rank in (projection._rank, sliced_rank(2), sliced_rank(3)):
            rt = Runtime(self.ir, lambda: self.access)
            before = [rt.view(s) for s in [self.ear, *self.sources]]
            with patch.object(projection, '_rank', rank), self.assertRaisesRegex(ValueError, 'projection window'):
                rt.commit(self.commands(powers), expected_revision=0)
            self.assertEqual(rt.revision, 0)
            self.assertEqual([rt.view(s) for s in [self.ear, *self.sources]], before)

    def test_ambiguous_losers_across_slices_still_reject(self):
        self.assemble()
        self.check_rejected((1, 90, 80, 70, 60, 50, 40, 1))

    def test_ineligible_last_source_still_exhausts_cumulative_visits(self):
        self.assemble(visit_limit=7)
        self.check_rejected((*self.powers[:-1], 0))

    def test_two_sampling_points_cannot_read_one_final_snapshot(self):
        self.assemble()
        first, last = self.assign(0, 20), self.assign(0, 90)
        sample = self.window([0])
        _, correct, sources = self.execute([first, sample, last, sample])
        _, late, same_sources = self.execute([first, last, sample, sample])
        self.assertEqual(sources, same_sources)
        self.assertEqual(correct['windows'], late['windows'])
        self.assertEqual(correct['fields'], late['fields'])
        self.assertEqual(self.heard(correct), [20, 90])
        self.assertEqual(self.heard(late), [90, 90])

    def test_failed_last_window_undoes_earlier_effects_only_in_shared_transaction(self):
        self.assemble()
        first = [self.assign(0, 50), self.window([0])]
        last = [self.assign(1, 50), self.window([0, 1])]
        rt = Runtime(self.ir, lambda: self.access)
        with self.assertRaisesRegex(ValueError, 'projection window'):
            rt.commit(first + last, expected_revision=0)
        self.assertEqual(self.heard(rt.view(self.ear)), [])
        rt.commit(first, expected_revision=0)
        with self.assertRaisesRegex(ValueError, 'projection window'):
            rt.commit(last, expected_revision=1)
        self.assertEqual(self.heard(rt.view(self.ear)), [50])
