"""Private subprocess entry point for testing_v1. Never run against a deployment."""

import json
import os
from pathlib import Path
import re
import sys
from threading import Lock

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from meanwhile.server.testing import serve


class ObservationMiddleware(BaseHTTPMiddleware):
    """Observe only v1 turn submissions and context reads, before sending the response."""

    def __init__(self, app, token, fault):
        super().__init__(app)
        self.bearer = 'Bearer ' + token
        self.fault = fault
        self.lock = Lock()
        self.pending = 0
        self.attempts, self.writes, self.modes = [], [], []

    def drain(self):
        with self.lock:
            events = dict(attempts=self.attempts, writes=self.writes, modes=self.modes, pending=self.pending)
            self.attempts, self.writes, self.modes = [], [], []
            return events

    async def compete(self, path, version):
        # Enter the original authenticated app directly, outside this observer.
        from httpx import ASGITransport, AsyncClient

        other = dict(input='我等了三分钟。', narration='檐角又滴了一阵雨。', minutes=3)
        async with AsyncClient(transport=ASGITransport(app=self.app), base_url='http://127.0.0.1') as client:
            response = await client.post(path, headers={'Authorization': self.bearer},
                                         json=dict(request_id='other-host', version=version, turn=other))
            response.raise_for_status()

    async def dispatch(self, request, call_next):
        from story_server.main import Turn

        path = request.scope['path']
        match = re.fullmatch(r'/api/v1/saves/([^/]+)/branches/([^/]+)/(turns|context)', path)
        if not match or request.headers.getlist('authorization') != [self.bearer]:
            return await call_next(request)
        save, branch, endpoint = match.groups()
        main = (save, branch) == ('测试档', 'main')
        if endpoint == 'context':
            response = await call_next(request)
            if not main or response.status_code != 200:
                return response
            body = b''.join([chunk async for chunk in response.body_iterator])
            mode = json.loads(body).get('mode')
            if mode in ('full', 'turn', 'delta'):
                with self.lock:
                    self.modes.append(mode)
            return Response(body, headers=response.headers)

        if request.method != 'POST':
            return await call_next(request)
        try:
            submission = Turn.model_validate_json(await request.body())
        except ValueError:
            return await call_next(request)
        with self.lock:
            self.attempts.append(submission.request_id)
            self.pending += 1
            compete = self.fault == 'conflict'
            if compete:
                self.fault = None
        try:
            if compete:
                await self.compete(path, submission.version)
            response = await call_next(request)
            if response.status_code != 200 or response.headers['Idempotency-Replayed'] != 'false':
                return response
            body = b''.join([chunk async for chunk in response.body_iterator])
            result = json.loads(body)
            turn = submission.turn
            draft = turn['draft'] if turn.get('protocol') == 'building/1' else turn
            write = dict(request_id=submission.request_id, target_ok=main and submission.regenerate is None,
                         actions=[a['type'] for a in draft.get('actions', [])],
                         receipt={k: result[k] for k in ('node', 'branch', 'rendered', 'outcomes')})
            with self.lock:
                self.writes.append(write)
                if self.fault == 'lost':
                    self.fault = None
                    return JSONResponse({'detail': '上游响应丢失'}, status_code=502)
            return Response(body, headers=response.headers)
        finally:
            with self.lock:
                self.pending -= 1


def main(fault):
    root = Path(os.environ['STORY_DATA_DIR'])
    if root != Path.home() / 'data' or root.exists():
        raise ValueError('expected a fresh private evaluation directory')
    from story_server.accounts import Accounts
    from story_server.main import create_app

    with Accounts.open() as accounts:
        session = accounts.local()
        principal = accounts.authenticate(session['token'])
        tokens = {kind: accounts.issue(principal, kind, 'evaluation', session['expires_at'])['token']
                  for kind in ('game', 'manage')}
        # create_app binds and rechecks user_scope per request, including setup.
        app = ObservationMiddleware(create_app(accounts=accounts, features=set()), tokens['game'], fault)
        with serve(app) as url:
            print(json.dumps(dict(url=url, tokens=tokens)), flush=True)
            for line in sys.stdin:
                if line != 'drain\n':
                    raise ValueError('invalid observation request')
                print(json.dumps(app.drain()), flush=True)


if __name__ == '__main__':
    main(sys.argv[1])
