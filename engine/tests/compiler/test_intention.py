"""D2: one explicitly adopted intention, sampled at committed node boundaries.

The cursor is a test input, not a new store, a player-visible value or a grant.
"""

from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from domains import retained
from meanwhile_native import ConflictError
from runtime import candidates, game
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from test_local_matters import TAG, evidence, promise
from test_recall_pages import turn
from test_spatial_actions import GIVE
import timeline

from .test_deliberation import DECISIONS, DecisionFixture, Motive, conditions, decision_frames, deliberate
from .test_reception_rules import ReceptionFixture, declarations


@dataclass(frozen=True)
class Intention:
    save: str
    node: int
    scope: str
    key: str
    revision: int
    review_at: int
    paused: bool = False


def stop_reason(view, intent):
    who = 'anna'
    if view.hot['controlled_id'] == who:
        return 'player'
    if game._root(view.hot, who) != intent.scope:
        return 'replaced'
    book = view.get(intent.scope + 'matters/1') or {}
    entry = book.get(intent.key)
    if entry is None:
        return 'missing'
    status = retained.matter_status(entry, view.now)
    if status != 'open':
        return status
    if entry['revision'] != intent.revision:
        return 'changed'
    if view.now >= intent.review_at:
        return 'review'
    return None


def assess(view, intent):
    if reason := stop_reason(view, intent):
        return reason
    book = view.get(intent.scope + 'matters/1')
    # A singleton live book lets us use D1 without reconstructing a private ID
    # from an unbound offer. Even a second, currently invisible matter stops this trial.
    if sum(retained.matter_status(e, view.now) in ('open', 'disputed') for e in book.values()) != 1:
        return 'ambiguous'
    frames = decision_frames(view, 'anna', Motive(), pause_at=76 if intent.paused else 80)
    if not frames:
        return 'unavailable'
    frame, = frames
    return readiness(frame)


def readiness(frame):
    # Isolate pressure: another veto, low trust or unknown evidence must break
    # continuity even when D1 would mask it under a higher priority deferral.
    row, = candidates.select(DECISIONS, [dict(frame, pause=False)], complete=True, limit=1)['rows']
    if row['kind'] != 'deliver':
        return row['kind']
    return 'paused' if frame['pause'] else 'ready'


def adopt(db, key=TAG):
    info = db.info()
    node = info['branches'][info['active']]['head']
    view = timeline.local_reader(db, node)
    scope = game._root(view.hot, 'anna')
    # /6 confirmation is revision 1. No automatic adoption from a read.
    intent = Intention(info['save_id'], node, scope, key, 1, view.now + 10)
    result = assess(view, intent)
    if result != 'ready':
        raise ValueError(result)
    return intent


def advance(db, intent, node):
    if db.info()['save_id'] != intent.save or timeline.parent(db, node) != intent.node:
        raise ValueError('wrong predecessor')
    result = assess(timeline.local_reader(db, node), intent)
    if result not in ('ready', 'paused'):
        return result, None
    return result, replace(intent, node=node, paused=result == 'paused')


class IntentionTest(DecisionFixture, unittest.TestCase):
    def step(self, intent, *actions, **kwargs):
        self.play(*actions, **kwargs)
        return advance(self.db, intent, timeline.active(self.db)[1])

    def test_same_endpoint_different_history_and_recovery(self):
        self.start(changes=conditions(stress=79))
        original = adopt(self.db)
        cursor = original
        instant, persistent = [], []
        for stress in (80, 79, 80, 79, 76, 75):
            view = self.play(minutes=1, changes=conditions(stress=stress))
            instant.append(self.kind(view))
            result, cursor = advance(self.db, cursor, timeline.active(self.db)[1])
            persistent.append(result)
            if len(instant) == 2:
                hot = view
                paused = cursor
        self.assertEqual(instant, ['defer', 'deliver', 'defer', 'deliver', 'deliver', 'deliver'])
        self.assertEqual(persistent, ['paused'] * 5 + ['ready'])
        self.assertEqual(cursor.review_at, original.review_at)

        timeline.mark(self.db, 'quiet', original.node, branch=True)
        self.play(minutes=1, changes=conditions(stress=78))
        quiet = self.play(minutes=1, changes=conditions(stress=79))
        self.assertEqual(hot.now, quiet.now)
        self.assertEqual(decision_frames(hot, 'anna', Motive()), decision_frames(quiet, 'anna', Motive()))
        head = timeline.active(self.db)[1]
        with self.assertRaisesRegex(ValueError, 'wrong predecessor'):
            advance(self.db, original, head)  # Skipping the intermediate sample is unsound.
        _, first = advance(self.db, original, timeline.parent(self.db, head))
        result, second = advance(self.db, first, head)
        self.assertEqual(result, 'ready')
        self.assertNotEqual(paused.paused, second.paused)
        self.play(minutes=1)
        with self.assertRaisesRegex(ValueError, 'wrong predecessor'):
            advance(self.db, paused, timeline.active(self.db)[1])  # Child of the quiet branch.

    def test_wait_is_partition_invariant_and_reads_do_not_renew(self):
        self.start(changes=conditions(), links=[evidence('anna', due=5)])
        original = adopt(self.db)
        cursor = original
        for minutes in (0, 4, 1, 4):
            result, cursor = self.step(cursor, minutes=minutes)
            self.assertEqual((result, cursor.review_at), ('ready', 10))
        view = timeline.local_reader(self.db, cursor.node)
        before = self.db.info()
        for _ in range(5):
            self.assertEqual(assess(view, cursor), 'ready')
            self.assertEqual(self.kind(view), 'deliver')
        self.assertEqual(self.db.info(), before)
        self.assertEqual(self.step(cursor, minutes=1), ('review', None))
        self.assertEqual(adopt(self.db).review_at, 20)
        for minutes in (10, 60):
            timeline.mark(self.db, f'jump{minutes}', original.node, branch=True)
            self.assertEqual(self.step(original, minutes=minutes), ('review', None))

    def test_pause_does_not_hide_reasons_to_reconsider(self):
        self.start(changes=conditions(), links=[evidence('anna', expires=6)])
        _, paused = self.step(adopt(self.db), changes=conditions(stress=80))
        cases = [('verify', (), dict(changes=conditions(trust=49, stress=85))),
                 ('defer', (), dict(changes=conditions(vigilance=60, stress=85))),
                 ('unavailable', (), dict(routes={'tursom': ['cafe']})),
                 ('expired', (), dict(minutes=6)),
                 ('disputed', (promise(reverse=True),), dict(links=[evidence('anna', 'dispute')])),
                 ('cancelled', (promise(),), dict(links=[evidence('anna', 'cancel')]))]
        for reason, actions, edits in cases:
            with self.subTest(reason=reason):
                timeline.mark(self.db, reason, paused.node, branch=True)
                self.assertEqual(self.step(paused, *actions, **edits), (reason, None))
        timeline.checkout(self.db, 'main')
        result = self.db.control('anna', branch='main', expected=self.db.info()['branches']['main'], request_id='control')
        self.assertEqual(advance(self.db, paused, result['result']['node']), ('player', None))

    def test_same_presentation_is_not_the_same_commitment(self):
        view = self.start(changes=conditions())
        original = adopt(self.db)
        swapped = self.play(promise(), promise(1), links=[evidence('anna', 'cancel'),
                                                         evidence('anna', key='new', source='line1')])
        self.assertEqual(deliberate(view, 'anna'), deliberate(swapped, 'anna'))
        self.assertEqual(advance(self.db, original, timeline.active(self.db)[1]), ('cancelled', None))
        self.assertEqual(adopt(self.db, 'new').key, 'new')
        timeline.mark(self.db, 'duplicates', original.node, branch=True)
        duplicate = self.play(promise(), links=[evidence('anna', key='other')])
        row, = duplicate.behavior_candidates('anna', limit=2)['rows']
        self.assertEqual(row['count'], 2)
        self.assertEqual(advance(self.db, original, timeline.active(self.db)[1]), ('ambiguous', None))
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            adopt(self.db)

    def test_stale_action_preview_actual_receipt_and_unlinked_transfer(self):
        self.start(changes=conditions())
        original = adopt(self.db)
        before = self.db.info()
        args = dict(branch='main', expected=before['branches']['main'], request_id='give',
                    matter_evidence=[evidence('anna', 'fulfill')])
        draft = turn(GIVE, minutes=0)
        self.db.play(draft, preview=True, **args)
        self.assertEqual(self.db.info(), before)
        _, cursor = self.step(original, minutes=1)
        with self.assertRaises(ConflictError):
            self.db.play(draft, **args)
        args['expected'] = self.db.info()['branches']['main']
        done = self.db.play(draft, **args)['result']['node']
        self.assertEqual(advance(self.db, cursor, done), ('fulfilled', None))
        self.assertTrue(self.db.play(draft, **args)['replayed'])
        self.assertFalse(deliberate(timeline.local_reader(self.db, done), 'anna')['rows'])
        timeline.mark(self.db, 'unlinked', original.node, branch=True)
        self.assertEqual(self.step(original, GIVE), ('unavailable', None))
        view = timeline.local_reader(self.db, timeline.active(self.db)[1])
        self.assertEqual(view.get(original.scope + 'matters/1')[TAG]['status'], 'open')

    def test_unknown_or_different_save_cannot_seed_continuity(self):
        self.start(changes=conditions())
        original = adopt(self.db)
        self.start()
        with self.assertRaisesRegex(ValueError, 'undetermined'):
            adopt(self.db)
        self.play(changes=conditions())
        with self.assertRaisesRegex(ValueError, 'wrong predecessor'):
            advance(self.db, original, timeline.active(self.db)[1])


class ContinuityGraphTest(ReceptionFixture, unittest.TestCase):
    """Independent scope program, not a second write beside a /6 commit."""

    def setUp(self):
        story, package = declarations()
        package['slots'].extend(dict(id=k, kind='Integer', min=0, max=100) for k in ('stress', 'extreme'))
        package['projections'][0]['lod_levels'][0]['fields'] = ['stress', 'after']
        package['metrics'].append(dict(id='paused', type='Derived', target='Source', fields=['extreme'],
                                       expr='min(1, max(0, extreme - 79))', states=[[1, 1, 'hold'], [0, 0, 'ready']]))
        trigger = dict(kind='frame', projection='evidence')
        # after=0 samples the gauge, after=1 probes the *settled* state in a later window.
        package['rules'] = [dict(id='sample', trigger=trigger,
                                 guard_expr='after == 0 and (stress >= 80 or stress <= 75)',
                                 effects=[dict(bind='extreme', from_field='stress')]),
                            dict(id='probe', trigger=trigger, guard_expr='after == 1 and paused == 0',
                                 effects=[dict(append_to='records', fields=['after'], max_entries=16)])]
        preset = package['presets']['observer']
        preset['attach_metrics'].append('paused')
        preset['attach_rules'] = ['sample', 'probe']
        self.paused = self.compile(story, package)['viewer']['metrics']['paused']
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'continuity.db'
        self.connect()

    def connect(self):
        self.store = ProgramStore(self.path)
        self.addCleanup(self.store.close)

    def sample(self, stress, *, probe=False, local=True):
        write, window = self.frame('test', after=int(probe), local=local)
        write['fields'][self.slots['stress']] = stress
        return [write, window]

    def test_reopened_local_state_gates_a_later_window(self):
        initial = {self.target: dict(fields={self.slots['extreme']: 0})}
        rt = PersistentRuntime.create(self.ir, lambda: self.access, self.store, initial=initial)
        self.store.fork('main', 'quiet', rt.revision)
        side = PersistentRuntime.open(self.ir, lambda: self.access, self.store, 'quiet')
        for branch, peak in ((rt, 80), (side, 78)):
            branch.commit(self.sample(peak) + self.sample(79), expected_revision=branch.revision)
        self.store.close()
        self.connect()
        for name, paused in [('main', 1), ('quiet', 0)]:
            rt = PersistentRuntime.open(self.ir, lambda: self.access, self.store, name)
            before = rt.view(self.target)
            self.assertEqual(before['metrics'][self.paused], paused)
            rt.preview(self.sample(75))
            self.assertEqual(rt.view(self.target), before)
            rt.commit(self.sample(75 if paused else 80, local=False) + self.sample(79, probe=True),
                      expected_revision=rt.revision)
            self.assertEqual(len(self.rows(rt)), 1 - paused)
            for value, expected in [(76, paused), (75, 0), (79, 0), (80, 1), (79, 1)]:
                rt.commit(self.sample(value), expected_revision=rt.revision)
                self.assertEqual(rt.view(self.target)['metrics'][self.paused], expected)
