"""One effect per matching journal occurrence, per rule and branch. No external side effects."""

from dataclasses import replace
import unittest

from runtime import Conflict
from runtime.persistent import PersistentRuntime
from test_native_facts import close, say
import timeline

from .test_scope_feedback import FeedbackFixture, SIGNAL


class ResponseProgressTest(FeedbackFixture, unittest.TestCase):
    progress = ('opened', 'acknowledged')

    def setUp(self):
        super().setUp()
        self.access = self.local

    def listener(self, branch):
        return PersistentRuntime.open(self.ir, lambda: self.access, self.store, branch)

    def pending(self, rule='opened', branch='main'):
        view = self.listener(branch).view(self.target)
        rows = view.get('journals', {}).get(self.slots['quotes'], [])
        start = view['metrics'][self.metrics[rule]]
        self.assertLessEqual(start, len(rows))
        # Only permanently irrelevant entries may be skipped. Stop at the first match.
        return next((i for i in range(start, len(rows)) if rows[i]['result'][self.slots['words']] == SIGNAL), None)

    def respond(self, rule='opened', branch='main', *, passage='front', revoke=False, expected=None):
        rt = self.listener(branch)
        rev = rt.revision if expected is None else expected
        with self.store.bind(branch, expected_revision=rev):
            pos = self.pending(rule, branch)
            commands = [dict(op='advance', scope=self.target, metric=self.metrics['elapsed'], delta=1)]
            actions = []
            actor = 'character:' + self.channel.listener
            if pos is not None:
                if rule == 'opened':
                    actions.append(dict(id='reply', type='spatial.SetDoor', roles=dict(actor=actor),
                                        params=dict(passage=passage, door='open')))
                else:
                    actions.append(dict(id='reply', type='speech.Say', roles=dict(actor=actor, room='scene:entrance'),
                                        params=dict(words='收到。')))
            turn = dict(input='等', narration='一分钟过去了。', minutes=1, actions=actions)
            node = timeline.play(self.db, turn, branch=branch)
            outcomes = timeline.reader(self.db, node).hot['turn']['outcomes']
            if actions:
                outcome, = outcomes
                self.assertEqual((outcome['id'], outcome['roles']['actor'], outcome['generations']['actor']),
                                 ('reply', actor, self.channel.listener_gen))
                if rule == 'opened':
                    self.assertEqual(outcome['type'], 'spatial.SetDoor')
                    success = dict(owner='passage:front', field='door', before='closed', after='open') in outcome['effects']
                else:
                    success = outcome['type'] == 'speech.Spoken'
                if success:
                    key = self.metrics[rule]
                    start = rt.view(self.target)['metrics'][key]
                    commands.append(dict(op='advance', scope=self.target, metric=key, delta=pos + 1 - start))
            if revoke:
                self.access = replace(self.local, write=frozenset())
            rt.commit(commands, expected_revision=rev)
        return outcomes

    def test_reads_and_another_rule_do_not_consume_the_quote(self):
        view = self.speak('main', say(words=SIGNAL), close())
        before = self.store.load('main')
        self.assertEqual([self.pending() for _ in range(3)], [0, 0, 0])
        self.assertEqual(self.store.load('main'), before)
        self.respond()
        self.db.close()
        self.connect()
        self.assertIsNone(self.pending())
        self.assertEqual(self.pending('acknowledged'), 0)
        ack, = self.respond('acknowledged')
        self.assertEqual(ack['type'], 'speech.Spoken')
        self.assertEqual(self.respond('acknowledged'), [])
        self.assertEqual(self.respond(), [])
        self.assertEqual(self.listener('main').view(self.target)['journals'], view['journals'])

    def test_equal_words_are_distinct_and_irrelevant_entries_do_not_rearm(self):
        self.speak('main', say(words='晚安。'), say('one', SIGNAL), say('two', SIGNAL), close())
        self.assertEqual(self.pending(), 1)
        self.respond()
        self.assertEqual(self.pending(), 2)
        noop, = self.respond()
        self.assertEqual(noop['effects'], [])
        self.assertEqual(self.pending(), 2)
        self.speak('main', say(words='再见。'), close())
        self.respond()
        self.assertIsNone(self.pending())
        self.speak('main', say(words='无关。'), close())
        self.assertEqual(self.respond(), [])
        self.speak('main', say(words=SIGNAL))  # Closed door: no new quote.
        self.assertIsNone(self.pending())

    def test_identical_new_turn_after_completion_is_a_new_occurrence(self):
        for index in range(2):
            self.speak('main', say(words=SIGNAL), close())
            self.assertEqual(self.pending(), index)
            opened, = self.respond()
            self.assertEqual(opened['effects'][0]['after'], 'open')
            self.assertEqual(self.respond(), [])

    def test_failed_action_and_revoked_write_retry_from_same_occurrence(self):
        self.speak('main', say(words=SIGNAL), close())
        before = self.store.load('main')
        for error, kwargs in [(ValueError, dict(passage='missing')), (PermissionError, dict(revoke=True))]:
            with self.assertRaises(error):
                self.respond(**kwargs)
            self.access = self.local
            self.assertEqual(self.store.load('main'), before)
            self.assertEqual(self.pending(), 0)
        self.respond()
        self.assertIsNone(self.pending())

    def test_forks_and_rewind_restore_progress_and_reject_stale_revision(self):
        self.speak('main', say(words=SIGNAL), close())
        old = self.store.load('main')
        self.store.fork('main', 'before', old['revision'])
        self.respond()
        done = self.store.load('main')
        self.store.fork('main', 'after', done['revision'])
        self.assertEqual(self.pending(branch='before'), 0)
        self.assertIsNone(self.pending(branch='after'))
        self.store.rewind('main', old['head'], done['revision'])
        with self.assertRaises(Conflict):
            self.respond(expected=old['revision'])
        self.assertEqual(self.pending(), 0)
        self.respond()
        self.assertIsNone(self.pending())
        self.assertEqual(self.pending(branch='before'), 0)

    def test_response_does_not_reclaim_bounded_journal_capacity(self):
        self.speak('main', *(say(f's{i}', SIGNAL) for i in range(8)), close())
        self.respond()
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'frame journal full'):
            self.speak('main', say(words=SIGNAL))
        self.assertEqual(self.store.load('main'), before)
        self.assertEqual(self.pending(), 1)
