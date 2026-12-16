"""Real TCP requests against disposable slots; never select a live save."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import uvicorn

from story_server import ROOT
from story_server.accounts import Accounts
from story_server.main import create_app, start
from story_server.service import bridge, story
from user_scope import UserStorage, bind


TURN = {'input': '等一会儿', 'minutes': 1, 'narration': '雨声稍歇。'}
CLIENT = ROOT / 'client' / ('story.exe' if os.name == 'nt' else 'story')
SAVE = '/api/v1/saves/' + quote('测试档')
MAIN = SAVE + '/branches/main'
SIDE = SAVE + '/branches/side'


class ScopedUser:
    features = frozenset()

    def fresh_user(self, *, bind_engine=True):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.assertFalse(root.is_relative_to(ROOT))
        self.enterContext(patch.dict(os.environ, STORY_MODE='single', STORY_DATA_DIR=str(root),
                                     STORY_SAVE_BACKEND='sqlite'))
        for key in ('STORY_TOKEN', 'STORY_ADMIN_TOKEN', 'STORY_MANAGE_TOKEN', 'STORY_AUTHOR_TOKEN',
                    'STORY_WORKSHOP_HOME', 'STORY_SWARM_PEERS', 'STORY_FEATURES', 'STORY_ALLOWED_ORIGINS'):
            os.environ.pop(key, None)
        self.accounts = self.enterContext(Accounts.open())
        self.assertEqual(self.accounts.root, root)
        session = self.accounts.local()
        self.principal = self.accounts.authenticate(session['token'])
        self.tokens = {'admin': session['token']}
        for kind in ('game', 'author', 'manage'):
            self.tokens[kind] = self.accounts.issue(self.principal, kind, 'test', session['expires_at'])['token']
        self.storage = UserStorage(self.accounts, self.principal, features=self.features)
        self.slots = root / 'users' / self.principal.user_id / 'saves'
        if bind_engine:
            self.enterContext(bind(self.storage))
            self.assertEqual(story.slot('probe'), self.slots / 'probe.sqlite')

    def bearer(self, token):
        return 'Bearer ' + self.tokens.get(token, token)

    def grant_model(self, feature, *, base_url='', api_key=''):
        from story_server import model_budget
        limits = model_budget.Limits(concurrent=8, daily_tokens=10**8, daily_micros=10**9)
        settings = model_budget.ModelSettings(model='test', base_url=base_url, api_key=api_key,
                                              max_output_tokens=65536, max_calls=4, call_micros=1, token_micros=1,
                                              **{feature: frozenset({self.principal.user_id})})
        budget = model_budget.configure(self.accounts, {'test': settings}, per_user=limits, total=limits)
        key = self.accounts.deployment_id, self.accounts.root

        def release():
            budget.stop.set()
            with model_budget._lock:
                if model_budget._registry.get(key) is budget:
                    del model_budget._registry[key]

        self.addCleanup(release)


class ListenerConfig(unittest.TestCase):
    def test_only_story_host_and_port_configure_listener(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, STORY_DATA_DIR=root, STORY_MODE='single',
                ADMIN_HOST='localhost', ADMIN_PORT='1234', clear=True), patch('uvicorn.run') as run:
            start()
            run.call_args.args[0].state.accounts.close()
            self.assertEqual((run.call_args.kwargs['host'], run.call_args.kwargs['port']), ('127.0.0.1', 8765))
            os.environ.update(STORY_HOST='localhost', STORY_PORT='2345')
            start()
            run.call_args.args[0].state.accounts.close()
            self.assertEqual((run.call_args.kwargs['host'], run.call_args.kwargs['port']), ('localhost', 2345))


class EarlyRejection(ScopedUser, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fresh_user(bind_engine=False)
        self.app = create_app()
        self.addCleanup(self.app.state.accounts.close)

    async def post(self, path, headers, receive):
        scope = {'type': 'http', 'method': 'POST', 'path': path, 'headers': [(b'connection', b'close'), *headers]}
        send = AsyncMock()
        await self.app(scope, receive, send)
        return send.await_args_list[0].args[0]['status']

    async def test_short_connection_drains_small_body_before_rejection(self):
        for path, token, status in [('/api/v1/saves/test/branches/main/author/apply', 'game', 403),
                                    ('/api/v1/saves/new', 'bad', 401), ('/api/saves/new', 'game', 404)]:
            with self.subTest(status=status):
                headers = [(b'content-length', b'2'), (b'authorization', self.bearer(token).encode())]
                receive = AsyncMock(side_effect=[{'type': 'http.request', 'body': b'{', 'more_body': True},
                                                 {'type': 'http.request', 'body': b'}'}])
                self.assertEqual(await self.post(path, headers, receive), status)
                self.assertEqual(receive.await_count, 2)

    async def test_rejection_does_not_wait_for_uploads(self):
        for headers in ([(b'content-length', b'65537')], [(b'transfer-encoding', b'chunked')],
                        [(b'content-length', b'2'), (b'expect', b'100-continue')]):
            with self.subTest(headers=headers):
                receive = AsyncMock(side_effect=AssertionError('unexpected body read'))
                self.assertEqual(await self.post('/api/v1/saves/new', headers, receive), 401)

        async with asyncio.timeout(2):
            status = await self.post('/api/v1/saves/new', [(b'content-length', b'2')], asyncio.Event().wait)
        self.assertEqual(status, 401)


class IsolatedHTTP(ScopedUser, unittest.TestCase):
    def setUp(self):
        self.fresh_user()
        self.enterContext(patch('story_server.main.DIST', ROOT / 'admin' / 'frontend'))
        self.start()

    def start(self):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        self.url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        os.environ.update(STORY_HOST='127.0.0.1', STORY_PORT=str(sock.getsockname()[1]))
        app = create_app(accounts=self.accounts, features=self.features)
        server = uvicorn.Server(uvicorn.Config(app, log_level='warning', proxy_headers=False))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True, context=Context())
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

    def call(self, path, body=None, token='game', expected=200, *, replayed=None, method=None):
        if (path == '/api/v1/saves/new' and token in ('admin', 'manage') and body
                and not {'revision', 'profile_id', 'lock_id'}.intersection(body)):
            body = dict(body, revision=self.call('/api/v1/stories', token=token)['revision'])
        return self.send_request(path, body, self.tokens.get(token, token), expected, replayed=replayed, method=method)

    def send_request(self, path, body, token, expected, *, replayed=None, method=None):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.url + path, data, {'Content-Type': 'application/json'}, method=method)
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
            if replayed is not None:
                self.assertEqual(resp.headers.get('Idempotency-Replayed'), str(replayed).lower())
            return json.loads(raw)

    def confirmed(self, branch, body):
        proof = self.call(branch + '/author/confirm', dict(body, confirm=True), 'admin')
        return dict(body, confirmation=proof['confirmation'])

    def confirmed_execution(self, branch, body):
        intent = dict(version=body['version'], execution=True, draft=body['intent'])
        trial = self.call(branch + '/assist', intent, 'admin')
        self.assertEqual(trial['status'], 'requires_execution')
        self.assertEqual(trial['quote']['model_id'], 'test')
        request = dict(trial, request_id=body['request_id'])
        proof = self.call(branch + '/turn-executions/confirm', request, 'admin')
        return dict(body, confirmation=proof['confirmation'])

    def client_env(self, *, author=False):
        env = dict(os.environ, STORY_URL=self.url, STORY_TOKEN=self.tokens['game'])
        if author:
            env['STORY_AUTHOR_TOKEN'] = self.tokens['author']
        return env

    def assert_unchanged_root(self, before):
        path = story.slot('测试档')
        with story.database(path) as db:
            self.assertEqual(list(story.tree.nodes(db)), [(0, None, 0)])
        # Previews have no client request ID. Detect even an unexpected internal receipt.
        self.assertEqual(path.read_bytes(), before)


class AdminHTTP(IsolatedHTTP):
    def test_save_timeline_permissions_and_cursor_scope(self):
        path = SAVE + '/timeline'
        for token, status in ((None, 401), ('game', 403), ('author', 403), ('manage', 404)):
            self.call(path, token=token, expected=status)
        self.call('/api/v1/saves/new', dict(name='测试档', story_id='tide'), 'manage')
        self.call(SAVE + '/control', {'who': 'harbor'}, 'admin')
        detail = self.call(SAVE, token='manage')
        self.assertEqual(detail['node_count'], 2)
        self.assertIsNone(detail['next_cursor'])
        page = self.call(path, token='admin')
        self.assertEqual(page, dict(nodes=detail['nodes'][::-1], node_count=2, next_cursor=None))
        for args in ('limit=0', 'limit=257', 'ancestor=-1', 'ancestor=bad'):
            self.call(path + '?' + args, token='manage', expected=422)
        self.call(path + '?ancestor=2', token='manage', expected=400)
        for invalid in ('', 'bad', quote('非法')):
            self.call(path + '?cursor=' + invalid, token='admin', expected=400)

        first = self.call(path + '?limit=1&ancestor=1&q=main', token='manage')
        self.assertEqual(first['nodes'], page['nodes'][:1])
        cursor = quote(first['next_cursor'], safe='')
        more = '?ancestor=1&q=main&cursor=' + cursor
        self.assertEqual(self.call(path + more, token='admin'), dict(nodes=[], node_count=2, next_cursor=None))
        for args in (more + 'x', '?ancestor=1&cursor=' + cursor, '?q=main&cursor=' + cursor,
                     '?ancestor=1&q=other&cursor=' + cursor, '?ancestor=0&q=main&cursor=' + cursor):
            self.call(path + args, token='manage', expected=400)
        self.call(SAVE + '/copy', {'target_name': 'copy'}, 'manage')
        self.call('/api/v1/saves/copy/timeline' + more, token='manage', expected=400)
        self.call(SAVE + '/tag', {'tag': 'old', 'node_id': 0}, 'manage')
        self.call(path + more, token='manage', expected=400)
        tagged = self.call(path + '?limit=1', token='manage')['next_cursor']
        self.call(SAVE + '/fork', {'branch': 'side', 'node_id': 1}, 'manage')
        self.call(path + '?cursor=' + quote(tagged, safe=''), token='manage', expected=400)
        fresh = self.call(path + '?limit=1', token='manage')['next_cursor']
        self.call(SAVE + '/control', {'who': 'city'}, 'manage')
        self.call(path + '?cursor=' + quote(fresh, safe=''), token='manage', expected=400)

    def test_create_requires_current_scoped_revision(self):
        path = '/api/v1/saves/new'
        body = dict(name='测试档', story_id='daycare')
        self.send_request(path, body, self.tokens['manage'], 400)
        self.call(path, dict(body, revision='0' * 64), 'manage', 409)
        self.assertEqual(self.call('/api/v1/saves')['saves'], [])
        revision = self.call('/api/v1/resources', token='manage')['revision']
        self.call(path, dict(body, revision=revision), 'manage')
        self.assertTrue((self.slots / '测试档.sqlite').is_file())
        self.assertEqual((self.slots / 'CURRENT').read_text(encoding='utf-8').strip(), body['name'])

    def test_unlocated_controller_and_remote_observation(self):
        detail = self.call('/api/v1/saves/new', {'name': '测试档', 'story_id': 'tide', 'control': 'harbor'}, 'admin')
        self.assertIsNotNone(detail['nodes'][0]['location'])
        city = self.call(SAVE + '/control', {'who': 'city'}, 'admin')['head_detail']
        self.assertIsNone(city['snapshot']['world']['location'])
        self.assertEqual(set(city['perceptions']['city']['sources']), {'harbor', 'terminal'})
        ctx = self.call(MAIN + '/context')
        self.assertNotIn('货币：None', ctx['text'])
        self.assertIn('默认中篇 500-800 字', ctx['narration_hint'])
        self.assertEqual(ctx['text'].count(ctx['narration_hint']), 1)
        self.assertIn('world.City', ctx['text'])

        def query(command, *args, **kwargs):
            return self.call(MAIN + '/query', {'command': command, 'args': args, **kwargs})['text']

        self.assertIn('* city', query('cast'))
        self.assertEqual(json.loads(query('player'))['id'], 'coast.civic')
        self.assertIsNone(json.loads(query('map'))['characters']['city'])
        self.assertIsNone(json.loads(query('scene', '--after', '1'))['scene'])
        draft = dict(TURN, simulation={'director_config': {}})
        self.assertTrue(json.loads(query('graph', 'preview', '--brief', draft=draft))['valid'])
        result = self.call(MAIN + '/turns', {'version': ctx['version'], 'turn': draft, 'request_id': 'city'})
        self.assertIn(TURN['narration'], result['rendered'])
        delta = self.call(MAIN + '/context?since=' + ctx['cursor'])
        self.assertEqual(delta['mode'], 'delta')
        self.assertEqual(delta['narration_hint'], ctx['narration_hint'])
        changes = json.loads(delta['text'].splitlines()[-1])['changed']['state']
        self.assertEqual(changes['local_simulation']['target'], 'world')

    def test_admin_paths_and_permissions(self):
        self.call('/api/v1/saves', token=None, expected=401)
        self.call('/api/v1/saves', token='bad', expected=401)
        for alias in self.tokens:
            self.send_request('/api/v1/saves', None, alias, 401)
        self.call('/api/v1/saves')
        self.assertIn('counts', self.call('/api/v1/overview', token='admin'))
        for path in ('resources', 'stories', 'saves', 'system/status'):
            self.call('/api/v1/' + path, token='admin')
        for path in ('/api/v1/resources', '/api/v1/system/status', '/api/v1/events'):
            self.call(path, expected=403)
        paths = self.call('/openapi.json')['paths']
        self.assertIn('/api/v1/saves/{name}/branches/{branch}/turns', paths)
        self.assertIn('/api/v1/resources', paths)
        self.assertNotIn('/api/v1/cards', paths)
        self.assertNotIn('/api/v1/worlds', paths)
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

    def test_single_mode_rejects_cross_origin_preflights(self):
        headers = {'Origin': 'http://localhost:5173', 'Access-Control-Request-Method': 'POST'}
        for path, status in (('/api/v1/auth/local', 405), ('/api/v1/cards', 404), ('/api/cards', 404)):
            with self.assertRaises(HTTPError) as err:
                urlopen(Request(self.url + path, headers=headers, method='OPTIONS'), timeout=5)
            with err.exception as response:
                self.assertEqual(response.code, status)
                if status == 405:
                    self.assertEqual(response.headers['Allow'], 'POST')
                self.assertNotIn('Access-Control-Allow-Origin', response.headers)

    def test_local_mode(self):
        self.call('/api/v1/overview', token=None, expected=401)
        session = self.call('/api/v1/auth/local', {}, token=None)
        self.call('/api/v1/overview', token=session['token'])
        self.assertEqual(self.accounts.authenticate(session['token']).user_id, self.principal.user_id)
        self.call('/api/overview', token=None, expected=404)
        foreign = Request(self.url + '/api/v1/auth/local', b'{}',
                          headers={'Origin': 'https://example.org', 'Content-Type': 'application/json'})
        with self.assertRaises(HTTPError) as err:
            urlopen(foreign, timeout=5)
        with err.exception as response:
            self.assertEqual(response.code, 403)


class AuthorHTTP(IsolatedHTTP):
    draft = {'intent': '天放晴', 'operations': [{'op': 'status', 'id': 'test', 'target': 'world', 'label': '晴朗'}]}
    submission = {'draft': draft, 'version': 'a' * 16, 'approval': 'b' * 64, 'request_id': 'weather'}

    def setUp(self):
        super().setUp()
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        self.execute = self.enterContext(patch.object(story, 'execute', side_effect=self.author))

    @staticmethod
    def author(db, path, args, *, branch, emit):
        emit('创世', args.action)
        result = dict(save=path.stem, branch=branch, node=0, step=0, version='a' * 16, extra=['保留'])
        if args.action == 'preview':
            result['approval'] = 'b' * 64
        elif args.action == 'apply':
            if args.version != result['version']:
                raise story.VersionConflict('分支已更新')
            if args.approval != 'b' * 64:
                raise ValueError('未确认此草稿')
            # A persisted response must refer to the actual head of the requested branch.
            target = dict(branch=branch, expected=db.info()['branches'][branch])
            preview = db.author_preview(args.draft, request_id='fixture-preview', **target)['result']
            applied = db.author_apply(args.draft, version=preview['version'], approval=preview['approval'],
                                      request_id='fixture-apply', **target)['result']
            result.update(version='c' * 16, node=applied['node'], step=applied['step'])
        return result

    def test_read_and_submission_contract(self):
        before = story.slot('测试档').read_bytes()
        store = self.enterContext(patch.object(story.NativeDB, 'store_receipt', autospec=True,
                                               side_effect=story.NativeDB.store_receipt))
        for action, body, limit in [('preview', {'draft': self.draft}, 20), ('history', None, 20),
                                    ('history?limit=3', None, 3), ('apply', self.submission, 20)]:
            write = action == 'apply'
            result = self.call(MAIN + '/author/' + action, body, 'author' if write else 'game')
            action = action.split('?')[0]
            self.assertEqual(result['branch'], 'main')
            self.assertEqual(result['text'], f'创世 {action}\n')
            self.assertEqual(result['extra'], ['保留'])
            self.assertEqual(result.get('approval'), 'b' * 64 if action == 'preview' else None)
            self.assertEqual(vars(self.execute.call_args.args[2]), {
                'command': 'author', 'action': action, 'draft': self.draft if body else {}, 'limit': limit,
                'version': 'a' * 16 if write else None, 'approval': 'b' * 64 if write else None,
                **({'confirmation': None} if write else {})})
            self.assertEqual(store.call_count, int(write))
            with story.database(story.slot('测试档')) as db:
                stored = dict(result, _operation='author.apply', _source_branch='main') if write else None
                self.assertEqual(db.receipt(self.submission['request_id']), stored)
            if not write:
                self.assert_unchanged_root(before)
        self.assertEqual(bridge.get_save_detail('测试档')['active_branch'], 'side')
        self.assertIsNone(story.active_name())

    def test_apply_authentication_and_query_isolation(self):
        path = MAIN + '/author/apply'
        self.call(path, self.submission, token=None, expected=401)
        self.call(path, self.submission, expected=403)
        self.call(MAIN + '/query', {'command': 'author', 'args': ['apply']}, expected=422)
        self.call(path, self.submission, 'manage', 403)
        self.call(path, self.submission, 'admin', 403)
        for token in ('game', 'manage', 'author'):
            self.call(MAIN + '/author/confirm', dict(self.submission, confirm=True), token, 403)
        self.execute.assert_not_called()
        self.call('/api/v1/overview', token='author', expected=403)
        self.call(MAIN + '/turns', self.submission, token='author', expected=403)
        self.call(path, self.submission, 'author', replayed=False)
        self.call(path, self.submission, 'game', expected=403)
        self.call(path, self.submission, 'admin', replayed=True)
        self.execute.assert_called_once()

    def test_local_confirmation_and_validation(self):
        path = MAIN + '/author/apply'
        for field in self.submission:
            body = self.submission.copy()
            del body[field]
            self.call(path, body, 'admin', 422)
        for update in ({'version': 'a' * 15}, {'approval': 'g' * 64}, {'request_id': ''}, {'action': 'preview'},
                       {'branch': 'side'}, {'draft': dict(self.draft, intent=' ')}, {'draft': dict(self.draft, operations=[])}):
            self.call(path, dict(self.submission, **update), 'admin', 422)
        self.call(MAIN + '/author/preview', self.submission, 'admin', 422)
        for limit in ('0', '101'):
            self.call(MAIN + '/author/history?limit=' + limit, token='admin', expected=422)
        self.execute.assert_not_called()
        self.call(path, dict(self.submission, approval='c' * 64), 'author', 400)
        self.call(path, dict(self.submission, version='d' * 16), 'author', 409)
        self.call(path, self.confirmed(MAIN, self.submission), 'admin', replayed=False)

    def test_replay_and_sse(self):
        path = MAIN + '/author/apply'
        req = Request(self.url + '/api/v1/events', headers={'Authorization': self.bearer('admin')})
        with urlopen(req, timeout=4) as stream:
            self.assertIn(b'ready', stream.readline())
            stream.readline()
            self.call(MAIN + '/author/preview', {'draft': self.draft})
            self.call(MAIN + '/author/history')
            self.assertFalse(select.select([stream], [], [], .1)[0])
            first = self.call(path, self.submission, 'author', replayed=False)
            self.assertIn(b'changed', stream.readline())
            stream.readline()
            self.assertEqual(self.call(path, self.submission, 'admin', replayed=True), first)
            self.assertFalse(select.select([stream], [], [], .1)[0])
        self.start()
        self.assertEqual(self.call(path, self.submission, 'admin', replayed=True), first)
        for update in ({'version': '1' * 16}, {'approval': '2' * 64}, {'draft': dict(self.draft, intent='下雨')}):
            self.call(path, dict(self.submission, **update), 'admin', 409)
        self.call(SIDE + '/author/apply', self.submission, 'admin', 409)
        self.call(MAIN + '/turns', {'request_id': 'weather', 'version': 'a' * 16, 'turn': TURN}, expected=409)
        self.assertEqual(self.execute.call_count, 3)


class FacetHTTP(IsolatedHTTP):
    def test_scoped_context_preview_and_commit(self):
        bridge.create_new_save('测试档', 'chime', switch_to=False)
        native = self.call(MAIN + '/context')
        self.assertEqual(native['evolution']['facet'], 'body')
        self.assertNotIn('钟楼', native['text'])

        def submit(ctx, action, *, ticks=0, to=None, **extra):
            actor = 'node:' + ctx['evolution']['facet']
            advance = {'clock': 'chime.Dream', 'ticks': ticks} if ticks else {'event_only': True}
            command = {'id': 'act', 'type': action, 'roles': {'actor': actor}}
            if to:
                command['params'] = {'to': to}
            draft = {'input': 'PRIVATE', 'narration': 'PRIVATE', 'advance': advance, 'actions': [command], **extra}
            if 'minutes' in draft:
                del draft['advance']
            preview = self.call(MAIN + '/query', {'command': 'graph', 'args': ['preview', '--brief'],
                                                   'draft': draft, 'structured': True})['data']
            committed = self.call(MAIN + '/turns', {'version': ctx['version'], 'turn': draft, 'request_id': action})
            self.assertEqual(committed['evolution_report'], preview['evolution_report'])
            self.assertEqual(committed['evolution'], preview['evolution'])
            self.assertNotIn('PRIVATE', committed['rendered'])
            return self.call(MAIN + '/context?since=' + ctx['cursor'])

        asleep = submit(native, 'chime.Sleep')
        self.assertEqual(asleep['mode'], 'full')
        self.assertIn('车站', asleep['text'])
        self.assertNotIn('卧室', asleep['text'])
        self.assertNotIn('PRIVATE', asleep['text'])
        tower = submit(asleep, 'chime.Walk', ticks=5, to='node:tower', narration='登上钟楼。')
        self.assertEqual(tower['evolution']['position'], 'node:tower')
        retry = self.call(MAIN + '/context?regenerate=true')
        self.assertEqual(retry['evolution'], asleep['evolution'])
        self.assertNotIn('卧室', retry['text'])
        ring = submit(tower, 'chime.Ring', ticks=1, narration='铃响。')
        self.assertNotIn('收音机', ring['text'])
        stop = submit(ring, 'wait', ticks=20, actions=[])
        self.assertEqual(stop['mode'], 'delta')
        self.assertEqual(stop['evolution']['clocks'], {'chime.Dream': 8})
        self.assertIn('潮水', stop['text'])
        awake = submit(stop, 'chime.Wake')
        self.assertEqual(awake['mode'], 'full')
        self.assertIn('卧室', awake['text'])
        for hidden in ('钟楼', '潮水', 'PRIVATE', 'chime.Dream'):
            self.assertNotIn(hidden, awake['text'])
        self.assertEqual(awake['evolution']['inbox'], [])
        heard = submit(awake, 'listen', minutes=10, actions=[])
        self.assertEqual(heard['evolution']['clocks'], {'chime.Real': 2})
        message, = heard['evolution']['inbox']
        self.assertEqual(set(message), {'type', 'message', 'at'})
        self.assertIn('收音机', message['message'])
        for hidden in ('钟楼', 'chime.Radio', 'sleeper', 'chime.Dream'):
            self.assertNotIn(hidden, heard['text'])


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
        self.assertEqual(json.loads(brief['text']), {'valid': True, 'version': ctx['version'], 'outcomes': []})
        saved = self.call(MAIN + '/turns', {'version': ctx['version'], 'turn': TURN, 'request_id': 'sample'})
        self.assertEqual(saved['outcomes'], [])
        self.assertIn(TURN['narration'], self.call(MAIN + since)['text'])
        self.assertEqual(self.call(MAIN + since + ':' + ctx['version'])['mode'], 'full')
        delta = self.call(MAIN + since + ':' + saved['version'])
        self.assertEqual(delta['mode'], 'delta')
        self.assertEqual(delta['version'], saved['version'])
        self.assertEqual(json.loads(delta['text'].splitlines()[-1])['changed']['state']['step'], 1)
        self.assertNotIn(TURN['narration'], delta['text'])
        self.assertIn(TURN['narration'], self.call(MAIN + '/context')['text'])

    def test_outcomes_follow_selected_line_and_stay_out_of_player_views(self):
        def query(*args, path=MAIN, **body):
            return json.loads(self.call(path + '/query', {'command': 'graph', 'args': args, **body})['text'])

        ctx = self.call(MAIN + '/context')
        self.assertNotIn('outcomes', ctx)
        self.assertNotIn('"rewrites"', ctx['text'])
        action = {'id': 'herbs', 'type': 'economy.Pay',
                  'roles': {'actor': 'character:traveler', 'recipient': 'character:keeper'},
                  'expected_generations': {'actor': 1},
                  'params': {'amount': 1, 'reason': '仅供核对的药费'}}
        draft = dict(TURN, actions=[action, dict(action, id='tea')])
        stale = dict(action, expected_generations={'actor': 2})
        self.call(MAIN + '/query', {'command': 'graph', 'args': ['preview'],
                                     'draft': dict(TURN, actions=[stale])}, expected=400)
        preview = query('preview', draft=draft)
        results = preview['outcomes']
        self.assertEqual(results[0]['generations'], {'actor': 1, 'recipient': 1})
        self.assertEqual([r['id'] for r in results], ['herbs', 'tea'])
        self.assertEqual(query('preview', '--brief', draft=draft)['outcomes'], results)
        self.assertEqual(query('outcomes'), [])
        req = {'version': ctx['version'], 'request_id': 'first', 'turn': draft}
        first = self.call(MAIN + '/turns', req)
        self.assertEqual(first['outcomes'], results)
        self.assertEqual(self.call(MAIN + '/turns', req), first)
        self.assertNotIn(action['params']['reason'], first['rendered'])
        self.assertNotIn(action['params']['reason'], first['text'])
        for suffix in ('', '?since=' + ctx['cursor'], '?mode=turn&since=' + ctx['cursor']):
            text = self.call(MAIN + '/context' + suffix)['text']
            for private in ('"rewrites"', '"outcomes"', '"generations"', '"expected_generations"', action['params']['reason']):
                self.assertNotIn(private, text)
        detail = self.call(SAVE, token='admin')['head_detail']
        self.assertEqual(detail['snapshot']['generations']['character:keeper'], 1)
        self.assertEqual(detail['snapshot']['turn']['outcomes'], results)
        for key in ('perceptions', 'panel', 'narration_plain'):
            self.assertNotIn(action['params']['reason'], json.dumps(detail[key], ensure_ascii=False))

        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        external = dict(action, roles={'actor': 'character:traveler', 'recipient': 'external'})
        second = self.call(MAIN + '/turns', {'version': first['version'], 'request_id': 'second',
                                             'turn': dict(TURN, actions=[external])})
        original = [dict(row, node=first['node'], step=1) for row in reversed(results)]
        latest = dict(second['outcomes'][0], node=second['node'], step=2)
        self.assertEqual(latest['generations'], {'actor': 1})
        with (
            # Outcome history needs only one native path, never the full world or private view.
            patch.object(story.tree, 'load', side_effect=AssertionError('full snapshot read')),
            patch.object(story.tree.blocks.View, 'full', side_effect=AssertionError('full snapshot read')),
            patch.object(story.tree, 'reader', side_effect=AssertionError('private view read')),
            patch.object(story.NativeDB, 'read', autospec=True, side_effect=story.NativeDB.read) as read,
        ):
            self.assertEqual(query('outcomes', '--limit', '1'), [latest])
            self.assertEqual(read.call_count, 1)
            self.assertEqual(query('outcomes', '--ref', 'character:keeper', '--limit', '1'), original[:1])
            self.assertEqual(query('outcomes', '--ref', 'character:keeper', '--generation', '1'), original)
            self.assertEqual(query('outcomes', '--ref', 'character:keeper', '--generation', '2'), [])
            self.assertEqual(query('outcomes', '--ref', 'external'), [latest])
            self.assertEqual(query('outcomes', '--ref', 'external', '--generation', '1'), [])
            self.assertEqual(query('outcomes', '--role', 'actor', '--ref', 'character:keeper'), [])
            self.assertEqual(query('outcomes', '--type', latest['type'], '--id', 'herbs'), [latest, original[1]])
            self.assertEqual(query('outcomes', path=SIDE), original)
            self.assertEqual(query('--node', str(first['node']), 'outcomes'), original)
            self.assertEqual(query('--step', '0', 'outcomes'), [])
            self.assertTrue(all(call.args[2:] == ('turn', 'outcomes') for call in read.call_args_list))
        historical = self.call(SAVE + '/nodes/' + str(first['node']), token='admin')
        self.assertEqual(historical['snapshot']['turn']['outcomes'], results)
        self.assertEqual(self.call(MAIN + '/context')['version'], second['version'])

    def test_graph_query_boundaries(self):
        for args in (['outcomes', '--limit', '0'], ['outcomes', '--limit', '101'], ['parts'],
                     ['outcomes', '--generation', '1'], ['outcomes', '--ref', '', '--generation', '1'],
                     ['outcomes', '--ref', 'character:keeper', '--generation', '0'],
                     ['outcomes', '--ref', 'character:keeper', '--generation', '-1'],
                     ['outcomes', '--ref', 'character:keeper', '--generation', '1.5'],
                     ['--slot', '测试档', 'outcomes'], ['outcomes', '--as', 'keeper']):
            self.call(MAIN + '/query', {'command': 'graph', 'args': args}, expected=400)
        for args in (['parts', 'character:keeper'], ['outcomes']):
            self.call(MAIN + '/query', {'command': 'graph', 'args': args, 'draft': TURN}, expected=400)
        resp = self.call(MAIN + '/query', {'command': 'graph', 'args': ['--step', '0', 'parts', 'character:keeper']})
        self.assertEqual(json.loads(resp['text']), [])

    def test_concurrency_and_persistent_receipts(self):
        requests = ('a', 'b')
        with story.database(story.slot('测试档')) as db:
            for key in requests:
                self.assertIsNone(db.receipt(key))
        ctx = self.call(MAIN + '/context')
        data = {'version': ctx['version'], 'request_id': 'a', 'turn': TURN}
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda i: self.call(MAIN + '/turns', dict(data, request_id=i),
                                                        expected=None), requests))
        self.assertEqual(sorted(results), [200, 409])
        data['request_id'] = requests[results.index(200)]
        with story.database(story.slot('测试档')) as db:
            saved = db.receipt(data['request_id'])
            self.assertEqual(saved.pop('_operation'), 'turns')
            self.assertEqual(saved.pop('_source_branch'), 'main')
            self.assertIsNone(db.receipt(requests[results.index(409)]))
        self.assertEqual(self.call(MAIN + '/turns', data, replayed=True), saved)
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

    @unittest.skipUnless(CLIENT.is_file(), 'build Go client first')
    def test_client_agent_director_round_trip(self):
        def client(*args, draft=None):
            return json.loads(subprocess.check_output([CLIENT, '--url', self.url, '--save', '测试档',
                '--branch', 'main', *args], encoding='utf-8', input=json.dumps(draft), env=self.client_env()))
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

    def test_turn_view_is_authoritative_and_replayable(self):
        ctx = self.call(MAIN + '/context')
        body = {'command': 'views', 'args': ['describe', 'ui.Turn']}
        self.assertIn('story.Traveler', json.loads(self.call(MAIN + '/query', body)['text'])['dependencies'])
        draft = dict(TURN, narration=[{'type': 'narrative.Dialogue', 'speaker': 'keeper', 'text': '进来吧。'},
                                      {'type': 'narrative.Event', 'payment': 0},
                                      {'type': 'story.Incantation', 'text': '雨停。'}],
                     payments=[{'from': 'traveler', 'to': 'keeper', 'amount': 3, 'reason': '草药'}])
        preview = self.call(MAIN + '/query', {'command': 'graph', 'args': ['preview'], 'draft': draft})
        req = {'version': ctx['version'], 'turn': draft, 'request_id': 'turn-view'}
        saved = self.call(MAIN + '/turns', req)
        rendered = saved['rendered']
        self.assertEqual(json.loads(preview['text'])['rendered'], rendered)
        self.assertEqual(self.call(MAIN + '/turns', req), saved)
        self.assertEqual(self.call(MAIN + '/query', {'command': 'show'})['text'].split('\n', 1)[1], rendered + '\n')
        self.assertIn('> **安娜**：进来吧。', rendered)
        self.assertIn('余额 9 金币', rendered)
        self.assertIn('*雨停。*', rendered)
        self.assertNotIn('尚未决定', rendered)

    def test_events_and_changed_configuration(self):
        req = Request(self.url + '/api/v1/events', headers={'Authorization': self.bearer('admin')})
        with urlopen(req, timeout=4) as stream:
            self.assertIn(b'ready', stream.readline())
            stream.readline()
            ctx = self.call(MAIN + '/context')
            body = {'version': ctx['version'], 'turn': TURN, 'request_id': 'event'}
            saved = self.call(MAIN + '/turns', body)
            self.assertIn(b'changed', stream.readline())
        with patch.object(bridge.setting, 'lore', side_effect=AssertionError('world book must be frozen')):
            self.call(MAIN + '/turns', dict(body, version=saved['version'], request_id='change'))
            self.call(MAIN + '/turns', dict(body, version=saved['version'], request_id='stale'), expected=409)

    @unittest.skipUnless(CLIENT.is_file(), 'build Go client first')
    def test_native_client(self):
        def client(*args, stdin=''):
            return subprocess.check_output([CLIENT, '--url', self.url, '--save', '测试档',
                                            '--branch', 'main', '--json', *args], encoding='utf-8', input=stdin,
                                           env=self.client_env())
        ctx = json.loads(client('context', '测试'))
        self.assertEqual(ctx['step'], 0)
        command = [CLIENT, '--url', self.url, '--save', '测试档', '--branch', 'main']
        text = subprocess.check_output([*command, 'context'], encoding='utf-8', env=self.client_env())
        self.assertEqual(text.count('【正文篇幅】'), 1)
        self.assertIn(ctx['narration_hint'], text)
        short = subprocess.check_output([*command, '--length', 'short', 'context'], encoding='utf-8', env=self.client_env())
        self.assertEqual(short.count('【正文篇幅】'), 1)
        self.assertIn('短篇 200-400 字', short)
        self.assertIn('text', json.loads(client('scene')))
        result = json.loads(client('commit', ctx['version'], stdin=json.dumps(TURN)))
        self.assertEqual(result['step'], 1)
        self.assertEqual(result['outcomes'], [])
        for args in (['--node', '0', 'parts', 'character:keeper'], ['outcomes', '--ref', 'character:keeper']):
            self.assertEqual(json.loads(json.loads(client('graph', *args))['text']), [])
        delta = json.loads(client('context', '--since', ctx['cursor'] + ':' + result['version']))
        self.assertEqual(delta['mode'], 'delta')
        self.assertNotIn(TURN['narration'], delta['text'])
        path = self.slots / 'turn.json'
        payment = {'from': 'traveler', 'to': 'keeper', 'amount': 1, 'reason': '药费'}
        path.write_text(json.dumps(dict(TURN, payments=[payment])), encoding='utf-8')
        brief = json.loads(json.loads(client('graph', 'preview', '--brief', '--file', path))['text'])
        self.assertEqual(brief['version'], delta['version'])
        rendered = subprocess.check_output([CLIENT, '--url', self.url, '--save', '测试档',
            '--branch', 'main', '--render', 'commit', brief['version'], path], encoding='utf-8', env=self.client_env())
        self.assertIn(TURN['narration'], rendered)
        self.assertTrue(rendered.startswith('**旅人手记**'))
        self.assertEqual(rendered.count(TURN['narration']), 1)
        lookup = ['graph', 'outcomes', '--ref', 'character:keeper', '--generation']
        row, = json.loads(json.loads(client(*lookup, '1'))['text'])
        self.assertEqual(row['generations']['recipient'], 1)
        self.assertEqual(json.loads(json.loads(client(*lookup, '2'))['text']), [])
        self.assertEqual(json.loads(client('context'))['step'], 2)
