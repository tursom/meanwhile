"""D1: can the existing choice window express an NPC's response to an opportunity?

Only a fixture. Goals and thresholds are supplied, never extracted from biography.
No decision here is an execution grant or a change to the story.
"""

from contextlib import closing
from dataclasses import dataclass
from itertools import product
import unittest

from compiler.candidates import CandidatePlan
from domains import recognition, retained
from native_db import temporary
from observation import ObserverContext
from runtime import candidates
import state
from test_local_matters import evidence, promise
from test_recall_pages import turn
from test_spatial_actions import GIVE
import timeline


@dataclass(frozen=True)
class Motive:
    min_trust: int = 50
    keep: frozenset[str] = frozenset()


# Values are independent gates. High trust cannot cancel a veto or high vigilance.
READY = 'not pause and not danger and known and not keep'
DECISIONS = CandidatePlan(
    max_frames=256,
    slots=[dict(id='item', kind='FrameText', max_utf8_bytes=192),
           dict(id='feature', kind='FrameText', max_utf8_bytes=1440),
           dict(id='due', kind='Integer', min=0, max=1),
           *[dict(id=k, kind='Boolean') for k in ('pause', 'danger', 'known', 'keep', 'dispute')],
           *[dict(id=k, kind='Integer', min=0, max=100) for k in ('trust', 'min_trust')]],
    rules=[dict(kind='deliver', when=f'{READY} and not dispute and trust >= min_trust', score='30 + due',
                priority=0, emit=['item', 'feature'], basis=['due']),
           dict(kind='verify', when=f'{READY} and (dispute or trust < min_trust)', score='20 + due',
                priority=0, emit=['item', 'feature'], basis=['dispute']),
           dict(kind='defer', when='pause or danger or keep', score='10 + due', priority=0,
                emit=['item'], basis=[]),
           dict(kind='undetermined', when='not known and not (pause or danger or keep)', score='5 + due',
                priority=0, emit=['item'], basis=[])])


def judgment(facts, who, motive, *, pause_at=80):
    if who == facts['controlled_id']:
        raise ValueError('player choice')
    ctx = ObserverContext(facts, who)
    peers = {feature: key for key, feature in recognition.marks(facts, who).items()}
    stress = next((v for p, v in ctx.visible(ctx.me) if p.key == 'mind.stress' and p.audience == 'self'), None)

    def evaluate(rule, local):
        peer = peers[local['feature']]
        attitude = {p.key: v for p, v in ctx.visible(f'relationship:{who}->{peer}')
                    if p.audience == 'source' and p.key in ('trust', 'vigilance')}
        trust, vigilance = attitude.get('trust'), attitude.get('vigilance')
        return dict(item=local['item'], feature=local['feature'], due=local['due'],
                    dispute=rule.kind == 'consider_clarification', keep=local['item'] in motive.keep,
                    known=None not in (stress, trust, vigilance), trust=0 if trust is None else trust,
                    pause=stress is not None and stress >= pause_at, danger=vigilance is not None and vigilance >= 60,
                    min_trust=motive.min_trust)

    return evaluate


def decision_frames(view, who, motive, *, pause_at=80):
    evaluate = judgment(view.full(), who, motive, pause_at=pause_at)
    source = view._matter_frames(who)
    # Before top-k, not a reconstruction from behavior_candidates(limit=1).
    return [evaluate(rule, local) for rule, local in candidates._offers(retained.MATTER_CHOICES, source, complete=True)]


def deliberate(view, who, motive=Motive()):
    return candidates.select(DECISIONS, decision_frames(view, who, motive), complete=True, limit=1)


def conditions(trust=60, vigilance=20, stress=30):
    return dict(relationships={'anna->tursom': dict(trust=trust, vigilance=vigilance)},
                characters={'anna': dict(mind=dict(stress=stress))})


class DecisionFixture:
    def start(self, *actions, links=None, changes=None, facts=None):
        self.db = self.enterContext(closing(temporary()))
        timeline.start(self.db, facts or state.initial(seed=19), local_matters=True)
        return self.play(*(actions or [promise()]), links=links or [evidence('anna')], changes=changes or {})

    def play(self, *actions, links=None, minutes=0, **edits):
        info = self.db.info()
        branch = info['active']
        result = self.db.play(turn(*actions, minutes=minutes, **edits), branch=branch, expected=info['branches'][branch],
                              request_id=f"decision{info['next']}", matter_evidence=links)
        return timeline.local_reader(self.db, result['result']['node'])

    def kind(self, view, motive=Motive()):
        row, = deliberate(view, 'anna', motive)['rows']
        return row['kind']


class DeliberationTest(DecisionFixture, unittest.TestCase):
    def test_identical_opportunity_different_local_judgments(self):
        unknown = self.start()
        trusted = self.play(changes=conditions())
        target = trusted.behavior_candidates('anna')
        self.assertEqual(target, unknown.behavior_candidates('anna'))
        self.assertEqual(self.kind(unknown), 'undetermined')
        self.assertEqual(self.kind(trusted), 'deliver')
        self.assertEqual(self.kind(trusted, Motive(min_trust=61)), 'verify')
        self.assertEqual(self.kind(trusted, Motive(keep=frozenset(['北极熊玩偶']))), 'defer')
        for edits, expected in [(conditions(trust=0), 'verify'), (conditions(trust=100, vigilance=60), 'defer'),
                                (conditions(stress=80), 'defer'), (conditions(trust=50, vigilance=59, stress=79), 'deliver')]:
            view = self.play(changes=edits)
            self.assertEqual(view.behavior_candidates('anna'), target)
            self.assertEqual(self.kind(view), expected)
        self.assertEqual(self.kind(trusted), 'deliver')

    def test_attention_winner_is_not_a_sufficient_decision_input(self):
        view = self.start(promise(), promise(1, words='我会把香烟给你。'), changes=conditions(),
                          links=[evidence('anna', due=0), evidence('anna', key='later', item='cigarette', source='line1')])
        first = view.behavior_candidates('anna', limit=1)
        self.assertTrue(first['truncated'])
        self.assertEqual(first['rows'][0]['fields']['item'], '北极熊玩偶')
        result = deliberate(view, 'anna', Motive(keep=frozenset(['北极熊玩偶'])))
        row, = result['rows']
        self.assertEqual((row['kind'], row['fields']['item']), ('deliver', '香烟'))
        self.assertTrue(result['truncated'])

    def test_privacy_read_only_and_action_recheck(self):
        view = self.start(changes=conditions())
        before = self.db.info()
        decision = deliberate(view, 'anna')
        with self.assertRaisesRegex(ValueError, 'player choice'):
            deliberate(view, 'tursom')
        self.assertEqual(self.db.info(), before)
        self.assertFalse(any(k in str(decision) for k in ('trust', 'stress', 'vigilance', '8731', 'tursom')))
        hidden = self.play(changes=dict(characters={'tursom': dict(mind=dict(stress=100))}))
        self.assertEqual(deliberate(hidden, 'anna'), decision)
        timeline.mark(self.db, 'side', 2, branch=True)
        away = self.play(routes={'tursom': ['cafe']})
        self.assertFalse(deliberate(away, 'anna')['rows'])
        self.assertEqual(deliberate(view, 'anna'), decision)
        timeline.checkout(self.db, 'main')
        # A distinct explicit host operation, not automatic execution of the recommendation.
        done = self.play(GIVE, links=[evidence('anna', 'fulfill')])
        self.assertFalse(deliberate(done, 'anna')['rows'])
        self.assertTrue(hidden.cognition('anna')['matters']['rows'])

    def test_dispute_and_no_opportunity_are_distinct_from_refusal(self):
        self.start(changes=conditions())
        dispute = self.play(promise(reverse=True), links=[evidence('anna', 'dispute')])
        self.assertEqual(self.kind(dispute), 'verify')
        cancelled = self.play(promise(), links=[evidence('anna', 'cancel', revision=2)])
        self.assertEqual(deliberate(cancelled, 'anna'), dict(rows=[], complete=True, truncated=False))

    def test_rules_partition_the_boundary_grid(self):
        for pause, danger, known, keep, dispute, trust in product((False, True), (False, True), (False, True),
                                                                 (False, True), (False, True), (49, 50, 51)):
            frame = dict(item='x', feature='y', due=0, pause=pause, danger=danger, known=known,
                         keep=keep, dispute=dispute, trust=trust, min_trust=50)
            rows = candidates.select(DECISIONS, [frame], limit=4, complete=True)['rows']
            expected = ('defer' if pause or danger or keep else 'undetermined' if not known
                        else 'verify' if dispute or trust < 50 else 'deliver')
            self.assertEqual([r['kind'] for r in rows], [expected])
