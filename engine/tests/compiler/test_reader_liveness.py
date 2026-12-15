"""One journal importer, several local computations with independent detail lifetimes."""

from dataclasses import replace
import unittest

from runtime.lifecycle import protected
from runtime.tasks import barrier
from test_native_facts import say
import timeline

from .test_retained_occurrences import RetainedFixture
from .test_scope_feedback import SIGNAL
from .test_scoped_graph import edge, node, ref, span


class ReaderLivenessTest(RetainedFixture, unittest.TestCase):
    batch_size = None

    def bindings(self):
        initial, programs = super().bindings()
        self.limits['node_types']['Job'] = {}
        self.limits['edge_types']['Needs'] = dict(source='Job', target='Quote', max_out=1,
                                                  lifecycle_protection='keep_alive')
        return initial, programs

    def append_quotes(self, graph, fresh):
        offset = len(graph['nodes'])
        graph = super().append_quotes(graph, fresh[:self.batch_size])
        for quote in graph['nodes'][offset:]:
            for reader in ('size', 'match'):
                key = f"{reader}_{quote['id']}"
                graph['nodes'].append(node(key, 'Job', reader=reader))
                graph['edges'].append(edge('needs_' + key, key, quote['id'], 'Needs'))
        return self.validate(graph)

    def finish(self, *jobs, revoke=False, branch='main'):
        # Drain work already on the graph even if importing another row would exceed its limit.
        rt = self.listener(branch)
        with self.store.bind(branch, expected_revision=rt.revision), rt._guard():
            rt._engine._authorize([self.target], write=True)
            snapshot = rt._load()
            barrier(snapshot['execution']['pending'], self.target, writes=None)
            local = snapshot['state'][self.target]
            graph = self.validate(local['selections'][self.slot]['graph'])
            nodes = {n['id']: n for n in graph['nodes']}
            needs = {e['source']['id']: e['target']['id'] for e in graph['edges'] if e['type'] == 'Needs'}
            if len(set(jobs)) != len(jobs) or not set(jobs) <= needs.keys():
                raise ValueError('not pending')
            for key in jobs:
                reader = nodes[key]['attrs']['reader']
                text = nodes[needs[key]]['attrs']['words']
                amount = len(text) if reader == 'size' else int(text == SIGNAL)
                graph['anchors'][reader] = graph['anchors'].get(reader, 0) + amount
            candidates = [ref(k, n['gen']) for k, n in nodes.items() if k in jobs or n['type'] == 'Quote']
            graph = self.validate(graph, dict(op='GC', nodes=candidates))
            timeline.play(self.db, dict(input='等', narration='一分钟过去了。', minutes=1), branch=branch)
            if revoke:
                self.access = replace(self.local, write=frozenset())
            rt._engine._authorize([self.target], write=True)
            local['selections'][self.slot] = {'graph': graph}
            rt._publish(snapshot, {self.target})
        return self.graph(branch)

    def test_slow_reader_after_trim_and_reopen_then_only_response_identity(self):
        self.deliver(say(words=SIGNAL))
        self.step()
        self.step('ack', [ref('n1')])
        self.deliver(say(words='晚安。'), trim=1)
        self.assertEqual(self.labels(), ['frame:1'])
        first = self.finish('size_n1')
        self.assertEqual(first['anchors']['size'], len(SIGNAL))
        self.assertIn(SIGNAL, str(first))
        self.db.close()
        self.connect()
        last = self.finish('match_n1')
        self.assertEqual(last['anchors']['match'], 1)
        self.assertNotIn(SIGNAL, str(last))
        self.assertIn(dict(node('n1', 'Quote'), dormant=True), last['nodes'])
        self.assertEqual([e['type'] for e in last['edges']], ['Used'])
        self.assertEqual(self.step()['anchors']['imported'], 2)

    def test_later_quote_can_be_collected_while_earlier_is_still_needed(self):
        self.deliver(say('first', SIGNAL), say('second', '晚安。'))
        self.step()
        graph = self.finish('size_n2', 'match_n2', 'match_n1')
        self.assertEqual({n['id'] for n in graph['nodes']}, {'n1', 'size_n1'})
        self.assertEqual(graph['anchors']['match'], 1)
        with self.assertRaisesRegex(ValueError, 'not pending'):
            self.finish('size_n2')
        final = self.finish('size_n1')
        self.assertFalse(final['nodes'])
        self.assertEqual(final['anchors']['size'], len(SIGNAL + '晚安。'))
        self.assertEqual(self.step(), final)

    def test_revoked_publication_does_not_release_dependencies_or_count_twice(self):
        self.deliver(say(words=SIGNAL))
        self.step()
        before = self.store.load('main')
        with self.assertRaises(PermissionError):
            self.finish('size_n1', 'match_n1', revoke=True)
        self.access = self.local
        self.assertEqual(self.store.load('main'), before)
        self.assertEqual(self.finish('match_n1')['anchors']['match'], 1)

    def test_graph_pressure_then_journal_pressure_and_recovery(self):
        self.limits['max_nodes'] = 6
        self.deliver(say('a', SIGNAL), say('b', SIGNAL))
        self.step()
        self.finish('size_n1', 'size_n2')  # Four live nodes, next import needs three.
        self.deliver(say(words=SIGNAL), trim=2)
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'graph limit'):
            self.step()
        self.assertEqual(self.store.load('main'), before)
        self.finish('match_n2')
        self.assertEqual(self.step()['anchors']['imported'], 3)
        self.deliver(*(say(f's{i}', SIGNAL) for i in range(8)), trim=1)
        with self.assertRaisesRegex(ValueError, 'frame journal full'):
            self.deliver(say())
        self.finish('match_n1', 'size_n3', 'match_n3')
        self.assertFalse(self.graph()['nodes'])
        # Emptying the graph cannot make an indivisible batch of 24 nodes fit in six.
        with self.assertRaisesRegex(ValueError, 'graph limit'):
            self.step()
        self.assertEqual(self.graph()['anchors']['imported'], 3)

    def test_late_dependency_cannot_restore_dormant_detail(self):
        self.deliver(say(words=SIGNAL))
        self.step()
        self.step('ack', [ref('n1')])
        graph = self.finish('size_n1', 'match_n1')
        graph['nodes'].append(node('late', 'Job', reader='size'))
        graph['edges'].append(edge('late_need', 'late', 'n1', 'Needs'))
        after = self.validate(graph, dict(op='GC', nodes=[ref('n1')]))
        self.assertIn(dict(node('n1', 'Quote'), dormant=True), after['nodes'])

    def test_bounded_drain_matches_whole_batch_for_independent_sums(self):
        self.deliver(*(say(f's{i}', SIGNAL if i % 2 else '雨。') for i in range(8)))
        self.store.fork('main', 'small', self.store.load('main')['revision'])
        full = self.step()
        jobs = [n['id'] for n in full['nodes'] if n['type'] == 'Job']
        reference = self.finish(*jobs)
        self.limits['max_nodes'] = 6
        self.batch_size = 2
        for end in (2, 4, 6, 8):
            part = self.step(branch='small')
            self.assertEqual(part['anchors']['imported'], end)
            self.assertEqual(len(part['nodes']), 6)
            jobs = [n['id'] for n in part['nodes'] if n['type'] == 'Job']
            drained = self.finish(*jobs, branch='small')
            self.assertEqual(drained['nodes'], [])
        self.assertEqual(drained, reference)
        self.assertEqual(drained['anchors']['match'], 4)

    def test_rooted_dependencies_and_expiry_do_not_follow_reference_integrity_alone(self):
        self.deliver(say(words=SIGNAL))
        graph = self.step()
        self.limits['edge_types']['Waits'] = dict(source='Job', target='Job', lifecycle_protection='keep_alive')
        graph['nodes'].append(node('root', 'Job'))
        graph['edges'].append(edge('wait', 'root', 'size_n1', 'Waits', valid_span=span(0, 0)))
        candidates = {'n1', 'size_n1', 'match_n1'}
        gc = dict(op='GC', nodes=[ref(k) for k in sorted(candidates)])
        live = protected(candidates, {'root'}, {'root': {'size_n1'}, 'size_n1': {'n1'}}, {})
        self.assertEqual({n['id'] for n in self.validate(graph, gc)['nodes']}, live | {'root'})
        self.assertEqual(live, {'size_n1', 'n1'})
        self.limits['counters']['time'] = 1
        self.assertEqual(self.validate(graph, gc)['nodes'], [node('root', 'Job')])
        self.limits['counters']['time'] = 0
        self.limits['edge_types']['Waits'].update(lifecycle_protection='none', referential_integrity='strict')
        self.assertEqual(self.validate(graph, gc)['nodes'], [node('root', 'Job')])
