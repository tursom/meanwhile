"""Run with `python -I` inside a clean virtualenv containing the built wheels."""
from contextlib import chdir
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

import meanwhile
import meanwhile_v2
from meanwhile.cli.main import main
from meanwhile.server.testing import RunningServer, serve


def check_studio(app, **options):
    assert options['host'] == '127.0.0.1' and options['workers'] == 1
    with serve(app) as url:
        http = build_opener(ProxyHandler({}))
        with http.open(url + '/', timeout=10) as response:
            html = response.read().decode()
        assets = re.findall(r'(?:src|href)="(/assets/[^"?]+)"', html)
        assert any(path.endswith('.js') for path in assets), html
        for path in assets:
            with http.open(url + path, timeout=10) as response:
                assert response.read() and response.headers.get_content_type() != 'text/html'
        client = RunningServer(url, {})
        login = client.call('/api/v2/auth/login', {'login': 'local', 'password': 'test-only-password'}, None)
        result = client.call('/api/v2/workspaces', dict(id='web', packs=['std.speech'],
                            initial_nodes={'main': ['speaker']}), login['token'])
        assert result['revision'] == 1
        source = dict(t='ref', v=dict(origin='persistent', scope='main', id=dict(kind='node', id='speaker')))
        command = dict(action='std.speech.Say', scope='main', args=dict(source=source, text=dict(t='str', v='hi')))
        batch = dict(request_id='smoke', commands=[command])
        applied = client.call('/api/v2/workspaces/web/apply', dict(expected_rev=1, batch=batch), login['token'])
        assert applied['revision'] == 2
        client.call('/api/v2/workspaces', dict(id='km', packs=['km.api']), login['token'])
        config = client.call('/api/v2/workspaces/km/studio-config', token=login['token'])
        view_id = 'api-commit-bridge'
        assert any(module.get('view') == view_id for preset in config['configs']
                   for module in preset['modules'].values()), config['warnings']
        summary = next(view for view in config['views'] if view['id'] == view_id)
        bundle = client.call(f'/api/v2/workspaces/km/studio-views/{view_id}', token=login['token'])
        assert bundle['manifest'] == summary and bundle['html']
        assert sha256(bundle['html'].encode()).hexdigest() == summary['sha256']


def smoke():
    for module in (meanwhile, meanwhile_v2):
        assert Path(module.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), module
    release = version('meanwhile-server')
    assert release == version('meanwhile-v2') == version('meanwhile-mwc')
    # No checkout, global mwc, zstd, Node or Rust available to the launcher.
    scripts = Path(sysconfig.get_path('scripts'))
    os.environ.update(PATH=str(scripts), PYTHONUTF8='1')
    os.environ.pop('PYTHONPATH', None)

    def run(name, *args):
        executable = scripts / (name + '.exe' if os.name == 'nt' else name)
        return subprocess.check_output([executable, *args], encoding='utf8', timeout=60).strip()

    assert run('mwc', '--version') == f'mwc {release}'
    assert run('meanwhile', '--version') == f'meanwhile-server {release}'
    assert '--api-only' in run('meanwhile', 'serve', '--help')
    catalog = json.loads(run('meanwhile', '--root', 'offline', 'packs'))
    assert {'std.time_stepped', 'std.inventory', 'km.api'} <= {p['id'] for p in catalog['packs']}
    for backend in ('blobdb', 'sqlite'):
        def cli(op, key, **body):
            return json.loads(run('meanwhile', '--root', backend, '--backend', backend,
                                  op, key, json.dumps(body)))

        cli('create', 'demo', packs=['std.inventory'], initial_nodes={'main': ['player']})
        cli('archive', 'demo', name='backup', expected_rev=1)
        cli('restore', 'demo', name='restored', archive='backup', expected_rev=1)
        cli('copy', 'demo', name='copied', expected_rev=1)
        for key in ('restored', 'copied'):
            assert cli('show', key)['branches']['main'] == 1

    # Substitute only the interactive prompt and the blocking run loop. Use a
    # real uvicorn listener on an OS-assigned loopback port for HTTP requests.
    with patch('getpass.getpass', return_value='test-only-password'), \
            patch('uvicorn.run', side_effect=check_studio) as listener:
        assert main(['serve', '--root', 'studio']) == 0
        listener.assert_called_once()
    print(f'Meanwhile {release}: installed wheel smoke test passed')


if __name__ == '__main__':
    if not __debug__ or not sys.flags.isolated or sys.prefix == sys.base_prefix:
        raise SystemExit('Use python -I (without -O) in a fresh virtualenv')
    with TemporaryDirectory() as tmp, chdir(tmp):
        smoke()
