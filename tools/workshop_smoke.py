"""Run a disposable two-service Workshop demo or smoke test on loopback."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for key in list(os.environ):
    if key.startswith(('STORY_', 'REGISTRY_')):
        del os.environ[key]

from story_server.service import story
from story_server.main import create_app
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from workshop.attest import key_id, issue, subject
import resource_catalog
import resource_library


def call(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urlopen(Request(url, data, {'Content-Type': 'application/json'}), timeout=30) as r:
            return json.load(r)
    except HTTPError as e:
        raise RuntimeError(f'{e.code} {url}: {e.read()[:500].decode(errors="replace")}') from e


@contextmanager
def registry(root, token):
    env = dict(PATH=os.environ['PATH'], REGISTRY_DATABASE_URL='sqlite:///' + str(root / 'registry.sqlite'),
               REGISTRY_ADMIN_TOKEN=token, REGISTRY_REQUIRE_REVIEW='0', REGISTRY_OPEN_SIGNUP='1')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        command = [ROOT / 'registry/.venv/bin/python', '-B', '-m', 'uvicorn', 'registry.backend.main:app',
                   '--fd', str(sock.fileno()), '--log-level', 'warning']
        with subprocess.Popen(command, cwd=ROOT, env=env, pass_fds=(sock.fileno(),)) as proc:
            try:
                for _ in range(150):
                    if proc.poll() is not None:
                        raise RuntimeError('资源站启动失败')
                    try:
                        call(url + '/v1/info')
                        break
                    except OSError:
                        time.sleep(.05)
                else:
                    raise RuntimeError('资源站启动超时')
                yield url
            finally:
                proc.terminate()


def run(root, serve):
    token = secrets.token_urlsafe(40)
    packages = ('human', 'narrative', 'shared', 'life', 'fantasy')
    for name in packages:
        target = root / 'content' / name
        target.mkdir(parents=True)
        shutil.copyfile(resource_catalog.ROOT / name / 'package.yaml', target / 'package.yaml')
    resource_catalog.ROOT = resource_library.CONTENT = root / 'content'
    story.SLOTS = root / 'saves'
    story.SLOTS.mkdir()
    story.ACTIVE = story.SLOTS / 'CURRENT'
    with registry(root, token) as remote, socket.socket() as sock:
        os.environ.update(STORY_REGISTRIES=json.dumps({'demo': remote}), STORY_REGISTRY_TOKEN_DEMO=token,
                          STORY_WORKSHOP_HOME=str(root / 'workshop'))
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level='warning'))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.02)
            else:
                raise RuntimeError('管理台启动超时')
            api = url + '/api/v1'
            base = api + '/workshop'
            author = Ed25519PrivateKey.generate()
            for name in packages:
                draft = call(base + '/publish/preview', dict(source='demo', namespace='demo', id=name,
                            license='Local demo only', rating='general', description='本机临时演示'))
                proof = issue(author, 'release', {'subject': subject(draft['release'])})
                signed = call(base + '/publish/' + draft['plan_id'] + '/attest', dict(attestations=[proof]))
                assert signed['security']['status'] == 'untrusted'
                result = call(base + '/publish/' + signed['plan_id'] + '/confirm', {})
                if result['status'] != 'published':
                    raise RuntimeError(result['status'])
                assert result['release']['release_digest'] == draft['release']['release_digest']
            results = call(base + '/search?source=demo&q=fantasy')['items']
            assert results[0]['id'] == 'fantasy'
            assert results[0]['format'] == 'meanwhile.release/2'
            plan = call(base + '/plans', dict(action='install', profile_id='雾松谷', source='demo',
                                              roots=['demo/fantasy@1.0.0']))
            assert len(plan['packages']) == 5
            for p in plan['packages']:
                assert p['security']['status'] == 'untrusted' and p['security']['signers'][0]['issuer'] == key_id(author)
                pinned = call(base + '/trust', dict(package_id=p['package_id'], issuer=key_id(author),
                                                   basis='临时联调密钥', confirm=True))
                assert pinned['status'] == 'trusted'
            receipt = call(base + '/plans/' + plan['plan_id'] + '/apply', {})
            selector = dict(profile_id=receipt['profile_id'], lock_id=receipt['lock_id'])
            path = base + '/profiles/' + quote(selector['profile_id']) + '/'
            document = call(path + 'export?lock_id=' + receipt['lock_id'])
            assert document['format'] == 'meanwhile.lock/2'
            for pin in document['packages']:
                source = resource_catalog.ROOT / pin['id'] / 'package.yaml'
                manifest = resource_catalog.parse_manifest(source.read_text(encoding='utf-8'))
                assert pin['package_id'] == manifest['package_id']
                assert pin['provides'] == resource_catalog.provides(manifest)
            assert call(path + 'updates?lock_id=' + receipt['lock_id'])['items'] == []
            imported = call(base + '/import/preview', dict(profile_id='导入测试', document=document))
            assert all(p['cached'] and p['security']['status'] == 'trusted' for p in imported['packages'])
            call(base + '/plans/' + imported['plan_id'] + '/apply', {})
            bundle = call(base + '/bundles/preview', dict(**selector, source='demo', namespace='demo', id='pine',
                          version='1.0.0', license='Local demo only', rating='general', description='雾松谷整合包'))
            result = call(base + '/publish/' + bundle['plan_id'] + '/confirm', {})
            assert result['release']['kind'] == 'bundle'
            install = call(base + '/plans', dict(action='install', profile_id='整合包测试', source='demo',
                                                 roots=['demo/pine@1.0.0']))
            receipt = call(base + '/plans/' + install['plan_id'] + '/apply', {})
            locked = dict(profile_id=receipt['profile_id'], lock_id=receipt['lock_id'])
            preview = call(api + '/stories/herbalist/casting/preview', locked)
            call(api + '/saves/new', dict(name='demo', story_id='herbalist', seed=preview['seed'], **locked))
            call(api + '/saves/demo/branches/main/context')
            print(f'5 个资源包与 1 个整合包已发布、安装并开局。资源站 {remote}/ 管理台 {url}/', flush=True)
            if serve:
                signal.pause()
        finally:
            server.should_exit = True
            thread.join(4)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', action='store_true', help='Keep the demo running until interrupted')
    options = parser.parse_args()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), options.serve)
    except KeyboardInterrupt:
        pass
