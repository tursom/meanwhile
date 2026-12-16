"""AR/SG integration through verified plans, Native World and fixed semantic answers."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from runtime import Access, Conflict, SemanticRequired
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from runtime.tasks import BadProposal, Blocked, Contract, Deliveries
from .test_compilation import approve, compile_fixture, fixture


def reduce_record(proposal, payload, contract_ref):
    if set(proposal) != {'evidence', 'text'} or not isinstance(proposal['text'], str):
        raise ValueError('invalid answer')
    if proposal['evidence'] != [payload['stimuli'][0]['alias']]:
        raise ValueError('wrong stimulus')
    return dict(text=proposal['text'], epistemic_source='inferred')


def answer(envelope, text='accepted'):
    return dict(text=text, evidence=[envelope['payload']['stimuli'][0]['alias']])


class PersistentTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'world.sqlite'
        self.connect()
        self.prepare('redstone')

    def connect(self):
        self.store = ProgramStore(self.path)
        self.addCleanup(self.store.close)

    def prepare(self, name):
        self.ir, report = compile_fixture(*fixture(name))
        self.names = report['instances']
        self.contracts = {k: Contract(ref, reduce_record) for ref, k in report['contracts'].items()}
        refs = frozenset((s['id'], s['gen']) for s in self.ir['meta_topology']['scopes'])
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in self.ir['meta_topology']['routes'])
        self.access = Access(approve(self.ir), refs, refs, pairs)

    def create(self, **opts):
        return PersistentRuntime.create(self.ir, lambda: self.access, self.store,
                                        contracts=self.contracts, **opts)

    def capture(self):
        return [dict(scope='s0', op='assign', fields=dict(f0=88, f1=85, f2=5)),
                dict(scope='s2', op='window', routes=[1], arbitration='a0')]

    def test_no_hidden_preview_or_sync_writes(self):
        rt = self.create()
        start, before = rt.head, self.store.info()
        for _ in range(50):
            self.assertIsNotNone(rt.preview(self.capture())['pending'])
        self.assertEqual(self.store.info(), before)
        self.assertEqual(rt.dispatch(), [])
        with self.assertRaises(SemanticRequired):
            rt.commit(self.capture(), expected_revision=0)
        self.assertEqual(rt.head, start)
        def infer(envelope):
            self.assertFalse(self.store.in_transaction)
            self.assertEqual(rt.head, start)
            return answer(envelope)
        rt.commit(self.capture(), expected_revision=0, host=SimpleNamespace(infer=infer))
        self.assertEqual(rt.revision, 1)
        self.assertTrue(rt.view('s2')['journals'])
        self.assertNotIn('epistemic_source', str(rt.view('s2')))
        self.assertIn('epistemic_source', str(self.store.load('main')['execution']))
        self.assertNotIn('journals', rt.view('s2', head=start))

    def test_conflict_barrier_and_receipt_replay(self):
        rt = self.create()
        self.assertEqual(rt.commit(self.capture(), expected_revision=0, defer=True)['queued'], 1)
        envelope, = rt.dispatch()
        self.assertFalse(rt.dispatch())
        with self.assertRaises(Blocked):
            rt.commit([dict(scope='s2', op='advance', metric='m0', delta=1)], expected_revision=1)
        rt.commit([dict(scope='s1', op='advance', metric='m0', delta=9)], expected_revision=1)
        token = envelope['delivery_token']
        proposal = answer(envelope, 'Redirect(...)')
        with self.assertRaises(PermissionError):
            rt.reply(token, proposal, audience='contextual')
        self.assertTrue(rt.reply(token, proposal)['applied'])
        for _ in range(2):
            self.assertFalse(rt.reply(token, proposal)['applied'])
        with self.assertRaises(BadProposal):
            rt.reply(token, answer(envelope))
        self.assertEqual(rt.revision, 3)
        self.assertEqual(rt.view('s1')['metrics']['m0'], 9)
        self.assertEqual(len(next(iter(rt.view('s2')['journals'].values()))), 1)

    def test_fork_undo_and_reopen(self):
        rt = self.create()
        root = rt.head
        rt.commit(self.capture(), expected_revision=0, defer=True)
        envelope, = rt.dispatch()
        alternate = rt.fork('alternate', expected_revision=1)
        rt.rewind(root, expected_revision=1)
        for branch in (alternate, rt):
            with self.assertRaises(PermissionError):
                branch.reply(envelope['delivery_token'], answer(envelope))
        self.assertFalse(rt.dispatch())
        new, = alternate.dispatch()
        alternate.reply(new['delivery_token'], answer(new))
        expected = alternate.view('s2')
        self.store.close()
        self.connect()
        reopened = PersistentRuntime.open(self.ir, lambda: self.access, self.store, 'alternate')
        self.assertEqual(reopened.view('s2'), expected)

    def test_native_undo_and_export_require_new_delivery(self):
        deliveries = Deliveries()
        rt = self.create(deliveries=deliveries)
        rt.commit(self.capture(), expected_revision=0, defer=True)
        node = rt.head
        env, = rt.dispatch()
        dest = ProgramStore()
        self.addCleanup(dest.close)
        self.store.export('main', dest, head=node)
        self.assertNotEqual(self.store.save_id, dest.save_id)
        copy = PersistentRuntime.open(self.ir, lambda: self.access, dest,
                                      contracts=self.contracts, deliveries=deliveries)
        with self.assertRaises(PermissionError):
            copy.reply(env['delivery_token'], answer(env))
        self.assertTrue(rt.reply(env['delivery_token'], answer(env))['applied'])
        rt.rewind(node, expected_revision=rt.revision)
        with self.assertRaises(PermissionError):
            rt.reply(env['delivery_token'], answer(env))
        for target in (rt, copy):
            fresh, = target.dispatch()
            self.assertNotEqual(env['delivery_token'], fresh['delivery_token'])
            self.assertTrue(target.reply(fresh['delivery_token'], answer(fresh))['applied'])
            self.assertTrue(target.view('s2')['journals'])

    def test_same_head_rewind_revokes_delivery_across_reopen(self):
        deliveries = Deliveries()
        rt = self.create(deliveries=deliveries)
        rt.commit(self.capture(), expected_revision=0, defer=True)
        old, = rt.dispatch()
        rt.rewind(rt.head, expected_revision=1)
        self.store.close()
        self.connect()
        rt = PersistentRuntime.open(self.ir, lambda: self.access, self.store,
                                    contracts=self.contracts, deliveries=deliveries)
        self.assertEqual(self.store.history('main'), [1, 0])
        with self.assertRaises(PermissionError):
            rt.reply(old['delivery_token'], answer(old))
        fresh, = rt.dispatch()
        self.assertTrue(rt.reply(fresh['delivery_token'], answer(fresh))['applied'])

    def test_bad_proposals_retry_once_and_fault(self):
        rt = self.create(max_attempts=2)
        rt.commit(self.capture(), expected_revision=0, defer=True)
        envelope, = rt.dispatch()
        with self.assertRaises(BadProposal):
            rt.reply(envelope['delivery_token'], dict(answer(envelope), epistemic_source='perceived'))
        with self.assertRaises(PermissionError):
            rt.reply(envelope['delivery_token'], answer(envelope))
        new, = rt.dispatch()
        with self.assertRaises(BadProposal):
            rt.reply(new['delivery_token'], answer(envelope))
        self.assertFalse(rt.dispatch())
        record, = self.store.load('main')['execution']['pending']
        self.assertEqual((record['status'], record['failures']), ('fault', 2))
        self.assertNotIn('journals', rt.view('s2'))

    def test_timeout_and_revocation(self):
        now = [1]
        rt = self.create(deliveries=Deliveries(clock=lambda: now[0], ttl=5))
        rt.commit(self.capture(), expected_revision=0, defer=True)
        first, = rt.dispatch()
        now[0] = 7
        latest, = rt.dispatch()
        self.assertNotEqual(first['delivery_token'], latest['delivery_token'])
        self.assertNotEqual(first['payload'], latest['payload'])
        with self.assertRaises(PermissionError):
            rt.reply(first['delivery_token'], answer(first))
        self.access = replace(self.access, routes=frozenset())
        with self.assertRaises(PermissionError):
            rt.reply(latest['delivery_token'], answer(latest))
        self.assertEqual(self.store.load('main')['execution']['pending'][0]['status'], 'review')
        rt.commit([dict(scope='s1', op='advance', metric='m0', delta=1)], expected_revision=rt.revision)

    def test_only_retained_summary_enters_reconstruction(self):
        mick = self.names['mick']
        fields = mick['slots']
        seed = dict(fields={fields['base']: 100, fields['last_strengthened']: 0, fields['stability']: 8},
                    selections={fields['episodes']: dict(details='lost text', summary='retained', edge='fear')})
        rt = self.create(initial={'s2': seed})
        rt.commit([dict(op='advance', scope='s2', metric='m0', delta=248)], expected_revision=0)
        bp = self.ir['scope_blueprints'][mick['blueprint']]
        rule = next(r for r in bp['rules'] if r['trigger']['kind'] == 'explicit')
        rt.commit([dict(scope='s2', op='invoke', rule=rule['id'])], expected_revision=1, defer=True)
        request, = rt.dispatch()
        self.assertNotIn('lost text', str(request))
        self.assertEqual(request['payload']['stimuli'][0]['value'], 'retained')

    def test_replay_twenty_mixed_turns_without_providers(self):
        self.prepare('reports')
        rt = self.create()
        host = SimpleNamespace(infer=answer, piggyback=lambda env: SimpleNamespace(
            narrative_blocks=['published'], proposal=answer(env)))
        entries = []
        for i in range(20):
            commands = [dict(scope='s2', op='assign', fields={'f0': 1, 'f1': i}),
                        dict(scope='s2', op='invoke', rule=f'r{i % 2}')]
            receipt = rt.commit(commands, expected_revision=i, host=host)
            self.assertEqual(receipt['narrative_blocks'], ['published'] if i % 2 else [])
            entries.append((rt.head, rt.view('s2')))
        self.store.close()
        self.connect()
        replay = PersistentRuntime.open(self.ir, lambda: self.access, self.store)
        for head, expected in entries:
            observed = replay.view('s2', head=head)
            expected['revision'] = observed['revision']
            self.assertEqual(observed, expected)
        self.assertEqual(replay.head, entries[-1][0])

    def test_dont_infer_under_outer_write_lock(self):
        rt = self.create()
        with self.assertRaisesRegex(RuntimeError, 'transaction'), self.store.transaction():
            rt.commit(self.capture(), expected_revision=0, host=SimpleNamespace(infer=answer))
        self.assertEqual(rt.revision, 0)
