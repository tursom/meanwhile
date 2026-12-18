import json
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.local import Create, usage
from meanwhile.apps.core.workspace import canonical
from meanwhile.contracts import ErrorCode
from meanwhile.server.jobs import ImportWorkspace, SyncBatch
from meanwhile.server.routers.execution import Apply, Resume
from meanwhile.server.testing import ephemeral_server

from meanwhile.server.tests.test_http import CREATE, ROOT, W, command, node


@pytest.mark.parametrize('backend', ['blobdb', 'sqlite'])
def test_actual_size_before_publish_and_reclaim_over_quota(monkeypatch, backend):
    with ephemeral_server(store_backend=backend) as s:
        deployment = s.app.state.deployment
        host = deployment.tenant(s.call('/api/v2/me')['principal']).host
        body = Create.model_validate(dict(CREATE, initial_nodes={'s': [f'n{i}' for i in range(5000)]}))
        estimate = 65536 + len(canonical(body.model_dump())) + len(canonical(host.library().resolve(body.packs)))
        before = usage(host.root)
        deployment.quota = before + estimate
        assert s.call(ROOT, body.model_dump(), 'manage', 429)['error']['written'] is False
        assert s.call(ROOT, token='manage')['workspaces'] == []
        assert usage(host.root) == before

        deployment.quota = 1 << 30
        created = s.call(ROOT, body.model_dump(), 'manage')
        assert usage(host.root) - before > estimate
        s.call(W + '/archive', dict(name='backup', expected_rev=1), 'manage')
        before = usage(host.root)
        # Simulate a small estimate for both a clone and a compressed archive.
        # Real quota accounting still sees every staged file.
        monkeypatch.setattr('meanwhile.server.host.usage', lambda path: 0)
        deployment.quota = usage(host.root, reserve=True) + 66000
        for op, extra in [('copy', {}), ('restore', {'archive': 'backup'})]:
            s.call(W + '/' + op, dict(name='new', expected_rev=1, **extra), 'manage', 429)
            assert s.call(ROOT, token='manage')['workspaces'] == ['demo']
            assert usage(host.root) == before

        deployment.quota = 0
        delete = dict(expected_rev=1, confirm=True, delete_token=created['delete_token'])
        s.call(W, delete, 'game', 403, method='DELETE')
        s.call(W, dict(delete, confirm=False), 'manage', 401, method='DELETE')
        s.call(W, dict(delete, delete_token='stale'), 'manage', 409, method='DELETE')
        assert s.call(W, token='manage')['branches'] == {'main': 1}
        s.call(W, delete, 'manage', method='DELETE')
        assert s.call(ROOT, token='manage')['workspaces'] == []
        assert usage(host.root) < before


@pytest.mark.parametrize('route', ['apply', 'resume', 'sync'])
@pytest.mark.parametrize('backend', ['blobdb', 'sqlite'])
def test_bulk_quota_rolls_back_store_receipt_and_event(route, backend):
    with ephemeral_server(store_backend=backend) as s:
        uid = s.call('/api/v2/me')['principal']
        deployment = s.app.state.deployment
        host = deployment.tenant(uid).host
        jobs = s.app.state.jobs
        docs = host.library().resolve(['std.time_stepped'])
        if route == 'sync':
            docs[0]['actions']['Schedule']['required_perm'] = 'system_sync'
        items = [f'n{i}' for i in range(500)]
        info = jobs.import_workspace(uid, ImportWorkspace(id='demo', source='clock', options=dict(
            docs=docs, initial_nodes={'s': ['clock', *items]})))
        init = command(1, 'init', 'std.time_stepped.Initialize', clock=node('clock'),
                       now=dict(t='int', v=0), unit=dict(t='str', v='minute'))
        author = W + '/story/author/'
        trial = s.call(author + 'preview', init, 'author')
        s.call(author + 'apply', dict(init, approval=trial['approval'], confirm=True), 'author')
        commands = [dict(action='std.time_stepped.Schedule', scope='s', args=dict(
            item=node(item), clock=node('clock'), at=dict(t='int', v=i + 1))) for i, item in enumerate(items)]
        body = dict(expected_rev=2, batch=dict(request_id='bulk', commands=commands))

        def suspend():
            pending = s.call(W + '/apply', body)
            task, = pending['barriers']
            return Resume(continuation=pending['continuation'], payload=dict(
                kind='barrier_replies', replies={task['task_id']: dict(t='bool', v=True)}))

        if route == 'resume':
            commands.append(dict(action='std.time_stepped.Advance', scope='s', args=dict(
                clock=node('clock'), delta=dict(t='int', v=1))))
            request = suspend()
        elif route == 'sync':
            request = SyncBatch(id='demo', event_id='bulk', source_lock=info['source_lock'],
                                expected_rev=2, commands=commands)
        else:
            request = Apply.model_validate(body)

        # Exactly enough to pass the host's original preflight.
        deployment.quota = usage(host.root, reserve=True) + 65536 + len(canonical(request.model_dump()))
        events = Request(s.url + '/api/v2/events', headers={'Authorization': 'Bearer ' + s.tokens['game']})
        with build_opener(ProxyHandler({})).open(events, timeout=10) as stream:
            assert stream.readline().startswith(b': ready')
            stream.readline()
            if route == 'sync':
                with pytest.raises(MeanwhileError) as failure:
                    jobs.sync(uid, request)
                error = failure.value.envelope()['error']
            else:
                error = s.call(W + '/' + route, request.model_dump(), expected=429)['error']
            assert error['code'] == ErrorCode.BUDGET_EXCEEDED and error['written'] is False
            assert usage(host.root) <= deployment.quota
            assert host.describe('demo')['branches'] == {'main': 2}
            host.engine.close('demo')
            assert host.describe('demo')['branches'] == {'main': 2}
            assert usage(host.root) <= deployment.quota
            deployment.quota = 1 << 30
            # A branch event fences all earlier publications on this SSE stream.
            s.call(W + '/branches', dict(expected_rev=2, name='side'), 'manage')
            assert json.loads(stream.readline().removeprefix(b'data: '))['topic'] == 'workspace.branches'
            stream.readline()
            if route == 'sync':
                result = jobs.sync(uid, request)
            elif route == 'resume':
                result = s.call(W + '/resume', suspend().model_dump())
            else:
                result = s.call(W + '/apply', body)
            assert not result['replayed'] and result['revision'] == host.describe('demo')['branches']['main']
            assert json.loads(stream.readline().removeprefix(b'data: '))['topic'] == 'workspace.commit'
