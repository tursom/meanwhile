"""End-to-end CLI checks for directory packages. All inputs live in tmp_path."""
import json
import subprocess

import pytest

from meanwhile.sdk.mw import executable


def run(*args, ok=True, stdin=''):
    result = subprocess.run([executable(), *args], input=stdin, capture_output=True, encoding='utf8', timeout=15)
    if ok:
        assert result.returncode == 0, result.stderr
        return result.stdout
    assert result.returncode != 0 and not result.stdout, result.stdout
    return result.stderr


def package(path, name, version=1, deps=''):
    path.mkdir(parents=True)
    (path / 'pack.toml').write_text(f"[package]\nname='{name}'\nversion={version}\n[dependencies]\n{deps}", 'utf8')
    return path


def test_export_summary_and_analysis_are_package_scoped(tmp_path):
    base = package(tmp_path / 'g/base', 'demo.base', 3)
    (base / 'base.mw').write_text('fn positive(x:int) -> bool { return x > 0 }', 'utf8')
    app = package(tmp_path / 'g/app', 'demo.app', deps='"demo.base" = 3\n')
    action = '''action Finish(job: node, points: int) requires write {
        guard job:Job.state == 'open' and demo.base::positive(points)
        set job:Job.state = 'done'
    }'''
    model = "enum State { 'open', 'done' }\ncomponent Job on node { state: State }"
    (app / 'model.mw').write_text(model, 'utf8')
    (app / 'blueprint.mw').write_text(action, 'utf8')
    (app / 'drafts').mkdir()
    (app / 'drafts/broken.mw').write_text('invalid', 'utf8')
    old = f'pack demo.app @1\nuse demo.base @3\n{action}\n{model}'
    expected = json.loads(run('export', '-', stdin=old))
    assert 'pack.toml:5:' in run('check', app, ok=False)
    summary = run('check', '-', '--dep', base, '--summary', stdin=old)
    for path in (app, app / 'model.mw', app / 'blueprint.mw', app / 'pack.toml'):
        assert json.loads(run('export', path)) == expected
        assert run('check', path, '--dep', base / 'base.mw', '--summary') == summary
    assert run('check', '--packs', tmp_path, '--summary') == summary
    assert json.loads(run('export', '--packs', tmp_path))[0] == expected
    args = (app / 'model.mw', '--dep', base / 'pack.toml', '--field', 'Job.state')
    report = json.loads(run('inspect', *args))
    assert report['field_span']['file'] == 'model.mw'
    assert 'blueprint.mw:L3' in run('diagram', *args)
    (app / 'model.mw').write_text('broken', 'utf8')
    assert run('syntax', app / 'blueprint.mw') == ''
    assert 'model.mw:1:' in run('check', app / 'blueprint.mw', ok=False)


def test_manifest_and_member_diagnostics(tmp_path):
    app = package(tmp_path / 'g/a', 'demo.a', deps='"demo.b" = 2')
    (app / 'a.mw').write_text('component C on node { n: int }', 'utf8')
    assert 'pack.toml:5:' in run('check', app, ok=False)
    base = package(tmp_path / 'g/b', 'demo.b')
    (base / 'b.mw').write_text('component B on node {}', 'utf8')
    assert 'pack.toml:5:' in run('check', app, '--dep', base, ok=False)
    (base / 'pack.toml').write_text('[package]\nname="demo.b"\nversion=2\n[dependencies]\n"demo.a"=1', 'utf8')
    assert 'cyclic' in run('check', '--packs', tmp_path, ok=False)
    (app / 'b.mw').write_text('// 一\ncomponent C on node {}', 'utf8')
    error = run('export', app, ok=False)
    assert 'a.mw:1:' in error and 'b.mw:2:' in error
    (app / 'b.mw').write_text('pack demo.a @1', 'utf8')
    assert 'pack.toml' in run('export', app, ok=False)


def test_directory_errors_never_fall_back_to_another_format(tmp_path):
    app = package(tmp_path / 'g/a', 'demo.a')
    assert run('syntax', app / 'pack.toml') == ''
    assert '.mw' in run('export', '--packs', tmp_path, ok=False)
    (app / 'x.mw').write_text('component C on node {}', 'utf8')
    (app / 'blueprint.yaml').write_text('invalid', 'utf8')
    for args in [(app,), (app / 'x.mw',), ('--packs', tmp_path)]:
        assert 'blueprint.yaml' in run('export', *args, ok=False)
    (app / 'blueprint.yaml').unlink()
    (app / 'x.mw').write_bytes(b'\xff')
    assert 'x.mw' in run('export', app, ok=False)
    (app / 'x.mw').unlink()
    (app / 'x.mw').mkdir()
    assert 'regular file' in run('export', app, ok=False)


def test_symlink_not_imported(tmp_path):
    app = package(tmp_path / 'g/a', 'demo.a')
    outside = tmp_path / 'secret.txt'
    outside.write_text('component C on node {}', 'utf8')
    try:
        (app / 'borrowed.mw').symlink_to(outside)
    except OSError:
        pytest.skip('symlinks unavailable')
    assert 'symbolic link' in run('export', '--packs', tmp_path, ok=False)
