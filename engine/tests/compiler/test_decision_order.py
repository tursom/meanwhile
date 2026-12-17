"""D5: same-minute evidence for one handoff, checked again before publication."""

from copy import copy
import json
import unittest
from unittest.mock import patch

from domains import retained, speech
from runtime import game, recall
import state
from test_local_matters import DAY, TAG, evidence, promise
from test_recall_pages import turn
from test_recognition import say
from test_spatial_actions import GIVE
import timeline

from .test_decision_evidence import CHECK, HEARD, MARKS, OFFER, REQUEST, marks, request_mark, resolve
from .test_deliberation import DecisionFixture, conditions
from .test_intention_binding import WHO, bound_frames, winner


REQUESTS = {REQUEST.format(m): m for m in MARKS}


class PrefixWitness(retained.MatterWitnesses):
    """Fixed trial: two prior promises, only speech and one proposed transfer."""

    def __init__(self, links, parent):
        super().__init__(links)
        link, = links
        self.target = link['key']
        self.parent = parent
        self.root = game._root(parent.hot, WHO)
        self.generation = parent.hot['generations']['character:' + WHO]
        self.heard = {}
        self.handoff = None

    def record(self, phase, key, result, *, dependencies=()):
        super().record(phase, key, result, dependencies=dependencies)
        if phase == 'dispatch' and isinstance(key, tuple) and key[0] == 'speech':
            self.heard[key[1]] = result.get(WHO)

    def capture(self, point, kind, key, at, value):
        super().capture(point, kind, key, at, value)
        if kind != 'action' or value['outcome']['type'] == speech.LOCAL:
            return
        if key != GIVE['id'] or value['action'] != 'inventory.Give' or self.handoff is not None:
            raise ValueError('unsupported action')
        # The handoff has been simulated, not published. Only preceding speech
        # could affect the parent's local evidence in this restricted scenario.
        _, group = winner(bound_frames(self.parent))
        book = self.parent.get(self.root + 'matters/1')
        entries = {k: book[k] for k in group}
        if len(entries) != 2 or any(e['due'] is not None or e['expires'] is not None for e in entries.values()):
            raise ValueError('expected two untimed alternatives')
        sample = copy(self.parent)
        sample.now = at
        original, _ = marks(sample, self.root, entries, request=False)
        proxy, = {e['proxy'] for e in entries.values()}
        table = self.parent.get(self.root + 'recognition/visual/1')
        prefix = point['turn']['outcomes'][:-1]
        seen = {}
        for ordinal, action in enumerate(prefix):
            row = self.heard.get(action['id'])
            if (row and row['generation'] == self.generation and row['precision'] == 'clear'
                    and table.get(row.get('visual_mark')) == proxy):
                seen[ordinal] = REQUESTS.get(row['words'])
        choices = {k for k, mark in original.items() if mark in seen.values()}
        if (not seen or None in original.values() or None in seen.values()
                or len(set(seen.values())) != 1 or choices != {self.target}):
            raise ValueError('no unique prior evidence')
        self.handoff = len(prefix), seen, proxy

    def verify(self, view, save, node):
        if self.handoff is None:
            raise ValueError('missing handoff')
        ordinal, seen, proxy = self.handoff

        def ingress(index):
            # Private Native receipt identity, never an input to the decision.
            origin = json.dumps(dict(node=node, ordinal=index, save_id=save), separators=(',', ':'))
            return view.get(f'@scope/ingress/{WHO}/{self.generation}/{origin}')

        decision = view.get(self.root + 'matters/1')[self.target]
        end = ingress(ordinal)
        if decision['status'] != 'fulfilled' or decision['decision'] != end:
            raise ValueError('wrong handoff receipt')
        active = retained.local(view, self.root)['active']
        now = view.hot['tracking']['turn']
        for index, mark in seen.items():
            seq = ingress(index)
            if seq is None or seq >= end or not active.get(str(seq), {}).get('detail'):
                raise ValueError('missing earlier reception')
            (_, row), = recall._read(view, WHO, self.root + recall.ROWS + '/', [seq], active)
            row = retained.available(row, active, automatic=True, turn=now, minute=view.now)
            item = retained.project(row, layered=True, turn=now, minute=view.now) if row else None
            if (not item or row['turn'] != now or row['precision'] != 'clear' or item['fidelity'] != 'verbatim'
                    or row.get('cues', {}).get('visual/1') != proxy or HEARD.get(item['summary']) != mark):
                raise ValueError('reception changed')


def checked(db, draft, *, key=TAG, preview=False, request='checked', expected=None):
    # Run a real candidate inside a disposable outer transaction, including for
    # the trial's dry run. Native preview alone doesn't expose the staged journal.
    with db:
        db.begin(write=True)
        info = db.info()
        branch = info['active']
        position = expected or info['branches'][branch]
        parent = timeline.local_reader(db, position['head'])
        links = [evidence(WHO, 'fulfill', key=key)]
        witness = PrefixWitness(links, parent)
        with patch.object(retained, 'MatterWitnesses', return_value=witness):
            receipt = db.play(draft, branch=branch, expected=position, request_id=request, matter_evidence=links)
        if not receipt['replayed']:
            node = receipt['result']['node']
            witness.verify(timeline.local_reader(db, node), info['save_id'], node)
        if preview:
            db.rollback()
        return receipt['result']


class OrderTest(DecisionFixture, unittest.TestCase):
    def pair(self, sound='open'):
        facts = state.initial(seed=19)
        if sound != 'open':
            facts['components']['character:anna']['play.SensoryDeprivation'] = dict(
                sight='open', sound=sound, touch='open', speech='open', mobility='limited',
                state='active', safe_signal='暂停', duration=10)
        return self.start(*(promise(i, words=OFFER.format(m)) for i, m in enumerate(MARKS)),
                          changes=conditions(), facts=facts,
                          links=[evidence(WHO), evidence(WHO, key='second', source='line1')])

    def rejected(self, *actions, error='no unique prior evidence', minutes=0):
        before = self.db.info()
        head = before['branches'][before['active']]['head']
        parent = timeline.local_reader(self.db, head)
        root = game._root(parent.hot, WHO)
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, error):
                checked(self.db, turn(*actions, minutes=minutes), preview=preview)
            self.assertEqual(self.db.info(), before)
            self.assertIsNone(self.db.receipt('checked'))
            view = timeline.local_reader(self.db, timeline.active(self.db)[1])
            self.assertEqual(view.full(), parent.full())
            self.assertEqual(view.get(root + 'matters/1'), parent.get(root + 'matters/1'))
            self.assertEqual(view.memories(WHO), parent.memories(WHO))

    def test_same_minute_order_preview_and_replay(self):
        self.pair()
        before = self.db.info()
        self.rejected(GIVE, request_mark('红线'))
        draft = turn(request_mark('红线'), GIVE, minutes=0)
        trial = checked(self.db, draft, preview=True)
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('checked'))
        result = checked(self.db, draft)
        self.assertEqual(result, trial)
        self.assertEqual([r['at'] for r in result['outcomes']], [0, 0])
        after = self.db.info()
        self.assertEqual(checked(self.db, draft, expected=before['branches']['main']), result)
        self.assertEqual(self.db.info(), after)
        view = timeline.local_reader(self.db, result['node'])
        self.assertEqual(len(view.memories(WHO)), 4)
        self.assertIn('polar_bear_doll', view.full()['characters']['tursom']['inventory'])

    def test_native_control_accepts_both_orders_without_the_guard(self):
        self.pair()
        parent = timeline.active(self.db)[1]
        red = request_mark('红线')
        for branch, actions, index in [('early', (red, GIVE), 3), ('late', (GIVE, red), 2)]:
            timeline.mark(self.db, branch, parent, branch=True)
            view = self.play(*actions, links=[evidence(WHO, 'fulfill')])
            entry = view.get(game._root(view.hot, WHO) + 'matters/1')[TAG]
            self.assertEqual((entry['status'], entry['decision']), ('fulfilled', index))
            self.assertEqual([row['at'] for row in view.full()['turn']['outcomes']], [0, 0])

    def test_only_prior_conflicts_matter(self):
        self.pair()
        red, blue = request_mark('红线'), request_mark('蓝线', 1)
        self.rejected(red, blue, GIVE)
        self.rejected(blue, GIVE, red)
        result = checked(self.db, turn(red, GIVE, blue, minutes=0))
        view = timeline.local_reader(self.db, result['node'])
        self.assertIn('蓝线', view.memories(WHO)[-1]['summary'])
        book = view.get(game._root(view.hot, WHO) + 'matters/1')
        self.assertEqual((book[TAG]['status'], book['second']['status']), ('fulfilled', 'open'))

    def test_earlier_but_not_heard_is_not_evidence(self):
        for sound in ('reduced', 'blocked'):
            self.pair(sound)
            self.rejected(request_mark('红线'), GIVE)

    def test_previous_turn_and_faded_original_are_insufficient(self):
        self.pair()
        self.play(request_mark('红线'))
        self.rejected(GIVE)
        self.rejected(request_mark('红线'), GIVE, minutes=248 * DAY)

    def test_capacity_boundary_distinguishes_sampling_from_settling_a_prefix(self):
        view = self.pair()
        for size in (32, 32, 32, 30):
            view = self.play(*(say(i) for i in range(size)))
        root = game._root(view.hot, WHO)
        active = retained.local(view, root)['active']
        self.assertEqual(sum(slot['detail'] for slot in active.values()), 128)
        self.assertTrue(active['0']['detail'])
        head = timeline.active(self.db)[1]
        red = request_mark('红线')
        # The trial gate combines parent retention with live speech, not an
        # intermediate retention settlement. This is a counterexample, not policy.
        result = checked(self.db, turn(red, GIVE, minutes=0))
        together = timeline.local_reader(self.db, result['node'])
        self.assertEqual(together.get(root + 'matters/1')[TAG]['status'], 'fulfilled')
        self.assertFalse(retained.local(together, root)['active']['0']['detail'])
        timeline.mark(self.db, 'split', head, branch=True)
        prefix = self.play(red)
        self.assertEqual(prefix.now, together.now)
        self.assertFalse(retained.local(prefix, root)['active']['0']['detail'])
        self.assertEqual(resolve(prefix, request=True), CHECK)

    def test_host_cannot_substitute_the_other_promise(self):
        self.pair()
        self.rejected(request_mark('蓝线'), GIVE)
        result = checked(self.db, turn(request_mark('蓝线'), GIVE, minutes=0), key='second')
        view = timeline.local_reader(self.db, result['node'])
        self.assertEqual(view.get(game._root(view.hot, WHO) + 'matters/1')['second']['status'], 'fulfilled')

    def test_sample_and_accepted_receipt_must_agree(self):
        self.pair()
        settle = self.db._settle

        def alter(candidate, raw, preview):
            proposed = json.loads(raw)
            deliveries = proposed['journal']['deliveries']
            if change == 'remove':
                deliveries[0]['audience'].pop(WHO)
            elif change == 'reverse':
                deliveries.reverse()
            else:
                deliveries[0]['audience'][WHO]['words'] = REQUEST.format('蓝线')
            return settle(candidate, json.dumps(proposed), preview)

        for change in ('remove', 'reverse', 'replace'):
            with self.subTest(change=change), patch.object(self.db, '_settle', alter):
                reason = 'reception changed' if change == 'replace' else 'missing earlier reception'
                self.rejected(request_mark('红线'), GIVE, error=reason)
