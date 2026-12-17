"""D14: test-only retention policies for one immediate or one delayed consumer."""

import json
import unittest
from unittest.mock import patch

from compiler import canonical
from runtime import runtime
from runtime.reducers import ContributionBatch

from .test_precision_replay import PrecisionStoryFixture, draft


class CandidateOnly(ContributionBatch):
    """Keep normal admission and byte checks, drop the map before candidate sealing."""

    def __init__(self, state, **limits):
        if state:
            raise ValueError('unexpected durable contributions')
        super().__init__(state, **limits)

    def finish(self):
        super().finish()
        return {}


class CurrentReceiptTest(PrecisionStoryFixture, unittest.TestCase):
    binding_ref = 'precision/current-only/1'

    def setUp(self):
        super().setUp()
        self.programs[self.target]['admit']['max_records'] = 1
        self.enterContext(patch.object(runtime, 'ContributionBatch', CandidateOnly))
        self.start()
        self.repeat = True

    def plan_turn(self, *args):
        commands = super().plan_turn(*args)
        # Check every offer before eligibility, including losers and repeated windows.
        for op in commands:
            if op['op'] == 'window' and (op['scope'] != self.target or
                                         op['receipts'] != [self.token] * len(op['routes'])):
                raise ValueError('foreign candidate receipt')
        return commands

    def test_same_request_after_reopen_undo_and_fork(self):
        pos = self.position()
        first = self.play('first', draft(True))
        self.check(3, 1, credentials=0)
        self.db.fork('side', self.position()['head'])
        self.play('main-again', draft(True))
        self.play('side-again', draft(True), branch='side')
        self.check(4, 2, credentials=0)
        self.check(4, 2, 'side', credentials=0)
        self.db.undo('main', self.position())
        self.db.undo('main', self.position())
        self.db.close()
        self.connect()
        before = self.db.info()
        replay = self.play('first', draft(True), pos)
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['result'], first['result'])
        self.assertEqual(self.db.info(), before)
        self.assertEqual((self.plans, self.windows.call_count), (3, 6))
        self.check(2, 0, credentials=0)
        self.check(4, 2, 'side', credentials=0)

    def test_old_credential_must_not_reenter_a_fresh_candidate(self):
        self.play('first', draft(True))
        old = self.token
        before = self.db.info()
        batch = self.batch
        with patch.object(self, 'batch', lambda token, frames: batch(old, frames)):
            for topic in (False, True):
                with self.assertRaisesRegex(ValueError, 'foreign candidate'):
                    self.play('late', draft(topic))
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('late'))
        self.assertEqual(self.windows.call_count, 2)
        self.play('late', draft(True))
        self.check(4, 2, credentials=0)

    def test_candidate_limit_does_not_lift_the_journal_limit(self):
        for i in range(32):
            self.play(f'hit{i}', draft(True))
            self.check(3 + i, i + 1, credentials=0)
        before = self.db.info()
        with self.assertRaisesRegex(ValueError, 'frame journal full'):
            self.play('full', draft(True))
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('full'))
        self.play('full', draft(False))
        self.check(35, 32, credentials=0)


# This consumer explicitly permits only the last WIDTH local observations.
# Its trusted frontier is observations/next, never max(sequence offered).
WIDTH = 8
REF = dict(id='listener', gen=1)


def identity(seq):
    return dict(scope=REF, target=REF, slot='f4', source=dict(receipt=f'local{seq}'),
                event='frame', rule=dict(id='r0', version=1), site='admit')


def delayed(previous, end, offers):
    """One immutable channel snapshot. Provenance is checked before calling this reducer."""
    if type(end) is not int or not previous['end'] <= end <= canonical.MAX_INT:
        raise ValueError('invalid observation frontier')
    start = max(0, end - WIDTH)
    live = {key: value for key, value in previous['entries'].items()
            if int(canonical.loads(key)['source']['receipt'].removeprefix('local')) >= start}
    batch = ContributionBatch(live, max_records=WIDTH, max_bytes=4096)
    accepted = []
    for seq, value in offers:
        if type(seq) is not int or not start <= seq < end or type(value) is not bool:
            raise ValueError('outside delayed channel')
        if batch.offer(identity(seq), {'f3': value}):
            accepted.append(seq)
    return dict(end=end, entries=batch.finish()), accepted


class DelayedReceiptTest(unittest.TestCase):
    def test_current_only_is_not_a_migration_for_old_ledgers(self):
        original = ContributionBatch({}, max_records=1, max_bytes=4096)
        original.offer(identity(0), {'f3': True})
        with self.assertRaisesRegex(ValueError, 'durable contributions'):
            CandidateOnly(original.finish(), max_records=1, max_bytes=4096)
        tiny = CandidateOnly({}, max_records=1, max_bytes=8)
        tiny.offer(identity(0), {'f3': True})
        with self.assertRaisesRegex(ValueError, 'byte limit'):
            tiny.finish()

    def test_releasing_unconditionally_or_evicting_by_size_admits_replays(self):
        old = identity(0)
        for kind in (CandidateOnly, ContributionBatch):
            batch = kind({}, max_records=1, max_bytes=4096)
            self.assertTrue(batch.offer(old, {'f3': True}))
            self.assertFalse(batch.offer(old, {'f3': True}))
            with self.assertRaisesRegex(ValueError, 'conflicting'):
                batch.offer(old, {'f3': False})
            entries = batch.finish()
            if kind is ContributionBatch:
                with self.assertRaisesRegex(ValueError, 'retention limit'):
                    batch.offer(identity(1), {'f3': True})
                entries = {}  # Counterexample: evict the oldest entry to make room.
            retry = kind(entries, max_records=1, max_bytes=4096)
            self.assertTrue(retry.offer(old, {'f3': True}))

    def test_delayed_out_of_order_misses_conflicts_and_expiry(self):
        base = dict(end=0, entries={})
        first, accepted = delayed(base, WIDTH, [(7, True), (0, True), (7, True)])
        self.assertEqual(accepted, [7, 0])
        before = canonical.canonical_bytes(first)
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            delayed(first, WIDTH, [(3, True), (7, False)])
        self.assertEqual(canonical.canonical_bytes(first), before)
        advanced, accepted = delayed(first, WIDTH + 1, [(7, True), (1, True), (8, True)])
        self.assertEqual(accepted, [1, 8])
        for bad in (0, -1, WIDTH + 1, True):
            with self.assertRaisesRegex(ValueError, 'outside delayed'):
                delayed(advanced, WIDTH + 1, [(bad, True)])
        with self.assertRaisesRegex(ValueError, 'frontier'):
            delayed(advanced, WIDTH, [])
        # A new frontier can expire even a never-before-offered observation.
        later, _ = delayed(advanced, 20, [])
        self.assertEqual(later['entries'], {})
        with self.assertRaisesRegex(ValueError, 'outside delayed'):
            delayed(later, 20, [(3, True)])

    def test_sliding_one_receipt_at_a_time_preserves_live_duplicates(self):
        current = dict(end=0, entries={})
        for end in range(1, 1001):
            start = max(0, end - WIDTH)
            current, accepted = delayed(current, end, [(i, True) for i in range(start, end)])
            self.assertEqual(accepted, [end - 1])
            self.assertEqual(len(current['entries']), min(end, WIDTH))
            if start:
                with self.assertRaisesRegex(ValueError, 'outside delayed'):
                    delayed(current, end, [(start - 1, True)])

    def test_ten_thousand_against_unbounded_reference(self):
        current = dict(end=0, entries={})
        seen = set()
        peak = 0
        for end in range(WIDTH, 10001, WIDTH):
            seqs = list(reversed(range(end - WIDTH, end)))
            for group in (seqs[::2], seqs + seqs[:2]):
                expected = []
                for seq in group:
                    if seq not in seen:
                        seen.add(seq)
                        expected.append(seq)
                current, accepted = delayed(current, end, [(n, True) for n in group])
                self.assertEqual(accepted, expected)
                self.assertLessEqual(len(current['entries']), WIDTH)
                peak = max(peak, len(canonical.canonical_bytes(current)))
        self.assertEqual(len(seen), 10000)
        self.assertEqual(len(current['entries']), WIDTH)
        self.assertLess(peak, 4096)


class BranchProvenanceTest(PrecisionStoryFixture, unittest.TestCase):
    def resolve(self, branch, node):
        # One receipt per turn after the seed. Resolve in the target lineage,
        # not by looking up an untrusted seq in the current actor's rows.
        origin = json.dumps(dict(node=node, ordinal=0, save_id=self.db.info()['save_id']), separators=(',', ':'))
        private = self.db._call('read', node=self.position(branch)['head'], section='private')
        seq = private.get(f'@scope/ingress/anna/1/{origin}')
        if seq is None:
            raise ValueError('not a local occurrence')
        return seq

    def test_same_sequence_does_not_authorize_a_sibling_or_undone_origin(self):
        self.start()
        self.db.fork('side', self.position()['head'])
        main = self.play('main', draft(True))['result']['node']
        side = self.play('side', draft(False), branch='side')['result']['node']
        self.assertEqual(self.resolve('main', main), 2)
        self.assertEqual(self.resolve('side', side), 2)
        with self.assertRaisesRegex(ValueError, 'not a local occurrence'):
            self.resolve('side', main)
        self.db.undo('main', self.position())
        replacement = self.play('replacement', draft(False))['result']['node']
        self.assertEqual(self.resolve('main', replacement), 2)
        with self.assertRaisesRegex(ValueError, 'not a local occurrence'):
            self.resolve('main', main)
