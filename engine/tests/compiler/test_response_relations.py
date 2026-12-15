"""Out-of-order responses in a bounded, preapproved local graph."""

from copy import deepcopy
import unittest

from runtime.graph import rewrite
from runtime.persistent import PersistentRuntime
from test_native_facts import close, say
import timeline

from .test_scope_feedback import FeedbackFixture, SIGNAL
from .test_scoped_graph import edge, node, ref, span


class ResponseRelationsTest(FeedbackFixture, unittest.TestCase):
    selectors = ('responses',)

    def bindings(self):
        self.selector = self.slots['responses']
        self.scope = ref(*next(iter(self.local.read)))
        self.limits = dict(max_nodes=20, max_edges=16, max_bytes=8192, counters={'time': 0},
                           allowed_ops=['assert', 'GC'], node_types={'Quote': {'minimum': []}, 'Response': {}},
                           edge_types={'Used': dict(source='Response', target='Quote', max_out=2,
                                                   lifecycle_protection='keep_dormant')})
        # Reserve handles, not observations. Only the journal establishes which ones exist.
        self.handles = {f'frame:{i}': f'q{i}' for i in range(8)}
        self.rules = {f'ack{i}': [q] for i, q in enumerate(self.handles.values())}
        self.rules['gate'] = ['q1', 'q2']
        nodes = [node(q, 'Quote') for q in self.handles.values()]
        nodes.extend(node(name, 'Response') for name in self.rules)
        graph = dict(scope=self.scope, type_version=1, nodes=nodes, edges=[], anchors={}, dedup={}, boundary=[])
        graph = rewrite(graph, [], scope=self.scope, limits=self.limits)
        programs = {}
        for name, targets in self.rules.items():
            ops = [dict(op='assert', edge=edge(f'{name}_{q}', name, q, 'Used', valid_span=span(0)))
                   for q in targets]
            programs[name] = dict(op='rewrite', selector=self.selector, operations=ops, limits=self.limits)
        programs['wrong_gen'] = deepcopy(programs['gate'])
        programs['wrong_gen']['operations'][1]['edge']['target']['gen'] += 1
        return {self.target: dict(selections={self.selector: {'graph': graph}})}, {self.target: programs}

    def listener(self, branch='main'):
        return PersistentRuntime.open(self.ir, lambda: self.local, self.store, branch, programs=self.programs)

    def graph(self, view):
        return view['selections'][self.selector]['graph']

    def quotes(self, view):
        rows = view.get('journals', {}).get(self.slots['quotes'], [])
        return {self.handles[row['logical_event']]: row['result'][self.slots['words']] for row in rows}

    def completed(self, graph):
        used = {}
        for link in graph['edges']:
            used.setdefault(link['source']['id'], set()).add(link['target']['id'])
        for name, targets in used.items():
            self.assertEqual(targets, set(self.rules[name]))
        return set(used)

    def pending(self, view):
        signals = {q for q, words in self.quotes(view).items() if words == SIGNAL}
        enabled = {name for name, targets in self.rules.items() if signals.issuperset(targets)}
        return enabled - self.completed(self.graph(view))

    def respond(self, name, *, branch='main', fault=False):
        rt = self.listener(branch)
        rev = rt.revision
        with self.store.bind(branch, expected_revision=rev):
            view = rt.view(self.target)
            if name not in self.pending(view):
                raise ValueError('not pending')
            actor = 'character:' + self.channel.listener
            if name == 'gate':
                action = dict(id='reply', type='spatial.SetDoor', roles=dict(actor=actor),
                              params=dict(passage='front', door='open'))
            else:
                action = dict(id='reply', type='speech.Say', roles=dict(actor=actor, room='scene:entrance'),
                              params=dict(words='收到。'))
            turn = dict(input='等', narration='一分钟过去了。', minutes=1, actions=[action])
            head = timeline.play(self.db, turn, branch=branch)
            result, = timeline.reader(self.db, head).hot['turn']['outcomes']
            self.assertEqual((result['id'], result['roles']['actor'], result['generations']['actor']),
                             ('reply', actor, self.channel.listener_gen))
            if name == 'gate':
                self.assertEqual(result['type'], 'spatial.SetDoor')
                if dict(owner='passage:front', field='door', before='closed', after='open') not in result['effects']:
                    raise ValueError('no opening')
            else:
                self.assertEqual(result['type'], 'speech.Spoken')
            command = dict(op='program', scope=self.target, name='wrong_gen' if fault else name)
            rt.commit([command], expected_revision=rev)
        return result

    def three(self):
        return self.speak('main', *(say(f's{i}', SIGNAL) for i in range(3)), close())

    def test_b_before_a_and_c_survives_reopen_and_rejects_second_action(self):
        self.three()
        self.respond('ack1')
        self.db.close()
        self.connect()
        rt = self.listener()
        self.assertEqual(self.pending(rt.view(self.target)), {'ack0', 'ack2', 'gate'})
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'not pending'):
            self.respond('ack1')
        self.assertEqual(self.store.load('main'), before)
        self.respond('ack0')
        self.assertEqual(self.pending(rt.view(self.target)), {'ack2', 'gate'})

    def test_one_to_many_and_many_to_one_share_a_quote(self):
        self.three()
        self.respond('ack1')
        self.respond('gate')
        view = self.listener().view(self.target)
        self.assertEqual(self.pending(view), {'ack0', 'ack2'})
        self.assertEqual({(e['source']['id'], e['target']['id']) for e in self.graph(view)['edges']},
                         {('ack1', 'q1'), ('gate', 'q1'), ('gate', 'q2')})

    def test_preallocated_handles_are_not_observations(self):
        view = self.speak('main', say('first', SIGNAL), say('second', '晚安。'), close(), say('third', SIGNAL))
        self.assertEqual(self.pending(view), {'ack0'})
        for name in ('ack1', 'ack2', 'gate'):
            with self.assertRaisesRegex(ValueError, 'not pending'):
                self.respond(name)

    def test_graph_shape_alone_does_not_prove_delivery(self):
        rt = self.listener()
        before = rt.view(self.target)
        self.assertFalse(self.quotes(before))
        self.assertFalse(self.pending(before))
        # A trusted caller can preview this fixed rewrite without any journal match.
        trial = rt.preview([dict(op='program', scope=self.target, name='ack1')])
        self.assertTrue(trial['events'][0]['result']['changed'])
        self.assertEqual(rt.view(self.target), before)

    def test_wrong_generation_in_second_link_aborts_native_action_and_both_links(self):
        self.three()
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'unavailable local reference'):
            self.respond('gate', fault=True)
        self.assertEqual(self.store.load('main'), before)
        self.assertEqual(self.db.execute('SELECT count(*) FROM nodes').fetchone()[0], 2)
        self.respond('gate')
        self.assertEqual(self.completed(self.graph(self.listener().view(self.target))), {'gate'})

    def test_same_local_handle_on_divergent_branches_does_not_share_completion(self):
        for branch in ('main', 'other'):
            self.speak(branch, say(words=SIGNAL))
        self.respond('ack0')
        self.assertEqual(self.pending(self.listener().view(self.target)), set())
        self.assertEqual(self.pending(self.listener('other').view(self.target)), {'ack0'})

    def test_local_graph_gc_keeps_identity_but_does_not_prune_the_journal(self):
        self.three()
        self.respond('ack1')
        view = self.listener().view(self.target)
        # Detached representation experiment only: static programs cannot import dynamic words.
        graph = self.graph(view)
        quote = next(n for n in graph['nodes'] if n['id'] == 'q1')
        quote['attrs']['words'] = self.quotes(view)['q1']
        reduced = rewrite(graph, [dict(op='GC', nodes=[ref('q1')])], scope=self.scope, limits=self.limits)
        self.assertNotIn(SIGNAL, str(reduced))
        self.assertIn(dict(node('q1', 'Quote'), dormant=True), reduced['nodes'])
        self.assertEqual(self.completed(reduced), {'ack1'})
        self.assertEqual(self.quotes(self.listener().view(self.target))['q1'], SIGNAL)
