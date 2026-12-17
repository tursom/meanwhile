"""Real scheduler and ChatProvider; replace only the HTTPS connection."""

from dataclasses import replace
from hashlib import sha256
import json
from unittest.mock import patch

from runtime import host
from runtime.model_gateway import (ArbitratorAdapter, DecomposerAdapter, NarratorAdapter,
                                   StatelessModelGateway, SubjectAdapter, WireDigest)
from .test_cognition_scheduler import ConversationCase, QUESTION, REPLY, reply
from .test_host import CAPS
from .test_subjective_patch import THOUGHT


def decision():
    return dict(kind='decision', **reply())


def recall(**query):
    return dict(kind='recall', query=query)


class GatewayTest(ConversationCase):
    def setUp(self):
        super().setUp()
        self.key = self.ask()
        self.before = self.db.info()
        self.https = self.enterContext(patch('runtime.host.HTTPSConnection'))
        self.conn = self.https.return_value
        self.conn.getresponse.return_value.status = 200
        self.audit = []
        self.caps = CAPS
        self.gateway = StatelessModelGateway(host.ChatProvider('https://fixture.invalid/v1/chat', 'test', 'KEY'),
                                             attest=lambda: self.caps, audit=self.audit.append)

    def dispatch(self):
        (_, envelope, sandbox), = self.scheduler.dispatch(budget=1)
        return envelope, sandbox

    def serve(self, *outputs):
        def encode(value):
            text = value if type(value) is str else json.dumps(value, ensure_ascii=False)
            message = dict(role='assistant', content=text, reasoning='PRIVATE_REASONING')
            return json.dumps(dict(choices=[dict(message=message, finish_reason='stop')],
                                   usage=dict(completion_tokens=34))).encode()
        self.conn.getresponse.return_value.read.side_effect = [encode(v) for v in outputs]

    def inputs(self):
        result = []
        for call in self.conn.request.call_args_list:
            body = json.loads(call.args[2])
            result.append(json.loads(body['messages'][1]['content']))
        return result

    def unchanged(self):
        self.assertEqual(self.scheduler.status()['window']['status'], 'suspended')
        self.assertEqual(self.db.info(), self.before)
        self.assertFalse(self.db.in_transaction)

    def test_actual_wire_rebuilt_from_frozen_input(self):
        envelope, sandbox = self.dispatch()
        envelope['payload']['new_perceptions'][0]['words'] = 'MUTATED'
        self.serve(recall(cue='信的下落'), decision())
        SubjectAdapter(self.gateway).respond(self.scheduler, sandbox)
        first, second = self.inputs()
        self.assertEqual(first['input_slice'], second['input_slice'])
        self.assertEqual(first['input_slice']['new_perceptions'][0]['words'], QUESTION)
        self.assertEqual(second['recall'][0]['result']['rows'][0]['text'], THOUGHT)
        self.assertEqual(self.https.call_count, 2)
        self.assertEqual(len(self.audit), 2)
        for digest, call in zip(self.audit, self.conn.request.call_args_list, strict=True):
            raw = call.args[2]
            self.assertEqual(digest, WireDigest('subject', sha256(raw).hexdigest(), len(raw)))
            for hidden in ('PRIVATE_REASONING', 'MUTATED', 'KEY', 'lease_id', 'scope', 'generation',
                           'branch_root', '@engine', 'anna', 'bob', 'character:', '请继续。',
                           sandbox.registry.token, sandbox.registry.snapshot_root):
                self.assertNotIn(hidden, raw.decode())
            obj = json.loads(raw)
            self.assertEqual([m['role'] for m in obj['messages']], ['system', 'user'])
            self.assertFalse({'session_id', 'user', 'prompt_cache_key', 'tools'} & obj.keys())
            self.assertEqual(obj['tool_choice'], 'none')
            self.assertIs(obj['store'], False)
        self.assertNotIn(THOUGHT, repr(self.audit))
        self.assertEqual(self.scheduler.resume(self.key)['outcomes'][0]['params']['words'], REPLY)

    def test_repair_never_replays_invalid_text_or_spends_another_lease(self):
        _, sandbox = self.dispatch()
        bad = decision()
        bad['action_attempts'][0]['operation'] = 'invalid.operation'
        self.serve('not JSON private trial', bad, decision())
        SubjectAdapter(self.gateway, repairs=2).respond(self.scheduler, sandbox)
        first, middle, final = self.inputs()
        self.assertEqual(first['input_slice'], final['input_slice'])
        self.assertEqual(middle['correction'], final['correction'])
        self.assertNotIn('private trial', str(middle))
        self.assertNotIn('invalid.operation', str(final))

    def test_invalid_sources_self_certification_and_role_rejected(self):
        _, session = self.dispatch()
        forged = decision()
        row = forged['graph_patch']['operations']['create'][0]
        row['grounded_in_perception'] = {'handle': 'x' * 16}
        result = decision()
        result['action_attempts'][0]['success'] = True
        self.serve(forged, result, dict(decision(), role='narrator'), decision())
        with self.assertRaises(host.HostError):
            SubjectAdapter(self.gateway, repairs=2).respond(self.scheduler, session)
        self.assertEqual(len(self.audit), 3)
        self.assertNotIn('x' * 16, str(self.inputs()))
        self.unchanged()
        with self.assertRaises(PermissionError):
            session.query_recall({'cue': '信的下落'})
        _, fresh = self.dispatch()
        self.assertTrue(fresh.registry.issued_handles.isdisjoint(session.registry.issued_handles))

    def test_forged_queries_normalized_then_truncated(self):
        _, session = self.dispatch()
        self.serve(recall(handle='character:anna'), recall(handle='h_9999'), recall(cue='信的下落'), decision())
        with patch.object(session, 'query_recall', wraps=session.query_recall) as lookup:
            SubjectAdapter(self.gateway, recall_calls=2).respond(self.scheduler, session)
            lookup.assert_not_called()
        history = self.inputs()[-1]['recall']
        self.assertEqual(history[0], history[1])
        self.assertEqual(history[0]['result'], dict(complete=True, rows=[]))
        self.assertEqual(history[2], dict(query=None, result=dict(complete=False, rows=[])))

    def test_expired_bare_source_can_be_corrected_without_publishing_it(self):
        old, _ = self.dispatch()
        (_, new, session), = self.scheduler.dispatch(budget=1, retry=True)
        proposals = []
        for envelope in (old, new):
            draft = decision()
            source = envelope['payload']['new_perceptions'][0]['ref']['handle']
            draft['graph_patch']['operations']['create'][0]['grounded_in_perception'] = source
            proposals.append(draft)
        self.serve(*proposals)
        SubjectAdapter(self.gateway).respond(self.scheduler, session)
        self.assertEqual(len(self.audit), 2)
        self.assertNotIn(old['payload']['new_perceptions'][0]['ref']['handle'], str(self.inputs()))
        self.assertEqual(self.scheduler.status()['window']['status'], 'resolved')

    def test_byte_cap_and_repeated_overrun(self):
        _, session = self.dispatch()
        self.serve(*[recall(cue='信的下落')] * 4)
        with self.assertRaises(host.HostError):
            SubjectAdapter(self.gateway, recall_bytes=1).respond(self.scheduler, session)
        self.assertEqual(len(self.audit), 3)
        self.assertEqual(self.inputs()[1]['recall'][0]['result'], dict(rows=[], complete=False))
        self.unchanged()

    def test_think_in_structured_output_never_reaches_public_words(self):
        _, session = self.dispatch()
        self.serve(dict(kind='decision', **reply('<think>private</think>')), decision())
        SubjectAdapter(self.gateway).respond(self.scheduler, session)
        self.assertNotIn('private', str(self.inputs()[-1]))
        self.assertEqual(self.scheduler.resume(self.key)['outcomes'][0]['params']['words'], REPLY)

    def test_infrastructure_failures_never_use_repair(self):
        for cause in ('timeout', 'server', 'storage', 'publication'):
            with self.subTest(cause=cause):
                _, session = self.dispatch()
                self.conn.reset_mock(side_effect=True)
                self.conn.getresponse.return_value.status = 500 if cause == 'server' else 200
                self.serve(recall(cue='信的下落') if cause == 'storage' else decision(), decision())
                if cause == 'timeout':
                    self.conn.request.side_effect = TimeoutError('SECRET')
                if cause == 'storage':
                    session.scoped_reader = lambda *_: 1 / 0
                original = self.db._manage
                with patch.object(self.db, '_manage', side_effect=OSError('SECRET') if cause == 'publication' else original):
                    with self.assertRaises(host.HostError) as error:
                        SubjectAdapter(self.gateway, repairs=2).respond(self.scheduler, session)
                self.assertNotIn('SECRET', str(error.exception))
                self.assertEqual(self.conn.request.call_count, 1)
                self.unchanged()

    def test_revoke_during_inference_prevents_next_hop(self):
        _, session = self.dispatch()
        self.serve('broken', decision())
        self.conn.request.side_effect = lambda *_: self.epochs.update(anna='revoked')
        with self.assertRaises(host.HostError):
            SubjectAdapter(self.gateway).respond(self.scheduler, session)
        self.assertEqual(len(self.audit), 1)
        self.unchanged()

    def test_no_cross_role_context_or_authority(self):
        _, sandbox = self.dispatch()
        self.serve(decision(), dict(facets=[]), dict(text='有人开口。'), dict(attempts=[]))
        SubjectAdapter(self.gateway).respond(self.scheduler, sandbox)
        before = self.db.info()
        ArbitratorAdapter(self.gateway).propose(lighting='dim', noise='quiet', words=REPLY,
                                                effort='steady', tension='TENSION_ONLY')
        NarratorAdapter(self.gateway).propose(events=[dict(channel='sound', observable=REPLY)])
        DecomposerAdapter(self.gateway).propose(intent='test', operations=['test.Try'])
        self.assertEqual([d.role for d in self.audit], ['subject', 'arbitrator', 'narrator', 'decomposer'])
        subject, arb, narrator, decomposer = self.inputs()
        self.assertIn(THOUGHT, str(subject))
        self.assertIn('TENSION_ONLY', str(arb))
        self.assertNotIn('TENSION_ONLY', str([subject, narrator, decomposer]))
        for secret in (THOUGHT, *sandbox.registry.issued_handles):
            self.assertNotIn(secret, str([arb, narrator, decomposer]))
        self.assertEqual(self.db.info(), before)

    def test_last_gate_blocks_nested_fields_before_connect(self):
        with self.assertRaises(host.HostError):
            NarratorAdapter(self.gateway).propose(events=[dict(channel='sound', observable=REPLY, scope='anna')])
        with self.assertRaises(host.HostError):
            ArbitratorAdapter(self.gateway).propose(lighting='dim', noise='quiet', words=REPLY,
                                                    effort='steady', tension={'lease_id': 'private'})
        envelope, _ = self.dispatch()
        envelope['payload']['new_perceptions'][0]['facets'] = {'lease_id': 'private'}
        with self.assertRaises(host.HostError):
            self.gateway._call('subject', dict(input_slice=envelope['payload'], recall=[],
                                               remaining=dict(calls=0, bytes=0, hops=0)))
        self.https.assert_not_called()
        self.assertFalse(self.audit)

    def test_cache_attestation_is_mandatory(self):
        _, session = self.dispatch()
        self.caps = replace(CAPS, no_cross_task_cache=False)
        with self.assertRaises(host.HostError):
            SubjectAdapter(self.gateway).respond(self.scheduler, session)
        self.https.assert_not_called()
        self.unchanged()
