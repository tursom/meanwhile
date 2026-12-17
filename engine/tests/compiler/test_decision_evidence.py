"""D4: what can distinguish tied deliveries from the actor's current evidence?"""

import unittest
from unittest.mock import patch

from domains import recognition, retained
from meanwhile_native import ConflictError
from observation import ObserverContext
from runtime import game, recall
import state
from test_local_matters import DAY, TAG, evidence, promise
from test_recall_pages import turn
from test_recognition import say
from test_spatial_actions import GIVE
import timeline

from .test_deliberation import DecisionFixture, conditions
from .test_intention_binding import WHO, bound_frames, winner


# Fixture-only vocabulary. No parsing of arbitrary prose, event labels or action drafts.
MARKS = ('红线', '蓝线')
OFFER = '我答应把带{}的北极熊玩偶给你。'
REQUEST = '我说的是带{}的那次。'
OWN = {'我说过：“' + OFFER.format(mark) + '”': mark for mark in MARKS}
HEARD = {'听到有人说：“' + REQUEST.format(mark) + '”': mark for mark in MARKS}
CHECK = ('check', None)


def marks(view, root, entries, *, request):
    """Only a detailed local account can attest a mark. Never fetch an old gist's quote."""
    active = retained.local(view, root)['active']
    now = view.hot['tracking']['turn']
    targets = {entry['seq'] for entry in entries.values()}
    ids = sorted(int(seq) for seq, slot in active.items() if slot['detail'] and
                 (int(seq) in targets or (request and slot['turn'] == now)))
    peers = {entry['proxy'] for entry in entries.values()}
    original, heard = {}, set()
    for _, row in recall._read(view, WHO, root + recall.ROWS + '/', ids, active):
        row = retained.available(row, active, automatic=True, turn=now, minute=view.now)
        if not row or row.get('cues', {}).get('visual/1') not in peers:
            continue
        item = retained.project(row, layered=True, turn=now, minute=view.now)
        if not item or item['fidelity'] != 'verbatim' or item['source'] != 'perceived':
            continue
        if row['precision'] == 'self' and row['seq'] in targets:
            original[row['seq']] = OWN.get(item['summary'])
        if request and row['turn'] == now and row['precision'] == 'clear' and row['seq'] > max(targets):
            heard.add(HEARD.get(item['summary']))
    return {k: original.get(e['seq']) for k, e in entries.items()}, heard


def resolve(view, *, deadline=False, request=False, visual=False):
    """Trusted discrimination probe. No execution, no grants, no persistent intent."""
    frames = bound_frames(view)
    _, group = winner(frames)
    if not group:
        return 'no_delivery', None
    root = game._root(view.hot, WHO)
    book = view.get(root + 'matters/1')
    entries = {k: book[k] for k in group}
    possible = set(group)
    if deadline:
        # Extra trial grant: earliest explicit deadline among the D3 winners.
        due = {k: entry['due'] for k, entry in entries.items()}
        if None in due.values():
            return CHECK
        first = min(due.values())
        possible = {k for k, value in due.items() if value == first}
    if request or visual:
        original, heard = marks(view, root, entries, request=request)
        if request:
            # Unknown is not negative evidence. A forgotten competitor could also match.
            if len(heard) != 1 or None in heard or None in original.values():
                return CHECK
            possible &= {k for k, mark in original.items() if mark in heard}
    if len(possible) != 1:
        return CHECK
    key, = possible
    ctx = ObserverContext(view.full(), WHO)
    held = {item for item in ctx.held if ctx.names[item] == frames[key]['item']}
    if visual:
        if not ctx.sight or not original[key]:
            return CHECK
        features = {item: recognition._text(ctx, item, 'observable').get('visual_mark') for item in held}
        if not all(features.values()):
            return CHECK
        held = {item for item, value in features.items() if recognition._key(value) == original[key]}
    # The world reference can veto a mismatch, never choose between two objects.
    if len(held) != 1 or entries[key]['item'][0] not in held:
        return CHECK
    return 'identified', key


def request_mark(mark, index=0):
    return promise(index, reverse=True, words=REQUEST.format(mark))


class EvidenceTest(DecisionFixture, unittest.TestCase):
    def pair(self, *, due=(None, None), labels=MARKS, facts=None):
        links = [evidence(WHO, due=due[0]), evidence(WHO, key='second', source='line1', due=due[1])]
        return self.start(*(promise(i, words=OFFER.format(mark)) for i, mark in enumerate(labels)),
                          changes=conditions(), facts=facts, links=links)

    def test_deadline_is_an_independent_grant_not_recovered_words(self):
        view = self.pair(due=(5, 3))
        for day in (248, 568):
            view = self.play(minutes=day * DAY - view.now)
            self.assertEqual(resolve(view), CHECK)
            self.assertEqual(resolve(view, deadline=True), ('identified', 'second'))
            self.assertEqual([m['fidelity'] for m in view.memories(WHO)], ['gist', 'gist'] if day == 248 else [])
        for due in ((5, 5), (5, None)):
            self.assertEqual(resolve(self.pair(due=due), deadline=True), CHECK)

    def test_current_speech_cannot_restore_the_lost_link(self):
        self.pair()
        self.play(minutes=247 * DAY)
        fresh = self.play(request_mark('红线'))
        self.assertEqual(resolve(fresh, request=True), ('identified', TAG))
        self.play(minutes=DAY)
        faded = self.play(request_mark('红线'))
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            self.assertEqual(resolve(faded, request=True), CHECK)
        reads = [path for call in calls.call_args_list for path in call.kwargs.get('keys', ())
                 if '/observations/rows/' in path]
        self.assertEqual(reads, [game._root(faded.hot, WHO) + f'observations/rows/{3:020}'])
        self.assertEqual([m['fidelity'] for m in faded.memories(WHO)[:2]], ['gist', 'gist'])
        self.assertEqual(resolve(fresh, request=True), ('identified', TAG))

    def test_a_forgotten_alternative_is_not_a_negative_match(self):
        self.start(promise(words=OFFER.format('蓝线')), changes=conditions())
        self.play(minutes=248 * DAY)
        self.play(promise(words=OFFER.format('蓝线')), links=[evidence(WHO, key='new')])
        view = self.play(request_mark('蓝线'))
        self.assertEqual([m['fidelity'] for m in view.memories(WHO)], ['gist', 'verbatim', 'verbatim'])
        self.assertEqual(resolve(view, request=True), CHECK)

    def test_only_an_unambiguous_current_request_can_narrow_the_group(self):
        self.pair(due=(0, 1))
        self.play(minutes=1)
        view = self.play(request_mark('蓝线'))
        before = self.db.info()
        self.assertEqual(resolve(view), CHECK)
        self.assertEqual(resolve(view, request=True), ('identified', 'second'))
        self.assertEqual(resolve(view, request=True, deadline=True), CHECK)
        self.assertEqual(self.db.info(), before)
        self.assertEqual(resolve(self.play(), request=True), CHECK)
        both = self.play(request_mark('红线'), request_mark('蓝线', 1))
        self.assertEqual(resolve(both, request=True), CHECK)
        self.pair(labels=('蓝线', '蓝线'))
        self.assertEqual(resolve(self.play(request_mark('蓝线')), request=True), CHECK)

    def test_a_speakers_account_is_not_the_listeners(self):
        for sound in ('blocked', 'reduced'):
            facts = state.initial(seed=19)
            facts['components']['character:anna']['play.SensoryDeprivation'] = dict(
                sight='open', sound=sound, touch='open', speech='open', mobility='limited',
                state='active', safe_signal='暂停', duration=10)
            self.pair(facts=facts)
            view = self.play(request_mark('红线'))
            self.assertIn(REQUEST.format('红线'), str(view.memories('tursom')))
            self.assertNotIn(REQUEST.format('红线'), str(view.memories(WHO)))
            self.assertEqual(resolve(view, request=True), CHECK)

    def twins(self, left='红线', right='蓝线', *, audience='observable'):
        facts = state.initial(seed=19)
        first, second = (facts['items'][k] for k in ('polar_bear_doll', 'cigarette'))
        second['name'] = first['name']
        mark = first['extensions']['visual_mark']
        mark['value'] = left
        second['extensions']['visual_mark'] = dict(mark, value=right, audience=audience)
        return self.start(promise(words=OFFER.format('红线')), changes=conditions(), facts=facts)

    def test_held_mark_needs_a_current_visible_and_consistent_mapping(self):
        view = self.twins()
        self.assertEqual(resolve(view), CHECK)
        self.assertEqual(resolve(view, visual=True), ('identified', TAG))
        for other in (self.twins(right='红线'), self.twins(audience='self'), self.twins('蓝线', '红线')):
            self.assertEqual(resolve(other, visual=True), CHECK)

    def test_capacity_loss_before_any_clock_deadline(self):
        view = self.twins()
        for count in (32, 32, 32, 31):
            view = self.play(*(say(i) for i in range(count)))
        self.assertEqual(view.now, 0)
        self.assertNotIn('红线', str(view.memories(WHO, 100)))
        self.assertEqual(resolve(view, visual=True), ('identified', TAG))
        crowded = self.play(say(0))
        self.assertEqual(crowded.now, 0)
        active = retained.local(crowded, game._root(crowded.hot, WHO))['active']
        self.assertFalse(active['0']['detail'])
        self.assertEqual(resolve(crowded, visual=True), CHECK)

    def test_a_stale_identification_cannot_justify_a_later_handoff(self):
        view = self.twins()
        fresh = self.play(minutes=248 * DAY - 1)
        status, key = resolve(fresh, visual=True)
        self.assertEqual((status, key), ('identified', TAG))
        opts = dict(branch='main', expected=self.db.info()['branches']['main'], request_id='handoff',
                    matter_evidence=[evidence(WHO, 'fulfill', key=key)])
        draft = turn(GIVE, minutes=0)
        self.db.play(draft, preview=True, **opts)
        faded = self.play(minutes=1)
        with self.assertRaises(ConflictError):
            self.db.play(draft, **opts)
        self.assertEqual(resolve(faded, visual=True), CHECK)
        self.assertEqual(faded._matter_frames(WHO), view._matter_frames(WHO))
        self.assertIsNone(self.db.receipt('handoff'))

    def test_same_revision_can_cross_the_detail_boundary_before_dispatch(self):
        self.twins()
        parent = self.play(minutes=248 * DAY - 1)
        self.assertEqual(resolve(parent, visual=True), ('identified', TAG))
        before = self.db.info()
        root = game._root(parent.hot, WHO)
        seq = str(parent.get(root + 'matters/1')[TAG]['seq'])
        capture = retained.MatterWitnesses.capture

        def require_detail(recorder, point, kind, key, at, value):
            capture(recorder, point, kind, key, at, value)
            if kind == 'action' and key == GIVE['id']:
                # One action, unchanged surroundings, only time can invalidate the sample.
                active = retained.local(parent, root, minute=at)['active']
                if not active.get(seq, {}).get('detail'):
                    raise ValueError('expired discrimination evidence')

        opts = dict(branch='main', expected=before['branches']['main'], matter_evidence=[evidence(WHO, 'fulfill')])
        with patch.object(retained.MatterWitnesses, 'capture', require_detail):
            self.db.play(turn(GIVE, minutes=0), preview=True, request_id='early', **opts)
            for preview in (True, False):
                with self.assertRaisesRegex(ValueError, 'expired discrimination evidence'):
                    self.db.play(turn(GIVE, minutes=1), preview=preview, request_id='late', **opts)
                self.assertEqual(self.db.info(), before)
                self.assertIsNone(self.db.receipt('late'))
        # Control: /6 accepts a trusted association without that extra condition.
        result = self.db.play(turn(GIVE, minutes=1), request_id='unrestricted', **opts)['result']
        self.assertEqual(result['outcomes'][0]['at'], 248 * DAY)
        done = timeline.local_reader(self.db, result['node'])
        self.assertEqual(done.get(root + 'matters/1')[TAG]['status'], 'fulfilled')
        self.assertEqual(done.memories(WHO)[0]['fidelity'], 'gist')
