"""Long-run experiments. Only test fixtures own the extra page metadata."""

from contextlib import closing
from dataclasses import dataclass
from heapq import nlargest
from itertools import batched
from random import Random
import unittest

from compiler import canonical
from domains import experience, recognition
from native_db import temporary
from runtime import game, lifecycle, transforms
from runtime.reducers import reduce_values
import state
import timeline


def bounded(pages, bound, read, rank, *, budget=512, k=3):
    """Test-only branch and bound. Pages partition already authorized local IDs."""
    frontier = [(ceiling, i) for i, page in enumerate(pages) if (ceiling := bound(page)) is not None]
    frontier.sort(reverse=True)
    best, visits = [], 0
    for ceiling, i in frontier:
        if len(best) == k and ceiling < best[-1][0]:
            break
        for seq in pages[i].ids:
            if visits == budget:
                return None, visits  # Incomplete, never an approximate decision.
            visits += 1
            score = rank(read(seq))
            if score is not None:
                best = nlargest(k, [*best, (score, seq)])
    return [seq for _, seq in best], visits


@dataclass(frozen=True)
class Page:
    ids: range
    maximum: int
    stability: int
    anchor: int
    latest: tuple
    cues: frozenset

    @classmethod
    def build(cls, rows):
        ids = range(rows[0]['seq'], rows[0]['seq'] + len(rows))
        assert all(i == r['seq'] for i, r in zip(ids, rows))
        return cls(ids, max(r['base'] for r in rows),
                   max(r['stability'] for r in rows), max(r['last_strengthened'] for r in rows),
                   max((r['minute'], r['turn'], r['seq']) for r in rows),
                   frozenset(cue for r in rows for cue in game._cue_ids(r)))


def lookup(rows, pages, now, seeds, recent=(), *, budget=512):
    turn = rows[-1]['turn']

    def priority(cues):
        return max((game._PRIORITY[k] for k, _ in seeds.intersection(cues)), default=0)

    def bound(page):
        p = priority(page.cues)
        if not p:
            return None
        # Valid only for the current monotone decay policy at/after this snapshot.
        assert now >= page.anchor
        envelope = dict(base=page.maximum, stability=page.stability, last_strengthened=page.anchor, turn=0)
        strength = experience._retention(envelope, turn, now)
        if strength >= experience._GIST:
            return (p, strength, *page.latest)

    def rank(row):
        p = priority(game._cue_ids(row))
        if not p or row['seq'] in recent or experience.project(row, turn=turn, minute=now) is None:
            return None
        return p, experience._retention(row, turn, now), row['minute'], row['turn'], row['seq']

    return bounded(pages, bound, rows.__getitem__, rank, budget=budget)


def reference(rows, now, seeds, recent=()):
    """Exhaustive version of game.relevant's ordering without the 512-candidate cap."""
    turn = rows[-1]['turn']
    scores = []
    for r in rows:
        hits = seeds.intersection(game._cue_ids(r))
        if hits and r['seq'] not in recent and experience.project(r, turn=turn, minute=now) is not None:
            scores.append((max(game._PRIORITY[k] for k, _ in hits), experience._retention(r, turn, now),
                           r['minute'], r['turn'], r['seq']))
    return [s[-1] for s in sorted(scores, reverse=True)[:3]]


def speech(seq, minute):
    row = experience.encode_speech('ear', dict(precision='clear', words='天气很好。', minute=minute),
                                   seq, seq + 1)
    row['cues'] = {'visual/1': 0}
    return row


class LongHorizonTest(unittest.TestCase):
    def test_production_limit_and_same_order_on_actual_accounts(self):
        root = state.initial(seed=19)
        with closing(temporary()) as db:
            timeline.start(db, root)
            actions = [dict(id=f'line{i}', type='speech.Say', roles=dict(actor='character:anna', room='scene:street'),
                            params=dict(words='天气很好。')) for i in range(32)]
            for size in [32] * 16 + [5, 1]:
                draft = dict(input='听', narration='街边。', minutes=1, actions=actions[:size])
                node = timeline.play(db, draft)
                if size == 32:
                    continue
                view = timeline.reader(db, node)
                path = game._root(view.hot, 'tursom')
                rows = [r for _, r in view.items(path + 'observations/rows/')]
                pages = [Page.build(part) for part in batched(rows, 64)]
                marks = recognition.marks(view.full(), 'tursom')
                seeds = game._seeds(view, 'tursom', path, {'visual/1': marks.values()}, ())
                recent = set(range(len(rows) - 5, len(rows)))
                expected = reference(rows, view.now, seeds, recent)
                self.assertEqual(lookup(rows, pages, view.now, seeds, recent)[0], expected)
                projected = view.cognition('tursom', 5)
                self.assertEqual(projected['relevant_complete'], len(rows) == 517)
                self.assertEqual([r['event'] for r in projected['relevant_memories']],
                                 [rows[i]['event'] for i in expected] if len(rows) == 517 else [])
                self.assertEqual(len(expected), 3)

    def test_ten_thousand_lines_and_late_reinforcement(self):
        rows = [speech(i, i) for i in range(10000)]
        pages = [Page.build(part) for part in batched(rows, 64)]
        seeds = {('visual/1', 0)}
        recent = set(range(9995, 10000))
        now = 9999 + 90 * 1440
        results, visits = lookup(rows, pages, now, seeds, recent)
        self.assertEqual(results, reference(rows, now, seeds, recent))
        self.assertEqual((results, visits), ([9994, 9993, 9992], 16))
        # Same posting count, different rank: refreshing only append watermarks fails.
        rows[0] = experience.strengthen(rows[0], turn=10000, minute=now)
        exact = reference(rows, now, seeds, recent)
        self.assertEqual(exact, [0, 9994, 9993])
        self.assertNotEqual(lookup(rows, pages, now, seeds, recent)[0], exact)
        pages[0] = Page.build(rows[:64])
        self.assertEqual(lookup(rows, pages, now, seeds, recent), (exact, 80))
        self.assertEqual(lookup(rows, pages, now + 568 * 1440, seeds), ([0], 64))
        self.assertEqual(lookup(rows, pages, now + 1000 * 1440, seeds), ([], 0))

    def test_mixed_empty_and_live_pages(self):
        rows = [speech(i, i) for i in range(128)]
        for r in rows[:64]:
            r['cues'] = {'visual/1': 1}
        pages = [Page.build(part) for part in batched(rows, 64)]
        self.assertEqual(lookup(rows, pages, 128, {('visual/1', 1)}), ([63, 62, 61], 64))

    def test_frequency_survives_loss_without_restoring_the_quotes(self):
        # Ordered, once-only local input. This counter is NOT a replay filter.
        scope = dict(id='s1', gen=1)
        policy = dict(id='x0', selector='q', op='Collapse', mode='edge_reduction', conservation=[],
                      limits=dict(max_nodes=1, max_bytes=65536), policy=dict(target_type='t1'))
        count = 0
        for group in batched(range(10000), 64):
            rows = [speech(i, i) for i in group]
            delta = reduce_values('sum', [int(('visual/1', 0) in game._cue_ids(r)) for r in rows])
            count = reduce_values('sum', [count, delta])
            # The domain, not Collapse, defines the feature. No semantic inference.
            edge = dict(heard_often=count >= 100)
            selection = dict(details=rows, summary='反复听到此人发言', edge=edge)
            retained = transforms.apply(policy, selection, scope=scope)
        self.assertEqual(count, 10000)
        self.assertIsNone(experience.project(rows[-1], turn=10000, minute=1000 * 1440))
        self.assertEqual(retained, {'edge': {'heard_often': True}})

    def test_mixed_cues_ties_recent_and_expiry_match_exhaustive_order(self):
        random = Random(19)
        rows = [speech(i, i // 8) for i in range(320)]
        for row in rows:
            row.update(base=random.randint(30, 100), stability=random.randint(1, 16),
                       cues={'visual/1': random.randrange(3), 'topic/1': [0, 1], 'place/1': [1]})
        pages = [Page.build(part) for part in batched(rows, 32)]
        for days in (0, 90, 568, 1200):
            now = rows[-1]['minute'] + days * 1440
            for seeds in ({('visual/1', 1), ('topic/1', 0)}, {('place/1', 1)}, {('item/1', 0)}):
                recent = {0, 17, 111, 319}
                self.assertEqual(lookup(rows, pages, now, seeds, recent)[0], reference(rows, now, seeds, recent))

    def test_loose_bounds_must_not_claim_completeness(self):
        rows = [speech(i, 0) for i in range(640)]
        for row in rows:
            # A high base and a long lifetime never belong to the same row.
            row.update(base=100 if row['seq'] % 2 else 31, stability=1 if row['seq'] % 2 else 100)
        pages = [Page.build(part) for part in batched(rows, 64)]
        seeds = {('visual/1', 0)}
        now = 90 * 1440
        self.assertEqual(lookup(rows, pages, now, seeds), (None, 512))
        self.assertEqual(lookup(rows, pages, now, seeds, budget=640)[0], reference(rows, now, seeds))

    def test_meter_maxima_and_incremental_totals(self):
        samples = [7] * 10000
        samples[0], samples[1] = 18, 17
        pages = []
        total = 0
        for part in batched(range(len(samples)), 64):
            values = [samples[i] for i in part]
            total = reduce_values('sum', [total, reduce_values('sum', values)])
            maximum = reduce_values('max', values, fallback=0)
            pages.append(Page(range(part[0], part[-1] + 1), maximum, 0, 0, (), frozenset()))
        self.assertEqual(total, reduce_values('sum', samples))
        result, visits = bounded(pages, lambda p: (p.maximum, p.ids[-1]),
                                 lambda i: (samples[i], i), lambda pair: pair)
        self.assertEqual(result, sorted(range(len(samples)), key=lambda i: (samples[i], i), reverse=True)[:3])
        self.assertEqual((total, result, visits), (70021, [0, 1, 9999], 80))

    def test_lossy_projection_requires_preexisting_evidence_and_released_readers(self):
        scope = dict(id='s1', gen=1)
        policy = dict(id='x0', selector='q', op='Collapse', mode='lossy_summary', conservation=[],
                      limits=dict(max_nodes=1, max_bytes=4096), policy=dict(target_type='t1'))
        data = dict(details='天气很好。', summary='听到关于天气的发言', edge={'topic': '天气'})
        roots = {'pending'}
        self.assertIn('quote', lifecycle.protected({'quote'}, roots, {'pending': {'quote'}}, {}))
        self.assertNotIn('quote', lifecycle.protected({'quote'}, set(), {'pending': {'quote'}}, {}))
        gist = transforms.apply(policy, data, scope=scope)
        self.assertEqual(gist, dict(summary=data['summary'], edge=data['edge']))
        impression = transforms.apply(dict(policy, mode='edge_reduction'), gist, scope=scope)
        self.assertEqual(impression, dict(edge=data['edge']))
        self.assertNotIn(data['details'].encode(), canonical.canonical_bytes(impression))
        with self.assertRaises(ValueError):
            transforms.apply(policy, dict(details=data['details']), scope=scope)
