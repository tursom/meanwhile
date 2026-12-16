"""Offline scope host tests: PYTHONPATH=engine engine/.venv/bin/python -B native/tests/test_scopes.py"""

from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import RLock
import unittest
from unittest.mock import Mock

sys.path.append(str(Path(__file__).resolve().parents[2]))

import native_scopes as scopes
from runtime import Access, Conflict
from runtime.host import Admission, Contract as Prompt, Host, HostError, LocalProvider, Narrator
from runtime.tasks import Contract
from story_server.turn_binding import TurnBinding
from tests.compiler.test_compilation import approve, bindings, compile_fixture, fixture
from tests.compiler.test_host import CAPS
from tests.compiler.test_persistent import answer, reduce_record
from worldgraph import WorldGraph


INTENT = dict(input='Wait here', minutes=1)


class Authority:
    def __init__(self, ir):
        meta = ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        routes = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.access = Access(approve(ir), refs, refs, routes)
        self.lock = RLock()
        self.guarded = False

    def __call__(self):
        return self.access

    @contextmanager
    def guard(self, commands):
        with self.lock:
            self.guarded = True
            try:
                yield
            finally:
                self.guarded = False


class ScopeTests(unittest.TestCase):
    def setUp(self):
        source, packages = fixture('reports')
        ir, report = compile_fixture(source, packages)
        self.auth = Authority(ir)
        self.caps = replace(CAPS, max_timeout_ms=15000)
        self.allowed = True
        self.calls = []
        self.reply_hook = lambda: None
        self.public = 'A reply.'
        self.bad = False
        provider = LocalProvider(self.generate)
        narrator = Narrator(lambda *_: Admission({}, authorized=True, accepts_priors=True),
                            list, provider, lambda: True)
        prompts = {name: Prompt('isolated' if slot == 'c0' else 'contextual', 'Observe.')
                   for name, slot in report['contracts'].items()}
        host = Host(attest=lambda: self.caps, provider=provider, narrator=narrator, contracts=prompts)
        turn = TurnBinding.assemble(source, packages, bindings=bindings(source), authority=self.auth,
            host=host, policies={name: Contract(name, reduce_record) for name in prompts}, ref='test/1',
            plan=self.plan, project=self.project, render=self.render,
            validate=lambda intent, facts, text: text == self.render(intent, facts))
        self.binding = scopes.Binding('native-test', turn, lambda sid: self.allowed, RLock())
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'test.mw'

    def generate(self, request):
        self.assertFalse(self.auth.guarded)
        self.calls.append(request.input_json)
        self.reply_hook()
        data = json.loads(request.input_json)
        if self.bad:
            return json.dumps({'commands': []})
        if 'payload' in data:
            return json.dumps(dict(narrative_blocks=[self.public], semantic_envelope=answer(data, 'private-L1')))
        return json.dumps(answer(dict(payload=data), 'private-L2'))

    @staticmethod
    def plan(actor, intent, evidence):
        commands = [dict(scope='s2', op='assign', fields={'f0': 1, 'f1': 40})]
        if intent['input'] != 'quiet':
            rule = 'r1' if intent['input'] == 'ask' else 'r0'
            commands.append(dict(scope='s2', op='invoke', rule=rule))
        return commands

    @staticmethod
    def project(read):
        read('s0')  # projection-only read must be rechecked, including on replay
        return {'answered': bool(read('s2').get('interpretations'))}

    @staticmethod
    def render(intent, facts):
        return 'A reply.' if facts['answered'] else 'Quiet.'

    def setup_frame(self, binding):
        self.before = dict(story_id='test', controlled_id='player', graph={})
        self.private = {'unrelated': 42}
        scopes.initialize(binding, self.before, self.private, 'save')
        self.original = deepcopy(self.private)
        def settle(draft, recorder=None):
            facts = dict(self.before, step=1, turn=dict(draft, outcomes=[]))
            return WorldGraph._from_validated(facts), {'old': None}, {'status': 'committed'}

        self.settle = Mock(side_effect=settle)

    def run_frame(self, binding, intent=INTENT, **options):
        args = dict(branch='main', expected=dict(head=0, revision=0), save_id='save', preview=False,
                    settle=self.settle)
        return scopes.run(binding, self.before, self.private, intent, **{**args, **options})

    def test_one_settlement_guard_and_projection_revocation(self):
        self.setup_frame(self.binding)
        graph, edits, report, guard = self.run_frame(self.binding)
        self.settle.assert_called_once()
        self.assertEqual(graph._facts['turn']['narration'], 'A reply.')
        self.assertEqual(report['status'], 'committed')
        self.assertIsNone(edits['old'])
        self.assertNotIn('unrelated', edits)
        self.assertIn('private-L2', str(edits[scopes.EXEC]))
        self.assertEqual(self.private, self.original)
        access = self.auth.access
        self.auth.access = replace(access, read=frozenset(r for r in access.read if r[0] != 's0'))
        with self.assertRaises(PermissionError), guard():
            self.fail('revocation ignored')
        self.auth.access = access
        with self.assertRaises(Conflict), guard():
            self.fail('reused publication')
        with self.run_frame(self.binding)[-1]():
            self.assertTrue(self.auth.guarded)
        self.assertFalse(self.auth.guarded)

    def test_preview_and_replay_with_live_grants(self):
        self.setup_frame(self.binding)
        _, edits, _, guard = self.run_frame(self.binding, preview=True)
        with guard():
            self.assertFalse(self.calls)
            self.assertNotIn(scopes.EXEC, edits)
        _, edits, _, guard = self.run_frame(self.binding)
        with guard():
            result = {**self.private, **edits}
        with scopes.replay_guard(self.binding, result, save_id='save'):
            self.assertTrue(self.auth.guarded)
        for bad in (None, replace(self.binding, app='unauthorized')):
            with self.assertRaises(PermissionError), scopes.replay_guard(bad, result, save_id='save'):
                self.fail('unauthorized replay')
        self.auth.access = replace(self.auth.access, write=frozenset())
        with self.assertRaises(PermissionError), scopes.replay_guard(self.binding, result, save_id='save'):
            self.fail('revoked replay')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.settle.call_count, 2)

    def test_foreign_app_policy_save_and_generation(self):
        self.setup_frame(self.binding)
        for bad in [None, replace(self.binding, app='another'),
                    replace(self.binding, turn=replace(self.binding.turn, ref='test/2'))]:
            with self.assertRaises(PermissionError):
                self.run_frame(bad)
        with self.assertRaises(PermissionError):
            self.run_frame(self.binding, save_id='copy')
        self.private[scopes.CONTENT + 's2'][0] += 1
        with self.assertRaises(PermissionError):
            self.run_frame(self.binding)
        self.settle.assert_not_called()
        self.assertFalse(self.calls)

    def test_no_command_or_answer_channel(self):
        self.setup_frame(self.binding)
        for field in ('commands', 'narration', 'simulation', 'changes', 'proposal', 'binding', 'scope'):
            with self.assertRaises(ValueError):
                self.run_frame(self.binding, dict(INTENT, **{field: []}))
        self.settle.assert_not_called()
        self.bad = True
        with self.assertRaises(ValueError):
            self.run_frame(self.binding)
        self.assertEqual(self.private, self.original)

    def test_revocation_during_inference_and_at_publication(self):
        self.setup_frame(self.binding)
        access = self.auth.access
        self.reply_hook = lambda: setattr(self.auth, 'access', replace(access, write=frozenset()))
        with self.assertRaises(PermissionError):
            self.run_frame(self.binding)
        self.reply_hook = lambda: None
        self.auth.access = access
        guard = self.run_frame(self.binding)[-1]
        self.allowed = False
        with self.assertRaises(PermissionError), guard():
            self.fail('application revoked')
        self.allowed = True
        guard = self.run_frame(self.binding)[-1]
        self.caps = replace(self.caps, trusted=False)
        with self.assertRaises(HostError), guard():
            self.fail('deployment revoked')
        self.assertEqual(self.private, self.original)

    def test_deterministic_turn_and_sample(self):
        plan = Mock(side_effect=self.plan)
        turn = replace(self.binding.turn, sample=lambda *_: None, plan=plan)
        self.setup_frame(turn)
        graph, edits, _, guard = self.run_frame(turn, dict(input='quiet'))
        with guard():
            self.assertEqual(graph._facts['turn']['narration'], 'Quiet.')
            self.assertEqual(edits[scopes.EXEC]['resolved'], {})
        self.assertEqual(plan.call_args.args[2], [])
        self.assertIsNotNone(self.settle.call_args.kwargs['recorder'])
        self.assertFalse(self.calls)

    def test_contextual_text_rejected_before_publication(self):
        turn = replace(self.binding.turn, render=None)
        self.setup_frame(turn)
        self.public = 'unapproved'
        with self.assertRaisesRegex(ValueError, 'unapproved narration'):
            self.run_frame(turn, dict(input='ask'))
        self.assertEqual(self.private, self.original)

    def test_native_revocation_leaves_no_node_or_receipt(self):
        from native_story import Story

        def revoke(*args):
            self.allowed = False
            return True

        binding = replace(self.binding, turn=replace(self.binding.turn, validate=revoke))
        with closing(Story(self.path, create=True, binding=binding)) as story:
            info = story.start(seed=1)
            records = story._call('read', node=0, section='private')
            with self.assertRaises(PermissionError):
                story.play(INTENT, branch='main', expected=info['branches']['main'], request_id='revoked')
            self.assertEqual(story.info(), info)
            self.assertEqual(story._call('read', node=0, section='private'), records)
            self.assertIsNone(story._call('find_receipt', request_id='revoked'))
            self.assertEqual(len(self.calls), 1)

    def test_native_preview_commit_reopen_replay_and_fork(self):
        from native_story import Story

        for contextual in (False, True):
            binding = self.binding
            if contextual:
                binding = replace(binding, turn=replace(binding.turn, render=None))
            self.calls.clear()
            path = self.path.with_name(f'{contextual}.mw')
            intent = dict(input='ask') if contextual else INTENT
            with closing(Story(path, create=True, binding=binding)) as story:
                info = story.start(seed=1)
                args = dict(branch='main', expected=info['branches']['main'], request_id='first')
                story.play(intent, preview=True, **args)
                self.assertFalse(self.calls)
                self.assertEqual(story.info(), info)
                result = story.play(intent, **args)['result']
                self.assertIn('A reply.', result['rendered'])
                self.assertNotIn('private-L', str(result))
                self.assertNotIn('private-L', str(story.read(1)))
                private = story._call('read', node=1, section='private')
                self.assertEqual(len(private[scopes.EXEC]['resolved']), 1)
                self.assertEqual(private[scopes.EXEC]['narrative'], {})
                self.assertNotIn('delivery_token', str(private))
            with closing(Story(path, binding=binding)) as story:
                self.assertEqual(story.play(intent, **args), dict(replayed=True, result=result))
                access = self.auth.access
                self.auth.access = replace(access, write=frozenset())
                with self.assertRaises(PermissionError):
                    story.play(intent, **args)
                self.auth.access = access
                side = story.fork('side', 1)['branches']['side']
                story.undo('main', story.info()['branches']['main'])
                self.assertEqual(story.play(intent, **args)['result'], result)
                self.assertEqual(len(self.calls), 1)
                story.play(intent, branch='side', expected=side, request_id='fork')
                self.assertEqual(len(story._call('read', node=2, section='private')[scopes.EXEC]['resolved']), 2)
            with closing(Story(path)) as story:
                with self.assertRaises(PermissionError):
                    story.play(intent, **args)
                with self.assertRaises(PermissionError):
                    story.play(dict(INTENT, narration='bypass'), branch='main',
                               expected=story.info()['branches']['main'], request_id='bypass')
            self.assertEqual(len(self.calls), 2)


if __name__ == '__main__':
    unittest.main()
