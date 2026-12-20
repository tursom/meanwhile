from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from urllib.request import Request, build_opener, ProxyHandler

from fastapi import APIRouter
import portalocker
import pytest

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.local import Create
from meanwhile.contracts import ErrorEnvelope
from meanwhile.server import create_app
from meanwhile.server.policy import audit_route_policies, policy
from meanwhile.server.testing import RunningServer, ephemeral_server, serve

API = '/api/v2'
ROOT = API + '/workspaces'
W = ROOT + '/demo'
PACKS = API + '/library/packs'
CREATE = {'id': 'demo', 'packs': ['std.speech', 'std.time_stepped', 'km.api'],
          'initial_nodes': {'s': ['clock', 'alarm']}}


def node(name):
    return {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': name}}}


def command(rev, rid, action='std.speech.Say', **args):
    args = args or {'text': {'t': 'str', 'v': rid}, 'source': node('clock')}
    return {'expected_rev': rev, 'batch': {'request_id': rid, 'commands': [
        {'action': action, 'scope': 's', 'args': args}]}}


@pytest.fixture
def server():
    with ephemeral_server() as s:
        assert s.call(ROOT, CREATE, 'manage')['revision'] == 1
        yield s


def test_audit_covers_excluded_and_nested_routes(tmp_path):
    app = create_app(root=tmp_path)
    spec = app.openapi()
    assert len(spec['paths']) == 44
    assert sum(len(p) for p in spec['paths'].values()) == 51
    assert set(spec['paths'][ROOT + '/{id}/horizon']) == {'post'}
    assert set(spec['paths'][ROOT + '/{id}/affordances/{op}']) == {'post'}
    assert set(spec['paths'][ROOT + '/{id}/graph']) == {'post'}
    assert set(spec['paths'][ROOT + '/{id}/studio-views/{view_id}']) == {'get'}
    for group in spec['paths'].values():
        for endpoint in group.values():
            assert endpoint['responses']['default']['content']['application/json']['schema'] == {
                '$ref': '#/components/schemas/ErrorEnvelope'}
    router = APIRouter()
    router.add_api_route('/unmarked', lambda: None, include_in_schema=False)
    app.include_router(router, prefix=API)
    with pytest.raises(RuntimeError, match='unmarked'):
        audit_route_policies(app)


@pytest.mark.parametrize('backend', ['blobdb', 'sqlite'])
def test_shutdown_releases_stores_even_with_retained_host_and_error(tmp_path, backend):
    app = create_app(root=tmp_path, store_backend=backend)
    with serve(app):
        host = app.state.deployment.tenant('owner').host
        host.create(Create.model_validate(CREATE))
        host.describe('demo')
        wal = host.path('demo') / 'store-wal'
        marker = host.path('demo') / 'store' / 'WORLDSTORE'
        if backend == 'sqlite':
            assert wal.exists()
        else:
            with pytest.raises(portalocker.exceptions.LockException):
                with portalocker.Lock(marker, mode='r+b', timeout=0):
                    pytest.fail('expected an exclusive BlobDB lock')
        with pytest.raises(MeanwhileError) as failure:
            host.engine.manage('demo', {'cmd': 'invalid'})
    assert failure.value.__traceback__ is not None
    assert not host.engine.handles
    assert not wal.exists()
    if backend == 'blobdb':
        with portalocker.Lock(marker, mode='r+b', timeout=0):
            pass


def test_parallel_servers_and_accounts_are_isolated():
    with ExitStack() as stack, ThreadPoolExecutor(2) as workers:
        servers = [ephemeral_server(mode=mode) for mode in ('single', 'multi')]
        a, b = workers.map(stack.enter_context, servers)
        assert a.root != b.root and a.url != b.url
        a.call(ROOT, CREATE, 'manage')
        assert b.call(ROOT, token='manage') == {'workspaces': []}
        b.call(API + '/me', token=a.tokens['game'], expected=401)
        session = b.call(API + '/auth/login', dict(login='other', password='other-test-password'), None)
        b.call(ROOT, CREATE, session['token'])
        b.call(W, token='manage', expected=404)
        assert b.call(W, token=session['token'])['id'] == 'demo'


def test_validation_revocation_and_global_error_format(server):
    s = server
    @s.app.get(API + '/restricted')
    @policy(scope='game', feature='optional')
    def restricted():
        return {'ok': True}

    for path, status, token, body in [
        (ROOT, 403, 'game', None), (W, 401, None, None), (API + '/unknown', 404, None, None),
        (W + '/apply', 405, 'game', None), (API + '/restricted', 404, 'game', None),
        (W + '/apply', 422, 'game', dict(command(1, 'a'), token={'principal': 'other'})),
        (W + '/copy', 422, 'manage', {'target_uri': 'sqlite:/etc', 'expected_rev': 1}),
        (W + '/apply', 404, 'game', command(1, 'bogus', 'invalid')),
        (API + '/auth/login', 401, None, {'login': 'tester', 'password': 'wrong'}),
    ]:
        error = ErrorEnvelope.model_validate(s.call(path, body, token, status)).error
        assert error.written is False
    path = API + '/me/tokens'
    listing = s.call(path, token='session')
    assert all('token' not in row for row in listing['tokens'])
    target = next(t for t in listing['tokens'] if t['kind'] == 'game')
    req = dict(id=target['id'], expected_rev=listing['revision'])
    s.call(path, req, 'session', method='DELETE')
    s.call(path, req, 'session', 409, method='DELETE')
    s.call(API + '/me', expected=401)
    s.call(API + '/auth/logout', {}, 'session')
    s.call(API + '/me', token='session', expected=401)


def test_author_approval_clock_barrier_and_real_resume(server):
    s = server
    clock = node('clock')
    req = command(1, 'init', 'std.time_stepped.Initialize', clock=clock,
                  now={'t': 'int', 'v': 0}, unit={'t': 'str', 'v': 'minute'})
    s.call(W + '/apply', req, 'game', 401)
    path = W + '/story/author/'
    result = s.call(path + 'preview', req, 'author')
    assert result['preview']['revision'] == 1
    approved = dict(req, approval=result['approval'], confirm=True)
    s.call(path + 'apply', dict(approved, confirm=False), 'author', 401)
    s.call(path + 'apply', dict(approved, branch='other'), 'author', 401)
    assert s.call(path + 'apply', approved, 'author')['revision'] == 2
    setup = command(2, 'setup', 'std.time_stepped.Schedule', clock=clock, item=node('alarm'),
                    at={'t': 'int', 'v': 3})
    s.call(W + '/story/turns', setup)
    advance = command(3, 'advance', 'std.time_stepped.Advance', clock=clock, delta={'t': 'int', 'v': 10})
    waiting = s.call(W + '/apply', advance)
    assert waiting['status'] == 'suspended'
    task = waiting['barriers'][0]['task_id']
    reply = dict(continuation=waiting['continuation'],
                 payload={'kind': 'barrier_replies', 'replies': {task: {'t': 'bool', 'v': True}}})
    s.call(W + '/resume', reply, 'collab', 409)
    assert s.call(W + '/resume', reply)['revision'] == 4
    s.call(W + '/resume', reply, 'game', 409)
    query = dict(query='std.time_stepped.Clock', params={'clock': clock})
    context = s.call(W + '/story/context', query)
    assert s.call(W + '/query', query) == context
    assert context['data']['v'][0]['v']['now']['v'] == 10


def test_concurrent_cas_and_event_stream(server):
    s = server
    req = Request(s.url + API + '/events', headers={'Authorization': 'Bearer ' + s.tokens['game']})
    with build_opener(ProxyHandler({})).open(req, timeout=4) as stream:
        assert stream.readline().startswith(b': ready')
        stream.readline()
        assert s.call(W + '/story/turns/verify', command(1, 'preview'))['revision'] == 1
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda rid: s.call(W + '/apply', command(1, rid), expected=None), ['a', 'b']))
        assert sorted(codes) == [200, 409]
        event = json.loads(stream.readline().removeprefix(b'data: '))
        stream.readline()
        assert event.keys() == {'topic', 'workspace_id', 'branch', 'revision', 'view_version'}
        assert event['workspace_id'] == 'demo' and event['revision'] == 2
        assert event['topic'] == 'workspace.commit' and event['view_version'].startswith('sha256:')
        assert s.call(W + '/apply', command(1, 'ab'[codes.index(200)]))['replayed']
        s.call(W + '/branches', dict(expected_rev=2, name='side'), 'manage')
        event = json.loads(stream.readline().removeprefix(b'data: '))
        assert event['topic'] == 'workspace.branches' and event['branch'] == 'side'


def test_model_receives_only_authorized_slice_outside_write_lock(tmp_path):
    class Model:
        calls = 0

        def invoke(self, *, principal, purpose, prompt_slice, schema):
            self.calls += 1
            assert purpose == 'checkpoint' and prompt_slice['v']['at']['v'] == 3
            # This competing management request must be able to take the writer slot.
            s.call(W + '/tag', dict(expected_rev=2, name='before'), 'session')
            return {'t': 'bool', 'v': True}

    model = Model()
    app = create_app(root=tmp_path, inference=model, inference_reasons=frozenset({'checkpoint'}), max_calls=1)
    with serve(app) as url:
        s = RunningServer(url, {})
        s.tokens['session'] = s.call(API + '/auth/login', {}, None)['token']
        s.call(ROOT, dict(CREATE, initial_nodes={'s': ['clock', 'a', 'b']}), 'session')
        clock = node('clock')
        init = command(1, 'init', 'std.time_stepped.Initialize', clock=clock,
                       now={'t': 'int', 'v': 0}, unit={'t': 'str', 'v': 'minute'})
        for item, at in [('a', 3), ('b', 5)]:
            init['batch']['commands'].append(command(1, 'setup', 'std.time_stepped.Schedule', clock=clock,
                                                    item=node(item), at={'t': 'int', 'v': at})['batch']['commands'][0])
        path = W + '/story/author/'
        trial = s.call(path + 'preview', init, 'session')
        s.call(path + 'apply', dict(init, approval=trial['approval'], confirm=True), 'session')
        advance = command(2, 'go', 'std.time_stepped.Advance', clock=clock, delta={'t': 'int', 'v': 8})
        pending = s.call(W + '/story/turns', advance, 'session')
        assert pending['status'] == 'suspended'
        task = pending['barriers'][0]
        assert task['input_slice']['v']['at']['v'] == 5
        reply = {'kind': 'barrier_replies', 'replies': {task['task_id']: {'t': 'bool', 'v': True}}}
        assert s.call(W + '/resume', dict(continuation=pending['continuation'], payload=reply), 'session')['revision'] == 3
        assert model.calls == 1
    with serve(create_app(root=tmp_path)) as url:
        s.url = url
        assert s.call(W, token='session')['tags'] == {'before': 2}


def test_management_conflict_and_quota(server):
    s = server
    pos = dict(name='copy', expected_rev=1)
    s.call(W + '/copy', pos, 'manage')
    s.call(W + '/archive', pos, 'manage')
    s.call(W + '/restore', dict(pos, name='restored', archive='copy'), 'manage')
    s.call(W + '/tag', pos, 'manage')
    s.call(W + '/fork', pos, 'manage')
    s.call(W + '/branches', dict(pos, name='work'), 'manage')
    assert s.call(W + '/timeline', token='manage')['entries'][0]['revision'] == 1
    s.call(W + '/apply', command(1, '1'))
    for op in ('copy', 'archive', 'tag', 'branches', 'fork', 'restore', 'undo', 'delete'):
        body = dict(pos) if op not in ('undo', 'delete') else {'expected_rev': 1}
        if op == 'restore':
            body['archive'] = 'copy'
        if op == 'delete':
            body.update(confirm=True, delete_token=s.call(W, token='manage')['delete_token'])
        s.call(W if op == 'delete' else W + '/' + op, body, 'manage', 409,
               method='DELETE' if op == 'delete' else 'POST')
    assert s.call(W + '/undo', {'expected_rev': 4}, 'manage')['revision'] == 5
    token = s.call(ROOT + '/copy', token='manage')['delete_token']
    s.call(ROOT + '/copy', dict(expected_rev=1, confirm=True, delete_token=token), 'manage', method='DELETE')
    s.app.state.deployment.quota = 0
    for path, body, kind, method in [
        (ROOT, CREATE, 'manage', 'POST'),
        (W + '/apply', command(5, 'q'), 'game', 'POST'), (W + '/story/turns', command(5, 'r'), 'game', 'POST'),
        (PACKS + '/test', {'expected_revision': 'x'}, 'manage', 'DELETE'),
        (W + '/archive', pos, 'manage', 'POST'), (W + '/copy', pos, 'manage', 'POST'),
        (W + '/collab/changes', command(5, 's'), 'collab', 'POST'),
        (API + '/me/tokens', {'kind': 'game', 'expected_rev': 5}, 'session', 'POST'),
    ]:
        assert s.call(path, body, kind, 429, method=method)['error']['code'] == 'BUDGET_EXCEEDED'
    assert s.call(W, token='manage')['branches']['main'] == 5


def test_enum_metadata_in_studio_and_form(server):
    s = server
    doc = {'format': 'meanwhile.blueprint/2', 'pack': {'id': 'tasks', 'version': 1},
           'enums': {'Status': {'values': ['pending', 'done']}},
           'views': {'Echo': {'params': {'state': 'Status'},
                              'body': [{'op': 'project', 'fields': {'state': 'state'}}]}}}
    rev = s.call(PACKS, token='manage')['revision']
    s.call(PACKS + '/tasks', dict(document=doc, expected_revision=rev), 'manage', method='PUT')
    s.call(ROOT, {'id': 'tasks', 'packs': ['tasks']}, 'manage')
    for path in [ROOT + '/tasks/studio', API + '/stories/tasks/form']:
        schema = s.call(path, token='manage')
        assert schema['enums'] == {'tasks.Status': {'open': False, 'values': ['done', 'pending']}}
        assert schema['views']['tasks.Echo'] == {'state': 'tasks.Status'}
    params = {'state': {'t': 'str', 'v': 'done'}}
    result = s.call(ROOT + '/tasks/query', {'query': 'tasks.Echo', 'params': params})
    assert result['data']['v'][0]['v'] == params


def test_library_studio_casting_and_collab(server):
    s = server
    assert 'std.speech.Say' in s.call(W + '/studio', token='manage')['ops']['actions']
    root = API + '/stories'
    rev = s.call(root, token='manage')['revision']
    form = s.call(root + '/std.speech/form', token='manage')
    assert form['revision'] == rev
    body = dict(revision=rev, initial_nodes={'s': ['clock']}, batch=command(1, 'preview')['batch'])
    assert s.call(root + '/std.speech/casting/preview', body, 'manage')['revision'] == 1
    doc = {'format': 'meanwhile.blueprint/2', 'pack': {'id': 'example', 'version': 1}}
    edit = dict(document=doc, expected_revision=rev)
    path = PACKS + '/example'
    edited = s.call(path, edit, 'manage', method='PUT')
    s.call(path, edit, 'manage', 409, method='PUT')
    s.call(root + '/std.speech/casting/preview', body, 'manage', 409)
    assert s.call(path, dict(expected_revision=edited['revision']), 'manage', method='DELETE')['revision'] == rev
    for rev, op in enumerate(['changes', 'reviews'], 1):
        s.call(W + '/collab/' + op, command(rev, op), 'collab')
    query = {'query': 'km.api.Grounded', 'params': {'text': {'t': 'str', 'v': 'notes'},
                                                 'created': {'t': 'int', 'v': 0}}}
    pending = s.call(W + '/query', query)
    assert pending['status'] == 'needs_search'
    result = s.call(W + '/collab/search', query, 'collab')
    assert not result['complete'] and result['status'] == 'done'
    assert s.call(W + '/collab/impact', query, 'collab') == result
