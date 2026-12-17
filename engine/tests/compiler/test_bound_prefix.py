"""One scope preparation at the conversation boundary, never on the suffix."""

from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from meanwhile_native import ConflictError
from native_db import NativeDB
import native_scopes as scopes
import native_simulation
from runtime import tasks
from runtime.cognition_scheduler import CognitionScheduler
from runtime.subjective_patch import SubjectivePatchApplier
import state
from test_native_facts import say
from test_recall_pages import turn

from .test_cognition_scheduler import QUESTION, REPLY, reply
from .test_store import BoundStoryTest
from .test_subjective_patch import encode


class BoundPrefixTest(BoundStoryTest):
    def setUp(self):
        super().setUp()
        self.plans, self.decisions = [], []
        self.start(plan=self.prefix_plan)
        self.legacy = self.db
        self.path = self.path.with_name('mixed.sqlite')
        self.binding = replace(self.binding, continuation=self.choose)
        self.connect('rwc')
        self.db.start_facts(state.initial(seed=19), layered_recall=True)
        self.draft = turn(say('ask', QUESTION), say('drop', 'discard'), say('keep', 'later'))

    def connect(self, mode='rw'):
        self.db = self.enterContext(closing(NativeDB(self.path, mode)))
        self.db.binding = self.binding
        self.api = SubjectivePatchApplier(self.db, grant=lambda who, gen: 'active', encode=encode)
        self.scheduler = CognitionScheduler(self.api)

    def prefix_plan(self, actor, intent, evidence):
        self.assertFalse(self.db.in_transaction)
        self.plans.append((actor, intent, evidence))
        return self.plan(actor, dict(input='assess'), evidence)

    def choose(self, facts, tail):
        self.assertFalse(self.db.in_transaction)
        self.decisions.append((facts, tail))
        return tail[1:] if facts == {'text': 'Assessed.'} else []

    def ask(self):
        return self.scheduler.suspend(self.draft, through='ask', responders=['anna'])

    def program(self, node):
        return {k: v for k, v in self.private(node).items() if k.startswith(scopes.PREFIX)}

    def test_one_prefix_and_decided_suffix_across_reopen(self):
        self.api.enable('main', 'anna')
        self.scheduler.schedule('anna', minute=0)
        _, box = self.api.open('main', 'anna')
        token = box.registry.token
        receipt = self.api.submit('main', token, dict(operations={}))
        self.assertEqual(receipt, self.api.submit('main', token, dict(operations={})))
        self.assertEqual(self.program(0), self.program(receipt['node']))
        with patch.object(native_simulation, 'settle', wraps=native_simulation.settle) as settle:
            prefix = self.ask()
            self.assertEqual(settle.call_count, 1)
        self.assertEqual([r['id'] for r in prefix['outcomes']], ['ask'])
        self.assertEqual(self.db.read(prefix['node'], 'turn', 'narration'), 'Assessed.')
        (actor, intent, evidence), = self.plans
        self.assertEqual(actor, 'tursom')
        self.assertEqual(intent['actions'], self.draft['actions'][:1])
        self.assertNotIn('narration', intent)
        self.assertEqual(evidence, prefix['outcomes'])
        self.assertEqual(self.decisions, [({'text': 'Assessed.'}, self.draft['actions'][1:])])
        window = self.scheduler.status()['window']
        self.assertEqual(window['tail'], self.draft['actions'][2:])
        key = window['id']
        self.db.close()
        self.connect()
        (_, envelope, box), = self.scheduler.dispatch(budget=1, window_id=key)
        self.assertEqual([p['words'] for p in envelope['payload']['new_perceptions']], [QUESTION])
        self.assertNotIn('Assessed.', str(envelope))
        token = box.registry.token
        answer = self.scheduler.answer(token, reply())
        self.db.close()
        self.connect()
        result = self.scheduler.resume(key)
        self.assertEqual([r['params']['words'] for r in result['outcomes']], [REPLY, 'later'])
        self.assertEqual(self.program(prefix['node']), self.program(result['node']))
        self.assertEqual(self.scheduler.answer(token, reply()), answer)
        self.assertEqual(self.scheduler.resume(key), result)
        self.assertEqual(list(map(len, (self.calls, self.plans, self.decisions))), [1, 1, 1])
        self.allowed = False
        for retry in (lambda: self.scheduler.answer(token, reply()), lambda: self.scheduler.resume(key),
                      lambda: self.db.receipt(key), lambda: self.api.open('main', 'anna')):
            with self.assertRaises(PermissionError):
                retry()

    def test_pin_and_opening_acl(self):
        self.assertIs(self.private(0)[scopes.META]['bindings']['causal_prefix'], True)
        self.legacy.binding = self.binding
        with self.assertRaises(PermissionError):
            self.legacy.play(dict(input='file'), branch='main', expected=self.base, request_id='foreign')
        self.api.enable('main', 'anna')
        _, box = self.api.open('main', 'anna')
        token = box.registry.token
        self.api.submit('main', token, dict(operations={}))
        before = self.db.info()
        for binding in (None, replace(self.binding, continuation=None), replace(self.binding, authorize=lambda _: False)):
            self.db.binding = binding
            for operation in (self.ask, lambda: self.api.open('main', 'anna'),
                              lambda: self.api.submit('main', token, dict(operations={}))):
                with self.assertRaises(PermissionError):
                    operation()
        self.assertEqual(self.db.info(), before)
        self.assertFalse(self.calls)

    def test_forged_or_reordered_suffix_never_publishes(self):
        before = self.db.info()

        def substitute(_, tail):
            tail[0]['roles']['actor'] = 'character:anna'
            return tail

        for policy in (substitute, lambda _, t: t[::-1], lambda _, t: t[:1] * 2,
                       lambda _, t: [say('injected')]):
            self.db.binding = replace(self.binding, continuation=policy)
            with self.assertRaisesRegex(ValueError, 'continuation'):
                self.ask()
            self.assertEqual(self.db.info(), before)
        self.assertEqual(self.draft['actions'][1]['roles']['actor'], 'character:tursom')

    def test_reject_wrong_actor_before_inference(self):
        self.draft['actions'][-1]['roles']['actor'] = 'character:anna'
        with self.assertRaisesRegex(ValueError, 'unauthorized'):
            self.ask()
        self.assertFalse(self.calls)
        self.assertFalse(self.plans)

    def test_replay_pins_dropped_input_and_projection_access(self):
        self.api.enable('main', 'anna')
        with patch.object(self.db, 'play', wraps=self.db.play) as play:
            first = self.ask()
        args, options = play.call_args
        before = self.db.info()
        self.assertEqual(self.db.play(*args, **options), dict(replayed=True, result=first))
        altered = deepcopy(options['cognitive_window'])
        altered['tail'][0]['params']['words'] = 'different'
        with self.assertRaises(ConflictError):
            self.db.play(*args, **dict(options, cognitive_window=altered))
        self.access = replace(self.access, read=frozenset(r for r in self.access.read if r[0] != 's0'))
        with self.assertRaises(PermissionError):
            self.db.play(*args, **options)
        with self.assertRaises(PermissionError):
            self.scheduler.dispatch(budget=1)
        self.assertEqual(before, self.db.info())
        self.assertEqual(len(self.calls), 1)

    def test_reject_staged_capture_rolls_back_whole_prefix(self):
        self.api.enable('main', 'anna')
        before = self.db.info()
        prefix, tail = native_simulation.cognitive_prefix(self.draft, 'ask', trigger='speech.Say')
        command = dict(op='suspend', id='trial', through='ask', order=['anna'], tail=tail, epochs=dict(anna='a'))

        def reject():
            self.assertTrue(self.db.in_transaction)
            self.assertEqual(self.scheduler.status()['window']['tail'], tail[1:])
            raise RuntimeError('capture failed')

        with self.assertRaisesRegex(RuntimeError, 'capture failed'):
            self.db.play(prefix, branch='main', expected=before['branches']['main'], request_id='trial',
                         cognitive_window=command, validate_prefix=reject)
        self.assertFalse(self.db.in_transaction)
        self.assertIsNone(self.db.receipt('trial'))
        self.assertEqual(before, self.db.info())
        self.assertEqual(self.draft['actions'][1:], command['tail'])

    def test_resume_does_not_admit_unbound_draft_or_forged_reply(self):
        self.api.enable('main', 'anna')
        key = self.ask()['node']
        window = self.scheduler.status()['window']
        self.assertEqual(window['anchor'], key)
        with self.assertRaises(tasks.Blocked):
            self.play('blocked')
        (_, _, box), = self.scheduler.dispatch(budget=1, window_id=window['id'])
        self.scheduler.answer(box.registry.token, reply())
        before = self.db.info()
        play = self.db.play

        def forged(draft, **options):
            draft = deepcopy(draft)
            mutate(draft)
            return play(draft, **options)

        for mutate in (lambda d: d['actions'][0]['roles'].update(actor='character:tursom'),
                       lambda d: d['actions'][0]['params'].update(words='not the reply'),
                       lambda d: d['actions'].append(self.draft['actions'][1]),
                       lambda d: d.update(changes={'world': {}})):
            with patch.object(self.db, 'play', forged), self.assertRaises(PermissionError):
                self.scheduler.resume(window['id'])
        self.assertEqual(before, self.db.info())
        self.scheduler.resume(window['id'])
        self.assertEqual(len(self.calls), 1)
