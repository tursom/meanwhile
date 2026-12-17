"""D29: reduce the scoring domain without weakening ranking guarantees."""

from contextlib import closing
from functools import partial
import unittest
from unittest.mock import patch

from domains import retained
from native_db import temporary
from runtime import recall
import state
from test_layered_recall import line
from test_local_matters import DAY, evidence, promise
from test_recall_pages import DIRECTORY, ROOT, WHO, turn
import timeline

from .active_pages import frontier
from .deferred_projection import deferred


class ActivePagesTest(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(temporary()))
        timeline.start(self.db, state.initial(seed=19), local_matters=True)

    def seed(self, count, sparse=False):
        for start in range(0, count, 32):
            actions = [line(i, '天气很好。' if sparse and i % 128 else '房租是8731元。')
                       for i in range(start, min(count, start + 32))]
            node = timeline.play(self.db, turn(*actions, minutes=0))
        return timeline.local_reader(self.db, node)

    def query(self, view, *, verified=True):
        with deferred(partial(frontier, verified=verified)):
            return view.cognition(WHO, 5)

    def test_sparse_pages_and_forecast_on_same_node(self):
        view = self.seed(321, sparse=True)
        before = self.db.info()
        for day, pages in [(0, 5), (248, 3), (568, 0), (0, 5)]:
            view.now = day * DAY
            expected = view.cognition(WHO, 5)
            with patch.object(recall, '_strength', wraps=recall._strength) as scores:
                self.assertEqual(self.query(view), expected)
                self.assertEqual(scores.call_count, pages)
        self.assertEqual(self.db.info(), before)

    def test_unverified_or_over_budget_directory_falls_back(self):
        view = self.seed(72)
        expected = view.cognition(WHO, 5)
        with patch.object(recall, 'ROW_BUDGET', 8):
            self.assertEqual(self.query(view), expected)
            incomplete = dict(expected, relevant_complete=False, relevant_memories=[])
            for field in ('DIRECTORY_BYTES', 'PAGE_BUDGET'):
                with patch.object(recall, field, 1):
                    self.assertEqual(self.query(view), incomplete)
            self.assertEqual(self.query(view, verified=False), incomplete)
        view._private.values[DIRECTORY][recall.ROWS]['1']['cues'] = []
        self.assertNotEqual(view.cognition(WHO, 5), expected)
        self.assertEqual(self.query(view, verified=False), expected)

    def test_invalid_inactive_page_count_and_active_id(self):
        view = self.seed(193, sparse=True)
        view.now = 248 * DAY
        active = retained.local(view, ROOT)['active']
        self.assertEqual(set(active), {'0', '128'})
        view._private.prefetch([DIRECTORY])
        view._private.values[DIRECTORY][recall.ROWS]['1']['count'] = 1
        self.assertIsNone(frontier(view, ROOT, 193, lambda _: 1, active, verified=True))
        for invalid in ('-1', '00', '193'):
            with self.assertRaises(ValueError):
                frontier(view, ROOT, 193, lambda _: 1, {invalid: {}}, verified=True)

    def test_empty_automatic_set_preserves_manual_impression_and_due_matter(self):
        self.db.play(turn(promise(), minutes=0), branch='main', expected=self.db.info()['branches']['main'],
                     request_id='confirm', matter_evidence=[evidence(due=90 * DAY)])
        for i in (1, 2):
            timeline.play(self.db, turn(line(i), minutes=DAY))
        event = dict(summary='新经历', participants=[WHO])
        node = timeline.play(self.db, turn(minutes=800 * DAY, graph=dict(events={'manual': event})))
        view = timeline.local_reader(self.db, node)
        self.assertFalse(retained.local(view, ROOT)['active'])
        expected = view.cognition(WHO, 5)
        with patch.object(recall, '_strength', side_effect=AssertionError):
            result = self.query(view)
        self.assertEqual(result, expected)
        self.assertTrue(result['relevant_complete'])
        self.assertEqual(result['relevant_memories'], [])
        self.assertEqual(result['memories'][0]['event'], 'manual')
        self.assertTrue(result['matters']['rows'][0]['due'])
        self.assertTrue(result['impressions']['rows'])
