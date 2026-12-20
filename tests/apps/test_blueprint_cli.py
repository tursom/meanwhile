"""Run the same signed blueprint transaction through both public CLIs."""
from io import StringIO
import json
import subprocess
import sys

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from meanwhile.cli.main import main
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.testing_story import client


def test_mw_blueprint_review_apply_replay_and_undo(tmp_path):
    # mw keeps the signed proofs private. Exercise replay by losing the first
    # successful receipt, not by extracting the proofs from the session file.
    receipts = []

    async def drop_first(request, call_next):
        response = await call_next(request)
        if not receipts and request.url.path.endswith('/blueprints/apply') and response.status_code == 200:
            receipts.append(json.loads(b''.join([chunk async for chunk in response.body_iterator])))
            return JSONResponse({'error': {'code': 'INTERNAL', 'detail': 'lost receipt', 'written': None,
                                           'span': None, 'context': {}}}, status_code=502)
        return response

    with ephemeral_server(store_backend='sqlite') as server:
        server.app.middleware_stack = BaseHTTPMiddleware(server.app.middleware_stack, dispatch=drop_first)
        env = dict(MW_URL=server.url, MW_WORKSPACE='demo', MW_BRANCH='trial', MW_SESSION_DIR=str(tmp_path / 'sessions'),
                   MW_MANAGE_TOKEN=server.tokens['manage'], MW_AUTHOR_TOKEN=server.tokens['author'])

        def mw(*args, error=None, draft=None):
            proc = subprocess.run([client(), '--json', *args], cwd=tmp_path, input=json.dumps(draft) if draft else '',
                                  encoding='utf8', capture_output=True, env=env, timeout=75)
            assert proc.returncode == int(error is not None), proc.stderr
            for secret in server.tokens.values():
                assert secret not in proc.stdout + proc.stderr
            if error:
                assert not proc.stdout and error in proc.stderr, proc.stderr
                return
            result = json.loads(proc.stdout)
            assert 'selection' not in result and 'approval' not in result
            return result

        initial = mw('create', 'demo', '--pack', 'std.inventory', '--node', 'main:person')
        mw('--branch', 'main', 'branches', 'trial', '--expected-rev', str(initial['revision']))
        before = mw('blueprints')
        candidate = next(c for c in mw('blueprint-updates')['candidates'] if c['id'] == 'std.clothing')
        change = dict(op='add', id=candidate['id'], version=candidate['version'], candidate_digest=candidate['digest'])
        draft = dict(branch='trial', expected_rev=before['revision'], source_lock_id=before['lock_id'],
                     request_id='install-1', changes=[change], migration_params={}, accepted_losses=[],
                     installation=[{'id': candidate['id'], 'mode': 'rules_only'}])
        assert mw('evolve', 'resolve', '@-', draft=draft)['status'] == 'resolved'
        report = mw('evolve', 'preview')
        assert report['status'] == 'ready' and report['revision'] == before['revision']
        mw('evolve', 'apply', error='--confirm')
        mw('--request-id', 'changed', 'evolve', 'apply', '--confirm', error='请求 ID')
        assert mw('blueprints') == before
        mw('evolve', 'apply', '--confirm', error='原样重试')
        receipt, = receipts
        assert receipt['status'] == 'committed' and not receipt['replayed']
        assert mw('evolve', 'apply', '--confirm') == dict(receipt, replayed=True)
        after = mw('blueprints')
        assert after['revision'] == receipt['revision'] and after['lock_id'] == receipt['target_lock_id']
        assert after['undo_available']
        assert mw('blueprints', '--at', str(before['revision']))['lock_id'] == before['lock_id']

        def schemas(branch, revision):
            return server.call(f'/api/v2/workspaces/demo/studio?branch={branch}&at={revision}', token='manage')['schemas']

        assert 'std.clothing.Attire' in schemas('trial', after['revision'])
        assert 'std.clothing.Attire' not in schemas('trial', before['revision'])
        assert 'std.clothing.Attire' not in schemas('main', initial['revision'])
        mw('undo', '--expected-rev', str(after['revision']), error='GUARD_REJECTED')
        assert mw('evolve', 'resolve', 'undo_blueprint')['status'] == 'resolved'
        assert mw('evolve', 'preview')['status'] == 'ready'
        restored = mw('evolve', 'apply', '--confirm')
        assert restored['target_lock_id'] == before['lock_id']
        page = mw('blueprint-history', '--limit', '1')
        assert page['entries'][0]['revision'] == restored['revision'] and page['next_cursor'] is not None
        earlier = mw('blueprint-history', '--cursor', page['next_cursor'], '--limit', '1')
        assert earlier['entries'][0]['revision'] == receipt['revision']


def test_offline_blueprint_review_apply_replay_and_undo(tmp_path, monkeypatch, capsys):
    def invoke(op, *, fail=False, **body):
        monkeypatch.setattr(sys, 'stdin', StringIO(json.dumps(body, indent=2)))
        code = main(['--root', str(tmp_path), '--backend', 'sqlite', op, 'demo', '-'])
        out, err = capsys.readouterr()
        assert code == int(fail), err
        for field in ('selection', 'approval'):
            if field in body:
                assert body[field] not in err
        if fail:
            assert not out
            return json.loads(err)['error']['code']
        result = json.loads(out)
        if op == 'blueprint-apply' and not result['replayed']:
            event = json.loads(err)
            assert event['topic'] == 'workspace.commit' and event['branch'] == body['draft']['branch']
            assert event['revision'] == result['revision']
        elif op.startswith('blueprint') or op == 'studio':
            assert not err
        return result

    initial = invoke('create', packs=['std.inventory'], initial_nodes={'main': ['person']})
    invoke('branches', name='trial', expected_rev=initial['revision'])
    before = invoke('blueprints', branch='trial')
    updates = invoke('blueprint-updates', branch='trial')
    candidate = next(c for c in updates['candidates'] if c['id'] == 'std.clothing')
    change = dict(op='add', id=candidate['id'], version=candidate['version'], candidate_digest=candidate['digest'])
    draft = dict(branch='trial', expected_rev=before['revision'], source_lock_id=before['lock_id'],
                 request_id='install-1', changes=[change], migration_params={}, accepted_losses=[],
                 installation=[{'id': candidate['id'], 'mode': 'rules_only'}])

    def review(original):
        resolved = invoke('blueprint-resolve', draft=original)
        assert resolved['status'] == 'resolved'
        selected = dict(draft=original, selection=resolved['selection'])
        report = invoke('blueprint-preview', **selected)
        assert report['status'] == 'ready' and report['revision'] == original['expected_rev']
        return dict(**selected, approval=report['approval'])

    approved = review(draft)
    invoke('blueprint-apply', **approved, confirm=False, fail=True)
    invoke('blueprint-apply', **{**approved, 'draft': dict(draft, request_id='changed')}, confirm=True, fail=True)
    assert invoke('blueprints', branch='trial') == before
    receipt = invoke('blueprint-apply', **approved, confirm=True)
    assert receipt['status'] == 'committed' and not receipt['replayed']
    assert invoke('blueprint-apply', **approved, confirm=True) == dict(receipt, replayed=True)
    after = invoke('blueprints', branch='trial')
    assert after['revision'] == receipt['revision'] and after['lock_id'] == receipt['target_lock_id']
    assert after['undo_available']
    assert invoke('blueprints', branch='trial', at=before['revision'])['lock_id'] == before['lock_id']
    assert 'std.clothing.Attire' in invoke('studio', branch='trial', at=after['revision'])['schemas']
    assert 'std.clothing.Attire' not in invoke('studio', branch='trial', at=before['revision'])['schemas']
    assert 'std.clothing.Attire' not in invoke('studio', branch='main')['schemas']
    assert 'GUARD_REJECTED' in invoke('undo', branch='trial', expected_rev=after['revision'], fail=True)
    undo = review(dict(branch='trial', expected_rev=after['revision'], source_lock_id=after['lock_id'],
                       request_id='undo-1', changes=[{'op': 'undo_blueprint'}]))
    restored = invoke('blueprint-apply', **undo, confirm=True)
    assert restored['target_lock_id'] == before['lock_id']
    page = invoke('blueprint-history', branch='trial', limit=1)
    assert page['entries'][0]['revision'] == restored['revision'] and page['next_cursor'] is not None
    earlier = invoke('blueprint-history', branch='trial', cursor=page['next_cursor'], limit=1)
    assert earlier['entries'][0]['revision'] == receipt['revision']


def test_offline_blueprint_private_input(tmp_path, capsys, monkeypatch):
    args = ['--root', str(tmp_path), '--backend', 'sqlite']
    assert main([*args, 'create', 'demo', '{"packs":[]}']) == 0
    capsys.readouterr()
    for op in ('blueprint-preview', 'blueprint-apply'):
        malformed = json.dumps({'draft': {}, 'selection': 'private-selection', 'approval': 'private-approval'})
        for arg in (malformed, '-'):
            monkeypatch.setattr(sys, 'stdin', StringIO(malformed))
            assert main([*args, op, 'demo', arg]) == 1
            out, err = capsys.readouterr()
            assert not out and 'private-' not in err
            error = json.loads(err)['error']
            assert error['code'] == 'SCHEMA_INVALID' and error['written'] is False
    for body in ({'at': True}, {'at': -1}, {'branch': ''}, {'unknown': 'field'}):
        assert main([*args, 'studio', 'demo', json.dumps(body)]) == 1
        assert json.loads(capsys.readouterr().err)['error']['code'] == 'SCHEMA_INVALID'
