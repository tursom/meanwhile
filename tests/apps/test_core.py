import json
from pathlib import Path

import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.core import (LibraryService, MeanwhileError, MeteredInferenceAdapter,
                                  OrchestrationService, Scheduler, WorkspaceUnitOfWork)
from meanwhile.apps.core.local import Create, Delete, LocalWorkspaces, NamedPosition, RestorePosition, read_packs
from meanwhile.apps.core.native import NativeEngine
from meanwhile.cli.main import main
from meanwhile.contracts import ErrorCode
from meanwhile.contracts.protocol import BarrierRequest


def test_persistent_workspace_lifecycle(tmp_path):
    engine = NativeEngine(meanwhile_v2, msgpack)
    host = LocalWorkspaces(tmp_path, engine, read_packs(Path('packs')))
    key = '../雨夜'
    info = host.create(Create(id=key, packs=['std.speech'], initial_nodes={'world': ['one']}))
    assert info['revision'] == 1 and host.list() == [key]
    assert 'std.speech.Say' in host.studio.schema(host.open(key)['docs']).ops.actions
    pos = NamedPosition(name='side', expected_rev=1)
    host.mutate(key, 'tag', pos)
    with pytest.raises(MeanwhileError) as exc:
        host.mutate(key, 'copy', NamedPosition(name='stale', expected_rev=0))
    assert exc.value.code == ErrorCode.VERSION_CONFLICT
    host.mutate(key, 'copy', pos)
    assert host.describe('side')['branches'] == {'main': 1}
    assert host.mutate(key, 'branches', pos)['branch'] == 'side'
    host.mutate(key, 'archive', pos)
    host.mutate(key, 'restore', RestorePosition(name='restored', archive='side', expected_rev=1))
    current = host.describe(key)
    restored = host.describe('restored')
    assert restored['branches'] == current['branches']
    assert restored['delete_token'] != current['delete_token']
    with pytest.raises(MeanwhileError) as exc:
        host.mutate(key, 'delete', pos)
    assert exc.value.code == ErrorCode.UNAUTHORIZED
    host.mutate(key, 'delete', Delete(expected_rev=1, confirm=True, delete_token=current['delete_token']))
    assert host.list() == ['restored', 'side']
    host.create(Create(id='new', packs=[]))
    host.mutate('new', 'fork', NamedPosition(name='other', expected_rev=0))
    assert host.mutate('new', 'copy', NamedPosition(name='partial', expected_rev=0, at=0))['branches'] == {'main': 0}


def test_library_revalidates_closure_and_locks_existing_workspaces(tmp_path):
    engine = NativeEngine(meanwhile_v2, msgpack)
    docs = LibraryService(engine, read_packs(Path('packs'))).resolve(['std.speech'])
    host = LocalWorkspaces(tmp_path, engine, docs)
    revision = host.library().catalog()['revision']
    host.create(Create(id='x', packs=['std.speech'], revision=revision))
    with pytest.raises(MeanwhileError):
        host.edit('std.spatial', None, revision)
    with pytest.raises(MeanwhileError):
        host.edit('std.speech', {**docs[-1], 'unexpected': 1}, revision)
    host.edit('std.speech', None, revision)
    with pytest.raises(MeanwhileError, match='library changed'):
        host.create(Create(id='y', packs=[], revision=revision))
    assert 'std.speech.Say' in host.studio.schema(host.open('x')['docs']).ops.actions


def test_local_cli_real_preview_conflict_replay_and_quota(tmp_path, capsys):
    def run(op, body, code=0, flags=()):
        assert main(['--root', str(tmp_path), *flags, op, 'demo', json.dumps(body)]) == code
        out = capsys.readouterr()
        if code:
            return json.loads(out.err)['error']['code']
        if op == 'verify' or '"replayed": true' in out.out:
            assert not out.err
        return json.loads(out.out)

    create = {'packs': ['std.speech'], 'initial_nodes': {'s': ['me']}}
    assert run('create', create, 1, ['--quota', '1']) == 'BUDGET_EXCEEDED'
    assert run('create', create)['revision'] == 1
    source = {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': 'me'}}}
    req = {'expected_rev': 1, 'batch': {'request_id': 'hello', 'commands': [
        {'action': 'std.speech.Say', 'scope': 's', 'args': {'source': source, 'text': {'t': 'str', 'v': 'hi'}}}]}}
    assert run('verify', req)['revision'] == 1
    assert run('turn', req)['revision'] == 2
    assert run('turn', req)['replayed']
    req['batch']['request_id'] = 'new'
    assert run('turn', req, 1) == 'VERSION_CONFLICT'


def test_inference_only_sees_slice_and_is_metered():
    class Model:
        def invoke(self, **kwargs):
            assert kwargs['prompt_slice'] == {'t': 'str', 'v': 'selected'}
            return {'t': 'bool', 'v': True}

    adapter = MeteredInferenceAdapter(Model(), max_calls=1)
    service = OrchestrationService(adapter)
    task = BarrierRequest(task_id='x', target_scope='s', reason='decision',
                          input_slice={'t': 'str', 'v': 'selected'})
    assert service.answer('u', [task]).replies['x'].v is True
    with pytest.raises(MeanwhileError, match='limit'):
        service.answer('u', [task])
    assert service.answer('other', [task]).replies['x'].v is True


def test_offline_approval_cannot_be_reused_after_recreation(tmp_path, capsys):
    def run(op, body, code=0):
        assert main(['--root', str(tmp_path), op, 'demo', json.dumps(body)]) == code
        io = capsys.readouterr()
        return json.loads(io.err if code else io.out)

    create = {'packs': ['std.time_stepped'], 'initial_nodes': {'s': ['clock']}}
    clock = {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': 'clock'}}}
    command = {'action': 'std.time_stepped.Initialize', 'scope': 's', 'args': {
        'clock': clock, 'now': {'t': 'int', 'v': 0}, 'unit': {'t': 'str', 'v': 'minute'}}}
    req = {'expected_rev': 1, 'batch': {'request_id': 'init', 'commands': [command]}}
    run('create', create)
    assert run('apply', req, 1)['error']['code'] == 'UNAUTHORIZED'
    approved = dict(req, confirm=True, approval=run('author-preview', req)['approval'])
    delete = dict(expected_rev=1, confirm=True, delete_token=run('show', {})['delete_token'])
    assert run('delete', dict(expected_rev=1, confirm=True), 1)['error']['code'] == 'SCHEMA_INVALID'
    assert run('delete', dict(delete, confirm=False), 1)['error']['code'] == 'UNAUTHORIZED'
    assert run('delete', delete)['id'] == 'demo'
    run('create', create)
    assert run('delete', delete, 1)['error']['code'] == 'VERSION_CONFLICT'
    assert run('show', {})['branches'] == {'main': 1}
    assert run('author-apply', approved, 1)['error']['code'] == 'UNAUTHORIZED'
    approved['approval'] = run('author-preview', req)['approval']
    assert run('author-apply', approved)['revision'] == 2


def test_auth_rechecked_inside_reservation_and_no_false_events():
    from contextlib import contextmanager

    events = []

    class Ports:
        reserved = False

        @contextmanager
        def reserve_disk(self, *args, **kwargs):
            self.reserved = True
            try:
                yield
            finally:
                self.reserved = False

        def check_auth_epoch(self, principal, epoch):
            assert self.reserved
            return epoch == 1

        def publish(self, **event):
            assert not self.reserved
            events.append(event)

    ports = Ports()
    unit = WorkspaceUnitOfWork(Scheduler(), ports, ports)

    def run(epoch, fn):
        return unit.run(principal='u', epoch=epoch, workspace_id='x', branch='side',
                        topic='workspace.commit', bytes_needed=1, commit=fn)

    with pytest.raises(MeanwhileError):
        run(0, lambda: pytest.fail('stale write'))
    run(1, lambda: {'status': 'suspended'})
    run(1, lambda: {'status': 'committed', 'replayed': True})
    run(1, lambda: {'revision': 3, 'view_version': [1] * 32})
    assert events == [dict(topic='workspace.commit', workspace_id='x', branch='side',
                           revision=3, view_version='sha256:' + '01' * 32)]
