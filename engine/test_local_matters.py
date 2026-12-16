"""Trusted delivery confirmations are independent of recall and of the other party."""

from contextlib import closing
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from meanwhile_native import ConflictError
from native_db import temporary
import state
import story
from test_recall_pages import ROOT, turn
from test_recognition import say
from test_spatial_actions import GIVE, action
import timeline


DAY = 1440
TAG = 'private-trial-key'
BOOK = ROOT + 'matters/1'


def promise(index=0, *, reverse=False, words='我答应把北极熊玩偶给你，记号8731。'):
    a, b = ('tursom', 'anna') if reverse else ('anna', 'tursom')
    return dict(say(index), roles=dict(actor='character:' + a, addressee='character:' + b, room='scene:street'),
                params=dict(words=words), expected_generations=dict(addressee=1))


def evidence(who='tursom', op='confirm', *, key=TAG, source=None, revision=None, **terms):
    if op == 'confirm':
        terms.setdefault('item', 'polar_bear_doll')
    return dict(subject=who, key=key, action=source or ('act' if op == 'fulfill' else 'line0'),
                revision=(0 if op == 'confirm' else 1) if revision is None else revision, change=dict(op=op, **terms))


class MatterTest(unittest.TestCase):
    def start(self, facts=None, *, enabled=True):
        self.db = self.enterContext(closing(temporary()))
        timeline.start(self.db, facts or state.initial(seed=19), local_matters=enabled, layered_recall=True)

    def play(self, *actions, links=None, minutes=0, **updates):
        info = self.db.info()
        branch = info['active']
        receipt = self.db.play(turn(*actions, minutes=minutes, **updates), branch=branch,
                               expected=info['branches'][branch], request_id=f"turn{info['next']}", matter_evidence=links)
        return timeline.local_reader(self.db, receipt['result']['node'])

    def rows(self, view, who='tursom'):
        return view.cognition(who)['matters']['rows']

    def context(self, *args):
        cmd = story.command_parser().parse_args(['context', *args])
        lines = []
        meta = story.execute(self.db, Path('trial.sqlite'), cmd, emit=lambda *parts: lines.append(' '.join(map(str, parts))))
        return meta, lines

    def test_confirmation_cannot_bind_an_item_created_after_dispatch(self):
        self.start()
        draft = turn(promise(words='还你蓝色笔记本。'), changes={'items': {'book': {'name': '蓝色笔记本'}}})
        before = self.db.info()
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, '确认时标的物品不存在'):
                self.db.play(draft, branch='main', expected=before['branches']['main'], request_id='late',
                             matter_evidence=[evidence(item='book')], preview=preview)
            self.assertEqual(self.db.info(), before)
            self.assertIsNone(self.db.receipt('late'))
        self.play(changes=draft['changes'])
        view = self.play(promise(words='还你蓝色笔记本。'), links=[evidence(item='book')])
        self.assertEqual(self.rows(view)[0]['item'], '蓝色笔记本')

    def test_missing_or_changed_witness_rejected_before_publish(self):
        self.start()
        settle = self.db._settle
        for field in ('at', 'generation', 'name'):
            def tamper(candidate, raw, preview):
                proposed = json.loads(raw)
                proposed['journal']['matter_witnesses']['line0']['polar_bear_doll'].pop(field)
                return settle(candidate, json.dumps(proposed), preview)
            with patch.object(self.db, '_settle', tamper), self.assertRaises(ValueError):
                self.play(promise(), links=[evidence()])
            self.assertEqual(timeline.active(self.db)[1], 0)

    def test_read_only_candidate_uses_all_entries_not_two_display_rows(self):
        self.start()
        incoming = [promise(i, reverse=True, words='行李箱') for i in (0, 1)]
        links = [evidence('anna', key=str(i), item='suitcase', source=f'line{i}', due=i) for i in (0, 1)]
        links.append(evidence('anna', source='line2', due=2, expires=10))
        view = self.play(*incoming, promise(2), links=links)
        self.assertEqual([r['direction'] for r in self.rows(view, 'anna')], ['receive', 'receive'])
        before = self.db.info()
        candidate, = view.delivery_candidates('anna')
        self.assertEqual(candidate['item'], '北极熊玩偶')
        self.assertNotIn(TAG, str(candidate))
        self.assertFalse(view.delivery_candidates('tursom'))
        self.assertEqual(self.db.info(), before)
        self.assertFalse(self.play(minutes=10).delivery_candidates('anna'))
        timeline.mark(self.db, 'side', 1, branch=True)
        self.assertFalse(self.play(promise(), links=[evidence('anna', 'dispute')]).delivery_candidates('anna'))
        timeline.mark(self.db, 'away', 1, branch=True)
        self.assertFalse(self.play(routes={'tursom': ['cafe']}).delivery_candidates('anna'))
        self.assertEqual(view.delivery_candidates('anna'), [candidate])

    def test_unlinked_actions_no_inference_and_legacy_denies(self):
        self.start()
        self.assertFalse(self.rows(self.play(promise())))
        confirmed = self.play(promise(), links=[evidence()])
        self.assertEqual(self.rows(confirmed)[0]['direction'], 'receive')
        self.assertFalse(self.rows(confirmed, 'anna'))
        self.assertEqual(self.rows(self.play(GIVE)), self.rows(confirmed))
        self.start(enabled=False)
        with self.assertRaises(ValueError):
            self.play(promise(), links=[evidence()])
        self.assertNotIn('matters', self.play(promise()).cognition('tursom'))

    def test_competing_proposals_do_not_grant_actions_or_expose_bindings(self):
        self.start()
        original = self.play(promise(), promise(1), links=[evidence('anna', due=0),
                             evidence('anna', source='line1', key='other', due=1, expires=3)])
        both = self.play(promise(reverse=True), links=[evidence('anna', 'dispute', key='other')])
        early = both.behavior_candidates('anna')
        self.assertTrue(early['truncated'])
        self.assertEqual(early['rows'][0]['kind'], 'consider_delivery')
        self.assertEqual(early['rows'][0]['basis'], dict(held=True, due=1))
        equal = self.play(minutes=1)
        before = self.db.info()
        picked = equal.behavior_candidates('anna', limit=2)
        self.assertEqual([r['kind'] for r in picked['rows']], ['consider_clarification', 'consider_delivery'])
        self.assertEqual(picked['rows'][0]['basis'], dict(disputed=True, due=1))
        self.assertFalse(picked['truncated'])
        self.assertEqual(equal.behavior_candidates('anna')['rows'], picked['rows'][:1])
        self.assertEqual(equal.behavior_candidates('tursom')['rows'], [])
        self.assertEqual(len(original.delivery_candidates('anna')), 2)
        for forbidden in (TAG, 'other', 'polar_bear_doll', 'character:', '8731'):
            self.assertNotIn(forbidden, str(picked))
        self.assertEqual(self.db.info(), before)
        self.assertEqual(len(equal.delivery_candidates('anna')), 1)
        self.assertEqual(self.play(minutes=2).behavior_candidates('anna')['rows'], picked['rows'][1:])
        self.assertEqual(both.behavior_candidates('anna'), early)
        self.assertFalse(self.play(GIVE).behavior_candidates('anna')['rows'])
        with self.assertRaises(ValueError):
            both.behavior_candidates('anna/1')
        both.now += 1
        with self.assertRaises(ValueError):
            both.behavior_candidates('anna')

    def test_competition_never_uses_item_identity_to_break_a_tie(self):
        self.start()
        view = self.play(promise(), promise(1), links=[evidence('anna'),
                         evidence('anna', source='line1', key='second')])
        result = view.behavior_candidates('anna', limit=2)
        only, = result['rows']
        self.assertEqual(only['count'], 2)
        self.assertFalse(result['truncated'])
        self.assertTrue(view.behavior_candidates('anna')['truncated'])
        self.start(enabled=False)
        with self.assertRaises(ValueError):
            self.play(promise()).behavior_candidates('anna')

    def test_loss_reunion_independent_fulfillment_and_fork(self):
        self.start()
        start = self.play(promise(), links=[evidence(p, due=900 * DAY) for p in ('anna', 'tursom')])
        self.assertEqual(self.rows(start, 'anna')[0]['direction'], 'give')
        away = self.play(routes={'anna': ['cafe']}, minutes=800 * DAY)
        self.assertFalse(self.rows(away))
        away.now = 900 * DAY
        self.assertTrue(self.rows(away)[0]['due'])
        together = self.play(routes={'anna': ['street']})
        self.assertFalse(together.memories('tursom'))
        self.assertFalse(self.rows(together)[0]['due'])
        _, lines = self.context()
        self.assertNotIn('8731', str(lines))
        self.assertNotIn(TAG, str(lines))
        self.assertEqual(next(json.loads(s) for s in lines if s.startswith('{"memories":'))['matters']['rows'],
                         self.rows(together))
        partial = self.play(GIVE, links=[evidence('anna', 'fulfill')])
        self.assertFalse(self.rows(partial, 'anna'))
        self.assertEqual(self.rows(partial), self.rows(together))
        timeline.mark(self.db, 'both', 3, branch=True)
        both = self.play(GIVE, links=[evidence(p, 'fulfill') for p in ('anna', 'tursom')])
        self.assertFalse(self.rows(both) or self.rows(both, 'anna'))
        self.assertEqual(both.get(BOOK)[TAG]['status'], 'fulfilled')
        self.assertEqual(partial.get(BOOK)[TAG]['status'], 'open')

    def test_revision_dispute_and_cancellation_are_local(self):
        self.start()
        self.play(promise(), links=[evidence('anna'), evidence()])
        disputed = self.play(promise(reverse=True, words='这件事需要核对。'), links=[evidence(op='dispute')])
        row, = self.rows(disputed)
        self.assertEqual(row['status'], 'disputed')
        self.assertNotIn('direction', row)
        self.assertEqual(self.rows(disputed, 'anna')[0]['status'], 'open')
        with self.assertRaises(ValueError):
            self.play(promise(), links=[evidence(op='cancel')])
        with self.assertRaises(ValueError):
            self.play(GIVE, links=[evidence(op='fulfill', revision=2)])
        closed = self.play(promise(), links=[evidence(op='cancel', revision=2)])
        self.assertFalse(self.rows(closed))
        self.assertEqual(closed.get(BOOK)[TAG]['revision'], 3)
        _, lines = self.context()
        self.assertNotIn(TAG, str(lines))

    def test_deadline_expiry_display_limit_and_order(self):
        self.start()
        links = [evidence(key=str(i), source=f'line{i}', due=due, expires=10) for i, due in enumerate([None, 7, 3])]
        first = self.play(*(promise(i) for i in range(3)), links=links[::-1])
        self.assertEqual([r['due_minute'] for r in self.rows(first)], [3, 7])
        self.assertTrue(first.cognition('tursom')['matters']['truncated'])
        self.assertEqual(len(first.get(BOOK)), 3)
        self.assertTrue(self.rows(self.play(minutes=3))[0]['due'])
        before, _ = self.context()
        with self.assertRaises(ValueError):
            self.play(GIVE, minutes=7, links=[evidence(op='fulfill', key='2')])
        self.assertFalse(self.rows(self.play(minutes=7)))
        meta, lines = self.context('--since', before['cursor'])
        self.assertEqual(meta['mode'], 'delta')
        self.assertEqual(json.loads(lines[-1])['changed']['matters']['rows'], [])

    def test_wrong_receipt_or_item_rolls_back_the_whole_turn(self):
        self.start()
        first = self.play(promise(), links=[evidence()])
        expected = self.db.info()
        for act, link in [(action('inventory.Give', item='cigarette', recipient='tursom'), evidence(op='fulfill')),
                          (GIVE, evidence(op='fulfill', source='other')),
                          (promise(), evidence(op='fulfill', source='line0')),
                          (say(0), evidence(key='new')),
                          (promise(words='什么都没提。'), evidence(key='other'))]:
            with self.subTest(action=act['type']), self.assertRaises(ValueError):
                self.play(act, links=[link])
            self.assertEqual(self.db.info(), expected)
        self.assertEqual(self.db.read(1), first.full())
        self.assertFalse(self.rows(self.play(GIVE, links=[evidence(op='fulfill')])))

    def test_actual_order_and_one_handoff_cannot_resolve_two_obligations(self):
        self.start()
        first = evidence(key='a')
        second = evidence(key='b', source='line1')
        paid = evidence(key='a', op='fulfill')
        with self.assertRaises(ValueError):
            self.play(promise(), promise(1), GIVE, links=[first, second, paid, dict(paid, key='b')])
        self.assertEqual(timeline.active(self.db)[1], 0)
        view = self.play(promise(), promise(1), GIVE, links=[paid, second, first])
        self.assertEqual(view.get(BOOK)['a']['status'], 'fulfilled')
        self.assertEqual(view.get(BOOK)['b']['status'], 'open')
        self.assertEqual(len(self.rows(view)), 1)

    def test_no_delivery_no_confirmation_even_with_addressee(self):
        facts = state.initial(seed=19)
        facts['components']['character:tursom']['play.SensoryDeprivation'] = dict(
            sight='open', sound='blocked', touch='open', speech='open', mobility='limited',
            state='active', safe_signal='暂停', duration=10)
        self.start(facts)
        with self.assertRaises(ValueError):
            self.play(promise(), links=[evidence('anna'), evidence()])
        self.assertEqual(timeline.active(self.db)[1], 0)
        view = self.play(promise(), links=[evidence('anna')])
        self.assertFalse(self.rows(view))
        self.assertEqual(len(self.rows(view, 'anna')), 1)

    def test_preview_replay_conflicting_link_and_private_guard(self):
        self.start()
        draft = turn(promise(), minutes=0)
        opts = dict(branch='main', expected=self.db.info()['branches']['main'], request_id='test')
        links = [evidence(), evidence()]
        with self.assertRaises(ValueError):
            self.db.play(draft, matter_evidence=[evidence(), evidence(key='other')], **opts)
        trial = self.db.play(draft, preview=True, matter_evidence=links, **opts)
        self.assertEqual(timeline.active(self.db)[1], 0)
        result = self.db.play(draft, matter_evidence=links, **opts)
        self.assertEqual(trial['result'], result['result'])
        self.assertTrue(self.db.play(draft, matter_evidence=links, **opts)['replayed'])
        with self.assertRaises(ConflictError):
            self.db.play(draft, matter_evidence=[evidence(due=30)], **opts)
        self.assertNotIn(TAG, str(self.db.read(1)))
        self.assertNotIn(TAG, str(result))
        settle = self.db._settle

        def tamper(candidate, raw, preview):
            proposed = json.loads(raw)
            proposed['private'][BOOK][TAG]['status'] = 'fulfilled'
            return settle(candidate, json.dumps(proposed), preview)

        with patch.object(self.db, '_settle', tamper), self.assertRaisesRegex(ValueError, 'engine-owned'):
            self.play(GIVE, links=[evidence(op='fulfill')])
        self.assertEqual(timeline.active(self.db)[1], 1)
