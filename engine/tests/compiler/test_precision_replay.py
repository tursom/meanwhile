"""D13: distinguish retries, fresh occurrences and duplicate offers in one turn."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from compiler import canonical
from domains import speech
from meanwhile_native import ConflictError
from native_db import NativeDB
from native_scopes import Binding, CONTENT
import native_simulation
from runtime import game, projection
import state
from story_server.turn_binding import TurnBinding
from test_local_matters import promise

from .test_precision_effect import PrecisionBatchFixture


def draft(*topics, seed=False):
    actions = [promise(i, reverse=not seed, words='房租' if topic else '你好')
               for i, topic in enumerate(topics)]
    return dict(input='听', minutes=0, actions=actions)


class PrecisionStoryFixture(PrecisionBatchFixture):
    binding_ref = 'precision/1'

    def setUp(self):
        super().setUp()
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.repeat = False
        self.plans = 0
        # Test-only tap at the native candidate boundary. Neither the node
        # number nor the listener's receipts come from the plan's draft.
        settle = native_simulation.settle

        def sample(before, private, proposal, **kw):
            response = settle(before, private, proposal, **kw)
            self.source = game._root(before, 'anna')
            self.prior = private
            self.observations = response[0].observations
            self.token = f"batch:{kw['next_id']}"
            return response

        self.enterContext(patch.object(native_simulation, 'settle', sample))
        self.windows = self.enterContext(patch.object(projection, 'window', wraps=projection.window))

    def connect(self):
        self.db = NativeDB(self.path, 'rw' if self.path.exists() else 'rwc')
        self.addCleanup(self.db.close)
        self.db.binding = self.binding

    def start(self, protected=True):
        self.path = self.directory / f'bound-{protected}.sqlite'
        turn = TurnBinding(self.binding_ref, self.ir, lambda: self.access, None, {}, self.plan_turn,
                           lambda read: dict(scope=read(self.target)['scope']),
                           lambda intent, facts, text: facts['scope'] == self.target and bool(text),
                           lambda intent, facts: '街边。')
        self.binding = Binding('precision', turn, programs=self.programs if protected else None)
        self.connect()
        self.db.start_facts(state.initial(seed=19), local_matters=True)
        self.play('seed', draft(True, True, seed=True))
        self.plans = 0
        self.windows.reset_mock()

    def plan_turn(self, actor, intent, outcomes):
        self.plans += 1
        self.assertEqual((actor, intent['minutes']), ('tursom', 0))
        base = self.prior.get(self.source + 'observations/next', 0)
        # This trial never reaches the first eviction. D9-D12 cover trimming.
        self.assertLessEqual(base + len(outcomes), 128)
        active = self.prior.get(self.source + 'retained/1', {}).get('active', {})
        if base:
            self.assertEqual(self.prior[self.source + 'recognition/topic/1']['房租'], 0)
        frames = []
        for i, action in enumerate(outcomes):
            self.assertEqual((action['type'], action['at']), (speech.LOCAL, 0))
            row = self.observations[action['id']]['anna']
            self.assertEqual(row['generation'], 1)
            left, right = (bool(active.get(str(n), {}).get('detail')) or base <= n < base + i
                           for n in (0, 1))
            frames.append(dict(left=left, right=right, clear=row['precision'] == 'clear',
                               topic='房租' in row.get('context_cues', {}).get('topic/1', [])))
        commands = self.batch(self.token, frames)
        if not self.binding.programs:
            next(op for op in commands if op['op'] == 'window').pop('receipts')
        return commands * (2 if self.repeat else 1)

    def position(self, branch='main'):
        return self.db.info()['branches'][branch]

    def play(self, key, data, expected=None, branch='main', **options):
        return self.db.play(data, branch=branch, expected=expected or self.position(branch),
                            request_id=key, **options)

    def check(self, observations, count, branch='main', *, credentials=None):
        private = self.db._call('read', node=self.position(branch)['head'], section='private')
        self.assertEqual(private[self.source + 'observations/next'], observations)
        target = private[CONTENT + self.target][1]
        entries = [dict(logical_event=f'frame:{i}', at=None, result={'f3': True}) for i in range(count)]
        self.assertEqual(target.get('journals', {}), {'f4': entries} if count else {})
        if self.binding.programs:
            ledger = target['contributions']['r0']
            self.assertEqual(len(ledger), count if credentials is None else credentials)
            return {canonical.loads(k)['source']['receipt'] for k in ledger}


class PrecisionReplayTest(PrecisionStoryFixture, unittest.TestCase):
    def test_replay_is_decided_even_for_a_miss_before_graph_dispatch(self):
        self.start()
        start = self.position()
        miss = self.play('empty', draft(False))
        self.assertEqual(self.check(3, 0), set())
        after = self.db.info()
        retry = self.play('empty', draft(False), start)
        self.assertTrue(retry['replayed'])
        self.assertEqual(retry['result'], miss['result'])
        for key, data, pos in [('empty', draft(True), start), ('empty', draft(False), self.position()),
                               ('fresh', draft(True), start)]:
            with self.assertRaises(ConflictError):
                self.play(key, data, pos)
        self.assertEqual((self.plans, self.windows.call_count), (1, 1))
        self.assertEqual(self.db.info(), after)
        self.play('fresh', draft(True))
        self.assertEqual(self.check(4, 1), {'batch:3'})

    def test_same_content_and_fork_inherit_state_not_replay_rights(self):
        self.start()
        first = self.position()
        data = draft(True, True)
        result = self.play('first', data)
        self.db.fork('side', self.position()['head'])
        self.play('second', data)
        with self.assertRaises(ConflictError):
            self.play('first', data, branch='side')
        self.play('third', data, branch='side')
        self.assertEqual(self.check(6, 2), {'batch:2', 'batch:3'})
        self.assertEqual(self.check(6, 2, 'side'), {'batch:2', 'batch:4'})
        self.db.undo('main', self.position())
        self.db.undo('main', self.position())
        self.db.close()
        self.connect()
        before = self.db.info()
        # Seed also used two routes. Move the tip to a one-route result to
        # distinguish reauthorizing the historical node from checking the tip.
        short = self.position()
        self.play('short', draft(False))
        full = self.access
        second = self.routes[1]
        self.access = replace(full, routes=full.routes - {(second['out_grant'], second['in_grant'])})
        self.assertTrue(self.play('short', draft(False), short)['replayed'])
        with self.assertRaises(PermissionError):
            self.play('first', data, first)
        self.access = full
        retry = self.play('first', data, first)
        self.assertTrue(retry['replayed'])
        self.assertEqual(retry['result'], result['result'])
        self.assertEqual(self.db.info()['next'], before['next'] + 1)
        self.assertEqual((self.plans, self.windows.call_count), (4, 4))
        self.check(3, 0)

    def test_duplicate_offer_and_request_retry_are_independent(self):
        for protected, count in [(True, 1), (False, 2)]:
            with self.subTest(protected=protected):
                self.repeat = False
                self.start(protected)
                self.repeat = True
                pos = self.position()
                self.play('twice', draft(True))
                self.assertTrue(self.play('twice', draft(True), pos)['replayed'])
                self.assertEqual((self.plans, self.windows.call_count), (1, 2))
                self.check(3, count)

    def test_rollback_and_preview_leave_no_request_or_contribution(self):
        self.start()
        baseline = self.db.info()
        self.play('pending', draft(True), preview=True)
        self.assertEqual(self.db.info(), baseline)
        self.db.begin(write=True)
        try:
            self.play('pending', draft(True))
            self.assertEqual(self.check(3, 1), {'batch:2'})
            self.assertIsNotNone(self.db.receipt('pending'))
        finally:
            self.db.rollback()
        self.assertEqual(self.db.info(), baseline)
        self.assertIsNone(self.db.receipt('pending'))
        self.check(2, 0)
        self.play('pending', draft(False))
        self.check(3, 0)
        self.assertEqual((self.plans, self.windows.call_count), (3, 3))

    def test_two_candidates_can_compute_but_only_one_publishes(self):
        self.start()
        pos = self.position()
        data = draft(True)

        def compete(finish):
            winner = self.play('race', data, pos)
            self.assertFalse(winner['replayed'])
            loser = finish()
            self.assertTrue(loser['replayed'])
            self.assertEqual(loser['result'], winner['result'])
            return loser

        self.play('race', data, pos, publish=compete)
        self.assertTrue(self.play('race', data, pos)['replayed'])
        self.assertEqual((self.plans, self.windows.call_count), (2, 2))
        self.assertEqual(self.db.info()['next'], 3)
        self.assertEqual(self.check(3, 1), {'batch:2'})

    def test_other_branch_can_consume_the_provisional_node_number(self):
        self.start()
        pos = self.position()
        self.db.fork('side', pos['head'])

        def compete(finish):
            self.assertEqual(self.token, 'batch:2')
            self.play('side-turn', draft(True), branch='side')
            self.assertEqual(self.check(3, 1, 'side'), {'batch:2'})
            return finish()

        with self.assertRaises(ConflictError):
            self.play('main-turn', draft(True), pos, publish=compete)
        self.assertEqual(self.position(), pos)
        self.assertIsNone(self.db.receipt('main-turn'))
        self.check(2, 0)
        self.play('main-turn', draft(True), pos)
        self.assertEqual(self.check(3, 1), {'batch:3'})
        self.assertEqual(self.check(3, 1, 'side'), {'batch:2'})
        self.assertEqual((self.plans, self.windows.call_count), (3, 3))
