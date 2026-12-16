"""In-process HTTP checks with no listener, engine work or save access."""

import asyncio
import json
import os
import threading
import unittest
from unittest.mock import Mock, patch

from anyio import CapacityLimiter, to_thread

from story_server import main


BRANCH = '/api/v1/saves/test/branches/main/'
VERSION = 'a' * 16
RESULT = dict(save='test', branch='main', node=0, step=0, version=VERSION, text='ok')
GRAPH = dict(command='graph', args=['preview'], draft={})


def make_app(game):
    with patch.dict(os.environ, STORY_TOKEN='game', STORY_ADMIN_TOKEN='admin', STORY_AUTHOR_TOKEN='',
                    STORY_COMPUTE_WORKERS='1'), patch.object(main, 'Gameplay', return_value=game):
        return main.create_app()


async def request(app, route, body=None, *, status=200, token='admin'):
    path, _, query = route.partition('?')
    scope = {'type': 'http', 'method': 'GET' if body is None else 'POST',
             'path': path if path.startswith('/') else BRANCH + path, 'query_string': query.encode(),
             'headers': [(b'content-type', b'application/json'), (b'authorization', f'Bearer {token}'.encode())]}
    messages = []

    async def receive():
        return {'type': 'http.request', 'body': json.dumps(body).encode()}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    data = json.loads(b''.join(m.get('body', b'') for m in messages))
    if messages[0]['status'] != status:
        raise AssertionError((route, messages[0]['status'], data))
    return data, dict(messages[0]['headers'])


class ComputeCapacity(unittest.IsolatedAsyncioTestCase):
    async def test_shared_queue_leaves_default_thread_available(self):
        game = Mock(spec=main.Gameplay)
        app = make_app(game)
        entered = threading.Event()
        release = threading.Event()

        def commit(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise AssertionError('commit was never released')
            return dict(RESULT, outcomes=[]), True

        game.commit.side_effect = commit
        game.context.return_value = RESULT
        game.query.return_value = {'text': 'ok'}
        game.studio_graph.return_value = dict(version=VERSION, node=0, vertices=[], links=[])
        game.studio.return_value = dict(version=VERSION, diff=[], report={}, rendered='', player_rendered='')
        game.author_read.return_value = dict(RESULT, approval='b' * 64)
        game.author_apply.return_value = RESULT, False
        draft = dict(intent='test', operations=[{}])
        apply = dict(version=VERSION, request_id='apply', approval='b' * 64, draft=draft)
        default = to_thread.current_default_thread_limiter()
        self.addCleanup(setattr, default, 'total_tokens', default.total_tokens)
        default.total_tokens = 1
        limiter = CapacityLimiter(1)
        self.enterContext(patch.object(main, 'CapacityLimiter', return_value=limiter))

        async with asyncio.TaskGroup() as tasks:
            turn = tasks.create_task(request(app, 'turns', dict(version=VERSION, request_id='turn', turn={})))
            try:
                async with asyncio.timeout(3):
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    tasks.create_task(request(app, 'query', GRAPH))
                    tasks.create_task(request(app, 'studio/graph?version=' + VERSION))
                    tasks.create_task(request(app, 'studio/preview', dict(version=VERSION, draft={})))
                    tasks.create_task(request(app, 'author/preview', dict(draft=draft)))
                    author = tasks.create_task(request(app, 'author/apply', apply))
                    while limiter.statistics().tasks_waiting != 5:
                        await asyncio.sleep(.005)
                    self.assertEqual(default.borrowed_tokens, 0)
                    await request(app, 'context')
                    await request(app, '/api/v1/system/status')
                    await request(app, 'query', {'command': 'scene'})
                    await request(app, 'studio/preview', {}, status=422)
                    await request(app, 'author/apply', apply, status=403, token='game')
            finally:
                release.set()
        self.assertEqual(turn.result()[1][b'idempotency-replayed'], b'true')
        self.assertEqual(author.result()[1][b'idempotency-replayed'], b'false')
        self.assertEqual(limiter.borrowed_tokens, 0)

    def test_limiter_per_app_and_loop(self):
        game = Mock(spec=main.Gameplay)
        game.query.return_value = {'text': 'ok'}
        first, second = make_app(game), make_app(game)

        async def run():
            for app in (first, first, second):
                await request(app, 'query', GRAPH)

        with patch.object(main, 'CapacityLimiter', wraps=CapacityLimiter) as create:
            asyncio.run(run())
            asyncio.run(run())
            self.assertEqual(create.call_count, 4)
            create.assert_called_with(1)

    def test_worker_count(self):
        with patch.dict(os.environ):
            os.environ.pop('STORY_COMPUTE_WORKERS', None)
            for cpus, expected in ((None, 1), (1, 1), (4, 3), (96, 8)):
                with patch.object(os, 'process_cpu_count', return_value=cpus):
                    self.assertEqual(main.compute_workers(), expected)
            for valid in ('1', '32'):
                os.environ['STORY_COMPUTE_WORKERS'] = valid
                self.assertEqual(main.compute_workers(), int(valid))
            for invalid in ('0', '33', 'bad'):
                os.environ['STORY_COMPUTE_WORKERS'] = invalid
                with self.assertRaisesRegex(ValueError, 'STORY_COMPUTE_WORKERS'):
                    main.compute_workers()
