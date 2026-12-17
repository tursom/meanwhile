"""D27: ordered late projection against real receiver-scoped reads."""

from contextlib import closing
import unittest
from unittest.mock import patch

from domains import retained
from native_db import temporary
from runtime import game, recall
import state
from test_layered_recall import line
from test_recall_pages import ROOT, WHO, turn
import timeline

from .bench_retained_scan import DEFERRED_MODES, strategy
from .deferred_projection import resolve


class DeferredTest(unittest.TestCase):
    def start(self, *, matters=False, mixed=False):
        self.db = self.enterContext(closing(temporary()))
        timeline.start(self.db, state.initial(seed=19), layered_recall=not matters, local_matters=matters)
        for start, stop in ((0, 32), (32, 64), (64, 72)):
            actions = [line(i, '甜品。' if mixed and i % 3 else '房租是8731元。') for i in range(start, stop)]
            self.node = timeline.play(self.db, turn(*actions, minutes=0))

    def compare(self, *, day=0, legacy=False):
        before = self.db.info()
        results = []
        for mode in DEFERRED_MODES:
            view = timeline.local_reader(self.db, self.node)
            if legacy:
                view._private.prefetch([ROOT + 'retained/1'])
                for slot in view._private.values[ROOT + 'retained/1']['active'].values():
                    slot.pop('precision', None)
                    slot.pop('visual', None)
            view.now += day * 1440
            with strategy(mode):
                result = view.cognition(WHO, 5)
            self.assertFalse(view._private.complete)
            if results:
                self.assertEqual(result, results[0])
            results.append(result)
        self.assertEqual(before, self.db.info())
        return results[0]

    def test_rejection_needs_another_page_or_explicit_incompleteness(self):
        self.start()
        original = retained.project

        def reject(row, **kwargs):
            return None if row['event'] == 'spoken_66' else original(row, **kwargs)

        with patch.object(retained, 'project', reject):
            result = self.compare()
            self.assertTrue(result['relevant_complete'])
            self.assertEqual([r['event'] for r in result['relevant_memories']],
                             ['spoken_65', 'spoken_64', 'spoken_63'])
            with patch.object(recall, 'ROW_BUDGET', 8):
                self.assertEqual(self.compare(), dict(result, relevant_complete=False, relevant_memories=[]))

    def test_exact_tail_budget_can_stop_without_the_older_page(self):
        self.start()
        full = self.compare()
        with patch.object(recall, 'ROW_BUDGET', 8):
            for mode in DEFERRED_MODES:
                with strategy(mode):
                    result = timeline.local_reader(self.db, self.node).cognition(WHO, 5)
                expected = full if mode.endswith('index') else dict(full, relevant_complete=False, relevant_memories=[])
                self.assertEqual(result, expected)

    def test_rehearsal_manual_event_and_legacy_gist(self):
        self.start(matters=True, mixed=True)
        event = dict(summary='个人经历', participants=[WHO])
        self.node = timeline.play(self.db, turn(minutes=90 * 1440,
                                                graph=dict(recall={WHO: 'spoken_0'}, events={'manual': event})))
        now = self.compare()
        self.assertEqual(now['memories'][-1]['event'], 'manual')
        self.assertEqual(now['relevant_memories'][0]['event'], 'spoken_0')
        future = self.compare(day=300)
        self.assertEqual(self.compare(day=300, legacy=True), future)
        reinforced, *others = future['relevant_memories']
        self.assertEqual((reinforced['event'], reinforced['fidelity']), ('spoken_0', 'verbatim'))
        self.assertIn('8731', reinforced['summary'])
        self.assertTrue(all(r['fidelity'] == 'gist' for r in others + future['memories']))
        self.assertNotIn('8731', str(others + future['memories']))
        self.node = timeline.play(self.db, turn(minutes=450 * 1440))
        older = self.compare()
        self.assertEqual(self.compare(legacy=True), older)
        self.assertTrue(older['relevant_memories'])
        self.assertNotIn('8731', str(older))
        self.assertEqual(self.compare(day=1000)['relevant_memories'], [])

    def test_topic_filter_and_unseen_cues(self):
        self.start(mixed=True)
        for topic, seq in [('房租', [69, 66, 63]), ('甜品', [71, 70, 68]), ('未听到', [])]:
            for mode in DEFERRED_MODES:
                view = timeline.local_reader(self.db, self.node)
                with strategy(mode):
                    result = game.relevant(view, WHO, {}, set(), topic_filter=[topic])
                self.assertTrue(result['relevant_complete'])
                self.assertEqual([r['event'] for r in result['relevant_memories']], [f'spoken_{i}' for i in seq])

    def test_loose_bounds_hold_back_candidates_and_keep_reserves(self):
        calls = []

        def project(value):
            calls.append(value)
            return None if value in (9, 8) else value

        def pages():
            yield [(i, i) for i in (3, 9, 5, 8, 6)], 8
            self.assertEqual(calls, [9])
            yield [(7, 7)], None

        self.assertEqual(resolve(pages(), 3, project), [(7, 7), (6, 6), (5, 5)])
        self.assertEqual(calls, [9, 8, 7, 6, 5])

    def test_corrupt_losing_match_must_not_be_hidden(self):
        self.start()
        for mode in DEFERRED_MODES:
            view = timeline.reader(self.db, self.node)
            del view._private[ROOT + f'observations/rows/{64:020}']['summary']
            with strategy(mode), self.assertRaises(ValueError):
                game.relevant(view, WHO, {'topic/1': ['房租']}, set())
