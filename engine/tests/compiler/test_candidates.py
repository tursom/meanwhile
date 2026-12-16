"""Two domains, one read-only choice window; the domain owns receipt identity."""

from copy import deepcopy
from itertools import permutations
import unittest

from compiler import canonical
from compiler.candidates import CandidatePlan
from runtime import candidates
from .lifecycle_reference import Meter, Reading, Withdraw


METER = dict(
    max_frames=8,
    slots=[dict(id='station', kind='FrameText', max_utf8_bytes=32),
           dict(id='available', kind='Boolean'), dict(id='peak', kind='Integer', min=0, max=1000),
           dict(id='total', kind='Integer', min=0, max=10000)],
    rules=[dict(kind='check_peak', when='available and peak > 10', score='peak - 10', priority=2,
                emit=['station'], basis=['peak']),
           dict(kind='check_load', when='total > 20', score='total - 20', priority=1,
                emit=['station'], basis=['total']),
           dict(kind='resample', when='not available', score=1, priority=1,
                emit=['station'], basis=['available'])])


def frame(meter, name='north'):
    row = meter.view(0)
    return dict(station=name, total=row['total'], available=row['peak_available'],
                peak=row['peak'] if row['peak_available'] else 0)


class CandidateTest(unittest.TestCase):
    def setUp(self):
        self.plan = CandidatePlan(**METER)
        self.meter = Meter(retain_histogram=False).step([
            Reading('private0', 0, 14), Reading('private1', 0, 10)], drop_details=True)

    def select(self, rows, limit=1):
        return candidates.select(self.plan, rows, complete=True, limit=limit)

    def test_same_score_uses_priority_then_changed_score_wins(self):
        before = self.select([frame(self.meter)])
        self.assertEqual(before, dict(complete=True, truncated=True, rows=[dict(
            kind='check_peak', fields={'station': 'north'}, basis={'peak': 14}, count=1)]))
        self.assertNotIn('private', str(before))
        after = self.meter.step([Reading('private2', 0, 3)])
        result = self.select([frame(after)], 2)
        self.assertEqual([r['kind'] for r in result['rows']], ['check_load', 'check_peak'])
        self.assertFalse(result['truncated'])
        self.assertEqual(self.select([frame(self.meter)]), before)

    def test_retracted_peak_requires_new_evidence(self):
        withdrawn = self.meter.step([Withdraw('private0')])
        self.assertFalse(withdrawn.view(0)['peak_available'])
        row, = self.select([frame(withdrawn)])['rows']
        self.assertEqual(row, dict(kind='resample', fields={'station': 'north'},
                                   basis={'available': False}, count=1))
        self.assertEqual(self.select([]), dict(rows=[], complete=True, truncated=False))

    def test_equivalent_inputs_merge_without_picking_a_hidden_identity(self):
        rows = [frame(self.meter, name) for name in ('west', 'east', 'east')]
        original = deepcopy(rows)
        expected = self.select(rows, 2)
        for order in permutations(rows):
            self.assertEqual(self.select(list(order), 2), expected)
        self.assertTrue(expected['truncated'])
        winner, = expected['rows']
        self.assertEqual((winner['fields'], winner['count']), ({'station': 'east'}, 2))
        self.assertEqual(self.select(rows, 1)['rows'][0]['count'], 1)
        self.assertEqual(rows, original)

    def test_reject_unverified_declarations_even_on_empty_source(self):
        for change in (dict(when='station'), dict(score='available'), dict(score='peak / 2'),
                       dict(score=f'peak + {canonical.MAX_INT}'), dict(when='peer.private > 0'),
                       dict(emit=['origin']), dict(basis=['station', 'station']), dict(priority=True),
                       dict(action='write'), dict(kind='check_load')):
            spec = deepcopy(METER)
            spec['rules'][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                CandidatePlan(**spec)

    def test_never_rank_partial_unknown_or_unapproved_inputs(self):
        valid = frame(self.meter)
        with self.assertRaises(ValueError):
            candidates.select(self.plan, [valid], complete=False, limit=1)
        for bad in (dict(valid, origin='private'), dict(valid, peak=True), dict(valid, peak=1001),
                    dict(valid, station='x' * 33), dict(valid, available=1), {}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.select([valid, bad])
        with self.assertRaises(ValueError):
            self.select([valid] * 9)
        for limit in (False, 0, 4097):
            with self.assertRaises(ValueError):
                self.select([valid], limit)
