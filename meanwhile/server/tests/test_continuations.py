"""Barrier lifetimes, approval isolation and publication through the real HTTP host."""
import json
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from meanwhile.apps.core import MeanwhileError
from meanwhile.contracts import ErrorCode, ResumeRequest
from meanwhile.server.testing import ephemeral_server

ROOT = '/api/v2/workspaces'
W = ROOT + '/clock'
AUTHOR = W + '/story/author/'
RESUME = W + '/resume'


def node(name):
    return dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id=name)))


def action(name, **args):
    return dict(scope='s', action='std.time_stepped.' + name, args=dict(clock=node('clock'), **args))


def advance(delta=8, *, preview=False):
    return dict(expected_rev=2, batch=dict(request_id='advance', preview=preview,
                commands=[action('Advance', delta=dict(t='int', v=delta))]))


def answer(result):
    task, = result['barriers']
    return dict(continuation=result['continuation'],
                payload=dict(kind='barrier_replies', replies={task['task_id']: dict(t='bool', v=True)}))


@pytest.fixture
def clock():
    with ephemeral_server() as s:
        s.call(ROOT, dict(id='clock', packs=['std.time_stepped', 'km.api'],
                          initial_nodes={'s': ['clock', 'a', 'b']}), 'manage')
        init = dict(expected_rev=1, batch=dict(request_id='init', commands=[
            action('Initialize', now=dict(t='int', v=0), unit=dict(t='str', v='minute')),
            action('Schedule', item=node('a'), at=dict(t='int', v=3)),
            action('Schedule', item=node('b'), at=dict(t='int', v=5)),
        ]))
        signed = s.call(AUTHOR + 'preview', init, 'author')
        s.call(AUTHOR + 'apply', dict(init, approval=signed['approval'], confirm=True), 'author')
        uid = s.call('/api/v2/me')['principal']
        yield s, s.app.state.deployment.tenant(uid).pending


def test_author_barrier_terminates_without_approval_or_game_handle_loss(clock):
    s, pending = clock
    game = s.call(W + '/apply', advance(4))
    safe = s.call(AUTHOR + 'preview', advance(1), 'author')
    blocked = s.call(AUTHOR + 'preview', advance(), 'author', 422)
    error = blocked['error']
    assert error['code'] == 'GUARD_REJECTED' and error['written'] is False
    assert '屏障' in error['detail'] and '重新预演' in error['detail']
    assert 'continuation' not in json.dumps(blocked) and 'approval' not in json.dumps(blocked)
    for draft, confirm in [(advance(), True), (advance(1), False)]:
        denied = s.call(AUTHOR + 'apply', dict(draft, approval=safe['approval'], confirm=confirm), 'author', 401)
        assert denied['error']['written'] is False
    assert list(pending) == [('clock', game['continuation'])]
    assert s.call(W, token='manage')['branches']['main'] == 2
    assert s.call(RESUME, answer(game))['revision'] == 3
    assert not pending


def test_bad_reply_then_retry_and_one_shot_cleanup(clock):
    s, pending = clock
    task = s.call(W + '/apply', advance(4))
    reply = answer(task)
    task_id = task['barriers'][0]['task_id']
    for payload in [dict(kind='barrier_replies', replies={}), dict(kind='search', chunks=[]),
                    dict(kind='barrier_replies', replies={task_id: dict(t='null')})]:
        error = s.call(RESUME, dict(reply, payload=payload), expected=409)['error']
        assert error['code'] == 'INVALID_CONTINUATION' and error['context']['retryable']
        assert error['written'] is False
        assert list(pending) == [('clock', task['continuation'])]
    assert s.call(W, token='manage')['branches']['main'] == 2
    assert s.call(RESUME, reply)['revision'] == 3
    assert not pending
    assert not s.call(RESUME, reply, expected=409)['error']['context'].get('retryable')
    assert s.call(W + '/apply', advance(4))['replayed']


@pytest.mark.parametrize('route', ['reviews', 'changes'])
def test_resume_publishes_original_topic_once_after_two_barriers(clock, route):
    s, pending = clock
    path = W + '/collab/' + route
    req = Request(s.url + '/api/v2/events', headers={'Authorization': 'Bearer ' + s.tokens['game']})
    with build_opener(ProxyHandler({})).open(req, timeout=5) as stream:
        assert stream.readline().startswith(b': ready')
        stream.readline()
        for preview in (True, False):
            result = s.call(path, advance(preview=preview), 'collab')
            for at in (3, 5):
                assert result['barriers'][0]['input_slice']['v']['at']['v'] == at
                reply = answer(result)
                assert list(pending) == [('clock', reply['continuation'])]
                result = s.call(RESUME, reply, 'collab')
                s.call(RESUME, reply, 'collab', 409)
            assert not pending and result['revision'] == (2 if preview else 3)
        assert s.call(path, advance(), 'collab')['replayed']
        s.call(W + '/tag', dict(expected_rev=3, name='end'), 'manage')
        event = json.loads(stream.readline().removeprefix(b'data: '))
        assert event['topic'] == 'collab.' + route and event['revision'] == 3
        assert event['branch'] == 'main' and event['workspace_id'] == 'clock'
        stream.readline()
        assert json.loads(stream.readline().removeprefix(b'data: '))['topic'] == 'workspace.tags'


@pytest.mark.parametrize('revoke', [True, False])
def test_terminal_failure_releases_both_registrations(clock, revoke):
    s, pending = clock
    reply = answer(s.call(W + '/apply', advance(4)))
    registration, = pending.values()
    if revoke:
        listing = s.call('/api/v2/me/tokens', token='session')
        other = next(t for t in listing['tokens'] if t['kind'] == 'collab')
        s.call('/api/v2/me/tokens', dict(expected_rev=listing['revision'], id=other['id']),
               'session', method='DELETE')
        expected, code = 401, 'AUTH_EPOCH_EXPIRED'
    else:
        other = advance(1)
        other['batch']['request_id'] = 'other'
        s.call(W + '/apply', other)
        expected, code = 409, 'VERSION_CONFLICT'
    failure = s.call(RESUME, reply, expected=expected)['error']
    assert failure['code'] == code and failure['context']['retryable'] is False
    assert not pending
    s.call(RESUME, reply, expected=409)
    # A stale host entry must not mask a native task that is still live.
    owner = s.app.state.deployment.tenant(registration.token.principal)
    with pytest.raises(MeanwhileError) as error:
        owner.host.workspaces.resume('clock', ResumeRequest(token=registration.token, **reply))
    assert error.value.code == ErrorCode.INVALID_CONTINUATION


def test_query_bad_index_can_be_corrected(clock):
    s, pending = clock
    result = s.call(W + '/query', dict(query='km.api.Grounded', params={
        'text': dict(t='str', v='notes'), 'created': dict(t='int', v=0)}))
    chunk = dict(kind='unavailable', search_index='wrong', reason='offline')
    reply = dict(continuation=result['continuation'], payload=dict(kind='search', chunks=[chunk]))
    assert s.call(RESUME, reply, expected=409)['error']['context']['retryable']
    chunk['search_index'] = result['requests'][0]['search_index']
    done = s.call(RESUME, reply)
    assert done['status'] == 'done' and not done['complete'] and not pending
