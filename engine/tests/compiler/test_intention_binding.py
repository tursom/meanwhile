"""D3: bind only a unique authorized delivery class, never a display position."""

from collections import Counter
from dataclasses import replace
from itertools import permutations
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from compiler import canonical
from domains import recognition, retained
from observation import ObserverContext
from runtime import candidates, game
import state
from test_local_matters import TAG, evidence, promise
from test_spatial_actions import GIVE
import timeline

from .test_deliberation import DECISIONS, DecisionFixture, Motive, conditions, deliberate, judgment
from .test_intention import Intention, readiness, stop_reason


WHO = 'anna'


def bound_frames(view, *, pause_at=80):
    """Reference adapter. The /6 selector doesn't expose bindings to the VM."""
    expected = view._matter_frames(WHO)
    facts = view.full()
    evaluate = judgment(facts, WHO, Motive(), pause_at=pause_at)
    visible = recognition.marks(facts, WHO)
    root = game._root(view.hot, WHO)
    book = root + 'matters/1'
    proxies = root + 'recognition/visual/1'
    marks = view.get(proxies)
    source, frames = [], {}
    # Partition only the pointwise eligibility stage. Check the full multiset,
    # including duplicates and ineligible frames, before the single ranking.
    for key, entry in (view.get(book) or {}).items():
        part = SimpleNamespace(now=view.now, get={book: {key: entry}, proxies: marks}.get)
        rows = retained.matter_frames(part, root, visible, facts, WHO)
        source.extend(rows)
        for rule, local in candidates._offers(retained.MATTER_CHOICES, rows, complete=True):
            if key in frames:
                raise ValueError('multiple offers per matter')
            frames[key] = evaluate(rule, local)
    if Counter(map(canonical.canonical_bytes, source)) != Counter(map(canonical.canonical_bytes, expected)):
        raise ValueError('incomplete binding projection')
    return frames


def winner(frames):
    # Only D1's deliver rule: its score and priority are fixed by (kind, due).
    # Keep all members of the class, even if top-1 returns count=1.
    groups = {}
    for key, frame in frames.items():
        for rule, eligible in candidates._offers(DECISIONS, [frame], complete=True):
            if rule.kind == 'deliver':
                group = (eligible['item'], eligible['feature'], eligible['due'])
                groups.setdefault(group, set()).add(key)
    result = candidates.select(DECISIONS, list(frames.values()), complete=True, limit=1)
    if not result['rows'] or result['rows'][0]['kind'] != 'deliver':
        return result, frozenset()
    row, = result['rows']
    group = (row['fields']['item'], row['fields']['feature'], row['basis']['due'])
    return result, frozenset(groups[group])


def consider(db, prior=None):
    """Test-only host result. Neither the reason nor the cursor goes to the player."""
    info = db.info()
    node = info['branches'][info['active']]['head']
    view = timeline.local_reader(db, node)
    if prior:
        if prior.save != info['save_id'] or timeline.parent(db, node) != prior.node:
            raise ValueError('wrong predecessor')
        if reason := stop_reason(view, prior):
            return reason, None
    frames = bound_frames(view, pause_at=76 if prior and prior.paused else 80)
    _, members = winner(frames)
    if prior:
        if prior.key not in frames:
            return 'unavailable', None
        gate = readiness(frames[prior.key])
        if gate not in ('paused', 'ready'):
            return gate, None
        prior = replace(prior, node=node, paused=gate == 'paused')
        if prior.paused:
            return 'paused', prior
        if prior.key not in members:
            return 'waiting', prior
    if not members:
        return 'no_delivery', None
    if len(members) != 1:
        return 'ambiguous_matter', prior
    key, = members
    ctx = ObserverContext(view.full(), WHO)
    if sum(ctx.names[item] == frames[key]['item'] for item in ctx.held) != 1:
        return 'ambiguous_item', prior
    if prior is None:
        scope = game._root(view.hot, WHO)
        entry = view.get(scope + 'matters/1')[key]
        prior = Intention(info['save_id'], node, scope, key, entry['revision'], view.now + 10)
    return 'ready', prior


class BindingTest(DecisionFixture, unittest.TestCase):
    def test_top_one_count_fails_to_distinguish_two_different_populations(self):
        view = self.start(promise(), promise(1), changes=conditions(),
                          links=[evidence(WHO, due=0), evidence(WHO, key='second', due=3, source='line1')])
        before = deliberate(view, WHO)
        self.assertEqual((before['rows'][0]['count'], before['truncated']), (1, True))
        reason, original = consider(self.db)
        self.assertEqual((reason, original.key), ('ready', TAG))
        tied = self.play(minutes=3)
        self.assertEqual(deliberate(tied, WHO), before)
        self.assertEqual(consider(self.db), ('ambiguous_matter', None))
        reason, held = consider(self.db, original)
        self.assertEqual((reason, held.key), ('ambiguous_matter', TAG))
        self.play(promise(), links=[evidence(WHO, 'cancel', key='second')])
        reason, resumed = consider(self.db, held)
        self.assertEqual((reason, resumed.key, resumed.review_at), ('ready', TAG, original.review_at))
        timeline.mark(self.db, 'cancel_original', held.node, branch=True)
        self.play(promise(), links=[evidence(WHO, 'cancel')])
        self.assertEqual(consider(self.db, held), ('cancelled', None))
        self.assertEqual(consider(self.db)[1].key, 'second')

    def test_unrelated_competitor_can_preempt_without_rebinding_or_renewing(self):
        self.start(changes=conditions())
        _, original = consider(self.db)
        view = self.play(promise(words='我会把香烟给你。'), minutes=1,
                         links=[evidence(WHO, key='urgent', item='cigarette', due=1)])
        self.assertEqual(deliberate(view, WHO)['rows'][0]['fields']['item'], '香烟')
        reason, waiting = consider(self.db, original)
        self.assertEqual((reason, waiting.key, waiting.review_at), ('waiting', TAG, 10))
        self.assertEqual(consider(self.db)[1].key, 'urgent')
        self.play(promise(words='算了。'), links=[evidence(WHO, 'cancel', key='urgent')])
        reason, resumed = consider(self.db, waiting)
        self.assertEqual((reason, resumed.key), ('ready', TAG))
        timeline.mark(self.db, 'long_wait', waiting.node, branch=True)
        self.play(minutes=9)
        self.assertEqual(consider(self.db, waiting), ('review', None))

    def test_reordering_and_private_key_renaming_cannot_break_ties(self):
        view = self.start(promise(), promise(1), promise(2), changes=conditions(),
                          links=[evidence(WHO, key=k, source=f'line{i}', due=d)
                                 for i, (k, d) in enumerate([(TAG, 7), ('other', 0), ('last', 0)])])
        expected = deliberate(view, WHO)
        before = self.db.info()
        for items in permutations(bound_frames(view).items()):
            for rename in (False, True):
                inputs = {(f'hidden{i}' if rename else k): frame for i, (k, frame) in enumerate(items)}
                result, members = winner(inputs)
                self.assertEqual(result, expected)
                self.assertEqual(len(members), 2)
                self.assertTrue(all(inputs[k]['due'] for k in members))
        self.assertEqual(consider(self.db), ('ambiguous_matter', None))
        for forbidden in (TAG, 'hidden', 'other', 'last', 'polar_bear_doll', 'tursom', '8731', 'trust'):
            self.assertNotIn(forbidden, str(expected))
        self.assertEqual(self.db.info(), before)

    def test_two_physical_objects_one_unique_due_matter(self):
        facts = state.initial(seed=19)
        facts['items']['cigarette']['name'] = facts['items']['polar_bear_doll']['name']
        view = self.start(promise(), promise(1), facts=facts, changes=conditions(),
                          links=[evidence(WHO, due=0), evidence(WHO, key='second', item='cigarette', source='line1')])
        self.assertEqual(winner(bound_frames(view))[1], {TAG})
        self.assertEqual(consider(self.db), ('ambiguous_item', None))
        # Removing the due item doesn't transfer its priority to the namesake.
        self.play(GIVE)
        reason, remaining = consider(self.db)
        self.assertEqual((reason, remaining.key), ('ready', 'second'))

    def test_native_fulfillment_does_not_prove_subjective_discrimination(self):
        self.start(promise(), promise(1), changes=conditions(),
                   links=[evidence(WHO), evidence(WHO, key='second', source='line1')])
        self.assertEqual(consider(self.db), ('ambiguous_matter', None))
        node = timeline.active(self.db)[1]
        results = []
        for branch, key, other in [('left', TAG, 'second'), ('right', 'second', TAG)]:
            timeline.mark(self.db, branch, node, branch=True)
            view = self.play(GIVE, links=[evidence(WHO, 'fulfill', key=key)])
            book = view.get(game._root(view.hot, WHO) + 'matters/1')
            self.assertEqual((book[key]['status'], book[other]['status']), ('fulfilled', 'open'))
            results.append(view.full()['turn']['outcomes'])
        self.assertEqual(*results)

    def test_incoming_ineligible_and_disputed_do_not_block_unrelated_delivery(self):
        view = self.start(promise(reverse=True, words='行李箱'), promise(1, reverse=True, words='行李箱'),
                          promise(2), changes=conditions(), links=[
                              evidence(WHO, key='first', item='suitcase', due=0),
                              evidence(WHO, key='second', item='suitcase', source='line1', due=0),
                              evidence(WHO, source='line2')])
        self.assertEqual([r['direction'] for r in view.cognition(WHO)['matters']['rows']], ['receive', 'receive'])
        reason, original = consider(self.db)
        self.assertEqual((reason, original.key), ('ready', TAG))
        self.play(promise(), links=[evidence(WHO, 'dispute', key='first')])
        reason, current = consider(self.db, original)
        self.assertEqual((reason, current.key), ('ready', TAG))
        self.play(GIVE, links=[evidence(WHO, 'fulfill', key=current.key, revision=current.revision)])
        self.assertEqual(consider(self.db, current), ('fulfilled', None))
        self.assertEqual(consider(self.db), ('no_delivery', None))

    def test_losing_target_disappears_or_is_recreated(self):
        self.start(changes=conditions())
        _, original = consider(self.db)
        self.play(promise(words='我会把香烟给你。'), links=[evidence(WHO, key='urgent', item='cigarette', due=0)])
        _, waiting = consider(self.db, original)
        self.play(GIVE)
        self.assertEqual(consider(self.db, waiting), ('unavailable', None))
        self.assertEqual(consider(self.db)[1].key, 'urgent')
        timeline.mark(self.db, 'recreated', waiting.node, branch=True)
        self.play(promise(), promise(1), links=[evidence(WHO, 'cancel'), evidence(WHO, key='new', source='line1')])
        self.assertEqual(consider(self.db, waiting), ('cancelled', None))

    def test_missing_equivalent_frame_must_not_create_a_unique_winner(self):
        view = self.start(promise(), promise(1), changes=conditions(),
                          links=[evidence(WHO), evidence(WHO, key='second', source='line1')])
        complete = view._matter_frames(WHO)
        with patch.object(view, '_matter_frames', return_value=complete), \
                patch.object(retained, 'matter_frames', side_effect=[complete[:1], []]), \
                self.assertRaisesRegex(ValueError, 'incomplete binding'):
            bound_frames(view)
