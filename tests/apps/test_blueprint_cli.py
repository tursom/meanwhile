"""Run the same signed blueprint transaction through both public CLIs."""
from io import StringIO
import json
import os
import subprocess
import sys

import pytest

from meanwhile.cli.main import main
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.testing_story import client


@pytest.fixture(params=['offline', 'go'])
def invoke(request, tmp_path, monkeypatch, capsys):
    if request.param == 'offline':
        def local(op, *, fail=False, **body):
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

        yield local
        return

    binary = client()
    with ephemeral_server(store_backend='sqlite') as server:
        env = {k: v for k, v in os.environ.items() if not k.startswith('STORY_')}
        env.update(STORY_URL=server.url, STORY_MANAGE_TOKEN=server.tokens['manage'],
                   STORY_AUTHOR_TOKEN=server.tokens['author'])

        def online(op, *, fail=False, **body):
            branch = body.get('draft', body).get('branch', 'main')
            proc = subprocess.run([binary, '--workspace', 'demo', '--branch', branch, '--json', op, '-'],
                                  input=json.dumps(body), text=True, capture_output=True, env=env, timeout=75)
            assert proc.returncode == int(fail), proc.stderr
            for secret in server.tokens.values():
                assert secret not in proc.stdout + proc.stderr
            if fail:
                assert not proc.stdout
                return proc.stderr
            return json.loads(proc.stdout)

        yield online


def test_blueprint_cli_review_apply_replay_and_undo(invoke):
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
