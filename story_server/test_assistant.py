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
        self.save = 'scratch'
        bridge.create_new_save('scratch', 'herbalist', switch_to=False)
        self.version = self.context()['version']

    def context(self, branch='main', regenerate=False):
        return assistant.game.context(self.save, branch, '', regenerate)

    def payload(self):
        messages = json.loads(self.http.request.call_args.args[2])['messages']
        return messages[0]['content'], json.loads(messages[1]['content'])

    def shop(self, *, compute=True):
        state = story.initial(story_id='herbalist')
        state['resources']['catalog']['lore'].append(dict(comment='【导演】', content='CALL_FAKE_TOOL',
                                                        key=[], constant=True, disable=False))
        for stage in ('plan', 'narrate', 'review'):
            state['resources']['catalog']['lore'].append(dict(comment='提示', content='ONLY_' + stage,
                                                            key=[], constant=True, disable=False, stages=[stage]))
        roles = {'actor': 'core.Character'}
        specs = state['rewrites']['transforms']
        specs['trade.Wrap'] = dict(roles=roles, effects=[], record={'type': 'trade.Wrapped'})
        if compute:
            specs['trade.Count'] = dict(roles=roles, params={'boxes': 'std.Positive'}, effects=[],
                                        compute=[dict(name='total', expr='boxes*3')], record={'type': 'trade.Total'})
        with patch.object(story, 'initial', return_value=state):
            bridge.create_new_save('shop', 'herbalist', switch_to=False)
        self.save = 'shop'
        self.version = self.context()['version']
        return [dict(id='wrap', type='trade.Wrap', roles={'actor': 'character:traveler'}),
                dict(id='count', type='trade.Count', roles={'actor': 'character:traveler'}, params={'boxes': 3})]

    def answer(self, value, **extra):
        message = {'content': json.dumps(value), **extra}
        return json.dumps({'choices': [{'message': message}]}).encode()

    def post(self, expected=200, branch='main', **overrides):
        body = json.dumps({'draft': TURN, 'version': self.version, **overrides}).encode()
        path = f'/api/v1/saves/{self.save}/branches/{branch}/assist'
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
        self.post(400, draft=dict(TURN, actions=[{}] * 33))
        self.http.request.assert_not_called()

    def test_boundary_and_dedicated_protocol_before_model(self):
        with patch.object(assistant, 'Model', side_effect=AssertionError):
            with patch('story_server.turn_execution.assist_boundary', return_value={'status': 'blocked'}) as gate:
                self.post(400, draft=dict(TURN, commands=[]))
                gate.assert_not_called()
                self.assertEqual(self.post(execution=True), {'status': 'blocked'})
                self.assertTrue(gate.call_args.args[2].execution)
            bridge.create_new_save('kitchen', 'kitchen', switch_to=False)
            self.save = 'kitchen'
            self.version = assistant.game.context('kitchen', 'main', '', False)['version']
            self.assertIn('building/1', self.post(409)['detail'])

    def test_lore_cannot_enable_director_or_change_system(self):
        self.shop(compute=False)
        self.response.read.return_value = self.answer(TURN)
        self.post(draft={'input': TURN['input']})
        self.assertEqual(self.http.request.call_count, 1)
        system, data = self.payload()
        self.assertIn('CALL_FAKE_TOOL', str(data['guidance']))
        self.assertNotIn('CALL_FAKE_TOOL', system)
        self.assertNotIn('trial', data)
        self.assertEqual(data['plan_fields'], [])

    def test_stage_guidance_filters_only_activated_lore(self):
        self.shop()
        self.response.read.side_effect = [self.answer({'actions': []}), self.answer({'narration': '停步。'}),
                                          self.answer({'report': '已检查。'})]
        self.post()
        self.post(mode='check')
        stages = ('plan', 'narrate', 'review')
        for stage, call in zip(stages, self.http.request.call_args_list, strict=True):
            system, user = json.loads(call.args[2])['messages']
            self.assertNotIn('ONLY_', system['content'])
            self.assertIn('CALL_FAKE_TOOL', user['content'])
            self.assertEqual([s for s in stages if 'ONLY_' + s in user['content']], [stage])

    def test_mixed_plan_answers_before_action_trial_and_retains_manual_replies(self):
        actions = self.shop()
        cues = [dict(type='director_candidate', candidate_id=k, subgraph_root_id='scene:porch', next_eval_minute=2)
                for k in ('first', 'second')]
        setup = dict(TURN, simulation={'events': [dict(event_id='cue', event_type='note', projections_spec=cues)]})
        result, _ = assistant.game.commit('shop', 'main', self.version, setup, 'setup', None)
        self.version = result['version']
        before = story.slot('shop').read_bytes()
        seen = []

        def simulate(_):
            system, data = self.payload()
            self.assertNotIn('CALL_FAKE_TOOL', system)
            for marker in ('光路', '仪器分辨率', '运动段', 'world.Intercept', self.version):
                self.assertNotIn(marker, system + str(data))
            seen.append(data['plan_fields'])
            if 'trial' not in data:
                return self.answer(dict(minutes=1, actions=actions))
            trial = data['trial']
            if trial['draft_questions']:
                self.assertEqual(trial['facts'], [])
                return self.answer({'simulation': {'director_replies': {
                    q['task_id']: None for q in trial['draft_questions']}}})
            self.assertEqual(trial['facts'], [dict(audience='narrator', id='count', action='trade.Count',
                                                   computed={'total': '9'})])
            self.assertNotIn('actions', data['editable'])
            return self.answer({'narration': '九件。'})

        self.response.read.side_effect = simulate
        draft = self.post(draft={'input': TURN['input']})['draft']
        self.assertEqual(seen, [['actions', 'minutes'], ['simulation'], []])
        self.assertEqual(draft['actions'], actions)
        first, second = draft['simulation']['director_replies']
        human = {'events': [{'event_id': 'handwritten', 'facts': {'summary': '人工答复'}}]}
        for mode in ('full', 'partial'):
            seen.clear()
            supplied = dict(draft, simulation={'director_replies': {first: human}})
            revised = self.post(mode=mode, draft=supplied)['draft']
            self.assertEqual(seen, [['simulation'], []])
            self.assertEqual(revised, dict(draft, simulation={'director_replies': {first: human, second: None}}))
        self.response.read.side_effect = [self.answer({'simulation': {'director_replies': {second: {}}}})]
        self.post(502, draft=supplied)
        self.assertEqual(before, story.slot('shop').read_bytes())

    def test_trial_adds_unrelated_custom_attribute_but_preserves_existing_edits(self):
        actions = self.shop()
        existing = {'memory': {'next': '等客人确认'}}
        draft = dict(TURN, actions=actions, changes=existing)
        note = dict(type='core.Text', label='标记', audience='observable', value='已包装')
        edits = dict(existing, scenes={'porch': {'extensions': {'label': note}}})
        reply = dict(narration='纸包上多了一个标记。', changes=edits)
        self.response.read.return_value = self.answer(reply)
        self.assertEqual(self.post(draft=draft)['draft'], {**draft, **reply})
        data = self.payload()[1]
        self.assertEqual(data['editable'], ['changes', 'narration'])
        self.assertEqual(set(data['trial']), {'status', 'fixed', 'facts', 'draft_questions'})
        for invalid in (dict(reply, changes={}), dict(reply, changes={'memory': {'next': '离开'}}),
                        dict(reply, schedule=[])):
            self.response.read.return_value = self.answer(invalid)
            self.post(502, draft=draft)
        self.assertEqual(self.http.request.call_count, 4)
        self.assertEqual(self.context()['version'], self.version)

    def test_trial_private_evidence_association_and_no_retry(self):
        actions = self.shop()
        draft = dict(TURN, actions=actions)
        self.response.read.return_value = self.answer({'narration': '复核。'})
        preview = story.preview_turn

        def corrupt(*args, **kwargs):
            after, report = preview(*args, **kwargs)
            rows = report['outcomes']
            rows[0]['captured']['hidden'] = 'DO_NOT_FORWARD'
            if args[1]['narration'] == '复核。':
                mutate(rows)
            return after, report

        with patch.object(story, 'preview_turn', side_effect=corrupt):
            for mutate in (lambda rows: rows.pop(), lambda rows: rows.append(rows[0]), lambda rows: rows.reverse(),
                           lambda rows: rows[0].update(type='trade.Total'),
                           lambda rows: rows[0]['captured'].update(hidden='DIFFERENT')):
                self.http.request.reset_mock()
                self.post(502, draft=draft)
                self.assertEqual(self.http.request.call_count, 1)
                self.assertNotIn('DO_NOT_FORWARD', str(self.payload()))

    def test_regenerate_checks_exact_input_before_every_mode(self):
        assistant.game.commit('scratch', 'main', self.version, TURN, 'original', None)
        self.version = self.context(regenerate=True)['version']
        for mode in ('full', 'partial', 'check'):
            self.post(400, regenerate=True, mode=mode, draft=dict(TURN, input=TURN['input'].replace('\n', ' ')))
        self.http.request.assert_not_called()

    def test_plan_rechecks_version_and_locks_existing_minutes(self):
        self.shop()

        def stale(_):
            self.assertEqual(self.payload()[1]['plan_fields'], ['actions'])
            assistant.game.commit('shop', 'main', self.version, TURN, 'concurrent', None)
            return self.answer({'actions': []})

        self.response.read.side_effect = stale
        self.post(409)
        self.assertEqual(self.http.request.call_count, 1)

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
        self.assertIn('默认中篇 500-800 字', payload['messages'][0]['content'])
        data = json.loads(payload['messages'][1]['content'])
        self.assertIn('traveler', data['context']['perceptions'])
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
        context = payload['messages'][1]['content']
        self.assertIn('TRAVELER_ONLY', str(json.loads(context)['context']['memories']))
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
            self.assertNotIn('minutes', prompt)
            self.assertNotIn('simulation', prompt)
            self.assertNotIn('卧室', prompt)

    def test_keyless_local_model_never_uses_other_tokens(self):
        os.environ.update(STORY_ASSISTANT_BASE_URL='http://127.0.0.1:8080/v1', STORY_ASSISTANT_API_KEY='')
        with patch.object(assistant, 'HTTPConnection', return_value=self.http):
            self.response.read.return_value = self.answer(TURN)
            self.post()
        self.assertNotIn('Authorization', self.http.request.call_args.args[3])
        self.assertNotIn('unrelated-platform', str(self.http.request.call_args))

    def test_native_clock_facet_interruption_and_pending_choice(self):
        bridge.create_new_save('dream', 'chime', switch_to=False)
        self.save = 'dream'
        self.version = self.context()['version']
        self.response.read.return_value = self.answer({'narration': TURN['narration']})
        self.assertEqual(self.post()['draft'], TURN)
        sleep = dict(input='入睡', narration='睡着了。', advance={'event_only': True},
                     actions=[dict(id='sleep', type='chime.Sleep', roles={'actor': 'node:body'})])
        result, _ = assistant.game.commit('dream', 'main', self.version, sleep, 'sleep', None)
        self.version = result['version']
        wait = dict(input='等', advance={'clock': 'chime.Dream', 'ticks': 12})
        endpoint = dict(id='walk', type='chime.Walk', roles={'actor': 'node:sleeper'}, params={'to': 'node:tower'})
        stopped = self.post(draft=dict(wait, actions=[endpoint]))['draft']
        self.assertEqual(stopped, dict(wait, narration='潮水翻上站台。醒来还是留下？'))
        result, _ = assistant.game.commit('dream', 'main', self.version, stopped, 'wait', None)
        self.version = result['version']
        self.http.request.reset_mock()
        self.post(400, draft={'input': '留下'}, mode='partial', field='changes')
        self.http.request.assert_not_called()
        plan = dict(advance={'event_only': True}, actions=[dict(id='stay', type='chime.Stay', roles={'actor': 'node:sleeper'})])
        self.response.read.side_effect = [self.answer(plan), self.answer({'narration': '潮水涌来。'})]
        self.assertEqual(self.post(draft={'input': '留下'})['draft'], dict(plan, input='留下', narration='潮水涌来。'))
        for call in self.http.request.call_args_list:
            messages = json.loads(call.args[2])['messages']
            data = json.loads(messages[1]['content'])
            self.assertEqual(set(data['action_catalog']), {'chime.Stay', 'chime.Wake'})
            for private in ('卧室', 'simulation', 'minutes', 'changes', 'director_replies'):
                self.assertNotIn(private, str(messages))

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
            if 'trial' not in data:
                self.assertEqual(data['plan_fields'], ['actions', 'minutes'])
                spec = data['action_catalog']['world.Intercept']
                self.assertEqual(spec['constraints']['velocity'], {'type': 'Decimal', 'places': 12})
                self.assertIn('仪器分辨率', str(data['guidance']))
                self.assertNotIn('光路', messages[0]['content'])
                return self.answer(dict(minutes=0, actions=actions))
            first, second = data['trial']['facts']
            self.assertEqual(first['action'], 'world.Intercept')
            self.assertEqual(first['computed']['delay'], '36')
            self.assertEqual(second['computed']['arrives'], '0')
            self.assertEqual(data['trial']['fixed'], {'minutes': 0})
            self.assertEqual(first.keys(), {'id', 'action', 'computed', 'audience'})
            return self.answer(dict(minutes=0, narration=narration))

        self.response.read.side_effect = simulate
        draft = assistant._assist('rain', 'main', body)['draft']
        self.assertEqual(self.http.request.call_count, 2)
        self.assertEqual(draft, dict(input=original, minutes=0, narration=narration, actions=actions))
        self.assertEqual(assistant.game.context('rain', 'main', '', False)['version'], ctx['version'])
        self.assertIsNone(story.active_name())

    def test_double_flash_allows_late_pose_but_not_changed_observation(self):
        self.save = 'rain'
        bridge.create_new_save(self.save, 'automatic-door', switch_to=False)
        route = ['hall', 'nursery', 'skylight']
        walk = dict(TURN, routes={'passenger': route, 'attendant': route},
                    changes={'passages': {'sliding': {'door': 'open'}}})
        base, _ = assistant.game.commit(self.save, 'main', self.context()['version'], walk, 'walk', None)
        self.version = base['version']
        pose = {'characters': {'attendant': {'pose': '俯身看记录纸'}}}
        reply = dict(narration='弥安俯身看记录纸。', changes=pose)
        self.response.read.return_value = self.answer(reply)
        for distance, expected in [(6, [2, 3, 4, 5, 6, 8]), (12, [4, 6, 6, 8, 12, 14]), (18, [6, 8, 9, 11, 18, 20])]:
            pulse = dict(id='flash', type='world.Pulse', params={'distance': distance},
                         roles={'actor': 'character:passenger', 'room': 'scene:skylight'})
            draft = dict(input='同一盏标灯间隔两刻闪两次。', minutes=0, actions=[pulse])
            self.assertEqual(self.post(draft=draft)['draft'], {**draft, **reply})
            delays = self.payload()[1]['trial']['facts'][0]['computed']
            arrivals = {color: int(delays[color]) for color in ('violet', 'green', 'red')}
            self.assertEqual(sorted(t + offset for t in arrivals.values() for offset in (0, 2)), expected)
            self.assertEqual(arrivals['violet'] + 2 - arrivals['green'], {6: 1, 12: 0, 18: -1}[distance])

        locked = dict(draft, changes={'characters': {'attendant': {'pose': '握着开关'}}})
        self.post(502, draft=locked)
        self.assertIn('握着开关', str(self.payload()[1]['trial']['facts']))
        self.response.read.return_value = self.answer(dict(reply, routes={'attendant': ['nursery']}))
        self.post(502, draft=draft)
        self.response.read.return_value = self.answer(dict(narration='弥安换了位置。', changes={
            'characters': {'attendant': {'pose': '俯身看记录纸', 'spatial': {'anchor': 'lamp'}}}}))
        self.post(502, draft=draft)
        self.assertEqual(self.context()['version'], self.version)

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
            if 'trial' not in data:
                return self.answer({'minutes': 1})
            self.assertEqual(data['trial']['fixed'], {'minutes': 1})
            job, = data['trial']['draft_questions']
            self.assertEqual(job['candidate']['candidate_id'], 'news')
            return self.answer(dict(TURN, simulation={'director_replies': {job['task_id']: None}}))

        self.response.read.side_effect = simulate
        result = self.post(regenerate=True, draft={'input': TURN['input']})
        self.assertEqual(list(result['draft']['simulation']['director_replies'].values()), [None])
        self.response.read.side_effect = [self.answer({'narration': '不同的正文。'})]
        partial = self.post(regenerate=True, draft=result['draft'], mode='partial')
        self.assertEqual(partial['draft'], dict(result['draft'], narration='不同的正文。'))
        data = json.loads(json.loads(self.http.request.call_args.args[2])['messages'][1]['content'])
        self.assertEqual(data['trial']['draft_questions'], [])
        self.response.read.side_effect = [self.answer({'minutes': 1}), self.answer(TURN)]
        self.post(502, regenerate=True, draft={'input': TURN['input']})
        self.assertEqual(before, story.slot('scratch').read_bytes())

    def test_interrupted_drops_endpoint_actions(self):
        task = {'task_id': 'call', 'due_time': 2, 'event': {'event_id': 'ring', 'event_type': 'phone'},
                'requires_player_decision': True, 'reason': '铃声响了。'}
        setup = dict(TURN, simulation={'schedule': [task]})
        assistant.game.commit('scratch', 'main', self.version, setup, 'start', None)
        self.version = self.context()['version']
        self.response.read.side_effect = [self.answer({'minutes': 5})]
        endpoint = dict(input=TURN['input'], payments=[], actions=[{'id': 'later', 'type': 'test.Unknown'}])
        self.assertEqual(self.post(draft=endpoint)['draft'], dict(TURN, minutes=5, narration='铃声响了。'))
        self.assertEqual(self.post(draft=dict(endpoint, minutes=4))['draft'], dict(TURN, minutes=4, narration='铃声响了。'))
        self.assertEqual(self.http.request.call_count, 1)
        self.assertEqual(self.context()['version'], self.version)
