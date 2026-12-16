"""End-to-end account boundaries. No real slots, model requests or external identities."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from . import service
from .access import policy_for
from .accounts import Accounts
from .main import create_app


PASSWORD = 'Temporary phrase only 321'
SLOT = '/saves/rain'
BRANCH = SLOT + '/branches/main'
TURN = {'input': '等一会儿', 'minutes': 1, 'narration': '雨声稍歇。'}
DRAFT = {'intent': '天气放晴', 'operations': [{'op': 'status', 'id': 'test', 'target': 'world', 'label': '晴朗'}]}


class API(unittest.TestCase):
    mode = 'multi'

    def setUp(self):
        root = str(Path(self.enterContext(TemporaryDirectory())).resolve())
        self.enterContext(patch.dict(os.environ, STORY_MODE=self.mode, STORY_DATA_DIR=root,
                                     STORY_ADMIN_TOKEN='', STORY_ALLOWED_ORIGINS='', STORY_OPEN_SIGNUP='0'))
        if self.mode == 'multi':
            Accounts.initialize(password=PASSWORD)
        self.accounts = self.enterContext(Accounts.open())
        app = create_app(accounts=self.accounts, features=())
        self.client = self.enterContext(TestClient(app, base_url='http://127.0.0.1:8765', client=('127.0.0.1', 5134)))
        self.admin = self.login()

    def api(self, method, path, token=None, body=None, status=200, **headers):
        if token:
            headers['Authorization'] = 'Bearer ' + token
        result = self.client.request(method, '/api/v1' + path, json=body, headers=headers)
        self.assertEqual(result.status_code, status, (method, path, result.status_code, result.text[:150]))
        self.assertEqual(result.headers.get('Cache-Control'), 'no-store')
        return result.json()

    def login(self):
        if self.mode == 'single':
            return self.api('POST', '/auth/local', body={'cli': True})['token']
        return self.api('POST', '/auth/login', body={'login': 'admin', 'password': PASSWORD})['token']

    def invite(self, login):
        invite = self.api('POST', '/admin/users', self.admin, {'login': login})
        body = {'code': invite['code'], 'password': PASSWORD}
        user = self.api('POST', '/auth/activate', body=body)['token']
        return user

    def token(self, session, kind):
        body = dict(kind=kind, label='test', expires_at=int(time.time()) + 300, confirm=True, password=PASSWORD)
        return self.api('POST', '/me/tokens', session, body)

    def new(self, session):
        revision = self.api('GET', '/stories', session)['revision']
        self.api('POST', '/saves/new', session, dict(name='rain', story_id='old-town', revision=revision))
        return self.api('GET', BRANCH + '/context', session)['version']


class MultiUser(API):
    def test_interleaved_same_name_and_receipt(self):
        users = [self.invite(name) for name in ('alice', 'bob')]
        with ThreadPoolExecutor(2) as threads:
            versions = list(threads.map(self.new, users))
            data = [dict(turn=dict(TURN, narration=text), request_id='same', version=version)
                    for text, version in zip(('甲的雨。', '乙的雨。'), versions)]

            def submit(i):
                return self.api('POST', BRANCH + '/turns', users[i], data[i])

            results = list(threads.map(submit, range(2)))
            for i, result in enumerate(results):
                self.assertIn(data[i]['turn']['narration'], result['rendered'])
                self.assertEqual(result, submit(i))
                self.api('POST', BRANCH + '/turns', users[i], data[1 - i], 409)
        timeline = SLOT + '/timeline'
        page = self.api('GET', timeline + '?limit=1', users[0])
        self.assertEqual(page['nodes'][0]['narration_preview'], '甲的雨。')
        self.api('GET', timeline + '?cursor=' + page['next_cursor'], users[1], status=400)
        self.api('GET', SLOT, self.admin, status=404)
        self.api('DELETE', SLOT, users[0])
        self.assertEqual(submit(1), results[1])
        self.assertFalse(self.api('GET', '/saves', users[0])['saves'])
        self.assertEqual(self.api('GET', '/saves', users[1])['active_slot'], 'rain')

    def test_token_matrix_and_disable(self):
        user = self.invite('player')
        uid = self.api('GET', '/me', user)['user_id']
        self.api('POST', '/auth/local', body={}, status=403)
        self.api('GET', '/saves', status=401)
        self.api('GET', '/admin/users', user, status=403)
        self.api('GET', '/system/status', user, status=403)
        self.new(user)
        tokens = {kind: self.token(user, kind)['token'] for kind in ('game', 'manage', 'author')}
        for kind, token in tokens.items():
            self.assertEqual(self.api('GET', '/me', token)['credential_kind'], kind)
            self.api('GET', '/me/tokens', token, status=403)
            self.api('GET', BRANCH + '/context', token, status=200 if kind == 'game' else 403)
            self.api('GET', SLOT, token, status=200 if kind == 'manage' else 403)
            self.api('GET', SLOT + '/timeline', token, status=200 if kind == 'manage' else 403)
            self.api('GET', BRANCH + '/author/history', token, status=403 if kind == 'manage' else 200)
        for status in ('disabled', 'active'):
            self.api('PATCH', '/admin/users/' + uid, self.admin, dict(status=status))
            for token in [user, *tokens.values()]:
                self.api('GET', '/me', token, status=401)

    def test_revoke_between_staging_and_commit(self):
        user = self.invite('writer')
        version = self.new(user)
        issued = self.token(user, 'game')
        staged, resume = Event(), Event()
        render = service.render

        def pause(*args):
            result = render(*args)
            staged.set()
            self.assertTrue(resume.wait(10))
            return result

        body = dict(request_id='held', turn=TURN, version=version)
        with patch.object(service, 'render', pause), ThreadPoolExecutor(1) as pool:
            call = pool.submit(self.api, 'POST', BRANCH + '/turns', issued['token'], body, 401)
            try:
                self.assertTrue(staged.wait(10))
                self.api('DELETE', '/me/tokens/' + issued['id'], user)
            finally:
                resume.set()
            call.result()
        self.assertEqual(self.api('GET', BRANCH + '/context', user)['version'], version)
        self.assertEqual(self.api('GET', BRANCH + '/studio/receipts/held', user), {'found': False})

    def test_regeneration_receipt_is_addressed_from_original_branch(self):
        version = self.new(self.admin)
        self.api('POST', BRANCH + '/turns', self.admin, dict(turn=TURN, request_id='r1', version=version))
        old = self.api('GET', BRANCH + '/context?regenerate=true', self.admin)
        body = dict(turn=TURN, request_id='r2', version=old['version'], regenerate='other')
        result = self.api('POST', BRANCH + '/turns', self.admin, body)
        path = '/studio/receipts/r2'
        self.assertEqual(self.api('GET', BRANCH + path, self.admin),
                         dict(found=True, node=result['node'], branch='other'))
        self.assertEqual(self.api('GET', SLOT + '/branches/other' + path, self.admin), {'found': False})

    def test_over_quota_new_save_not_published(self):
        revision = self.api('GET', '/stories', self.admin)['revision']
        with patch.dict(os.environ, STORY_DISK_USER_BYTES='8192'):
            self.api('POST', '/saves/new', self.admin, dict(name='rain', story_id='old-town', revision=revision), 507)
        listing = self.api('GET', '/saves', self.admin)
        self.assertFalse(listing['saves'])
        self.assertIsNone(listing['active_slot'])

    def test_all_core_routes_have_a_policy(self):
        for path, methods in self.client.app.openapi()['paths'].items():
            for method in methods:
                self.assertIsNotNone(policy_for(method.upper(), path), (method, path))
        self.assertIsNone(policy_for('POST', '/api/v1/future-operation'))
        self.api('GET', '/workshop/profiles', self.admin, status=404)


class SingleUser(API):
    mode = 'single'

    def test_confirm_then_replay_in_new_cli_session(self):
        version = self.new(self.admin)
        preview = self.api('POST', BRANCH + '/author/preview', self.admin, dict(draft=DRAFT))
        body = dict(version=version, draft=DRAFT, approval=preview['approval'], request_id='first')
        path = BRANCH + '/author/apply'
        self.api('POST', path, self.admin, body, 403)
        code = self.api('POST', BRANCH + '/author/confirm', self.admin, dict(body, confirm=True))['confirmation']
        other = self.login()
        self.api('POST', path, other, dict(body, confirmation=code), 403)
        result = self.api('POST', path, self.admin, dict(body, confirmation=code))
        self.api('POST', '/auth/logout', self.admin, {})
        self.assertEqual(result, self.api('POST', path, other, body))
        self.api('POST', path, other, dict(body, approval='0' * 64), 409)
        self.api('POST', path, other, dict(body, request_id='missing'), 403)

    def test_browser_source_checks_and_header_rejection(self):
        for headers in ({'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'}, {'Via': 'gateway'},
                        {'Forwarded': 'for=127.0.0.1'}, {'X-Forwarded-Proto': 'https'}):
            self.api('POST', '/auth/local', body={}, status=403, **headers)
        self.api('POST', '/auth/local', body={}, Origin='http://127.0.0.1:8765', **{'Sec-Fetch-Site': 'same-origin'})
