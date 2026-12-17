"""R1 substitution and native rejection, including forged intent plus outcome."""

import json
from unittest.mock import patch

from domains import communication
from runtime import tasks
from runtime.cognition_scheduler import CognitionScheduler
from .test_activities import ActivityCase
from .test_cognition_scheduler import ConversationCase, reply
from .test_subjective_patch import THOUGHT
from tests.fixtures.study import StudyDomain


class CoreOnly(ConversationCase):
    def test_no_activity_or_optional_action(self):
        registry = communication.default_actions(include_inventory=False)
        self.assertEqual(set(registry), {communication.COMMUNICATE})
        s = CognitionScheduler(self.api, actions=registry)
        self.assertIsNone(s.activities.domain)
        key = self.ask(s)
        (_, env, box), = s.dispatch(budget=1)
        self.assertIn(THOUGHT, str(env['payload']))
        self.assertEqual(box.query_recall({'cue': '信的下落'})['rows'][0]['text'], THOUGHT)
        no_handler = reply()
        no_handler['action_attempts'] = [dict(operation='inventory.Hold', arguments={})]
        with self.assertRaises(tasks.BadProposal):
            s.answer(box.registry.token, no_handler)
        s.answer(box.registry.token, reply('好。'))
        result = s.resume(key)
        self.assertEqual(result['outcomes'][0]['params']['words'], '好。')
        self.assertNotIn('activity', s.status())

    def test_journal_facet_injection(self):
        s = self.scheduler
        key = self.ask(s)
        (_, _, box), = s.dispatch(budget=1)
        s.answer(box.registry.token, reply())
        before = self.db.info()
        settle = self.db._settle

        def tamper(candidate, outcome, preview):
            data = json.loads(outcome)
            audience = data['journal']['deliveries'][0]['audience']
            audience[who] = dict(audience['bob'], facets=features)
            return settle(candidate, json.dumps(data), preview)

        for who, features in [('bob', dict(subjective_context=THOUGHT)), ('charlie', dict(speech_rate='slow'))]:
            with patch.object(self.db, '_settle', tamper), self.assertRaisesRegex(ValueError, 'facets'):
                s.resume(key)
            self.assertEqual(before, self.db.info())


class InvalidDomain(ActivityCase):
    def setUp(self):
        self.activity_domain = StudyDomain()
        super().setUp()

    def rejected(self, method, replace, operation):
        before = self.db.info()
        original = getattr(self.activity_domain, method)

        def forged(*args):
            result = original(*args)
            replace(args[0], result)
            return result

        with patch.object(self.activity_domain, method, forged), patch.object(
                self.db, '_settle', wraps=self.db._settle) as native:
            with self.assertRaisesRegex(ValueError, 'invalid activity'):
                operation()
            self.assertTrue(native.called)
        self.assertEqual(before, self.db.info())

    def test_unknown_resource_capability(self):
        original = self.activity_domain.schema

        def invalid(config):
            spec = original(config)
            spec['claims']['search'][0]['capability'] = 'absent.Unknown'
            return spec

        with patch.object(self.activity_domain, 'schema', invalid), self.assertRaisesRegex(ValueError, 'invalid activity'):
            self.begin()
        status = self.scheduler.status()
        self.assertEqual(status['window']['status'], 'resolved')
        self.assertEqual(status['activity']['entities'], {})
        self.assertEqual(status['activity']['locks'], {})

    def test_signal_injection_and_blocked_recipient(self):
        s = self.begin()
        def private(frame, _):
            frame.book['signals']['@subjective/anna/1/'][-1]['subjective_context'] = THOUGHT

        def blocked(frame, _):
            frame.book['signals']['@subjective/charlie/1/'] = [frame.book['signals']['@subjective/anna/1/'][-1]]

        for mutation in (private, blocked):
            self.rejected('checkpoint', mutation, lambda: s.activities.advance(602))

    def test_terminal_claim_survives_interrupt(self):
        s = self.begin()
        def leak(frame, _):
            a = frame.book['entities']['@activity/search_1']
            frame.finish(a, 'interrupted')
            frame.book['locks'][a['plan']['locks'][0]] = '@activity/search_1'

        self.rejected('checkpoint', leak, lambda: s.activities.advance(602))

    def test_replan_cannot_rewrite_history_or_schedule_in_the_past(self):
        s = self.begin()
        s.activities.advance(603)
        _, box = s.reflect('anna', budget=1)
        def mutate(frame, _):
            frame.book['entities']['@activity/search_1']['completed_checkpoints'][0]['at'] -= 1

        def backdate(frame, _):
            frame.book['entities']['@activity/search_1']['plan']['checkpoints'][0]['at'] = frame.at

        def submit():
            self.api.submit('main', box.registry.token, dict(operations={}, activity_adjustment=dict(approach='hasty')))

        for mutation in (mutate, backdate):
            self.rejected('adjust', mutation, submit)
        submit()
