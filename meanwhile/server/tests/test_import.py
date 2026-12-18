"""Exercise the production import and background jobs against a real HTTP host."""
from pathlib import Path

import pytest
import yaml

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.local import BlueprintLoader
from meanwhile.apps.core.native import unpack_value
from meanwhile.apps.core.workspace import canonical
from meanwhile.contracts import BudgetLimit, ErrorCode
from meanwhile.contracts.protocol import AnchorEdge, EphemeralBatch
from meanwhile.server.jobs import ImportWorkspace, SyncBatch
from meanwhile.server.testing import ephemeral_server

ROOT = '/api/v2/workspaces'
W = ROOT + '/demo'


def ref(scope, name, kind='node'):
    return dict(t='ref', v=dict(origin='persistent', scope=scope, id=dict(kind=kind, id=name)))


def value(x):
    return dict(t=type(x).__name__, v=x)


def call(authority_scope, action, **args):
    return dict(action=action, scope=authority_scope, args=args)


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
    docs.append({'format': 'meanwhile.blueprint/2', 'pack': {'id': 'fixture', 'version': 1}, 'actions': {
        'Remove': {'required_perm': 'write', 'params': {'item': 'ref(node)'},
                   'body': [{'op': 'delete_node', 'target': 'item'}]}}})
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
    remove = call(scope, 'fixture.Remove', item=ref(scope, 'stranger'))
    assert s.call(W + '/apply', batch(1, remove), 'game', 401)['error']['code'] == 'UNAUTHORIZED'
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


def node(name):
    return ref('km', name)


@pytest.fixture
def km_import(deployment):
    s, uid, host, jobs = deployment
    docs = host.library().resolve(['km.check'])
    components = {
        name: {'km.release.Build': dict(buildId=value(name), digest=value(name))}
        for name in ('frontend', 'backend')}
    components['round'] = {'km.collab.DebugRound': dict(
        openedAt=value(0), sourceKey=value('PR42'), baseline=value('A'), environment=value('test'))}
    components['risk'] = {'km.collab.RiskItem': dict(
        key=value('display'), expectedScopes=value(1), episode=value(1), revision=value(0),
        state=value('new'), reason=value(''), pendingSync=value(False))}
    components['impact'] = {'km.check.Retest': dict(
        frontend=node('frontend'), page=node('detail'), agreement=node('B'), environment=value('test'),
        service=value('orders'), flag=value('true'), expected=value('123.00'))}
    nodes = [*components, 'deployment', 'detail', 'B', 'pass', 'fail', 'later', 'recovery']
    affects = dict(src='risk', dst='impact', components={'km.collab.Affects': {}})
    installed = jobs.import_workspace(uid, ImportWorkspace(id='demo', source='ci/v1', options=dict(
        docs=docs, initial_nodes={'km': nodes, 'other': ['detail']}, initial_components={'km': components},
        initial_edges={'km': {'affects': affects}})))
    lock = installed['source_lock']
    activate = call('km', 'km.release.Activate', segment=node('deployment'), build=node('backend'),
                    at=value(5), environment=value('test'), service=value('orders'), scope=value('*'),
                    config=value('cfg'), proof=value('router'))
    register = call('km', 'km.collab.RegisterImpact', impact=node('impact'), risk=node('risk'), round=node('round'),
                    revision=value('B'), scope=value('mobile'), caller=value('app'), assertion=value('display'),
                    state=value('open'), at=value(6), proof=value('pilot'))
    setup = SyncBatch(id='demo', expected_rev=1, source_lock=lock, event_id='setup', commands=[activate, register])
    assert jobs.sync(uid, setup)['revision'] == 2
    return lock, s.call(W + '/studio', token='manage')['schemas']


def verification(km_import, rev, record, at, actual='123.00'):
    lock, schemas = km_import
    sample = dict(t='ref', v=dict(origin='ephemeral', overlay=9, id=dict(kind='node', id='sample')))
    verify = call('km', 'km.check.Verify', impact=node('impact'), record=node(record),
                  deployment=node('deployment'), sample=sample)
    correlation = dict(mode=value('live'), page=node('detail'), loaded=node('frontend'), hit=node('deployment'),
                       request=value('trace/' + record), adopted=value(1), evaluated=value('true'),
                       target=value('test'), observedAt=value(at), actual=value(actual))
    components = {schemas['km.check.Correlation']['id']: dict(t='map', v=correlation)}
    overlay = dict(overlay_id=9, authority_scope='km', nodes=[dict(id='sample', generation=1, components=components)])
    return SyncBatch(id='demo', expected_rev=rev, source_lock=lock, event_id=record,
                     commands=[verify], overlays=[overlay])


def recovery(lock, rev, result):
    recover = call('km', 'km.check.Recover', impact=node('impact'), record=node('recovery'), result=node(result),
                   episode=value(1), received=value(20), oldTrafficEnded=value(True))
    return SyncBatch(id='demo', expected_rev=rev, source_lock=lock, event_id='recover', commands=[recover])


def rows(s, query, **params):
    result = s.call(W + '/query', dict(query=query, params=params))
    assert result['complete']
    return unpack_value(result['data'])


def results(s):
    return rows(s, 'km.check.Results', frontend=node('frontend'), deployment=node('deployment'),
                page=node('detail'), agreement=node('B'), assertion=value('display'))


def rejected(jobs, uid, job, code):
    with pytest.raises(MeanwhileError) as exc:
        jobs.sync(uid, job)
    assert exc.value.code == code and exc.value.written is False


def test_km_new_readers_and_comparisons_need_no_reserved_nodes(deployment):
    s, uid, host, jobs = deployment
    components = {
        key: {'km.release.Build': dict(buildId=value(key), digest=value(key))}
        for key in ('K1', 'K3')}
    components['amount'] = {'km.api.FieldRevision': dict(
        source=value('api-A'), revision=value('A'), declaration=value('amount'), direction=value('response'))}
    components['example'] = {'km.check.Example': dict(
        fixtureRevision=value('v1'), field=node('amount'), businessValue=value(123), unit=value('yuan'),
        expected=value(123), source=value('case-123'))}
    installed = jobs.import_workspace(uid, ImportWorkspace(id='demo', source='ci/v1', options=dict(
        docs=host.library().resolve(['km.check']), initial_nodes={'km': list(components)},
        initial_components={'km': components})))

    def event(rev, key, *commands):
        return SyncBatch(id='demo', source_lock=installed['source_lock'], expected_rev=rev,
                         event_id=key, commands=list(commands))

    def reader(key, application):
        return call('km', 'km.api.RegisterReader', callId=value(key), linkId=value(key + '-reads'),
                    definition=node('amount'), application=value(application), revision=value(key), site=value('detail'))

    def create(key):
        return call('km', 'km.check.CreateRecord', recordId=value(key))

    require = call('km', 'km.check.Require', item=node('item'), trigger=value('PR42'), due=value(16),
                   candidate=node('K3'), baseline=node('K1'), field=node('amount'), fixture=value('v1'),
                   conditions=value('test'), scope=value('orders'))
    compare = call('km', 'km.check.Compare', record=node('result'), item=node('item'), example=node('example'),
                   before=value(123), after=value(12300), baselineConditions=value('test'), conditions=value('test'),
                   at=value(10), proof=value('ci-1'))
    s.call(W + '/collab/changes', batch(1, create('item')), 'collab', 401)
    first = event(1, 'candidate', reader('F1', 'mini'), create('item'), require)
    assert jobs.sync(uid, first)['revision'] == 2
    assert rows(s, 'km.check.Obligations', candidate=node('K3'), scope=value('orders'))[0]['status'] == 'missing'
    # A failed batch must roll back the new call, the edge and the record together.
    second = event(2, 'measurement', reader('M1', 'merchant'), create('result'), compare)
    invalid = second.model_copy(deep=True)
    invalid.commands[-1].args['proof'].v = ''
    rejected(jobs, uid, invalid, ErrorCode.GUARD_REJECTED)
    assert len(rows(s, 'km.api.Readers', definition=node('amount'))) == 1
    assert jobs.sync(uid, second)['revision'] == 3
    host.engine.close('demo')
    assert jobs.sync(uid, second)['replayed']
    result, = rows(s, 'km.check.Comparisons', item=node('item'))
    assert result['changed'] and result['verdict'] == 'fail'
    readers = rows(s, 'km.check.DeltaReaders', record=node('result'))
    assert sorted(row['application'] for row in readers) == ['merchant', 'mini']
    historical = s.call(W + '/collab/impact', dict(query='km.api.Readers', at=2,
                        params=dict(definition=node('amount'))), 'collab')
    assert [r['application'] for r in unpack_value(historical['data'])] == ['mini']


def test_km_verification_replay_and_recovery(deployment, km_import):
    s, uid, host, jobs = deployment
    lock, _ = km_import
    passed = verification(km_import, 2, 'pass', 8)
    assert jobs.sync(uid, passed)['revision'] == 3
    host.engine.close('demo')
    replay = jobs.sync(uid, passed)
    assert replay['replayed'] and replay['revision'] == 3
    # Same byte count, commands, event and authority. Only the evidence differs.
    rejected(jobs, uid, verification(km_import, 2, 'pass', 8, '123.01'), ErrorCode.IDEMPOTENCY_CONFLICT)
    assert results(s) == [dict(observedAt=8, actual='123.00', expected='123.00', verdict='pass', proof='trace/pass')]
    assert jobs.sync(uid, recovery(lock, 3, 'pass'))['revision'] == 4
    assert rows(s, 'km.collab.Risk', item=node('risk'))[0]['state'] == 'recovered'
    assert rows(s, 'km.collab.History', impact=node('impact')) == [
        dict(state='recovered', episode=1, proof='trace/pass')]


def test_km_newer_failure_blocks_old_pass_even_after_redelivery(deployment, km_import):
    s, uid, _, jobs = deployment
    lock, _ = km_import
    passed = verification(km_import, 2, 'pass', 8)
    assert jobs.sync(uid, passed)['revision'] == 3
    failed = verification(km_import, 3, 'fail', 9, '12300.00')
    combined = failed.model_copy(deep=True)
    combined.commands.extend(recovery(lock, 3, 'pass').commands)
    rejected(jobs, uid, combined, ErrorCode.GUARD_REJECTED)
    assert [r['verdict'] for r in results(s)] == ['pass']
    assert jobs.sync(uid, failed)['revision'] == 4
    assert jobs.sync(uid, passed)['replayed']
    rejected(jobs, uid, recovery(lock, 4, 'pass'), ErrorCode.GUARD_REJECTED)
    assert s.call(W, token='manage')['branches']['main'] == 4
    assert [r['verdict'] for r in results(s)] == ['pass', 'fail']
    assert rows(s, 'km.collab.History', impact=node('impact')) == []
    assert rows(s, 'km.collab.Pending', round=value('PR42'), revision=value('B'))[0]['state'] == 'open'
    assert jobs.sync(uid, verification(km_import, 4, 'later', 10))['revision'] == 5
    assert jobs.sync(uid, recovery(lock, 5, 'later'))['revision'] == 6
    assert rows(s, 'km.collab.History', impact=node('impact'))[0]['proof'] == 'trace/later'


def test_km_evidence_requires_trusted_source_and_command_scopes(deployment, km_import):
    s, uid, _, jobs = deployment
    _, schemas = km_import
    job = verification(km_import, 2, 'pass', 8)
    rejected(jobs, uid, job.model_copy(update={'source_lock': 'wrong'}), ErrorCode.VERSION_CONFLICT)
    mixed = job.model_copy(deep=True)
    mixed.commands.append(mixed.commands[0].model_copy(update={'action': 'km.collab.AcceptRisk'}))
    rejected(jobs, uid, mixed, ErrorCode.UNAUTHORIZED)

    # 'other' exists in the imported workspace but has no command in this job.
    extra = job.model_copy(deep=True)
    extra.overlays.append(EphemeralBatch(overlay_id=10, authority_scope='other'))
    rejected(jobs, uid, extra, ErrorCode.UNAUTHORIZED)
    anchored = job.model_copy(deep=True)
    anchored.overlays[0].anchor_edges.append(AnchorEdge(
        edge=dict(id='link', generation=1, src='detail', dst='sample',
                  components={schemas['km.check.Sample']['id']: dict(t='map', v={})}),
        src_ref=ref('other', 'detail')['v'], dst_ref=job.commands[0].args['sample'].v))
    rejected(jobs, uid, anchored, ErrorCode.UNAUTHORIZED)
    foreign = job.model_copy(deep=True)
    correlation = foreign.overlays[0].nodes[0].components[schemas['km.check.Correlation']['id']]
    correlation.v['page'].v.scope = 'other'
    rejected(jobs, uid, foreign, ErrorCode.UNAUTHORIZED)

    # Use a wire-valid bare sample so HTTP reaches the permission check before
    # argument lookup, even with strict integer component keys in the DTO.
    body = batch(2, job.commands[0].model_dump())
    body['batch']['overlays'] = [dict(overlay_id=9, authority_scope='km',
                                     nodes=[dict(id='sample', generation=1, components={})])]
    for path, token in [('/apply', 'game'), ('/collab/changes', 'collab'), ('/story/author/preview', 'author')]:
        assert s.call(W + path, body, token, 401)['error']['code'] == 'UNAUTHORIZED'
    assert s.call(W, token='manage')['branches']['main'] == 2
    assert jobs.sync(uid, job)['revision'] == 3


def test_km_evidence_schema_guards_and_lifetime(deployment, km_import):
    s, uid, _, jobs = deployment
    _, schemas = km_import
    job = verification(km_import, 2, 'pass', 8)
    duplicate = job.model_copy(deep=True)
    duplicate.overlays.append(duplicate.overlays[0])
    rejected(jobs, uid, duplicate, ErrorCode.SCHEMA_INVALID)
    broken = job.model_copy(deep=True)
    fields = broken.overlays[0].nodes[0].components[schemas['km.check.Correlation']['id']].v
    fields['adopted'].v = -1
    rejected(jobs, uid, broken, ErrorCode.SCHEMA_INVALID)
    fields['adopted'].v = 2
    rejected(jobs, uid, broken, ErrorCode.GUARD_REJECTED)
    assert results(s) == []
    assert jobs.sync(uid, job)['revision'] == 3
    missing = verification(km_import, 3, 'later', 9)
    missing.overlays.clear()
    rejected(jobs, uid, missing, ErrorCode.NOT_FOUND)
    assert s.call(W, token='manage')['branches']['main'] == 3


def test_km_evidence_shares_execution_budget(deployment, km_import):
    s, uid, _, jobs = deployment
    job = verification(km_import, 2, 'pass', 8)
    size = len(canonical(job.model_dump()['overlays']))
    for budget in [BudgetLimit(max_nodes=BudgetLimit().max_nodes + 1), BudgetLimit(max_nodes=0),
                   BudgetLimit(max_bytes=size - 1), BudgetLimit(max_bytes=size)]:
        rejected(jobs, uid, job.model_copy(update={'budget': budget}), ErrorCode.BUDGET_EXCEEDED)
    assert s.call(W, token='manage')['branches']['main'] == 2
    assert results(s) == []
    job.budget.max_nodes = 1
    assert jobs.sync(uid, job)['revision'] == 3
