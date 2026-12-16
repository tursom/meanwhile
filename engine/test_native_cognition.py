"""Actor-local native operations, using only synthetic frames and records."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import meanwhile_native
from domains import experience
from runtime import projection


class NativeExperienceTest(unittest.TestCase):
    def test_only_authorized_account_crosses_boundary(self):
        event = dict(participants=['speaker'], witnesses=['listener'], summary='hidden',
                     perspectives={'speaker': 'private', 'listener': '听见响声'})
        with patch.object(meanwhile_native, 'cognition', wraps=meanwhile_native.cognition) as run:
            row = experience.encode('listener', 'e', event, 4, imported=True, turn=0, minute=1)
        request = json.loads(run.call_args.args[0])
        self.assertEqual(request['summary'], '听见响声')
        self.assertNotIn('hidden', str(request))
        self.assertNotIn('speaker', str(request))
        self.assertEqual(row['epistemic_source'], 'imported')
        self.assertEqual(row['role'], 'core.Witnessed')

    def test_speech_journal_and_text_limits(self):
        def speech(precision, words):
            return experience.encode_speech('p', dict(precision=precision, words=words, minute=9,
                                                       origin='private'), 12, 5)

        for kind, words, summary in [('self', '好', '我说过：“好”'), ('clear', '好', '听到有人说：“好”'),
                                     ('muffled', None, '听到模糊的人声。')]:
            row = speech(kind, words)
            self.assertEqual(row, dict(subject='p', event='spoken_12', seq=12, summary=summary,
                                       role='core.Participated' if kind == 'self' else 'core.Witnessed',
                                       precision=kind, imported=False, epistemic_source='perceived',
                                       minute=9, turn=5, base=100, stability=8, last_strengthened=9))
        self.assertEqual(len(speech('clear', '字' * 504)['summary']), 512)
        for kind, words in [('clear', '字' * 505), ('self', '\x1c'), ('muffled', 'private'),
                            ('clear', None), ('unknown', 'x')]:
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                speech(kind, words)

    def test_thresholds_stability_ceiling_and_same_turn_loss(self):
        row = experience.encode_speech('p', dict(minute=7, precision='self', words='好'), 0, 1)
        before = deepcopy(row)
        for loss in (0, 1, 30, 31, 70, 71, 100, 101):
            at = 7 + loss * 8 * 1440
            self.assertEqual(experience._retention(row, 2, at), max(0, 100 - loss))
            self.assertEqual(experience.project(row, turn=2, minute=at) is None, loss > 70)
        updated = experience.strengthen(dict(row, stability=4999), turn=2, minute=7)
        self.assertEqual((updated['base'], updated['stability']), (100, 5000))
        self.assertIsNone(experience.strengthen(updated, turn=2, minute=7 + 71 * 5000 * 1440))
        self.assertEqual(row, before)


class NativeCompetitionTest(unittest.TestCase):
    def test_exact_extremes_and_decimal_order(self):
        top = 2**63 - 1
        self.assertEqual(projection.share(top, [top] * 3), [top // 3 + 1, top // 3, top // 3])
        # Both remainders are one half, and '12' sorts before '4'.
        self.assertEqual(projection.share(2, [4, 12]), [0, 2])

    def test_failed_prefix_probe_is_atomic_at_i64_limit(self):
        top = 2**63 - 1
        arb = dict(id='a', mode='multi_slot_preempt', capacity_metric='m', policy=dict(preempt_threshold=0),
                   score_ast={'field': 'power'}, tie_breaker='permitted_features')
        bp = dict(arbitrations=[arb], slots=[dict(id='power', kind='Integer', min=0, max=100)],
                  metrics=[dict(id='m', kind='Gauge', min=0, max=top)])

        def candidate(score, cost):
            plan = dict(id='p', input='a', output='b', eligibility_ast=True,
                        levels=[dict(id='full', fields=['power'], cost=cost)],
                        limits=dict(max_hops=1, max_bytes=64, max_visited_nodes=2))
            return plan, dict(power=score), {}

        # The second claim would overflow a signed prefix target and cannot
        # evict the equal-scoring holder. Its failure leaves the cheap slot intact.
        held = [dict(score=score, cost=cost, preemptible=True) for score, cost in [(1, 5), (2, 1), (9, top - 6)]]
        batch = [candidate(10, 5), candidate(9, top), candidate(8, 1)]
        result = projection.window(bp, 'a', {'m': top}, held, batch)
        self.assertEqual([r['score'] for r in result['accepted']], [10, 8])
        self.assertEqual(result['held'], held[-1:])
        self.assertEqual(result['free'], 0)
        with self.assertRaisesRegex(ValueError, '^invalid or over-budget projection window$'):
            projection.window(bp, 'a', {'m': top}, [[5, 3, True]], batch)
