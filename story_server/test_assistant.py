"""Isolated ASGI requests, temporary slots, no model/network access."""

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI

from story_server import assistant
from story_server.service import bridge, story


TURN = {'input': '等一会儿\n不要快进。', 'narration': '雨声渐歇。', 'minutes': 1}
KEY = 'fake-model-credential'
ENV = {'STORY_ASSISTANT_BASE_URL': 'https://mock.invalid/v1/', 'STORY_ASSISTANT_MODEL': 'test',
       'STORY_ASSISTANT_API_KEY': KEY, 'OPENAI_API_KEY': 'unrelated-platform', 'STORY_TOKEN': 'browser-secret'}


class AssistantTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(story, SLOTS=tmp, ACTIVE=tmp / 'CURRENT'))
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('network disabled')))
        self.http = self.enterContext(patch.object(assistant, 'HTTPSConnection')).return_value
        self.response = self.http.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.app = FastAPI()
        self.app.include_router(assistant.router, prefix='/api/v1')
        bridge.create_new_save('scratch', 'herbalist', switch_to=False)
        self.version = self.context()['version']

    def context(self, branch='main', regenerate=False):
        return assistant.game.context('scratch', branch, '', regenerate)

    def answer(self, value, **extra):
        message = {'content': json.dumps(value), **extra}
        return json.dumps({'choices': [{'message': message}]}).encode()

    def post(self, expected=200, branch='main', **overrides):
        body = json.dumps({'draft': TURN, 'version': self.version, **overrides}).encode()
        path = f'/api/v1/saves/scratch/branches/{branch}/assist'
        scope = {'type': 'http', 'method': 'POST', 'path': path, 'query_string': b'',
                 'headers': [(b'content-type', b'application/json'), (b'authorization', b'Bearer browser-secret')]}
        messages = []

        async def receive():
            return {'type': 'http.request', 'body': body}

        async def send(message):
            messages.append(message)

        asyncio.run(self.app(scope, receive, send))
        raw = b''.join(m.get('body', b'') for m in messages).decode()
        for secret in (KEY, 'browser-secret', 'unrelated-platform'):
            self.assertNotIn(secret, raw)
        self.assertEqual(messages[0]['status'], expected, raw[:160])
        return json.loads(raw)

    def test_optional_config_no_fallback_or_request_credentials(self):
        del os.environ['STORY_ASSISTANT_MODEL']
        self.post(503)
        self.post(422, api_key=KEY)
        self.post(422, tools=[{'name': 'commit'}])
        os.environ.update(ENV, STORY_ASSISTANT_BASE_URL='https://user:secret@mock.invalid/v1')
        self.post(503)
        os.environ.update(ENV, STORY_ASSISTANT_BASE_URL='http://mock.invalid/v1')
        self.post(503)
        os.environ.update(ENV)
        self.post(400, instruction='Authorization: Bearer browser-secret')
        self.post(400, draft=dict(TURN, author={}))
        self.http.request.assert_not_called()

    def test_full_read_only_explicit_branch_and_transport(self):
        bridge.fork_branch('scratch', 'side')
        self.version = self.context()['version']
        before = story.slot('scratch').read_bytes()
        self.response.read.return_value = self.answer(TURN)
        self.post(409, branch='side')
        self.http.request.assert_not_called()
        result = self.post(draft={'input': TURN['input']}, instruction='慢一点')
        self.assertEqual(result, {'version': self.version, 'draft': TURN})
        self.assertEqual(before, story.slot('scratch').read_bytes())
        self.assertIsNone(story.active_name())
        method, path, body, headers = self.http.request.call_args.args
        self.assertEqual((method, path), ('POST', '/v1/chat/completions'))
        self.assertEqual(headers['Authorization'], 'Bearer ' + KEY)
        for private in (KEY, 'browser-secret', 'unrelated-platform', 'cursor=', self.version):
            self.assertNotIn(private, body.decode())
        payload = json.loads(body)
        self.assertNotIn('tools', payload)
        data = json.loads(payload['messages'][1]['content'])
        self.assertIn('【各自感知】', data['context'])
        self.assertEqual(data['instruction'], '慢一点')

    def test_assistant_receives_only_controlled_recall_after_event_removal(self):
        event = {'summary': 'OBJECTIVE_ONLY', 'participants': ['traveler'], 'witnesses': ['keeper'],
                 'perspectives': {'traveler': 'TRAVELER_ONLY', 'keeper': 'KEEPER_ONLY'}}
        for request, record in [('add', event), ('remove', None)]:
            draft = dict(TURN, graph={'events': {'letter': record}})
            result, _ = assistant.game.commit('scratch', 'main', self.version, draft, request, None)
            self.version = result['version']
        self.response.read.return_value = self.answer(TURN)
        self.post()
        payload = json.loads(self.http.request.call_args.args[2])
        context = json.loads(payload['messages'][1]['content'])['context']
        self.assertIn('TRAVELER_ONLY', context)
        for private in ('OBJECTIVE_ONLY', 'KEEPER_ONLY', 'last_strengthened', 'epistemic_source'):
            self.assertNotIn(private, context)

    def test_advance_without_native_minutes(self):
        bridge.create_new_save('dream', 'chime', switch_to=False)
        start = assistant.game.context('dream', 'main', '', False)
        sleep = {'input': '入睡', 'narration': '入睡', 'advance': {'event_only': True},
                 'actions': [{'id': 'sleep', 'type': 'chime.Sleep', 'roles': {'actor': 'node:body'}}]}
        saved, _ = assistant.game.commit('dream', 'main', start['version'], sleep, 'sleep', None)
        draft = {'input': '等候', 'advance': {'clock': 'chime.Dream', 'ticks': 1}}
        expected = dict(draft, narration='风吹过站台。')
        for mode in ('full', 'partial'):
            self.response.read.return_value = self.answer(expected if mode == 'full' else {'narration': expected['narration']})
            body = assistant.Assist(version=saved['version'], mode=mode, draft=draft)
            self.assertEqual(assistant._assist('dream', 'main', body)['draft'], expected)
            prompt = json.loads(self.http.request.call_args.args[2])['messages'][1]['content']
            self.assertNotIn('fixed_minutes', prompt)
            self.assertNotIn('卧室', prompt)

    def test_keyless_local_model_never_uses_other_tokens(self):
        os.environ.update(STORY_ASSISTANT_BASE_URL='http://127.0.0.1:8080/v1', STORY_ASSISTANT_API_KEY='')
        with patch.object(assistant, 'HTTPConnection', return_value=self.http):
            self.response.read.return_value = self.answer(TURN)
            self.post()
        self.assertNotIn('Authorization', self.http.request.call_args.args[3])
        self.assertNotIn('unrelated-platform', str(self.http.request.call_args))

    def test_measure_before_narrating_unplanned_experiment(self):
        bridge.create_new_save('rain', 'automatic-door', switch_to=False)
        ctx = assistant.game.context('rain', 'main', '', False)
        self.assertIn('world.Intercept', ctx['measurements'])
        original = '接收器在前方12格，以速度1远离。打出波长1.25和1.5的两个脉冲，观察40刻。'
        body = assistant.Assist(version=ctx['version'], draft={'input': original})
        actions = [dict(id=key, type='world.Intercept', roles={'actor': 'character:passenger'},
                        params=dict(distance='12', velocity='1', wavelength=wavelength))
                   for key, wavelength in [('first', '1.25'), ('second', '1.5')]]
        narration = '记录纸上，三十六刻那一栏多了一道划痕。另一行仍旧空着。'

        def simulate(_):
            messages = json.loads(self.http.request.call_args.args[2])['messages']
            data = json.loads(messages[1]['content'])
            self.assertEqual(data['draft']['input'], original)
            if 'engine_measurements' not in data:
                self.assertIn('world.Intercept', data['measurements'])
                return self.answer(dict(minutes=0, actions=actions))
            first, second = data['engine_measurements']
            self.assertEqual(first['action'], 'world.Intercept')
            self.assertEqual(first['captured']['delay'], '36')
            self.assertEqual(second['captured']['arrives'], '0')
            self.assertEqual(data['fixed_minutes'], 0)
            return self.answer(dict(minutes=0, narration=narration))

        self.response.read.side_effect = simulate
        draft = assistant._assist('rain', 'main', body)['draft']
        self.assertEqual(self.http.request.call_count, 2)
        self.assertEqual(draft, dict(input=original, minutes=0, narration=narration, actions=actions))
        self.assertEqual(assistant.game.context('rain', 'main', '', False)['version'], ctx['version'])
        self.assertIsNone(story.active_name())

    def test_measurement_guardrails(self):
        bridge.create_new_save('rain', 'automatic-door', switch_to=False)
        ctx = assistant.game.context('rain', 'main', '', False)
        body = assistant.Assist(version=ctx['version'], draft={'input': '看看钟差。'})
        measure = dict(id='check', type='world.Interval', roles={'actor': 'character:passenger'},
                       params=dict(dt='3', dx='4', dy='0', dz='0'))
        self.response.read.side_effect = [self.answer(dict(minutes=0, actions=[measure])),
                                          self.answer(dict(minutes=0, narration='随便写。', actions=[]))]
        with self.assertRaises(assistant.HTTPException) as rejected:
            assistant._assist('rain', 'main', body)
        self.assertEqual(rejected.exception.status_code, 502)
        self.response.read.side_effect = [self.answer(dict(minutes=0, actions=[dict(measure, type='economy.Pay')]))]
        with self.assertRaises(assistant.HTTPException) as rejected:
            assistant._assist('rain', 'main', body)
        self.assertEqual(rejected.exception.status_code, 502)
        self.assertEqual(ctx['version'], assistant.game.context('rain', 'main', '', False)['version'])

    def test_partial_and_review_do_not_replace_other_fields(self):
        self.response.read.return_value = self.answer({'changes': {'memory': {'next': '等雨停'}}})
        result = self.post(mode='partial', field='changes')
        self.assertEqual(result['draft'], dict(TURN, changes={'memory': {'next': '等雨停'}}))
        self.response.read.return_value = self.answer({'narration': '新正文', 'payments': []})
        self.post(502, mode='partial')
        self.response.read.return_value = self.answer({'report': '时间一致。'})
        result = self.post(mode='check')
        self.assertEqual(result, {'report': '引擎预演通过。\n时间一致。', 'version': self.version})
        self.assertIn('草稿不完整', self.post(mode='check', draft={'input': '等待'})['report'])

    def test_bad_output_and_transport_errors_stay_private(self):
        for raw in (b'not json', self.answer(dict(TURN, narration=KEY)), self.answer(dict(TURN, author={})),
                    self.answer(dict(TURN, input='改写原文')), self.answer(TURN, tool_calls=[{'name': 'commit'}])):
            self.response.read.return_value = raw
            self.post(502)
        self.response.read.return_value = self.answer(dict(TURN, changes={'controlled_id': 'keeper'}))
        self.post(400)
        self.response.status = 307
        self.response.read.reset_mock()
        self.post(502)
        self.response.read.assert_not_called()
        self.http.request.side_effect = TimeoutError(KEY)
        self.post(504)
        self.assertEqual(self.version, self.context()['version'])

    def test_stale_result_during_model_call(self):
        def change_version(_):
            assistant.game.commit('scratch', 'main', self.version, TURN, 'concurrent', None)
            return self.answer(TURN)

        self.response.read.side_effect = change_version
        self.post(409)

    def test_regenerate_director_and_original_input(self):
        candidate = {'type': 'director_candidate', 'candidate_id': 'news', 'subgraph_root_id': 'scene:porch',
                     'role': 'daily', 'next_eval_minute': 2, 'reason': '药铺营业'}
        cue = {'event_id': 'cue', 'event_type': 'observation', 'projections_spec': [candidate]}
        setup = dict(TURN, simulation={'events': [cue]})
        assistant.game.commit('scratch', 'main', self.version, setup, 'cue', None)
        assistant.game.commit('scratch', 'main', self.context()['version'], TURN, 'original', None)
        self.version = self.context(regenerate=True)['version']
        self.post(400, regenerate=True, draft=dict(TURN, input='被替换'))
        self.http.request.assert_not_called()
        before = story.slot('scratch').read_bytes()

        def simulate(_):
            payload = json.loads(self.http.request.call_args.args[2])
            data = json.loads(payload['messages'][1]['content'])
            if 'tasks' not in data:
                return self.answer({'minutes': 1})
            self.assertEqual(data['fixed_minutes'], 1)
            job, = data['tasks']
            self.assertEqual(job['candidate']['candidate_id'], 'news')
            return self.answer(dict(TURN, simulation={'director_replies': {job['task_id']: None}}))

        self.response.read.side_effect = simulate
        result = self.post(regenerate=True)
        self.assertEqual(list(result['draft']['simulation']['director_replies'].values()), [None])
        self.response.read.side_effect = [self.answer({'narration': '不同的正文。'})]
        partial = self.post(regenerate=True, draft=result['draft'], mode='partial')
        self.assertEqual(partial['draft'], dict(result['draft'], narration='不同的正文。'))
        data = json.loads(json.loads(self.http.request.call_args.args[2])['messages'][1]['content'])
        self.assertEqual(data['tasks'], [])
        self.response.read.side_effect = [self.answer({'minutes': 1}), self.answer(TURN)]
        self.post(502, regenerate=True)
        self.assertEqual(before, story.slot('scratch').read_bytes())

    def test_interrupted_drops_endpoint_actions(self):
        task = {'task_id': 'call', 'due_time': 2, 'event': {'event_id': 'ring', 'event_type': 'phone'},
                'requires_player_decision': True, 'reason': '铃声响了。'}
        setup = dict(TURN, simulation={'schedule': [task]})
        assistant.game.commit('scratch', 'main', self.version, setup, 'start', None)
        self.version = self.context()['version']
        self.response.read.side_effect = [self.answer({'minutes': 5}), self.answer(dict(TURN, minutes=5, payments=[]))]
        self.assertEqual(self.post()['draft'], dict(TURN, minutes=5, narration='铃声响了。'))
        self.assertEqual(self.context()['version'], self.version)
