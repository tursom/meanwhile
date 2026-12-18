"""Private disposable listeners for HTTP, CLI and evaluation tests."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
from socket import socket
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from typing import Iterator, Literal
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import uvicorn

from meanwhile.apps.core.local import DEFAULT_BACKEND


@contextmanager
def serve(app) -> Iterator[str]:
    with socket() as sock:
        sock.bind(('127.0.0.1', 0))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False,
                                              proxy_headers=False, timeout_graceful_shutdown=2))
        thread = Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started:
                if not thread.is_alive() or monotonic() > deadline:
                    raise RuntimeError('test listener failed to start')
                sleep(.01)
            yield f'http://127.0.0.1:{sock.getsockname()[1]}'
        finally:
            server.should_exit = True
            thread.join(6)
            if thread.is_alive():
                raise RuntimeError('test listener failed to stop')


@dataclass
class RunningServer:
    url: str
    tokens: dict[str, str]
    app: object = None
    root: Path | None = None

    def call(self, path, body=None, token='game', expected=200, *, method=None):
        req = Request(self.url + path, json.dumps(body).encode() if body is not None else None,
                      {'Content-Type': 'application/json'}, method=method)
        if token is not None:
            req.add_header('Authorization', 'Bearer ' + self.tokens.get(token, token))
        try:
            resp = build_opener(ProxyHandler({})).open(req, timeout=10)
        except HTTPError as exc:
            resp = exc
        with resp:
            raw = resp.read()
            if expected is None:
                return resp.status
            if resp.status != expected:
                raise AssertionError(f'{path} returned {resp.status} instead of {expected}: {raw[:240]!r}')
            return json.loads(raw)


@contextmanager
def ephemeral_server(*, mode: Literal['single', 'multi'] = 'single',
                     store_backend: Literal['blobdb', 'sqlite'] = DEFAULT_BACKEND,
                     features: set[str] = set()) -> Iterator[RunningServer]:
    from .main import create_app

    with TemporaryDirectory() as directory:
        root = Path(directory)
        app = create_app(root=root, mode=mode, features=set(features), store_backend=store_backend,
                         users={'tester': 'test-only-password', 'other': 'other-test-password'})
        with serve(app) as url:
            service = RunningServer(url, {}, app, root)
            login = service.call('/api/v2/auth/login', {'login': 'tester', 'password': 'test-only-password'}, None)
            service.tokens.update(session=login['token'], admin=login['token'])
            revision = login['revision']
            for kind in ('game', 'manage', 'author', 'collab'):
                issued = service.call('/api/v2/me/tokens', {'kind': kind, 'expected_rev': revision}, 'session')
                service.tokens[kind] = issued['token']
                revision = issued['revision']
            yield service


EphemeralServer = ephemeral_server
