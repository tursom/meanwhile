"""Studio publication against disposable native slots, without an HTTP listener."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from threading import Event, local
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from . import turn_execution as execution
from .assistant import Assist
from .test_http import ScopedUser
from user_scope import bind
from native.tests import test_scopes
from native_db import NativeDB
import native_simulation
import resource_library
from runtime import Conflict
import story
import timeline


class NativeExecution(ScopedUser, unittest.TestCase):
    features = frozenset({'execution'})

    def setUp(self):
        # Reuse the native host's isolated provider and its projection-only read of s0.
        host = self.host = test_scopes.ScopeTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        self.fresh_user()
        self.grant_model('execution')
        self.path = story.slot('bound')
        self.caller = local()
        self.app = replace(host.binding, authorize=lambda sid: host.allowed and not getattr(self.caller, 'denied', False))
        with resource_library.scoped_manifests(), story.database(self.path, 'rwc') as db, db:
            timeline.schema(db)
            db.binding = self.app
            self.identity = self.app.turn.start(db, story.initial(seed=1))
            db.fork('side', 0)
        execution.install(self.identity, self.app, model_id='test')
        self.addCleanup(execution.install, self.identity, None)
        self.body = self.request('side', 'external')

    def request(self, branch, key, text='listen'):
        with story.database(self.path) as db:
            node = db.info()['branches'][branch]['head']
            version = story.version(self.path, db, node, db.read(node), branch=branch)
        body = execution.Execution(request_id=key, version=version, intent={'input': text, 'minutes': 0})
        trial = execution.assist_boundary('bound', branch, Assist(version=version, draft=body.intent, execution=True))
        proof = execution.confirm('bound', branch, execution.Confirmation(**trial, request_id=key))
        return body.model_copy(update=proof)

    def run_side(self):
        with bind(self.storage):  # Also entered by ThreadPoolExecutor workers.
            return execution.execute('bound', 'side', self.body)

    def assert_empty(self):
        with story.database(self.path) as db:
            self.assertIsNone(db.receipt(self.body.request_id))
            self.assertEqual(db.info()['next'], 1)

    def test_preflight_branch_undo_and_replay(self):
        preview = Assist(version=self.body.version, draft=self.body.intent, execution=True)
        answer = execution.assist_boundary('bound', 'side', preview)
        self.assertEqual(answer.pop('quote')['model_id'], 'test')
        self.assertEqual(answer, dict(version=preview.version, intent=self.body.intent, status='requires_execution'))
        self.assertFalse(self.host.calls)
        self.assert_empty()
        settle = self.enterContext(patch.object(native_simulation, 'settle', wraps=native_simulation.settle))
        result, replay = self.run_side()
        settle.assert_called_once()
        self.assertFalse(settle.call_args.kwargs['preview'])
        self.assertEqual(settle.call_args.kwargs['version'], self.body.version)
        self.assertFalse(replay)
        self.assertEqual(result['branch'], 'side')
        self.assertNotIn('private-L2', str(result))
        with story.database(self.path, 'rw') as db, db:
            db.begin(write=True)
            self.assertEqual(db.receipt('external'), dict(result, _source_branch='side', _operation='execution'))
            branches = db.info()['branches']
            self.assertEqual(branches['main'], dict(head=0, revision=0))
            db.undo('side', branches['side'])
        self.assertEqual(self.run_side(), (result, True))
        with self.assertRaises(story.VersionConflict):
            execution.execute('bound', 'main', self.body)
        access = self.host.auth.access
        self.host.auth.access = replace(access, read=frozenset(r for r in access.read if r[0] != 's0'))
        with self.assertRaises(PermissionError):
            self.run_side()
        execution.install(self.identity, None)
        with self.assertRaises(HTTPException) as missing:
            self.run_side()
        self.assertEqual(missing.exception.status_code, 503)
        self.assertEqual(len(self.host.calls), 1)
        settle.assert_called_once()

    def test_receipt_failure_and_revocation_before_commit(self):
        store = NativeDB.store_receipt

        def revoke(db, *args):
            store(db, *args)
            self.host.allowed = False

        with patch.object(NativeDB, 'store_receipt', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.run_side()
        self.assert_empty()
        with self.assertRaises(HTTPException) as duplicate:
            self.run_side()
        self.assertEqual(duplicate.exception.status_code, 409)
        self.assertEqual(len(self.host.calls), 1)
        self.body = self.request('side', 'revoked')
        with patch.object(NativeDB, 'store_receipt', revoke), self.assertRaises(PermissionError):
            self.run_side()
        self.assert_empty()

    def test_no_locks_during_inference_and_reinstall_invalidates_candidate(self):
        ready, resume = Event(), Event()

        def wait():
            ready.set()
            self.assertTrue(resume.wait(5))

        self.host.reply_hook = wait
        with ThreadPoolExecutor() as pool:
            pending = pool.submit(self.run_side)
            try:
                self.assertTrue(ready.wait(5))
                with execution.engine_lock, execution.archive.locked(self.slots), story.database(self.path, 'rw') as db, db:
                    db.begin(write=True)
                    self.assertEqual(db.info()['next'], 1)
                execution.install(self.identity, None)
                execution.install(self.identity, self.app, model_id='test')
            finally:
                resume.set()
            with self.assertRaises(Conflict):
                pending.result()
        self.assert_empty()

    def test_competing_turn_invalidates_prepared_result(self):
        winner = self.request('side', 'winner', 'quiet')

        def compete():
            with bind(self.storage):
                execution.execute('bound', 'side', winner)

        self.host.reply_hook = compete
        with self.assertRaises(HTTPException) as stale:
            self.run_side()
        self.assertEqual(stale.exception.status_code, 409)
        with story.database(self.path) as db:
            self.assertIsNone(db.receipt('external'))
            self.assertEqual(db.receipt('winner')['node'], 1)
            self.assertEqual(db.info()['next'], 2)

    def test_publication_race_reauthorizes_the_winning_receipt(self):
        # No model dispatch: a second worker can still reach the publication race.
        self.body = self.request('side', 'race', 'quiet')
        play = NativeDB.play

        def race(db, draft, *, publish, **options):
            def competing_publish(finish):
                # Another process has its own in-flight registry but shares the durable slot.
                with patch.object(execution, '_inflight', {}), patch.object(NativeDB, 'play', play):
                    self.assertFalse(self.run_side()[1])
                self.caller.denied = True
                return publish(finish)

            return play(db, draft, publish=competing_publish, **options)

        with patch.object(NativeDB, 'play', race), self.assertRaises(PermissionError):
            self.run_side()
        self.caller.denied = False
        self.assertTrue(self.run_side()[1])
        with story.database(self.path) as db:
            self.assertEqual(db.info()['next'], 2)

    def test_inflight_waiter_must_authorize_independently(self):
        ready, joined = Event(), Event()

        class Join(Future):
            def result(self):
                joined.set()
                return super().result(timeout=5)

        def wait():
            ready.set()
            self.assertTrue(joined.wait(5))

        self.host.reply_hook = wait
        with patch.object(execution, 'Future', Join), ThreadPoolExecutor() as pool:
            leader = pool.submit(self.run_side)
            self.assertTrue(ready.wait(5))
            self.caller.denied = True
            with self.assertRaises(PermissionError):
                self.run_side()
            self.assertFalse(leader.result()[1])
        self.assertEqual(len(self.host.calls), 1)
