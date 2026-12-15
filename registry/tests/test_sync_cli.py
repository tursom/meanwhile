import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from registry.backend.db import Database
from registry.tests.test_policy import URL, rule
from registry.tests.test_registry import PKG, SUB, draft
from tools import registry_sync as cli

ROOT = Path(__file__).resolve().parents[2]
ARGS = ['A', 'B', 'alice', 'demo', '1.0.0']


def test_no_implicit_network_or_arbitrary_targets(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('unexpected network access')

    monkeypatch.setattr(socket, 'socket', forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)
    monkeypatch.setenv('REGISTRY_SYNC_TOKEN_A', 'one')
    monkeypatch.setenv('REGISTRY_SYNC_TOKEN_B', 'two')
    entry = {'host': 'registry.example', 'ip': '1.1.1.1', 'port': 443,
             'site_id': '9f715f44-ddd0-4f83-9ca7-47d48fdca2c8'}
    for changes in ({'ip': '127.0.0.1'}, {'ip': '169.254.169.254'}, {'ip': '10.1.1.1'}, {'ip': '::1'},
                    {'host': 'name@registry.example'}, {'host': 'example.net/a'}, {'port': 0}):
        target = dict(entry, site_id='ab715f44-ddd0-4f83-9ca7-47d48fdca2c8', **changes)
        monkeypatch.setenv('REGISTRY_SYNC_SITES', json.dumps({'A': entry, 'B': target}))
        with pytest.raises(SystemExit):
            cli.main(['--online', *ARGS])
    with pytest.raises(SystemExit):
        cli.main(ARGS)


@contextmanager
def server(db, token, peer):
    env = {'PATH': os.environ['PATH'], 'REGISTRY_DATABASE_URL': db, 'REGISTRY_ADMIN_TOKEN': token,
           'REGISTRY_SYNC_PEERS': json.dumps(peer)}
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        cmd = [sys.executable, '-B', '-m', 'uvicorn', 'registry.backend.main:app', '--fd', str(sock.fileno()),
               '--log-level', 'warning']
        with subprocess.Popen(cmd, cwd=ROOT, env=env, pass_fds=(sock.fileno(),)) as proc:
            try:
                with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False,
                                  headers={'Authorization': 'Bearer ' + token}) as c:
                    for _ in range(100):
                        assert proc.poll() is None
                        try:
                            c.get('/v1/info').raise_for_status()
                            break
                        except httpx.ConnectError:
                            time.sleep(.05)
                    else:
                        pytest.fail('server failed to start')
                    yield c, port
            finally:
                proc.terminate()


def start_db(url):
    db = Database(url)
    db.initialize()
    db.engine.dispose()
    return db.site_id


def enable(c, action):
    doc = c.get(URL).json()['policy']
    doc['rules'].append(rule(action, {'get': 'peer.trusted'}))
    c.put(URL, json={'policy': doc, 'expected_revision': 1}).raise_for_status()


def test_relay_over_http(tmp_path):
    source, target = [f'sqlite:///{tmp_path}/{n}.sqlite' for n in ('a', 'b')]
    sid, tid = start_db(source), start_db(target)
    pair = {'key': '45' * 32, 'trusted': True}
    with (server(source, 'first-admin', {tid: dict(pair, outbound=True)}) as (a, pa),
          server(target, 'second-admin', {sid: dict(pair, namespace='mirror_a')}) as (b, pb)):
        enable(a, 'sync_out')
        enable(b, 'sync_in')
        base = a.post(SUB, json=draft('base')).raise_for_status().json()['release']
        body = draft(deps=[base])
        root = a.post(SUB, json=body).raise_for_status().json()['release']
        loopback = {'host': '127.0.0.1', 'ip': '127.0.0.1'}
        config = {'A': dict(loopback, port=pa, site_id=sid), 'B': dict(loopback, port=pb, site_id=tid)}

        def run(*extra, ok=True):
            env = {'REGISTRY_SYNC_TOKEN_A': 'first-admin', 'REGISTRY_SYNC_TOKEN_B': 'second-admin',
                   'REGISTRY_SYNC_SITES': json.dumps(config), 'HTTP_PROXY': 'http://127.0.0.1:1'}
            cmd = [sys.executable, '-B', 'tools/registry_sync.py', '--online', '--allow-loopback', *ARGS, *extra]
            p = subprocess.run(cmd, env=env, cwd=ROOT, capture_output=True, text=True, timeout=30, check=False)
            for secret in ('first-admin', 'second-admin', pair['key'], 'raw'):
                assert secret not in p.stdout + p.stderr
            assert (p.returncode == 0) is ok, p.stderr
            return json.loads(p.stdout) if ok else None

        config['B']['site_id'] = '372c897f-10da-446a-8c98-867a0bfb288a'
        run(ok=False)
        config['B']['site_id'] = tid
        before = run()
        assert not before['blocked'] and not b.get(PKG).json()['items']
        result = run('--confirm', before['confirm'])
        assert [r['status'] for r in result['results']] == ['published', 'published']
        url = result['results'][1]['url']
        assert b.get(url + '/manifest').content == body['raw'].encode()
        assert b.get(url).json()['release_digest'] == root['release_digest']
        run('--confirm', before['confirm'], ok=False)
        assert len(b.get(PKG).json()['items']) == 2
