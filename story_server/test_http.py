"""Real TCP requests against disposable slots; never select a live save."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import uvicorn

from story_server import ROOT
from story_server.main import create_app, start
from story_server.service import bridge, story


TURN = {'input': '等一会儿', 'minutes': 1, 'narration': '雨声稍歇。'}
SAVE = '/api/v1/saves/' + quote('测试档')
MAIN = SAVE + '/branches/main'
SIDE = SAVE + '/branches/side'


class ListenerConfig(unittest.TestCase):
    def test_only_story_host_and_port_configure_listener(self):
        with patch.dict(os.environ, ADMIN_HOST='localhost', ADMIN_PORT='1234', clear=True), patch('uvicorn.run') as run:
            start()
            self.assertEqual((run.call_args.kwargs['host'], run.call_args.kwargs['port']), ('127.0.0.1', 8765))
            os.environ.update(STORY_HOST='localhost', STORY_PORT='2345')
            start()
            self.assertEqual((run.call_args.kwargs['host'], run.call_args.kwargs['port']), ('localhost', 2345))


class IsolatedHTTP(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(story, SLOTS=tmp, ACTIVE=tmp / 'CURRENT'))
        self.enterContext(patch('story_server.main.DIST', ROOT / 'admin' / 'frontend'))
        self.enterContext(patch.dict(os.environ, STORY_TOKEN='game', STORY_ADMIN_TOKEN='admin'))
        self.start()

    def start(self):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        self.url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level='warning'))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()

        def stop():
            server.should_exit = True
            thread.join(timeout=3)
            sock.close()

        self.addCleanup(stop)
        for _ in range(200):
            if server.started:
                return
            time.sleep(.01)
        self.fail('server did not start')

    def call(self, path, body=None, token='game', expected=200):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.url + path, data, {'Content-Type': 'application/json'})
        if token is not None:
            req.add_header('Authorization', 'Bearer ' + token)
        try:
            resp = urlopen(req, timeout=5)
        except HTTPError as exc:
            resp = exc
        with resp:
            raw = resp.read()
            if expected is None:
                return resp.status
            self.assertEqual(resp.status, expected, raw[:200])
            return json.loads(raw)


class AdminHTTP(IsolatedHTTP):
    def test_admin_paths_and_permissions(self):
        self.call('/api/v1/saves', token=None, expected=401)
        self.call('/api/v1/saves', token='bad', expected=401)
        self.call('/api/v1/saves')
        self.assertIn('counts', self.call('/api/v1/overview', token='admin'))
        for path in ('cards?kind=character', 'cards?kind=preset', 'worlds', 'stories', 'saves', 'system/status'):
            self.call('/api/v1/' + path, token='admin')
        for path in ('/api/v1/cards', '/api/v1/system/status', '/api/v1/events'):
            self.call(path, expected=403)
        paths = self.call('/openapi.json')['paths']
        self.assertIn('/api/v1/saves/{name}/branches/{branch}/turns', paths)
        self.assertIn('/api/v1/worlds', paths)
        self.assertTrue(all(path.startswith('/api/v1/') for path in paths))

    def test_spa_never_serves_old_api_paths(self):
        for path in ('/', '/saves/example'):
            with urlopen(self.url + path, timeout=5) as page:
                self.assertIn('多世界故事档案管理台', page.read().decode())
        for token in (None, 'bad', 'game', 'admin'):
            for path in ('/api', '/api/', '/api/cards', '/api/saves', '/api/v2/saves'):
                self.call(path, token=token, expected=404)
            self.call('/api/saves/new', {}, token=token, expected=404)
        self.call('/api/v1/missing', token='admin', expected=404)

    def test_cors_preflight_only_for_versioned_api(self):
        headers = {'Origin': 'http://localhost:5173', 'Access-Control-Request-Method': 'POST'}
        with urlopen(Request(self.url + '/api/v1/cards', headers=headers, method='OPTIONS'), timeout=5) as response:
            self.assertEqual(response.headers['Access-Control-Allow-Origin'], headers['Origin'])
        with self.assertRaises(HTTPError) as err:
            urlopen(Request(self.url + '/api/cards', headers=headers, method='OPTIONS'), timeout=5)
        with err.exception as response:
            self.assertEqual(response.code, 404)

    def test_local_mode(self):
        with patch.dict(os.environ, STORY_TOKEN='', STORY_ADMIN_TOKEN=''):
            self.start()
        self.call('/api/v1/overview', token=None)
        self.call('/api/overview', token=None, expected=404)
        foreign = Request(self.url + '/api/v1/overview', headers={'Origin': 'https://example.org'})
        with self.assertRaises(HTTPError) as err:
            urlopen(foreign, timeout=5)
        with err.exception as response:
            self.assertEqual(response.code, 403)


class StoryHTTP(IsolatedHTTP):
    def setUp(self):
        super().setUp()
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)

    def test_context_cursor_and_preview(self):
        ctx = self.call(MAIN + '/context')
        self.assertEqual(ctx['mode'], 'full')
        since = '/context?since=' + ctx['cursor']
        self.assertEqual(self.call(MAIN + since + '&mode=turn')['mode'], 'turn')
        self.assertEqual(self.call(MAIN + '/context?mode=delta')['mode'], 'full')
        self.call(MAIN + '/context?mode=missing', expected=422)
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        self.assertEqual(self.call(SIDE + since)['mode'], 'full')
        brief = self.call(MAIN + '/query', {'command': 'graph', 'args': ['preview', '--brief'], 'draft': TURN})
        self.assertEqual(json.loads(brief['text']), {'valid': True, 'version': ctx['version']})
        saved = self.call(MAIN + '/turns', {'version': ctx['version'], 'turn': TURN, 'request_id': 'sample'})
        self.assertIn(TURN['narration'], self.call(MAIN + since)['text'])
        self.assertEqual(self.call(MAIN + since + ':' + ctx['version'])['mode'], 'full')
        delta = self.call(MAIN + since + ':' + saved['version'])
        self.assertEqual(delta['mode'], 'delta')
        self.assertEqual(delta['version'], saved['version'])
        self.assertEqual(json.loads(delta['text'].splitlines()[-1])['changed']['state']['step'], 1)
        self.assertNotIn(TURN['narration'], delta['text'])
        self.assertIn(TURN['narration'], self.call(MAIN + '/context')['text'])

    def test_concurrency_and_persistent_receipts(self):
        with story.database(story.slot('测试档')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM turn_receipts').fetchone()[0], 0)
        ctx = self.call(MAIN + '/context')
        data = {'version': ctx['version'], 'request_id': 'a', 'turn': TURN}
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda i: self.call(MAIN + '/turns', dict(data, request_id=i),
                                                        expected=None), ('a', 'b')))
        self.assertEqual(sorted(results), [200, 409])
        data['request_id'] = 'ab'[results.index(200)]
        saved = self.call(MAIN + '/turns', data)
        self.assertEqual(saved['step'], 1)
        self.start()  # a different service instance, no in-memory request cache
        self.assertEqual(saved, self.call(MAIN + '/turns', data))
        self.call(MAIN + '/turns', dict(data, turn=dict(TURN, minutes=2)), expected=409)
        self.call(SAVE + '/undo', {}, token='admin')
        self.call(MAIN + '/turns', dict(data, request_id='new'), expected=409)
        self.assertEqual(self.call(MAIN + '/context')['node'], 0)

    def test_independent_branch_and_regeneration(self):
        ctx = self.call(MAIN + '/context')
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        alt = self.call(SIDE + '/context')
        def submit(path, version, key, **kwargs):
            return self.call(path + '/turns', dict(version=version, request_id=key, turn=TURN, **kwargs))
        main = submit(MAIN, ctx['version'], 'main')
        other = submit(SIDE, alt['version'], 'side')
        self.assertNotEqual(main['node'], other['node'])
        retry = self.call(MAIN + '/context?regenerate=true')
        self.assertEqual(retry['node'], 0)
        regenerated = submit(MAIN, retry['version'], 'retry', regenerate='rewrite')
        self.assertEqual(regenerated['branch'], 'rewrite')
        self.assertEqual(self.call(MAIN + '/context')['node'], main['node'])
        self.assertEqual(bridge.get_save_detail('测试档')['active_branch'], 'side')
        self.assertIsNone(story.active_name())

    def test_validation_and_queries(self):
        self.call(SIDE + '/context', expected=404)
        ctx = self.call(MAIN + '/context')
        data = {'version': ctx['version'], 'turn': dict(TURN, minutes=-1), 'request_id': 'draft'}
        self.call(MAIN + '/turns', data, expected=400)
        for cmd, args in [('map', []), ('scene', ['--as', 'keeper']), ('graph', ['memories']),
                          ('show', ['--json']), ('history', []), ('branches', [])]:
            self.call(MAIN + '/query', {'command': cmd, 'args': args})
        for args in (['--help'], ['wrong-slot'], ['--step', 'xx']):
            self.call(MAIN + '/query', {'command': 'scene', 'args': args}, expected=400)
        self.call(MAIN + '/query', {'command': 'undo'}, expected=422)
        self.call(MAIN + '/query', {'command': 'graph', 'args': ['preview'], 'draft': TURN})
        self.assertEqual(self.call(MAIN + '/context')['version'], ctx['version'])
        self.call(MAIN + '/turns', dict(data, turn=TURN))

    def test_types_query(self):
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        ctx = self.call(MAIN + '/context')
        self.call(MAIN + '/turns', {'version': ctx['version'], 'request_id': 'one', 'turn': TURN})
        before = self.call(MAIN + '/context')
        key = 'std.Percentage'
        body = {'command': 'types', 'args': ['--step', '1', 'describe', key]}
        detail = json.loads(self.call(MAIN + '/query', body)['text'])
        self.assertEqual(detail['id'], key)
        self.assertEqual(detail['kind'], 'type')
        self.call(SIDE + '/query', body, expected=400)
        for args in (['--slot', '测试档', 'list'], ['--node', '0', '--step', '0', 'list'],
                     ['describe'], ['usages', 'missing'], ['list', key], ['preview']):
            self.call(MAIN + '/query', dict(body, args=args), expected=400)
        self.call(MAIN + '/query', dict(body, draft=TURN), expected=400)
        self.assertEqual(self.call(MAIN + '/context'), before)
        self.assertIsNone(story.active_name())

    def cue_director(self):
        candidate = {'type': 'director_candidate', 'candidate_id': 'news', 'subgraph_root_id': 'scene:porch',
                     'role': 'daily', 'next_eval_minute': 2, 'reason': '药铺的营业消息'}
        cue = {'event_id': 'cue', 'event_type': 'observation', 'projections_spec': [candidate]}
        return self.call(MAIN + '/turns', {'request_id': 'cue', 'version': self.call(MAIN + '/context')['version'],
                                         'turn': dict(TURN, simulation={'events': [cue]})})

    def test_director_rejects_unmatched_replies_and_defers_when_missing(self):
        start = self.cue_director()
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        def preview(path, draft, *extra):
            return json.loads(self.call(path + '/query', {'command': 'graph', 'args': ['preview', '--director', *extra],
                                                          'draft': draft})['text'])
        query = {'input': TURN['input'], 'minutes': 1}
        plan = preview(MAIN, query)
        self.assertEqual(plan, preview(MAIN, query))
        self.assertEqual(plan['version'], start['version'])
        job = plan['simulation']['director']['requests'][0]
        self.assertEqual(preview(MAIN, query, '--brief')['simulation']['director']['requests'], [job])
        self.assertEqual(job['controlled_id'], 'traveler')
        self.assertEqual(job['candidate']['candidate_id'], 'news')
        reply = dict(TURN, simulation={'director_replies': {job['task_id']: None}})
        for path, draft in [(SIDE, reply), (MAIN, dict(reply, minutes=2)), (MAIN, dict(reply, input='不同动作'))]:
            self.call(path + '/turns', {'request_id': 'invalid', 'version': self.call(path + '/context')['version'],
                                        'turn': draft}, expected=400)
        self.assertEqual(self.call(MAIN + '/context')['version'], start['version'])
        pending = self.call(MAIN + '/turns', {'request_id': 'pending', 'version': start['version'], 'turn': TURN})
        self.assertEqual(pending['simulation']['director'], {'beats_attempted': 0, 'deferred': ['news']})
        self.assertTrue(preview(MAIN, query)['simulation']['director']['requests'])
        retry = preview(MAIN, query, '--regenerate')
        retry_key = retry['simulation']['director']['requests'][0]['task_id']
        self.assertNotEqual(retry_key, job['task_id'])
        skipped = self.call(MAIN + '/turns', {'request_id': 'rewrite', 'version': retry['version'],
            'regenerate': 'rewrite', 'turn': dict(TURN, simulation={'director_replies': {retry_key: None}})})
        self.assertEqual(skipped['simulation']['director']['skipped'], ['news'])

    @unittest.skipUnless((ROOT / 'client/story').is_file(), 'build Go client first')
    def test_client_agent_director_round_trip(self):
        def client(*args, draft=None):
            return json.loads(subprocess.check_output([ROOT / 'client/story', '--url', self.url, '--save', '测试档',
                '--branch', 'main', *args], text=True, input=json.dumps(draft)))
        setup = self.cue_director()
        plan = client('graph', 'preview', '--director', draft={'input': TURN['input'], 'minutes': 1})
        self.assertEqual(plan['version'], setup['version'])
        job = plan['simulation']['director']['requests'][0]
        def answer(actors):
            proposal = {'events': [{'event_id': 'notice', 'actor_ids': actors, 'facts': {'summary': '店主贴出通知'}}]}
            return dict(TURN, simulation={'director_replies': {job['task_id']: proposal}})
        rejected = client('graph', 'preview', draft=answer(['traveler']))
        self.assertEqual(rejected['simulation']['director']['discarded'], ['news'])
        draft = answer(['keeper'])
        check = client('graph', 'preview', draft=draft)
        self.assertEqual(check['simulation']['director']['accepted'], ['news'])
        self.assertIsNone(client('graph', 'simulation', '--event', 'notice'))
        args = ('--json', '--request-id', 'agent-turn', 'commit', plan['version'])
        committed = client(*args, draft=draft)
        self.assertEqual(client(*args, draft=draft), committed)
        self.assertEqual(committed['simulation']['director'], check['simulation']['director'])
        cause = client('graph', 'simulation', '--event', 'notice')
        self.assertEqual(cause['recorded_at'], committed['node'])
        self.assertEqual(cause['valid_time'], 2)
        self.assertNotIn('requests', client('graph', 'preview', '--director', draft=TURN)['simulation']['director'])

    def test_events_and_changed_configuration(self):
        req = Request(self.url + '/api/v1/events', headers={'Authorization': 'Bearer admin'})
        with urlopen(req, timeout=4) as stream:
            self.assertIn(b'ready', stream.readline())
            stream.readline()
            ctx = self.call(MAIN + '/context')
            body = {'version': ctx['version'], 'turn': TURN, 'request_id': 'event'}
            saved = self.call(MAIN + '/turns', body)
            self.assertIn(b'changed', stream.readline())
        with patch.object(bridge.setting, 'lore', return_value=[]):
            self.call(MAIN + '/turns', dict(body, version=saved['version'], request_id='change'), expected=409)

    @unittest.skipUnless((ROOT / 'client/story').is_file(), 'build Go client first')
    def test_native_client(self):
        def client(*args, stdin=''):
            return subprocess.check_output([ROOT / 'client/story', '--url', self.url, '--save', '测试档',
                                            '--branch', 'main', '--json', *args], text=True, input=stdin)
        ctx = json.loads(client('context', '测试'))
        self.assertEqual(ctx['step'], 0)
        self.assertIn('text', json.loads(client('scene')))
        result = json.loads(client('commit', ctx['version'], stdin=json.dumps(TURN)))
        self.assertEqual(result['step'], 1)
        delta = json.loads(client('context', '--since', ctx['cursor'] + ':' + result['version']))
        self.assertEqual(delta['mode'], 'delta')
        self.assertNotIn(TURN['narration'], delta['text'])
        path = story.SLOTS / 'turn.json'
        path.write_text(json.dumps(TURN), encoding='utf-8')
        brief = json.loads(json.loads(client('graph', 'preview', '--brief', '--file', path))['text'])
        self.assertEqual(brief['version'], delta['version'])
        rendered = subprocess.check_output([ROOT / 'client/story', '--url', self.url, '--save', '测试档',
            '--branch', 'main', '--render', 'commit', brief['version'], path], text=True)
        self.assertIn(TURN['narration'], rendered)
        self.assertIn('**当前状态**', rendered)
        self.assertEqual(json.loads(client('context'))['step'], 2)
