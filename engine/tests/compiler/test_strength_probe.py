"""D28: one rank query, bounded pages, no cross-query reuse."""

from contextlib import closing
import unittest
from unittest.mock import patch

from domains import experience
from native_db import temporary
from runtime import recall
import state
from test_layered_recall import line
from test_recall_pages import WHO, turn
import timeline

from . import strength_probe as probe
from .bench_retained_scan import strategy, trace


class StrengthTest(unittest.TestCase):
    def test_key_is_typed_and_never_matches_a_page(self):
        row = dict(seq=1, base=90, stability=8, turn=2, last_strengthened=0)
        key = probe.identity(row, 2, 100)
        self.assertIsNotNone(key)
        self.assertNotEqual(key, probe.identity(row, 3, 100))
        self.assertNotEqual(key, probe.identity(row, 2, 101))
        self.assertIsNone(probe.identity(dict(row, seq=True), 2, 100))
        for field in (*row, 'strengthened_turn'):
            self.assertNotEqual(key, probe.identity(dict(row, **{field: 12}), 2, 100))
        del row['seq']
        self.assertIsNone(probe.identity(row, 2, 100))

    def test_same_view_repeated_calls_and_time_changes(self):
        with closing(temporary()) as db:
            timeline.start(db, state.initial(seed=19), layered_recall=True)
            node = timeline.play(db, turn(*(line(i) for i in range(16)), minutes=0))
            view = timeline.local_reader(db, node)
            original = experience._retention
            for day in (0, 248, 568, 0):
                view.now = day * 1440
                expected = view.cognition(WHO, 5)
                with strategy('late_memo_index'):
                    attempts = []
                    for _ in range(2):
                        with probe.trace_calls() as counts:
                            self.assertEqual(view.cognition(WHO, 5), expected)
                        self.assertGreater(counts['scalar'], 0)
                        self.assertIs(experience._retention, original)
                        attempts.append(counts)
                    self.assertEqual(*attempts)


@unittest.skipUnless(probe.LIBRARY.exists(), 'build retention_batch example first')
class NativeBatchTest(unittest.TestCase):
    def test_scalar_order_and_whole_batch_failure(self):
        rows = [dict(seq=i, base=60 + i % 30, stability=8, turn=2, last_strengthened=0) for i in range(64)]
        rows[3]['strengthened_turn'] = 9
        rows[9]['last_strengthened'] = 1441
        for size in (1, 13, 64):
            expected = [experience._retention(r, 3, 1440) for r in rows[:size]]
            self.assertEqual(probe.evaluate(rows[:size], 3, 1440), expected)
        for invalid in ([], rows + rows[:1], [rows[0], dict(rows[1], stability=False), rows[2]]):
            with self.assertRaises(ValueError):
                probe.evaluate(invalid, 3, 1440)

    def test_mixed_topics_rehearsal_and_budget(self):
        with closing(temporary()) as db:
            timeline.start(db, state.initial(seed=19), local_matters=True)
            for n in (32, 32, 8):
                node = timeline.play(db, turn(*(line(i, '房租' if i % 2 else '甜品') for i in range(n)), minutes=0))
            before = db.info()
            with patch.object(recall, 'ROW_BUDGET', 8):
                for path in ('index', 'scan'):
                    expected, _ = trace(db, node, 0, 'late_' + path)
                    result, counts = trace(db, node, 0, 'late_batch_' + path)
                    self.assertEqual(result, expected)
                    self.assertEqual(result['relevant_complete'], path == 'index')
                    self.assertEqual(counts['batches'], 0)
            self.assertEqual(before, db.info())
            head = timeline.play(db, turn(minutes=90 * 1440, graph=dict(recall={WHO: 'spoken_0'})))
            for at in (node, head, node):
                for day in (90, 390):
                    view = timeline.reader(db, at)
                    view.now = day * 1440
                    expected = view.cognition(WHO, 5)
                    for mode in ('late_batch_index', 'late_batch_scan'):
                        result, counts = trace(db, at, day, mode)
                        self.assertEqual(result, expected)
                        self.assertGreater(counts['batches'], 0)
                        self.assertLessEqual(counts['batched_rows'], 64 * counts['batches'])
