"""Exercise the default executable through an isolated v2 deployment, without v1 configuration."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from meanwhile.server.testing import ephemeral_server


@pytest.fixture(scope='module')
def client(tmp_path_factory):
    binary = tmp_path_factory.mktemp('client') / ('story.exe' if os.name == 'nt' else 'story')
    subprocess.run(['go', '-C', 'client', 'build', '-trimpath', '-o', str(binary), '.'], check=True)
    return binary


def test_cli_approval_replay_resume_and_fork(client, tmp_path):
    with ephemeral_server(mode='multi') as service:
        env = {k: v for k, v in os.environ.items() if not k.startswith('STORY_')}
        env.update(STORY_URL=service.url, STORY_WORKSPACE='vault', STORY_TOKEN=service.tokens['game'],
                   STORY_MANAGE_TOKEN=service.tokens['manage'], STORY_AUTHOR_TOKEN=service.tokens['author'],
                   STORY_COLLAB_TOKEN=service.tokens['collab'])

        def run(cmd, body=None, *flags, fail=None):
            proc = subprocess.run([client, '--json', *flags, cmd], input=json.dumps(body) if body else '',
                                  cwd=tmp_path, env=env, timeout=15, encoding='utf-8', capture_output=True)
            assert not any(secret in proc.stdout + proc.stderr for secret in service.tokens.values())
            if fail:
                assert proc.returncode and fail in proc.stderr and not proc.stdout
                return
            assert not proc.returncode, proc.stderr
            return json.loads(proc.stdout)

        def node(name):
            return {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 'world', 'id': {'kind': 'node', 'id': name}}}

        def action(name, **args):
            return {'action': 'std.time_stepped.' + name, 'scope': 'world', 'args': dict(clock=node('clock'), **args)}

        assert run('me')['scope'] == 'game'
        assert run('list')['workspaces'] == []
        create = dict(packs=['std.time_stepped'], initial_nodes={'world': ['clock', 'alarm']},
                      revision=run('packs')['revision'])
        assert run('create', create)['revision'] == 1
        assert 'std.time_stepped.Advance' in run('studio')['ops']['actions']
        init = dict(expected_rev=1, batch=dict(request_id='start', commands=[action(
            'Initialize', now=dict(t='int', v=0), unit=dict(t='str', v='minute'))]))
        run('apply', init, fail='UNAUTHORIZED')
        preview = run('author-preview', init)
        initial = run('show')
        assert initial['branches'] == {'main': 1}
        approved = dict(init, approval=preview['approval'], confirm=True)
        run('author-apply', dict(approved, expected_rev=2), fail='UNAUTHORIZED')
        assert run('author-apply', approved)['revision'] == 2
        schedule = dict(expected_rev=2, batch=dict(commands=[action('Schedule', at=dict(t='int', v=2), item=node('alarm'))]))
        assert run('apply', schedule, '--request-id', 'alarm')['revision'] == 3
        assert run('apply', schedule, '--request-id', 'alarm')['replayed']
        pending = run('apply', dict(expected_rev=3, batch=dict(request_id='tick', commands=[
            action('Advance', delta=dict(t='int', v=4))])))
        assert pending['status'] == 'suspended' and run('show')['branches']['main'] == 3
        replies = {r['task_id']: dict(t='bool', v=True) for r in pending['barriers']}
        response = dict(continuation=pending['continuation'], payload=dict(kind='barrier_replies', replies=replies))
        run('author-resume', response, fail='INVALID_CONTINUATION')
        assert run('resume', response)['revision'] == 4
        run('resume', response, fail='INVALID_CONTINUATION')
        view = dict(query='std.time_stepped.Clock', params=dict(clock=node('clock')))
        assert run('query', view)['data']['v'][0]['v']['now']['v'] == 4
        run('fork', dict(name='prior', at=2, expected_rev=4))
        assert run('context', view, '--branch', 'prior')['data']['v'][0]['v']['now']['v'] == 0
        assert run('timeline')['entries'][0]['revision'] == 4
        assert run('timeline', None, '--branch', 'prior')['entries'][0]['revision'] != 4
        snapshot = run('show')
        prior = snapshot['branches']['prior']
        copied = run('copy', dict(name='old', expected_rev=prior), '--branch', 'prior')
        assert copied['branches'] == {'main': prior}
        env['STORY_WORKSPACE'] = 'old'
        assert run('query', view)['data']['v'][0]['v']['now']['v'] == 0
        env['STORY_WORKSPACE'] = 'vault'
        delete = dict(expected_rev=4, confirm=True, delete_token=snapshot['delete_token'])
        run('apply', dict(schedule, expected_rev=prior), '--branch', 'prior', '--request-id', 'prior-alarm')
        run('delete', delete, fail='VERSION_CONFLICT')
        current = run('show')
        assert current['branches']['main'] == 4 and current['branches']['prior'] > prior
        assert run('delete', dict(delete, delete_token=current['delete_token']))['id'] == 'vault'
        run('create', create)
        run('delete', dict(expected_rev=1, confirm=True, delete_token=initial['delete_token']), fail='VERSION_CONFLICT')
        assert run('show')['branches'] == initial['branches']
        run('author-apply', approved, fail='UNAUTHORIZED')


def test_published_protocol_is_complete():
    from meanwhile.contracts import ErrorCode
    from meanwhile.contracts.guidance.story import COMMIT_CONSTRAINTS, Envelope
    from meanwhile.apps.core.local import read_packs
    from meanwhile.sdk import compile_blueprint
    from meanwhile.server import create_app

    data = json.loads(Path('schema/protocols.json').read_text(encoding='utf8'))
    assert data.keys() == {'version', 'error_codes', 'guide_constraint_codes', 'queries',
                           'cli_operations', 'building_schema', 'telemetry_schema'}
    assert data['version'] == '2' and data['error_codes'] == list(ErrorCode)
    assert data['guide_constraint_codes'] == sorted(COMMIT_CONSTRAINTS)
    assert len(COMMIT_CONSTRAINTS) >= 18 and data['building_schema'] == Envelope.model_json_schema()
    compiled = compile_blueprint(read_packs(Path('packs')))
    assert {row['name'] for row in data['cli_operations'] if 'params' in row} == set(compiled.ops.actions)
    assert {row['name'] for row in data['queries'] if 'params' in row} == set(compiled.ops.queries) | set(compiled.views)
    assert json.loads(Path('schema/openapi.json').read_text(encoding='utf8')) == create_app().openapi()
