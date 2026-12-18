"""End-to-end evolution of populated worlds across versioned programs and cold copies."""
from copy import deepcopy

import pytest

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.native import unpack_value
from meanwhile.apps.core.workspace import digest
from meanwhile.contracts import ErrorCode
from meanwhile.contracts.blueprints import BlueprintDraft
from meanwhile.server.jobs import ImportedBlueprintChange, ImportWorkspace, SyncBatch
from meanwhile.server.testing import ephemeral_server
from tools.store_workload import DOC, page_ref, request


ROOT = '/api/v2/workspaces'
W = ROOT + '/book'
B = W + '/blueprints'
LIB = '/api/v2/library/packs'


def publish(s, doc):
    rev = s.call(LIB, token='manage')['revision']
    s.call(LIB + '/' + doc['pack']['id'], dict(document=doc, expected_revision=rev), 'manage', method='PUT')


def preview(s, doc, *, op='upgrade', error=200, **inputs):
    state = s.call(B, token='manage')
    draft = dict(branch='main', expected_rev=state['revision'], source_lock_id=state['lock_id'],
                 request_id=f"{op}/{state['revision']}", **inputs,
                 changes=[dict(op=op, **doc['pack'], candidate_digest=digest(doc))])
    selected = s.call(B + '/resolve', dict(draft=draft), 'manage')
    assert selected['status'] == 'resolved', selected['blockers']
    body = dict(draft=draft, selection=selected['selection'])
    report = s.call(B + '/preview', body, 'author', error)
    assert s.call(B, token='manage') == state
    if error != 200:
        assert report['error']['written'] is False
        return None
    return dict(**body, approval=report['approval'], confirm=True), report['effects']


def page(version):
    doc = deepcopy(DOC)
    doc['pack']['version'] = version
    doc['actions'] = {}
    fields = doc['components']['Page']['fields']
    fields['age'] = {'type': 'int', 'min': 0}
    doc['views']['Read']['body'][0]['fields']['age'] = 'get(page, Page.age)'
    doc['indexes'] = {'by_age': {'target': 'Page', 'order_by': ['age', 'entity_id']}}
    doc['migrations'] = [dict(id=f'v{version}', **{'from': version - 1}, to=version,
                              params={'n': {'type': 'int'}}, steps=[dict(
                                  op='transform_component', component='Page', fields={
                                      'body': 'old.body', 'pose': 'old.pose',
                                      'age': 'params.n' if version == 2 else 'old.age * params.n'})])]
    return doc


def read(s, key='book', **position):
    result = s.call(ROOT + '/' + key + '/query', dict(query='bench.Read', params={'page': page_ref('page')}, **position))
    return unpack_value(result['data'])[0]


@pytest.mark.parametrize('backend', ['sqlite', 'blobdb'])
def test_multihop_one_commit_old_receipt_and_cold_snapshots(backend):
    with ephemeral_server(store_backend=backend) as s:
        publish(s, DOC)
        s.call(ROOT, dict(id='book', packs=['bench'], initial_nodes={'s': ['page', 'empty']}), 'manage')
        original = request(1, 'original', 'hello', 'reading')
        original.pop('token')
        assert s.call(W + '/apply', original)['revision'] == 2
        old = read(s)
        s.call(W + '/fork', dict(name='alternate', expected_rev=2), 'manage')
        v2, v3 = page(2), page(3)
        publish(s, v2)
        publish(s, v3)
        args = {'bench': {'v2': {'n': 7}, 'v3': {'n': -2}}}
        # Reject an invalid final value without committing the valid intermediate one.
        preview(s, v3, migration_params=args, error=422)
        args['bench']['v3']['n'] = 2
        cmd, stats = preview(s, v3, migration_params=args)
        assert stats['instances_changed'] == 1 and stats['indexes_rebuilt'] == ['bench.by_age']
        assert s.call(B + '/apply', cmd, 'author')['revision'] == 4
        assert s.call(W + '/apply', original)['replayed']  # Write no longer exists in v3.
        assert read(s, branch='alternate') == read(s, at=2) == old
        assert read(s) == {**old, 'age': 14}
        assert [e['revision'] for e in s.call(W + '/timeline', token='manage')['entries']] == [4, 2, 1, 0]
        s.call(W + '/copy', dict(name='copy', expected_rev=4), 'manage')
        s.call(W + '/archive', dict(name='saved', expected_rev=4), 'manage')
        s.call(W + '/restore', dict(name='restored', archive='saved', expected_rev=4), 'manage')
        uid = s.call('/api/v2/me', token='session')['principal']
        s.app.state.deployment.tenant(uid).host.engine.close_all()
        for key in ('book', 'copy', 'restored'):
            assert read(s, key) == {**old, 'age': 14}
            assert read(s, key, at=2) == old
            assert 'bench.Write' in s.call(ROOT + '/' + key + '/studio?at=2', token='manage')['ops']['actions']
            assert 'bench.Write' not in s.call(ROOT + '/' + key + '/studio', token='manage')['ops']['actions']
        assert read(s, 'restored', branch='alternate') == old
        assert s.call(ROOT + '/copy/blueprints/apply', cmd, 'author', 401)['error']['written'] is False


def test_selected_initialization_stale_generation_and_overlay_layout():
    with ephemeral_server(store_backend='sqlite') as s:
        publish(s, DOC)
        s.call(ROOT, dict(id='book', packs=['bench'], initial_nodes={'s': ['page', 'empty']}), 'manage')
        initial = request(1, 'original', 'hello', 'reading')
        initial.pop('token')
        s.call(W + '/apply', initial)
        old = s.call(B, token='manage')
        new = dict(format='meanwhile.blueprint/2', pack={'id': 'addon', 'version': 1}, requires=[DOC['pack']],
                   components={'Meta': {'target': 'node', 'fields': {'n': {'type': 'int'}}}},
                   installation={'params': {'n': {'type': 'int'}}, 'steps': [dict(
                       op='attach_component', target='node', select='has(self, bench.Page)',
                       component='Meta', fields={'n': 'params.n'})]},
                   views={'Read': {'params': {'page': 'ref(node)'}, 'body': [dict(
                       op='project', fields={'n': 'get(page, Meta.n)'})]}})
        publish(s, new)
        entity = dict(scope='s', kind='node', id='page', generation=2)
        installed = [dict(id='addon', mode='selected', params={'n': 6}, entities=[entity])]
        preview(s, new, op='add', error=409, installation=installed)
        entity['generation'] = 1
        cmd, stats = preview(s, new, op='add', installation=installed)
        assert stats['instances_changed'] == 1 and stats['nodes_scanned'] == 2
        head = s.call(B + '/apply', cmd, 'author')
        query = dict(query='addon.Read', params={'page': page_ref('page')},
                     overlays=[{'authority_scope': 's', 'overlay_id': 1}])
        for args in ({}, {'expected_lock_id': old['lock_id']}):
            assert s.call(W + '/query', dict(**query, **args), expected=409)['error']['code'] == 'VERSION_CONFLICT'
        result = s.call(W + '/query', dict(**query, expected_lock_id=head['target_lock_id']))
        assert unpack_value(result['data']) == [{'n': 6}]


def test_imported_world_requires_source_and_active_owner_session_and_sync_lock():
    with ephemeral_server(store_backend='sqlite') as s:
        state = s.app.state
        jobs = state.jobs
        session = state.accounts.authenticate('Bearer ' + s.tokens['session'])
        doc = deepcopy(DOC)
        doc['actions']['Tick']['required_perm'] = 'system_sync'
        source = jobs.import_workspace(session.user_id, ImportWorkspace(
            id='book', source='adapter/1', options=dict(docs=[doc], initial_nodes={'s': ['page']})))
        initial = s.call(B, token='manage')
        assert not initial['supported']
        candidate = next(d for d in s.call(B + '/updates', token='manage')['candidates'] if d['id'] == 'std.inventory')
        draft = BlueprintDraft(branch='main', request_id='imported-change', expected_rev=initial['revision'],
                               source_lock_id=initial['lock_id'], changes=[dict(op='add', id=candidate['id'],
                                                                            version=1, candidate_digest=candidate['digest'])])
        assert s.call(B + '/resolve', dict(draft=draft.model_dump()), 'manage')['status'] == 'blocked'
        with pytest.raises(MeanwhileError, match='import source'):
            jobs.preview_blueprints(session, 'book', 'foreign', draft)
        origin = source['source_lock']
        report = jobs.preview_blueprints(session, 'book', origin, draft)
        body = dict(draft=draft.model_dump(), selection=report['selection'], approval=report['approval'], confirm=True)
        s.call(B + '/apply', body, 'session', 401)
        result = jobs.apply_blueprints(session, ImportedBlueprintChange(id='book', source_lock=origin, body=body))
        sync = SyncBatch(id='book', source_lock=origin, expected_rev=result['revision'], event_id='refresh',
                         commands=[dict(action='bench.Tick', scope='s')])
        with pytest.raises(MeanwhileError) as changed:
            jobs.sync(session.user_id, sync)
        assert changed.value.code == ErrorCode.VERSION_CONFLICT
        sync.expected_lock_id = result['target_lock_id']
        assert jobs.sync(session.user_id, sync)['revision'] == result['revision'] + 1
