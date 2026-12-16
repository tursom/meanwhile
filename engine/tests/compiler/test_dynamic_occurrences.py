"""Trusted selector-owner experiment. No production command, external IDs or save migration."""

from contextlib import contextmanager
from dataclasses import replace
import unittest

from native_db import NativeDB
from native_facts import NativeFacts
from runtime import Conflict
from runtime.graph import rewrite
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from runtime.tasks import barrier
from test_native_facts import close, recorded_play, say
import timeline

from .test_scope_feedback import FeedbackFixture, SIGNAL
from .test_scoped_graph import node, ref, span


class DynamicFixture(FeedbackFixture):
    selectors = ('history',)

    # These experimental selector/GC operations are not bound story commands.
    # Run a disposable unbound Story for action evidence and own the graph separately.
    def start(self, root, initial):
        self.connect()
        self.db.start_facts(root)
        PersistentRuntime.create(self.ir, lambda: self.full, self.store, initial=initial)

    def connect(self):
        self.db = NativeDB(self.path, 'rw' if self.path.exists() else 'rwc')
        self.addCleanup(self.db.close)
        self.store = ProgramStore(self.path.with_suffix('.program'))
        self.addCleanup(self.store.close)

    def reopen(self):
        self.db.close()
        self.store.close()
        self.connect()

    def fork(self, name, revision):
        super().fork(name, revision)
        self.store.fork('main', name, revision)

    def rewind(self, head, revision):
        self.store.rewind('main', head, revision)
        position = self.db.info()['branches']['main']
        self.assertEqual(position['revision'], revision)
        while position['head'] != head:
            position = self.db.undo('main', position)['branches']['main']

    @contextmanager
    def trial(self, branch, revision):
        before = self.db.info()
        if before['branches'][branch]['revision'] != revision:
            raise Conflict('stale revision')
        self.db.begin(write=True)
        try:
            with self.db, self.store.transaction():
                timeline.checkout(self.db, branch)
                yield
                self.assertEqual(self.db.info()['branches'], self.store.info()['branches'])
                self.assertEqual(self.store.load(branch)['revision'], revision + 1)
        except BaseException:
            self.assertEqual(self.db.info(), before)
            raise

    def speak(self, branch, *actions):
        rt = PersistentRuntime.open(self.ir, lambda: self.full, self.store, branch)
        turn = dict(input='发言', narration='门边传来人声。', minutes=0, actions=list(actions))
        trace = NativeFacts(self.channel.sample)
        rev = rt.revision
        with self.trial(branch, rev):
            recorded_play(self.db, turn, trace)
            rt.commit(self.channel.plan('tursom', turn, trace.rows), expected_revision=rev)
        return rt.view(self.target)

    def bindings(self):
        self.slot = self.slots['history']
        self.scope = ref(*next(iter(self.local.read)))
        self.access = self.local
        self.limits = dict(max_nodes=24, max_edges=32, max_bytes=8192, counters={'time': 0},
                           allowed_ops=['assert', 'GC'], node_types={'Quote': {'minimum': []}, 'Response': {}},
                           edge_types={'Used': dict(source='Response', target='Quote',
                                                   lifecycle_protection='keep_dormant')})
        graph = dict(scope=self.scope, type_version=1, nodes=[], edges=[], boundary=[], dedup={},
                     anchors=dict(imported=0, serial=0))
        return {self.target: dict(selections={self.slot: {'graph': graph}})}, {}

    def listener(self, branch='main'):
        return PersistentRuntime.open(self.ir, lambda: self.access, self.store, branch)

    def graph(self, branch='main'):
        return self.listener(branch).view(self.target)['selections'][self.slot]['graph']

    def validate(self, graph, *operations):
        return rewrite(graph, list(operations), scope=self.scope, limits=self.limits)

    def sync_graph(self, local):
        graph = self.validate(local['selections'][self.slot]['graph'])
        rows = local.get('journals', {}).get(self.slots['quotes'], [])
        return self.import_rows(graph, rows)

    def import_rows(self, graph, rows):
        # This test owns only the selector, never the append-only input journal.
        cursor = graph['anchors']['imported']
        if cursor > len(rows) or any(r['logical_event'] != f'frame:{i}' for i, r in enumerate(rows)):
            raise ValueError('not an append-only stream')
        return self.append_quotes(graph, rows[cursor:])

    def append_quotes(self, graph, fresh):
        for row in fresh:
            graph['anchors']['serial'] += 1
            graph['nodes'].append(node(f"n{graph['anchors']['serial']}", 'Quote',
                                       occurrence=row['logical_event'], words=row['result'][self.slots['words']]))
        graph['anchors']['imported'] += len(fresh)
        return self.validate(graph)

    def action(self, graph, rule, causes):
        # Requests name local references, not operations or arbitrary native actions.
        keys = {(r['id'], r['gen']) for r in causes}
        valid = {(n['id'], n['gen']) for n in graph['nodes']
                 if n['type'] == 'Quote' and n['attrs'].get('words') == SIGNAL}
        if not keys or len(keys) != len(causes) or not keys <= valid:
            raise ValueError('unavailable cause')
        for n in graph['nodes']:
            if n['type'] == 'Response' and n['attrs']['rule'] == rule:
                linked = {(e['target']['id'], e['target']['gen']) for e in graph['edges']
                          if e['source'] == ref(n['id'], n['gen'])}
                if linked == keys:
                    raise ValueError('already responded')
        actor = 'character:' + self.channel.listener
        action = dict(id=f"reply{graph['anchors']['serial'] + 1}", roles=dict(actor=actor),
                      expected_generations={'actor': self.channel.listener_gen})
        if rule == 'ack':
            action['roles']['room'] = 'scene:entrance'
            return dict(action, type='speech.Say', params=dict(words='收到。'))
        if rule == 'gate' and len(keys) >= 2:
            return dict(action, type='spatial.SetDoor', params=dict(passage='front', door='open'))
        raise ValueError('unapproved response')

    def record(self, graph, rule, causes, action, outcome):
        kind = 'speech.Spoken' if rule == 'ack' else 'spatial.SetDoor'
        if (outcome['id'] != action['id'] or outcome['type'] != kind or outcome['roles'] != action['roles']
                or outcome['generations']['actor'] != self.channel.listener_gen or outcome['params'] != action['params']):
            raise ValueError('unverified response')
        if rule == 'gate' and dict(owner='passage:front', field='door', before='closed', after='open') not in outcome['effects']:
            raise ValueError('no opening')
        graph['anchors']['serial'] += 1
        key = f"n{graph['anchors']['serial']}"
        graph['nodes'].append(node(key, 'Response', rule=rule, receipt=outcome['id'], at=outcome['at']))
        links = [dict(op='assert', edge=dict(node(f'{key}_{i}', 'Used'), source=ref(key),
                                             target=cause, valid_span=span(0))) for i, cause in enumerate(causes)]
        return self.validate(graph, *links)

    def step(self, rule=None, causes=(), *, collect=(), branch='main', revoke=False, expected=None):
        rt = self.listener(branch)
        rev = rt.revision if expected is None else expected
        with self.trial(branch, rev), rt._guard():
            rt._engine._authorize([self.target], write=True)
            snapshot = rt._load()
            barrier(snapshot['execution']['pending'], self.target, writes=None)
            local = snapshot['state'][self.target]
            self.assertNotIn('domain_private', local)
            graph = self.sync_graph(local)
            actions = [self.action(graph, rule, causes)] if rule else []
            turn = dict(input='等', narration='一分钟过去了。', minutes=1, actions=actions)
            head = timeline.play(self.db, turn, branch=branch)
            if actions:
                outcome, = timeline.reader(self.db, head).hot['turn']['outcomes']
                graph = self.record(graph, rule, causes, actions[0], outcome)
            if collect:
                quotes = [ref(n['id'], n['gen']) for n in graph['nodes'] if n['type'] == 'Quote']
                if any(item not in quotes for item in collect):
                    raise ValueError('only quote details can expire')
                graph = self.validate(graph, dict(op='GC', nodes=list(collect)))
            if revoke:
                self.access = replace(self.local, write=frozenset())
            # Like MindTimeline, this fixture is trusted to publish only its owned data.
            rt._engine._authorize([self.target], write=True)
            local['selections'][self.slot] = {'graph': graph}
            rt._publish(snapshot, {self.target})
        return self.graph(branch)


class DynamicOccurrencesTest(DynamicFixture, unittest.TestCase):
    def test_only_delivered_rows_create_nodes_and_rescans_are_stable(self):
        self.assertEqual(self.graph()['nodes'], [])
        self.speak('main', say('a', SIGNAL), say('b', SIGNAL), close(), say('hidden', '没听清。'))
        graph = self.step()
        self.assertEqual([n['attrs']['occurrence'] for n in graph['nodes']], ['frame:0', 'frame:1'])
        self.assertNotIn('没听清', str(graph))
        self.assertEqual(self.step(), graph)
        with self.assertRaisesRegex(ValueError, 'unavailable cause'):
            self.step('ack', [ref('n3')])

    def test_unenumerated_groups_and_receipts_survive_reopen(self):
        self.speak('main', *(say(f's{i}', SIGNAL) for i in range(5)), close())
        self.step()
        group = [ref('n5'), ref('n2'), ref('n4')]
        self.step('ack', group)
        graph = self.step('gate', group[1:])
        self.assertEqual(len(graph['edges']), 5)
        self.assertEqual([n['attrs']['receipt'] for n in graph['nodes'] if n['type'] == 'Response'],
                         ['reply6', 'reply7'])
        self.reopen()
        self.assertEqual(self.graph(), graph)
        with self.assertRaisesRegex(ValueError, 'already responded'):
            self.step('ack', group[::-1])
        self.speak('main', say(words=SIGNAL))
        self.assertEqual(self.step()['nodes'][-1]['id'], 'n8')

    def test_gc_and_later_delivery_do_not_recycle_retired_identity(self):
        self.speak('main', say('a', SIGNAL), say('b', SIGNAL))
        self.step()
        graph = self.step('ack', [ref('n2')], collect=[ref('n1'), ref('n2')])
        self.assertNotIn(SIGNAL, str(graph))
        self.assertIn(dict(node('n2', 'Quote'), dormant=True), graph['nodes'])
        self.assertEqual(graph['generations']['nodes'], {'n1': 1})
        self.assertEqual(self.step(), graph)
        self.speak('main', say(words=SIGNAL))
        graph = self.step()
        self.assertEqual(graph['nodes'][-1]['id'], 'n4')
        self.assertEqual(graph['edges'][0]['target'], ref('n2'))
        for cause in (ref('n1'), ref('n2'), ref('n4', 2)):
            with self.assertRaisesRegex(ValueError, 'unavailable cause'):
                self.step('ack', [cause])

    def test_no_effect_and_authority_revoked_after_dispatch_do_not_complete(self):
        self.speak('main', say('a', SIGNAL), say('b', SIGNAL))
        self.step()
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'no opening'):
            self.step('gate', [ref('n1'), ref('n2')])
        with self.assertRaises(PermissionError):
            self.step('ack', [ref('n1')], revoke=True)
        self.assertEqual(self.store.load('main'), before)
        self.access = self.local
        self.assertEqual(len(self.step('ack', [ref('n1')])['edges']), 1)

    def test_receipt_cannot_be_collected_as_if_it_were_quote_detail(self):
        self.speak('main', say(words=SIGNAL))
        self.step()
        graph = self.step('ack', [ref('n1')])
        with self.assertRaisesRegex(ValueError, 'only quote details'):
            self.step(collect=[ref('n2')])
        self.assertEqual(self.graph(), graph)
        with self.assertRaisesRegex(ValueError, 'already responded'):
            self.step('ack', [ref('n1')])

    def test_shortened_input_is_detectable_but_same_size_replacement_is_not(self):
        view = self.speak('main', say(words=SIGNAL))
        graph = self.step()
        with self.assertRaisesRegex(ValueError, 'not an append-only stream'):
            self.import_rows(self.graph(), [])
        # Counterexample on detached data only: frame:0 reused after truncation.
        replacement = view['journals'][self.slots['quotes']]
        replacement[0]['result'][self.slots['words']] = '另一句话。'
        self.assertEqual(self.import_rows(self.graph(), replacement), graph)

    def test_rewind_can_reuse_local_names_but_not_a_stale_decision(self):
        self.speak('main', say(words=SIGNAL))
        self.step()
        old = self.store.load('main')
        self.rewind(0, old['revision'])
        self.speak('main', say(words=SIGNAL))
        self.assertEqual(self.step()['nodes'][0]['id'], 'n1')
        with self.assertRaises(Conflict):
            self.step('ack', [ref('n1')], expected=old['revision'])
