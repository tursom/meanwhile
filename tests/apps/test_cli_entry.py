"""Exercise the same launcher used by the console script and the source checkout."""
from importlib import metadata
import json
from pathlib import Path
from unittest.mock import Mock
from urllib.request import ProxyHandler, build_opener

import pytest

from meanwhile import resources
from meanwhile.cli.main import main
from meanwhile.server import create_app
from meanwhile.server.testing import RunningServer, serve
from web import serve as dev


def test_version_and_help(monkeypatch, capsys):
    version = Mock(return_value='1.2.3')
    monkeypatch.setattr(metadata, 'version', version)
    with pytest.raises(SystemExit) as exit:
        main(['--version'])
    assert exit.value.code == 0
    version.assert_called_once_with('meanwhile-server')
    assert capsys.readouterr().out.strip() == 'meanwhile-server 1.2.3'
    for command, options in [([], ['serve', 'packs', '--version', '--follow']),
                             (['serve'], ['--api-only', '--port', '--login', '--packs', '--root'])]:
        with pytest.raises(SystemExit) as exit:
            main([*command, '--help'])
        assert exit.value.code == 0
        help_text = capsys.readouterr().out
        assert all(option in help_text for option in options)


def test_offline_and_factory_ignore_cwd_unless_explicit(tmp_path, monkeypatch, capsys):
    checkout = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(tmp_path)
    Path('packs').mkdir()
    Path('web/dist').mkdir(parents=True)
    assert resources.studio_dir() == checkout / 'web/dist'
    assert create_app(root=tmp_path).state.deployment.packs == checkout / 'packs'
    assert create_app(root=tmp_path, packs=Path('packs')).state.deployment.packs == Path('packs')

    args = ['--root', str(tmp_path / 'offline')]
    assert main([*args, 'packs']) == 0
    assert 'std.speech' in {row['id'] for row in json.loads(capsys.readouterr().out)['packs']}
    assert main([*args, '--packs', 'packs', 'packs']) == 0
    assert json.loads(capsys.readouterr().out)['packs'] == []


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    # A wheel alongside a checkout and a third, unrelated working directory.
    here = tmp_path / 'checkout/meanwhile/resources'
    (here / 'packs').mkdir(parents=True)
    monkeypatch.setattr(resources, '_HERE', here)
    monkeypatch.setattr(dev, 'ROOT', tmp_path / 'checkout')
    (dev.ROOT / 'pyproject.toml').touch()
    (dev.ROOT / 'packs').mkdir()
    (dev.ROOT / 'web/dist').mkdir(parents=True)
    (dev.ROOT / 'web/dist/index.html').write_text('development')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr('getpass.getpass', lambda prompt: 'test-only-password')
    run = Mock()
    monkeypatch.setattr('uvicorn.run', run)
    return run


def test_default_server_uses_bundled_resources_and_requires_password(launcher, tmp_path):
    dist = resources._HERE / 'studio'
    dist.mkdir()
    (dist / 'index.html').write_text('bundled')
    assert main(['serve']) == 0
    app, = launcher.call_args.args
    launcher.assert_called_once_with(app, host='127.0.0.1', port=8766, workers=1, proxy_headers=False)
    assert app.state.deployment.root == tmp_path / '.meanwhile-studio'
    assert app.state.deployment.packs == resources._HERE / 'packs'
    with serve(app) as url:
        with build_opener(ProxyHandler({})).open(url, timeout=5) as response:
            assert response.read() == b'bundled'
        server = RunningServer(url, {})
        server.call('/api/v2/missing', token=None, expected=404)
        server.call('/api/v2/auth/login', {}, None, expected=401)
        assert server.call('/api/v2/auth/login', {'password': 'test-only-password'}, None)['token']


def test_api_only_skips_studio_and_accepts_overrides(launcher, tmp_path, monkeypatch):
    monkeypatch.setattr(resources, 'studio_dir', lambda: pytest.fail('unexpected Studio lookup'))
    packs = tmp_path / 'custom'
    packs.mkdir()
    assert main(['serve', '--api-only', '--port', '9876', '--root', 'server', '--login', 'tester',
                 '--packs', str(packs)]) == 0
    app, = launcher.call_args.args
    assert launcher.call_args.kwargs['port'] == 9876
    assert app.state.deployment.root == tmp_path / 'server'
    assert app.state.deployment.packs == packs
    with serve(app) as url:
        server = RunningServer(url, {})
        server.call('/', token=None, expected=404)
        server.call('/api/v2/auth/login', {}, None, expected=401)
        assert server.call('/api/v2/auth/login', {'login': 'tester', 'password': 'test-only-password'}, None)['token']


def test_missing_studio_reports_recovery_before_password_prompt(launcher, monkeypatch, capsys):
    (resources._HERE / 'studio').mkdir()
    monkeypatch.setattr('getpass.getpass', lambda prompt: pytest.fail('unexpected password prompt'))
    with pytest.raises(SystemExit) as exit:
        main(['serve'])
    assert exit.value.code == 2
    assert '--api-only' in capsys.readouterr().err
    launcher.assert_not_called()


def test_web_serve_stays_on_checkout(launcher, tmp_path):
    (resources._HERE / 'studio').mkdir()
    assert dev.main([]) == 0
    app, = launcher.call_args.args
    assert app.state.deployment.packs == dev.ROOT / 'packs'
    for mounted in (app, dev.mount_studio(create_app(root=tmp_path))):
        assert mounted.routes[-1].app.directory == dev.ROOT / 'web/dist'


@pytest.mark.parametrize('password', ['short', ' ' * 12, 'x' * 257])
def test_invalid_password_never_starts_server(launcher, monkeypatch, password):
    monkeypatch.setattr('getpass.getpass', lambda prompt: password)
    with pytest.raises(SystemExit) as exit:
        main(['serve', '--api-only'])
    assert exit.value.code == 2
    launcher.assert_not_called()
