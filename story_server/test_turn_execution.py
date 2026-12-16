"""Branch-bound Studio integration with disposable slots and offline ar/1.0 providers."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from threading import Event
from unittest.mock import patch

from .test_http import IsolatedHTTP, MAIN, TURN
from . import turn_execution as execution
from .turn_binding import TurnBinding
import story
import timeline
from runtime import Access
from runtime.host import Admission, Contract as Prompt, Host, LocalProvider, Narrator
from runtime.store import TimelineStore
from runtime.tasks import Contract
from tests.compiler.test_compilation import approve, bindings, compile_fixture, fixture
from tests.compiler.test_host import CAPS
from tests.compiler.test_persistent import answer, reduce_record


class BoundHTTP(IsolatedHTTP):
    features = frozenset({'execution'})

    def setUp(self):
        super().setUp()
        self.calls = []
        self.ready, self.resume = Event(), Event()
        self.resume.set()
        self.path = story.slot('测试档')
        self.intent = dict(input='询问\n等回复。', minutes=1)
        self.grant_model('execution')
        self.setup_binding()

    def setup_binding(self, *, contextual=False):
        source, packages = fixture('reports')
        ir, report = compile_fixture(source, packages)
        refs = frozenset((s['id'], s['gen']) for s in ir['meta_topology']['scopes'])
        self.access = Access(approve(ir), refs, refs)
        policies = {ref: Contract(ref, reduce_record) for ref in report['contracts']}
        self.prompts = {ref: Prompt('isolated' if slot == 'c0' else 'contextual', 'Observe.')
                        for ref, slot in report['contracts'].items()}

        def generate(request):
            self.calls.append(request.input_json)
            self.ready.set()
            if not self.resume.wait(4):
                raise TimeoutError
            data = json.loads(request.input_json)
            if 'payload' in data:
                return json.dumps(dict(narrative_blocks=['收到答复。'], semantic_envelope=answer(data)))
            return json.dumps(answer(dict(payload=data), 'private'))

        def plan(actor, intent, outcomes):
            if intent['input'] == '静候':
                return [dict(scope='s2', op='assign', fields={'f0': 1, 'f1': 40})]
            return [dict(scope='s2', op='assign', fields={'f0': 1, 'f1': 40}),
                    dict(scope='s2', op='invoke', rule='r1' if contextual else 'r0')]

        self.binding = TurnBinding.assemble(source, packages, bindings=bindings(source), host=self.host(generate),
                                           authority=lambda: self.access, policies=policies, plan=plan,
                                           ref='example@1', validate=lambda i, f, n: n == self.render(i, f),
                                           project=lambda read: {'answered': bool(read('s2').get('interpretations'))},
                                           render=None if contextual else self.render)
        import resource_library
        with resource_library.scoped_manifests(), story.database(self.path, 'rwc') as db, db:
            timeline.schema(db)
            self.identity = self.binding.start(db, story.initial(seed=1))
        execution.install(self.identity, self.binding, model_id='test')
        self.addCleanup(execution.install, self.identity, None)
        self.base = self.call(MAIN + '/studio', token='admin')
        self.body = dict(version=self.base['version'], intent=self.intent, request_id='formal-1')
        self.preview = dict(version=self.base['version'], execution=True, draft=self.intent)
        self.confirmed_body = self.confirmed_execution(MAIN, self.body)

    def host(self, generate):
        provider = LocalProvider(generate)
        narrator = Narrator(lambda *_: Admission({}, authorized=True, accepts_priors=True),
                            list, provider, lambda: True)
        return Host(attest=lambda: replace(CAPS, max_timeout_ms=15000), provider=provider, narrator=narrator,
                    contracts=self.prompts)

    @staticmethod
    def render(intent, facts):
        return '收到答复。' if facts['answered'] else '房间里很安静。'

    def run_turn(self, status=200, **kwargs):
        body = self.body if kwargs.get('replayed') else {**self.confirmed_body, **self.body}
        return self.call(MAIN + '/turn-executions', body, 'admin', status, **kwargs)

    def snapshot(self):
        with story.database(self.path) as db:
            return TimelineStore(db).load('main')


class TurnExecutionTests(BoundHTTP):
    def test_preview_no_dispatch_commit_and_replay(self):
        spec = self.base['catalog']['operations']['assistant']
        self.assertTrue(spec['execution'] and spec['enabled'])
        original = self.snapshot()
        self.call(MAIN + '/turn-executions', self.body, expected=403)
        self.call(MAIN + '/turn-executions', self.body, 'admin', 403)
        with self.subTest(route='ordinary turn on a bound save'):
            self.call(MAIN + '/turns', dict(version=self.body['version'], request_id='bypass', turn=TURN), expected=400)
        self.call(MAIN + '/assist', dict(self.preview, execution=False), 'admin', 409)
        for _ in range(2):
            result = self.call(MAIN + '/assist', self.preview, 'admin')
            self.assertEqual(result.pop('quote')['model_id'], 'test')
            self.assertEqual(result, dict(version=self.body['version'], status='requires_execution', intent=self.intent))
        self.assertEqual(self.snapshot(), original)
        with story.database(self.path) as db:
            self.assertIsNone(db.receipt('bypass'))
            self.assertIsNone(db.receipt(self.body['request_id']))
        self.assertFalse(self.calls)
        result = self.run_turn(replayed=False)
        self.assertIn('收到答复。', result['rendered'])
        self.assertNotIn('private', str(result))
        self.assertEqual(result['version'], self.call(MAIN + '/context')['version'])
        self.assertEqual(result, self.run_turn(replayed=True))
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn('询问', self.calls[0])
        self.assertEqual(self.snapshot()['revision'], 1)
        self.assertEqual(len(self.snapshot()['execution']['resolved']), 1)
        self.body['intent'] = dict(input='不同')
        self.run_turn(409)

    def test_revocation_while_waiting_does_not_block_reads(self):
        original = self.snapshot()
        self.resume.clear()
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.run_turn, 400)
            try:
                self.assertTrue(self.ready.wait(2))
                self.assertEqual(self.call(MAIN + '/context')['version'], self.body['version'])
                self.access = replace(self.access, write=frozenset())
            finally:
                self.resume.set()
            self.assertNotIn('private', str(future.result()))
        self.assertEqual(self.snapshot(), original)

    def test_same_request_joins_inflight_or_replays(self):
        self.resume.clear()
        with ThreadPoolExecutor() as pool:
            first = pool.submit(self.run_turn, replayed=False)
            try:
                self.assertTrue(self.ready.wait(2))
                second = pool.submit(self.run_turn, replayed=True)
                self.call(MAIN + '/turn-executions', dict(self.body, intent=dict(input='另一个行动')), 'admin', 409)
            finally:
                self.resume.set()
            self.assertEqual(first.result(), second.result())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.snapshot()['revision'], 1)

    def test_concurrent_branch_change_rejects_stale_result(self):
        # A contextual writer needs its own narrator while the first one is blocked.
        binding = self.binding
        contextual = binding.render is None
        if contextual:
            def respond(request):
                return json.dumps(dict(narrative_blocks=['收到答复。'],
                                       semantic_envelope=answer(json.loads(request.input_json), 'concurrent')))

            binding = replace(binding, host=self.host(respond))
        intent = dict(input='另一回合' if contextual else '静候', minutes=1)
        self.resume.clear()
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.run_turn, 409)
            try:
                self.assertTrue(self.ready.wait(2))
                with story.database(self.path, 'rw') as db, db:
                    db.binding = binding
                    winner = db.play(intent, branch='main', expected=dict(head=0, revision=0), request_id='winner')
                    self.assertTrue(winner['published'])
                committed = self.snapshot()
            finally:
                self.resume.set()
            future.result()
        self.assertEqual(self.snapshot(), committed)
        self.assertEqual(committed['revision'], 1)
        resolved = committed['execution']['resolved']
        if contextual:
            only, = resolved.values()
            self.assertEqual(only['result']['text'], 'concurrent')
        else:
            self.assertFalse(resolved)
        with story.database(self.path) as db:
            self.assertEqual(db.read(1, 'turn', 'input'), intent['input'])
            self.assertIsNone(db.receipt(self.body['request_id']))

    def test_receipt_write_failure_rolls_back_both_roots(self):
        original = self.snapshot()
        before = self.path.read_bytes()
        store = story.NativeDB.store_receipt
        staged = []

        def fail(db, request_id, digest, result):
            store(db, request_id, digest, result)
            staged.append((db.receipt(request_id), TimelineStore(db).load('main')))
            raise ValueError('private')

        with patch.object(story.NativeDB, 'store_receipt', fail):
            self.assertNotIn('private', str(self.run_turn(400)))
        (receipt, program), = staged
        self.assertEqual((receipt['node'], program['head'], program['revision']), (1, 1, 1))
        self.assertEqual(len(program['execution']['resolved']), 1)
        self.assertEqual(self.snapshot(), original)
        self.assert_unchanged_root(before)
        self.assertFalse(self.call(MAIN + '/studio/receipts/formal-1', token='admin')['found'])

    def test_missing_binding_no_fallback_and_no_model_commands(self):
        with patch('story_server.assistant.Model', side_effect=AssertionError):
            execution.install(self.identity, None)
            self.call(MAIN + '/assist', self.preview, 'admin', 503)
            self.run_turn(503)
            self.assertFalse(self.call(MAIN + '/studio', token='admin')['catalog']['operations']['assistant']['enabled'])
        self.body['intent'] = dict(self.intent, commands=[])
        self.run_turn(400)
        self.assertFalse(self.calls)


class ContextualExecution(TurnExecutionTests):
    def setup_binding(self):
        super().setup_binding(contextual=True)


class DeterministicExecution(BoundHTTP):
    def test_no_semantic_inference(self):
        self.body['intent'] = dict(input='静候', minutes=1)
        self.confirmed_body = self.confirmed_execution(MAIN, self.body)
        self.assertIn('房间里很安静。', self.run_turn()['rendered'])
        self.assertFalse(self.calls)
