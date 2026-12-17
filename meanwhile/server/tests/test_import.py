"""Exercise the production import and background jobs against a real HTTP host."""
from pathlib import Path

import pytest
import yaml

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.local import BlueprintLoader
from meanwhile.apps.core.native import unpack_value
from meanwhile.server.jobs import ImportWorkspace, SyncBatch
from meanwhile.server.testing import ephemeral_server

ROOT = '/api/v2/workspaces'
W = ROOT + '/demo'


def ref(scope, name, kind='node'):
    return dict(t='ref', v=dict(origin='persistent', scope=scope, id=dict(kind=kind, id=name)))


def value(x):
    return dict(t=type(x).__name__, v=x)


def call(scope, action, **args):
    return dict(action=action, scope=scope, args=args)


def batch(rev, *commands):
    return dict(expected_rev=rev, batch=dict(request_id=f'turn-{rev}', commands=list(commands)))


def resume(server, pending):
    task, = pending['barriers']
    return server.call(W + '/resume', dict(continuation=pending['continuation'], payload={
        'kind': 'barrier_replies', 'replies': {task['task_id']: value(True)}}))


@pytest.fixture
def deployment():
    with ephemeral_server() as s:
        uid = s.call('/api/v2/me')['principal']
        host = s.app.state.deployment.tenant(uid).host
        yield s, uid, host, s.app.state.jobs


def test_old_town_import_and_privileged_binding(deployment):
    s, uid, host, jobs = deployment
    scope = 'old-town'
    docs = host.library().resolve(['std.narrative'])
    nodes = {scope: ['street', 'entrance', 'anna', 'tursom', 'stranger']}
    edges = {scope: {
        'front': dict(src='street', dst='entrance', components={'std.spatial.Passage': {'open': value(True)}}),
        'listener': dict(src='street', dst='anna', components={'std.speech.Listener': {}})}}
    bindings = {'row-1': dict(facet='std.cognition.EpistemicBindingTable', owner='anna', scope=scope,
                              nodes=dict(objective='tursom', subjective='stranger'))}
    components = {scope: {
        'anna': {'std.spatial.Spatial': dict(scene=ref(scope, 'street'))},
        'tursom': {'std.spatial.Spatial': dict(scene=ref(scope, 'entrance'))},
        **{room: {'std.spatial.Scene': dict(name=value(room))} for room in ['street', 'entrance']}}}
    req = ImportWorkspace(id='demo', source='old-town/1', options=dict(
        docs=docs, initial_nodes=nodes, initial_components=components, initial_edges=edges, initial_bindings=bindings))
    s.call(ROOT, dict(id='demo', packs=['std.narrative'], initial_edges=edges), 'manage', 422)
    broken = req.model_copy(deep=True)
    broken.options.initial_bindings['row-1'].nodes['subjective'] = 'unknown'
    with pytest.raises(MeanwhileError):
        jobs.import_workspace(uid, broken)
    broken = req.model_copy(deep=True)
    broken.options.initial_bindings['row-1'].facet = 'std.cognition.memory'
    with pytest.raises(MeanwhileError, match='privileged facet'):
        jobs.import_workspace(uid, broken)
    broken = req.model_copy(deep=True)
    broken.options.initial_edges[scope]['front'].dst = 'missing'
    with pytest.raises(MeanwhileError, match='endpoint'):
        jobs.import_workspace(uid, broken)
    broken = req.model_copy(deep=True)
    broken.options.initial_components[scope]['anna']['std.cognition.Memory'] = {}
    with pytest.raises(MeanwhileError, match='indexed component'):
        jobs.import_workspace(uid, broken)
    assert s.call(ROOT, token='manage')['workspaces'] == []
    assert jobs.import_workspace(uid, req)['revision'] == 1
    s.call(W + '/undo', dict(expected_rev=1), 'manage', 404)
    host.engine.close('demo')  # Reopen from the locked manifest and recheck both generations.
    assert 'tursom' not in str(s.call(W, token='manage'))
    speak = call(scope, 'std.speech.Speak', actor=ref(scope, 'tursom'), text=value('hello'))
    close = call(scope, 'std.spatial.Close', door=ref(scope, 'front', 'edge'))
    result = s.call(W + '/story/turns', batch(1, speak))
    assert unpack_value(result['deliveries'][0]['payload']) == {'recipient': ref(scope, 'anna')['v'], 'text': 'hello'}
    mode = batch(2, call(scope, 'std.cognition.SetMode', actor=ref(scope, 'anna'), mode=value('agentic')))
    approval = s.call(W + '/story/author/preview', mode, 'author')['approval']
    s.call(W + '/story/author/apply', dict(mode, approval=approval, confirm=True), 'author')
    waiting = s.call(W + '/story/turns', batch(3, speak, close))
    assert waiting['barriers'][0]['reason'] == 'respond_to_perception'
    assert 'tursom' not in str(waiting)
    assert resume(s, waiting)['revision'] == 4
    assert s.call(W + '/story/turns', batch(4, speak))['deliveries'] == []
    assert s.call(W + '/undo', dict(expected_rev=5), 'manage')['revision'] == 6
    # Revision zero predates this binding. Do not publish a copy with stale pins.
    s.call(W + '/copy', dict(expected_rev=6, at=0, name='invalid'), 'manage', 409)
    assert s.call(ROOT, token='manage')['workspaces'] == ['demo']


def test_chime_two_clocks_bridge_and_idempotent_sync(deployment):
    s, uid, host, jobs = deployment
    docs = host.library().resolve(['std.time_stepped'])
    docs.append(yaml.load(Path('tests/packs/rpg/chime.yaml').read_text(), Loader=BlueprintLoader))
    bridge = dict(id='chime.Radio', from_scope='dream', to_scope='real', channel='chime.Chime',
                  allowed_fields=['delay', 'message'])
    clock = 'std.time_stepped.SteppedClock'
    req = ImportWorkspace(id='demo', source='chime/1', options=dict(
        docs=docs, initial_nodes={'dream': ['clock'], 'real': ['clock', 'radio']}, bridges=[bridge],
        initial_components={'dream': {'clock': {clock: {}, 'chime.Dream': dict(
            fuel=value(15), bells=value(0), message=value('ring'), delay=value(2))}},
                            'real': {'clock': {clock: {'now': value(100)}}}},
        initial_edges={'real': {'receiver': dict(src='clock', dst='radio', components={'std.time_stepped.Wakes': {}})}}))
    lock = jobs.import_workspace(uid, req)['source_lock']
    host.engine.close('demo')
    dream, real = ref('dream', 'clock'), ref('real', 'clock')
    ringing = s.call(W + '/apply', batch(1, call('dream', 'std.time_stepped.Advance', clock=dream, delta=value(6)),
                                         call('dream', 'chime.Ring', dream=dream)))
    delivery, = ringing['deliveries']
    assert delivery['channel'] == 'chime.Chime' and delivery['target_scope'] == 'real'
    assert unpack_value(delivery['payload']) == {'delay': 2, 'message': 'ring'}
    arm = call('real', 'std.time_stepped.Arm', clock=real, item=ref('real', 'radio'), **delivery['payload']['v'])
    sync = SyncBatch(id='demo', expected_rev=2, event_id=delivery['delivery_id'], source_lock=lock, commands=[arm])
    with pytest.raises(MeanwhileError, match='system synchronization'):
        jobs.sync(uid, SyncBatch(id='demo', expected_rev=2, event_id='wrong', source_lock=lock,
                                 commands=[call('dream', 'chime.Ring', dream=dream)]))
    assert jobs.sync(uid, sync)['revision'] == 3
    assert jobs.sync(uid, sync)['replayed']
    waiting = s.call(W + '/apply', batch(3, call('real', 'std.time_stepped.Advance', clock=real, delta=value(3))))
    assert unpack_value(waiting['barriers'][0]['input_slice'])['at'] == 102
    assert unpack_value(resume(s, waiting)['deliveries'][0]['payload']) == {'at': 102, 'message': 'ring'}
    data = s.call(W + '/query', dict(query='chime.Status', params=dict(clock=dream)))['data']
    assert unpack_value(data) == [dict(now=6, fuel=9, bells=1)]


def test_git_sync_source_and_authority(deployment):
    s, uid, host, jobs = deployment
    oid = 'a' * 40
    docs = host.library().resolve(['km.git'])
    slot = dict(src='child', dst='parent', components={'km.git.ParentSlot': dict(oid=value(oid), position=value(1))})
    req = ImportWorkspace(id='demo', source='repo/v1', options=dict(docs=docs,
        initial_nodes={'git': ['child', 'parent']}, initial_edges={'git': {'slot': slot}}))
    installed = jobs.import_workspace(uid, req)
    child, parent = ref('git', 'child'), ref('git', 'parent')

    def commit(item, key, parents):
        return call('git', 'km.git.ImportCommit', item=item, oid=value(key), parents=value(parents),
                    tree=value('tree'), message=value('msg'), repository=value('repo'), algorithm=value('sha1'))

    commands = [commit(child, 'b' * 40, [value(oid)]), commit(parent, oid, []),
                call('git', 'km.git.ResolveParent', link=ref('git', 'slot', 'edge'), child=child,
                     parent=parent, position=value(1))]
    for path, token in [('/apply', 'game'), ('/collab/changes', 'collab')]:
        s.call(W + path, batch(1, *commands), token, 401)
    sync = SyncBatch(id='demo', expected_rev=1, event_id='fetch-1', source_lock=installed['source_lock'],
                     commands=commands)
    with pytest.raises(MeanwhileError, match='source'):
        jobs.sync(uid, sync.model_copy(update={'source_lock': 'wrong'}))
    assert jobs.sync(uid, sync)['revision'] == 2
    data = s.call(W + '/query', dict(query='km.git.Parents', params={'commit': child}))['data']
    assert unpack_value(data) == [dict(position=1, parent=parent['v'], tree='tree')]
    s.call(W + '/copy', dict(expected_rev=2, name='clone'), 'manage')
    with pytest.raises(MeanwhileError, match='source'):
        jobs.sync(uid, sync.model_copy(update={'id': 'clone'}))
