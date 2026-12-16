"""Full re-evaluation against a shared baseline, without publication or inference."""

import json
from types import SimpleNamespace
import unittest

import author_rules
import authoring
import draft_projection
import state
import story
from native_db import temporary
import timeline
from test_author_rules import rule, status, SCORE, STAMINA, TURN
from trial_receipts import Recorder, InconsistentTrial


class TrialReceiptTest(unittest.TestCase):
    def setUp(self):
        self.db = temporary()
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        self.initial = state.initial(seed=1)
        self.draft = dict(input='查看', narration='看了一眼。', minutes=0)

    def start(self, initial=None):
        self.initial = initial or self.initial
        timeline.start(self.db, self.initial)
        self.db.commit()
        before = self.db.info()
        baseline = timeline.load(self.db, 0)
        self.db.begin()

        def check_read_only():
            self.assertTrue(self.db.in_transaction)
            self.assertEqual(self.db.info(), before)
            self.assertEqual(list(timeline.nodes(self.db)), [(0, None, 0)])
            self.assertEqual(timeline.load(self.db, 0), baseline)

        self.addCleanup(check_read_only)

    def run_trial(self, *, baseline='current', replace_field=None, **fields):
        recorder = Recorder(baseline, replace_field=replace_field)
        draft = {**self.draft, **fields}
        after, report = story.preview_turn(self.initial, draft, db=self.db, node=0, agent_version='0'*16,
                                           brief=True, recorder=recorder)
        return draft_projection.turn_trial(self.initial, draft, after, report, recorder)

    def test_recomputed_predicate_not_raw_read_equality(self):
        self.initial['author'] = {'avatars': {}, 'rules': {}, 'statuses': {}}
        self.initial['characters']['anna']['body']['stamina']['current'] = 8
        authoring.put_status(self.initial, status('score', value=0))
        author_rules.apply(self.initial, rule('positive', dict(op='add', value=1, **SCORE),
                                              TURN, dict(op='gt', value=0, **STAMINA)))
        self.start()
        probe = self.run_trial()

        def with_stamina(n):
            return self.run_trial(changes={'characters': {'anna': {'body': {'stamina': {'current': n}}}}})

        other = with_stamina(9)
        probe.verify(other)
        def guard(trial):
            return next(w for w in trial.receipt.exact if w.producer == 'status.guard')
        self.assertNotEqual(guard(probe).dependencies, guard(other).dependencies)
        self.assertEqual(guard(probe).result, guard(other).result)
        self.assertNotIn('stamina', json.dumps(probe.project()))
        with self.assertRaises(InconsistentTrial):
            probe.verify(with_stamina(0))

    def test_merge_paths_lists_and_partial_target(self):
        self.start()
        first = {'memory': {'next': '等候'}}
        later = {'memory': {'next': '准备出发'}}
        initial = self.run_trial(changes=first)
        initial.verify(self.run_trial(changes={**first, 'characters': {'anna': {'pose': '读报。'}}}))
        for edits in ({}, later):
            with self.assertRaises(InconsistentTrial):
                initial.verify(self.run_trial(changes=edits))
        self.run_trial(changes=first, replace_field='changes').verify(
            self.run_trial(changes=later, replace_field='changes'))
        here = self.initial['characters']['anna']['spatial']['scene']
        schedule = [dict(kind='pose', scene=here, target='anna', after=3, value='站起来。')]
        with self.assertRaises(InconsistentTrial):
            self.run_trial().verify(self.run_trial(schedule=schedule))

    def test_directional_observation_and_order(self):
        self.start()
        def receipt(observations, steps=('on', 'off')):
            r = Recorder('base')
            for ordinal, step in enumerate(steps):
                r.record('test', step, ordinal)
            for key, value in observations.items():
                r.observe(('reader', 'sensor', key), value)
            r.settled('end', SimpleNamespace(effects=[]))
            return r.finish(self.draft, {})
        original = dict(lit=True, labels=['a'], unset=None, value=8)
        probe = receipt(original)
        probe.verify(receipt(dict(original, note='new')))
        for candidate in (dict(original, lit=1), dict(original, labels=['a', 'b']), dict(original, value=9),
                          {k: v for k, v in original.items() if k != 'unset'}):
            with self.assertRaises(InconsistentTrial):
                probe.verify(receipt(candidate))
        with self.assertRaises(InconsistentTrial):
            probe.verify(receipt(original, steps=('off', 'on')))

    def test_budget_ambiguity_and_stale(self):
        self.start()
        probe = self.run_trial()
        with self.assertRaisesRegex(InconsistentTrial, 'stale'):
            probe.verify(self.run_trial(baseline='other'))
        self.assertNotIn('receipt', probe.project())
        for kwargs in (dict(max_records=0), dict(max_bytes=3)):
            with self.assertRaisesRegex(InconsistentTrial, 'unverifiable'):
                Recorder('base', **kwargs).record('x', 'same', 'secret')
        r = Recorder('base')
        r.record('x', 'same', True)
        with self.assertRaisesRegex(InconsistentTrial, 'unverifiable'):
            r.record('x', 'same', True)
