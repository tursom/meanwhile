"""Executable L3 contract, separate from ordinary story semantics and saves."""

from copy import deepcopy
from dataclasses import replace
import unittest

from compiler import canonical
from domains import experience, speech
from runtime import lifecycle
import state

from .lifecycle_reference import (DAY, DETAIL, GIST, IMPRESSION, LOST, Confirm, Decision,
                                  Listener, Meter, Reading, Recall, Speech, Withdraw)


LINE = Speech('a', 0, 'clear', '房租是三千。', person='p1', topic='房租')


class RepresentationTest(unittest.TestCase):
    def frames(self, words):
        root = state.initial(seed=19)
        remote = root['characters']['remote'] = deepcopy(root['characters']['tursom'])
        remote['spatial']['scene'] = 'entrance'
        remote['inventory'] = []
        root['generations']['character:remote'] = 1
        root['passages']['front']['door'] = 'closed'
        outcome = dict(at=0, roles=dict(actor='character:anna', room='scene:street',
                                        addressee='character:tursom'), params=dict(words=words))
        audience = speech.observe(root, outcome)
        result = {}
        for who, record in audience.items():
            topics = record.get('context_cues', {}).get('topic/1', ())
            local = Speech('same', 0, record['precision'], record['words'],
                           person='p1' if record.get('visual_mark') else None,
                           topic='房租' if '房租' in topics else None, retain_edge='visual_mark' in record)
            result[who] = Listener(who).step(0, [local])
        return result

    def test_l3_01_three_views_and_no_hidden_topic(self):
        accounts = self.frames(LINE.words)
        for who, start, gist in [('anna', '我说过', '我提过房租。'), ('tursom', '听到有人说', '听人提过房租。')]:
            account = accounts[who]
            original, = account.view(0)['memories']
            self.assertEqual(original['summary'], f'{start}：“{LINE.words}”')
            self.assertEqual(original['role'], 'core.Participated' if who == 'anna' else 'core.Witnessed')
            self.assertEqual(original['fidelity'], 'verbatim')
            later = account.step(248 * DAY)
            item, = later.view(later.now)['memories']
            self.assertEqual((item['summary'], item['fidelity']), (gist, 'gist'))
            self.assertEqual((item['role'], item['source']), (original['role'], 'perceived'))
            self.assertNotIn('三千', str(later.episodes))
            dim = later.step(568 * DAY)
            self.assertEqual(dim.view(dim.now, people=['p1'])['impressions']['rows'], [{'kind': 'familiar'}])
            self.assertNotIn('房租', str(dim.episodes))
            self.assertFalse(dim.view(800 * DAY, people=['p1'])['impressions']['rows'])

        behind = accounts['remote']
        alternate = self.frames('这是另一句秘密。')['remote']
        self.assertEqual(behind.view(0)['memories'][0]['fidelity'], 'account')
        for day in (0, 248, 568, 800):
            # Content unavailable at reception cannot enter later projections.
            a, b = behind.step(day * DAY), alternate.step(day * DAY)
            self.assertEqual(vars(a), vars(b))
            self.assertEqual(a.view(a.now, people=['p1']), b.view(b.now, people=['p1']))
            self.assertFalse(a.days)
        self.assertFalse(behind.view(248 * DAY)['memories'])
        for patch in (dict(words=LINE.words), dict(topic='房租'), dict(person='p1')):
            with self.assertRaisesRegex(ValueError, 'ungranted'):
                Listener('remote').step(0, [replace(Speech('a', 0, 'muffled', None), **patch)])

    def test_l3_02_thresholds_projection_and_no_loss_reversal(self):
        start = Listener('ear').step(0, [replace(LINE, retain_edge=True)])
        before = deepcopy(vars(start))
        native = experience.encode_speech('ear', dict(minute=0, words=LINE.words, precision='clear'), 0, 1)
        for day, strength, level in [(247, 70, DETAIL), (248, 69, GIST), (567, 30, GIST),
                                     (568, 29, IMPRESSION), (799, 1, IMPRESSION), (800, 0, LOST)]:
            minute = DAY * day
            self.assertEqual(experience._retention(native, 1, minute), strength)
            self.assertEqual(start.episodes[0].strength(minute), strength)
            self.assertEqual(start.episodes[0].available(minute), level)
            self.assertEqual(start.view(minute), start.step(minute).view(minute))
        self.assertEqual(vars(start), before)
        recalled = start.step(248 * DAY, [Recall(0), Recall(0)])
        row = recalled.episodes[0]
        self.assertEqual((row.base, row.stability, row.ceiling), (89, 12, GIST))
        self.assertNotIn('三千', str(recalled.view(recalled.now)))
        self.assertNotIn('details', row.fields)
        for day in (568, 800):
            with self.assertRaises(ValueError):
                start.step(day * DAY, [Recall(0)])
        with self.assertRaises(ValueError):
            Listener('ear').step(0, [LINE, Recall(0)])

    def test_l3_02_same_interventions_large_and_small_steps(self):
        fast = slow = Listener('ear').step(0, [replace(LINE, retain_edge=True)])
        for day, inputs in [(120, [Recall(0)]), (360, [Recall(0)]), (856, []), (1095, []),
                            (1496, []), (1960, [])]:
            fast = fast.step(day * DAY, inputs)
            for d in range(slow.now // DAY + 1, day + 1):
                slow = slow.step(d * DAY, inputs if d == day else ())
            self.assertEqual(vars(fast), vars(slow))
            if day == 1095:
                row = fast.episodes[0]
                self.assertEqual((row.strength(fast.now), row.ceiling), (55, GIST))
        self.assertFalse(fast.episodes)


class FrequencyTest(unittest.TestCase):
    def test_l3_03_distinct_days_replay_late_arrival_and_withdrawal(self):
        first = Listener('ear').step(0, [LINE, replace(LINE, receipt='dup'), LINE])
        self.assertEqual(first.days['p1', 0], 2)
        second = first.step(2 * DAY, [replace(LINE, receipt='b', at=DAY),
                                      replace(LINE, receipt='c', at=2 * DAY)])
        third = second.step(802 * DAY, [Withdraw('a'), Withdraw('a'), LINE])
        self.assertFalse(third.episodes)
        self.assertEqual(third.days['p1', 0], 1)
        self.assertEqual(third.view(third.now, people=['p1'])['impressions']['rows'], [{'kind': 'heard_often'}])
        one_less = third.step(third.now, [Withdraw('dup')])
        self.assertFalse(one_less.view(one_less.now, people=['p1'])['impressions']['rows'])
        self.assertTrue(third.view(1080 * DAY - 1, people=['p1'])['impressions']['rows'])
        expired = third.step(1080 * DAY, [Withdraw('b'), replace(LINE, receipt='late')])
        self.assertFalse(expired.days)
        self.assertFalse(expired.episodes)
        self.assertFalse(expired.view(expired.now, people=['p1'])['impressions']['rows'])
        with self.assertRaisesRegex(ValueError, 'conflicting replay'):
            third.step(third.now, [replace(LINE, words='修改原文')])

    def test_l3_03_evidence_is_local_and_recomputing_a_view_does_not_count(self):
        account = Listener('ear').step(2 * DAY, [LINE, replace(LINE, receipt='own', precision='self', at=DAY),
                                                replace(LINE, receipt='unknown', person=None, at=DAY),
                                                replace(LINE, receipt='other', person='p2', at=2 * DAY)])
        before = deepcopy(vars(account))
        for _ in range(3):
            self.assertFalse(account.view(2 * DAY, people=['p1', 'p2'])['impressions']['rows'])
        self.assertEqual(vars(account), before)
        self.assertEqual(account.days, {('p1', 0): 1, ('p2', 2): 1})


BOOK = Confirm('confirm', '蓝色笔记本', 'p1', due=90 * DAY)


class MatterTest(unittest.TestCase):
    def test_l3_04_only_confirmed_matters_survive_ten_thousand_lines(self):
        promise = replace(LINE, words='我答应你，九十天后还你蓝色笔记本。', topic=None)
        start = Listener('ear', capacity=(128, 256)).step(0, [promise])
        self.assertFalse(start.view(90 * DAY, people=['p1'])['matters']['rows'])
        account = start.step(0, [BOOK, BOOK])
        self.assertFalse(account.view(90 * DAY - 1)['matters']['rows'])
        self.assertFalse(account.view(0, people=['p1'])['matters']['rows'][0]['due'])
        crowded = account.step(0, (replace(LINE, receipt=f'chat{i}') for i in range(10000)))
        self.assertEqual(crowded.days, {('p1', 0): 10001})
        self.assertNotIn(0, crowded.episodes)
        self.assertEqual(len(crowded.episodes), 384)
        self.assertEqual(sum(e.ceiling == DETAIL for e in crowded.episodes.values()), 128)
        self.assertEqual(sum(e.ceiling == GIST for e in crowded.episodes.values()), 256)
        sizes = crowded.sizes()
        self.assertTrue(0 < sizes['active'] < sizes['history'])
        self.assertGreater(sizes['receipts'], sizes['active'])
        view = crowded.view(90 * DAY, people=['p1'])
        self.assertFalse(view['impressions']['rows'])  # Only one active day.
        self.assertEqual(len(view['memories']), 5)
        self.assertEqual(len(view['relevant']['rows']), 3)
        self.assertTrue(view['relevant']['truncated'])
        self.assertTrue(view['relevant']['complete'])
        self.assertEqual(view['matters']['rows'], [dict(item=BOOK.item, status='open', due=True)])
        self.assertNotIn(promise.words, str(view))
        after = crowded.step(800 * DAY)
        self.assertFalse(after.episodes)
        self.assertEqual(after.view(after.now)['matters'], view['matters'])

    def test_l3_04_unilateral_fulfillment_dispute_expiration_and_conflict(self):
        a = Listener('speaker').step(0, [BOOK])
        b = Listener('ear').step(0, [BOOK])
        done = Decision('match', BOOK.item, 1, 'fulfilled')
        resolved = a.step(90 * DAY, [done, done])
        self.assertFalse(resolved.view(resolved.now)['matters']['rows'])
        self.assertTrue(b.view(90 * DAY)['matters']['rows'])
        disputed = b.step(90 * DAY, [Decision('dispute', BOOK.item, 1, 'disputed')])
        self.assertEqual(disputed.view(disputed.now)['matters']['rows'][0]['status'], 'disputed')
        for invalid in [done, replace(done, item='另一本书'), replace(done, revision=2, status='guessed')]:
            with self.assertRaisesRegex(ValueError, 'unmatched'):
                disputed.step(disputed.now, [invalid])
        cancelled = disputed.step(disputed.now, [Decision('cancel', BOOK.item, 2, 'cancelled')])
        self.assertFalse(cancelled.view(cancelled.now)['matters']['rows'])
        revoked = b.step(90 * DAY, [Withdraw('confirm')])
        self.assertEqual(revoked.matters[BOOK.item].status, 'unavailable')
        self.assertFalse(revoked.view(revoked.now)['matters']['rows'])
        short = Listener('ear').step(0, [replace(BOOK, expires=91 * DAY)])
        self.assertTrue(short.view(91 * DAY - 1)['matters']['rows'])
        self.assertFalse(short.view(91 * DAY)['matters']['rows'])
        self.assertEqual(short.step(91 * DAY).matters[BOOK.item].status, 'expired')
        with self.assertRaisesRegex(ValueError, 'unmatched'):
            short.step(91 * DAY, [done])

    def test_l3_04_display_cutoff_does_not_resolve_hidden_matters(self):
        events = [replace(BOOK, item=str(i), receipt=f'c{i}', due=d) for i, d in enumerate((None, 5, 3, 3))]
        account = Listener('ear').step(0, events)
        projection = account.view(3, people=['p1'])['matters']
        self.assertEqual([row['item'] for row in projection['rows']], ['2', '3'])
        self.assertTrue(projection['complete'] and projection['truncated'])
        self.assertEqual(sum(m.pending(3) for m in account.matters.values()), 4)


class CapacityTest(unittest.TestCase):
    def test_l3_05_capacity_is_optional_and_demotion_is_irreversible(self):
        batch = [replace(LINE, receipt=f'line{i}') for i in range(4)]
        full = Listener('ear').step(0, batch)
        self.assertEqual([e.ceiling for e in full.episodes.values()], [DETAIL] * 4)
        small = Listener('ear', capacity=(1, 1)).step(0, batch)
        self.assertEqual({k: v.ceiling for k, v in small.episodes.items()}, {2: GIST, 3: DETAIL})
        self.assertNotIn('details', small.episodes[2].fields)
        self.assertEqual(small.step(0, [Recall(2)]).episodes[2].ceiling, GIST)
        self.assertEqual(vars(small.step(0, batch)), vars(small))
        higher = replace(LINE, receipt='high', priority=1)
        strong = Listener('ear', capacity=(1, 0)).step(0, [higher, LINE])
        self.assertEqual(set(strong.episodes), {0})
        self.assertFalse(Listener('ear', capacity=(0, 1)).step(0, [replace(LINE, topic=None)]).episodes)

    def test_l3_05_indirect_protection_does_not_extend_read_rights(self):
        graph = {'worker': {'dependency'}, 'dependency': {0}, 'a': {'b'}, 'b': {'a'}}
        live = lifecycle.protected({0, 'a', 'b'}, {'worker'}, graph, {})
        self.assertEqual(live, {0})
        full = Listener('ear', capacity=(1, 1)).step(0, [LINE])
        held = full.step(0, [replace(LINE, receipt='new')], keep_alive=live)
        self.assertEqual(held.episodes[0].ceiling, DETAIL)
        self.assertEqual(held.episodes[1].ceiling, GIST)
        faded = held.step(248 * DAY, keep_alive=live)
        self.assertIn('details', faded.episodes[0].fields)
        self.assertNotIn('三千', str(faded.view(faded.now)))
        self.assertEqual((faded.episodes[0].stored, faded.episodes[0].ceiling), (DETAIL, GIST))
        later = faded.step(faded.now, [replace(LINE, receipt='late', at=faded.now)], keep_alive=live)
        self.assertEqual(later.episodes[2].stored, GIST)
        self.assertFalse(any(r['fidelity'] == 'verbatim' for r in later.view(later.now)['memories']))
        released = faded.step(faded.now)
        self.assertTrue(all(r.stored == GIST for r in released.episodes.values()))
        self.assertEqual(len(released.episodes), 1)
        expired = held.step(800 * DAY, keep_alive=live, keep_dormant={1})
        self.assertIn('details', expired.episodes[0].fields)
        self.assertEqual(expired.episodes[1].fields, {'edge': {}})
        self.assertFalse(expired.view(expired.now)['memories'])
        self.assertFalse(expired.step(expired.now).episodes)

    def test_l3_05_protection_and_conflict_abort_the_whole_batch(self):
        original = Listener('ear', capacity=(1, 0)).step(0, [LINE])
        before = deepcopy(vars(original))
        with self.assertRaisesRegex(ValueError, 'protected capacity'):
            original.step(1, [BOOK, replace(LINE, receipt='new')], keep_alive={0, 2})
        with self.assertRaisesRegex(ValueError, 'conflicting replay'):
            original.step(1, [BOOK, replace(LINE, receipt='new'), replace(LINE, words='改写')])
        self.assertEqual(vars(original), before)


class MeterTest(unittest.TestCase):
    def test_l3_06_detail_exit_replay_and_peak_correction(self):
        high = Reading('high', 0, 18)
        batch = [high, Reading('second', 0, 17), Reading('low', 0, 7), high, Reading('next', 1, 2)]
        for supported in (True, False):
            meter = Meter(retain_histogram=supported).step(batch, drop_details=True)
            self.assertEqual(meter.view(0), dict(total=42, peak=18, peak_available=True))
            self.assertFalse(meter.details)
            before = deepcopy(vars(meter))
            with self.assertRaisesRegex(ValueError, 'conflicting replay'):
                meter.step([Reading('extra', 1, 10), replace(high, value=20)])
            self.assertEqual(vars(meter), before)
            corrected = meter.step([Withdraw('high'), Withdraw('high'), high])
            self.assertEqual(corrected.view(0), dict(total=24, peak=17 if supported else None,
                                                    peak_available=supported))
            self.assertEqual(corrected.view(1), meter.view(1))
            self.assertFalse(corrected.details)

    def test_l3_06_tied_peak_and_overflow(self):
        meter = Meter(retain_histogram=True).step([Reading('a', 0, 8), Reading('b', 0, 8)], drop_details=True)
        self.assertEqual(meter.step([Withdraw('a')]).view(0), dict(total=8, peak=8, peak_available=True))
        with self.assertRaises(ValueError):
            meter.step([Reading('overflow', 0, canonical.MAX_INT)])
        self.assertEqual(meter.view(0)['total'], 16)
