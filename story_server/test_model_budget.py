"""Offline models, real credentials and native saves; only disposable storage."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from . import assistant, model_budget as mb, turn_execution as execution
from .accounts import AccountError, Accounts
from .studio_operations import _assistant
from native.tests import test_scopes
from resource_library import scoped_manifests
from runtime.host import HostError
import story
import timeline
from user_scope import UserStorage, bind


LIMIT = mb.Limits(concurrent=2, daily_tokens=8192, daily_micros=20000)


class ModelTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, STORY_MODE='multi', STORY_DATA_DIR=root,
                                     STORY_OPEN_SIGNUP='1', STORY_ASSISTANT_BASE_URL='https://global.invalid',
                                     STORY_ASSISTANT_MODEL='global', STORY_ASSISTANT_API_KEY='global-key'))
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('network disabled')))
        self.enterContext(patch.object(mb, '_registry', {}))
        Accounts.initialize(password='test-only-password')
        self.accounts = self.enterContext(Accounts.open())

        def user(name):
            token = self.accounts.register(name, 'test-only-password')['token']
            return UserStorage(self.accounts, self.accounts.authenticate(token), frozenset({'execution'}))

        self.a, self.b = user('Alice'), user('Bob')
        self.settings = mb.ModelSettings(model='native', max_output_tokens=1024, max_calls=2,
                                         call_micros=50, token_micros=2,
                                         execution=frozenset({self.a.user_id, self.b.user_id}))

    def configure(self, *, limit=LIMIT, **models):
        with patch.object(mb.Thread, 'start'):
            return mb.configure(self.accounts, {'native': self.settings, **models}, per_user=limit, total=LIMIT)

    def status(self, code, fn, *args):
        with self.assertRaises(HTTPException) as error:
            fn(*args)
        self.assertEqual(error.exception.status_code, code)

    def test_draft_grants_and_session_only(self):
        a, b = (replace(u, features=frozenset({'assistant'})) for u in (self.a, self.b))
        with bind(a):
            self.status(503, assistant.Model)
        draft = replace(self.settings, model='draft', execution=frozenset(), assistant=frozenset({a.user_id}),
                        base_url='https://draft.invalid/v1', api_key='private-key')
        budget = self.configure(draft=draft, extra=replace(draft, model='other'))
        with bind(b):
            self.status(403, assistant.Model)
            self.assertFalse(_assistant({})['enabled'])
        with bind(a), patch.object(assistant, 'HTTPSConnection') as connection:
            self.status(403, assistant.Model)
            self.accounts.update_preferences(a.principal, 0, {'model_id': 'draft'})
            spec = _assistant({})
            self.assertTrue(spec['enabled'])
            self.assertNotIn('private-key', str(spec))
            connection.assert_not_called()
            answer = connection.return_value.getresponse.return_value.__enter__.return_value
            answer.status = 200
            answer.read.return_value = json.dumps({'choices': [{'message': {'content': '{}'}}],
                                                   'usage': {'completion_tokens': 17}}).encode()
            model = assistant.Model()
            self.assertEqual(model.ask('task', {'input': 'secret text'}), {})
            self.assertEqual(connection.call_args.args[0], 'draft.invalid')
            _, _, raw, headers = connection.return_value.request.call_args.args
            self.assertEqual(headers['Authorization'], 'Bearer private-key')
            self.assertEqual(json.loads(raw)['max_completion_tokens'], 1024)
            self.accounts.logout(a.principal)
            with self.assertRaises(AccountError):
                model.ask('task', {'input': 'secret text'})
            self.assertEqual(connection.return_value.request.call_count, 1)
            model.close()
        with budget.transaction() as db:
            self.assertEqual(db.execute('SELECT sum(tokens),sum(micros) FROM calls').fetchone(), (17, 84))
        self.assertNotIn(b'secret text', budget.path.read_bytes())
        for kind in ('game', 'manage', 'author'):
            with bind(replace(b, principal=replace(b.principal, kind=kind))):
                self.status(403, assistant.Model)

    def test_original_period_cap_restart_and_late_usage(self):
        small = mb.Limits(concurrent=1, daily_tokens=2048, daily_micros=4200)
        budget = self.configure(limit=small)
        with bind(self.a), patch.object(mb, 'time', return_value=86400 - 60):
            grant = mb.select('execution', 'native')
            ticket = mb.Ticket(grant, save='save', request='x', digest='digest')
            client = ticket.dispatch()
            self.status(429, grant.available)
            with bind(self.b):
                mb.select('execution', 'native').available()
        with bind(self.a), patch.object(mb, 'time', return_value=2 * 86400 - 59):
            restarted = self.configure(limit=small)
            restarted.reconcile()
            mb.select('execution', 'native').available()
            self.status(409, restarted.check_request, self.a.user_id, 'save', 'x', 'digest')
            with budget.transaction() as db:
                self.assertEqual(db.execute('SELECT period,state,micros FROM calls WHERE id=?', (client,)).fetchone(),
                                 (0, 'capped', 2098))
            self.assertTrue(restarted.settle(client, 12))
            self.assertFalse(restarted.settle(client, 99))
            with budget.transaction() as db:
                self.assertEqual(db.execute('SELECT sum(micros),sum(tokens) FROM calls').fetchone(), (74, 12))
                self.assertEqual(db.execute('SELECT count(*) FROM corrections').fetchone()[0], 1)

    def bound(self, user):
        host = test_scopes.ScopeTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        with bind(user), scoped_manifests():
            path = story.slot('same')
            with story.database(path, 'rwc') as db, db:
                timeline.schema(db)
                db.binding = host.binding
                sid = host.binding.turn.start(db, story.initial(seed=1))
                version = story.version(path, db, 0, db.read(0), branch='main')
            execution.install(sid, host.binding, model_id='native')

            def remove():
                with bind(user):
                    execution.install(sid, None)

            self.addCleanup(remove)
        return host, sid, assistant.Assist(version=version, execution=True, draft={'input': 'listen'})

    def confirmed(self, body):
        preview = assistant.assist('same', 'main', body)
        request = execution.Confirmation(**preview, request_id='shared')
        proof = execution.confirm('same', 'main', request)
        return execution.Execution(version=body.version, intent=preview['intent'], request_id='shared', **proof)

    @staticmethod
    def run_as(user, body):
        with bind(user):
            return execution.execute('same', 'main', body)

    def test_isolated_inflight_and_receipt_replay(self):
        budget = self.configure()
        first, _, a = self.bound(self.a)
        second, _, b = self.bound(self.b)
        with bind(self.a):
            request = self.confirmed(a)
        with bind(self.b):
            other = self.confirmed(b)
            with self.assertRaises(AccountError):
                execution.execute('same', 'main', other.model_copy(update={'confirmation': request.confirmation}))
        self.assertFalse(first.calls or second.calls)
        ready, resume = Event(), Event()

        def wait():
            ready.set()
            self.assertTrue(resume.wait(5))

        first.reply_hook = wait
        with ThreadPoolExecutor() as pool:
            pending = pool.submit(self.run_as, self.a, request)
            try:
                self.assertTrue(ready.wait(3))
                self.assertFalse(self.run_as(self.b, other)[1])
            finally:
                resume.set()
            result, replay = pending.result()
        self.assertFalse(replay)
        self.assertNotIn('_operation', result)
        self.assertNotIn(request.confirmation, str(result))
        self.assertEqual(self.run_as(self.a, request.model_copy(update={'confirmation': None})), (result, True))
        with bind(self.a), story.database(story.slot('same')) as db:
            receipt = db.receipt('shared')
            self.assertEqual((receipt['_operation'], receipt['_source_branch']), ('execution', 'main'))
        self.assertEqual([len(first.calls), len(second.calls)], [1, 1])
        with budget.transaction() as db:
            users = db.execute("SELECT user FROM calls WHERE state='settled'").fetchall()
            self.assertCountEqual(users, [(self.a.user_id,), (self.b.user_id,)])

    def test_quote_rebinding_and_gate(self):
        self.configure()
        host, sid, body = self.bound(self.a)
        with bind(replace(self.a, features=frozenset({'assistant'}))):
            self.status(403, assistant.assist, 'same', 'main', body)
        with bind(self.a):
            preview = assistant.assist('same', 'main', body)
            self.assertEqual(preview['quote']['max_fee_micros'], 4196)
            changed = dict(preview, intent=dict(input='quiet', minutes=0))
            self.status(409, execution.confirm, 'same', 'main', execution.Confirmation(**changed, request_id='shared'))
            proof = self.confirmed(body)
            execution.install(sid, host.binding, model_id='native')
            stale = execution.Confirmation(**preview, request_id='shared')
            self.status(409, execution.confirm, 'same', 'main', stale)
            with self.assertRaises(AccountError):
                execution.execute('same', 'main', proof)
            self.status(403, execution.execute, 'same', 'main', proof.model_copy(update={'confirmation': None}))
            self.assertFalse(host.calls)

    def test_revocation_after_dispatch_leaves_fee_not_receipt(self):
        budget = self.configure()
        host, _, body = self.bound(self.a)
        with bind(self.a):
            proof = self.confirmed(body)
            host.reply_hook = lambda: self.accounts.logout(self.a.principal)
            with self.assertRaises(AccountError):
                execution.execute('same', 'main', proof)
            with story.database(story.slot('same')) as db:
                self.assertIsNone(db.receipt('shared'))
                self.assertEqual(db.info()['next'], 1)
        with budget.transaction() as db:
            self.assertGreater(db.execute("SELECT sum(micros) FROM calls WHERE state='settled'").fetchone()[0], 0)

    def test_unknown_dispatch_is_not_retried(self):
        self.configure()
        host, _, body = self.bound(self.a)
        clients = []

        def timeout():
            clients.append(mb.upstream_id())
            raise TimeoutError

        host.reply_hook = timeout
        with bind(self.a):
            proof = self.confirmed(body)
            with self.assertRaises(HostError):
                execution.execute('same', 'main', proof)
            restarted = self.configure()
            self.status(409, execution.execute, 'same', 'main', proof)
            self.assertEqual(len(clients), 1)
            self.assertTrue(clients[0])
            restarted.reconcile(lambda model, client: 11 if model == 'native' and client == clients[0] else None)
            restarted.reconcile(lambda *_: self.fail('duplicate lookup'))
            with restarted.transaction() as db:
                self.assertEqual(db.execute('SELECT sum(micros) FROM calls').fetchone()[0], 72)
