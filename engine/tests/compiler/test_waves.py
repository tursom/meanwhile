"""Causal waves against native programs with local, non-networked providers."""

from dataclasses import replace
import json
from threading import Barrier
from types import SimpleNamespace
import unittest

from runtime.explain import explain_subject, explain_turn
from runtime.telemetry import RuntimeTelemetryStore
from runtime import Access, Conflict
from runtime.host import Contract as HostContract, Host, LocalProvider
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from runtime.tasks import BadProposal, BarrierPending, Contract, conflicts
from .test_compilation import approve, compile_fixture, fixture
from .test_host import CAPS
from .test_persistent import answer, reduce_record


def invoke(i):
    return dict(scope=f's{i}', op='invoke', rule='r0')


class WaveTest(unittest.TestCase):
    def setUp(self):
        story, packages = fixture('storage')
        story['entities'] = [dict(id=f'unit{i}', preset='cognition.machine.with_estimates') for i in range(3)]
        ir, report = compile_fixture(story, packages)
        refs = frozenset((s['id'], s['gen']) for s in ir['meta_topology']['scopes'])
        self.access = Access(approve(ir), refs, refs)
        self.store = ProgramStore()
        self.addCleanup(self.store.close)
        self.telemetry = RuntimeTelemetryStore()
        self.contracts = {k: Contract(ref, reduce_record) for ref, k in report['contracts'].items()}
        initial = {sid: dict(fields={'f3': 4, 'f4': 6}) for sid, _ in refs}
        self.rt = PersistentRuntime.create(ir, lambda: self.access, self.store, initial=initial,
                                           contracts=self.contracts, telemetry=self.telemetry)

    def test_real_parallel_workers_and_private_timings(self):
        meet = Barrier(2, timeout=3)
        def generate(request):
            meet.wait()
            evidence = json.loads(request.input_json)['stimuli'][0]['alias']
            return json.dumps(dict(text='private-result', evidence=[evidence]))
        host = Host(attest=lambda: replace(CAPS, max_timeout_ms=15000),
                    contracts={c.ref: HostContract('isolated', 'Estimate.') for c in self.contracts.values()},
                    provider=LocalProvider(generate))
        result = self.rt.commit([invoke(0), invoke(1)], host=host, expected_revision=0)
        self.assertEqual(result['revision'], 1)
        row = explain_turn(self.telemetry, 1)
        self.assertEqual(row['isolated_calls'], 2)
        self.assertEqual(len(row['barrier_samples']), 2)
        for sample in row['barrier_samples']:
            self.assertGreaterEqual(sample['queue_ms'], 0)
            self.assertGreater(sample['worker_exec_ms'], 0)
        key, = self.rt.view('s0')['journals']
        chain = explain_subject(self.telemetry, 's0', key)
        self.assertEqual(len(chain), 1)
        self.assertNotIn('private-result', repr((row, chain)))
        self.assertNotIn('worker_exec_ms', repr(self.store.load('main')))
        self.assertNotIn('telemetry', result)

    def test_conflict_cuts_wave_and_preserves_append_order(self):
        batches = []
        def infer_batch(envelopes):
            batches.append(len(envelopes))
            return [answer(e, str(len(batches))) for e in envelopes]
        self.rt.commit([invoke(0), invoke(1), invoke(0), invoke(2)], expected_revision=0,
                       host=SimpleNamespace(infer_batch=infer_batch))
        self.assertEqual(batches, [2, 2])
        journal, = self.rt.view('s0')['journals'].values()
        self.assertEqual([e['result']['text'] for e in journal], ['1', '2'])
        record = dict(scope='s0', reads=['a'], writes=['b'])
        self.assertFalse(conflicts(record, 's0', reads=['a']))
        self.assertTrue(conflicts(record, 's0', reads=['b']))
        self.assertTrue(conflicts(record, 's0', writes=['a']))
        self.assertTrue(conflicts(record, 's0', writes=['b']))

    def test_resume_exactly_the_touched_barriers_once(self):
        self.rt.commit([invoke(0), invoke(1), invoke(2)], expected_revision=0, defer=True)
        counts = []
        def batch(envelopes):
            self.assertFalse(self.store.in_transaction)
            counts.append(len(envelopes))
            return [answer(e) for e in envelopes]
        self.rt.commit([invoke(0), invoke(1)], expected_revision=1, host=SimpleNamespace(infer_batch=batch))
        self.assertEqual(counts, [2, 2])
        self.assertEqual(self.rt.revision, 2)
        pending, = self.store.load('main')['execution']['pending']
        self.assertEqual(pending['scope'], 's2')
        for sid in ('s0', 's1'):
            journal, = self.rt.view(sid)['journals'].values()
            self.assertEqual(len(journal), 2)

    def test_revoked_pending_window_enters_review_in_one_step(self):
        self.rt.commit([invoke(0), invoke(1), invoke(2)], expected_revision=0, defer=True)
        self.access = replace(self.access, write=frozenset())
        self.assertEqual(self.rt.dispatch(), [])
        snapshot = self.store.load('main')
        self.assertEqual(snapshot['revision'], 2)
        self.assertEqual([r['status'] for r in snapshot['execution']['pending']], ['review'] * 3)

    def test_no_double_delivery_and_no_preview_inference(self):
        self.rt.commit([invoke(0)], expected_revision=0, defer=True)
        env, = self.rt.dispatch()
        with self.assertRaises(BarrierPending):
            self.rt.preview([invoke(0)])
        with self.assertRaises(BarrierPending):
            self.rt.commit([invoke(0)], expected_revision=1, host=SimpleNamespace(infer=self.fail))
        self.assertTrue(self.rt.reply(env['delivery_token'], answer(env))['applied'])

    def test_rejection_does_not_publish_partial_wave(self):
        head = self.rt.head
        host = SimpleNamespace(infer_batch=lambda envs: [answer(envs[0]), {}])
        with self.assertRaises(BadProposal):
            self.rt.commit([invoke(0), invoke(1)], expected_revision=0, host=host)
        self.assertEqual(self.rt.head, head)
        self.assertEqual(self.store.load('main')['execution']['resolved'], {})
        self.rt.commit([invoke(0), invoke(1)], expected_revision=0, host=SimpleNamespace(infer=answer))
        self.assertEqual(self.rt.revision, 1)

    def test_revalidate_at_publish_and_drop_stale_draft(self):
        publish = self.rt.prepare([invoke(0), invoke(1)], expected_revision=0, host=SimpleNamespace(infer=answer))
        self.rt.commit([invoke(2)], expected_revision=0, defer=True)
        with self.assertRaises(Conflict):
            publish(self.store, self.rt.branch, 0)
        self.assertNotIn('journals', self.rt.view('s0'))
        self.assertEqual(len(self.telemetry.snapshot()), 1)

    def test_rollback_and_rewind_leave_no_live_trace(self):
        root = self.rt.head
        host = SimpleNamespace(infer=answer)
        publish = self.rt.prepare([invoke(0)], expected_revision=0, host=host)
        with self.assertRaisesRegex(RuntimeError, 'abort'), self.store.transaction():
            publish(self.store, 'main', 0)
            self.assertEqual(self.rt.revision, 1)
            raise RuntimeError('abort')
        self.assertEqual(self.rt.head, root)
        self.assertFalse(self.telemetry.snapshot())
        self.rt.commit([invoke(0)], expected_revision=0, host=host)
        slot, = self.rt.view('s0')['journals']
        self.assertTrue(explain_subject(self.telemetry, 's0', slot))
        self.rt.rewind(root, expected_revision=1)
        self.assertFalse(explain_subject(self.telemetry, 's0', slot))

    def test_observation_does_not_change_published_bytes(self):
        commands = [invoke(0), invoke(1)]
        root = self.rt.head
        host = SimpleNamespace(infer=answer)
        observed = self.rt.commit(commands, expected_revision=0, host=host)
        baseline = self.store.load('main')
        rev = self.rt.rewind(root, expected_revision=1)
        plain = PersistentRuntime.open(self.rt._engine._ir, lambda: self.access, self.store,
                                       contracts=self.contracts)
        receipt = plain.commit(commands, expected_revision=rev, host=host)
        self.assertNotEqual(observed['head'], receipt['head'])  # distinct native nodes after undo
        self.assertEqual(observed, dict(receipt, revision=observed['revision'], head=observed['head']))
        current = self.store.load('main')
        for key in ('state', 'execution', 'scope_map_root', 'execution_root', 'meta_root'):
            self.assertEqual(current[key], baseline[key])
