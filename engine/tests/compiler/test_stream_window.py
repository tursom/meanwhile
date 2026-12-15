"""Test-only lazy producer for the homogeneous 2/1 speech ladder, capacities 0..5."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch
import unittest

from runtime import Runtime, metrics, projection
from runtime.runtime import _Batch, _record
from .test_window_slicing import WindowFixture, sliced_rank


def candidates(batch, bp, op, targets):
    for index in op['routes']:
        route = batch.runtime._routes[index]
        if route['target'] != op['scope']:
            raise ValueError('wrong scope')
        targets.add(_record(bp['slots'], route['inlet'])['projection'])
        source = route['source']
        plan, local = batch.runtime._plans[source], batch.state[source]
        spec = deepcopy(_record(plan['projections'], route['projection']))
        limits = spec['limits']
        limits['max_bytes'] = min(limits['max_bytes'], route['limits']['max_bytes'])
        limits['max_visited_nodes'] = min(limits['max_visited_nodes'], route['limits']['max_nodes'])
        yield spec, local['fields'], metrics.values(plan, local['metrics'], local['fields'])


def stream_sample(batch, sid, op):
    # Mirror _Batch.sample only for the verified speech fixture. No firing while producing.
    bp, local = batch.runtime._plans[sid], batch.state[sid]
    key = op['arbitration']
    arb = _record(bp['arbitrations'], key)
    values = metrics.values(bp, local['metrics'], local['fields'])
    if op['op'] != 'window' or arb['mode'] != 'single_focus_preempt' or values[arb['capacity_metric']] > 5:
        raise ValueError('outside test profile')
    batch.spend(len(op['routes']))
    targets = set()
    result = projection.window(bp, key, values, local['holdings'].get(key, 0), candidates(batch, bp, op, targets))
    if len(targets) != 1:
        raise ValueError('mixed receiving projections')
    local['holdings'][key] = result['held']
    accepted = result['samples']
    if result['focus']:
        accepted = [result['focus'], *accepted]
    trigger = dict(kind='frame', projection=targets.pop())
    for item in accepted:
        values = batch.fire(sid, trigger, values, frame=item['fields'])
    local['windows'][key] = result
    batch.events.append(dict(scope=sid, arbitration=key, result=result))


@contextmanager
def mode(name, width=4):
    if name == 'whole':
        yield
        return
    # Keep a third report for the one-unit downgrade when capacity is five.
    with patch.object(projection, '_rank', sliced_rank(width, keep=3, reuse_plan=name == 'reuse')):
        if name == 'sliced':
            yield
        elif name in ('stream', 'reuse'):
            with patch.object(_Batch, 'sample', stream_sample):
                yield
        else:
            raise ValueError(name)


class StreamingTest(WindowFixture, unittest.TestCase):
    def test_equivalent_commit_including_downgrade_and_empty_window(self):
        self.assemble(maximum=5)
        for capacity in range(6):
            for powers in (self.powers, tuple(range(8)), (0,) * 8):
                commands = self.commands(powers, capacity)
                baseline = self.execute(commands)
                for name in ('stream', 'reuse'):
                    for width in (1, 3, 4):
                        with self.subTest(capacity=capacity, powers=powers, width=width, mode=name), mode(name, width):
                            self.assertEqual(self.execute(commands), baseline)

    def test_ranking_starts_before_the_last_route_is_read(self):
        self.assemble()
        counts = []
        rank = projection._rank

        def observe(part, *args):
            counts.append(len(part))
            return rank(part, *args)

        def produce(*args):
            for i, item in enumerate(original(*args)):
                self.assertEqual(sum(counts), i // 3 * 3)
                yield item

        original = candidates
        with patch.object(projection, '_rank', observe), mode('stream', 3), \
                patch(__name__ + '.candidates', produce):
            self.execute(self.commands())
        self.assertEqual(counts, [3, 3, 2])

    def test_late_ambiguity_or_overrun_does_not_publish(self):
        for limit, powers in [(8, (1, 90, 80, 70, 60, 50, 40, 1)), (7, (*self.powers[:-1], 0))]:
            self.assemble(limit)
            for name in ('stream', 'reuse'):
                rt = Runtime(self.ir, lambda: self.access)
                before = deepcopy(rt._state)
                with mode(name, 3), self.assertRaisesRegex(ValueError, 'projection window'):
                    rt.commit(self.commands(powers), expected_revision=0)
                self.assertEqual(rt._state, before)
                self.assertEqual(rt.revision, 0)

    def test_revocation_during_production_includes_losing_routes(self):
        self.assemble()
        rt = Runtime(self.ir, lambda: self.access)
        route = self.ir['meta_topology']['routes'][0]
        pair = route['out_grant'], route['in_grant']
        original = candidates

        def revoke(*args):
            for i, item in enumerate(original(*args)):
                if i == 4:
                    self.access = replace(self.access, routes=self.access.routes - {pair})
                yield item

        with mode('stream'), patch(__name__ + '.candidates', revoke), self.assertRaises(PermissionError):
            rt.commit(self.commands(), expected_revision=0)
        self.assertEqual(rt.revision, 0)
        self.assertEqual(self.heard(rt.view(self.ear)), [])

    def test_reuse_separates_distinct_limits_and_counts_nonadjacent_visits(self):
        self.assemble(route_limits=(4, 4, 5, 5, 4, 4, 5, 5))
        expected = self.execute(self.commands())
        with mode('reuse', 3):
            self.assertEqual(self.execute(self.commands()), expected)
        self.assemble(route_limits=(3, 3, 5, 5, 3, 3, 5, 5))
        for name in ('whole', 'reuse'):
            with mode(name, 3), self.assertRaisesRegex(ValueError, 'projection window'):
                self.execute(self.commands())
