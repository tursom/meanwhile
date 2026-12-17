"""Script only the HTTPS response, not the subject prompt or the two replay paths."""

from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from compiler import canonical
from runtime import host
from . import model_continuity as lab
from .test_host import CAPS


def decision(ops=None, attempts=None):
    return dict(kind='decision', graph_patch=dict(operations=ops or {}), action_attempts=attempts or [])


class ContinuityTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'private'
        self.providers = {k: (host.ChatProvider('https://mock.invalid/chat', 'fixture-' + k),
                              lambda: replace(CAPS, max_timeout_ms=15000, max_payload_bytes=16384))
                          for k in ('A', 'B')}
        self.conn = self.enterContext(patch('runtime.host.HTTPSConnection')).return_value
        self.conn.getresponse.return_value.status = 200

    def serve(self, behavior, cached=0):
        def answer(_):
            raw = self.conn.request.call_args.args[2]
            body = json.loads(raw)
            result = behavior(body['model'], json.loads(body['messages'][1]['content']))
            content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            message = dict(role='assistant', content=content, reasoning='HIDDEN_PRIVATE_REASONING')
            return json.dumps(dict(choices=[dict(message=message, finish_reason='stop')],
                                   usage=dict(completion_tokens=100, prompt_tokens_details=dict(cached_tokens=cached)))).encode()
        self.conn.getresponse.return_value.read.side_effect = answer

    def test_continuity_without_reusing_model_history(self):
        def model(name, data):
            seen = data['input_slice']['new_perceptions'][-1]
            if name == 'fixture-A':
                if not data['recall']:
                    return dict(kind='recall', query=seen['about'])
                return decision(dict(create=[dict(kind='subjective.Thought', ref='$x', content='需要核实。',
                                                  cues=['核实'], grounded_in_perception=seen['ref'])]))
            if not data['recall']:
                return dict(kind='recall', query={'cue': '核实'})
            ref = data['recall'][0]['result']['rows'][0]['ref']
            return decision(dict(revise=[dict(target=ref, content='先问清楚。')]),
                            [dict(operation='speech.Say', arguments=dict(words='再说说。'))])
        self.serve(model)
        report = lab.experiment(self.path, self.providers)
        self.assertEqual(report['inherited_nodes'], 1)
        self.assertTrue(report['observations']['A']['retrieved_prior'])
        self.assertEqual(report['observations']['B']['revised'], 1)
        self.assertEqual(self.conn.request.call_count, 4)
        raw = (self.path / 'protocol.json').read_bytes()
        self.assertNotIn(b'HIDDEN_PRIVATE_REASONING', raw)
        tape = canonical.loads(raw)
        for arm in ('A', 'B'):
            for entry in tape[arm]['tape']:
                prompt = json.loads(entry['body'])['messages'][0]['content']
                for marker in ('怀疑', '鲍勃', '撒谎', 'before deciding', 'suspect', '信封'):
                    self.assertNotIn(marker, prompt)
        tape['A']['tape'][0]['digest'] = '0' * 64
        (self.path / 'protocol.json').write_bytes(canonical.canonical_bytes(tape))
        with self.assertRaises(host.HostError):
            lab.replay(self.path)

    def test_zero_recall_and_no_write_are_not_evidence_of_continuity(self):
        self.serve(lambda *_: decision())
        report = lab.experiment(self.path, self.providers)
        self.assertEqual(report['continuity'], 'not_observed')
        self.assertEqual(report['observations']['B']['recall_requests'], 0)

    def test_bad_json_then_invalid_handle_type_then_correction(self):
        def model(name, data):
            if name == 'fixture-B':
                return decision()
            if 'correction' not in data:
                return 'not-json SECRET_TRIAL'
            if self.conn.request.call_count == 2:
                ref = data['input_slice']['new_perceptions'][0]['ref']
                return decision(dict(revise=[dict(target=ref, content='wrong type')]))
            return decision()
        self.serve(model)
        report = lab.experiment(self.path, self.providers)
        self.assertEqual(report['observations']['A']['corrections'], 2)
        self.assertEqual(report['observations']['A']['repairs'], dict(malformed=1, schema_or_reference=1))
        for rejected in (b'SECRET_TRIAL', b'wrong type'):
            self.assertNotIn(rejected, (self.path / 'protocol.json').read_bytes())

    def test_failure_audit_excludes_invalid_drafts(self):
        self.serve(lambda *_: 'rejected secret')
        with self.assertRaises(host.HostError):
            lab.experiment(self.path, self.providers)
        raw = (self.path / 'suspended.json').read_bytes()
        self.assertNotIn(b'rejected secret', raw)
        self.assertEqual(len(json.loads(raw)['A']), 3)
        self.assertFalse((self.path / 'protocol.json').exists())

    def test_missing_grant_is_not_a_live_deployment(self):
        with patch.dict('os.environ', {}, clear=True), self.assertRaises(ValueError):
            lab.deployment('A')
        self.conn.request.assert_not_called()

    def test_shared_cli_requires_opt_in_and_marks_cache_hit(self):
        env = dict(MEANWHILE_R4_SMOKE_BASE_URL='https://mock.invalid/v1/',
                   MEANWHILE_R4_SMOKE_API_KEY='private-key', MEANWHILE_R4_SMOKE_MODEL='shared')
        self.serve(lambda *_: decision(), cached=1280)
        with patch.dict('os.environ', env, clear=True), patch('sys.stdout', new_callable=StringIO) as out:
            with self.assertRaises(ValueError):
                lab.endpoints(False)
            lab.main(['online', str(self.path), '--allow-shared-endpoint', '--dump-transcript'])
        self.assertEqual(self.conn.request.call_args.args[1], '/v1/chat/completions')
        self.assertEqual(self.conn.request.call_count, 2)
        transcript = out.getvalue()
        for text in ('09:59', '10:00', 'isolation_unverified', '1280', '模型公开输出', '已接受的变更'):
            self.assertIn(text, transcript)
        for secret in ('private-key', 'HIDDEN_PRIVATE_REASONING', 'delivery_token'):
            self.assertNotIn(secret, transcript)
        tape = canonical.loads((self.path / 'protocol.json').read_bytes())
        self.assertEqual(tape['isolation'], 'isolation_unverified')
        for arm in ('A', 'B'):
            self.assertTrue(tape[arm]['tape'][0]['isolation_unverified'])
            self.assertEqual(tape[arm]['tape'][0]['transport']['cached_tokens'], 1280)

    def test_strict_lab_rejects_cached_completion(self):
        self.serve(lambda *_: decision(), cached=1280)
        with self.assertRaises(host.HostError):
            lab.experiment(self.path, self.providers)
        self.assertEqual(self.conn.request.call_count, 1)

    def test_partial_smoke_configuration_rejected(self):
        with patch.dict('os.environ', {'MEANWHILE_R4_SMOKE_MODEL': 'fixture'}, clear=True):
            with self.assertRaisesRegex(ValueError, 'incomplete smoke'):
                lab.endpoints(True)

    def test_issued_handle_cannot_persist_inside_cue(self):
        def model(name, data):
            if name == 'fixture-B' or 'correction' in data:
                return decision()
            token = data['input_slice']['new_perceptions'][0]['ref']['handle']
            return decision(dict(create=[dict(kind='subjective.Thought', ref='$x', content='x',
                                              cues=['recall:' + token])]))
        self.serve(model)
        report = lab.experiment(self.path, self.providers)
        self.assertEqual(report['observations']['A']['corrections'], 1)
        self.assertEqual(report['inherited_nodes'], 0)

    def test_budget_truncation_can_converge(self):
        def model(name, data):
            if name == 'fixture-A' and len(data['recall']) < 5:
                return dict(kind='recall', query=dict(cue='信封'))
            return decision()
        self.serve(model)
        report = lab.experiment(self.path, self.providers)
        self.assertEqual(report['observations']['A']['hops'], 6)
        body = json.loads(self.conn.request.call_args_list[5].args[2])
        final = json.loads(body['messages'][1]['content'])
        self.assertEqual(final['recall'][-1]['result'], dict(complete=False, rows=[]))
