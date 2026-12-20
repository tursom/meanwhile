"""KM guides on a real mw listener; partial grants only at the native snapshot boundary."""
import msgpack
import pytest

import meanwhile_v2 as native
from meanwhile.apps.core.native import unpack_value
from meanwhile.contracts import ApplyRequest, AuthorityToken, ScopeGrant
from meanwhile.sdk.mw import read_documents
from meanwhile.server.jobs import ImportWorkspace, SyncBatch
from meanwhile.server.testing_story import ROOT, command, node, value


def fields(**values):
    return {k: value(v) for k, v in values.items()}


def checks():
    return {
        'K1': {'km.release.Build': fields(buildId='K1', digest='base')},
        'K3': {'km.release.Build': fields(buildId='K3', digest='candidate')},
        'amount': {'km.api.FieldRevision': fields(source='api', revision='B', declaration='amount',
                                                 direction='response')},
        'example': {'km.check.Example': fields(fixtureRevision='v1', field=node('amount'), businessValue=123,
                                               unit='yuan', expected=123, source='invoice')},
        'due': {}, 'delta': {},
        'trace': {'km.api.Evidence': fields(locator='request-42')},
    }


def measurements():
    return [
        command('km.api.RegisterReader', callId='mobile', linkId='reads', definition=node('amount'),
                application='checkout', revision='B', site='total'),
        command('km.check.Require', item=node('due'), trigger='PR42', due=16, candidate=node('K3'),
                baseline=node('K1'), field=node('amount'), fixture='v1', conditions='test', scope='orders'),
        command('km.check.Compare', record=node('delta'), item=node('due'), example=node('example'),
                before=123, after=12300, baselineConditions='test', conditions='test', at=10, proof='ci-42'),
    ]


TASK = {'km.collab.Task': fields(owner='qa', work='check amount', scope='orders', days=7)}
CHECKS = ['km.check.Obligations', 'km.check.Comparisons', 'km.check.DeltaReaders']


def workspace(server, root, components, commands=None):
    uid = server.call('/api/v2/me')['principal']
    docs = server.app.state.deployment.tenant(uid).host.library().resolve([root])
    jobs = server.app.state.jobs
    installed = jobs.import_workspace(uid, ImportWorkspace(id='api1', source='ci/test', options=dict(
        docs=docs, roots=[root], initial_nodes={'s': list(components)}, initial_components={'s': components})))
    if commands:
        setup = SyncBatch(id='api1', source_lock=installed['source_lock'], expected_rev=1,
                          event_id='measure', commands=commands)
        assert jobs.sync(uid, setup)['revision'] == 2


@pytest.fixture
def mw(mw_client):
    return mw_client('api1', 'collab')


def operations(frame):
    return [view['op'] for view in frame['views']]


def test_mw_check_entry_trace_warning_and_account_isolation(server, mw, mw_client):
    workspace(server, 'km.check', checks(), measurements())
    assert not operations(mw('look'))
    assert operations(mw('focus', 'candidate=K3', 'check_scope=orders')) == CHECKS[:1]
    assert operations(mw('focus', 'obligation=due')) == CHECKS[:2]
    mw('focus', 'comparison=delta')
    frame = mw('look')
    assert frame['coordinate']['revision'] == 2 and operations(frame) == CHECKS
    assert all(v['complete'] and v['degraded'] is None for v in frame['views'])
    [obligation], [comparison], [reader] = [unpack_value(v['data']) for v in frame['views']]
    assert obligation['status'] == 'fail' and obligation['due'] == 16
    assert comparison['changed'] and comparison['after'] == 12300
    assert reader['application'] == 'checkout' and reader['proof'] == comparison['proof'] == 'ci-42'
    text = mw('look', human=True)
    assert all(label in text for label in ('[检查清单]', '[实测对比]', '[差异读取方]', 'checkout'))
    assert '【警告】资料不完整' not in text

    # Use a separate client session so this rejection comes from the service, not the local credential latch.
    login = server.call('/api/v2/auth/login', {'login': 'other', 'password': 'other-test-password'}, None)
    other = server.call('/api/v2/me/tokens', {'kind': 'game', 'expected_rev': login['revision']}, login['token'])
    outsider = mw_client('api1', session='other', token=other['token'])
    denied = outsider('look', error='NOT_FOUND')
    assert 'checkout' not in denied and 'ci-42' not in denied

    # Attempts requests a real overlay. Horizon cannot supply it and must not turn an empty result into success.
    mw('focus', 'evidence=trace')
    trace = mw('lens', 'trace')
    view, = trace['views']
    assert view['op'] == 'km.check.Attempts' and not view['complete'] and view['degraded'] == 'overlay_unavailable'
    assert trace['pending_continuations'] == 0 and trace['coordinate']['revision'] == 2
    top, module = mw('look', human=True).split('[调用尝试]')
    for section in (top, module):
        assert '【警告】资料不完整' in section and 'overlay_unavailable' in section


def test_mw_collab_handoff_and_approval(server, mw):
    workspace(server, 'km.collab', {
        'pr_42': TASK, 'receipt1': {}, 'decision': {},
        'notice1': {'km.collab.Notice': fields(task=node('pr_42'), revision='B', scope='orders', decision=node('decision'))},
    })
    mw('focus', 'work_item=pr_42', 'revision=B', 'notice=notice1')
    info = mw('act', 'receipt', '--info')
    assert info['op'] == 'km.collab.RecordReceipt' and info['perm_ready']
    bound = {p['name']: p['bound_value'] for p in info['params'] if p['bound_value']}
    assert bound == {'task': node('pr_42'), 'revision': value('B')}
    preview = mw('act', 'receipt', 'record=receipt1', 'actor=qa', 'kind=blocked', 'at=11',
                 'reason=missing-fixture', 'waitingFor=api', 'source=ticket-42')
    assert preview['revision'] == 1 and not unpack_value(mw('look')['views'][0]['data'])
    committed = mw('commit')
    assert committed['revision'] == 2 and '交接记录' in committed['after_hints'][0]
    log, notice = committed['horizon']['views']
    assert log['op'] == 'km.collab.Handoff' and notice['op'] == 'km.collab.NoticeStatus'
    entry, = unpack_value(log['data'])
    assert entry['kind'] == 'blocked' and entry['waitingFor'] == 'api' and entry['evidence'] == 'ticket-42'
    assert not unpack_value(notice['data'])[0]['exempt']

    # approve routes through the dedicated collab credential, not the ordinary game token.
    info = mw('act', 'exempt', '--info')
    assert info['required_perm'] == 'approve' and info['perm_ready'] and info['confirm_required']
    assert mw('act', 'exempt', 'scope=orders', 'reviewer=lead', 'reason=duplicate', 'at=12')['revision'] == 2
    mw('commit', error='--confirm')
    assert mw('look')['coordinate']['revision'] == 2
    assert mw('commit', '--confirm')['revision'] == 3
    frame = mw('look')
    assert unpack_value(frame['views'][1]['data']) == [{'exempt': True, 'reason': 'duplicate', 'revision': 'B'}]
    assert frame['notes'] and 'exempt' not in {a['alias'] for a in frame['affordances']}
    assert not mw('act', 'exempt', '--info')['available']


def test_native_km_partial_grant_redacts_views_guides_and_index_rows():
    # HTTP grants the whole workspace. Evaluate the same guides on an independent two-scope memory snapshot.
    packs = ROOT / 'packs'
    paths = [packs / 'std/time_wall/blueprint.mw']
    paths.extend(packs / 'km' / name / 'blueprint.yaml' for name in ('api', 'collab', 'git', 'release', 'check'))
    docs = read_documents(paths)

    base = {
        'round': {'km.collab.DebugRound': fields(openedAt=0, sourceKey='R1', baseline='A', environment='test')},
        'risk': {'km.collab.RiskItem': fields(key='total', expectedScopes=1, episode=1, revision=0,
                                             state='new', reason='', pendingSync=False)},
        'impact': {},
    }
    components = {'local': base, 's': {**base, **checks(), 'pr_42': TASK}}
    db = native.open_store('memory:', msgpack.packb(dict(
        docs=docs, roots=['km.check'], initial_nodes={scope: list(nodes) for scope, nodes in components.items()},
        initial_components=components)))

    def register(scope, caller):
        def ref(name):
            return dict(t='ref', v=dict(origin='persistent', scope=scope, id=dict(kind='node', id=name)))
        return dict(action='km.collab.RegisterImpact', scope=scope, args=fields(
            impact=ref('impact'), risk=ref('risk'), round=ref('round'), revision='B', caller=caller,
            scope=scope, assertion='amount', state='open', at=10, proof='retest'))

    sync = AuthorityToken(principal='ci', purpose='background_sync', auth_epoch=1, scope_grants={
        scope: ScopeGrant(perms=['read', 'write', 'system_sync']) for scope in components})
    commands = [*measurements(), register('s', 'private-app'), register('local', 'public-app')]
    setup = ApplyRequest(token=sync, expected_rev=1, batch={'request_id': 'populate', 'commands': commands})
    assert msgpack.unpackb(native.apply(db, msgpack.packb(setup.model_dump())))['revision'] == 2
    private = dict(candidate='s:K3', obligation='s:due', comparison='s:delta', evidence='s:trace', work_item='s:pr_42')

    def horizon(*scopes, lens='entry', focus=private):
        token = AuthorityToken(principal='member', purpose='user_query', auth_epoch=1,
                               scope_grants={s: ScopeGrant(perms=['read']) for s in scopes})
        request = dict(token=token.model_dump(), lens=lens, include_graph=True, default_scope='local',
                       focus=dict(round='R1', revision='B', check_scope='orders', **focus))
        cmd = dict(cmd='blueprint_horizon', branch='main', horizon=request)
        return msgpack.unpackb(native.manage(db, msgpack.packb(cmd)))

    full = horizon('local', 's')
    assert operations(full) == CHECKS and full['notes']
    assert 'km.check.Comparison' in full['graph']['node_comps']
    assert {'trace', 'handoff'} <= {lens['id'] for lens in full['lenses']}
    assert 'receipt' in {a['alias'] for a in full['affordances']}
    restricted = horizon('local')
    assert restricted == horizon('local', focus={})
    assert not restricted['notes'] and not restricted['views'] and not restricted['skipped_views']
    assert {lens['id'] for lens in restricted['lenses']} == {'progress'}
    assert 'receipt' not in {a['alias'] for a in restricted['affordances']}
    assert 'km.check.Comparison' not in restricted['graph']['node_comps']
    assert 'private-app' not in str(restricted) and 'ci-42' not in str(restricted)

    def callers(*scopes):
        progress, = horizon(*scopes, lens='progress')['views']
        assert progress['op'] == 'km.collab.LocalProgress' and progress['complete']
        return sorted(row['caller'] for row in unpack_value(progress['data']))

    assert callers('local', 's') == ['private-app', 'public-app']
    assert callers('local') == ['public-app']
