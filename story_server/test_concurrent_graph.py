"""HTTP graph races on real, disposable story slots."""

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
import os
from threading import Barrier, Event
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .service import Gameplay, bridge, story
from .test_http import IsolatedHTTP, MAIN, SAVE, SIDE, TURN
import native_simulation


OTHER = '/api/v1/saves/other/branches/main'


class ConcurrentGraphHTTP(IsolatedHTTP):
    features = frozenset({'maintenance'})

    def setUp(self):
        # Even on single-core CI, allow the paused turn and its peers to run.
        self.enterContext(patch.dict(os.environ, STORY_COMPUTE_WORKERS='4'))
        super().setUp()
        bridge.create_new_save('测试档', 'herbalist', seed=1, switch_to=False)
        self.base = self.call(MAIN + '/context')
        self.pool = self.enterContext(ThreadPoolExecutor(5))

    @contextmanager
    def paused(self, module, name, path, body, expected=200):
        entered, resume = Event(), Event()
        original = getattr(module, name)

        def pause_first(*args, **kwargs):
            # No competing request is sent until the first one is inside this call.
            if not entered.is_set():
                entered.set()
                self.assertTrue(resume.wait(15), f'{name} was never released')
            return original(*args, **kwargs)

        with patch.object(module, name, pause_first):
            slow = self.pool.submit(self.call, path, body, expected=expected)
            try:
                self.assertTrue(entered.wait(5), f'HTTP request did not reach {name}')
                yield slow
                self.assertFalse(slow.done())
            finally:
                resume.set()

    def assert_progress(self):
        def other_turn():
            base = self.call(OTHER + '/context')
            body = dict(version=base['version'], request_id='other', turn=TURN)
            return self.call(OTHER + '/turns', body, replayed=False)

        probes = {
            'status': self.pool.submit(self.call, '/api/v1/system/status', token='admin'),
            'context': self.pool.submit(self.call, MAIN + '/context'),
            'show': self.pool.submit(self.call, MAIN + '/query', dict(command='show', args=['--json'])),
            'other': self.pool.submit(other_turn),
        }
        # Deadlock guard shorter than IsolatedHTTP's socket timeout. The gate is
        # still closed when we inspect every response, regardless of speed.
        _, pending = wait(probes.values(), timeout=3)
        self.assertFalse(pending, f'blocked HTTP requests: {[k for k, v in probes.items() if v in pending]}')
        self.assertIn('samples', probes['status'].result())
        self.assertEqual(probes['context'].result()['version'], self.base['version'])
        show = json.loads(probes['show'].result()['text'])
        self.assertEqual((show['version'], show['node']), (self.base['version'], 0))
        other = probes['other'].result()
        self.assertEqual((other['save'], other['step']), ('other', 1))
        self.assertEqual(self.call(OTHER + '/context')['version'], other['version'])

    def test_slow_graph_preview(self):
        bridge.create_new_save('other', 'herbalist', seed=2, switch_to=False)
        body = dict(command='graph', args=['preview', '--brief'], draft=TURN)
        with self.paused(story, 'preview_turn', MAIN + '/query', body) as slow:
            self.assert_progress()
        report = json.loads(slow.result()['text'])
        self.assertTrue(report['valid'])
        self.assertEqual(report['version'], self.base['version'])
        self.assertEqual(self.call(MAIN + '/context')['version'], self.base['version'])
        self.assertEqual(len(self.call(SAVE, token='admin')['nodes']), 1)

    def assert_only_turn(self, result):
        detail = self.call(SAVE, token='admin')
        self.assertCountEqual([(n['id'], n['parent_id'], n['step']) for n in detail['nodes']],
                              [(0, None, 0), (result['node'], 0, 1)])
        self.assertEqual(self.call(MAIN + '/context')['version'], result['version'])

    def test_slow_commit_loses_to_same_version(self):
        bridge.create_new_save('other', 'herbalist', seed=2, switch_to=False)
        body = dict(version=self.base['version'], request_id='slow', turn=TURN)
        fast = dict(body, request_id='fast', turn=dict(TURN, narration='雨势渐大。'))
        with self.paused(native_simulation, 'settle', MAIN + '/turns', body, expected=409) as slow:
            self.assert_progress()
            winner = self.call(MAIN + '/turns', fast, replayed=False)
        slow.result()
        self.assert_only_turn(winner)
        self.assertFalse(self.call(MAIN + '/studio/receipts/slow', token='admin')['found'])
        self.assertEqual(self.call(MAIN + '/turns', fast, replayed=True), winner)

    def test_other_branch_can_publish_and_slow_turn_uses_fresh_node_id(self):
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        base = self.call(SIDE + '/context')
        slow = dict(version=self.base['version'], request_id='slow', turn=TURN)
        fast = dict(version=base['version'], request_id='fast', turn=TURN)
        with self.paused(native_simulation, 'settle', MAIN + '/turns', slow) as pending:
            side = self.call(SIDE + '/turns', fast, replayed=False)
            self.assertEqual(self.call(MAIN + '/context')['node'], 0)
        main = pending.result()
        self.assertEqual((side['node'], main['node']), (1, 2))
        for path, request, result in ((SIDE, fast, side), (MAIN, slow, main)):
            self.assertEqual(self.call(path + '/context')['version'], result['version'])
            self.assertEqual(self.call(path + '/turns', request, replayed=True), result)

    def test_restore_during_cold_computation_cannot_publish_the_old_copy(self):
        confirm = dict(confirm=True, version=self.base['version'])
        self.call(MAIN + '/maintenance/archive', confirm, 'admin')
        body = dict(version=self.base['version'], request_id='cold', turn=TURN)
        with self.paused(native_simulation, 'settle', MAIN + '/turns', body, expected=409) as pending:
            self.call(MAIN + '/maintenance/restore', confirm, 'admin')
            self.assertEqual(self.call(MAIN + '/context')['version'], self.base['version'])
        pending.result()
        self.assertEqual(self.call(MAIN + '/context')['node'], 0)
        self.assertFalse(self.call(MAIN + '/studio/receipts/cold', token='admin')['found'])
        self.assertFalse(self.call(SAVE + '/maintenance', token='admin')['archived'])

    def race(self, left, right):
        # Rendezvous at HTTP dispatch, allowing either request to win or join
        # an in-flight operation. IsolatedHTTP.call can't return an unknown header.
        ready = Barrier(2, timeout=4)
        commit = Gameplay.commit

        def together(*args, **kwargs):
            ready.wait()
            return commit(*args, **kwargs)

        def submit(body):
            req = Request(self.url + MAIN + '/turns', json.dumps(body).encode(),
                          {'Content-Type': 'application/json', 'Authorization': self.bearer('game')})
            try:
                response = urlopen(req, timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                return response.status, response.headers.get('Idempotency-Replayed'), json.load(response)

        with patch.object(Gameplay, 'commit', together):
            return list(self.pool.map(submit, (left, right)))

    def test_same_digest_publishes_once_and_replays(self):
        body = dict(version=self.base['version'], request_id='same', turn=TURN)
        results = self.race(body, dict(body, turn=dict(reversed(TURN.items()))))
        self.assertCountEqual([(s, replay) for s, replay, _ in results], [(200, 'false'), (200, 'true')])
        saved = results[0][2]
        self.assertEqual(results[1][2], saved)
        self.assertEqual(self.call(MAIN + '/turns', body, replayed=True), saved)
        self.assert_only_turn(saved)

    def test_different_digest_conflicts(self):
        body = dict(version=self.base['version'], request_id='same', turn=TURN)
        bodies = (body, dict(body, turn=dict(TURN, minutes=2)))
        results = self.race(*bodies)
        statuses = [s for s, _, _ in results]
        self.assertCountEqual(statuses, [200, 409])
        i = statuses.index(200)
        _, replay, saved = results[i]
        self.assertEqual(replay, 'false')
        self.assertEqual(self.call(MAIN + '/turns', bodies[i], replayed=True), saved)
        # A stale version alone could explain the first 409, but not this one.
        self.call(MAIN + '/turns', dict(bodies[1 - i], version=saved['version']), expected=409)
        self.assert_only_turn(saved)

    def test_failed_regeneration_leaves_no_branch_or_receipt(self):
        first = dict(version=self.base['version'], request_id='first', turn=TURN)
        saved = self.call(MAIN + '/turns', first)
        base = self.call(MAIN + '/context?regenerate=true')
        retry = dict(version=base['version'], request_id='retry', regenerate='side', turn=TURN)
        # Keep the original input so failure occurs in settlement, not the input check.
        self.call(MAIN + '/turns', dict(retry, turn=dict(TURN, minutes=-1)), expected=400)
        self.call(SIDE + '/context', expected=404)
        self.assertFalse(self.call(MAIN + '/studio/receipts/retry', token='admin')['found'])
        self.assert_only_turn(saved)
        rewritten = self.call(MAIN + '/turns', retry, replayed=False)
        self.assertEqual(rewritten['branch'], 'side')
        self.assertEqual(self.call(SIDE + '/context')['version'], rewritten['version'])
        self.assertEqual(self.call(MAIN + '/context')['version'], saved['version'])
