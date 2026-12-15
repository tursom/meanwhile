"""A trusted, single-consumer experiment with a bounded suffix of delivered frames."""

from dataclasses import replace
import unittest

from native_facts import NativeFacts
from runtime import Conflict, metrics
from runtime.persistent import PersistentRuntime, _check_barriers
from test_native_facts import close, say
import timeline

from .test_dynamic_occurrences import DynamicFixture
from .test_scope_feedback import SIGNAL
from .test_scoped_graph import ref


class RetainedFixture(DynamicFixture):
    progress = ('issued',)

    def retained(self, local):
        rows = local.get('journals', {}).get(self.slots['quotes'], [])
        end = local['metrics']['current'][self.metrics['issued']]
        start = end - len(rows)
        cursor = local['selections'][self.slot]['graph']['anchors']['imported']
        if not 0 <= start <= cursor <= end or any(
                row['logical_event'] != f'frame:{i}' for i, row in enumerate(rows, start)):
            raise ValueError('inconsistent retained range')
        return rows, start, cursor, end

    def sync_graph(self, local):
        rows, start, cursor, _ = self.retained(local)
        graph = self.validate(local['selections'][self.slot]['graph'])
        return self.append_quotes(graph, rows[cursor - start:])

    def deliver(self, *actions, trim=0, branch='main', expected=None, revoke=False):
        # This fixture alone owns both the deterministic journal and its dedicated Counter.
        access = self.full
        rt = PersistentRuntime.open(self.ir, lambda: access, self.store, branch)
        revision = rt.revision if expected is None else expected
        turn = dict(input='发言', narration='门边传来人声。', minutes=0, actions=list(actions))
        trace = NativeFacts(self.channel.sample)
        with self.store.bind(branch, expected_revision=revision):
            timeline.play(self.db, turn, branch=branch, recorder=trace)
            commands = self.channel.plan('tursom', turn, trace.rows)
            with rt._guard(commands):
                snapshot = rt._load()
                engine = rt._restore(snapshot)
                scopes = {self.channel.source, self.target}
                routes = [self.channel.route]
                engine._authorize(scopes, routes, write=True)
                for command in commands:
                    _check_barriers(snapshot, command, engine._routes)
                rows, start, cursor, end = self.retained(snapshot['state'][self.target])
                if type(trim) is not int or not 0 <= trim <= cursor - start:
                    raise ValueError('cannot trim unimported entries')
                del rows[:trim]
                kept = len(rows)
                receipt = engine.commit(commands, expected_revision=revision)
                local = engine._state[self.target]
                fresh = local.get('journals', {}).get(self.slots['quotes'], [])[kept:]
                self.assertEqual(len(fresh), sum(e.get('append_to') == self.slots['quotes']
                                                 for e in receipt['events'] if e['scope'] == self.target))
                # The stock frame labels are positional. Replace only this batch's provisional labels.
                for i, row in enumerate(fresh, end):
                    row['logical_event'] = f'frame:{i}'
                events = metrics.advance(engine._plans[self.target], local['metrics'], local['fields'],
                                         self.metrics['issued'], len(fresh))
                self.assertEqual(events, [])
                self.retained(local)
                if revoke:
                    access = replace(access, routes=frozenset())
                engine._authorize(scopes, routes, write=True)
                snapshot['state'] = engine._state
                rt._publish(snapshot, scopes)
        return self.labels(branch)

    def labels(self, branch='main'):
        view = self.listener(branch).view(self.target)
        return [row['logical_event'] for row in view.get('journals', {}).get(self.slots['quotes'], [])]


class RetainedOccurrencesTest(RetainedFixture, unittest.TestCase):
    def test_full_journal_reuses_space_not_numbers_or_graph_nodes(self):
        batch = [say(f's{i}', SIGNAL) for i in range(8)]
        self.deliver(*batch)
        self.step()
        self.assertEqual(self.deliver(*batch[:3], trim=3), [f'frame:{i}' for i in range(3, 11)])
        graph = self.step()
        self.assertEqual([n['attrs']['occurrence'] for n in graph['nodes']], [f'frame:{i}' for i in range(11)])
        self.assertEqual(self.step(), graph)

    def test_all_trimmed_then_muffled_reopen_and_repeat(self):
        self.deliver(say(words=SIGNAL))
        self.step()
        self.assertEqual(self.deliver(close(), say(words=SIGNAL), trim=1), [])
        self.db.close()
        self.connect()
        opened = dict(close(), id='open', params=dict(passage='front', door='open'))
        self.assertEqual(self.deliver(opened, say(words=SIGNAL)), ['frame:1'])
        self.assertEqual(self.step()['anchors']['imported'], 2)

    def test_cannot_trim_unread_but_can_keep_unread_tail(self):
        self.deliver(say(words='甲'))
        self.step()
        self.deliver(say(words='乙'))
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'cannot trim unimported'):
            self.deliver(say(words='丙'), trim=2)
        self.assertEqual(self.store.load('main'), before)
        self.assertEqual(self.deliver(say(words='丙'), trim=1), ['frame:1', 'frame:2'])
        self.assertEqual([n['attrs']['words'] for n in self.step()['nodes']], ['甲', '乙', '丙'])

    def test_capacity_failure_and_revocation_rollback_trim_and_sequence(self):
        self.deliver(*(say(f's{i}', SIGNAL) for i in range(8)))
        self.step()
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'frame journal full'):
            self.deliver(say(), say('more'), trim=1)
        self.assertEqual(self.store.load('main'), before)
        with self.assertRaises(PermissionError):
            self.deliver(say(), trim=1, revoke=True)
        self.assertEqual(self.store.load('main'), before)
        self.assertEqual(self.deliver(say(), trim=1)[-1], 'frame:8')
        with self.assertRaises(Conflict):
            self.deliver(say(), trim=1, expected=before['revision'])

    def test_gc_and_response_history_do_not_consume_or_reissue_frame_numbers(self):
        self.deliver(say(words=SIGNAL))
        self.step()
        self.step('ack', [ref('n1')], collect=[ref('n1')])
        self.assertEqual(self.deliver(say(words=SIGNAL), trim=1), ['frame:1'])
        graph = self.step()
        self.assertTrue(graph['nodes'][0]['dormant'])
        self.assertEqual(graph['nodes'][-1]['id'], 'n3')
        self.assertEqual(graph['nodes'][-1]['attrs']['occurrence'], 'frame:1')
        graph = self.step('ack', [ref('n3')])
        self.assertEqual([link['target'] for link in graph['edges']], [ref('n1'), ref('n3')])

    def test_sequence_is_local_to_lineage_not_a_cross_branch_token(self):
        self.deliver(say(words='甲'))
        self.step()
        base = self.store.load('main')
        self.store.fork('main', 'fork', base['revision'])
        self.assertEqual(self.deliver(say(words='乙'), trim=1), ['frame:1'])
        stale = self.store.load('main')
        self.assertEqual(self.deliver(say(words='丙'), branch='fork', trim=1), ['frame:1'])
        self.store.rewind('main', base['head'], stale['revision'])
        self.assertEqual(self.labels(), ['frame:0'])
        self.assertEqual(self.deliver(say(words='丁'), trim=1), ['frame:1'])
        with self.assertRaises(Conflict):
            self.step(expected=stale['revision'])
        self.assertEqual(self.step()['nodes'][-1]['attrs']['words'], '丁')
        self.assertEqual(self.step(branch='fork')['nodes'][-1]['attrs']['words'], '丙')
