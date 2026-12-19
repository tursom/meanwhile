"""Exercise mw through a real disposable v2 deployment, without legacy configuration."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from meanwhile.server.testing import ephemeral_server


@pytest.fixture(scope='module')
def client(tmp_path_factory):
    binary = tmp_path_factory.mktemp('client') / ('mw.exe' if os.name == 'nt' else 'mw')
    subprocess.run(['go', '-C', 'client', 'build', '-trimpath', '-o', str(binary), '.'], check=True)
    return binary


@pytest.fixture
def run(client, tmp_path):
    with ephemeral_server(mode='multi') as service:
        env = {k: v for k, v in os.environ.items() if not k.startswith('MW_')}
        env.update(MW_URL=service.url, MW_WORKSPACE='vault', MW_TOKEN=service.tokens['game'],
                   MW_MANAGE_TOKEN=service.tokens['manage'], MW_AUTHOR_TOKEN=service.tokens['author'],
                   MW_COLLAB_TOKEN=service.tokens['collab'], MW_SESSION_DIR=str(tmp_path / 'sessions'))

        def invoke(*args, fail=None, human=False, stdin='', trace=None):
            flags = [] if human else ['--json']
            config = env.copy()
            if trace:
                config.update(MW_EVAL_TRACE=str(trace), MW_EVAL_RUN_ID='cutover', MW_EVAL_TURN='1', MW_EVAL_CALL='1')
            proc = subprocess.run([client, *flags, *args], input=stdin, cwd=tmp_path, env=config,
                                  timeout=20, encoding='utf-8', capture_output=True)
            assert not any(secret in proc.stdout + proc.stderr for secret in service.tokens.values())
            if fail:
                assert proc.returncode and fail in proc.stderr and not proc.stdout, proc.stderr
                return
            assert not proc.returncode, proc.stderr
            assert not proc.stderr
            if human:
                return proc.stdout
            for field in ('approval', 'selection', 'delete_token'):
                assert f'"{field}":' not in proc.stdout
            return json.loads(proc.stdout)

        invoke.service = service
        yield invoke
        for path in (tmp_path / 'sessions').glob('*.json'):
            assert not any(secret in path.read_text(encoding='utf8') for secret in service.tokens.values())


CLOCK = 'std.time_stepped.'
CREATE = ('create', 'vault', '--pack', 'std.time_stepped', '--node', 'world:clock',
          '--node', 'world:a', '--node', 'world:b')
INIT = ('act', CLOCK + 'Initialize', 'clock=clock', 'now=0', 'unit=minute')


def test_cli_approval_replay_resume_and_fork(run):
    assert run('me')['scope'] == 'game'
    assert run('list')['workspaces'] == []
    assert run('catalog')['revision']
    assert run(*CREATE)['revision'] == 1
    assert run('look')['coordinate']['revision'] == 1
    assert run('act', CLOCK + 'Initialize', '--info')['confirm_required']
    run('commit', fail='预演')
    assert run(*INIT)['preview']['revision'] == 1
    assert run('show')['branches'] == {'main': 1}
    run('commit', fail='--confirm')
    run('--request-id', 'different', 'commit', '--confirm', fail='ID')
    assert run('commit', '--confirm')['revision'] == 2
    assert run('recover')['status'] == 'Committed'
    run('commit', '--confirm', fail='预演')
    assert run('inspect', 'clock')['nodes']
    assert run('around', 'clock')['nodes']
    run('--request-id', 'alarms', 'draft', 'new')
    for item, at in [('a', 3), ('b', 5)]:
        run('draft', 'add', CLOCK + 'Schedule', 'clock=clock', 'item=' + item, f'at={at}')
    assert run('draft', 'preview')['revision'] == 2
    assert run('commit')['revision'] == 3
    assert run('draft')['request_id'] == 'alarms'
    tick = ('act', CLOCK + 'Advance', 'clock=clock', 'delta=8')
    pending = run(*tick)
    for preview in (True, False):
        if not preview:
            pending = run('commit')
        for at in (3, 5):
            assert pending['status'] == 'suspended' and run('show')['branches']['main'] == 3
            task, = pending['barriers']
            assert task['input_slice']['v']['at']['v'] == at
            run('reply', task['task_id'], 'null', fail='INVALID_CONTINUATION')
            assert run('draft')['pending']['continuation'] == pending['continuation']
            pending = run('reply', task['task_id'], 'true')
        assert pending['revision'] == (3 if preview else 4)
    run('reply', task['task_id'], 'true', fail='待答')
    view = ('query', CLOCK + 'Clock', 'clock=clock')
    assert run(*view)['data']['v'][0]['v']['now']['v'] == 8
    run('fork', 'prior', '--at', '2')
    prior = ('--branch', 'prior')
    assert run(*prior, *view)['data']['v'][0]['v']['now']['v'] == 0
    assert run('timeline')['entries'][0]['revision'] == 4
    assert run(*prior, 'timeline')['entries'][0]['revision'] != 4
    snapshot = run('show')
    copied = run(*prior, 'copy', 'old')
    assert copied['branches'] == {'main': snapshot['branches']['prior']}
    assert run('--workspace', 'old', *view)['data']['v'][0]['v']['now']['v'] == 0
    run(*prior, 'act', CLOCK + 'Schedule', 'clock=clock', 'item=a', 'at=2')
    run(*prior, 'commit')
    run('delete', '--confirm', fail='VERSION_CONFLICT')
    current = run('show')
    assert current['branches']['main'] == 4 and current['branches']['prior'] > snapshot['branches']['prior']
    run('--session', 'other', 'show')
    run('delete', fail='--confirm')
    assert run('delete', '--confirm')['id'] == 'vault'
    run(*CREATE)
    run('--session', 'other', 'delete', '--confirm', fail='VERSION_CONFLICT')
    assert run('show')['branches'] == {'main': 1}


def test_session_approval_isolation_and_stale_preview(run, tmp_path):
    from evaluation.telemetry import validate_event

    run(*CREATE)
    trace = tmp_path / 'preview.jsonl'
    run(*INIT, trace=trace)
    events = [json.loads(line) for line in trace.read_text(encoding='utf8').splitlines()]
    assert [row['event'] for row in events] == ['draft.created', 'preview.completed', 'cli.finished']
    for event in events:
        validate_event(event)
    other = ('--session', 'other')
    run(*other, 'commit', '--confirm', fail='预演')
    run(*other, *INIT)
    run(*other, 'commit', '--confirm')
    run('commit', '--confirm', fail='VERSION_CONFLICT')
    assert run('draft')['status'] == 'Stale'
    assert '【坐标】' in run('look', human=True)


def test_guided_focus_lens_query_and_collab_confirmation(run):
    service = run.service
    doc = {
        'format': 'meanwhile.blueprint/2', 'pack': {'id': 'meter', 'version': 1},
        'enums': {'Level': {'values': ['low', 'high']}},
        'guide': {'title': 'Meter', 'rules': ['check'], 'role': 'reader', 'entry': ['Echo'],
                  'focus': {'who': {'type': 'ref(node)', 'default': 'a'}, 'n': {'type': 'int', 'default': 2}},
                  'lenses': {'other': {'views': ['Target']}}},
        'queries': {'Echo': {'params': {'who': 'ref(node)', 'n': 'int'}, 'guide': {'alias': 'echo'},
                             'body': [{'op': 'project', 'fields': {'chosen': 'who', 'n': 'n'}}]},
                    'Target': {'params': {'target': 'ref(node)'}, 'guide': {'bind': {'target': 'who'}},
                               'body': [{'op': 'project', 'fields': {'chosen': 'target'}}]}},
        'actions': {'Select': {'required_perm': 'approve', 'params': {'who': 'ref(node)', 'level': 'Level'},
                               'guide': {'alias': 'select', 'confirm': True, 'after': 'check result'}, 'body': []}},
    }
    packs = '/api/v2/library/packs'
    rev = service.call(packs, token='manage')['revision']
    service.call(packs + '/meter', dict(document=doc, expected_revision=rev), 'manage', method='PUT')
    run('create', 'vault', '--pack', 'meter', '--node', 's:a', '--node', 's:b')
    assert '【职责】reader' in run('look', human=True)
    assert '【职责】' not in run('look', human=True)
    run('focus', 'who=b', 'n=9007199254740993')
    row = run('query', 'echo')['data']['v'][0]['v']
    assert row['chosen']['v']['id']['id'] == 'b' and row['n']['v'] == 9007199254740993
    assert run('query', 'echo', 'who=a')['data']['v'][0]['v']['chosen']['v']['id']['id'] == 'a'
    assert run('lens', 'other')['views'][0]['data']['v'][0]['v']['chosen']['v']['id']['id'] == 'b'
    run('query', 'meter.Target', fail='target')
    assert run('query', 'meter.Target', 'target=a')['status'] == 'done'
    assert run('focus', '--clear', 'who')['focus']['bindings']['who']['v']['id']['id'] == 'a'
    assert run('act', 'select')['confirm_required']
    run('act', 'select', 'level=invalid', fail='level')
    run('act', 'select', 'who=b', 'level=high')
    assert run('draft')['commands'][0]['args']['who']['v']['id']['id'] == 'b'
    run('commit', fail='--confirm')
    result = run('commit', '--confirm')
    assert result['horizon']['coordinate']['caller_scope'] == 'collab'
    assert result['after_hints'] == ['check result']


def test_blueprint_selection_and_approval_are_session_private(run):
    run('create', 'vault', '--pack', 'std.inventory', '--node', 's:a')
    assert run('blueprints')['roots'] == ['std.inventory']
    assert run('evolve', 'resolve', 'add', 'std.clothing')['status'] == 'resolved'
    assert run('evolve', 'preview')['status'] == 'ready'
    run('evolve', 'apply', fail='--confirm')
    assert run('evolve', 'apply', '--confirm')['status'] == 'committed'
    assert run('blueprint-history')['entries']


def test_query_search_requires_explicit_evidence_reply(run):
    run('create', 'vault', '--pack', 'km.api', '--node', 's:a')
    result = run('query', 'km.api.Grounded', 'text=notes', 'created=0')
    assert result['status'] == 'needs_search'
    request, = result['requests']
    index = request['search_index']
    assert run('reply')['continuation'] == result['continuation']
    chunk = dict(kind='unavailable', search_index=index, reason='not authorized')
    reply = run('reply', index, '@-', stdin=json.dumps(chunk))
    assert reply['status'] == 'done' and not reply['complete']
    assert run('show')['branches'] == {'main': 1}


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
