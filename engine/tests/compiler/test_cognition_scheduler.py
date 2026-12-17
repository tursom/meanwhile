"""Phase 3: real prefix and response actions, deterministic isolated answers."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from native_db import NativeDB
from runtime import host, tasks
from runtime.cognition_scheduler import CognitionScheduler
from runtime.phenomenal import CONTRACT
from runtime.subjective_patch import SubjectivePatchApplier
import state
from test_native_facts import say
from test_recall_pages import turn
import timeline
from .test_host import CAPS
from .test_subjective_patch import answer, encode, THOUGHT


QUESTION = '你相信我吗？'
FUTURE = '信在邮局。'
REPLY = '我得先核实。'


def reply(words=REPLY):
    return dict(graph_patch=dict(operations=dict(create=[dict(ref='$r', kind='subjective.Thought',
                                                                content='还需要核实。')])),
                action_attempts=[dict(operation='speech.Say', arguments=dict(words=words))])


class ConversationCase(unittest.TestCase):
    charlie_card = 'shared.anna'
    activity_domain = None

    def configure(self, facts):
        pass

    def line(self, *args, **kwargs):
        return say(*args, **kwargs)

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'story.sqlite'
        self.epochs = dict(anna='anna-1', bob='bob-1', charlie='charlie-1')
        self.connect('rwc')
        cast = dict(bob=dict(card='residents.ali', scene='street'),
                    charlie=dict(card=self.charlie_card, scene='university'))
        facts = state.initial(seed=19, casting=dict(add=cast))
        facts['components']['character:charlie']['play.SensoryDeprivation'] = dict(
            sight='open', sound='blocked', touch='open', speech='open', mobility='limited',
            state='active', safe_signal='暂停', duration=10)
        self.configure(facts)
        timeline.start(self.db, facts, layered_recall=True)
        for who in self.epochs:
            self.api.enable('main', who)
        timeline.play(self.db, turn(self.line(words='我没有见过那封信。'), minutes=599))
        envelope, sandbox = self.api.open('main', 'anna')
        self.api.submit('main', sandbox.registry.token, self.provider(answer).infer(envelope))
        self.db.fork('other', self.db.info()['branches']['main']['head'])

    def provider(self, generate):
        return host.Host(attest=lambda: CAPS, provider=host.LocalProvider(generate),
                         contracts={CONTRACT: host.Contract('isolated', 'Return a local judgment.')})

    def connect(self, mode='rw'):
        self.db = NativeDB(self.path, mode)
        self.addCleanup(self.db.close)
        self.api = SubjectivePatchApplier(self.db, grant=lambda who, gen: self.epochs.get(who), encode=encode,
                                          deliveries=tasks.Deliveries(ttl=4), activity_domain=self.activity_domain)
        self.scheduler = CognitionScheduler(self.api)

    def ask(self, scheduler=None, responders=('anna',)):
        s = scheduler or self.scheduler
        issued = s.suspend(turn(self.line('ask', QUESTION), say('tail', '请继续。')), through='ask', responders=responders)
        self.assertEqual([x['id'] for x in issued['outcomes']], ['ask'])
        window = s.status()['window']
        self.assertEqual(window['at'], 600)
        self.assertEqual(window['anchor'], issued['node'])
        self.assertFalse(self.db.in_transaction)
        return window['id']

class SchedulerTest(ConversationCase):
    def test_suspend_reopen_answer_resume_and_replay(self):
        key = self.ask()
        self.db.close()
        self.connect()
        s = self.scheduler
        (_, envelope, lease), = s.dispatch(budget=1)
        def decide(request):
            data = json.loads(request.input_json)
            self.assertEqual([r['words'] for r in data['new_perceptions']], [QUESTION])
            self.assertIn(THOUGHT, request.input_json)
            self.assertNotIn('请继续', request.input_json)
            return json.dumps(reply(), ensure_ascii=False)
        result = self.provider(decide).infer(envelope)
        token = lease.registry.token
        receipt = s.answer(token, result)
        self.assertEqual(s.answer(token, result), receipt)
        self.assertEqual(s.status()['window']['status'], 'resolved')
        self.db.close()
        self.connect()
        s = self.scheduler
        final = s.resume(key)
        self.assertEqual([a['params']['words'] for a in final['outcomes']], [REPLY, '请继续。'])
        self.assertEqual(self.db.read(final['node'], 'world', 'elapsed_minutes'), 600)
        self.assertIsNone(s.status()['window'])
        before = self.db.info()
        self.assertEqual(s.resume(key), final)
        self.assertEqual(s.answer(token, result), receipt)
        self.assertEqual(before, self.db.info())

    def test_zero_budget_never_becomes_silence(self):
        key = self.ask()
        s = self.scheduler
        before = self.db.info()
        self.assertEqual(s.dispatch(budget=0), [])
        with self.assertRaises(tasks.BarrierPending):
            s.resume(key)
        with self.assertRaises(tasks.Blocked):
            timeline.play(self.db, turn(minutes=20))
        self.assertEqual(s.status()['window']['status'], 'suspended')
        self.assertEqual(self.db.info(), before)
        self.assertEqual(len(s.dispatch(budget=1)), 1)

    def test_redelivery_and_undo_resume(self):
        key = self.ask()
        s = self.scheduler
        (_, _, old), = s.dispatch(budget=1)
        (_, _, fresh), = s.dispatch(budget=1, retry=True)
        with self.assertRaises(PermissionError):
            s.answer(old.registry.token, reply())
        s.answer(fresh.registry.token, dict(graph_patch=dict(operations={}), action_attempts=[]))
        first = s.resume(key)
        self.assertEqual([r['id'] for r in first['outcomes']], ['tail'])
        self.db.undo('main', self.db.info()['branches']['main'])
        self.assertEqual(s.status()['window']['status'], 'resolved')
        second = s.resume(key)
        self.assertNotEqual(first['node'], second['node'])
        self.assertEqual(first['outcomes'], second['outcomes'])
        self.assertEqual(s.resume(key), second)

    def test_native_rejects_forged_answer_or_early_resolution(self):
        self.ask(responders=('anna', 'bob'))
        s = self.scheduler
        (_, _, session), = s.dispatch(budget=1)
        before = self.db.info()
        settle = self.db._settle
        for change in ('foreign', 'early'):
            def tamper(candidate, outcome, preview):
                forged = json.loads(outcome)
                window = forged['private'][tasks.COGNITION]['window']
                if change == 'foreign':
                    window['answers']['bob'] = window['answers'].pop('anna')
                else:
                    window['status'] = 'resolved'
                return settle(candidate, json.dumps(forged), preview)

            with patch.object(self.db, '_settle', tamper), self.assertRaisesRegex(ValueError, 'cognitive response'):
                s.answer(session.registry.token, reply())
            self.assertEqual(self.db.info(), before)
        s.answer(session.registry.token, reply())
        self.assertEqual(s.status()['window']['status'], 'suspended')

    def test_future_arrival_and_subjective_delay(self):
        s = self.scheduler
        key = self.ask()
        (_, envelope, old), = s.dispatch(budget=1)
        event = dict(say('news', FUTURE), roles=dict(actor='character:bob', room='scene:street'))
        s.enqueue(620, event)
        with self.assertRaises(tasks.Blocked):
            s.release_next()
        self.assertNotIn(FUTURE, str(envelope))
        self.assertNotIn(FUTURE, str(old.query_recall({'cue': '信的下落'})))
        self.db.close()
        self.connect()
        s = self.scheduler
        (_, frozen, new), = s.dispatch(budget=1)
        self.assertNotIn(FUTURE, str(frozen))
        self.assertEqual(new.query_recall({'cue': '信的下落'})['rows'][0]['text'], THOUGHT)
        s.answer(new.registry.token, reply())
        s.resume(key)
        result = s.release_next()
        self.assertEqual(self.db.read(result['node'], 'world', 'elapsed_minutes'), 620)
        self.assertIn(FUTURE, str(result['outcomes']))
        self.assertFalse(s.status()['future'])

        later = CognitionScheduler(self.api, 'other')
        later.schedule('anna', minute=630)
        timeline.play(self.db, turn(say('ask', QUESTION)), branch='other')
        timeline.play(self.db, turn(event, minutes=20), branch='other')
        timeline.play(self.db, turn(minutes=10), branch='other')
        ready = later.opportunities('anna', idle=True)
        self.assertTrue({'subscription', 'reflection', 'perception_related', 'association'} <= {t['cause'] for t in ready})
        self.assertTrue(all(t['causal_watermark'] is None and t['delay_kind'] == 'subjective' for t in ready))
        self.assertIsNone(later.reflect('anna', budget=0, idle=True))
        envelope, _ = later.reflect('anna', budget=1)
        self.assertEqual([r['words'] for r in envelope['payload']['new_perceptions']], [QUESTION, FUTURE])

    def test_reverse_delivery_same_actions_and_no_partial_execution(self):
        results = []
        for branch, order in [('main', ('bob', 'anna')), ('other', ('anna', 'bob'))]:
            s = CognitionScheduler(self.api, branch)
            key = self.ask(s, ('anna', 'bob'))
            tokens = {actor: box.registry.token for actor, _, box in s.dispatch(budget=2)}
            first, second = order
            receipt = s.answer(tokens[first], reply(first))
            with self.assertRaises(tasks.BarrierPending):
                s.resume(key)
            self.assertEqual(s.dispatch(budget=2), [])
            s.answer(tokens[second], reply(second))
            self.assertEqual(s.answer(tokens[first], reply(first)), receipt)
            with self.assertRaises(tasks.BadProposal):
                s.answer(tokens[first], reply('changed'))
            results.append(s.resume(key)['outcomes'])
        self.assertEqual(results[0], results[1])
        self.assertEqual([r['params']['words'] for r in results[0]], ['anna', 'bob', '请继续。'])

    def test_independent_local_progress_and_revalidation(self):
        s = self.scheduler
        key = self.ask()
        (_, _, session), = s.dispatch(budget=1)
        with self.assertRaises(tasks.BarrierPending):
            s.advance_local('anna', 30, activity='rest')
        s.advance_local('charlie', 30, activity='read')
        self.assertEqual(s.status()['local']['@subjective/charlie/1/'], dict(at=630, elapsed=dict(read=30)))
        s.answer(session.registry.token, reply())
        result = s.resume(key)
        self.assertEqual(self.db.read(result['node'], 'world', 'elapsed_minutes'), 600)
        self.assertEqual(s.status()['local']['@subjective/charlie/1/']['at'], 630)

    def test_undo_and_grant_change_reject_pending_callbacks(self):
        s = self.scheduler
        self.ask()
        (_, _, session), = s.dispatch(budget=1)
        self.epochs['anna'] = 'revoked'
        with self.assertRaises(PermissionError):
            s.answer(session.registry.token, reply())
        self.epochs['anna'] = 'anna-1'
        s.advance_local('charlie', 1, activity='read')
        self.db.undo('main', self.db.info()['branches']['main'])
        before = self.db.info()
        with self.assertRaises(PermissionError):
            session.query_recall({'cue': '信的下落'})
        with self.assertRaises(PermissionError):
            s.answer(session.registry.token, reply())
        self.assertEqual(self.db.info(), before)
        self.assertEqual(s.status()['window']['answers'], {})

    def test_rejected_prefix_does_not_publish_the_question(self):
        before = self.db.info()
        with self.assertRaises(tasks.BadProposal):
            self.ask(responders=('charlie',))
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.scheduler.status()['window'])

    def test_watch_only_observes_local_input(self):
        s = self.scheduler
        with self.assertRaises(tasks.BadProposal):
            s.schedule('anna', watch_field='character:bob/private')
        s.schedule('anna', watch_field='perception')
        self.assertFalse(s.opportunities('anna'))
        timeline.play(self.db, turn(say('news', FUTURE)))
        self.assertIn('subscription', [t['cause'] for t in s.opportunities('anna')])
        _, session = s.reflect('anna', budget=1)
        self.api.submit('main', session.registry.token, dict(operations={}))
        self.assertEqual(s.opportunities('anna'), [])
