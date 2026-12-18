"""Online handle lifetimes, using real listeners and native stores."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from meanwhile.server import create_app
from meanwhile.server.jobs import ImportWorkspace, SyncBatch
from meanwhile.server.testing import RunningServer, ephemeral_server, serve
from meanwhile.server.tests.test_continuations import action, advance, answer, node

ROOT = '/api/v2/workspaces'
W = ROOT + '/clock'


@contextmanager
def online(root, **options):
    app = create_app(root=root, **options)
    with serve(app) as url:
        server = RunningServer(url, {}, app, root)
        server.tokens['game'] = server.call('/api/v2/auth/login', {}, None)['token']
        uid = server.call('/api/v2/me')['principal']
        yield server, uid, app.state.deployment.tenant(uid).host


@pytest.mark.parametrize('options', [dict(max_idle_workspaces=-1), dict(max_idle_workspaces=1.5),
                                     dict(workspace_idle_seconds=-1), dict(workspace_idle_seconds=float('nan')),
                                     dict(workspace_idle_seconds=float('inf'))])
def test_invalid_idle_settings(tmp_path, options):
    with pytest.raises(ValueError, match=next(iter(options))):
        create_app(root=tmp_path, **options)


def test_default_lru_is_shared_across_accounts():
    with ephemeral_server(mode='multi', store_backend='sqlite') as s:
        deployment = s.app.state.deployment
        assert deployment.workspace_idle_seconds == 300
        other = s.call('/api/v2/auth/login', dict(login='other', password='other-test-password'), None)['token']
        first, second = [deployment.tenant(s.call('/api/v2/me', token=t)['principal']).host.engine
                         for t in ('session', other)]
        for i in range(16):
            s.call(ROOT, dict(id=str(i), packs=[]), 'manage')
        assert len(first.handles) == 16
        s.call(ROOT + '/0', token='manage')
        s.call(ROOT, dict(id='0', packs=[]), other)
        assert set(second.handles) == {'0'}
        assert set(first.handles) == {str(i) for i in range(16)} - {'1'}
        assert s.call(ROOT + '/1', token='manage')['branches'] == {'main': 0}
        assert '1' in first.handles and '2' not in first.handles


@pytest.mark.parametrize('backend', ['blobdb', 'sqlite'])
def test_timeout_without_traffic_reopens_and_stops(tmp_path, monkeypatch, backend):
    with online(tmp_path, store_backend=backend, workspace_idle_seconds=.1) as (s, _, host):
        thread = s.app.state.deployment.sweeper
        closed = Event()
        close = host.engine.close

        def observe(key):
            close(key)
            closed.set()

        monkeypatch.setattr(host.engine, 'close', observe)
        created = s.call(ROOT, dict(id='clock', packs=[], initial_nodes={'s': ['clock']}))
        assert closed.wait(5) and not host.engine.handles
        assert s.call(W)['delete_token'] == created['delete_token']
        s.call(W + '/tag', dict(name='after', expected_rev=1))
        assert s.call(W)['tags'] == {'after': 1}
    assert not thread.is_alive() and not host.engine.handles


def test_reopen_waits_for_native_close_without_blocking_other_owners(tmp_path, monkeypatch):
    users = {'one': 'one-test-password', 'two': 'two-test-password'}
    app = create_app(root=tmp_path, mode='multi', users=users, max_idle_workspaces=0)
    with serve(app) as url, ThreadPoolExecutor(2) as pool:
        s = RunningServer(url, {})
        for name, password in users.items():
            s.tokens[name] = s.call('/api/v2/auth/login', dict(login=name, password=password), None)['token']
            s.call(ROOT, dict(id='clock', packs=[]), name)
        uid = s.call('/api/v2/me', token='one')['principal']
        engine = app.state.deployment.tenant(uid).host.engine
        close = engine.close
        entered, proceed = Event(), Event()

        def pause(key):
            entered.set()
            assert proceed.wait(5)
            close(key)

        monkeypatch.setattr(engine, 'close', pause)
        first = pool.submit(s.call, W, token='one')
        try:
            assert entered.wait(5)
            second = pool.submit(s.call, W, token='one')
            assert s.call(W, token='two')['id'] == 'clock'
            assert not second.done()
        finally:
            proceed.set()
        assert first.result() == second.result()
        assert not engine.handles


def test_copy_and_restore_release_both_workspaces(tmp_path):
    with online(tmp_path, max_idle_workspaces=0) as (s, _, host):
        s.call(ROOT, dict(id='clock', packs=[]))
        s.call(W + '/archive', dict(name='snapshot', expected_rev=0))
        for op, extra in [('copy', {}), ('restore', {'archive': 'snapshot'})]:
            s.call(W + '/' + op, dict(name=op, expected_rev=0, **extra))
            assert not host.engine.handles
            assert s.call(ROOT + '/' + op)['branches'] == {'main': 0}


def test_pending_query_and_barrier_waves_outlive_idle_limit(tmp_path):
    with online(tmp_path, max_idle_workspaces=0) as (s, _, host):
        s.call(ROOT, dict(id='clock', packs=['std.time_stepped', 'km.api'], initial_nodes={'s': ['clock', 'a', 'b']}))
        init = dict(expected_rev=1, batch=dict(request_id='init', commands=[
            action('Initialize', now=dict(t='int', v=0), unit=dict(t='str', v='minute')),
            action('Schedule', item=node('a'), at=dict(t='int', v=3)),
            action('Schedule', item=node('b'), at=dict(t='int', v=5)),
        ]))
        author = W + '/story/author/'
        approved = s.call(author + 'preview', init)
        s.call(author + 'apply', dict(init, approval=approved['approval'], confirm=True))
        assert not host.engine.handles
        query = s.call(W + '/query', dict(query='km.api.Grounded', params={
            'text': dict(t='str', v='notes'), 'created': dict(t='int', v=0)}))
        waiting = s.call(W + '/apply', advance())
        invalid = dict(continuation=waiting['continuation'], payload=dict(kind='barrier_replies', replies={}))
        assert s.call(W + '/resume', invalid, expected=409)['error']['context']['retryable']
        waiting = s.call(W + '/resume', answer(waiting))
        assert s.call(W + '/resume', answer(waiting))['revision'] == 3
        assert set(host.engine.handles) == {'clock'}
        chunk = dict(kind='unavailable', search_index=query['requests'][0]['search_index'], reason='offline')
        done = s.call(W + '/resume', dict(continuation=query['continuation'], payload=dict(kind='search', chunks=[chunk])))
        assert done['status'] == 'done' and not host.engine.handles
        assert s.call(W + '/apply', advance())['replayed']


def test_request_keeps_handle_between_open_and_execute(tmp_path, monkeypatch):
    with online(tmp_path, workspace_idle_seconds=0) as (s, _, host):
        created = s.call(ROOT, dict(id='clock', packs=[], initial_nodes={'s': ['clock']}))
        entered, proceed = Event(), Event()
        manage = host.workspaces.manage

        def pause(key, cmd):
            if cmd.cmd == 'timeline':
                entered.set()
                assert proceed.wait(5)
            return manage(key, cmd)

        monkeypatch.setattr(host.workspaces, 'manage', pause)
        with ThreadPoolExecutor(1) as pool:
            timeline = pool.submit(s.call, W + '/timeline')
            try:
                assert entered.wait(5)
                assert s.call(W)['branches'] == {'main': 1}
                s.call(ROOT, dict(id='other', packs=[]))
                assert set(host.engine.handles) == {'clock'}
                delete = dict(expected_rev=1, confirm=True, delete_token=created['delete_token'])
                s.call(W, delete, expected=409, method='DELETE')
            finally:
                proceed.set()
            assert timeline.result()['entries'][0]['revision'] == 1
        assert not host.engine.handles
        s.call(W, delete, method='DELETE')
        assert not s.app.state.deployment.idle


@pytest.mark.parametrize('stale', [True, False])
def test_refresh_waits_for_delete_outcome(tmp_path, monkeypatch, stale):
    with online(tmp_path, max_idle_workspaces=0) as (s, _, host):
        created = s.call(ROOT, dict(id='clock', packs=[], initial_nodes={'s': ['clock']}))
        delete = dict(expected_rev=1, confirm=True, delete_token=created['delete_token'])
        if stale:
            s.call(W + '/branches', dict(name='side', expected_rev=1))
        entered, waiting, proceed = Event(), Event(), Event()
        mutate = host.mutate
        lock = s.app.state.deployment.lock
        wait_for = lock.wait_for

        def pause(key, op, req):
            entered.set()
            assert proceed.wait(5)
            return mutate(key, op, req)

        def observe(predicate, timeout=None):
            if not predicate():
                waiting.set()
            return wait_for(predicate, timeout)

        monkeypatch.setattr(host, 'mutate', pause)
        with ThreadPoolExecutor(2) as pool:
            deletion = pool.submit(s.call, W, delete, expected=409 if stale else 200, method='DELETE')
            try:
                assert entered.wait(5)
                s.call(W + '/tag', dict(name='blocked', expected_rev=1), expected=409)
                monkeypatch.setattr(lock, 'wait_for', observe)
                refresh = pool.submit(s.call, W, expected=200 if stale else 404)
                assert waiting.wait(5)
            finally:
                proceed.set()
            deletion.result()
            result = refresh.result()
            if stale:
                assert result['branches'] == {'main': 1, 'side': 2}
            else:
                assert result['error']['code'] == 'NOT_FOUND'


def test_trusted_job_keeps_handle_during_sync(tmp_path, monkeypatch):
    with online(tmp_path, max_idle_workspaces=0) as (s, uid, host):
        jobs = s.app.state.jobs
        docs = host.library().resolve(['std.speech'])
        docs[-1]['actions']['Say']['required_perm'] = 'system_sync'
        imported = jobs.import_workspace(uid, ImportWorkspace(id='clock', source='test', options=dict(
            docs=docs, initial_nodes={'s': ['clock']})))
        assert not host.engine.handles
        command = dict(scope='s', action='std.speech.Say', args=dict(source=node('clock'), text=dict(t='str', v='hi')))
        batch = SyncBatch(id='clock', source_lock=imported['source_lock'], expected_rev=1, event_id='1', commands=[command])
        entered, proceed = Event(), Event()
        schema = host.studio_at

        def pause(key, branch, at):
            entered.set()
            assert proceed.wait(5)
            return schema(key, branch, at)

        monkeypatch.setattr(host, 'studio_at', pause)
        with ThreadPoolExecutor(1) as pool:
            sync = pool.submit(jobs.sync, uid, batch)
            try:
                assert entered.wait(5)
                assert s.call(W)['branches'] == {'main': 1}
                assert set(host.engine.handles) == {'clock'}
            finally:
                proceed.set()
            assert sync.result()['revision'] == 2
        assert not host.engine.handles
        assert jobs.sync(uid, batch)['replayed']
