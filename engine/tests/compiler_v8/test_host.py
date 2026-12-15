"""Offline ar/1.0 host tests. The deployment attestations below are fixtures only."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import replace
import json
from threading import Barrier, Event, Lock, get_ident
import unittest
from unittest.mock import Mock, patch

from compiler_v8 import VerifierError, errors
from runtime_v8.host import (Admission, Capabilities, ChatProvider, Completion, Contract,
                             Host, HostError, LocalProvider, Narrator)
from .test_compilation import compile_fixture, fixture


CAPS = Capabilities(protocol_version='ar/1.0', trusted=True, structured_output=True,
                    isolated_context=True, restricted_tools=True, no_network=True, no_filesystem=True,
                    no_retrieval=True, no_shared_history=True, no_session_reuse=True,
                    no_cross_task_cache=True, history_scrubbing=True, max_concurrent_workers=4,
                    max_payload_bytes=4096, max_output_tokens=1024, max_output_bytes=2048, max_timeout_ms=5000)
CONTRACTS = {'c0': Contract('isolated', 'Report a JSON estimate.'),
             'c1': Contract('contextual', 'Assess the clue.'),
             'c2': Contract('contextual', 'Summarize the report.', permanently_public=True)}
TOKEN = 'transport-secret-42'


def dispatch(ref='c0', **fields):
    envelope = dict(execution=CONTRACTS[ref].execution, contract_ref=ref, payload={'alias': 'bell'},
                    budget=dict(max_output_tokens=512, timeout_ms=2000), delivery_token=TOKEN)
    return {**envelope, **fields}


class HostTest(unittest.TestCase):
    def setUp(self):
        for target in ('socket.getaddrinfo', 'socket.socket.connect'):
            guard = self.enterContext(patch(target, side_effect=AssertionError('network forbidden')))
            self.addCleanup(guard.assert_not_called)
        self.caps = CAPS
        self.public = ['opening']
        self.turn = Admission({'today': 1}, authorized=True, accepts_priors=True)
        self.response = json.dumps({'narrative_blocks': ['unpublished'], 'semantic_envelope': {'B': 'private'}})
        self.scratch = {}
        self.requests = []
        self.session = self.new_session()
        self.reply = Mock(return_value='{"estimate":0.25}')

    def new_session(self):
        def generate(request):
            self.requests.append((request, self.scratch.copy(), get_ident()))
            self.scratch.update(tool_args='private', tool_result='private', failed_draft='private',
                                summary='private', prefix=request.input_json, response=self.response)
            return self.response

        def scrub():
            self.scratch.clear()
            return True

        return Narrator(Mock(side_effect=lambda ref, payload: self.turn), lambda: self.public,
                        LocalProvider(generate), Mock(side_effect=scrub))

    def host(self, **overrides):
        config = dict(attest=lambda: self.caps, contracts=CONTRACTS, provider=LocalProvider(self.reply),
                      narrator=self.session)
        return Host(**{**config, **overrides})

    def test_ar01_required_rejected_only_declared_fallback_enabled(self):
        self.caps = replace(CAPS, isolated_context=False)
        host = self.host()
        self.assertEqual(host.handshake(), {'contextual'})
        story, packages = fixture('redstone')
        story['entities'][1]['overrides'].pop('encoding_surprise')
        human = packages[0]
        human['presets']['full_agent_npc']['add_tasks'] = ['reconstruct']
        task = human['semantic_tasks'][1]
        declared = task['on_missing_host_cap']
        task['on_missing_host_cap'] = {'mode': 'required'}
        with self.assertRaises(VerifierError) as raised:
            compile_fixture(story, packages, levels=host.handshake())
        self.assertEqual(raised.exception.code, errors.E_ILLEGAL_ISOLATION_DOWNGRADE)
        task['on_missing_host_cap'] = declared
        ir, report = compile_fixture(story, packages, levels=host.handshake())
        mick = report['instances']['mick']
        self.assertEqual(mick['fallback'], {'reconstruct': 'reinforce_gist_only'})
        self.assertFalse(ir['scope_blueprints'][mick['blueprint']]['semantic_tasks'])
        for level in ('isolated', 'contextual'):
            with self.assertRaises(HostError):
                host.infer(dispatch(execution=level))
        self.reply.assert_not_called()
        self.session.admit.assert_not_called()
        self.assertEqual(self.requests, [])

    def test_ar02_next_five_generations_clean_including_summaries_and_cache(self):
        host = self.host()
        draft = host.piggyback(dispatch('c1', payload={'restricted': 'private'}))
        self.assertEqual(draft.narrative_blocks, ['unpublished'])
        self.assertEqual(draft.proposal, {'B': 'private'})
        self.assertIn('private', self.requests[0][0].input_json)
        self.assertNotIn(TOKEN, repr(self.requests))
        self.response = '{"narrative_blocks":[],"semantic_envelope":{"ok":true}}'
        for i in range(2, 7):
            self.public.append(f'published-{i - 1}')  # Outside the host, after publication.
            self.turn = replace(self.turn, projection={'today': i})
            self.assertEqual(host.infer(dispatch('c1')), {'ok': True})
            request, before, tid = self.requests[-1]
            self.assertEqual(tid, get_ident())
            self.assertEqual(before, {})
            self.assertEqual(self.scratch, {})
            self.assertEqual(json.loads(request.input_json), dict(published=self.public,
                             projection={'today': i}, payload={'alias': 'bell'}))
            self.assertNotIn('private', repr(request))
        self.assertEqual(len(self.requests), 6)
        self.assertEqual(self.session.scrub.call_count, 6)
        self.reply.assert_not_called()

    def test_ar02_no_scrubbing_or_unacceptable_priors_denied_before_generation(self):
        self.caps = replace(CAPS, history_scrubbing=False)
        host = self.host()
        with self.assertRaises(HostError):
            host.infer(dispatch('c1'))
        self.session.admit.assert_not_called()
        with self.assertRaises(HostError):
            host.infer(dispatch('c2'))
        self.turn = replace(self.turn, permanently_public=True)
        for flag in ('authorized', 'accepts_priors'):
            self.turn = replace(self.turn, **{flag: False})
            with self.assertRaises(HostError):
                host.infer(dispatch('c2'))
            self.turn = replace(self.turn, **{flag: True})
        self.assertFalse(self.requests)
        host.infer(dispatch('c2'))
        self.assertEqual(len(self.requests), 1)
        self.reply.assert_not_called()

    def test_l1_failure_paths_scrub_without_retries(self):
        host = self.host()
        with patch.object(self.session, 'admit', side_effect=RuntimeError('private')):
            self.scratch['projection'] = 'private'
            with self.assertRaisesRegex(HostError, 'context not authorized'):
                host.piggyback(dispatch('c1'))
            self.assertFalse(self.scratch)
            self.assertFalse(self.requests)
        for text in ('draft ```{}', '{}', '{"narrative_blocks":"x","semantic_envelope":{}}',
                     '{"narrative_blocks":[],"semantic_envelope":{},"summary":{}}'):
            self.response = text
            with self.assertRaises(HostError):
                host.piggyback(dispatch('c1'))
            self.assertEqual(self.scratch, {})
        for failure, expected in ((TimeoutError, HostError), (RuntimeError, HostError),
                                  (KeyboardInterrupt, KeyboardInterrupt)):
            self.session.generate = Mock(side_effect=failure)
            self.scratch['retry'] = 'private'
            with self.assertRaises(expected):
                host.infer(dispatch('c1'))
            self.assertFalse(self.scratch)
        self.assertEqual(self.session.scrub.call_count, 8)
        self.assertFalse(self.session.sealed)

    def test_scrub_failure_seals_session_rebuild_public_only_from_committed_source(self):
        host = self.host()
        self.session.scrub.side_effect = RuntimeError('private')
        with self.assertRaisesRegex(HostError, 'sealed'):
            host.piggyback(dispatch('c1', payload={'restricted': 'private'}))
        self.assertTrue(self.session.sealed)
        with self.assertRaises(HostError):
            host.rebuild(self.session)
        with self.assertRaises(HostError):
            host.infer(dispatch('c2'))
        self.assertEqual(len(self.requests), 1)
        self.scratch = {}
        host.rebuild(self.new_session())
        self.turn = replace(self.turn, permanently_public=True, projection={'today': 3})
        self.public.append('committed while sealed')
        with self.assertRaises(HostError):
            host.infer(dispatch('c1'))
        host.infer(dispatch('c2'))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(json.loads(self.requests[-1][0].input_json),
                         dict(published=self.public, projection={'today': 3}, payload={'alias': 'bell'}))

    def test_untrusted_missing_or_revoked_capability_fails_closed(self):
        for field in ('trusted', 'structured_output', 'isolated_context', 'restricted_tools', 'no_network',
                      'no_filesystem', 'no_retrieval', 'no_shared_history', 'no_cross_task_cache',
                      'no_session_reuse', 'protocol_version', 'max_concurrent_workers', 'max_output_bytes'):
            with self.subTest(field=field):
                self.caps = replace(CAPS, **{field: False})
                host = self.host()
                self.assertNotIn('isolated', host.handshake())
                with self.assertRaises(HostError):
                    host.infer(dispatch())
        self.reply.assert_not_called()
        self.caps = CAPS
        host = self.host()
        def revoke(request):
            self.caps = replace(CAPS, no_network=False)
            return '{}'
        self.reply.side_effect = revoke
        for _ in range(2):
            with self.assertRaises(HostError):
                host.infer(dispatch())
        self.reply.assert_called_once()
        self.assertFalse(self.requests)

    def test_token_metadata_and_malformed_inputs_do_not_reach_provider(self):
        host = self.host()
        for change in (dict(delivery_token=''), dict(extra='route'), dict(contract_ref='missing'),
                       dict(payload={'x': [{'delivery_token': 'anything'}]}), dict(payload={'note': 'x' + TOKEN}),
                       dict(payload={'x': [{'origin_cid': 'hidden'}]}), dict(payload={'x': {'messages': []}}),
                       dict(payload={'x': '界' * 1400}), dict(payload={'x': float('nan')}),
                       dict(budget=dict(timeout_ms=True, max_output_tokens=1)),
                       dict(budget=dict(timeout_ms=5001, max_output_tokens=10)),
                       dict(budget=dict(timeout_ms=1000, max_output_tokens=1025))):
            with self.assertRaises(HostError):
                host.infer(dispatch(**change))
        self.reply.assert_not_called()
        self.assertEqual(host.infer(dispatch()), {'estimate': .25})
        request = self.reply.call_args.args[0]
        self.assertEqual(json.loads(request.input_json), {'alias': 'bell'})
        self.assertNotIn(TOKEN, repr(request))
        self.assertNotIn('isolated', repr(request))
        self.assertFalse(self.requests)

    def test_strict_json_and_independent_output_limits(self):
        self.caps = replace(CAPS, max_output_bytes=100)
        for text in ('[]', 'true', '{}{}', '```json\n{}\n```', '{"x":{"a":0,"a":1}}',
                     '{"x":NaN}', '{"x":Infinity}', '{"x":1e999}', '{"x":"\\ud800"}',
                     '{"x":"' + '界' * 35 + '"}', '{"x":' + '[' * 49 + ']' * 49 + '}'):
            with self.subTest(text=text), self.assertRaises(HostError):
                self.host(provider=lambda _: Completion(text, 1)).infer(dispatch())
        for tokens in (0, True, 513):
            with self.assertRaises(HostError):
                self.host(provider=lambda _: Completion('{}', tokens)).infer(dispatch())

    def test_wire_sandbox_can_only_constrain_not_grant(self):
        policy = dict(allow_tools=[], allow_network=False, allow_filesystem=False,
                      allow_history=False, allow_cross_task_cache=False)
        host = self.host()
        for key in policy:
            unsafe = {**policy, key: ['search'] if key == 'allow_tools' else True}
            with self.assertRaises(HostError):
                host.infer(dispatch(sandbox_policy=unsafe))
        self.caps = replace(CAPS, no_network=False)
        with self.assertRaises(HostError):
            self.host().infer(dispatch(sandbox_policy=policy))
        self.reply.assert_not_called()
        self.caps = CAPS
        host.infer(dispatch(sandbox_policy=policy))
        self.assertNotIn('allow_network', repr(self.reply.call_args))

    def test_batch_freezes_requests_and_discards_ambient_context(self):
        self.caps = replace(CAPS, max_concurrent_workers=1)
        conversation = ContextVar('conversation', default=None)
        token = conversation.set('private')
        self.addCleanup(conversation.reset, token)
        rows = [dispatch(payload={'n': n}, delivery_token=f'opaque-{n}') for n in range(2)]
        def reply(request):
            self.assertIsNone(conversation.get())
            rows[1].update(dispatch('c1', payload={'n': 2}))
            return request.input_json
        host = self.host(provider=LocalProvider(reply))
        self.assertEqual(host.infer_batch(rows), [{'n': 0}, {'n': 1}])
        self.assertFalse(self.requests)

    @patch('runtime_v8.host.HTTPSConnection')
    def test_stateless_chat_wire_no_external_access(self, https):
        provider = ChatProvider('https://trusted.invalid/v1/chat/completions', 'fixture')
        host = self.host(provider=provider)
        response = https.return_value.getresponse.return_value
        response.status = 200
        message = dict(role='assistant', content='{"ok":true}')
        wire = dict(choices=[dict(finish_reason='stop', message=message)], usage=dict(completion_tokens=4))
        response.read.return_value = json.dumps(wire).encode()
        for alias in ('first', 'second'):
            self.assertEqual(host.infer(dispatch(payload={'alias': alias})), {'ok': True})
            method, path, data, headers = https.return_value.request.call_args.args
            self.assertEqual((method, path), ('POST', '/v1/chat/completions'))
            self.assertEqual(headers, {'Content-Type': 'application/json', 'Connection': 'close'})
            self.assertNotIn(TOKEN.encode(), data)
            self.assertEqual(json.loads(data), dict(model='fixture', messages=[dict(role='system',
                content=CONTRACTS['c0'].instruction + '\nReturn the proposal as a single JSON object.'),
                dict(role='user', content=json.dumps({'alias': alias}, separators=(',', ':')))],
                store=False, stream=False, tool_choice='none', response_format={'type': 'json_object'},
                max_completion_tokens=512))
        self.assertEqual(https.call_count, 2)
        self.assertEqual(https.return_value.close.call_count, 2)
        self.assertFalse(self.requests)
        for target, key, value in ((message, 'tool_calls', [1]), (wire['choices'][0], 'finish_reason', 'length'),
                                   (wire['usage'], 'prompt_tokens_details', {'cached_tokens': 1}),
                                   (wire['usage'], 'completion_tokens', 513)):
            with patch.dict(target, {key: value}), self.assertRaises(HostError):
                response.read.return_value = json.dumps(wire).encode()
                host.infer(dispatch())
        response.status = 307
        with self.assertRaises(HostError):
            host.infer(dispatch())
        self.assertEqual(https.call_count, 7)

    def test_concurrent_windows_share_worker_quota_and_preserve_order(self):
        active = peak = 0
        lock, barrier = Lock(), Barrier(4, timeout=3)
        def reply(request):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            barrier.wait()
            with lock:
                active -= 1
            return request.input_json

        host = self.host(provider=LocalProvider(reply))
        rows = [dispatch(payload={'i': i}, delivery_token=f'opaque-{i}') for i in range(20)]
        with self.assertRaises(HostError):
            host.infer_batch(rows[:11])
        with self.assertRaises(HostError):
            host.infer_batch([rows[0], dispatch('c1')])
        self.assertEqual(peak, 0)
        with ThreadPoolExecutor(2) as pool:
            batches = list(pool.map(host.infer_batch, [rows[:10], rows[10:]]))
        self.assertEqual(peak, 4)
        self.assertEqual(batches[0] + batches[1], [e['payload'] for e in rows])

    def test_timeout_does_not_free_an_inflight_slot_or_downgrade(self):
        started, release = Event(), Event()
        def delayed(request):
            started.set()
            release.wait(3)
            return '{}'
        self.caps = replace(CAPS, max_concurrent_workers=1)
        self.reply.side_effect = delayed
        host = self.host()
        try:
            for _ in range(2):
                with self.assertRaisesRegex(HostError, 'timeout'):
                    host.infer(dispatch(budget={'max_output_tokens': 100, 'timeout_ms': 100}))
                self.assertTrue(started.is_set())
            self.reply.assert_called_once()
        finally:
            release.set()
        self.assertEqual(host.infer(dispatch()), {})
        self.assertFalse(self.requests)
